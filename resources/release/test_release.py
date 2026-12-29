import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import release
from release import Controller, ReleaseError


BASE = "a" * 40
NEXT = "b" * 40
FRONTEND = "c" * 64
RUN = "43-1"


class Fixture(Controller):
    def __init__(self, root):
        super().__init__(root)
        self.directory.mkdir()
        (self.directory / "results").mkdir()
        release.write_bytes(self.directory / "scheduler.json", release.encode({"mode": "watchdog", "controller": self.version}))
        self.current, self.candidate = [
            {"source": version, "news": True, "images": {},
             "inventory": {svc: version if svc in release.ROLL else BASE for svc in release.SERVICE_ORDER}}
            for version in (BASE, NEXT)
        ]
        self.live = self.current["inventory"].copy()
        self.errors = []
        self.switches = []
        self.daemon_ready = True
        self.now = 1000
        self.save({**self.state(), "current": self.current, "monitor_at": self.now, "alert_test": "42-1",
                   "alerts": {"42-1": {"id": "42-1", "synthetic": True, "confirmed": "42-1"}}})

    def queue(self, phase="queued"):
        state = self.state()
        state["tx"] = {"id": RUN, "phase": phase, "candidate": self.candidate, "deadline": self.now + 1000}
        self.save(state)

    def inventory(self):
        return {svc: {"id": image, "health": "healthy", "status": "running"} for svc, image in self.live.items()}

    def docker_ready(self):
        return self.daemon_ready

    def checked_bundle(self, manifest):
        return self.root

    def verify_operations_file(self, *known):
        pass

    def verify_runtime_config(self, bundle):
        pass

    def publish_operations(self, manifest, *previous):
        pass

    def worker_ready(self):
        return True

    def promote(self, state):
        state["current"] = state["tx"]["candidate"]
        state["tx"]["phase"] = "verified"
        self.save(state)

    def roll(self, manifest, other=None):
        self.owned(self.inventory(), manifest, other)
        self.switches.append(manifest["source"])
        self.live["polyu-mcp"] = manifest["inventory"]["polyu-mcp"]
        if self.errors and self.errors[0] == manifest["source"]:
            self.errors.pop(0)
            raise ReleaseError("simulated-partial-roll")
        self.live = manifest["inventory"].copy()

    def verify_site(self, news, nonce, public=False):
        if self.errors and self.errors[0] == ("public" if public else "origin"):
            raise ReleaseError("simulated-network-or-business-failure")
        return FRONTEND


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.controller = Fixture(Path(directory.name))

    def tick(self, seconds=0):
        c = self.controller
        c.now += seconds
        with patch.object(release.time, "time", return_value=c.now):
            c.tick()
        return c.state()["tx"]["phase"]

    def external(self, result="passed", ident=RUN, fingerprint=FRONTEND):
        with patch.object(release.time, "time", return_value=self.controller.now):
            self.controller.acknowledge(ident, fingerprint, result)

    def test_failed_build_never_queues_a_transaction(self):
        c = self.controller
        staged = c.inbox / RUN
        staged.mkdir(parents=True)
        (staged / "request.json").write_text(json.dumps({"source": NEXT, "build": "bad-run"}))
        with patch.object(release.time, "time", return_value=c.now):
            with self.assertRaisesRegex(ReleaseError, "invalid-request"):
                c.stage(RUN, "polyu", "fixture")
        self.assertIsNone(c.state()["tx"])
        self.assertEqual([], c.switches)

    def test_observer_does_not_adopt_even_a_recent_watchdog_heartbeat(self):
        c = self.controller
        release.write_bytes(c.directory / "scheduler.json", release.encode({"mode": "observer", "controller": c.version}))
        self.assertTrue(c.worker_ready())
        self.assertFalse(c.watchdog_ready())
        with self.assertRaisesRegex(ReleaseError, "independent-watchdog-required"):
            c.stage(RUN, "polyu", "fixture")
        with self.assertRaisesRegex(ReleaseError, "independent-watchdog-required"):
            c.repair(BASE, NEXT)
        with self.assertRaisesRegex(ReleaseError, "independent-watchdog-required"):
            c.tick()
        self.assertIsNone(c.state()["tx"])
        self.assertFalse(c.switches)

    def test_observer_deduplicates_failure_and_persists_freeze_without_switching(self):
        c = self.controller
        release.write_bytes(c.directory / "scheduler.json", release.encode({"mode": "observer", "controller": c.version}))
        c.observer_sample("50-1", "unhealthy")
        c.observer_sample("50-1", "unhealthy")
        self.assertIsNone(c.state()["freeze"])
        c.observer_sample("51-1", "unhealthy")
        self.assertEqual(c.state()["freeze"]["reason"], "observer-health-checks-failed")
        self.assertEqual(len(c.pending_alerts()), 1)
        self.assertFalse(c.switches)

    def test_scheduler_capabilities_use_actual_user_runtime_directory(self):
        c = self.controller
        calls = []
        def command(args, timeout, env):
            calls.append((args, env))
            return ""
        with patch.object(c, "command", command):
            self.assertTrue(c.scheduler_capabilities()["user_manager"])
        user_calls = [(args, env) for args, env in calls if "--user" in args]
        self.assertEqual(len(user_calls), 2)
        self.assertTrue(all(env == {"XDG_RUNTIME_DIR": f"/run/user/{os.geteuid()}"} for _, env in user_calls))

    def test_queued_release_expired_without_switch(self):
        c = self.controller
        c.queue()
        self.assertEqual("aborted", self.tick(1001))
        self.assertEqual([], c.switches)

    def test_partial_roll_recovers_previous_version(self):
        c = self.controller
        c.queue()
        c.errors = [NEXT]
        self.assertEqual("recovery-queued", self.tick())
        self.assertEqual([NEXT], c.switches)
        self.assertEqual("recovery-warming", self.tick())
        self.assertEqual("recovered", self.tick())
        self.assertEqual([NEXT, BASE], c.switches)
        self.assertEqual(c.current["inventory"], c.live)
        self.assertEqual([NEXT], c.state()["blocked"])

    def test_durable_interrupted_switch_recovers_when_worker_restarts(self):
        c = self.controller
        c.queue("switching")
        c.live["polyu-mcp"] = NEXT
        self.assertEqual("recovery-queued", self.tick())
        self.assertEqual("recovery-warming", self.tick())
        self.assertEqual("recovered", self.tick())
        self.assertEqual([BASE], c.switches)

    def test_wrong_known_version_restores_baseline(self):
        c = self.controller
        c.queue()
        self.assertEqual("warming", self.tick())
        c.live["polyu-nginx"] = BASE
        self.assertEqual("recovery-queued", self.tick())
        self.assertEqual("recovery-warming", self.tick())
        self.assertEqual("recovered", self.tick())

    def test_foreign_version_freezes_without_switching_over_it(self):
        c = self.controller
        c.queue()
        c.live["polyu-app"] = "foreign"
        self.assertEqual("frozen", self.tick())
        self.assertEqual([], c.switches)
        self.assertEqual("unexpected-image:polyu-app", c.pending_alerts()[0]["reason"])

    def test_runner_disconnect_freezes_healthy_candidate_without_promotion_or_recovery(self):
        c = self.controller
        c.queue()
        self.assertEqual("warming", self.tick())
        self.assertEqual("observing", self.tick())
        self.assertEqual("frozen", self.tick(release.EXTERNAL_WAIT + 1))
        self.assertEqual([NEXT], c.switches)
        self.assertEqual(BASE, c.state()["current"]["source"])

    def test_confirmed_origin_failure_has_priority_over_missing_actions_at_the_deadline(self):
        c = self.controller
        c.queue()
        self.assertEqual("warming", self.tick())
        self.assertEqual("observing", self.tick())
        c.errors = ["origin"]
        self.assertEqual("observing", self.tick(release.EXTERNAL_WAIT - 2 * release.INTERVAL))
        self.assertEqual("observing", self.tick(release.INTERVAL))
        self.assertEqual("recovery-queued", self.tick(release.INTERVAL))
        tx = c.state()["tx"]
        self.assertTrue(tx["reason"].startswith("repeated-origin-failure:"))
        self.assertEqual("unavailable", tx["last_probe"]["actions"])
        c.errors.clear()
        self.assertEqual("recovery-warming", self.tick())
        self.assertEqual("recovered", self.tick())

    def test_confirmed_origin_failure_at_observation_expiry_overrides_stale_actions_evidence(self):
        c = self.controller
        c.queue()
        self.tick()
        self.tick()
        self.external()
        c.errors = ["origin"]
        self.assertEqual("observing", self.tick(release.OBSERVATION_LIMIT - 2 * release.INTERVAL))
        self.assertEqual("observing", self.tick(release.INTERVAL))
        self.assertEqual("recovery-queued", self.tick(release.INTERVAL))
        tx = c.state()["tx"]
        self.assertEqual("unavailable", tx["last_probe"]["actions"])
        self.assertTrue(tx["reason"].startswith("repeated-origin-failure:"))

    def test_stale_or_mismatched_external_evidence_rejected(self):
        c = self.controller
        c.queue()
        self.tick()
        self.tick()
        for ident, fingerprint in (("55-1", FRONTEND), (RUN, "d" * 64)):
            with self.assertRaisesRegex(ReleaseError, "stale-or-invalid"):
                self.external(ident=ident, fingerprint=fingerprint)
        for _ in range(release.OBSERVE // release.INTERVAL):
            self.external()
            self.assertEqual("observing", self.tick(release.INTERVAL))
        self.external()
        self.assertEqual("promoting", self.tick(release.INTERVAL))
        self.assertEqual("verified", self.tick())
        self.assertEqual(NEXT, c.state()["current"]["source"])

    def test_public_failure_requires_distinct_actions_corroboration(self):
        c = self.controller
        c.queue()
        self.tick()
        self.tick()
        c.errors = ["public"]
        for _ in range(3):
            self.external()
            self.assertEqual("observing", self.tick(release.INTERVAL))
        self.external("failed")
        self.assertEqual("observing", self.tick(release.INTERVAL))
        self.assertEqual("observing", self.tick(release.INTERVAL))
        self.assertEqual(1, c.state()["tx"]["public_failures"])
        self.external("failed")
        self.assertEqual("observing", self.tick(release.INTERVAL))
        self.external("failed")
        self.assertEqual("recovery-queued", self.tick(release.INTERVAL))
        self.assertEqual("recovery-warming", self.tick())
        c.errors.clear()
        self.assertEqual("recovered", self.tick())

    def test_recovery_failure_freezes_and_alert_can_be_claimed_once(self):
        c = self.controller
        c.queue()
        c.errors = [NEXT, BASE]
        self.assertEqual("recovery-queued", self.tick())
        self.assertEqual("frozen", self.tick())
        self.assertEqual([NEXT, BASE], c.switches)
        self.assertEqual("recovering-failed:simulated-partial-roll", c.pending_alerts()[0]["reason"])
        with patch.object(release.time, "time", return_value=c.now):
            self.assertTrue(c.claim_alert(RUN, "43-1"))
            self.assertFalse(c.claim_alert(RUN, "44-1"))
        self.assertEqual(1, len(c.pending_alerts()))
        with patch.object(release.time, "time", return_value=c.now + release.ALERT_LEASE):
            self.assertTrue(c.claim_alert(RUN, "44-1"))
        with self.assertRaisesRegex(ReleaseError, "invalid-alert-confirmation"):
            c.confirm_alert(RUN, "43-1")
        c.confirm_alert(RUN, "44-1")
        self.assertEqual([], c.pending_alerts())
        self.assertFalse(c.claim_alert(RUN, "45-1"))

    def test_completed_recovery_is_not_repeated_after_a_worker_restart(self):
        c = self.controller
        c.queue("recovering")
        self.assertEqual("recovery-warming", self.tick())
        self.assertEqual("recovered", self.tick())
        self.assertEqual([], c.switches)

    def test_partial_recovery_resumes_once_after_a_worker_restart(self):
        c = self.controller
        c.queue("recovering")
        c.live["polyu-app"] = NEXT
        self.assertEqual("recovery-warming", self.tick())
        self.assertEqual(2, c.state()["tx"]["recovery_attempts"])
        self.assertEqual("recovered", self.tick())
        self.assertEqual([BASE], c.switches)

    def test_interrupted_retry_exhausts_recovery_budget(self):
        c = self.controller
        c.queue("recovering")
        c.live["polyu-app"] = NEXT
        state = c.state()
        state["tx"]["recovery_attempts"] = release.MAX_RECOVERY_ATTEMPTS
        c.save(state)
        self.assertEqual("frozen", self.tick())
        self.assertEqual("recovering-failed:recovery-attempt-limit", c.state()["tx"]["reason"])
        self.assertEqual([], c.switches)

    def test_interrupted_recovery_waits_for_docker_without_consuming_an_attempt(self):
        c = self.controller
        c.queue("recovering")
        c.live["polyu-app"] = NEXT
        state = c.state()
        state["tx"]["recovery_attempts"] = 1
        c.save(state)
        c.daemon_ready = False
        self.assertEqual("recovering", self.tick())
        deadline = c.now + release.DOCKER_RECOVERY_WAIT
        self.assertEqual(deadline, c.state()["tx"]["docker_wait_until"])
        self.assertEqual("recovering", self.tick(60))
        self.assertEqual(deadline, c.state()["tx"]["docker_wait_until"])
        self.assertEqual(1, c.state()["tx"]["recovery_attempts"])
        self.assertEqual([], c.switches)
        c.daemon_ready = True
        self.assertEqual("recovery-warming", self.tick(60))
        self.assertNotIn("docker_wait_until", c.state()["tx"])
        self.assertEqual(2, c.state()["tx"]["recovery_attempts"])
        self.assertEqual("recovered", self.tick())

    def test_docker_recovery_wait_expires_without_mutating_containers(self):
        c = self.controller
        c.queue("recovering")
        c.live["polyu-app"] = NEXT
        c.daemon_ready = False
        self.assertEqual("recovering", self.tick())
        self.assertEqual("frozen", self.tick(release.DOCKER_RECOVERY_WAIT))
        self.assertEqual("recovery-docker-unavailable", c.state()["tx"]["reason"])
        self.assertEqual([], c.switches)

    def test_inspect_accepts_ghcr_digests_local_ids_and_legacy_tags(self):
        c = self.controller
        configured = {svc: f"ghcr.io/fixture/polyu-agent-{name}@sha256:{'d' * 64}" for svc, name in release.IMAGES.items()}
        configured["polyu-app"] = "sha256:" + "1" * 64
        configured["polyu-nginx"] = "ghcr.io/fixture/polyu-agent-frontend:" + BASE[:12]
        cfg = {"services": {svc: {"image": image} for svc, image in configured.items()}}
        self.assertEqual(configured, c.configured_images(cfg))
        cfg["services"]["polyu-es"]["image"] = "ghcr.io/fixture/polyu-agent-mcp@sha256:" + "d" * 64
        with self.assertRaisesRegex(ReleaseError, "invalid-configured-image:polyu-es"):
            c.configured_images(cfg)

    def test_initial_baseline_requires_exact_historical_registry_digests(self):
        c = self.controller
        state = c.state()
        state["current"] = None
        c.save(state)
        expected_id = "sha256:" + "a" * 64
        expected = {svc: {"ref": f"ghcr.io/fixture/polyu-agent-{name}@sha256:{'d' * 64}",
                          "manifest": "sha256:" + "c" * 64, "config": expected_id}
                    for svc, name in release.IMAGES.items()}
        args = (BASE, "fixture", "drill", "42-1", RUN, FRONTEND)
        with self.assertRaisesRegex(ReleaseError, "baseline-expected-digests-required"):
            c.baseline(*args)
        with self.assertRaisesRegex(ReleaseError, "baseline-expected-digests-required"):
            c.baseline(*args, {**expected, "extra": expected["polyu-es"]})
        c.bundle_directory.mkdir()
        for file in release.FILES:
            (c.root / file).write_text("fixture")
        c.live = {svc: expected_id for svc in release.SERVICE_ORDER}
        cfg = {"services": {svc: {"image": identity["ref"].split("@", 1)[0] + ":" + BASE[:12]}
                            for svc, identity in expected.items()}}

        def image(configured):
            repo = configured.rsplit(":", 1)[0]
            return {"id": expected_id, "revision": "upstream OCI revision",
                    "digests": [f"{repo}@sha256:{'c' * 64}"]}

        with patch.object(c, "env_pin", return_value=FRONTEND), patch.object(c, "config", return_value=cfg), patch.object(c, "image", image):
            with self.assertRaisesRegex(ReleaseError, "invalid-baseline-expected-digest:polyu-es"):
                c.baseline(*args, {**expected, "polyu-es": expected["polyu-app"]})
            wrong = {**expected, "polyu-es": {**expected["polyu-es"], "config": "sha256:" + "9" * 64}}
            with self.assertRaisesRegex(ReleaseError, "baseline-image-mismatch:polyu-es"):
                c.baseline(*args, wrong)
            self.assertIsNone(c.state()["current"])
            self.assertEqual([], list(c.bundle_directory.iterdir()))
            c.live["polyu-es"] = "sha256:" + "e" * 64
            with self.assertRaisesRegex(ReleaseError, "baseline-image-mismatch:polyu-es"):
                c.baseline(*args, expected)
            c.live["polyu-es"] = expected_id
            current = c.baseline(*args, expected)
        self.assertEqual({svc: entry["ref"] for svc, entry in expected.items()},
                         {svc: entry["ref"] for svc, entry in current["images"].items()})

    def test_containerd_requires_the_exact_running_platform_manifest(self):
        controller = self.controller
        index, manifest, config = ("sha256:" + digit * 64 for digit in "dca")
        expected = {svc: {"ref": f"ghcr.io/fixture/polyu-agent-{name}@{index}", "manifest": manifest, "config": config}
                    for svc, name in release.IMAGES.items()}
        cfg = {"services": {svc: {"image": item["ref"].split("@", 1)[0] + ":" + BASE[:12]}
                            for svc, item in expected.items()}}
        live = {svc: {"id": index, "container": "b" * 64} for svc in release.IMAGES}
        image = {"id": index, "descriptor": {"digest": index, "mediaType": "application/vnd.oci.image.index.v1+json"}}
        platform = {"digest": manifest, "mediaType": "application/vnd.oci.image.manifest.v1+json",
                    "platform": {"os": "linux", "architecture": "amd64"}}
        with patch.object(controller, "image", return_value=image), patch.object(
                controller, "running_image_descriptor", return_value=platform) as inspect:
            images, checks = controller.baseline_identity(BASE, "fixture", expected, cfg, live)
            self.assertTrue(all(row["verified"] for row in checks.values()))
            self.assertTrue(all(row["id"] == index for row in images.values()))
            for invalid in (None, {**platform, "digest": index}, {**platform, "platform": {"os": "linux", "architecture": "arm64"}}):
                with self.subTest(descriptor=invalid):
                    inspect.return_value = invalid
                    _, checks = controller.baseline_identity(BASE, "fixture", expected, cfg, live)
                    self.assertTrue(all(not row["verified"] for row in checks.values()))
            inspect.return_value = platform
            live["polyu-es"]["id"] = "sha256:" + "e" * 64
            self.assertFalse(controller.baseline_identity(BASE, "fixture", expected, cfg, live)[1]["polyu-es"]["verified"])
            live["polyu-es"]["id"] = index
            image["descriptor"]["digest"] = manifest
            self.assertFalse(controller.baseline_identity(BASE, "fixture", expected, cfg, live)[1]["polyu-es"]["verified"])

    def test_read_only_image_evidence_accepts_the_predecessor_controller_state(self):
        controller = self.controller
        state = controller.state()
        controller.save({**state, "current": None})
        release.write_bytes(controller.directory / "scheduler.json",
                            release.encode({"mode": "observer", "controller": "f" * 64}))
        self.assertEqual("unverified", controller.scheduler())
        with patch.object(controller, "config", return_value={}), patch.object(
                controller, "baseline_identity", return_value=({}, {})) as match:
            controller.image_evidence(BASE, "fixture", {})
            match.assert_called_once()
            self.assertIsNone(controller.state()["current"])
            controller.save({**controller.state(), "freeze": {"id": RUN, "source": BASE, "reason": "fixture"}})
            with self.assertRaisesRegex(ReleaseError, "commissioning-production-frozen-or-active"):
                controller.image_evidence(BASE, "fixture", {})

    def test_running_manifest_is_tied_to_the_immutable_container_and_image_ids(self):
        controller = self.controller
        runtime = {"container": "a" * 64, "id": "sha256:" + "b" * 64}
        changed = {"Id": runtime["container"], "Image": "sha256:" + "c" * 64,
                   "ImageManifestDescriptor": {"digest": "sha256:" + "d" * 64}}
        with patch.object(controller, "docker", return_value=json.dumps(changed)) as docker:
            with self.assertRaisesRegex(ReleaseError, "running-image-identity-changed"):
                controller.running_image_descriptor(runtime)
            docker.assert_called_once_with("container", "inspect", "--format", "{{json .}}", runtime["container"])

    def test_timer_gap_resets_the_observation_even_with_a_recent_actions_probe(self):
        c = self.controller
        c.queue()
        self.tick()
        self.tick()
        for _ in range(4):
            self.external()
            self.assertEqual("observing", self.tick(release.INTERVAL))
        self.assertEqual(4, c.state()["tx"]["healthy_samples"])
        c.now += 65
        self.external()
        self.assertEqual("observing", self.tick(release.INTERVAL))
        tx = c.state()["tx"]
        self.assertEqual(1, tx["healthy_samples"])
        self.assertEqual(c.now, tx["healthy_since"])

    def test_observation_expiry_takes_priority_over_a_late_success(self):
        c = self.controller
        c.queue()
        self.tick()
        self.tick()
        for _ in range(10):
            self.external()
            self.assertEqual("observing", self.tick(release.INTERVAL))
        c.now += release.OBSERVATION_LIMIT - 10 * release.INTERVAL
        self.external()
        self.assertEqual("frozen", self.tick())
        self.assertEqual(BASE, c.state()["current"]["source"])

    def test_expired_or_replayed_maintenance_approval_is_rejected(self):
        c = self.controller
        state = c.state()
        state["maintenance_at"] = c.now - 1
        c.save(state)
        for approved_at in (c.now - 1, c.now + 1, c.now - release.MAINTENANCE_APPROVAL_TTL - 1):
            with patch.object(release.time, "time", return_value=c.now):
                with patch.object(release, "maintenance_approval", return_value={"approved_at": approved_at, "baseline": {}}):
                    with self.assertRaisesRegex(ReleaseError, "invalid-maintenance-approval"):
                        c.enroll_maintenance()
        self.assertEqual(BASE, c.state()["current"]["source"])

    def test_maintenance_approval_rejects_writable_directories_and_symlinks(self):
        fake_root = self.controller.root
        protected = fake_root / "etc" / "polyu-release"
        protected.mkdir(parents=True)
        protected.parent.chmod(0o755)
        protected.chmod(0o755)
        marker = protected / "maintenance.json"
        marker.write_text('{"approved_at":1000,"baseline":{}}')
        marker.chmod(0o644)
        open_file, fstat = os.open, os.fstat

        def open_fixture(path, *args, **kwargs):
            return open_file(fake_root if path == "/" else path, *args, **kwargs)

        def stat_fixture(fd):
            data = fstat(fd)
            return SimpleNamespace(st_uid=0, st_size=data.st_size, st_mode=data.st_mode)

        with patch.object(os, "open", side_effect=open_fixture), patch.object(os, "fstat", side_effect=stat_fixture):
            self.assertEqual(1000, release.maintenance_approval()["approved_at"])
            protected.chmod(0o775)
            with self.assertRaisesRegex(ReleaseError, "untrusted-maintenance-approval-directory"):
                release.maintenance_approval()
            protected.chmod(0o755)
            marker.chmod(0o664)
            with self.assertRaisesRegex(ReleaseError, "untrusted-maintenance-approval-file"):
                release.maintenance_approval()
            marker.rename(protected / "other.json")
            marker.symlink_to("other.json")
            with self.assertRaises(OSError):
                release.maintenance_approval()

    def test_compatibility_failure_blocks_staging(self):
        c = self.controller
        staged = c.inbox / RUN
        staged.mkdir(parents=True)
        c.current["compatibility"] = "compatible"
        c.save({**c.state(), "current": c.current})
        (staged / "request.json").write_text(json.dumps({
            "source": NEXT, "previous": BASE, "controller": c.version, "build": "42-1",
            "compatibility": "new-database-format", "audit": "skipped",
        }))
        with patch.object(release.time, "time", return_value=c.now):
            with self.assertRaisesRegex(ReleaseError, "invalid-request"):
                c.stage(RUN, "polyu", "fixture")
        self.assertIsNone(c.state()["tx"])

    def test_failed_promotion_recovers_owned_candidate_on_new_tick(self):
        c = self.controller
        c.queue("promoting")
        c.live = c.candidate["inventory"].copy()
        with patch.object(c, "promote", side_effect=ReleaseError("runtime-compose-config-mismatch")):
            self.assertEqual("recovery-queued", self.tick())
        self.assertEqual("promotion-failed:runtime-compose-config-mismatch", c.state()["tx"]["reason"])
        self.assertEqual([], c.switches)
        self.assertEqual("recovery-warming", self.tick())
        self.assertEqual("recovered", self.tick())
        self.assertEqual([BASE], c.switches)
        self.assertEqual(BASE, c.state()["current"]["source"])

    def test_failed_promotion_cannot_recover_over_an_unknown_image(self):
        c = self.controller
        c.queue("promoting")
        c.live = c.candidate["inventory"].copy()
        c.live["polyu-app"] = "foreign"
        with patch.object(c, "promote", side_effect=release.VersionError("unexpected-image:polyu-app")):
            self.assertEqual("recovery-queued", self.tick())
        self.assertEqual("frozen", self.tick())
        self.assertEqual("recovery-queued-failed:unexpected-image:polyu-app", c.state()["tx"]["reason"])
        self.assertEqual([], c.switches)

    def test_no_fresh_monitor_prevents_even_queued_switch(self):
        c = self.controller
        c.queue()
        state = c.state()
        state["monitor_at"] = None
        c.save(state)
        self.assertEqual("aborted", self.tick())
        self.assertEqual("release-monitor-not-ready", c.state()["tx"]["reason"])
        self.assertEqual([], c.switches)

    def test_docker_commands_share_the_timers_absolute_budget(self):
        c = self.controller
        c.tick_deadline = 105
        with patch.object(release.time, "monotonic", side_effect=[104, 106]):
            with patch.object(release.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, b"ok")) as command:
                self.assertEqual("ok", c.command(["docker", "ps"], timeout=30))
                self.assertEqual(1, command.call_args.kwargs["timeout"])
                with self.assertRaisesRegex(ReleaseError, "tick-budget-exhausted"):
                    c.command(["docker", "ps"], timeout=30)
                command.assert_called_once()


if __name__ == "__main__":
    unittest.main()
