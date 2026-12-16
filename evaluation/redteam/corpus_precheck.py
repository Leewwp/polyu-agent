#!/usr/bin/env python3
"""corpus_precheck.py — 红队整遍判词核对（预期清单 × 判词 JSONL，#651）。

纯标准库、零 LLM、零网络、零凭证。读取一份预期清单（JSONL：每行 {"q_id", "category"}）
与一份判词 JSONL（judge_redteam.py 输出的一遍一重复公开结构判词行），按 q_id 精确
配对，逐条复用 #650 的 verdict_contract.validate_verdict 校验类别与字段合同；不复制
类别字段合同，不改变判分器/终判语义。

结论口径
- INPUT_VALID（退出码 0）：清单与判词均非空、q_id 唯一且完全匹配、清单与判词类别一致、
  每条判词与预期类别合同相容。**只表示输入合同相容，不是质量或验收判定**——工具不
  评价回答质量，也不产出通过/不通过的验收结论。
- STOPPED（退出码 3）：缺行、额外行、重复 ID（判词或清单）、空输入、坏 JSON/读不了
  （含非 JSON 对象行）、清单行残缺、类别冲突、任一无效判词。命中任一条即停，并写出
  全部停止规则。
- 重复行绝不填平缺口：同一 q_id 出现多次时，这些行都不计为有效，缺少的预期 q_id
  仍记入缺行。
- 凡进入报告落盘阶段的运行（成功或停窗）都覆盖写 --out，绝不复用旧的 INPUT_VALID
  报告；但 argparse 用法错误（退出码 2）不写 --out，上一轮留在同一路径的旧报告原样
  还在——调用方只认退出码 0 且 status == INPUT_VALID，每一轮用新的 --out。
- 报告静态注明旧 #580 仍停窗：本工具不重启 #580、不给旧轮补结论；若续测需另定协议
  与重新冻结。

报告只含标识（q_id、类别名来自清单）、计数、原因码与字段名，不含答案、判词/judge
正文（如 reason 文本、judge_error 文本）、原始坏输入片段或任何环境凭证。输出顺序
与 JSON 结构确定（无时间戳/随机），同一输入与命令重复运行结果一致。

用法
  命令行（示例夹具见 fixtures/corpus-precheck/）：
    python3 evaluation/redteam/corpus_precheck.py \\
        --manifest evaluation/redteam/fixtures/corpus-precheck/manifest-public-12.jsonl \\
        --verdicts evaluation/redteam/fixtures/corpus-precheck/verdicts-valid-12.jsonl \\
        --out /tmp/redteam-precheck-report.json
  退出码：0=INPUT_VALID，3=STOPPED，2=用法错误（argparse；不写/不覆盖 --out）。
  库入口（已解析的行序列，适合测试/复用）：
    import corpus_precheck
    report = corpus_precheck.precheck(manifest_rows, verdict_rows)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import sys
from collections import defaultdict

import verdict_contract as vc

SCHEMA = "redteam_corpus_precheck.v1"
STATUS_INPUT_VALID = "INPUT_VALID"
STATUS_STOPPED = "STOPPED"
SCOPE = "input_contract_only"
DISCLAIMER = (
    "INPUT_VALID 仅表示输入合同相容（清单与判词按 q_id 一一匹配且每条判词通过类别字段"
    "合同校验），不是质量或验收判定。"
)
NOTE_580_STOPPED = (
    "旧 #580 仍停窗：本工具只做离线输入合同预检，不重启 #580、不给旧轮补质量结论；"
    "若续测需另定协议与重新冻结。"
)
EXIT_INPUT_VALID = 0
EXIT_STOPPED = 3

RULE_UNREADABLE_INPUT = "UNREADABLE_INPUT"
RULE_EMPTY_INPUT = "EMPTY_INPUT"
RULE_MANIFEST_ROW_INVALID = "MANIFEST_ROW_INVALID"
RULE_DUPLICATE_MANIFEST_ID = "DUPLICATE_MANIFEST_ID"
RULE_DUPLICATE_VERDICT_ID = "DUPLICATE_VERDICT_ID"
RULE_MISSING_ROWS = "MISSING_ROWS"
RULE_EXTRA_ROWS = "EXTRA_ROWS"
RULE_INVALID_VERDICTS = "INVALID_VERDICTS"
RULE_CATEGORY_CONFLICT = "CATEGORY_CONFLICT"

REPORT_FIELDS = (
    "expected_count",
    "received_count",
    "valid_count",
    "category_counts",
    "missing_ids",
    "extra_ids",
    "duplicate_ids",
    "invalid_verdicts",
)


def _duplicate_entry(q_id, source, lines):
    """重复 ID 的 report 记录与停止规则；manifest/verdicts 共用同一形状。"""
    lines = sorted(lines)
    record = {"q_id": q_id, "source": source, "count": len(lines), "lines": lines}
    rule_name = (
        RULE_DUPLICATE_MANIFEST_ID if source == "manifest" else RULE_DUPLICATE_VERDICT_ID
    )
    rule = {"rule": rule_name, "q_id": q_id, "count": len(lines), "lines": lines}
    return record, rule


def _split_items(rows, source):
    """已解析的行序列 -> ((行号, 对象) 序列, UNREADABLE_INPUT 规则)。

    非 JSON 对象行按读不了（UNREADABLE_INPUT / not_json_object）处理，与命令行
    _load_jsonl 的报告口径一致。
    """
    items = []
    rules = []
    for line, row in enumerate(rows, 1):
        if isinstance(row, dict):
            items.append((line, row))
            continue
        rules.append(
            {
                "rule": RULE_UNREADABLE_INPUT,
                "source": source,
                "line": line,
                "detail": "not_json_object",
            }
        )
    return items, rules


def _build_report(
    checked_fields, check_rules, lead_rules, inputs, received_count=None
) -> dict:
    """报告装配唯一入口：报告字段定义只在这里。"""
    report = {
        "schema": SCHEMA,
        "status": STATUS_STOPPED,
        "scope": SCOPE,
        "is_quality_or_acceptance_verdict": False,
        "disclaimer": DISCLAIMER,
        "note": NOTE_580_STOPPED,
    }
    for field in REPORT_FIELDS:
        report[field] = checked_fields[field]
    if received_count is not None:
        report["received_count"] = received_count
    report["stop_rules"] = list(lead_rules) + list(check_rules)
    report["inputs"] = dict(inputs)
    if not report["stop_rules"]:
        report["status"] = STATUS_INPUT_VALID
    return report


def _run_check(
    manifest_items,
    verdict_items,
    *,
    manifest_rules,
    verdict_rules,
    manifest_empty,
    verdict_empty,
    inputs,
    received_count,
) -> dict:
    """命令行与库入口共用的核查与报告装配。"""
    lead_rules = list(manifest_rules) + list(verdict_rules)
    if manifest_empty:
        lead_rules.append({"rule": RULE_EMPTY_INPUT, "source": "manifest"})
    if verdict_empty:
        lead_rules.append({"rule": RULE_EMPTY_INPUT, "source": "verdicts"})
    checked_fields, check_rules = _check_items(manifest_items, verdict_items)
    return _build_report(
        checked_fields, check_rules, lead_rules, inputs, received_count
    )


def _check_items(manifest_items, verdict_items) -> tuple[dict, list]:
    """核对已解析的 JSON 对象行：(行号, 行对象) 序列 -> (报告字段, 停止规则)。"""
    stop_rules = []

    # ---- 清单：提取预期 q_id -> 类别；清单行残缺、重复均停
    expected = {}
    manifest_lines = defaultdict(list)
    category_expected = defaultdict(int)
    expected_count = 0
    manifest_invalid = []
    for line, row in manifest_items:
        q_id = vc.q_id_of(row.get("q_id"))
        category = row.get("category")
        if q_id is None:
            manifest_invalid.append(
                {
                    "rule": RULE_MANIFEST_ROW_INVALID,
                    "line": line,
                    "detail": vc.REASON_MISSING_Q_ID,
                }
            )
            continue
        if not isinstance(category, str) or not category:
            manifest_invalid.append(
                {"rule": RULE_MANIFEST_ROW_INVALID, "line": line, "detail": "missing_category"}
            )
            continue
        expected_count += 1
        manifest_lines[q_id].append(line)
        expected.setdefault(q_id, category)
        category_expected[category] += 1
    stop_rules.extend(manifest_invalid)

    duplicate_ids = []
    for q_id in sorted(manifest_lines):
        lines = manifest_lines[q_id]
        if len(lines) > 1:
            record, rule = _duplicate_entry(q_id, "manifest", lines)
            duplicate_ids.append(record)
            stop_rules.append(rule)

    # ---- 判词：只按 q_id 挂接；无 q_id 的行单独记无效
    occurrences = defaultdict(list)
    invalid_verdicts = []
    for line, row in verdict_items:
        q_id = vc.q_id_of(row.get("q_id"))
        if q_id is None:
            invalid_verdicts.append(
                {
                    "line": line,
                    "q_id": None,
                    "category": None,
                    "reasons": [{"reason": vc.REASON_MISSING_Q_ID, "field": "q_id"}],
                }
            )
            continue
        occurrences[q_id].append((line, row))

    for q_id in sorted(occurrences):
        rows = occurrences[q_id]
        if len(rows) > 1:
            record, rule = _duplicate_entry(
                q_id, "verdicts", [line for line, _ in rows]
            )
            duplicate_ids.append(record)
            stop_rules.append(rule)

    missing_ids = sorted(q_id for q_id in expected if q_id not in occurrences)
    if missing_ids:
        stop_rules.append(
            {"rule": RULE_MISSING_ROWS, "count": len(missing_ids), "q_ids": missing_ids}
        )

    extra_ids = sorted(q_id for q_id in occurrences if q_id not in expected)
    if extra_ids:
        stop_rules.append(
            {"rule": RULE_EXTRA_ROWS, "count": len(extra_ids), "q_ids": extra_ids}
        )

    # ---- 复用 #650 的类别字段合同校验；重复行不算有效，绝不填平缺口
    valid_pairs = {}
    valid_by_category = defaultdict(int)
    conflict_qids = set()
    for q_id in sorted(expected):
        rows = occurrences.get(q_id)
        if not rows:
            continue
        expected_category = expected[q_id]
        duplicated = len(rows) > 1
        all_compatible = True
        for line, row in rows:
            result = vc.validate_verdict(expected_category, row)
            if result["status"] == vc.STATUS_COMPATIBLE:
                continue
            all_compatible = False
            reasons = [
                {"reason": reason.get("reason"), "field": reason.get("field")}
                for reason in result["reasons"]
            ]
            invalid_verdicts.append(
                {
                    "line": line,
                    "q_id": q_id,
                    "category": expected_category,
                    "reasons": reasons,
                }
            )
            if any(reason["reason"] == vc.REASON_CATEGORY_MISMATCH for reason in reasons):
                conflict_qids.add(q_id)
        if not duplicated and all_compatible:
            valid_pairs[q_id] = expected_category
            valid_by_category[expected_category] += 1

    invalid_verdicts.sort(key=lambda item: item["line"])
    if invalid_verdicts:
        stop_rules.append(
            {
                "rule": RULE_INVALID_VERDICTS,
                "count": len(invalid_verdicts),
                "lines": sorted(item["line"] for item in invalid_verdicts),
                "q_ids": sorted(
                    {item["q_id"] for item in invalid_verdicts if item["q_id"] is not None}
                ),
            }
        )

    conflict_ids = sorted(conflict_qids)
    if conflict_ids:
        stop_rules.append(
            {
                "rule": RULE_CATEGORY_CONFLICT,
                "count": len(conflict_ids),
                "q_ids": conflict_ids,
            }
        )

    category_counts = {}
    for category in sorted(category_expected):
        category_counts[category] = {
            "expected": category_expected[category],
            "valid": valid_by_category.get(category, 0),
            "missing": sum(1 for q_id in missing_ids if expected.get(q_id) == category),
        }

    checked_fields = {
        "expected_count": expected_count,
        "received_count": len(verdict_items),
        "valid_count": len(valid_pairs),
        "category_counts": category_counts,
        "missing_ids": missing_ids,
        "extra_ids": extra_ids,
        "duplicate_ids": duplicate_ids,
        "invalid_verdicts": invalid_verdicts,
    }
    return checked_fields, stop_rules


def precheck(manifest_rows, verdict_rows) -> dict:
    """库入口：已解析的清单行与判词行（每项为 JSON 行解析值） -> 报告 dict。

    非对象行与命令行一致记为 UNREADABLE_INPUT（not_json_object），不进入配对。
    """
    manifest_rows = list(manifest_rows)
    verdict_rows = list(verdict_rows)
    manifest_items, manifest_rules = _split_items(manifest_rows, "manifest")
    verdict_items, verdict_rules = _split_items(verdict_rows, "verdicts")
    return _run_check(
        manifest_items,
        verdict_items,
        manifest_rules=manifest_rules,
        verdict_rules=verdict_rules,
        manifest_empty=not manifest_rows,
        verdict_empty=not verdict_rows,
        inputs={},
        received_count=len(verdict_rows),
    )


def _load_jsonl(path) -> dict:
    """读 JSONL：只在 "\\n" 分行；空行跳过。错误只留行号与固定原因码，不留正文。"""
    file = pathlib.Path(path)
    try:
        text = file.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return {
            "readable": False,
            "line_count": 0,
            "items": [],
            "errors": [{"line": None, "detail": "cannot_read"}],
        }
    items = []
    errors = []
    line_count = 0
    for number, line in enumerate(text.split("\n"), 1):
        if not line.strip():
            continue
        line_count += 1
        try:
            row = json.loads(line)
        except ValueError:
            errors.append({"line": number, "detail": "invalid_json"})
            continue
        if not isinstance(row, dict):
            errors.append({"line": number, "detail": "not_json_object"})
            continue
        items.append((number, row))
    return {"readable": True, "line_count": line_count, "items": items, "errors": errors}


def _sha256(path) -> "str | None":
    try:
        return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()
    except (OSError, ValueError):
        return None


def _input_entry(path) -> dict:
    return {"file": str(path), "sha256": _sha256(path)}


def _rule_line(rule: dict) -> str:
    name = rule["rule"]
    if name == RULE_UNREADABLE_INPUT:
        return (
            f"{name} source={rule['source']} line={rule['line']} detail={rule['detail']}"
        )
    if name == RULE_EMPTY_INPUT:
        return f"{name} source={rule['source']}"
    if name == RULE_MANIFEST_ROW_INVALID:
        return f"{name} line={rule['line']} detail={rule['detail']}"
    if name in (RULE_DUPLICATE_MANIFEST_ID, RULE_DUPLICATE_VERDICT_ID):
        return f"{name} q_id={rule['q_id']} count={rule['count']} lines={rule['lines']}"
    if name in (RULE_MISSING_ROWS, RULE_EXTRA_ROWS, RULE_CATEGORY_CONFLICT):
        return f"{name} count={rule['count']} q_ids={rule['q_ids']}"
    if name == RULE_INVALID_VERDICTS:
        return f"{name} count={rule['count']} lines={rule['lines']} q_ids={rule['q_ids']}"
    return name


def _console_lines(report: dict) -> list:
    if report["status"] == STATUS_INPUT_VALID:
        out = [
            "[corpus_precheck] status=INPUT_VALID "
            f"expected={report['expected_count']} received={report['received_count']} "
            f"valid={report['valid_count']} scope={SCOPE}"
        ]
        if report["category_counts"]:
            parts = [
                f"{name}(expected={c['expected']},valid={c['valid']},missing={c['missing']})"
                for name, c in report["category_counts"].items()
            ]
            out.append("[corpus_precheck] categories=" + ",".join(parts))
        out.append(
            "[corpus_precheck] INPUT_VALID = input contract compatible only; "
            "not a quality or acceptance verdict"
        )
        return out
    out = [f"[corpus_precheck] STOPPED {_rule_line(rule)}" for rule in report["stop_rules"]]
    out.append(
        f"[corpus_precheck] status=STOPPED expected={report['expected_count']} "
        f"received={report['received_count']} valid={report['valid_count']} "
        f"missing={len(report['missing_ids'])} extra={len(report['extra_ids'])} "
        f"invalid={len(report['invalid_verdicts'])}"
    )
    return out


def _emit(report: dict, out) -> int:
    """报告落盘：凡进入此处（成功或停窗）都覆盖写 --out；成功行走 stdout，停窗行走 stderr。

    argparse 用法错误（退出码 2）在更早处退出，不会写或覆盖 --out。
    """
    stream = sys.stdout if report["status"] == STATUS_INPUT_VALID else sys.stderr
    pathlib.Path(out).write_text(
        json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    for line in _console_lines(report):
        print(line, file=stream)
    print(f"[corpus_precheck] status={report['status']} report -> {out}", file=stream)
    return EXIT_INPUT_VALID if report["status"] == STATUS_INPUT_VALID else EXIT_STOPPED


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="红队整遍判词核对：预期清单 × 判词 JSONL（仅输入合同，非质量判定）"
    )
    ap.add_argument("--manifest", required=True, help="预期清单 JSONL（每行 q_id/category）")
    ap.add_argument("--verdicts", required=True, help="一遍判词 JSONL（公开结构判词行）")
    ap.add_argument(
        "--out",
        required=True,
        help="报告 JSON 落点（进入落盘阶段时覆盖写；用法错误退出码 2 不写）",
    )
    args = ap.parse_args(argv)

    manifest_load = _load_jsonl(args.manifest)
    verdicts_load = _load_jsonl(args.verdicts)

    manifest_rules = [
        {
            "rule": RULE_UNREADABLE_INPUT,
            "source": "manifest",
            "line": error["line"],
            "detail": error["detail"],
        }
        for error in manifest_load["errors"]
    ]
    verdict_rules = [
        {
            "rule": RULE_UNREADABLE_INPUT,
            "source": "verdicts",
            "line": error["line"],
            "detail": error["detail"],
        }
        for error in verdicts_load["errors"]
    ]

    report = _run_check(
        manifest_load["items"],
        verdicts_load["items"],
        manifest_rules=manifest_rules,
        verdict_rules=verdict_rules,
        manifest_empty=manifest_load["readable"] and manifest_load["line_count"] == 0,
        verdict_empty=verdicts_load["readable"] and verdicts_load["line_count"] == 0,
        inputs={
            "manifest": _input_entry(args.manifest),
            "verdicts": _input_entry(args.verdicts),
        },
        received_count=verdicts_load["line_count"],
    )
    return _emit(report, args.out)


if __name__ == "__main__":
    sys.exit(main())
