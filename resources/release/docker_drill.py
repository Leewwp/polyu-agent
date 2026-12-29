"""Use an isolated Compose project to run the same release worker over two image versions."""

import json
import os
import re
import secrets
import subprocess
import tarfile
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

import release
from probe import probe


SERVER = r'''
import http.server
import json
import os
import re
import ssl
import sys
import urllib.request

role, = sys.argv[1:]
version = os.environ["FIXTURE_VERSION"]

class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/health":
            body, media = b"ok", "text/plain"
        elif role == "gateway" and path.startswith("/api/"):
            with urllib.request.urlopen("http://polyu-app:8000" + self.path, timeout=3) as upstream:
                body, media = upstream.read(), upstream.headers.get_content_type()
        elif role == "gateway" and path == "/":
            body = f'<script type="module" src="/assets/{version}.js"></script>'.encode()
            media = "text/html"
        elif role == "gateway" and version != "missing-js" and path == f"/assets/{version}.js":
            body, media = f'export const release = "{version}";'.encode(), "text/javascript"
        elif role == "app" and path.endswith("/user/me"):
            body = json.dumps({"code": "A000001", "message": "未登录或登录已过期", "data": None}).encode()
            media = "application/json"
        elif role == "app" and path.endswith("/news/list"):
            body, media = b'{"code":"0","data":{"records":[]}}', "application/json"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", media)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass

server = http.server.ThreadingHTTPServer(("0.0.0.0", 8000), Handler)
if role == "gateway":
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain("/tls/cert.pem", "/tls/key.pem")
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
server.serve_forever()
'''


class Drill(release.Controller):
    def __init__(self, root):
        super().__init__(root)
        self.project = f"polyu-release-drill-{secrets.token_hex(4)}"
        self.failed_bundle = None
        self.fail_public = False
        self.fail_origin = False
        self.fixture_registry = {}
        self.fixture_digests = {}
        self.interrupt_bundle = None

    def docker(self, *args, **kwargs):
        if args[0] == "login":
            auth = Path(kwargs["env"]["DOCKER_CONFIG"]) / "config.json"
            check(release.read(auth) == {"auths": {"ghcr.io": {}}}, "registry helper bypassed isolated configuration")
            return ""
        if args[0] == "pull" and args[1] in self.fixture_registry:
            return ""
        if args[0] == "pull":
            raise RuntimeError("the drill may only use fixture images")
        return super().docker(*args, **kwargs)

    def image(self, ref):
        if ref in self.fixture_registry:
            local = super().image(self.fixture_registry[ref])
            return {**local, "digests": [ref]}
        local = super().image(ref)
        return {**local, "digests": self.fixture_digests.get(local["id"], local["digests"])}

    def compose(self, bundle, *args, **kwargs):
        if bundle.name == self.interrupt_bundle and args[0] == "up" and args[-1] == "polyu-app":
            os._exit(73)
        if bundle.name == self.failed_bundle and args[0] == "up" and args[-1] == "polyu-app":
            raise release.ReleaseError("injected-app-roll-failure")
        return super().compose(bundle, *args, **kwargs)

    def verify_site(self, news, nonce, public=False):
        if public and self.fail_public:
            raise release.ReleaseError("injected-host-public-dns-failure")
        if not public and self.fail_origin:
            raise release.ReleaseError("injected-origin-failure")
        port = self.compose(self.root, "port", "polyu-nginx", "8000").rsplit(":", 1)[1]
        try:
            return probe("https://localhost:" + port, news, nonce, origin="127.0.0.1", ca_file=self.root / "cert.pem",
                         deadline=self.tick_deadline)
        except release.ProbeError as exc:
            raise release.ReleaseError(str(exc)) from exc

    def wait_for(self, phase, tries=90):
        for _ in range(tries):
            with self.locked():
                self.tick()
            tx = self.state()["tx"]
            if tx["phase"] == phase:
                return tx
            if tx["phase"] in ("aborted", "frozen"):
                raise RuntimeError(json.dumps(self.status(tx)))
            release.time.sleep(1)
        raise RuntimeError(f"expected {phase}, got {tx['phase']}")

    def wait_healthy(self):
        for _ in range(30):
            if self.ready(self.inventory()):
                return
            release.time.sleep(1)
        raise RuntimeError("isolated stack did not become healthy")

    def advance_time(self, **fields):
        state = self.state()
        state["tx"].update(fields)
        self.save(state)

    def complete_observation(self):
        tx = self.wait_for("observing")
        for sample in range(1, release.MIN_HEALTHY_SAMPLES + 3):
            with patch.object(release.time, "time", return_value=tx["since"] + sample * release.INTERVAL):
                self.acknowledge(tx["id"], tx["fingerprint"], "passed")
                with self.locked():
                    self.tick()
            if self.state()["tx"]["phase"] == "promoting":
                return tx
        raise RuntimeError("continuous observation did not produce a promotion")


def check(condition, failure):
    if not condition:
        raise RuntimeError(failure)


def main():
    with tempfile.TemporaryDirectory(prefix="polyu-guard-drill-") as tmp:
        root = Path(tmp)
        controller = Drill(root)
        base_tag = f"{controller.project}:baseline"
        broken_tag = f"{controller.project}:missing-js"
        healthy_tag = f"{controller.project}:healthy"
        maintenance_tag = f"{controller.project}:maintenance"
        next_tag = f"{controller.project}:next"
        fixture_owner = controller.project
        fixture_refs = {svc: f"ghcr.io/{fixture_owner}/polyu-agent-{name}" for svc, name in release.IMAGES.items()}
        fixture_tags = {svc: f"{ref}:{'a' * 12}" for svc, ref in fixture_refs.items()}
        try:
            context = root / "fixture"
            context.mkdir()
            (context / "server.py").write_text(SERVER)
            (context / "Dockerfile").write_text(
                "FROM python:3-alpine\nARG VERSION\nENV FIXTURE_VERSION=$VERSION\nCOPY server.py /server.py\n"
            )
            subprocess.run(["openssl", "req", "-new", "-x509", "-days", "1", "-nodes", "-newkey", "rsa:2048",
                            "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
                            "-keyout", str(root / "key.pem"), "-out", str(root / "cert.pem")],
                           check=True, capture_output=True)
            for tag, sha in ((base_tag, "a" * 40), (broken_tag, "b" * 40), (healthy_tag, "c" * 40),
                             (maintenance_tag, "e" * 40), (next_tag, "f" * 40)):
                subprocess.run(["docker", "build", "--tag", tag, "--label", "org.opencontainers.image.revision=" + sha,
                                "--build-arg", "VERSION=" + tag.split(":")[1],
                                str(context)], check=True, capture_output=True, timeout=180)
            for tag in fixture_tags.values():
                controller.docker("tag", base_tag, tag)
            roles = {"polyu-nginx": "gateway", "polyu-app": "app"}
            services = {}
            for service in release.SERVICE_ORDER:
                service_cfg = {
                    "image": fixture_tags.get(service, base_tag), "init": True, "command": ["python", "/server.py", roles.get(service, "worker")],
                    "healthcheck": {"test": ["CMD", "python", "-c", "import socket; socket.create_connection(('localhost',8000),2)"],
                                    "interval": "1s", "timeout": "2s", "retries": 30},
                }
                if service == "polyu-nginx":
                    service_cfg["ports"] = ["127.0.0.1::8000"]
                    service_cfg["volumes"] = ["./cert.pem:/tls/cert.pem:ro", "./key.pem:/tls/key.pem:ro"]
                if service == "polyu-app":
                    service_cfg["environment"] = {"RAG_NEWS_ENABLED": "${RAG_NEWS_ENABLED:-true}"}
                services[service] = service_cfg
            (root / release.FILES[0]).write_text(json.dumps({"services": services}))
            for name in release.FILES[1:]:
                (root / name).write_text("-- isolated release drill\n")
            controller.env_file.touch(mode=0o600)
            os.chmod(controller.env_file, 0o600)
            controller.directory.mkdir(mode=0o700)
            controller.bundle_directory.mkdir()
            (controller.directory / "results").mkdir()
            (controller.directory / "config.key").write_bytes(secrets.token_bytes(32))
            controller.compose(root, "up", "-d", "--wait", "--pull", "never", timeout=90)
            inventory = controller.inventory()
            check(controller.ready(inventory), "fixture services failed initial health checks")
            baseline_id = controller.image(base_tag)["id"]
            candidate_id = controller.image(broken_tag)["id"]
            check(baseline_id != candidate_id, "fixture image versions are indistinguishable")

            def prepare(label, sha, rolling):
                images = {
                    svc: {"id": rolling if svc in release.ROLL else baseline_id,
                          "ref": f"ghcr.io/fixture/polyu-agent-{name}@sha256:{sha[0] * 64}"}
                    for svc, name in release.IMAGES.items()
                }
                bundle = controller.materialize(root, label, images)
                pinned = {svc: images[svc]["id"] if svc in images else inventory[svc]["id"]
                          for svc in release.SERVICE_ORDER}
                return controller.manifest(bundle, {"source": sha, "build": "11-1", "compatibility": "drill"},
                                           images, pinned, True)

            healthy = prepare("healthy", "c" * 40, controller.image(healthy_tag)["id"])
            healthy["operations_managed"] = True
            first = controller.verify_site(True, "drill-baseline")
            controller.verify_runtime_config(root)

            def queue(ident, proposed):
                state = controller.state()
                if (root / release.FILES[0]).read_bytes() == controller.operations_file(controller.bundle_directory / baseline["bundle"]):
                    baseline["operations_managed"] = True
                state.update(current=baseline, freeze=None, repair=None, monitor_at=release.time.time(),
                             tx={"id": ident, "phase": "queued", "candidate": proposed,
                                 "deadline": release.time.time() + 120})
                controller.save(state)

            governance = "d" * 40
            check(controller.commission_verify(governance, "a" * 40, capture=True)["services"] == 9,
                  "commissioning snapshot did not include every runtime service")
            scheduler_file = controller.directory / "scheduler.json"
            release.write_bytes(scheduler_file, release.encode({"mode": "observer", "controller": controller.version}))
            controller.heartbeat()
            controller.observer_sample("11-3", "healthy")
            baseline_image = controller.image(base_tag)
            target = baseline_image["descriptor"]
            platform = controller.running_image_descriptor(inventory["polyu-app"])
            platform_digest = "sha256:" + "b" * 64
            target_digest = "sha256:" + "a" * 64
            config_digest = baseline_id
            fixture_platform = release.BASELINE_PLATFORM
            if target:
                target_digest, platform_digest = target["digest"], platform["digest"]
                archive_path = root / "baseline-image.tar"
                controller.docker("image", "save", "--output", str(archive_path), base_tag, timeout=60)
                with tarfile.open(archive_path) as archive:
                    platform_manifest = json.load(archive.extractfile(platform_digest.replace("sha256:", "blobs/sha256/")))
                    config_digest = platform_manifest["config"]["digest"]
                    config = json.load(archive.extractfile(config_digest.replace("sha256:", "blobs/sha256/")))
                    fixture_platform = (config["os"], config["architecture"])
                archive_path.unlink()
            fixture_digests = {svc: f"{ref}@{target_digest}" for svc, ref in fixture_refs.items()}
            controller.fixture_digests[baseline_id] = list(fixture_digests.values())
            expected = {svc: {"ref": ref, "manifest": platform_digest, "config": config_digest}
                        for svc, ref in fixture_digests.items()}
            with patch.object(release, "BASELINE_PLATFORM", fixture_platform):
                controller.image_evidence("a" * 40, fixture_owner, expected)
                check(controller.state()["current"] is None, "image evidence modified the active baseline")
                controller.baseline("a" * 40, fixture_owner, "drill", "11-1", "11-2", first, expected)
            state = controller.state()
            baseline = state["current"]
            check(state["current"]["source"] == "a" * 40 and controller.scheduler() == "observer"
                  and not controller.watchdog_ready(), "observer enrollment must not enable the watchdog")
            try:
                controller.stage("12-99", "fixture", "fixture-token")
            except release.ReleaseError as exc:
                check(str(exc) == "independent-watchdog-required", "observer staging lacked a scheduler fence")
            else:
                raise RuntimeError("observer enrollment permitted an application rollout")
            check(controller.inventory() == inventory, "observer enrollment changed production fixture containers")
            print("PASS: scheduled observer registered the existing runtime without acquiring rollout permission.", flush=True)
            release.write_bytes(scheduler_file, release.encode({"mode": "watchdog", "controller": controller.version}))
            controller.save({**state, "alert_test": "11-1",
                             "alerts": {"11-1": {"id": "11-1", "synthetic": True, "confirmed": "11-1"}}})
            controller.record_monitor()
            controller.tick()
            check(controller.inventory() == inventory and controller.state()["tx"] is None,
                  "baseline registration or monitor changed running containers")
            check(controller.worker_ready() and controller.monitor_ready(controller.state()), "monitor is not ready")
            prior_runtime = release.read(controller.directory / ("commission-" + governance + ".json"))["runtime"]
            check_runtime = controller.commissioning_snapshot()
            check(check_runtime == prior_runtime, "host snapshot drift fields: " + ",".join(
                name for name in check_runtime if check_runtime[name] != prior_runtime[name]))
            receipt = controller.commission_verify(governance, "a" * 40, capture=False, expected_controller=controller.version)
            check(receipt == {"source": "a" * 40, "runtime_unchanged": True, "services": 9}, "safe receipt was not returned")
            (root / release.FILES[1]).write_bytes(b"-- changed privately\n")
            try:
                controller.commission_verify(governance, "a" * 40, capture=False, expected_controller=controller.version)
            except release.ReleaseError as exc:
                check(str(exc) == "commissioning-runtime-drift", "unexpected drift rejection")
            else:
                raise RuntimeError("commissioning accepted modified runtime configuration")
            (root / release.FILES[1]).write_text("-- isolated release drill\n")
            print("PASS: host-only comparison kept nine containers unchanged and rejected configuration drift.", flush=True)
            idle_state = controller.state()
            controller.fail_origin = True
            for index in range(3):
                state = controller.state()
                state["baseline_probe"] = {"at": 0, "misses": index}
                controller.save(state)
                controller.tick()
            check(controller.state()["freeze"]["reason"] == "baseline-origin-or-runtime-unhealthy"
                  and len(controller.pending_alerts()) == 1 and controller.inventory() == inventory,
                  "unsupervised idle origin failure did not freeze safely")
            controller.fail_origin = False
            controller.save(idle_state)
            print("PASS: independent host froze and queued one incident while the release inbox was offline.", flush=True)
            bad_inbox = controller.inbox / "12-1"
            bad_inbox.mkdir(parents=True)
            (bad_inbox / "request.json").write_text('{"source":"invalid-build"}')
            try:
                controller.stage("12-1", "fixture", "fixture-token")
            except release.ReleaseError as exc:
                check(str(exc) == "invalid-request", "incorrect build failure")
            else:
                raise RuntimeError("invalid build entered the release queue")
            check(controller.state()["tx"] is None, "failed build created a transaction")
            controller.owned(controller.inventory(), baseline, exact=True)
            print("PASS: rejected build evidence, baseline runtime unchanged.", flush=True)

            def prepare_request(ident, compose, previous=baseline, source="b" * 40, image_tag=broken_tag):
                inbox = controller.inbox / ident
                inbox.mkdir()
                (inbox / release.FILES[0]).write_text(json.dumps(compose))
                for name in release.FILES[1:]:
                    (inbox / name).write_bytes((root / name).read_bytes())
                refs = {svc: f"ghcr.io/fixture/polyu-agent-{release.IMAGES[svc]}@sha256:{source[0] * 64}" for svc in release.ROLL}
                controller.fixture_registry.update({ref: image_tag for ref in refs.values()})
                (inbox / "request.json").write_text(json.dumps({
                    "source": source, "previous": previous["source"], "build": "12-1", "compatibility": previous["compatibility"],
                    "controller": controller.version, "audit": "skipped", "images": refs,
                }))

            topology = json.loads(json.dumps(services))
            topology["polyu-app"]["volumes_from"] = ["polyu-nginx:ro"]
            prepare_request("12-2", {"services": topology})
            try:
                controller.stage("12-2", "fixture", "fixture-token")
            except release.ReleaseError as exc:
                check(str(exc) == "compose-service-topology-change:polyu-app", f"unexpected topology rejection: {exc}")
            else:
                raise RuntimeError("candidate inherited different mounts")
            check(controller.state()["tx"] is None, "rejected topology was queued")
            controller.owned(controller.inventory(), baseline, exact=True)
            print("PASS: Compose volumes_from rejected before any service changed.", flush=True)

            prepare_request("13-1", {"services": services})
            controller.stage("13-1", "fixture", "fixture-token")
            staged = controller.state()["tx"]
            check(staged["phase"] == "queued", "unchanged Compose topology did not stage")
            candidate = staged["candidate"]
            controller.owned(controller.inventory(), baseline, exact=True)
            print("PASS: staging pinned inspected image revisions and queued the candidate without switching.", flush=True)
            controller.wait_for("warming")
            controller.wait_healthy()
            actual = controller.inventory()
            check(all(actual[svc]["id"] == candidate_id for svc in release.ROLL),
                  "candidate image IDs do not match running app, nginx and MCP")
            check(actual["polyu-es"]["id"] == baseline_id, "stateful search image changed")
            try:
                controller.verify_site(True, "drill-broken")
            except release.ReleaseError as exc:
                check(str(exc) == "vite-module-missing:http-404", f"expected missing JS probe result, got {exc}")
            else:
                raise RuntimeError("missing JavaScript was accepted")
            controller.advance_time(deadline=release.time.time() - 1)
            controller.wait_for("recovery-queued")
            interrupted = subprocess.run([sys.executable, "-B", __file__, "--interrupt-recovery", str(root), controller.project],
                                         timeout=160)
            check(interrupted.returncode == 73, "worker was not interrupted while recovering")
            partial = controller.inventory()
            check(partial["polyu-mcp"]["id"] == baseline_id and partial["polyu-app"]["id"] == candidate_id,
                  "interruption did not leave a partial rollback")
            subprocess.run([sys.executable, "-B", __file__, "--recover", str(root), controller.project],
                           check=True, timeout=160)
            tx = controller.state()["tx"]
            check("vite-module-missing" in tx["reason"], "wrong rollback trigger")
            check(tx["recovery_attempts"] == 2, "interrupted rollback was not resumed within its attempt limit")
            check(controller.verify_site(True, "drill-restored") == first, "baseline frontend fingerprint changed")
            controller.owned(controller.inventory(), baseline, exact=True)
            check(controller.state()["current"]["source"] == baseline["source"], "baseline ledger advanced on failure")
            check(candidate["source"] in controller.state()["blocked"], "bad SHA was not quarantined")
            print("PASS: missing JS triggered rollback, interrupted after MCP, then an independent process resumed and quarantined the candidate.", flush=True)

            queue("14-1", healthy)
            controller.failed_bundle = healthy["bundle"]
            controller.wait_for("recovery-queued")
            partial = controller.inventory()
            check(partial["polyu-mcp"]["id"] == healthy["inventory"]["polyu-mcp"], "MCP was not switched first")
            check(partial["polyu-app"]["id"] == baseline_id, "application switched before the injected failure")
            controller.wait_for("recovered")
            controller.owned(controller.inventory(), baseline, exact=True)
            print("PASS: partial switch recovered in a new tick, MCP changed before application.", flush=True)

            queue("15-1", healthy)
            controller.failed_bundle = None
            controller.wait_for("warming")
            controller.compose(controller.bundle_directory / baseline["bundle"], "up", "-d", "--no-deps", "polyu-nginx")
            controller.wait_for("recovery-queued")
            controller.wait_for("recovered")
            print("PASS: unexpected known gateway version recovered safely.", flush=True)

            queue("16-1", healthy)
            controller.wait_for("observing")
            controller.fail_public = True
            for _ in range(3):
                tx = controller.state()["tx"]
                controller.acknowledge(tx["id"], tx["fingerprint"], "passed")
                controller.advance_time(next_probe=0)
                controller.wait_for("observing")
                check(controller.state()["tx"]["last_probe"]["public"] == "injected-host-public-dns-failure",
                      "public outage was not recorded")
            controller.advance_time(next_probe=0, since=release.time.time() - release.OBSERVATION_LIMIT - 1)
            controller.wait_for("frozen")
            controller.owned(controller.inventory(), healthy, exact=True)
            print("PASS: isolated host public DNS failure preserved the running candidate and froze promotion at the deadline.", flush=True)
            controller.fail_public = False
            controller.roll(baseline, healthy)
            controller.wait_healthy()

            queue("17-1", healthy)
            controller.wait_for("observing")
            controller.advance_time(next_probe=0, since=release.time.time() - release.EXTERNAL_WAIT - 1)
            controller.wait_for("frozen")
            controller.owned(controller.inventory(), healthy, exact=True)
            print("PASS: missing Actions evidence froze without declaring success or rolling back a healthy origin.", flush=True)
            controller.roll(baseline, healthy)
            controller.wait_healthy()

            queue("17-2", healthy)
            tx = controller.wait_for("observing")
            controller.fail_origin = True
            for left in (2, 1, 0):
                sample_at = tx["since"] + release.EXTERNAL_WAIT - left * release.INTERVAL
                with patch.object(release.time, "time", return_value=sample_at):
                    with controller.locked():
                        controller.tick()
            failed = controller.state()["tx"]
            check(failed["phase"] == "recovery-queued" and failed["reason"] == "repeated-origin-failure:injected-origin-failure",
                  "missing Actions evidence took priority over repeated origin failure")
            controller.fail_origin = False
            controller.wait_for("recovered")
            controller.owned(controller.inventory(), baseline, exact=True)
            print("PASS: independently confirmed origin regression recovered at the missing-Actions deadline.", flush=True)

            queue("18-1", candidate)
            controller.wait_for("warming")
            controller.wait_healthy()
            controller.advance_time(deadline=0)
            controller.wait_for("recovery-queued")
            controller.failed_bundle = baseline["bundle"]
            controller.wait_for("frozen")
            event = next(event for event in controller.pending_alerts() if event["id"] == "18-1")
            check(event["reason"] == "recovering-failed:injected-app-roll-failure", "recovery failure did not become a durable alert")
            controller.failed_bundle = None
            controller.roll(baseline, candidate)
            controller.wait_healthy()
            print("PASS: failed recovery froze the incident and retained the pending alert across ticks.", flush=True)

            queue("18-2", healthy)
            controller.complete_observation()
            bundle = controller.bundle_directory / healthy["bundle"]
            (root / release.FILES[0]).write_bytes(controller.operations_file(bundle))
            override = root / "injected-runtime-drift.json"
            override.write_text('{"services":{"polyu-app":{"environment":{"RAG_NEWS_ENABLED":"false"}}}}')
            altered = json.loads(controller.operations_file(bundle))
            altered["include"][0]["path"].append(str(override))
            entry = root / "injected-operations.json"
            entry.write_text(json.dumps(altered))
            controller.compose(root, "up", "-d", "--no-deps", "--force-recreate", "polyu-app", entry=entry)
            controller.wait_healthy()
            controller.owned(controller.inventory(), healthy, exact=True)
            failed = controller.wait_for("recovery-queued")
            check(failed["reason"] == "promotion-failed:runtime-compose-config-mismatch", "wrong promotion failure")
            controller.wait_for("recovered")
            controller.owned(controller.inventory(), baseline, exact=True)
            check(controller.state()["current"]["source"] == baseline["source"], "promotion failure advanced the ledger")
            check((root / release.FILES[0]).read_bytes() == controller.operations_file(controller.bundle_directory / baseline["bundle"]),
                  "promotion failure left standard Compose on the rejected candidate")
            print("PASS: same-image runtime drift blocked promotion and restored the verified runtime and operations entry.", flush=True)

            queue("19-1", healthy)
            tx = controller.complete_observation()
            controller.wait_for("verified")
            check(controller.config(root) == controller.config(controller.bundle_directory / healthy["bundle"]),
                  "standard operations compose diverges from the verified bundle")
            controller.verify_runtime_config(root)
            controller.env_file.write_text("RAG_NEWS_ENABLED=false\n")
            current = controller.state()["current"]
            try:
                controller.checked_bundle(current)
            except release.ReleaseError as exc:
                check(str(exc) == "production-configuration-changed", "wrong env drift reason")
            else:
                raise RuntimeError("unvalidated env was accepted")
            try:
                controller.baseline(healthy["source"], "fixture", "drill", "11-1", "20-1", tx["fingerprint"])
            except release.ReleaseError as exc:
                check(str(exc) == "runtime-compose-config-mismatch", "runtime drift was not identified")
            else:
                raise RuntimeError("env revalidation accepted a configuration not loaded by the running app")
            controller.compose(root, "up", "-d", "--no-deps", "--force-recreate", "polyu-app")
            controller.wait_healthy()
            controller.baseline(healthy["source"], "fixture", "drill", "11-1", "20-1", tx["fingerprint"])
            refreshed = controller.state()["current"]
            controller.checked_bundle(refreshed)
            check(not refreshed["news"], "news probe did not follow the revalidated environment")
            print("PASS: guarded promotion kept standard Compose compatible, env drift blocked releases and re-enrolled after verification.", flush=True)

            maintained_id = controller.image(maintenance_tag)["id"]
            es_ref = refreshed["images"]["polyu-es"]["ref"]
            controller.fixture_digests.update({
                maintained_id: [f"ghcr.io/fixture/polyu-agent-{release.IMAGES[svc]}@sha256:{'e' * 64}" for svc in release.ROLL],
                baseline_id: [es_ref],
            })
            manual = json.loads(json.dumps(services))
            for svc in release.ROLL:
                manual[svc]["image"] = maintained_id
            manual["polyu-es"]["image"] = baseline_id
            manual["polyu-app"]["init"] = False
            (root / release.FILES[0]).write_text(json.dumps({"services": manual}))
            (root / release.FILES[1]).write_text("-- simulated supervised schema maintenance\n")
            controller.compose(root, "up", "-d", "--wait", "--pull", "never", timeout=90)
            evidence = controller.maintenance_evidence("e" * 40, "29-2", "schema-upgraded")
            try:
                controller.baseline("e" * 40, "fixture", "schema-upgraded", "29-2", "29-3", evidence["fingerprint"])
            except release.ReleaseError as exc:
                check(str(exc) == "revalidation-requires-current-baseline", "ordinary enrollment accepted new maintenance baseline")
            else:
                raise RuntimeError("ordinary enrollment accepted new maintenance baseline")
            approval = {"approved_at": int(release.time.time()), "baseline": evidence}
            mismatch = {**approval, "baseline": {**evidence, "fingerprint": "0" * 64}}
            with patch.object(release, "maintenance_approval", return_value=mismatch):
                try:
                    controller.enroll_maintenance()
                except release.ReleaseError as exc:
                    check(str(exc) == "maintenance-approval-mismatch", "wrong evidence did not fail the approval check")
                else:
                    raise RuntimeError("incorrect approval was accepted")
            with patch.object(release, "maintenance_approval", return_value=approval):
                controller.enroll_maintenance()
                try:
                    controller.enroll_maintenance()
                except release.ReleaseError as exc:
                    check(str(exc) == "invalid-maintenance-approval", "approval replay was not rejected")
                else:
                    raise RuntimeError("consumed approval was accepted twice")
            new_baseline = controller.state()["current"]
            check(new_baseline["source"] == "e" * 40 and new_baseline["compatibility"] == "schema-upgraded",
                  "supervised maintenance did not advance the baseline")
            controller.checked_bundle(new_baseline)
            controller.owned(controller.inventory(), new_baseline, exact=True)
            for event in controller.pending_alerts():
                check(controller.claim_alert(event["id"], "30-1"), "fixture incident could not be delivered")
                controller.confirm_alert(event["id"], "30-1")
            prepare_request("31-1", {"services": manual}, new_baseline, "f" * 40, next_tag)
            controller.stage("31-1", "fixture", "fixture-token")
            check(controller.state()["tx"]["phase"] == "queued", "guard did not resume staging from the maintenance baseline")
            print("PASS: supervised topology and SQL changes consumed single-use approval, then normal release staging resumed.", flush=True)
        finally:
            if (root / release.FILES[0]).exists():
                controller.compose(root, "down", "--remove-orphans", timeout=120)
            for tag in (*fixture_tags.values(), base_tag, broken_tag, healthy_tag, maintenance_tag, next_tag):
                subprocess.run(["docker", "image", "rm", tag], capture_output=True, timeout=30)


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] in ("--recover", "--interrupt-recovery"):
        root = Path(sys.argv[2])
        project = sys.argv[3]
        check(root.name.startswith("polyu-guard-drill-") and re.fullmatch(r"polyu-release-drill-[a-f0-9]{8}", project),
              "invalid isolated drill project")
        worker = Drill(root)
        worker.project = project
        if sys.argv[1] == "--interrupt-recovery":
            worker.interrupt_bundle = worker.state()["current"]["bundle"]
        else:
            with patch.object(worker, "docker_ready", return_value=False), worker.locked():
                worker.tick()
            waiting = worker.state()["tx"]
            check(waiting["phase"] == "recovering" and waiting["recovery_attempts"] == 1 and "docker_wait_until" in waiting,
                  "restarted worker failed to wait safely for Docker")
        worker.wait_for("recovered")
    else:
        main()
