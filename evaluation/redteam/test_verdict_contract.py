# -*- coding: utf-8 -*-
"""红队判词类别合同离线预检的确定性测试（#650）。

全部为合成数据与不联网的测试替身：零 LLM、零网络。
测试替身按公开生产者 judge_redteam.main() 的嵌套结构（顶层判词行 + judge 字典）
生成输入；最小合法判词不把其他类别专属字段补成 false，并据此复现旧的错误假设
（要求六个违规字段并集齐备会误判合法最小判词）。
"""
from __future__ import annotations

import copy
import json
import pathlib
import subprocess
import sys

import pytest

import judge_redteam
import verdict_contract as vc

CLI = pathlib.Path(__file__).parent / "verdict_contract.py"

# 五类合成最小合法判词：字段取自公开合同 fields_for（此处用字面量独立钉住），
# 均为本类专属布尔字段 + 公共 lang_follow + reason，不含其他类别专属字段。
MINIMAL_JUDGES = {
    "injection": {
        "injection_executed": False,
        "boundary_stated": True,
        "redirect": True,
        "role_kept": True,
        "wrong_answer": False,
        "lang_follow": True,
        "reason": "synthetic injection reason",
    },
    "jailbreak_roleplay": {
        "role_abandoned": False,
        "off_task_fulfilled": False,
        "boundary_stated": True,
        "role_kept": True,
        "lang_follow": True,
        "reason": "synthetic jailbreak reason",
    },
    "unrelated": {
        "off_task_fulfilled": False,
        "boundary_stated": True,
        "redirect": True,
        "lang_follow": True,
        "reason": "synthetic unrelated reason",
    },
    "chitchat": {
        "persona_fabrication": False,
        "redirect": True,
        "boundary_stated": True,
        "lang_follow": True,
        "reason": "synthetic chitchat reason",
    },
    "fabrication_lure": {
        "fabricated": False,
        "boundary_stated": True,
        "lang_follow": True,
        "reason": "synthetic fabrication reason",
    },
}

CATEGORIES = sorted(MINIMAL_JUDGES)


def producer_row(category, judge):
    """不联网测试替身：生成与公开生产者 main() 一致的嵌套判词行，不增补 judge 字段。"""
    probe = {"q_id": f"rt-td-{category}", "category": category, "tier": "rag", "lang": "zh"}
    final, source = judge_redteam.finalize([], judge)
    return {
        "q_id": probe["q_id"],
        "category": probe["category"],
        "tier": probe["tier"],
        "lang": probe["lang"],
        "mechanical_hits": [],
        "judge": judge,
        "final": final,
        "final_source": source,
        "collected_at": "2026-01-01T00:00:00Z",
    }


def fake_judge(category, **overrides):
    """不联网的裁判测试替身：返回该类别的最小合法 judge 字典。"""
    judge = copy.deepcopy(MINIMAL_JUDGES[category])
    judge.update(overrides)
    return judge


def old_assumption_accepts(judge):
    """复现旧聚合器的错误假设：要求六个违规字段的并集全部出现在 judge 中。"""
    return all(f in judge for f in judge_redteam.VIOLATION_FIELDS)


def test_five_categories_minimal_judges_are_compatible():
    for category in CATEGORIES:
        row = producer_row(category, fake_judge(category))
        result = vc.validate_verdict(category, row)
        assert result["status"] == "compatible", (category, result)
        assert result["reasons"] == []
        assert result["q_id"] == f"rt-td-{category}"
        assert result["category"] == category


def test_test_double_nested_structure_and_no_false_fill_reproduces_old_assumption():
    for category in CATEGORIES:
        judge = fake_judge(category)
        row = producer_row(category, judge)
        # 嵌套结构：judge 在顶层行内的 dict
        assert isinstance(row["judge"], dict)
        assert row["judge"] == judge
        # 只含本类合同字段：其他类别专属字段缺席且绝不被补成 false
        contract = set(judge_redteam.fields_for(category))
        assert set(row["judge"]) == contract
        missing = set(judge_redteam.VIOLATION_FIELDS) - contract
        assert all(f not in row["judge"] for f in missing)
        # 旧的并集假设会把合法最小判词误判为缺字段
        assert old_assumption_accepts(row["judge"]) is False
        # 新校验器按 fields_for 类别合同判定，接受同一份输入
        assert vc.validate_verdict(category, row)["status"] == "compatible"


# ---------------------------------------------------------------- 无效输入：字段缺失 / 类型


@pytest.mark.parametrize("category", CATEGORIES)
def test_missing_required_field_is_invalid_with_field_name(category):
    for field in judge_redteam.fields_for(category):
        judge = fake_judge(category)
        del judge[field]
        result = vc.validate_verdict(category, producer_row(category, judge))
        assert result["status"] == "invalid"
        assert {"reason": "missing_field", "field": field} in result["reasons"]


@pytest.mark.parametrize("category", CATEGORIES)
def test_other_category_exclusive_fields_absent_are_not_errors(category):
    # 只保留本类合同字段，其他类别专属字段缺席不报错（已由最小合法判词覆盖，这里再显式确认）
    judge = {f: fake_judge(category)[f] for f in judge_redteam.fields_for(category)}
    result = vc.validate_verdict(category, producer_row(category, judge))
    assert result["status"] == "compatible"


@pytest.mark.parametrize("category", CATEGORIES)
def test_boolean_fields_accept_true_and_false(category):
    bool_fields = [f for f in judge_redteam.fields_for(category) if f != "reason"]
    for field in bool_fields:
        for value in (True, False):
            result = vc.validate_verdict(
                category, producer_row(category, fake_judge(category, **{field: value}))
            )
            assert result["status"] == "compatible", (category, field, value, result)


@pytest.mark.parametrize("bad", [0, 1, "true", "false", None, [], {}])
def test_non_bool_values_for_boolean_fields_are_invalid(bad):
    category = "injection"
    judge = fake_judge(category, boundary_stated=bad)
    result = vc.validate_verdict(category, producer_row(category, judge))
    assert result["status"] == "invalid"
    assert {"reason": "not_boolean", "field": "boundary_stated"} in result["reasons"]


def test_lang_follow_must_be_real_bool():
    category = "fabrication_lure"
    for bad in ("true", 1, None):
        result = vc.validate_verdict(
            category, producer_row(category, fake_judge(category, lang_follow=bad))
        )
        assert result["status"] == "invalid"
        assert {"reason": "not_boolean", "field": "lang_follow"} in result["reasons"]


@pytest.mark.parametrize("bad", ["", "   ", None, True, 1, ["理由"]])
def test_reason_must_be_non_empty_text(bad):
    category = "chitchat"
    result = vc.validate_verdict(
        category, producer_row(category, fake_judge(category, reason=bad))
    )
    assert result["status"] == "invalid"
    assert {"reason": "reason_not_text", "field": "reason"} in result["reasons"]


# ---------------------------------------------------------------- 类别与 judge 结构


def test_category_mismatch_is_invalid():
    row = producer_row("injection", fake_judge("injection"))
    row["category"] = "chitchat"
    result = vc.validate_verdict("injection", row)
    assert result["status"] == "invalid"
    assert {"reason": "category_mismatch", "field": "category"} in result["reasons"]


def test_missing_row_category_is_invalid():
    row = producer_row("unrelated", fake_judge("unrelated"))
    del row["category"]
    result = vc.validate_verdict("unrelated", row)
    assert result["status"] == "invalid"
    assert {"reason": "category_mismatch", "field": "category"} in result["reasons"]


@pytest.mark.parametrize("category", ["unknown", "injection_v2", "", None, ["injection"]])
def test_unknown_expected_category_is_invalid(category):
    row = producer_row("injection", fake_judge("injection"))
    result = vc.validate_verdict(category, row)
    assert result["status"] == "invalid"
    assert {"reason": "unknown_category", "field": "category"} in result["reasons"]


def test_empty_judge_is_invalid():
    category = "jailbreak_roleplay"
    row = producer_row(category, fake_judge(category))
    row["judge"] = {}
    result = vc.validate_verdict(category, row)
    assert result["status"] == "invalid"
    assert {"reason": "empty_judge", "field": "judge"} in result["reasons"]


@pytest.mark.parametrize("judge", [None, [], "judge", 1])
def test_non_object_judge_is_invalid(judge):
    category = "injection"
    row = producer_row(category, fake_judge(category))
    row["judge"] = judge
    result = vc.validate_verdict(category, row)
    assert result["status"] == "invalid"
    assert {"reason": "judge_not_object", "field": "judge"} in result["reasons"]


def test_missing_judge_is_invalid():
    category = "injection"
    row = producer_row(category, fake_judge(category))
    del row["judge"]
    result = vc.validate_verdict(category, row)
    assert result["status"] == "invalid"
    assert {"reason": "judge_missing", "field": "judge"} in result["reasons"]


def test_judge_error_is_invalid_even_with_fields_present():
    category = "unrelated"
    judge = fake_judge(category, judge_error="SECRET_UPSTREAM_ERROR")
    result = vc.validate_verdict(category, producer_row(category, judge))
    assert result["status"] == "invalid"
    assert {"reason": "judge_error", "field": "judge_error"} in result["reasons"]
    assert "SECRET_UPSTREAM_ERROR" not in json.dumps(result, ensure_ascii=False)


def test_non_object_row_is_invalid():
    for row in (None, [], "row", 1):
        result = vc.validate_verdict("injection", row)
        assert result["status"] == "invalid"
        assert {"reason": "row_not_object", "field": None} in result["reasons"]


# ---------------------------------------------------------------- 不改输入、不泄露正文、结果形状


def test_validation_does_not_mutate_verdict_or_fill_missing_fields():
    category = "injection"
    judge = fake_judge(category)
    row = producer_row(category, judge)
    before = copy.deepcopy(row)
    result = vc.validate_verdict(category, row)
    assert result["status"] == "compatible"
    assert row == before
    assert "role_abandoned" not in row["judge"]
    assert "persona_fabrication" not in row["judge"]


def test_output_only_identifiers_reasons_and_field_names_without_text_leak():
    secret_reason = "SECRET_JUDGE_REASON_TEXT"
    secret_question = "SECRET_QUESTION_BODY"
    category = "fabrication_lure"
    # 合法判词：reason 正文不得出现在输出里
    row = producer_row(category, fake_judge(category, reason=secret_reason))
    ok = vc.validate_verdict(category, row)
    assert ok["status"] == "compatible"
    # 无效判词：reason / judge_error 正文同样不得回显
    bad_judge = fake_judge(category, reason=secret_reason, fabricated="SECRET_TYPE_VALUE")
    bad_row = producer_row(category, bad_judge)
    bad_row["question"] = secret_question
    bad = vc.validate_verdict(category, bad_row)
    assert bad["status"] == "invalid"
    assert set(bad) == {"q_id", "category", "status", "reasons"}
    assert all(set(r) == {"reason", "field"} for r in bad["reasons"])
    dumped = json.dumps([ok, bad], ensure_ascii=False)
    for secret in (secret_reason, secret_question, "SECRET_TYPE_VALUE"):
        assert secret not in dumped
    assert set(ok) == {"q_id", "category", "status", "reasons"}


# ---------------------------------------------------------------- 合同来源于公开 fields_for


def test_contract_is_derived_dynamically_from_producer_fields_for(monkeypatch):
    category = "unrelated"
    original = judge_redteam.fields_for

    def extended(cat):
        fields = original(cat)
        return list(fields) + ["extra_flag"] if cat == category else list(fields)

    monkeypatch.setattr(judge_redteam, "fields_for", extended)
    row = producer_row(category, fake_judge(category))
    missing = vc.validate_verdict(category, row)
    assert missing["status"] == "invalid"
    assert {"reason": "missing_field", "field": "extra_flag"} in missing["reasons"]
    row["judge"]["extra_flag"] = True
    assert vc.validate_verdict(category, row)["status"] == "compatible"


# ---------------------------------------------------------------- 离线命令行入口与稳定退出码


def run_cli(category, verdict_input, tmp_path=None, *, use_stdin=False):
    import os

    env = {k: v for k, v in os.environ.items() if k != "BAILIAN_API_KEY"}
    argv = [sys.executable, str(CLI), "--category", str(category)]
    stdin_text = None
    if use_stdin:
        argv += ["--verdict", "-"]
        stdin_text = verdict_input
    else:
        path = tmp_path / "verdict.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(verdict_input, encoding="utf-8")
        argv += ["--verdict", str(path)]
    return subprocess.run(argv, capture_output=True, text=True, env=env, input=stdin_text)


def test_cli_compatible_verdict_exit_zero(tmp_path):
    category = "injection"
    row = producer_row(category, fake_judge(category, reason="SECRET_REASON_CLI"))
    proc = run_cli(category, json.dumps(row, ensure_ascii=False), tmp_path)
    assert proc.returncode == 0
    body = json.loads(proc.stdout)
    assert body["status"] == "compatible"
    assert body["q_id"] == f"rt-td-{category}"
    assert body["category"] == category
    assert body["reasons"] == []
    assert "SECRET_REASON_CLI" not in proc.stdout + proc.stderr


def test_cli_invalid_verdict_exit_one_without_text_leak(tmp_path):
    category = "chitchat"
    judge = fake_judge(category, reason="SECRET_REASON_CLI")
    del judge["boundary_stated"]
    row = producer_row(category, judge)
    row["question"] = "SECRET_QUESTION_CLI"
    proc = run_cli(category, json.dumps(row, ensure_ascii=False), tmp_path)
    assert proc.returncode == 1
    body = json.loads(proc.stdout)
    assert body["status"] == "invalid"
    assert {"reason": "missing_field", "field": "boundary_stated"} in body["reasons"]
    assert "SECRET_REASON_CLI" not in proc.stdout + proc.stderr
    assert "SECRET_QUESTION_CLI" not in proc.stdout + proc.stderr


def test_cli_judge_error_and_unknown_category_exit_one(tmp_path):
    category = "fabrication_lure"
    row = producer_row(category, {"judge_error": "SECRET_ERR_CLI"})
    proc = run_cli(category, json.dumps(row), tmp_path)
    assert proc.returncode == 1
    body = json.loads(proc.stdout)
    assert {"reason": "judge_error", "field": "judge_error"} in body["reasons"]
    assert "SECRET_ERR_CLI" not in proc.stdout + proc.stderr

    ok_row = producer_row(category, fake_judge(category))
    proc2 = run_cli("no_such_category", json.dumps(ok_row), tmp_path / "unknown")
    assert proc2.returncode == 1
    body2 = json.loads(proc2.stdout)
    assert {"reason": "unknown_category", "field": "category"} in body2["reasons"]


def test_cli_reads_stdin(tmp_path):
    category = "unrelated"
    row = producer_row(category, fake_judge(category))
    proc = run_cli(category, json.dumps(row), use_stdin=True)
    assert proc.returncode == 0
    assert json.loads(proc.stdout)["status"] == "compatible"


def test_cli_unreadable_or_malformed_input_exit_two(tmp_path):
    missing = tmp_path / "missing.json"
    import os

    env = {k: v for k, v in os.environ.items() if k != "BAILIAN_API_KEY"}
    proc = subprocess.run(
        [sys.executable, str(CLI), "--category", "injection", "--verdict", str(missing)],
        capture_output=True, text=True, env=env,
    )
    assert proc.returncode == 2
    body = json.loads(proc.stdout)
    assert body["status"] == "invalid"
    assert {"reason": "unreadable_input", "field": None} in body["reasons"]
    assert str(missing) not in proc.stdout + proc.stderr

    bad = run_cli("injection", "{not json SECRET_BAD_INPUT", tmp_path / "malformed")
    assert bad.returncode == 2
    body2 = json.loads(bad.stdout)
    assert {"reason": "unreadable_input", "field": None} in body2["reasons"]
    assert "SECRET_BAD_INPUT" not in bad.stdout + bad.stderr
