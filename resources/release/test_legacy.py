import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


RELEASE = Path(__file__).resolve().parent
TOOLS = '''
import json
import os
import stat
import sys
from pathlib import Path

tool = Path(sys.argv[0]).name
args = sys.argv[1:]
root = Path(os.environ["LEGACY_FIXTURE"])
if tool == "sed":
    options = ["-i", "", *args[1:]] if sys.platform == "darwin" else args
    os.execv(os.environ["FIXTURE_SED"], ["sed", *options])
if tool == "mv":
    source, destination = args[-2:]
    os.replace(source, destination)
    sys.exit(0)
config = Path(os.environ["DOCKER_CONFIG"])
with (root / "calls.jsonl").open("a") as log:
    log.write(json.dumps({"args": args, "config": str(config)}) + "\\n")
if args[0] == "login":
    assert config != root / "default-docker" and stat.S_IMODE(config.stat().st_mode) == 0o700
    assert json.loads((config / "config.json").read_text()) == {"auths": {"ghcr.io": {}}}
    assert sys.stdin.read().strip() == "test-registry-token"
    (config / "config.json").write_text("fixture authentication")
    sys.exit(int(os.environ.get("LOGIN_FAIL", "0")))
if "pull" in args:
    assert config != root / "default-docker" and (config / "config.json").read_text() == "fixture authentication"
    sys.exit(int(os.environ.get("PULL_FAIL", "0")))
assert config == root / "default-docker"
if args[0] == "inspect":
    print("healthy")
elif "ps" in args:
    print("fixture-mcp-id")
elif args[:2] != ["image", "prune"] and "up" not in args:
    sys.exit(2)
'''


class LegacyRolloutTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.default = self.root / "default-docker"
        self.default.mkdir()
        (self.default / "config.json").write_text("owner config")
        tools = self.root / "bin"
        tools.mkdir()
        fixture = tools / "tool"
        fixture.write_text(f"#!{sys.executable}\n" + TOOLS)
        fixture.chmod(0o700)
        for name in ("docker", "sed", "mv"):
            (tools / name).symlink_to(fixture)
        inbox = self.root / ".release-inbox/42-1"
        inbox.mkdir(parents=True)
        self.files = ("polyu-prod.compose.yaml", "schema_pg.sql", "init_data_pg.sql")
        for name in self.files:
            (self.root / name).write_text("existing " + name)
            (inbox / name).write_text("candidate " + name)
        self.old_env = "\n".join(f"IMAGE_{name}=existing" for name in ("BACKEND", "FRONTEND", "ES")) + "\n"
        (self.root / "polyu-prod.env").write_text(self.old_env)
        self.script = self.root / "legacy.sh"
        self.script.write_text((RELEASE / "legacy_roll.sh").read_text().replace("cd /opt/polyu", f'cd "{self.root}"'))
        self.env = {**os.environ, "PATH": f'{tools}:{os.environ["PATH"]}', "LEGACY_FIXTURE": str(self.root),
                    "HOME": str(self.root), "DOCKER_CONFIG": str(self.default), "FIXTURE_SED": shutil.which("sed"),
                    "GHCR_TOKEN": "test-registry-token"}

    def roll(self, **settings):
        result = subprocess.run(["bash", str(self.script), "fixture", "deadbeefcafe", "42-1"], cwd=self.root,
                                env={**self.env, **settings}, capture_output=True, text=True, timeout=20)
        calls = [json.loads(line) for line in (self.root / "calls.jsonl").read_text().splitlines()]
        self.assertEqual((self.default / "config.json").read_text(), "owner config")
        self.assertNotEqual(calls[0]["config"], str(self.default))
        self.assertFalse(Path(calls[0]["config"]).exists())
        self.assertFalse(list(self.root.glob(".legacy-stage.*")))
        return result, calls

    def test_success_uses_same_private_credentials_for_login_and_pull(self):
        result, calls = self.roll()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls[0]["config"], calls[1]["config"])
        self.assertIn("pull", calls[1]["args"])
        self.assertTrue(all(call["config"] == str(self.default) for call in calls[2:]))
        self.assertEqual((self.root / "polyu-prod.compose.yaml").read_text(), "candidate polyu-prod.compose.yaml")
        self.assertIn("IMAGE_MCP=ghcr.io/fixture/polyu-agent-mcp:deadbeefcafe", (self.root / "polyu-prod.env").read_text())

    def test_failed_login_cleans_without_touching_production_files(self):
        result, calls = self.roll(LOGIN_FAIL="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(calls), 1)
        self.assert_existing_files()

    def test_failed_pull_cleans_without_touching_production_files(self):
        result, calls = self.roll(PULL_FAIL="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["config"], calls[1]["config"])
        self.assert_existing_files()

    def assert_existing_files(self):
        for name in self.files:
            self.assertEqual((self.root / name).read_text(), "existing " + name)
        self.assertEqual((self.root / "polyu-prod.env").read_text(), self.old_env)
