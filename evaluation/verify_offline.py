"""离线回归入口：运行 evaluation 的确定性测试与自测。"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


class VerificationError(RuntimeError):
    pass


def run_pytest() -> int:
    import pytest

    class RequirePassingTest:
        passed = False

        def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
            if report.when == "call" and report.passed and not hasattr(report, "wasxfail"):
                self.passed = True

    results = RequirePassingTest()
    status = pytest.main(
        [
            "evaluation/profile_assertion/",
            "evaluation/gate_votes/",
            "evaluation/trace_integrity/",
            "-q",
        ],
        plugins=[results],
    )
    if status == pytest.ExitCode.OK and not results.passed:
        print("[offline] pytest: 没有通过的测试", file=sys.stderr)
        return pytest.ExitCode.TESTS_FAILED
    return status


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


def main() -> int:
    # Preserve the import paths of `python -m pytest`. Load only the pytest runner
    # from this file, without invoking the wrapper again in the child process.
    pytest_runner = (
        "import os, runpy, sys\n"
        "if sys.path and sys.path[0] == '': sys.path[0] = os.getcwd()\n"
        "raise SystemExit(runpy.run_path(sys.argv.pop(1))['run_pytest']())"
    )
    commands = [
        ("pytest", [sys.executable, "-B", "-c", pytest_runner, __file__]),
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
