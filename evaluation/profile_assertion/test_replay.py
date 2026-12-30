# -*- coding: utf-8 -*-
"""回放器单测（#488 T3 §6）：合成小样本验证聚合与 SQL 对照逻辑，零 DB。

真实回放（本地库全量含 tool 块消息）由 replay.py CLI 离线跑，
本测试只锁定聚合/对照/报告行为。
"""
from __future__ import annotations

import json
import subprocess
import sys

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


@pytest.mark.parametrize(
    ("bad_line", "diagnostic", "expected_exit_code"),
    [
        pytest.param('{"synthetic_malformed":', "第 3 行：非法 JSON", 1, id="invalid-json"),
        pytest.param(b'{"extra":"synthetic_utf8_\xff"}', "第 3 行：非法 JSON", 1,
                     id="invalid-utf8"),
        pytest.param('["synthetic_array"]', "第 3 行：JSON 顶层必须是对象", 1, id="array"),
        pytest.param("null", "第 3 行：JSON 顶层必须是对象", 1, id="null"),
        pytest.param(
            "9" * 4301,
            "第 3 行：非法 JSON" if hasattr(sys, "set_int_max_str_digits")
            else "第 3 行：JSON 顶层必须是对象",
            1,
            id="large-integer",
        ),
        pytest.param("[" * 10000 + "0" + "]" * 10000, "第 3 行：非法 JSON", 1,
                     id="deep-array"),
        pytest.param('{"extra": NaN}', "第 3 行：非法 JSON", 1, id="nan"),
        pytest.param('{"extra": Infinity}', "第 3 行：非法 JSON", 1, id="infinity"),
        pytest.param('{"extra": -Infinity}', "第 3 行：非法 JSON", 1,
                     id="negative-infinity"),
        pytest.param(None, None, 0, id="valid"),
    ],
)
def test_cli_reports_malformed_rows(case, bad_line, diagnostic, expected_exit_code, monkeypatch):
    """验证物理行号、后续行聚合和 CLI 报告。"""
    monkeypatch.setenv("PYTHONINTMAXSTRDIGITS", "4300")
    dump, agg, out = case
    if bad_line is not None:
        if isinstance(bad_line, str):
            bad_line = bad_line.encode("utf-8")
        valid_rows = dump.read_bytes()
        dump.write_bytes(b"\n \t\n" + bad_line + b"\n" + valid_rows)

    completed = subprocess.run(
        [sys.executable, replay.__file__, "--dump", str(dump), "--sql-agg", str(agg),
         "--out", str(out)],
        capture_output=True,
        encoding="utf-8",
    )

    assert completed.returncode == expected_exit_code
    expected_errors = int(diagnostic is not None)
    assert f"rows=3 parse_errors={expected_errors} mismatches=0 " in completed.stdout
    report = out.read_text(encoding="utf-8")
    assert f"- 解析异常：{expected_errors}" in report
    assert "- 对照结论：一致。" in report
    if diagnostic is not None:
        assert report.count(diagnostic) == 1
    for output in (report, completed.stdout, completed.stderr):
        assert "Traceback" not in output
        if bad_line is not None:
            assert bad_line not in output.encode("utf-8")
        assert "synthetic_utf8_" not in output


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
