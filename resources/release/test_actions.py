import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


RELEASE = Path(__file__).resolve().parent
LOG_PREFIX = b"2026-12-30T03:48:35.1234567Z "
RECEIPT = LOG_PREFIX + b"PolyUGuide incident receipt 701-3\r\n"
ANSI_LOG = LOG_PREFIX + b"\x1b[36;1mPRIVATE LOG PAYLOAD\x1b[0m\r\n" + RECEIPT

TOOLS = r'''
import json
import os
import shutil
import sys
from pathlib import Path

tool = Path(sys.argv[0]).name
args = sys.argv[1:]
if tool == "ssh-keygen":
    print("256 SHA256:" + ("a" if sys.stdin.read().strip() == "ssh-ed25519 TEST" else "b") * 43)
elif tool == "ssh":
    Path("ssh-invoked").touch()
    assert args[:1] == ["-F"] and args[2] == "production"
    config = Path(args[1]).read_text()
    assert "HostKeyAlias polyu-production" in config and "GlobalKnownHostsFile /dev/null" in config
    assert (Path(args[1]).parent / "known_hosts").read_text() == "polyu-production ssh-ed25519 TEST\n"
    if args[-1] == "/usr/bin/python3 -B -":
        sys.stdin.read()
        print(json.dumps({"current": {"source": "live", "build": "42-7", "images": ["PRIVATE"]},
                          "controller": "controller", "running": {"app": "PRIVATE_CONTAINER"},
                          "configured": {"config": "PRIVATE_CONFIG"}, "fingerprint": "PRIVATE_HASH"}))
    elif args[-1].endswith("scheduler-mode") and os.environ.get("FIXTURE_OBSERVER"):
        print("observer")
    elif args[-1].endswith(" inspect") and os.environ.get("FIXTURE_OBSERVER"):
        print(json.dumps({"all_healthy": True, "public_matches_origin": True, "fingerprint": "a" * 64, "news": False}))
    elif " observer-sample " in args[-1] and os.environ.get("FIXTURE_OBSERVER"):
        Path("observed-sample").write_text(args[-1].split()[-1])
    elif args[-1].endswith("watchdog-check") and os.environ.get("OBSERVER_DENIES_WATCHDOG"):
        sys.exit(1)
    elif args[-1].endswith("alert-check"):
        if os.environ.get("FIXTURE_INCIDENT") and not Path("acknowledged-incident").exists():
            print(json.dumps([{"id": "701-3", "lease": {"run": os.environ["FIXTURE_DELIVERY"]}, "synthetic": True}]))
        else:
            print("[]")
    elif " alert-ack " in args[-1]:
        assert args[-1].split()[-2:] == ["701-3", os.environ["FIXTURE_DELIVERY"]]
        with Path("acknowledged-incident").open("x") as ack:
            ack.write(" ".join(args[-1].split()[-2:]))
    elif " alert-confirmed " in args[-1]:
        sys.exit(not Path("acknowledged-incident").exists())
    elif " alert-claim " in args[-1]:
        Path("duplicate-claim").touch()
        print("false")
    elif " status " in args[-1]:
        print('{"phase":"verified"}')
elif tool == "scp":
    Path("scp-invoked").touch()
    assert args[:1] == ["-F"] and args[-1].startswith("production:")
    request = next(value for value in args if Path(value).name == "request.json")
    shutil.copyfile(request, "captured-request.json")
elif tool == "python3":
    if "resources/release/probe.py" in args and os.environ.get("FIXTURE_OBSERVER"):
        assert "--news" not in args
        assert args[args.index("--expected") + 1] == "a" * 64
    else:
        os.execv(sys.executable, [sys.executable, *args])
elif tool == "gh":
    if args[0] == "api" and args[1].endswith("/git/ref/heads/main"):
        print(os.environ["FIXTURE_MAIN"])
    elif args == ["api", "repos/fixture/repo/actions/runs/42"]:
        print(json.dumps({"path": ".github/workflows/deploy.yml", "head_branch": "main", "head_sha": os.environ["FIXTURE_BUILD"],
                          "conclusion": "success", "event": "push", "run_attempt": 7}))
    elif args == ["api", "repos/fixture/repo/actions/runs/713"]:
        source = json.loads(os.environ["FIXTURE_RECEIPT_SOURCE"])
        print(json.dumps(source))
    elif args == ["api", "--paginate", "repos/fixture/repo/actions/runs/713/attempts/2/jobs?per_page=100"]:
        job = {"name": "production", "conclusion": "failure", "id": 714, "run_id": 713, "run_attempt": 2,
               "steps": [{"name": "Emit guarded release incident", "conclusion": "failure"}]}
        job.update(json.loads(os.environ["FIXTURE_RECEIPT_JOB"]))
        print(json.dumps({"jobs": [job] * (2 if os.environ.get("FIXTURE_DUPLICATE_JOB") else 1)}))
    elif args[:2] == ["api", "repos/fixture/repo/actions/jobs/714/logs"]:
        Path("log-requests").touch(exist_ok=True)
        with Path("log-requests").open("a") as requests:
            requests.write("allow\n" if "--allow-escape-sequences" in args else "refused\n")
        log = bytes.fromhex(os.environ["FIXTURE_INCIDENT"])
        if args == ["api", "repos/fixture/repo/actions/jobs/714/logs"] and b"\x1b" in log:
            sys.exit("synthetic terminal escape refusal")
        assert args == ["api", "repos/fixture/repo/actions/jobs/714/logs", "--allow-escape-sequences"]
        assert not any(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr))
        assert not os.environ.get("GH_FORCE_TTY") and os.environ.get("GH_PAGER") == "cat"
        sys.stdout.buffer.write(log)
        if os.environ.get("FIXTURE_LOG_FAILURE"):
            sys.exit("synthetic private download diagnostic")
    elif args[:3] == ["run", "download", "42"]:
        directory = Path(args[args.index("--dir") + 1])
        if args[-2:] == ["--pattern", "release-digest-7-*"]:
            for name in ("backend", "frontend", "es-ik", "mcp"):
                digest = directory / f"release-digest-7-{name}"
                digest.mkdir()
                (digest / "digest").write_text("sha256:" + "d" * 64 + "\n")
        elif args[-2:] == ["--name", "release-audit-7"]:
            (directory / "audit").write_text("verified\n")
        else:
            sys.exit("unexpected artifact selection")
    else:
        sys.exit("unexpected GitHub API call")
'''


class ActionsTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "resources").mkdir()
        (self.root / "resources" / "release").symlink_to(RELEASE, target_is_directory=True)
        tools = self.root / "bin"
        tools.mkdir()
        fixture = tools / "fixture"
        fixture.write_text(f"#!{sys.executable}\n" + TOOLS)
        fixture.chmod(0o700)
        for name in ("gh", "ssh", "scp", "ssh-keygen", "python3"):
            (tools / name).symlink_to(fixture)
        self.env = {**os.environ, "PATH": f"{tools}:{os.environ['PATH']}", "GIT_CONFIG_GLOBAL": "/dev/null",
                    "GIT_CONFIG_SYSTEM": "/dev/null", "GITHUB_REPOSITORY": "fixture/repo", "GITHUB_REPOSITORY_OWNER": "fixture",
                    "GITHUB_RUN_ID": "43", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_REF": "refs/heads/main",
                    "GITHUB_STEP_SUMMARY": str(self.root / "summary"), "GITHUB_OUTPUT": str(self.root / "outputs"),
                    "DEPLOY_HOST": "deploy.invalid", "DEPLOY_USER": "fixture", "DEPLOY_KEY": "synthetic-key",
                    "DEPLOY_HOST_FINGERPRINT": "SHA256:" + "a" * 43, "DEPLOY_HOST_PUBLIC_KEYS": "ssh-ed25519 TEST", "GH_TOKEN": "synthetic-token", "OPERATION": "release",
                    "COMPATIBILITY": "fixture", "BUILD_RUN": "42"}
        self.git("init", "-q")
        (self.root / "pom.xml").write_text("baseline")
        self.env["PREVIOUS"] = self.commit()

    def git(self, *args):
        return subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", *args],
                              cwd=self.root, env=self.env, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self):
        self.git("add", "-A")
        self.git("-c", "commit.gpgsign=false", "commit", "-qm", "release fixture")
        return self.git("rev-parse", "HEAD")

    def release(self, change, build_matches=True):
        (self.root / change).write_text("candidate")
        target = self.commit()
        env = {**self.env, "GITHUB_SHA": target, "TARGET": target, "FIXTURE_MAIN": target,
               "FIXTURE_BUILD": target if build_matches else self.env["PREVIOUS"]}
        return subprocess.run(["bash", str(RELEASE / "actions.sh")], cwd=self.root, env=env, capture_output=True, text=True)

    def test_selects_exact_successful_attempt_without_trusting_old_audit_marker(self):
        result = self.release("frontend.txt")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        request = json.loads((self.root / "captured-request.json").read_text())
        self.assertEqual("42-7", request["build"])
        self.assertEqual("configured-unconfirmed", request["audit"])
        self.assertEqual({"polyu-app", "polyu-nginx", "polyu-es", "polyu-mcp"}, set(request["images"]))

    def test_maven_delta_is_rejected_before_production_upload(self):
        result = self.release("pom.xml")
        self.assertNotEqual(0, result.returncode)
        self.assertIn("changes Maven build or audit inputs", result.stdout)
        self.assertFalse((self.root / "captured-request.json").exists())

    def test_other_build_sha_cannot_prepare_production(self):
        result = self.release("frontend.txt", build_matches=False)
        self.assertNotEqual(0, result.returncode)
        self.assertFalse((self.root / "captured-request.json").exists())

    def test_scheduler_cannot_dispatch_supervised_maintenance_enrollment(self):
        workflow = (RELEASE.parents[1] / ".github" / "workflows" / "deploy.yml").read_text()
        self.assertNotIn("maintenance-enroll", workflow)
        env = {**self.env, "GITHUB_SHA": self.env["PREVIOUS"], "OPERATION": "maintenance-enroll"}
        result = subprocess.run(["bash", str(RELEASE / "actions.sh")], cwd=self.root, env=env, capture_output=True, text=True)
        self.assertEqual(2, result.returncode, result.stdout + result.stderr)
        self.assertFalse((self.root / "captured-request.json").exists())

    def test_legacy_requires_main_under_the_deployment_lock_before_ssh(self):
        workflow = (RELEASE.parents[1] / ".github" / "workflows" / "deploy.yml").read_text()
        legacy = workflow.split("  legacy-deploy:\n", 1)[1].split("  production:\n", 1)[0]
        self.assertIn("concurrency: deploy-production", legacy)
        env = {**self.env, "GITHUB_SHA": self.env["PREVIOUS"], "FIXTURE_MAIN": "a" * 40, "OPERATION": "legacy"}
        result = subprocess.run(["bash", str(RELEASE / "actions.sh")], cwd=self.root, env=env,
                                capture_output=True, text=True)
        self.assertNotEqual(0, result.returncode)
        self.assertFalse((self.root / "ssh-invoked").exists())

    def test_only_the_dedicated_workflow_can_schedule_the_fixed_monitor_command(self):
        workflows = RELEASE.parents[1] / ".github" / "workflows"
        monitor = (workflows / "production-monitor.yml").read_text()
        deploy = (workflows / "deploy.yml").read_text()
        self.assertIn("  schedule:\n", monitor)
        self.assertIn("          OPERATION: monitor\n", monitor)
        self.assertIn("    environment: production\n", monitor)
        self.assertIn("        run: bash resources/release/actions.sh\n", monitor)
        self.assertNotIn("  schedule:\n", deploy)
        for trigger in ("push", "pull_request", "workflow_dispatch", "workflow_call"):
            self.assertNotIn(f"  {trigger}:\n", monitor)
        self.assertNotIn("packages:", monitor)

    def test_scheduled_observer_accepts_valid_disabled_news(self):
        sha = self.env["PREVIOUS"]
        env = {**self.env, "GITHUB_SHA": sha, "OPERATION": "monitor", "MONITOR_ENABLED": "enabled", "FIXTURE_OBSERVER": "1"}
        result = subprocess.run(["bash", str(RELEASE / "actions.sh")], cwd=self.root, env=env,
                                capture_output=True, text=True)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertEqual("healthy", (self.root / "observed-sample").read_text())

    def incident_env(self, log=ANSI_LOG, **overrides):
        source = {"head_branch": "main", "path": ".github/workflows/production-monitor.yml", "event": "schedule"}
        return {**self.env, "GITHUB_SHA": self.env["PREVIOUS"], "OPERATION": "alert-ack", "ALERT_RUN": "701-3",
                "FIXTURE_DELIVERY": "713-2", "FIXTURE_INCIDENT": log.hex(), "FIXTURE_RECEIPT_JOB": "{}",
                "FIXTURE_RECEIPT_SOURCE": json.dumps(source), "GH_FORCE_TTY": "100%", **overrides}

    def run_incident(self, env):
        return subprocess.run(["bash", str(RELEASE / "actions.sh")], cwd=self.root, env=env,
                              capture_output=True, text=True)

    def test_ansi_job_log_confirms_only_its_leased_delivery(self):
        env = self.incident_env()
        result = self.run_incident(env)
        self.assertEqual(0, result.returncode, "log access: " + (self.root / "log-requests").read_text().strip())
        self.assertEqual("701-3 713-2", (self.root / "acknowledged-incident").read_text())
        self.assertEqual("", result.stdout + result.stderr)
        self.assertEqual(0, self.run_incident(env).returncode)
        self.assertEqual(["allow"], (self.root / "log-requests").read_text().splitlines())

    def test_scheduled_reconciliation_does_not_emit_confirmed_incident_again(self):
        env = self.incident_env(OPERATION="monitor", MONITOR_ENABLED="enabled", FIXTURE_OBSERVER="1")
        for _ in range(2):
            result = self.run_incident(env)
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            self.assertEqual("", result.stdout + result.stderr)
        self.assertEqual("701-3 713-2", (self.root / "acknowledged-incident").read_text())
        self.assertEqual("healthy", (self.root / "observed-sample").read_text())
        self.assertEqual(["allow"], (self.root / "log-requests").read_text().splitlines())
        self.assertFalse((self.root / "duplicate-claim").exists())
        self.assertFalse((self.root / "outputs").exists())

    def test_release_reconciliation_accepts_manual_delivery(self):
        source = {"head_branch": "main", "path": ".github/workflows/deploy.yml", "event": "workflow_dispatch"}
        self.env.update(self.incident_env(FIXTURE_RECEIPT_SOURCE=json.dumps(source), OPERATION="release"))
        result = self.release("frontend.txt")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertEqual("701-3 713-2", (self.root / "acknowledged-incident").read_text())
        self.assertTrue((self.root / "captured-request.json").exists())

    def test_rejects_untrusted_run_or_job_before_reading_logs(self):
        for fixture in (
            {"FIXTURE_DELIVERY": "713-3"},
            {"FIXTURE_RECEIPT_SOURCE": json.dumps({"head_branch": "branch", "path": ".github/workflows/deploy.yml", "event": "workflow_dispatch"})},
            {"FIXTURE_RECEIPT_SOURCE": json.dumps({"head_branch": "main", "path": ".github/workflows/deploy.yml", "event": "push"})},
            {"FIXTURE_RECEIPT_SOURCE": json.dumps({"head_branch": "main", "path": ".github/workflows/other.yml", "event": "schedule"})},
            {"FIXTURE_RECEIPT_JOB": json.dumps({"name": "other"})},
            {"FIXTURE_RECEIPT_JOB": json.dumps({"conclusion": "success"})},
            {"FIXTURE_RECEIPT_JOB": json.dumps({"steps": [{"name": "Emit guarded release incident", "conclusion": "success"}]})},
            {"FIXTURE_DUPLICATE_JOB": "1"},
        ):
            with self.subTest(fixture=fixture):
                self.assertNotEqual(0, self.run_incident(self.incident_env(**fixture)).returncode)
                self.assertFalse((self.root / "log-requests").exists())
                self.assertFalse((self.root / "acknowledged-incident").exists())

    def test_rejects_mismatched_job_identity(self):
        for job in ({"run_id": 712}, {"run_attempt": 1}, {"run_attempt": None}, {"run_attempt": "2"}, {"id": "714"}):
            with self.subTest(job=job):
                result = self.run_incident(self.incident_env(FIXTURE_RECEIPT_JOB=json.dumps(job)))
                self.assertNotEqual(0, result.returncode)
                self.assertFalse((self.root / "log-requests").exists())
                self.assertFalse((self.root / "acknowledged-incident").exists())

    def test_rejects_impossible_timestamp(self):
        log = RECEIPT.replace(b"12-30", b"02-30")
        self.assertNotEqual(0, self.run_incident(self.incident_env(log)).returncode)
        self.assertFalse((self.root / "acknowledged-incident").exists())

    def test_rejects_malformed_or_ambiguous_receipts(self):
        for case, log in {
            "missing": LOG_PREFIX + b"no receipt\r\n",
            "wrong event": RECEIPT.replace(b"701-3", b"702-3"),
            "same receipt twice": RECEIPT * 2,
            "conflicting receipt": RECEIPT + RECEIPT.replace(b"701-3", b"702-3"),
            "arbitrary prefix": LOG_PREFIX + b"untrusted " + RECEIPT,
            "no runner timestamp": RECEIPT[len(LOG_PREFIX):],
            "trailing whitespace": RECEIPT.replace(b"\r\n", b" \r\n"),
            "partial line": RECEIPT[:-2],
            "SGR inserted": RECEIPT.replace(b"receipt", b"\x1b[31mreceipt"),
            "OSC across lines": LOG_PREFIX + b"\x1b]0;not a receipt\r\n" + RECEIPT + LOG_PREFIX + b"\x07\r\n",
            "C1 OSC across lines": LOG_PREFIX + "\u009d".encode() + b"\n" + RECEIPT,
            "carriage return": RECEIPT.replace(b"receipt", b"masked\rreceipt"),
        }.items():
            with self.subTest(case=case):
                result = self.run_incident(self.incident_env(log))
                self.assertNotEqual(0, result.returncode)
                self.assertEqual("", result.stdout + result.stderr)
                self.assertFalse((self.root / "acknowledged-incident").exists())

    def test_rejects_valid_looking_partial_download(self):
        result = self.run_incident(self.incident_env(FIXTURE_LOG_FAILURE="1"))
        self.assertNotEqual(0, result.returncode)
        self.assertEqual("", result.stdout + result.stderr)
        self.assertFalse((self.root / "acknowledged-incident").exists())

    def test_observer_mode_does_not_upload_a_release(self):
        self.env["OBSERVER_DENIES_WATCHDOG"] = "1"
        result = self.release("frontend.txt")
        self.assertNotEqual(0, result.returncode)
        self.assertFalse((self.root / "captured-request.json").exists())

    def test_observer_legacy_dispatch_stops_before_upload(self):
        head = self.env["PREVIOUS"]
        env = {**self.env, "GITHUB_SHA": head, "FIXTURE_MAIN": head, "OPERATION": "legacy",
               "OBSERVER_DENIES_WATCHDOG": "1"}
        result = subprocess.run(["bash", str(RELEASE / "actions.sh")], cwd=self.root, env=env,
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue((self.root / "ssh-invoked").exists())
        self.assertFalse((self.root / "scp-invoked").exists())

    def test_wrong_pinned_key_stops_before_transport(self):
        self.env["DEPLOY_HOST_PUBLIC_KEYS"] = "ssh-ed25519 WRONG"
        result = self.release("frontend.txt")
        self.assertNotEqual(0, result.returncode)
        self.assertFalse((self.root / "ssh-invoked").exists())

    def test_inspect_does_not_publish_runtime_configuration(self):
        env = {**self.env, "GITHUB_SHA": self.env["PREVIOUS"], "OPERATION": "inspect", "PREVIOUS": ""}
        result = subprocess.run(["bash", str(RELEASE / "actions.sh")], cwd=self.root, env=env,
                                capture_output=True, text=True)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertNotIn("PRIVATE", result.stdout + result.stderr)
        payload = json.loads(result.stdout.split("PolyUGuide inspection ", 1)[1])
        self.assertEqual({"source": "live", "build": "42-7"}, payload["current"])
