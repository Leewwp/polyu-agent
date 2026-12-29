"""Drive user-timer installation through a private host fixture."""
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
import os
import sys
from pathlib import Path

root = Path(os.environ["INSTALL_FIXTURE"])
tool = Path(sys.argv[0]).name
args = sys.argv[1:]
if tool == "systemctl":
    if args == ["--version"]:
        print("systemd " + os.environ.get("SYSTEMD_VERSION", "252"))
    elif "is-enabled" in args or "is-active" in args:
        if "--user" not in args or not (root / "timer-active").exists():
            sys.exit(1)
    elif ("list-units" in args and "--all" in args) or (
            "list-unit-files" in args and "--state=enabled,enabled-runtime" not in args):
        assert not any(name.startswith("polyu-release.") for name in args)
        if os.environ.get("UNIT_QUERY_DENIED"):
            sys.exit(1)
        if "list-units" in args:
            print("unrelated.service loaded active running")
            print("polyu-release.service not-found inactive dead")
            if "--user" in args and (root / "timer-active").exists():
                print("polyu-release.timer loaded active waiting")
        else:
            print("unrelated.service enabled enabled")
            if "--system" in args and os.environ.get("INACTIVE_TIMER_ENABLED"):
                print("polyu-release.timer enabled enabled")
    elif "list-unit-files" in args and "--state=enabled,enabled-runtime" in args:
        print("dbus.socket enabled enabled")
        if os.environ.get("OTHER_UNIT"):
            print("gpg-agent.socket enabled enabled")
    elif "list-units" in args:
        print("dbus.service loaded active running")
        if os.environ.get("ACTIVE_UNRELATED"):
            print("unrelated.service loaded active running")
    elif "show" in args and any(name in args for name in ("dbus.socket", "dbus.service")):
        if "--property=FragmentPath" in args:
            unit = next(name for name in args if name.startswith("dbus."))
            print(os.environ.get("BUS_FRAGMENT", "/usr/lib/systemd/user/" + unit))
        elif "--property=DropInPaths" in args and os.environ.get("BUS_QUERY_FAIL"):
            sys.exit(1)
    elif "show" in args and any(name.startswith("polyu-release.") for name in args):
        unit = next(name for name in args if name.startswith("polyu-release."))
        fragment = root / "user" / "systemd" / "user" / unit
        if fragment.exists() and "--property=FragmentPath" in args:
            print(fragment)
        if fragment.exists() and "--property=DropInPaths" in args and os.environ.get("RELOAD_OVERRIDE"):
            print("/private/override.conf")
    elif "show" in args and "--property=MainPID" in args:
        print("3" if os.environ.get("ACTIVE_UNRELATED") else "0")
    elif "restart" in args:
        if os.environ.get("RESTART_FAIL"):
            sys.exit(1)
        (root / "timer-active").touch()
    elif "disable" in args:
        (root / "timer-active").unlink(missing_ok=True)
    elif not any(command in args for command in ("show", "show-environment", "daemon-reload", "enable", "start")):
        sys.exit(2)
elif tool == "systemd-analyze":
    print(root / "user" / "systemd" / "user")
    print(root / "vendor" / "systemd" / "user")
elif tool == "loginctl":
    if "show-user" in args:
        print((root / "linger").read_text().strip())
    elif "enable-linger" in args:
        if os.environ.get("LINGER_DENIED"):
            sys.exit(1)
        (root / "linger").write_text("yes")
    elif "disable-linger" in args:
        (root / "linger").write_text("no")
    else:
        sys.exit(2)
elif tool == "docker":
    if args == ["compose", "version", "--short"]:
        print("2.39.4")
    elif "--images" in args:
        print("compat-probe")
    elif "config" not in args:
        sys.exit(2)
elif tool == "mv":
    paths = [Path(arg) for arg in args if not arg.startswith("-")]
    os.replace(*paths)
elif tool != "flock":
    sys.exit(2)
'''


class InstallTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        tools = self.root / "bin"
        tools.mkdir()
        fixture = tools / "tool"
        fixture.write_text(f"#!{sys.executable}\n" + TOOLS)
        fixture.chmod(0o700)
        for command in ("systemctl", "systemd-analyze", "loginctl", "docker", "mv", "flock"):
            (tools / command).symlink_to(fixture)
        self.units = self.root / "user" / "systemd" / "user"
        self.units.mkdir(parents=True)
        self.unrelated = self.units / "unrelated.service"
        self.unrelated.write_text("owned outside release")
        (self.root / "linger").write_text("no")
        inbox = self.root / ".release-inbox" / "42-1"
        inbox.mkdir(parents=True)
        for name in ("release.py", "probe.py", "install.sh"):
            shutil.copy2(RELEASE / name, inbox / name)
        self.script = self.root / "install.sh"
        self.script.write_text((RELEASE / "install.sh").read_text().replace("root=/opt/polyu", f'root="{self.root}"')
                               .replace("/usr/bin/loginctl", "loginctl").replace("/usr/bin/python3", sys.executable))
        self.env = {**os.environ, "PATH": f'{tools}:{os.environ["PATH"]}', "INSTALL_FIXTURE": str(self.root),
                    "XDG_CONFIG_HOME": str(self.root / "user")}

    def install(self, mode="watchdog", **settings):
        result = subprocess.run(["bash", str(self.script), "42-1", mode], cwd=self.root, env={**self.env, **settings},
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(self.unrelated.read_text(), "owned outside release")
        return result

    def test_enable_only_current_user_and_install_dedicated_timer(self):
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "linger").read_text(), "yes")
        self.assertTrue((self.units / "polyu-release.timer").exists())
        record = (self.root / "release-state" / "install-42-1").read_text()
        self.assertIn("linger_before=no", record)
        self.assertIn("installed=yes", record)

    def test_observer_installs_without_touching_existing_units_or_linger(self):
        result = self.install("observer", OTHER_UNIT="1", ACTIVE_UNRELATED="1", LINGER_DENIED="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "linger").read_text(), "no")
        self.assertFalse((self.units / "polyu-release.timer").exists())
        scheduler = json.loads((self.root / "release-state" / "scheduler.json").read_text())
        self.assertEqual(scheduler["mode"], "observer")
        self.assertEqual((self.root / ".release-controller" / "current").resolve().name, scheduler["controller"])

    def test_observer_refuses_to_supersede_an_active_worker(self):
        (self.root / "timer-active").touch()
        result = self.install("observer")
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue((self.root / "timer-active").exists())
        self.assertFalse((self.root / ".release-controller").exists())

    def test_observer_refuses_unreadable_or_enabled_inactive_release_units(self):
        for setting in ("UNIT_QUERY_DENIED", "INACTIVE_TIMER_ENABLED"):
            with self.subTest(setting=setting):
                result = self.install("observer", **{setting: "1"})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("observer-preflight", result.stderr)
                self.assertFalse((self.root / ".release-controller").exists())

    def test_active_unrelated_unit_prevents_linger_changes(self):
        result = self.install(OTHER_UNIT="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.root / "linger").read_text(), "no")
        self.assertFalse((self.units / "polyu-release.timer").exists())

    def test_active_non_bus_unit_blocks_linger_without_revealing_its_name(self):
        result = self.install(ACTIVE_UNRELATED="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("other-user-units", result.stderr)
        self.assertNotIn("unrelated.service", result.stderr)
        self.assertEqual((self.root / "linger").read_text(), "no")

    def test_user_override_of_vendor_bus_is_rejected(self):
        result = self.install(BUS_FRAGMENT="/home/user/.config/systemd/user/dbus.socket")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("other-user-units", result.stderr)
        self.assertEqual((self.root / "linger").read_text(), "no")

    def test_vendor_bus_settings_must_be_readable(self):
        result = self.install(BUS_QUERY_FAIL="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("other-user-units", result.stderr)
        self.assertEqual((self.root / "linger").read_text(), "no")

    def test_external_release_unit_dependency_is_left_untouched(self):
        for relation in ("wants", "requires", "upholds"):
            with self.subTest(relation=relation):
                dependency = self.root / "vendor" / "systemd" / "user" / f"polyu-release.timer.{relation}"
                dependency.mkdir(parents=True)
                result = self.install()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("user-unit-conflict", result.stderr)
                self.assertTrue(dependency.exists())
                self.assertEqual((self.root / "linger").read_text(), "no")
                dependency.rmdir()

    def test_unknown_older_systemd_stops_at_version_gate(self):
        result = self.install(SYSTEMD_VERSION="239")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("systemd-compatibility", result.stderr)
        self.assertEqual((self.root / "linger").read_text(), "no")

    def test_existing_unowned_release_unit_is_left_untouched(self):
        unit = self.units / "polyu-release.timer"
        unit.write_text("a timer from another owner")
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ownership record", result.stderr)
        self.assertEqual(unit.read_text(), "a timer from another owner")
        self.assertEqual((self.root / "linger").read_text(), "no")

    def test_reloaded_dropin_stops_enable_and_restores_linger(self):
        result = self.install(RELOAD_OVERRIDE="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("user-unit-reload", result.stderr)
        self.assertNotIn("/private/override.conf", result.stderr)
        self.assertEqual((self.root / "linger").read_text(), "no")
        self.assertFalse((self.units / "polyu-release.timer").exists())

    def test_denied_linger_does_not_leave_timer(self):
        result = self.install(LINGER_DENIED="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.root / "linger").read_text(), "no")
        self.assertFalse((self.units / "polyu-release.timer").exists())

    def test_failed_timer_start_restores_user_linger(self):
        result = self.install(RESTART_FAIL="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.root / "linger").read_text(), "no")
        self.assertFalse((self.units / "polyu-release.timer").exists())
        self.assertIn("failure_restored=1", (self.root / "release-state" / "install-42-1").read_text())
