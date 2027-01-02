# -*- coding: utf-8 -*-
"""回放器单测（#488 T3 §6）：合成小样本验证聚合与 SQL 对照逻辑，零 DB。

真实回放（本地库全量含 tool 块消息）由 replay.py CLI 离线跑，
本测试锁定聚合、对照、报告和命令行入口的退出码。
"""
from __future__ import annotations

import io
import json

import pytest

import replay


def write_jsonl(path, rows):
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
        encoding="utf-8")


DUMP_ROWS = [
    {"id": "1", "message_status": "NORMAL", "blocks": [
        {"kind": "tool", "name": "search_knowledge", "status": "done"},
        {"kind": "tool", "name": "flush_memory", "status": "done"},
    ]},
    {"id": "2", "message_status": "INTERRUPTED", "blocks": [
        {"kind": "tool", "name": "search_knowledge", "status": "interrupted"},
    ]},
    {"id": "3", "message_status": "NORMAL", "blocks": None},  # 守卫拒答形态
]

SQL_AGG = {
    "name_status": {"search_knowledge|done": 1, "flush_memory|done": 1,
                    "search_knowledge|interrupted": 1},
    "per_name": {"search_knowledge": 2, "flush_memory": 1},
    "message_status": {"NORMAL": 2, "INTERRUPTED": 1},
}


@pytest.fixture()
def case(tmp_path):
    dump = tmp_path / "dump.jsonl"
    agg = tmp_path / "sql-agg.json"
    out = tmp_path / "report.md"
    write_jsonl(dump, DUMP_ROWS)
    agg.write_text(json.dumps(SQL_AGG), encoding="utf-8")
    return dump, agg, out


@pytest.mark.parametrize("final_ending", [b"", b"\r"], ids=["unterminated", "CR"])
def test_physical_lines_stream_across_chunk_boundaries(final_ending):
    class ShortReadStream(io.BytesIO):
        def read(self, size=-1):
            assert size > 0
            return super().read(min(size, 3))

    # 每次读取三个字节，使第一处 CRLF 跨越读取边界。
    stream = ShortReadStream(b"\r \r\nrecord\rnext\nlast" + final_ending)
    lines = replay._iter_physical_lines(stream)
    assert next(lines) == b"\r"
    assert stream.tell() == 3
    assert list(lines) == [b" \r\n", b"record\r", b"next\n", b"last" + final_ending]


class TestReplay:
    def test_matching_aggregates_pass_and_report_written(self, case):
        dump, agg, out = case
        result = replay.run_replay(str(dump), str(agg), str(out))
        assert result["rows"] == 3
        assert result["parse_errors"] == 0
        assert result["mismatches"] == []
        assert out.exists()
        assert "search_knowledge" in out.read_text(encoding="utf-8")

    def test_sql_mismatch_is_reported(self, case, tmp_path):
        dump, agg, out = case
        bad = dict(SQL_AGG, per_name={"search_knowledge": 99, "flush_memory": 1})
        agg.write_text(json.dumps(bad), encoding="utf-8")
        result = replay.run_replay(str(dump), str(agg), str(out))
        assert result["mismatches"]
        assert any("per_name" in m for m in result["mismatches"])

    def test_parse_error_is_counted_not_raised(self, case, tmp_path):
        dump, agg, out = case
        rows = DUMP_ROWS + [{"id": "4", "message_status": "NORMAL",
                             "blocks": [{"kind": "tool", "status": "done"}]}]  # 缺 name
        write_jsonl(dump, rows)
        result = replay.run_replay(str(dump), str(agg), str(out))
        # 脏行计入 parse_errors 而非抛异常；该行仍在行数与 message_status 分布里
        # （SQL 对照未更新，故 mismatches 非空属预期——本测试只锁解析面行为）
        assert result["parse_errors"] == 1
        assert any("id=4" in s for s in result["error_samples"])
        assert result["rows"] == 4

    def test_comparator_exclusion_reported_separately(self, case):
        dump, agg, out = case
        result = replay.run_replay(str(dump), str(agg), str(out))
        # 对照口径=raw（含 flush_memory，与 SQL 聚合同口径）；
        # 断言器口径（排除 flush_memory）单独披露
        assert result["raw"]["per_name"]["flush_memory"] == 1
        assert result["comparator"]["per_name"].get("flush_memory") is None

    @pytest.mark.parametrize("line_ending", [b"\n", b"\r\n", b"\r"],
                             ids=["LF", "CRLF", "CR"])
    def test_cli_passes_and_writes_report(self, case, capsys, line_ending):
        dump, agg, out = case
        records = dump.read_bytes().splitlines()
        dump.write_bytes(line_ending.join(records) + line_ending)
        assert replay.main(["--dump", str(dump), "--sql-agg", str(agg),
                            "--out", str(out)]) == 0
        stdout, stderr = capsys.readouterr()
        assert stdout.strip() == "[replay] rows=3 parse_errors=0 mismatches=0 -> OK"
        assert stderr == ""
        report = out.read_text(encoding="utf-8")
        assert "- 解析异常：0。" in report
        assert "- 对照结论：一致。" in report

    @pytest.mark.parametrize("line_ending", [b"\n", b"\r\n", b"\r"],
                             ids=["LF", "CRLF", "CR"])
    def test_invalid_utf8_reports_physical_line_and_continues(
            self, case, capsys, line_ending):
        dump, agg, out = case
        first_row, *later_rows = dump.read_bytes().splitlines()
        marker = "synthetic_invalid_utf8"
        bad_line = (b'{"id":"' + marker.encode("ascii")
                    + b'\xff","message_status":"NORMAL","blocks":null}')
        records = [b"", b" \t", first_row, bad_line, *later_rows]
        dump.write_bytes(line_ending.join(records) + line_ending)

        expected_errors = ["第 4 行：UTF-8 解码错误"]
        result = replay.run_replay(str(dump), str(agg))
        assert result["rows"] == 3
        assert result["parse_errors"] == 1
        assert result["error_samples"] == expected_errors
        assert result["raw"] == {key: SQL_AGG[key] for key in ("name_status", "per_name")}
        assert result["comparator"] == {"per_name": {"search_knowledge": 2}}
        assert result["message_status"] == SQL_AGG["message_status"]
        assert result["mismatches"] == []

        assert replay.main(["--dump", str(dump), "--sql-agg", str(agg),
                            "--out", str(out)]) == 1
        stdout, stderr = capsys.readouterr()
        assert stdout.strip() == "[replay] rows=3 parse_errors=1 mismatches=0 -> FAIL"
        assert stderr == ""
        report = out.read_text(encoding="utf-8")
        assert "- 回放行数：3" in report
        assert f"- 解析异常：1（样例：{expected_errors}）" in report
        assert "- 对照结论：一致。" in report
        for output in (report, stdout, stderr):
            assert bad_line not in output.encode("utf-8")
            assert marker not in output
            assert "Traceback" not in output

    def test_malformed_jsonl_reports_physical_lines_and_continues(self, case, capsys):
        dump, agg, out = case
        invalid_json = '{"synthetic_invalid":'
        array = '["synthetic_array"]'
        dump.write_text("\n".join([
            json.dumps(DUMP_ROWS[0]), invalid_json, "  ", array, "null",
            json.dumps(DUMP_ROWS[1]), json.dumps(DUMP_ROWS[2]), "",
        ]), encoding="utf-8")

        result = replay.run_replay(str(dump), str(agg))
        assert result["rows"] == 3
        assert result["parse_errors"] == 3
        expected_errors = [
            "第 2 行：无法解码 JSON",
            "第 4 行：JSON 顶层必须是对象",
            "第 5 行：JSON 顶层必须是对象",
        ]
        assert result["error_samples"] == expected_errors
        assert result["raw"] == {key: SQL_AGG[key] for key in ("name_status", "per_name")}
        assert result["comparator"] == {"per_name": {"search_knowledge": 2}}
        assert result["message_status"] == SQL_AGG["message_status"]
        assert result["mismatches"] == []

        assert replay.main(["--dump", str(dump), "--sql-agg", str(agg),
                            "--out", str(out)]) == 1
        stdout, stderr = capsys.readouterr()
        assert stdout.strip() == "[replay] rows=3 parse_errors=3 mismatches=0 -> FAIL"
        assert stderr == ""
        report = out.read_text(encoding="utf-8")
        assert f"- 解析异常：3（样例：{expected_errors}）" in report
        assert "- 对照结论：一致。" in report
        for output in (report, stdout, stderr):
            for text in (invalid_json, array, "synthetic_invalid", "synthetic_array",
                         "null", "Traceback"):
                assert text not in output

    @pytest.mark.parametrize(("decoder_raises", "reason"), [
        (False, "JSON 顶层必须是对象"),
        (True, "无法解码 JSON"),
    ])
    def test_deep_array_is_rejected_without_leaking_input(
            self, case, capsys, monkeypatch, decoder_raises, reason):
        dump, agg, out = case
        marker = "synthetic_deep_array"
        nested_array = "[" * 64 + json.dumps(marker) + "]" * 64
        assert isinstance(json.loads(nested_array), list)
        dump.write_text(nested_array + "\n" + dump.read_text(encoding="utf-8"),
                        encoding="utf-8")

        if decoder_raises:
            original_loads = json.loads

            def loads_with_recursion_error(text, **kwargs):
                if text == nested_array + "\n":
                    raise RecursionError(f"合成解码异常：{text}")
                return original_loads(text, **kwargs)

            monkeypatch.setattr(replay.json, "loads", loads_with_recursion_error)

        assert replay.main(["--dump", str(dump), "--sql-agg", str(agg),
                            "--out", str(out)]) == 1
        stdout, stderr = capsys.readouterr()
        assert stdout.strip() == "[replay] rows=3 parse_errors=1 mismatches=0 -> FAIL"
        assert stderr == ""
        report = out.read_text(encoding="utf-8")
        assert f"- 解析异常：1（样例：['第 1 行：{reason}']）" in report
        assert "- 对照结论：一致。" in report
        for output in (report, stdout, stderr):
            assert marker not in output
            assert "合成解码异常" not in output
            assert "Traceback" not in output

    @pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
    def test_rejects_non_json_numbers_but_keeps_quoted_values(self, case, capsys, constant):
        dump, agg, out = case
        first, *rest = dump.read_text(encoding="utf-8").splitlines()
        valid = json.loads(first)
        valid["extra"] = constant
        invalid = '{"synthetic_marker": [' + constant + ']}'
        dump.write_text("\n".join([json.dumps(valid), "", invalid, *rest]), encoding="utf-8")

        assert replay.main(["--dump", str(dump), "--sql-agg", str(agg),
                            "--out", str(out)]) == 1
        stdout, stderr = capsys.readouterr()
        assert stdout.strip() == "[replay] rows=3 parse_errors=1 mismatches=0 -> FAIL"
        assert not stderr
        report = out.read_text(encoding="utf-8")
        assert report.count("第 3 行：无法解码 JSON") == 1
        assert "- 对照结论：一致。" in report
        assert "synthetic_marker" not in report

    @pytest.mark.parametrize("bad_status", [None, 1, [], {}, "  "])
    def test_invalid_message_status_cannot_break_report(self, case, bad_status):
        dump, agg, out = case
        write_jsonl(dump, [{"message_status": bad_status}, {}, *DUMP_ROWS])
        result = replay.run_replay(str(dump), str(agg), str(out))
        assert result["rows"] == 3
        assert result["parse_errors"] == 2
        assert result["error_samples"] == [
            "第 1 行：message_status 必须是非空字符串",
            "第 2 行：message_status 必须是非空字符串",
        ]
        assert result["mismatches"] == []
        assert "- 对照结论：一致。" in out.read_text(encoding="utf-8")
