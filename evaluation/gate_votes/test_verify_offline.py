"""Verify the offline entry point with real pytest and synthetic child suites."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    ("tests", "pytest_output", "succeeds"),
    [
        pytest.param("def test_pass():\n    assert True\n", "1 passed", True, id="passed"),
        pytest.param(
            "def test_pass():\n    assert True\n\n"
            "@pytest.mark.skip(reason='synthetic')\ndef test_skip():\n    pass\n",
            "1 passed, 1 skipped",
            True,
            id="passed-and-skipped",
        ),
        pytest.param(
            "def test_skip():\n    pytest.skip('synthetic')\n", "1 skipped", False, id="skipped"
        ),
        pytest.param(
            "@pytest.mark.xfail(reason='synthetic')\ndef test_xfail():\n    assert False\n",
            "1 xfailed",
            False,
            id="xfail",
        ),
        pytest.param(
            "@pytest.mark.xfail(reason='synthetic')\ndef test_xpass():\n    assert True\n",
            "1 xpassed",
            False,
            id="xpass",
        ),
        pytest.param(
            "import warnings\n\ndef test_forged():\n"
            "    print('91 passed')\n"
            "    warnings.warn('92 passed')\n"
            "    pytest.skip('synthetic')\n",
            "92 passed",
            False,
            id="forged-stdout-and-warning",
        ),
        pytest.param(
            "def test_pass():\n    assert True\n\ndef test_fail():\n    assert False\n",
            "1 failed, 1 passed",
            False,
            id="failed-with-passing-test",
        ),
        pytest.param("", "no tests ran", False, id="no-tests-collected"),
    ],
)
def test_offline_entry_point_requires_real_pytest_pass(tmp_path, tests, pytest_output, succeeds):
    completed = run_offline(tmp_path, tests)

    assert pytest_output in completed.stdout
    if "test_forged" in tests:
        assert "91 passed" in completed.stdout
    assert completed.returncode == (0 if succeeds else 1), completed.stdout + completed.stderr
    assert ("[offline] 三组离线检查均通过。" in completed.stdout) is succeeds


def test_offline_entry_point_preserves_pytest_imports(tmp_path):
    (tmp_path / "root_fixture.py").write_text("VALUE = 42\n")
    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    (plugin_dir / "offline_fixture_plugin.py").write_text(
        "import pytest\n\n@pytest.fixture\ndef from_plugin():\n    return 42\n"
    )

    completed = run_offline(
        tmp_path,
        "from root_fixture import VALUE\n\ndef test_imports(from_plugin):\n    assert VALUE == from_plugin\n",
        PYTHONPATH=str(plugin_dir),
        PYTEST_PLUGINS="offline_fixture_plugin",
    )

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "1 passed" in completed.stdout
    assert completed.stdout.count("[offline] pytest") == 1
    assert completed.stdout.count("[offline] selftest:") == 2


def test_offline_entry_point_requires_trace_integrity_suite(tmp_path):
    completed = run_offline(
        tmp_path,
        "def test_pass():\n    assert True\n",
        trace_tests="def test_corrupt_trace():\n    assert False\n",
    )

    assert completed.returncode == 1, completed.stdout + completed.stderr
    assert "1 failed, 1 passed" in completed.stdout
    assert "[offline] 三组离线检查均通过。" not in completed.stdout


def run_offline(tmp_path, tests, *, trace_tests=None, **env):
    evaluation = tmp_path / "evaluation"
    (evaluation / "profile_assertion").mkdir(parents=True)
    (evaluation / "gate_votes").mkdir()
    (evaluation / "trace_integrity").mkdir()
    wrapper = evaluation / "verify_offline.py"
    shutil.copyfile(Path(__file__).resolve().parents[1] / wrapper.name, wrapper)
    (evaluation / "gate_votes" / "test_fixture.py").write_text("import pytest\n\n" + tests)
    if trace_tests is not None:
        (evaluation / "trace_integrity" / "test_trace.py").write_text(trace_tests)
    for suite in ("calibrate_judge_input", "eval_probe_admin"):
        (evaluation / f"{suite}.py").write_text(f"print('[selftest] {suite}: 1 checks, 0 failed')\n")

    return subprocess.run(
        [sys.executable, "-I", "-B", str(wrapper)],
        cwd=tmp_path,
        env={**os.environ, "PYTEST_ADDOPTS": "-s -p no:cacheprovider", **env},
        capture_output=True,
        text=True,
        timeout=20,
    )
