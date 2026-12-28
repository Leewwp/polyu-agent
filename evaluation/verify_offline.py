"""离线回归入口：运行 evaluation 的确定性测试与自测。"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


class VerificationError(RuntimeError):
    pass


def run(label: str, args: list[str]) -> None:
    print(f"[offline] {label}", flush=True)
    try:
        result = subprocess.run(
            args,
            cwd=ROOT,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
        )
    except OSError as exc:
        raise VerificationError(f"{label}: 执行失败：{exc}") from exc

    if result.stdout:
        print(result.stdout, end="" if result.stdout.endswith("\n") else "\n")
    if result.returncode != 0:
        raise VerificationError(f"{label}: 退出码 {result.returncode}")
    if label.startswith("selftest:"):
        suite = label.removeprefix("selftest: ")
        summaries = re.findall(
            r"^\[selftest\] ([^\n:]+): (\d+) checks, (\d+) failed\s*$",
            result.stdout,
            re.MULTILINE,
        )
        expected = [entry for entry in summaries if entry[0] == suite]
        if len(expected) != 1 or len(summaries) != 1:
            raise VerificationError(f"{label}: 缺少唯一且匹配的 selftest 汇总行")
        checks, failed = map(int, expected[0][1:])
        if checks == 0 or failed != 0:
            raise VerificationError(f"{label}: checks={checks}, failed={failed}")
    if label == "pytest":
        if re.search(r"\bno tests ran\b", result.stdout, re.IGNORECASE):
            raise VerificationError("pytest: 没有运行测试")
        counts = re.findall(
            r"\b(\d+)\s+(?:passed|failed|errors?|skipped|xfailed|xpassed)\b",
            result.stdout,
            re.IGNORECASE,
        )
        if not counts or sum(map(int, counts)) == 0:
            raise VerificationError("pytest: 缺少非零测试汇总")


def main() -> int:
    commands = [
        ("pytest", [sys.executable, "-m", "pytest", "evaluation/profile_assertion/", "evaluation/gate_votes/", "-q"]),
        ("selftest: calibrate_judge_input", [sys.executable, "-I", "-B", "evaluation/calibrate_judge_input.py", "selftest"]),
        ("selftest: eval_probe_admin", [sys.executable, "-I", "-B", "evaluation/eval_probe_admin.py", "selftest"]),
    ]
    try:
        for label, args in commands:
            run(label, args)
    except VerificationError as exc:
        print(f"[offline] 失败：{exc}", file=sys.stderr)
        return 1
    print("[offline] 三组离线检查均通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
