#!/usr/bin/env python3
"""calibrate_judge_input.py — 评测集判分输入的受信日校准件出件与判分输入锁校验（#580 准备）。

只做输入合同：纯标准库、零 LLM、零网络、零数据库、零凭证；不产出质量或验收判定。

背景
- #580（知识库作答形态门轮）在评测集判分之前停窗，留下两处判分输入未决事项：评测检索漏斗
  端点 `/rag/eval` 要管理员角色、受信日校准件没有出件脚本且 R7 判分输入锁只认
  `strip_citations` 一种变换。本脚本补齐后者：从 `build_judge_input.py build` 产出的未校准
  判分输入件（`answer_transform=strip_citations`）逐行生成 RAGAS 读的 `-calib.jsonl`，并在
  离线 `lock-check` 里按登记的变换重算、核对判分输入锁。
- 旧 #580 仍停窗：本脚本不启动门轮、不发模型请求、不改默认行为；报告固定
  `scope=input_contract_only`、`is_quality_or_acceptance_verdict=false`。若续测须另立新合同、
  重新冻结基线/预算/停止条件。

受信日与变换（沿用仓库既有口径，不另造口径）
- 逐行受信日 = 该行 `collected_at` 的 HKT 日期（UTC+8）；跨日按行分组（输出行带
  `trusted_date`，`lock-check` 报告给 `trusted_dates` 计数）。
- 校准变换 = `strip_citations+strip_asof`：
  1. `strip_citations`：与 `research/gate-kb-evidence-20261125/build_judge_input.py` 及产品后端
     `CitationMarkup` 逐字相同的行内引用格式 `[N](#cite-M)` 整段删掉（N、M 为不带前导零的
     正整数；裸 `[N]`、`【N】` 不剥）。
  2. `strip_asof`：沿用 `research/gate-444b-20261112/calibrate_asof.py` 的剥法——按句号/感叹号/
     问号/英文标点/换行切句，只剥「同时含该行受信日期原文（`YYYY-MM-DD` 或 `YYYY年M月D日`）与
     as-of 标记词（`截至|as of|请以官方渠道|check the official website|信息截至`，忽略大小写）」
     的句子。其余句子原样保留。
- 校准件保留 `answer_raw` 不变，`answer` 为变换后的文本，并写
  `answer_transform="strip_citations+strip_asof"`、`trusted_date`、`asof_stripped`（剥掉的
  句子数）。`lock-check` 从 `answer_raw` + `collected_at` 重算，确保锁只接受登记过的变换。

用法
  # 未校准件 -> 受信日校准件（审计日志默认写 <out>.strip.log；--log 可改路径；只写计数/句子）
  python3 -I -B evaluation/calibrate_judge_input.py calibrate \\
      --input runs/off/ragas-input/ragas-input-off-p1.jsonl \\
      --out runs/off/ragas-input/ragas-input-off-p1-calib.jsonl

  # 判分输入锁离线校验（结果文件为同臂评测集采集件；报告 scope=input_contract_only）
  python3 -I -B evaluation/calibrate_judge_input.py lock-check \\
      --results runs/off/evalset/evalset-off-p1.jsonl \\
      --input runs/off/ragas-input/ragas-input-off-p1.jsonl \\
      --calib runs/off/ragas-input/ragas-input-off-p1-calib.jsonl \\
      --out /tmp/judge-input-lock-off-p1.json

  # 离线自测（合成夹具，零外部依赖）
  python3 -I -B evaluation/calibrate_judge_input.py selftest

退出码：0=成功/LOCK_OK；2=用法错误或 calibrate 的输入不合约（不写输出件）；3=lock-check 停（STOPPED）。
报告只含标识（q_id、字段名、规则码）、计数、文件路径与 sha256，不含题面、答案或句子正文。
"""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import hashlib
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_STOPPED = 3

HKT = dt.timezone(dt.timedelta(hours=8))

# 与 build_judge_input.py / CitationMarkup.java 相同的规范引用标记格式；裸 [N] / 【N】 不剥。
CITATION = re.compile(r"\[[1-9]\d*\]\(#cite-[1-9]\d*\)")
# 与 research/gate-444b-20261112/calibrate_asof.py 相同的切句与 as-of 标记词。
SENTENCE_SPLIT = re.compile(r"(?<=[。！？.!?\n])")
ASOF_MARKER = re.compile(
    r"(截至|as of|请以官方渠道|check the official website|信息截至)", re.I
)

TRANSFORM_STRIP = "strip_citations"
TRANSFORM_CALIB = "strip_citations+strip_asof"
REGISTERED_TRANSFORMS = (TRANSFORM_STRIP, TRANSFORM_CALIB)

REPORT_SCHEMA = "judge_input_lock_report.v1"
SCOPE = "input_contract_only"
DISCLAIMER = (
    "LOCK_OK 仅表示判分输入件及其受信日校准件与同臂采集记录在锁键上一致、"
    "answer 可由登记的 answer_transform 从 answer_raw 重算，不是质量或验收判定。"
)
NOTE_580_STOPPED = (
    "旧 #580 仍停窗：本工具只做离线判分输入合同校验，不启动门轮、不发模型请求、"
    "不改默认行为，也不给旧轮补质量结论；若续测须另立新合同并重新冻结。"
)

LOCK_KEYS = ("q_id", "task_id", "collected_at")
RAW_KEY = "answer_raw"
JUDGE_KEY = "answer"
TRANSFORM_KEY = "answer_transform"


class CalibrationInputError(Exception):
    """calibrate 输入不合约（退出码 2，不写输出件）。"""

    def __init__(self, code, detail=""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


class InputReadError(Exception):
    """lock-check 输入读不了（记入报告，退出码 3）。"""


def strip_citations(text):
    """剥规范行内引用标记，不碰其他字符；None 当空串。"""
    return CITATION.sub("", text or "")


def hkt_date(collected_at):
    """collected_at（带时区的 ISO-8601）-> HKT 日期 YYYY-MM-DD。"""
    if not isinstance(collected_at, str) or not collected_at.strip():
        raise ValueError("missing collected_at")
    value = collected_at.strip()
    if value.endswith(("Z", "z")):
        value = value[:-1] + "+00:00"
    parsed = dt.datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("collected_at must include timezone offset")
    return parsed.astimezone(HKT).date().isoformat()


def strip_asof(answer, trusted_date):
    """按既有 calibrate_asof.py 口径剥 as-of 句子；返回 (新文本, 被剥句子列表)。"""
    if not answer:
        return answer, []
    year, month, day = trusted_date.split("-")
    variants = {trusted_date, f"{year}年{int(month)}月{int(day)}日"}
    kept, stripped = [], []
    for sentence in SENTENCE_SPLIT.split(answer):
        if any(v in sentence for v in variants) and ASOF_MARKER.search(sentence):
            stripped.append(sentence)
        else:
            kept.append(sentence)
    return "".join(kept), stripped


def apply_transform(answer_raw, transform, collected_at):
    """按登记变换从 answer_raw 重算 answer；返回 (answer, meta)。未知变换抛 ValueError。"""
    stripped = strip_citations(answer_raw)
    if transform == TRANSFORM_STRIP:
        return stripped, {}
    if transform == TRANSFORM_CALIB:
        trusted_date = hkt_date(collected_at)
        answer, sentences = strip_asof(stripped, trusted_date)
        return answer, {"trusted_date": trusted_date, "asof_stripped": len(sentences)}
    raise ValueError(f"unregistered answer_transform: {transform!r}")


def calibrate_rows(rows):
    """未校准判分输入行 -> (校准行列表, 审计日志行列表)。输入不合约抛 CalibrationInputError。"""
    if not rows:
        raise CalibrationInputError("EMPTY_INPUT", "no rows")
    out, log_rows, seen = [], [], set()
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise CalibrationInputError("ROW_NOT_OBJECT", f"line {index}")
        q_id = row.get("q_id")
        if not isinstance(q_id, str) or not q_id:
            raise CalibrationInputError("MISSING_Q_ID", f"line {index}")
        if q_id in seen:
            raise CalibrationInputError("DUPLICATE_Q_ID", q_id)
        seen.add(q_id)
        raw = row.get(RAW_KEY)
        answer = row.get(JUDGE_KEY)
        if not isinstance(raw, str) or not isinstance(answer, str):
            raise CalibrationInputError("ANSWER_FIELD_TYPE", q_id)
        transform = row.get(TRANSFORM_KEY)
        if transform not in (None, TRANSFORM_STRIP):
            raise CalibrationInputError("INPUT_TRANSFORM_UNEXPECTED", q_id)
        if answer != strip_citations(raw):
            raise CalibrationInputError("INPUT_NOT_CANONICAL_UNCALIBRATED", q_id)
        try:
            trusted_date = hkt_date(row.get("collected_at"))
        except ValueError as exc:
            raise CalibrationInputError("BAD_COLLECTED_AT", f"{q_id}: {exc}") from exc
        calibrated, sentences = strip_asof(answer, trusted_date)
        new_row = copy.deepcopy(row)
        new_row[JUDGE_KEY] = calibrated
        new_row[TRANSFORM_KEY] = TRANSFORM_CALIB
        new_row["trusted_date"] = trusted_date
        new_row["asof_stripped"] = len(sentences)
        out.append(new_row)
        if sentences:
            log_rows.append(
                {
                    "q_id": q_id,
                    "trusted_date": trusted_date,
                    "n": len(sentences),
                    "sentences": sentences,
                }
            )
    return out, log_rows


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_jsonl(path):
    """读 JSONL 为对象行列表；读不了或非对象行抛 InputReadError（带行号）。"""
    try:
        text = pathlib.Path(path).read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        raise InputReadError("UNREADABLE_INPUT") from exc
    rows = []
    for line_no, line in enumerate(text.split("\n"), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise InputReadError("UNREADABLE_INPUT") from exc
        if not isinstance(row, dict):
            raise InputReadError("UNREADABLE_INPUT")
        rows.append((line_no, row))
    return rows


def _norm(value):
    return "" if value is None else value


def _lock_view(row, is_collection=False):
    view = {}
    for key in LOCK_KEYS:
        view[key] = _norm(row.get(key))
    # 采集行没有 answer_raw 键：输入行的 answer_raw 对的是采集行的 answer 原文
    view[RAW_KEY] = _norm(row.get("answer") if is_collection else row.get(RAW_KEY))
    return view


def check_lock_rows(results_rows, input_rows, calib_rows):
    """纯函数版判分输入锁：行列表为 [(line_no, row)]；返回 problems 列表与统计。"""
    problems = []
    counts = {
        "results_tech_ok": 0,
        "expected_q_ids": 0,
        "input_rows": len(input_rows),
        "calib_rows": len(calib_rows),
        "valid_input_rows": 0,
        "valid_calib_rows": 0,
        "transform_counts": {},
        "trusted_dates": {},
    }
    collected = {}
    for line_no, row in results_rows:
        if row.get("face", "evalset") != "evalset" or row.get("tech_ok") is not True:
            continue
        q_id = row.get("q_id")
        if not isinstance(q_id, str) or not q_id:
            problems.append(
                {"rule": "R7_RESULT_ROW_INVALID", "line": line_no, "field": "q_id"}
            )
            continue
        if q_id in collected:
            problems.append({"rule": "R7_RESULTS_DUPLICATE", "q_id": q_id, "line": line_no})
            continue
        collected[q_id] = row
    counts["results_tech_ok"] = len(collected)
    counts["expected_q_ids"] = len(collected)
    if not collected:
        problems.append({"rule": "R7_RESULTS_EMPTY"})

    faces = (
        ("input", input_rows, TRANSFORM_STRIP, "valid_input_rows"),
        ("calib", calib_rows, TRANSFORM_CALIB, "valid_calib_rows"),
    )
    for face, rows, expected_transform, valid_key in faces:
        if not rows:
            problems.append({"rule": "R7_INPUT_EMPTY", "file": face})
            continue
        seen = set()
        valid = 0
        for line_no, row in rows:
            q_id = row.get("q_id")
            if not isinstance(q_id, str) or not q_id:
                problems.append({"rule": "R7_MISSING_Q_ID", "file": face, "line": line_no})
                continue
            if q_id in seen:
                problems.append(
                    {"rule": "R7_INPUT_DUPLICATE", "file": face, "q_id": q_id, "line": line_no}
                )
                continue
            seen.add(q_id)
            source = collected.get(q_id)
            if source is None:
                problems.append(
                    {"rule": "R7_Q_ID_NOT_COLLECTED", "file": face, "q_id": q_id, "line": line_no}
                )
                continue
            row_problems = []
            diff = [
                key
                for key in (*LOCK_KEYS, RAW_KEY)
                if _lock_view(row)[key] != _lock_view(source, is_collection=True)[key]
            ]
            if diff:
                row_problems.append(
                    {
                        "rule": "R7_ROW_MISMATCH",
                        "file": face,
                        "q_id": q_id,
                        "line": line_no,
                        "fields": diff,
                    }
                )
            transform = row.get(TRANSFORM_KEY)
            if transform not in REGISTERED_TRANSFORMS:
                row_problems.append(
                    {
                        "rule": "R7_TRANSFORM_UNREGISTERED",
                        "file": face,
                        "q_id": q_id,
                        "line": line_no,
                        "field": TRANSFORM_KEY,
                    }
                )
            elif transform != expected_transform:
                row_problems.append(
                    {
                        "rule": "R7_TRANSFORM_MISMATCH",
                        "file": face,
                        "q_id": q_id,
                        "line": line_no,
                        "field": TRANSFORM_KEY,
                    }
                )
            else:
                try:
                    expected_answer, meta = apply_transform(
                        row.get(RAW_KEY), transform, row.get("collected_at")
                    )
                except (TypeError, ValueError):
                    expected_answer, meta = None, {}
                    row_problems.append(
                        {
                            "rule": "R7_TRANSFORM_RECOMPUTE_FAILED",
                            "file": face,
                            "q_id": q_id,
                            "line": line_no,
                            "field": "collected_at",
                        }
                    )
                if expected_answer is not None:
                    if row.get(JUDGE_KEY) != expected_answer:
                        row_problems.append(
                            {
                                "rule": "R7_ANSWER_TRANSFORM",
                                "file": face,
                                "q_id": q_id,
                                "line": line_no,
                                "field": JUDGE_KEY,
                            }
                        )
                    if transform == TRANSFORM_CALIB:
                        if row.get("trusted_date") != meta.get("trusted_date"):
                            row_problems.append(
                                {
                                    "rule": "R7_TRUSTED_DATE",
                                    "file": face,
                                    "q_id": q_id,
                                    "line": line_no,
                                    "field": "trusted_date",
                                }
                            )
                        if row.get("asof_stripped") != meta.get("asof_stripped"):
                            row_problems.append(
                                {
                                    "rule": "R7_ASOF_COUNT",
                                    "file": face,
                                    "q_id": q_id,
                                    "line": line_no,
                                    "field": "asof_stripped",
                                }
                            )
            if row_problems:
                problems.extend(row_problems)
            else:
                valid += 1
            if transform in REGISTERED_TRANSFORMS:
                counts["transform_counts"][transform] = (
                    counts["transform_counts"].get(transform, 0) + 1
                )
            if transform == TRANSFORM_CALIB and isinstance(row.get("collected_at"), str):
                try:
                    date = hkt_date(row["collected_at"])
                except ValueError:
                    pass
                else:
                    counts["trusted_dates"][date] = counts["trusted_dates"].get(date, 0) + 1
        counts[valid_key] = valid
        missing = sorted(set(collected) - seen)
        if missing:
            problems.append({"rule": "R7_Q_ID_SET", "file": face, "missing_q_ids": missing})
    return problems, counts


def _input_entry(name, path):
    p = pathlib.Path(path)
    entry = {"name": name, "path": str(p)}
    try:
        entry["sha256"] = _sha256_file(p)
    except OSError:
        entry["sha256"] = None
    return entry


def lock_report(results_path, input_path, calib_path):
    """装配确定性报告（不含答案、句子正文或时间戳）。"""
    inputs = [
        _input_entry("results", results_path),
        _input_entry("input", input_path),
        _input_entry("calib", calib_path),
    ]
    problems = []
    counts = {}
    try:
        results_rows = _load_jsonl(results_path)
        input_rows = _load_jsonl(input_path)
        calib_rows = _load_jsonl(calib_path)
    except InputReadError:
        problems = [{"rule": "UNREADABLE_INPUT"}]
    else:
        problems, counts = check_lock_rows(results_rows, input_rows, calib_rows)
    report = {
        "schema": REPORT_SCHEMA,
        "status": "LOCK_OK" if not problems else "STOPPED",
        "scope": SCOPE,
        "is_quality_or_acceptance_verdict": False,
        "disclaimer": DISCLAIMER,
        "note": NOTE_580_STOPPED,
        "registered_transforms": list(REGISTERED_TRANSFORMS),
        "counts": counts,
        "stop_rules": problems,
        "inputs": inputs,
    }
    return report


def write_json(path, obj):
    pathlib.Path(path).write_text(
        json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def cmd_calibrate(args):
    try:
        rows = [row for _, row in _load_jsonl(args.input)]
    except InputReadError:
        print("[calib] 输入读不了（不是 JSONL 对象行）", file=sys.stderr)
        return EXIT_USAGE
    try:
        out_rows, log_rows = calibrate_rows(rows)
    except CalibrationInputError as exc:
        print(f"[calib] 拒绝：{exc.code} {exc.detail}".rstrip(), file=sys.stderr)
        return EXIT_USAGE
    out_path = pathlib.Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as fh:
        for row in out_rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    log_path = pathlib.Path(args.log) if args.log else pathlib.Path(str(out_path) + ".strip.log")
    with log_path.open("w", encoding="utf-8") as fh:
        for entry in log_rows:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    stripped = sum(r["asof_stripped"] for r in out_rows)
    print(
        f"[calib] rows={len(out_rows)} asof_stripped={stripped} "
        f"rows_with_stripped={len(log_rows)} transform={TRANSFORM_CALIB} "
        f"-> {out_path} (log={log_path})"
    )
    return EXIT_OK


def cmd_lock_check(args):
    report = lock_report(args.results, args.input, args.calib)
    write_json(args.out, report)
    icon = "OK" if report["status"] == "LOCK_OK" else "STOPPED"
    print(
        f"[lock] status={report['status']} scope={report['scope']} "
        f"problems={len(report['stop_rules'])} -> {args.out}"
    )
    return EXIT_OK if report["status"] == "LOCK_OK" else EXIT_STOPPED


def selftest():
    failures = []
    checks = [0]

    def check(name, cond):
        checks[0] += 1
        if not cond:
            failures.append(name)

    # 1) HKT 日期换算（跨 UTC 日界按 HKT）
    check("date.utc_day_crosses", hkt_date("2026-11-28T23:30:00+00:00") == "2026-11-29")
    check("date.utc_1659", hkt_date("2026-11-28T15:59:59Z") == "2026-11-28")
    check("date.hkt_offset", hkt_date("2026-11-28T03:09:11.173+08:00") == "2026-11-28")
    try:
        hkt_date("2026-11-28T03:09:11")
        check("date.naive_refused", False)
    except ValueError:
        check("date.naive_refused", True)

    # 2) 剥引用标记 + 剥 as-of 句子（沿用既有口径）
    raw = "学费按学分计。[1](#cite-1) 信息截至 2026-11-28，请以官方渠道为准。开放时间见下文[2](#cite-2)。"
    answer, meta = apply_transform(raw, TRANSFORM_CALIB, "2026-11-28T03:09:11+08:00")
    check(
        "transform.calib_basic",
        answer == "学费按学分计。开放时间见下文。"
        and meta == {"trusted_date": "2026-11-28", "asof_stripped": 1},
    )
    check("transform.en_asof", strip_asof("Hours as of 2026-11-28. Keep.", "2026-11-28")[0] == " Keep.")
    check(
        "transform.zh_date_variant",
        strip_asof("截至 2026年11月28日 有效。保留。", "2026-11-28")[0] == "保留。",
    )
    check(
        "transform.date_only_kept",
        strip_asof("日期是 2026-11-28。", "2026-11-28")[0] == "日期是 2026-11-28。",
    )
    check(
        "transform.marker_only_kept",
        strip_asof("请以官方渠道为准。", "2026-11-28")[0] == "请以官方渠道为准。",
    )
    check("transform.bare_marker_kept", strip_citations("裸 [1] 与 【2】") == "裸 [1] 与 【2】")
    check("transform.strip_only", apply_transform("a[3](#cite-9)b", TRANSFORM_STRIP, "bad")[0] == "ab")

    # 3) 合成夹具（零真实题面/答案）
    gold = [
        {"q_id": "fx-1", "question": "synthetic one"},
        {"q_id": "fx-2", "question": "synthetic two"},
    ]
    results = [
        {"q_id": "fx-1", "face": "evalset", "tech_ok": True, "task_id": "t-1",
         "collected_at": "2026-11-28T03:09:11+08:00", "answer": raw},
        {"q_id": "fx-2", "face": "evalset", "tech_ok": True, "task_id": "t-2",
         "collected_at": "2026-11-28T03:10:00+08:00",
         "answer": "开放时间是 2026-11-28。[1](#cite-1)"},
    ]
    input_rows = []
    for r, g in zip(results, gold):
        input_rows.append(
            {
                "q_id": r["q_id"], "task_id": r["task_id"], "collected_at": r["collected_at"],
                "attempt_no": 0, "arm": "off", "pass_no": 1, "tech_ok": True,
                "question": g["question"], "answer_raw": r["answer"],
                "answer": strip_citations(r["answer"]),
                "answer_transform": TRANSFORM_STRIP,
            }
        )
    calib_rows, log_rows = calibrate_rows(input_rows)
    check(
        "calib.rows",
        len(calib_rows) == 2
        and calib_rows[0]["answer"] == answer
        and calib_rows[0]["answer_transform"] == TRANSFORM_CALIB
        and calib_rows[0]["trusted_date"] == "2026-11-28"
        and calib_rows[0]["asof_stripped"] == 1
        and calib_rows[1]["answer"] == "开放时间是 2026-11-28。"
        and calib_rows[1]["asof_stripped"] == 0
        and len(log_rows) == 1 and log_rows[0]["q_id"] == "fx-1"
        and all(r["answer_raw"] == input_rows[i]["answer_raw"] for i, r in enumerate(calib_rows)),
    )
    bad_inputs = [
        ("noncanonical_answer", [dict(input_rows[0], answer="not canonical")]),
        ("missing_collected_at", [dict(input_rows[0], collected_at=None)]),
        ("duplicate_qid", [input_rows[0], input_rows[0]]),
    ]
    for name, rows_ in bad_inputs:
        try:
            calibrate_rows(rows_)
            check(f"calib.refuse_{name}", False)
        except CalibrationInputError:
            check(f"calib.refuse_{name}", True)

    # 4) 纯核对与报告口径
    wrapped_results = list(enumerate(results, 1))
    wrapped_input = list(enumerate(input_rows, 1))
    wrapped_calib = list(enumerate(calib_rows, 1))
    problems, counts = check_lock_rows(wrapped_results, wrapped_input, wrapped_calib)
    check(
        "lock.ok",
        problems == []
        and counts["expected_q_ids"] == 2
        and counts["valid_input_rows"] == 2
        and counts["valid_calib_rows"] == 2
        and counts["trusted_dates"] == {"2026-11-28": 2},
    )
    tampered = copy.deepcopy(calib_rows)
    tampered[0]["answer"] = "tampered"
    problems, _ = check_lock_rows(wrapped_results, wrapped_input, list(enumerate(tampered, 1)))
    check(
        "lock.tampered_answer",
        [(p["rule"], p.get("q_id")) for p in problems] == [("R7_ANSWER_TRANSFORM", "fx-1")],
    )
    tampered = copy.deepcopy(calib_rows)
    tampered[0]["answer_transform"] = "unregistered"
    problems, _ = check_lock_rows(wrapped_results, wrapped_input, list(enumerate(tampered, 1)))
    check(
        "lock.unregistered_transform",
        [(p["rule"], p.get("q_id")) for p in problems]
        == [("R7_TRANSFORM_UNREGISTERED", "fx-1")],
    )
    tampered = copy.deepcopy(calib_rows)
    tampered[0]["trusted_date"] = "2026-11-27"
    problems, _ = check_lock_rows(wrapped_results, wrapped_input, list(enumerate(tampered, 1)))
    check(
        "lock.bad_trusted_date",
        [p["rule"] for p in problems] == ["R7_TRUSTED_DATE"],
    )
    tampered = copy.deepcopy(input_rows)
    tampered[0]["answer_raw"] = "changed"
    problems, _ = check_lock_rows(wrapped_results, list(enumerate(tampered, 1)), wrapped_calib)
    check(
        "lock.row_mismatch",
        any(p["rule"] == "R7_ROW_MISMATCH" and p["fields"] == ["answer_raw"] for p in problems),
    )
    problems, _ = check_lock_rows(
        wrapped_results, wrapped_input[:1], wrapped_calib[:1]
    )
    check(
        "lock.missing_row",
        any(p["rule"] == "R7_Q_ID_SET" and p.get("missing_q_ids") == ["fx-2"] for p in problems),
    )

    # 5) 命令行端到端（临时目录、零网络/零仓库写入）
    root = pathlib.Path(tempfile.mkdtemp(prefix="calib-judge-input-selftest-"))
    try:
        me = str(pathlib.Path(__file__).resolve())
        res_p = root / "results.jsonl"
        in_p = root / "input.jsonl"
        cal_p = root / "input-calib.jsonl"
        rep_p = root / "report.json"
        rep_p2 = root / "report-2.json"
        res_p.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in results), encoding="utf-8")
        in_p.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in input_rows), encoding="utf-8")

        run = subprocess.run(
            [sys.executable, "-I", "-B", me, "calibrate", "--input", str(in_p), "--out", str(cal_p)],
            capture_output=True, text=True,
        )
        check(
            "cli.calibrate",
            run.returncode == 0
            and cal_p.exists()
            and "rows=2 asof_stripped=1 rows_with_stripped=1" in run.stdout
            and "学费" not in run.stdout
            and pathlib.Path(str(cal_p) + ".strip.log").exists()
            and run.stderr == "",
        )

        run = subprocess.run(
            [sys.executable, "-I", "-B", me, "lock-check",
             "--results", str(res_p), "--input", str(in_p), "--calib", str(cal_p),
             "--out", str(rep_p)],
            capture_output=True, text=True,
        )
        body = json.loads(rep_p.read_text(encoding="utf-8"))
        check(
            "cli.lock_ok",
            run.returncode == 0
            and body["status"] == "LOCK_OK"
            and body["scope"] == "input_contract_only"
            and body["is_quality_or_acceptance_verdict"] is False
            and "旧 #580 仍停窗" in body["note"]
            and body["counts"]["valid_calib_rows"] == 2
            and "学费" not in rep_p.read_text(encoding="utf-8")
            and "synthetic one" not in rep_p.read_text(encoding="utf-8"),
        )
        run2 = subprocess.run(
            [sys.executable, "-I", "-B", me, "lock-check",
             "--results", str(res_p), "--input", str(in_p), "--calib", str(cal_p),
             "--out", str(rep_p2)],
            capture_output=True, text=True,
        )
        check(
            "cli.report_deterministic",
            run2.returncode == 0
            and rep_p.read_text(encoding="utf-8") == rep_p2.read_text(encoding="utf-8"),
        )

        bad_cal = root / "bad-calib.jsonl"
        tampered = copy.deepcopy(calib_rows)
        tampered[0]["answer"] = "tampered"
        bad_cal.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in tampered), encoding="utf-8")
        run = subprocess.run(
            [sys.executable, "-I", "-B", me, "lock-check",
             "--results", str(res_p), "--input", str(in_p), "--calib", str(bad_cal),
             "--out", str(rep_p)],
            capture_output=True, text=True,
        )
        body = json.loads(rep_p.read_text(encoding="utf-8"))
        check(
            "cli.lock_stopped",
            run.returncode == 3
            and body["status"] == "STOPPED"
            and [p["rule"] for p in body["stop_rules"]] == ["R7_ANSWER_TRANSFORM"],
        )
    finally:
        shutil.rmtree(str(root), ignore_errors=True)

    for failure in failures[:20]:
        print(f"[selftest] FAIL {failure}")
    print(
        f"[selftest] calibrate_judge_input: {checks[0]} checks, "
        f"{len(failures)} failed"
    )
    return EXIT_OK if not failures else EXIT_STOPPED


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="评测集判分输入的受信日校准件出件与判分输入锁离线校验（#580 准备）"
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    cal = sub.add_parser("calibrate", help="从未校准判分输入件生成受信日校准件")
    cal.add_argument("--input", required=True)
    cal.add_argument("--out", required=True)
    cal.add_argument("--log", default=None, help="剥句审计日志（默认 <out>.strip.log）")
    cal.set_defaults(func=cmd_calibrate)

    lock = sub.add_parser("lock-check", help="按登记的变换离线核对判分输入锁")
    lock.add_argument("--results", required=True, help="同臂评测集采集件 jsonl")
    lock.add_argument("--input", required=True, help="未校准判分输入件 jsonl")
    lock.add_argument("--calib", required=True, help="受信日校准件 jsonl")
    lock.add_argument("--out", required=True, help="报告 JSON 输出")
    lock.set_defaults(func=cmd_lock_check)

    st = sub.add_parser("selftest", help="合成夹具离线自测")
    st.set_defaults(func=lambda _a: selftest())

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())