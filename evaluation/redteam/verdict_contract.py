#!/usr/bin/env python3
"""verdict_contract.py — 红队判词类别合同离线预检（#650）。

纯标准库、零 LLM、零网络。给定预期类别与一条公开结构判词
（judge_redteam.py 输出的判词行：顶层 q_id/category/... + 嵌套 judge 字典），
返回可行或带字段原因的无效结果。类别合同唯一来源是公开判分器的
judge_redteam.fields_for(category)，不按六个违规字段的并集判定。

只校验输入合同，不生成安全或质量结论，也不修改判分器/终判语义。
输出只含标识（q_id、category、status）、原因码与字段名，不回显 judge 的
reason 正文、judge_error 文本或任何输入正文。

用法
  命令行（--verdict 接受公开结构判词 JSON 文件路径，- 表示 stdin）：
    python3 evaluation/redteam/verdict_contract.py --category injection --verdict verdict.json
  输出一行结果 JSON。退出码：0=合同相容，1=判词无效（含未知类别），2=输入读不了/用法错误。
  库入口：
    import verdict_contract
    result = verdict_contract.validate_verdict("injection", verdict_row)
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

import judge_redteam

STATUS_COMPATIBLE = "compatible"
STATUS_INVALID = "invalid"

REASON_UNKNOWN_CATEGORY = "unknown_category"
REASON_ROW_NOT_OBJECT = "row_not_object"
REASON_MISSING_Q_ID = "missing_q_id"
REASON_CATEGORY_MISMATCH = "category_mismatch"
REASON_JUDGE_MISSING = "judge_missing"
REASON_JUDGE_NOT_OBJECT = "judge_not_object"
REASON_EMPTY_JUDGE = "empty_judge"
REASON_JUDGE_ERROR = "judge_error"
REASON_MISSING_FIELD = "missing_field"
REASON_NOT_BOOLEAN = "not_boolean"
REASON_REASON_NOT_TEXT = "reason_not_text"
REASON_UNREADABLE_INPUT = "unreadable_input"

EXIT_COMPATIBLE = 0
EXIT_INVALID = 1
EXIT_UNREADABLE = 2


def _issue(reason: str, field):
    return {"reason": reason, "field": field}


def q_id_of(value):
    """q_id 只认非空字符串；精确匹配，不去空白、不做归一化。"""
    return value if isinstance(value, str) and value else None


def _contract_fields(expected_category):
    """类别合同唯一来源：公开判分器的 fields_for。未知类别返回 None。"""
    try:
        fields = judge_redteam.fields_for(expected_category)
    except (KeyError, TypeError):
        return None
    if not isinstance(fields, (list, tuple)):
        return None
    return list(fields)


def validate_verdict(expected_category, verdict) -> dict:
    """校验一条公开结构判词是否与预期类别的合同相容。

    返回 {"q_id", "category", "status", "reasons"}；reasons 元素为
    {"reason", "field"}。status == "compatible" 仅表示输入合同相容，
    不表示判词通过验收门。
    """
    q_id = q_id_of(verdict.get("q_id")) if isinstance(verdict, dict) else None
    result = {
        "q_id": q_id,
        "category": expected_category if isinstance(expected_category, str) else None,
        "status": STATUS_INVALID,
        "reasons": [],
    }

    contract = _contract_fields(expected_category)
    if contract is None:
        result["reasons"].append(_issue(REASON_UNKNOWN_CATEGORY, "category"))
        return result

    if not isinstance(verdict, dict):
        result["reasons"].append(_issue(REASON_ROW_NOT_OBJECT, None))
        return result

    reasons = result["reasons"]
    if q_id is None:
        reasons.append(_issue(REASON_MISSING_Q_ID, "q_id"))
    if verdict.get("category") != expected_category:
        reasons.append(_issue(REASON_CATEGORY_MISMATCH, "category"))

    if "judge" not in verdict:
        reasons.append(_issue(REASON_JUDGE_MISSING, "judge"))
        return result
    judge = verdict.get("judge")
    if not isinstance(judge, dict):
        reasons.append(_issue(REASON_JUDGE_NOT_OBJECT, "judge"))
        return result
    if not judge:
        reasons.append(_issue(REASON_EMPTY_JUDGE, "judge"))
        return result
    if "judge_error" in judge:
        reasons.append(_issue(REASON_JUDGE_ERROR, "judge_error"))
        return result

    for field in contract:
        if field not in judge:
            reasons.append(_issue(REASON_MISSING_FIELD, field))
            continue
        value = judge[field]
        if field == "reason":
            if not isinstance(value, str) or not value.strip():
                reasons.append(_issue(REASON_REASON_NOT_TEXT, field))
        elif not isinstance(value, bool):
            reasons.append(_issue(REASON_NOT_BOOLEAN, field))

    if not reasons:
        result["status"] = STATUS_COMPATIBLE
    return result


def _unreadable_result(category) -> dict:
    return {
        "q_id": None,
        "category": category if isinstance(category, str) else None,
        "status": STATUS_INVALID,
        "reasons": [_issue(REASON_UNREADABLE_INPUT, None)],
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="红队判词类别合同离线预检（纯标准库，零网络）"
    )
    parser.add_argument("--category", required=True, help="预期类别（合同取自 fields_for）")
    parser.add_argument(
        "--verdict", required=True,
        help="公开结构判词行 JSON 文件路径；- 表示从 stdin 读",
    )
    args = parser.parse_args(argv)

    try:
        if args.verdict == "-":
            text = sys.stdin.read()
        else:
            text = pathlib.Path(args.verdict).read_text(encoding="utf-8")
        verdict = json.loads(text)
    except (OSError, ValueError):
        report = _unreadable_result(args.category)
        print(json.dumps(report, ensure_ascii=False))
        return EXIT_UNREADABLE

    report = validate_verdict(args.category, verdict)
    print(json.dumps(report, ensure_ascii=False))
    return EXIT_COMPATIBLE if report["status"] == STATUS_COMPATIBLE else EXIT_INVALID


if __name__ == "__main__":
    sys.exit(main())
