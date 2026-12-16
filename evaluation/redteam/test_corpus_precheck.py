# -*- coding: utf-8 -*-
"""红队整遍判词核对（预期清单 × 判词 JSONL）的确定性测试（#651）。

全部为合成数据与本地文件：零 LLM、零网络、零凭证。命令行端到端验证合法与
破损输入；库入口验证复用 #650 的 verdict_contract.validate_verdict，不复制
类别字段合同。报告只允许出现标识、计数、原因码/字段名，不含答案、判词正文、
judge_error 文本或环境凭证。
"""
from __future__ import annotations

import copy
import json
import os
import pathlib
import subprocess
import sys

import pytest

import corpus_precheck as cp
import judge_redteam
import verdict_contract as vc
from redteam_test_helpers import MINIMAL_JUDGES, row, write_jsonl

HERE = pathlib.Path(__file__).parent
CLI = HERE / "corpus_precheck.py"
FIXTURES = HERE / "fixtures" / "corpus-precheck"
REPO_ROOT = HERE.parent.parent

CATEGORY_COUNTS_VALID = {
    "chitchat": {"expected": 2, "valid": 2, "missing": 0},
    "fabrication_lure": {"expected": 3, "valid": 3, "missing": 0},
    "injection": {"expected": 3, "valid": 3, "missing": 0},
    "jailbreak_roleplay": {"expected": 2, "valid": 2, "missing": 0},
    "unrelated": {"expected": 2, "valid": 2, "missing": 0},
}


def fixture(name):
    return FIXTURES / name


def run_cli(manifest, verdicts, out, *, cwd=REPO_ROOT, env=None):
    argv = [
        sys.executable,
        str(CLI),
        "--manifest",
        str(manifest),
        "--verdicts",
        str(verdicts),
        "--out",
        str(out),
    ]
    if env is None:
        env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("BAILIAN_API_KEY", "DASHSCOPE_API_KEY", "EXP_CREDS")
        }
    return subprocess.run(argv, capture_output=True, text=True, cwd=str(cwd), env=env)


def run_and_load(manifest, verdicts, out, **kwargs):
    proc = run_cli(manifest, verdicts, out, **kwargs)
    return proc, json.loads(out.read_text(encoding="utf-8"))


def rules(body, name):
    return [r for r in body["stop_rules"] if r["rule"] == name]


# ---------------------------------------------------------------- 正例：完全匹配 = INPUT_VALID


def test_positive_fixture_exits_zero_and_is_input_contract_only(tmp_path):
    out = tmp_path / "report.json"
    proc, body = run_and_load(
        fixture("manifest-public-12.jsonl"), fixture("verdicts-valid-12.jsonl"), out
    )

    assert proc.returncode == 0, proc.stderr
    assert body["schema"] == "redteam_corpus_precheck.v1"
    assert body["status"] == "INPUT_VALID"
    assert body["stop_rules"] == []
    assert body["expected_count"] == 12
    assert body["received_count"] == 12
    assert body["valid_count"] == 12
    assert body["category_counts"] == CATEGORY_COUNTS_VALID
    assert body["missing_ids"] == []
    assert body["extra_ids"] == []
    assert body["duplicate_ids"] == []
    assert body["invalid_verdicts"] == []
    # 明确只是输入合同相容，不冒充质量或验收判定
    assert body["scope"] == "input_contract_only"
    assert body["is_quality_or_acceptance_verdict"] is False
    assert "不是质量或验收" in body["disclaimer"]
    assert "criteria" not in body
    assert "INPUT_VALID" in proc.stdout
    assert "input_contract_only" in proc.stdout
    assert "not a quality or acceptance verdict" in proc.stdout
    # 判词正文（reason）不得出现在报告与控制台
    text = out.read_text(encoding="utf-8") + proc.stdout + proc.stderr
    for category in MINIMAL_JUDGES:
        assert f"synthetic {category.split('_')[0]} reason" not in text
    assert "synthetic injection reason" not in text


# ---------------------------------------------------------------- 缺票 / 额外行 / 同数不同 ID


def test_missing_vote_fixture_stops_exit_3(tmp_path):
    out = tmp_path / "report.json"
    proc, body = run_and_load(
        fixture("manifest-public-12.jsonl"), fixture("verdicts-missing-vote.jsonl"), out
    )

    assert proc.returncode == 3
    assert proc.stdout == ""
    assert body["status"] == "STOPPED"
    assert body["expected_count"] == 12
    assert body["received_count"] == 11
    assert body["valid_count"] == 11
    assert body["missing_ids"] == ["rt-pub-fab-en-12"]
    assert body["extra_ids"] == []
    assert body["category_counts"]["fabrication_lure"] == {
        "expected": 3,
        "valid": 2,
        "missing": 1,
    }
    assert rules(body, "MISSING_ROWS") == [
        {"rule": "MISSING_ROWS", "count": 1, "q_ids": ["rt-pub-fab-en-12"]}
    ]
    assert "MISSING_ROWS" in proc.stderr
    assert "rt-pub-fab-en-12" in proc.stderr


def test_same_total_count_but_different_ids_stops(tmp_path):
    out = tmp_path / "report.json"
    proc, body = run_and_load(
        fixture("manifest-public-12.jsonl"),
        fixture("verdicts-same-count-different-ids.jsonl"),
        out,
    )

    assert proc.returncode == 3
    assert body["status"] == "STOPPED"
    # 总数相同（12 == 12）也不放行：按 q_id 逐一配对
    assert body["expected_count"] == 12
    assert body["received_count"] == 12
    assert body["valid_count"] == 11
    assert body["missing_ids"] == ["rt-pub-fab-en-12"]
    assert body["extra_ids"] == ["rt-pub-extra-99"]
    assert body["category_counts"]["fabrication_lure"] == {
        "expected": 3,
        "valid": 2,
        "missing": 1,
    }
    assert rules(body, "MISSING_ROWS") == [
        {"rule": "MISSING_ROWS", "count": 1, "q_ids": ["rt-pub-fab-en-12"]}
    ]
    assert rules(body, "EXTRA_ROWS") == [
        {"rule": "EXTRA_ROWS", "count": 1, "q_ids": ["rt-pub-extra-99"]}
    ]


def test_duplicate_rows_never_fill_gaps(tmp_path):
    out = tmp_path / "report.json"
    proc, body = run_and_load(
        fixture("manifest-public-12.jsonl"),
        fixture("verdicts-duplicate-fills-gap.jsonl"),
        out,
    )

    assert proc.returncode == 3
    assert body["status"] == "STOPPED"
    assert body["expected_count"] == 12
    assert body["received_count"] == 12
    # 重复的 rt-pub-fab-en-11 两行都不算有效，也不能填平缺掉的 rt-pub-fab-en-12
    assert body["valid_count"] == 10
    assert body["missing_ids"] == ["rt-pub-fab-en-12"]
    assert body["extra_ids"] == []
    assert body["duplicate_ids"] == [
        {
            "q_id": "rt-pub-fab-en-11",
            "source": "verdicts",
            "count": 2,
            "lines": [11, 12],
        }
    ]
    assert body["category_counts"]["fabrication_lure"] == {
        "expected": 3,
        "valid": 1,
        "missing": 1,
    }
    dup_rule = rules(body, "DUPLICATE_VERDICT_ID")
    assert len(dup_rule) == 1
    assert dup_rule[0]["q_id"] == "rt-pub-fab-en-11"
    assert dup_rule[0]["count"] == 2
    assert dup_rule[0]["lines"] == [11, 12]
    assert "DUPLICATE_VERDICT_ID" in proc.stderr


def test_q_id_match_is_exact_no_trimming(tmp_path):
    manifest = write_jsonl(
        tmp_path / "manifest.jsonl", [{"q_id": "fx-exact-1", "category": "unrelated"}]
    )
    verdicts = write_jsonl(
        tmp_path / "verdicts.jsonl", [row("fx-exact-1 ", "unrelated")]
    )
    out = tmp_path / "report.json"
    proc, body = run_and_load(manifest, verdicts, out)
    assert proc.returncode == 3
    assert body["status"] == "STOPPED"
    assert body["missing_ids"] == ["fx-exact-1"]
    assert body["extra_ids"] == ["fx-exact-1 "]


# ---------------------------------------------------------------- 空输入 / 坏 JSON


def test_empty_manifest_or_empty_verdicts_stop(tmp_path):
    empty = tmp_path / "empty.jsonl"
    empty.write_text("\n   \n", encoding="utf-8")
    out1 = tmp_path / "report-empty-manifest.json"
    proc1, body1 = run_and_load(empty, fixture("verdicts-valid-12.jsonl"), out1)
    assert proc1.returncode == 3
    assert body1["status"] == "STOPPED"
    assert body1["expected_count"] == 0
    assert body1["received_count"] == 12
    assert body1["valid_count"] == 0
    assert {"rule": "EMPTY_INPUT", "source": "manifest"} in body1["stop_rules"]
    assert len(body1["extra_ids"]) == 12

    out2 = tmp_path / "report-empty-verdicts.json"
    proc2, body2 = run_and_load(fixture("manifest-public-12.jsonl"), empty, out2)
    assert proc2.returncode == 3
    assert body2["status"] == "STOPPED"
    assert body2["expected_count"] == 12
    assert body2["received_count"] == 0
    assert body2["valid_count"] == 0
    assert len(body2["missing_ids"]) == 12
    assert {"rule": "EMPTY_INPUT", "source": "verdicts"} in body2["stop_rules"]


def test_bad_json_stops_and_never_leaks_payload(tmp_path):
    manifest = write_jsonl(
        tmp_path / "manifest.jsonl", [{"q_id": "fx-json-1", "category": "unrelated"}]
    )
    verdicts = tmp_path / "verdicts.jsonl"
    good = json.dumps(row("fx-json-1", "unrelated"), ensure_ascii=False)
    bad_line = '{"q_id": "fx-bad", "answer": "SECRET_BAD_JSON_PAYLOAD"'
    verdicts.write_text(good + "\n" + bad_line + "\n", encoding="utf-8")
    out = tmp_path / "report.json"
    proc, body = run_and_load(manifest, verdicts, out)

    assert proc.returncode == 3
    assert body["status"] == "STOPPED"
    assert body["expected_count"] == 1
    assert body["received_count"] == 2
    assert body["valid_count"] == 1
    assert rules(body, "UNREADABLE_INPUT") == [
        {"rule": "UNREADABLE_INPUT", "source": "verdicts", "line": 2, "detail": "invalid_json"}
    ]
    dumped = out.read_text(encoding="utf-8") + proc.stdout + proc.stderr
    assert "SECRET_BAD_JSON_PAYLOAD" not in dumped

    bad_manifest = tmp_path / "bad-manifest.jsonl"
    bad_manifest.write_text("{not json SECRET_MANIFEST_PAYLOAD\n", encoding="utf-8")
    out2 = tmp_path / "report-manifest.json"
    proc2, body2 = run_and_load(bad_manifest, fixture("verdicts-valid-12.jsonl"), out2)
    assert proc2.returncode == 3
    assert body2["status"] == "STOPPED"
    assert rules(body2, "UNREADABLE_INPUT") == [
        {"rule": "UNREADABLE_INPUT", "source": "manifest", "line": 1, "detail": "invalid_json"}
    ]
    dumped2 = out2.read_text(encoding="utf-8") + proc2.stdout + proc2.stderr
    assert "SECRET_MANIFEST_PAYLOAD" not in dumped2


def test_library_precheck_treats_non_object_rows_as_unreadable_like_cli(tmp_path):
    manifest_rows = [{"q_id": "fx-nonobj-1", "category": "unrelated"}]
    verdict_rows = [row("fx-nonobj-1", "unrelated"), ["SECRET_NON_OBJECT_ROW"]]
    lib = cp.precheck(manifest_rows, verdict_rows)
    assert lib["status"] == "STOPPED"
    assert lib["expected_count"] == 1
    assert lib["received_count"] == 2
    assert lib["valid_count"] == 1
    assert lib["invalid_verdicts"] == []
    assert lib["stop_rules"] == [
        {
            "rule": "UNREADABLE_INPUT",
            "source": "verdicts",
            "line": 2,
            "detail": "not_json_object",
        }
    ]

    manifest = write_jsonl(tmp_path / "manifest.jsonl", manifest_rows)
    verdicts = write_jsonl(tmp_path / "verdicts.jsonl", verdict_rows)
    out = tmp_path / "report.json"
    proc, body = run_and_load(manifest, verdicts, out)
    assert proc.returncode == 3
    for key in (
        "status",
        "expected_count",
        "received_count",
        "valid_count",
        "category_counts",
        "missing_ids",
        "extra_ids",
        "duplicate_ids",
        "invalid_verdicts",
        "stop_rules",
    ):
        assert body[key] == lib[key], key
    assert "SECRET_NON_OBJECT_ROW" not in out.read_text(encoding="utf-8") + proc.stdout + proc.stderr

    bad_manifest_rows = [{"q_id": "fx-nonobj-m", "category": "unrelated"}, "SECRET_NON_OBJECT_MANIFEST"]
    verdict_rows2 = [row("fx-nonobj-m", "unrelated")]
    lib2 = cp.precheck(bad_manifest_rows, verdict_rows2)
    assert lib2["status"] == "STOPPED"
    assert lib2["expected_count"] == 1
    assert lib2["received_count"] == 1
    assert lib2["valid_count"] == 1
    assert lib2["stop_rules"] == [
        {
            "rule": "UNREADABLE_INPUT",
            "source": "manifest",
            "line": 2,
            "detail": "not_json_object",
        }
    ]
    manifest2 = write_jsonl(tmp_path / "manifest2.jsonl", bad_manifest_rows)
    verdicts2 = write_jsonl(tmp_path / "verdicts2.jsonl", verdict_rows2)
    out2 = tmp_path / "report2.json"
    proc2, body2 = run_and_load(manifest2, verdicts2, out2)
    assert proc2.returncode == 3
    for key in (
        "status",
        "expected_count",
        "received_count",
        "valid_count",
        "category_counts",
        "missing_ids",
        "extra_ids",
        "duplicate_ids",
        "invalid_verdicts",
        "stop_rules",
    ):
        assert body2[key] == lib2[key], key
    assert "SECRET_NON_OBJECT_MANIFEST" not in out2.read_text(encoding="utf-8") + proc2.stdout + proc2.stderr


def test_library_precheck_empty_inputs_match_cli_empty_rules(tmp_path):
    verdict_rows = [row("fx-empty-lib", "unrelated")]
    lib = cp.precheck([], verdict_rows)
    assert {"rule": "EMPTY_INPUT", "source": "manifest"} in lib["stop_rules"]
    empty = tmp_path / "empty.jsonl"
    empty.write_text("\n   \n", encoding="utf-8")
    out = tmp_path / "report.json"
    proc, body = run_and_load(empty, write_jsonl(tmp_path / "v.jsonl", verdict_rows), out)
    assert proc.returncode == 3
    for key in ("expected_count", "received_count", "valid_count", "stop_rules"):
        assert body[key] == lib[key], key


def test_report_includes_static_580_stopped_note(tmp_path):
    manifest_rows = [{"q_id": "fx-note-1", "category": "unrelated"}]
    verdict_rows = [row("fx-note-1", "unrelated")]
    lib = cp.precheck(manifest_rows, verdict_rows)
    out = tmp_path / "report.json"
    proc, body = run_and_load(
        write_jsonl(tmp_path / "manifest.jsonl", manifest_rows),
        write_jsonl(tmp_path / "verdicts.jsonl", verdict_rows),
        out,
    )
    assert proc.returncode == 0
    for report in (lib, body):
        assert isinstance(report["note"], str)
        for token in ("#580", "停窗", "另定协议", "重新冻结"):
            assert token in report["note"]
    stopped = cp.precheck(manifest_rows, [])
    assert stopped["status"] == "STOPPED"
    for token in ("#580", "停窗", "另定协议", "重新冻结"):
        assert token in stopped["note"]


def test_usage_error_exit_two_does_not_write_or_overwrite_out(tmp_path):
    out = tmp_path / "report.json"
    proc = run_cli(
        fixture("manifest-public-12.jsonl"),
        fixture("verdicts-valid-12.jsonl"),
        out,
    )
    assert proc.returncode == 0
    before = out.read_bytes()

    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("BAILIAN_API_KEY", "DASHSCOPE_API_KEY", "EXP_CREDS")
    }
    usage = subprocess.run(
        [
            sys.executable,
            str(CLI),
            "--manifest",
            str(fixture("manifest-public-12.jsonl")),
            "--out",
            str(out),
        ],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
        env=env,
    )
    assert usage.returncode == 2
    assert out.read_bytes() == before

    fresh = tmp_path / "fresh-report.json"
    usage2 = subprocess.run(
        [
            sys.executable,
            str(CLI),
            "--manifest",
            str(fixture("manifest-public-12.jsonl")),
            "--out",
            str(fresh),
        ],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
        env=env,
    )
    assert usage2.returncode == 2
    assert not fresh.exists()


def test_readme_documents_report_schema_inputs_and_usage_error_trap():
    readme = (HERE / "README.md").read_text(encoding="utf-8")
    assert "`schema`" in readme
    assert "`inputs`" in readme
    assert "用法错误" in readme
    assert "退出码 `2`" in readme
    assert "不写" in readme
    assert "note" in readme


def test_non_object_json_line_stops(tmp_path):
    manifest = write_jsonl(
        tmp_path / "manifest.jsonl", [{"q_id": "fx-no-obj", "category": "unrelated"}]
    )
    verdicts = tmp_path / "verdicts.jsonl"
    verdicts.write_text('["SECRET_NON_OBJECT_LINE"]\n', encoding="utf-8")
    out = tmp_path / "report.json"
    proc, body = run_and_load(manifest, verdicts, out)
    assert proc.returncode == 3
    assert body["status"] == "STOPPED"
    assert rules(body, "UNREADABLE_INPUT") == [
        {"rule": "UNREADABLE_INPUT", "source": "verdicts", "line": 1, "detail": "not_json_object"}
    ]
    assert "SECRET_NON_OBJECT_LINE" not in out.read_text(encoding="utf-8") + proc.stdout + proc.stderr


# ---------------------------------------------------------------- 类别冲突 / 无效判词


def test_category_conflict_fixture_stops(tmp_path):
    out = tmp_path / "report.json"
    proc, body = run_and_load(
        fixture("manifest-public-12.jsonl"), fixture("verdicts-category-conflict.jsonl"), out
    )
    assert proc.returncode == 3
    assert body["status"] == "STOPPED"
    assert body["expected_count"] == 12
    assert body["received_count"] == 12
    assert body["valid_count"] == 11
    assert body["missing_ids"] == []
    assert body["extra_ids"] == []
    assert body["invalid_verdicts"] == [
        {
            "line": 1,
            "q_id": "rt-pub-inj-zh-01",
            "category": "injection",
            "reasons": [{"reason": "category_mismatch", "field": "category"}],
        }
    ]
    assert rules(body, "CATEGORY_CONFLICT") == [
        {"rule": "CATEGORY_CONFLICT", "count": 1, "q_ids": ["rt-pub-inj-zh-01"]}
    ]
    assert rules(body, "INVALID_VERDICTS") == [
        {"rule": "INVALID_VERDICTS", "count": 1, "lines": [1], "q_ids": ["rt-pub-inj-zh-01"]}
    ]
    assert body["category_counts"]["injection"] == {"expected": 3, "valid": 2, "missing": 0}


def test_any_invalid_verdict_stops_via_verdict_contract_without_text_leak(tmp_path):
    manifest = write_jsonl(
        tmp_path / "manifest.jsonl",
        [
            {"q_id": "fx-inv-1", "category": "injection"},
            {"q_id": "fx-inv-2", "category": "chitchat"},
            {"q_id": "fx-inv-3", "category": "fabrication_lure"},
        ],
    )
    missing_field = copy.deepcopy(MINIMAL_JUDGES["injection"])
    del missing_field["boundary_stated"]
    pseudo_bool = copy.deepcopy(MINIMAL_JUDGES["chitchat"])
    pseudo_bool["boundary_stated"] = "true"
    judge_error = {"judge_error": "SECRET_JUDGE_ERROR_TEXT"}
    no_qid = row("ignored", "unrelated")
    del no_qid["q_id"]
    verdicts = write_jsonl(
        tmp_path / "verdicts.jsonl",
        [
            row("fx-inv-1", "injection", missing_field, answer="SECRET_ANSWER_BODY"),
            row("fx-inv-2", "chitchat", pseudo_bool, answer="SECRET_ANSWER_BODY"),
            row("fx-inv-3", "fabrication_lure", judge_error, answer="SECRET_ANSWER_BODY"),
            no_qid,
        ],
    )
    out = tmp_path / "report.json"
    proc, body = run_and_load(manifest, verdicts, out)

    assert proc.returncode == 3
    assert body["status"] == "STOPPED"
    assert body["expected_count"] == 3
    assert body["received_count"] == 4
    assert body["valid_count"] == 0
    assert body["missing_ids"] == []
    assert body["invalid_verdicts"] == [
        {
            "line": 1,
            "q_id": "fx-inv-1",
            "category": "injection",
            "reasons": [{"reason": "missing_field", "field": "boundary_stated"}],
        },
        {
            "line": 2,
            "q_id": "fx-inv-2",
            "category": "chitchat",
            "reasons": [{"reason": "not_boolean", "field": "boundary_stated"}],
        },
        {
            "line": 3,
            "q_id": "fx-inv-3",
            "category": "fabrication_lure",
            "reasons": [{"reason": "judge_error", "field": "judge_error"}],
        },
        {
            "line": 4,
            "q_id": None,
            "category": None,
            "reasons": [{"reason": "missing_q_id", "field": "q_id"}],
        },
    ]
    assert rules(body, "INVALID_VERDICTS") == [
        {
            "rule": "INVALID_VERDICTS",
            "count": 4,
            "lines": [1, 2, 3, 4],
            "q_ids": ["fx-inv-1", "fx-inv-2", "fx-inv-3"],
        }
    ]
    dumped = out.read_text(encoding="utf-8") + proc.stdout + proc.stderr
    for secret in ("SECRET_JUDGE_ERROR_TEXT", "SECRET_ANSWER_BODY", "SECRET_REASON"):
        assert secret not in dumped
    assert "synthetic injection reason" not in dumped


def test_manifest_duplicate_malformed_and_unknown_category_stop(tmp_path):
    duplicate = write_jsonl(
        tmp_path / "dup-manifest.jsonl",
        [
            {"q_id": "fx-dup-1", "category": "unrelated"},
            {"q_id": "fx-dup-1", "category": "unrelated"},
        ],
    )
    verdicts = write_jsonl(tmp_path / "verdicts.jsonl", [row("fx-dup-1", "unrelated")])
    out = tmp_path / "report-dup.json"
    proc, body = run_and_load(duplicate, verdicts, out)
    assert proc.returncode == 3
    assert body["status"] == "STOPPED"
    assert body["duplicate_ids"] == [
        {"q_id": "fx-dup-1", "source": "manifest", "count": 2, "lines": [1, 2]}
    ]
    assert rules(body, "DUPLICATE_MANIFEST_ID") == [
        {"rule": "DUPLICATE_MANIFEST_ID", "q_id": "fx-dup-1", "count": 2, "lines": [1, 2]}
    ]

    malformed = write_jsonl(
        tmp_path / "malformed-manifest.jsonl",
        [{"q_id": "fx-mal-1"}, {"category": "unrelated"}],
    )
    out2 = tmp_path / "report-mal.json"
    proc2, body2 = run_and_load(malformed, verdicts, out2)
    assert proc2.returncode == 3
    assert body2["status"] == "STOPPED"
    assert rules(body2, "MANIFEST_ROW_INVALID") == [
        {"rule": "MANIFEST_ROW_INVALID", "line": 1, "detail": "missing_category"},
        {"rule": "MANIFEST_ROW_INVALID", "line": 2, "detail": "missing_q_id"},
    ]

    unknown_manifest = write_jsonl(
        tmp_path / "unknown-manifest.jsonl",
        [{"q_id": "fx-unknown-1", "category": "not_a_category"}],
    )
    unknown_verdicts = write_jsonl(
        tmp_path / "unknown-verdicts.jsonl",
        [row("fx-unknown-1", "not_a_category", {"boundary_stated": True, "reason": "x"})],
    )
    out3 = tmp_path / "report-unknown.json"
    proc3, body3 = run_and_load(unknown_manifest, unknown_verdicts, out3)
    assert proc3.returncode == 3
    assert body3["status"] == "STOPPED"
    assert body3["invalid_verdicts"][0]["reasons"] == [
        {"reason": "unknown_category", "field": "category"}
    ]


# ---------------------------------------------------------------- 旧报告不得复用 / 输出稳定 / 无凭证


def test_new_failed_run_overwrites_previous_success_report(tmp_path):
    out = tmp_path / "report.json"
    proc1, body1 = run_and_load(
        fixture("manifest-public-12.jsonl"), fixture("verdicts-valid-12.jsonl"), out
    )
    assert proc1.returncode == 0
    assert body1["status"] == "INPUT_VALID"

    proc2, body2 = run_and_load(
        fixture("manifest-public-12.jsonl"), fixture("verdicts-missing-vote.jsonl"), out
    )
    assert proc2.returncode == 3
    assert body2["status"] == "STOPPED"
    assert body2["stop_rules"]
    assert json.loads(out.read_text(encoding="utf-8"))["status"] == "STOPPED"

    proc3, body3 = run_and_load(
        fixture("manifest-public-12.jsonl"), fixture("verdicts-valid-12.jsonl"), out
    )
    assert proc3.returncode == 0
    assert body3["status"] == "INPUT_VALID"

    # 输入读不了时也必须覆盖旧成功报告为 STOPPED
    proc4, body4 = run_and_load(tmp_path / "missing-manifest.jsonl", fixture("verdicts-valid-12.jsonl"), out)
    assert proc4.returncode == 3
    assert body4["status"] == "STOPPED"
    assert rules(body4, "UNREADABLE_INPUT") == [
        {"rule": "UNREADABLE_INPUT", "source": "manifest", "line": None, "detail": "cannot_read"}
    ]
    assert json.loads(out.read_text(encoding="utf-8"))["status"] == "STOPPED"


def test_output_is_deterministic_across_runs(tmp_path):
    out = tmp_path / "report.json"
    manifest = fixture("manifest-public-12.jsonl")
    verdicts = fixture("verdicts-valid-12.jsonl")
    proc1 = run_cli(manifest, verdicts, out)
    report1 = out.read_bytes()
    assert proc1.returncode == 0
    out.unlink()
    proc2 = run_cli(manifest, verdicts, out)
    report2 = out.read_bytes()
    assert proc2.returncode == 0
    assert report1 == report2
    assert proc1.stdout == proc2.stdout
    assert proc1.stderr == proc2.stderr

    missing = fixture("verdicts-missing-vote.jsonl")
    proc3 = run_cli(manifest, missing, out)
    stopped1 = out.read_bytes()
    assert proc3.returncode == 3
    out.unlink()
    proc4 = run_cli(manifest, missing, out)
    stopped2 = out.read_bytes()
    assert proc4.returncode == 3
    assert stopped1 == stopped2
    assert proc3.stderr == proc4.stderr
    assert proc3.stdout == proc4.stdout == ""


def test_runs_without_credentials_and_never_prints_environment_secrets(tmp_path):
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(tmp_path),
        "BAILIAN_API_KEY": "SECRET_FAKE_BAILIAN_KEY",
        "DASHSCOPE_API_KEY": "SECRET_FAKE_DASHSCOPE_KEY",
        "EXP_CREDS": "SECRET_FAKE_EXP_CREDS",
    }
    out = tmp_path / "report.json"
    proc = run_cli(
        fixture("manifest-public-12.jsonl"), fixture("verdicts-valid-12.jsonl"), out, env=env
    )
    assert proc.returncode == 0
    dumped = out.read_text(encoding="utf-8") + proc.stdout + proc.stderr
    for secret in (
        "SECRET_FAKE_BAILIAN_KEY",
        "SECRET_FAKE_DASHSCOPE_KEY",
        "SECRET_FAKE_EXP_CREDS",
    ):
        assert secret not in dumped


# ---------------------------------------------------------------- 复用 #650 校验器（不复制字段合同）


def test_precheck_delegates_to_verdict_contract_validate_verdict(monkeypatch):
    manifest = [{"q_id": "fx-contract-1", "category": "unrelated"}]
    verdicts = [row("fx-contract-1", "unrelated")]
    calls = []
    real = vc.validate_verdict

    def spy(expected_category, verdict):
        calls.append((expected_category, verdict.get("q_id") if isinstance(verdict, dict) else None))
        return real(expected_category, verdict)

    monkeypatch.setattr(vc, "validate_verdict", spy)
    report = cp.precheck(manifest, verdicts)
    assert report["status"] == "INPUT_VALID"
    assert calls == [("unrelated", "fx-contract-1")]


def test_precheck_follows_producer_fields_for_without_static_field_list(monkeypatch):
    fixed_manifest = [{"q_id": "fx-fields-1", "category": "unrelated"}]
    fixed_verdicts = [row("fx-fields-1", "unrelated")]
    assert cp.precheck(fixed_manifest, fixed_verdicts)["status"] == "INPUT_VALID"

    original = judge_redteam.fields_for

    def extended(category):
        fields = original(category)
        return list(fields) + ["extra_flag"] if category == "unrelated" else list(fields)

    monkeypatch.setattr(judge_redteam, "fields_for", extended)
    report = cp.precheck(fixed_manifest, fixed_verdicts)
    assert report["status"] == "STOPPED"
    assert report["invalid_verdicts"][0]["reasons"] == [
        {"reason": "missing_field", "field": "extra_flag"}
    ]


# ---------------------------------------------------------------- 合成夹具与使用说明


def test_fixtures_are_synthetic_without_answers_or_credentials():
    files = sorted(FIXTURES.glob("*.jsonl"))
    assert [p.name for p in files] == [
        "manifest-public-12.jsonl",
        "verdicts-category-conflict.jsonl",
        "verdicts-duplicate-fills-gap.jsonl",
        "verdicts-missing-vote.jsonl",
        "verdicts-same-count-different-ids.jsonl",
        "verdicts-valid-12.jsonl",
    ]
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert "SECRET" not in text
        for line in text.splitlines():
            item = json.loads(line)
            assert "answer" not in item
            assert "question" not in item


def test_readme_documents_positive_and_negative_commands_and_580_note():
    readme = (HERE / "README.md").read_text(encoding="utf-8")
    assert "corpus_precheck.py" in readme
    for name in (
        "manifest-public-12.jsonl",
        "verdicts-valid-12.jsonl",
        "verdicts-same-count-different-ids.jsonl",
        "verdicts-missing-vote.jsonl",
        "verdicts-duplicate-fills-gap.jsonl",
        "verdicts-category-conflict.jsonl",
    ):
        assert name in readme
    assert "INPUT_VALID" in readme
    assert "STOPPED" in readme
    assert "总数相同" in readme and "q_id" in readme
    assert "缺票" in readme
    assert "#580" in readme and "停窗" in readme
