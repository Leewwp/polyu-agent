#!/usr/bin/env python3
"""Persistent production release controller. Only the host's installed copy can roll services."""

import argparse
import contextlib
import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import tempfile
import time
from pathlib import Path

from probe import ProbeError, probe


IMAGES = {"polyu-app": "backend", "polyu-nginx": "frontend", "polyu-mcp": "mcp", "polyu-es": "es-ik"}
ROLL = ("polyu-mcp", "polyu-app", "polyu-nginx")
SERVICE_ORDER = (*ROLL, "polyu-es", "polyu-pg", "polyu-redis", "polyu-minio", "polyu-rmqnamesrv", "polyu-rmqbroker")
FILES = ("polyu-prod.compose.yaml", "schema_pg.sql", "init_data_pg.sql")
SHA = r"[0-9a-f]{40}"
DIGEST = r"[0-9a-f]{64}"
INDEX_MEDIA = {"application/vnd.oci.image.index.v1+json", "application/vnd.docker.distribution.manifest.list.v2+json"}
MANIFEST_MEDIA = {"application/vnd.oci.image.manifest.v1+json", "application/vnd.docker.distribution.manifest.v2+json"}
BASELINE_PLATFORM = ("linux", "amd64")
RUN = r"[1-9][0-9]{0,18}-[1-9][0-9]{0,5}"
TOKEN = r"[A-Za-z0-9-]{1,64}"
ACTIVE = {"queued", "switching", "warming", "observing", "recovery-queued", "recovering", "recovery-warming", "promoting"}
ORIGIN = "https://polyuguide.com"
PRE_SWITCH = 180
READINESS = 480
EXTERNAL_WAIT = 240
EXTERNAL_FRESH = 120
OBSERVE = 600
OBSERVATION_LIMIT = 960
INTERVAL = 60
MAX_SAMPLE_GAP = 2 * INTERVAL
MIN_HEALTHY_SAMPLES = OBSERVE // INTERVAL
MAX_RECOVERY_ATTEMPTS = 2
DOCKER_RECOVERY_WAIT = 180
MAINTENANCE_APPROVAL_TTL = 3600
TICK_BUDGET = 600
MCP_WAIT = 240
WORKER_FRESH = 2 * TICK_BUDGET
MONITOR_FRESH = 90 * 60
ALERT_LEASE = 600


class ReleaseError(RuntimeError):
    pass


class VersionError(ReleaseError):
    pass


def fail(code, condition):
    if not condition:
        raise ReleaseError(code)


def valid(value, pattern):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def read(path, default=None):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default


def encode(value):
    return json.dumps(value, sort_keys=True).encode()


def sync_dir(path):
    fd = os.open(path, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_bytes(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name, path)
    sync_dir(path.parent)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def controller_version(directory):
    return hashlib.sha256(encode({key: digest(directory / key) for key in ("release.py", "probe.py", "install.sh")})).hexdigest()


def maintenance_approval():
    flags = os.O_RDONLY | os.O_NOFOLLOW
    with contextlib.ExitStack() as streams:
        fd = os.open("/", flags | os.O_DIRECTORY)
        streams.callback(os.close, fd)
        for folder in ("etc", "polyu-release"):
            fd = os.open(folder, flags | os.O_DIRECTORY, dir_fd=fd)
            streams.callback(os.close, fd)
            mode = os.fstat(fd)
            fail("untrusted-maintenance-approval-directory", mode.st_uid == 0 and not mode.st_mode & 0o022)
        with os.fdopen(os.open("maintenance.json", flags | os.O_NONBLOCK, dir_fd=fd)) as stream:
            mode = os.fstat(stream.fileno())
            fail("untrusted-maintenance-approval-file", stat.S_ISREG(mode.st_mode) and mode.st_uid == 0
                 and not mode.st_mode & 0o022 and mode.st_size <= 32768)
            return json.load(stream)


class Controller:
    def __init__(self, root):
        self.root = root
        self.project = "polyu-prod"
        self.directory = root / "release-state"
        self.bundle_directory = self.directory / "bundles"
        self.inbox = root / ".release-inbox"
        self.env_file = root / "polyu-prod.env"
        self.control = self.directory / "control.json"
        self.worker = self.directory / "worker.json"
        self.tick_deadline = None
        self.version = globals().get("EMBEDDED_VERSION") or controller_version(Path(__file__).resolve().parent)

    @contextlib.contextmanager
    def locked(self, wait=True):
        with (self.directory / "lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
            except BlockingIOError as exc:
                raise ReleaseError("release-lock-busy") from exc
            yield

    def state(self):
        state = {"current": None, "tx": None, "freeze": None, "blocked": [], "repair": None,
                 "alerts": {}, "alert_test": None, "monitor_at": None, **read(self.control, {})}
        if state["freeze"]:
            event = state["freeze"]
            state["alerts"].setdefault(event["id"], {"id": event["id"], "source": event["source"],
                                                      "reason": event["reason"], "synthetic": False})
        return state

    def save(self, state):
        write_bytes(self.control, encode(state))

    def env_pin(self):
        if self.env_file.stat().st_mode & 0o077:
            raise ReleaseError("production-env-permissions-must-be-0600")
        return hmac.digest((self.directory / "config.key").read_bytes(), self.env_file.read_bytes(), "sha256").hex()

    def maintenance_compose_pin(self, config):
        return hmac.digest((self.directory / "config.key").read_bytes(), b"maintenance-compose\0" + encode(config), "sha256").hex()

    def command(self, argv, timeout=30, env=None, data=None):
        proc_env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "LC_ALL": "C"}
        proc_env.update(env or {})
        try:
            result = subprocess.run(argv, input=data, capture_output=True, timeout=self.budget(timeout), env=proc_env)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ReleaseError("docker-command-unavailable-or-timed-out") from exc
        fail("docker-command-failed", result.returncode == 0)
        return result.stdout.decode().strip()

    def budget(self, limit):
        if self.tick_deadline is None:
            return limit
        remaining = self.tick_deadline - time.monotonic()
        fail("tick-budget-exhausted", remaining > 0)
        return min(limit, remaining)

    def heartbeat(self):
        data = {"controller": self.version, "time": time.time()}
        write_bytes(self.worker, encode(data))

    def worker_ready(self):
        worker = read(self.worker, {})
        return worker.get("controller") == self.version and 0 <= time.time() - worker["time"] <= WORKER_FRESH

    def scheduler(self):
        path = self.directory / "scheduler.json"
        record = {} if path.is_symlink() else read(path, {})
        mode = record.get("mode")
        return mode if record.get("controller") == self.version and mode in ("observer", "watchdog") else "unverified"

    def watchdog_ready(self):
        return self.scheduler() == "watchdog" and self.worker_ready()

    def scheduler_capabilities(self):
        def succeeds(*argv, user=False):
            try:
                env = {"XDG_RUNTIME_DIR": f"/run/user/{os.geteuid()}"} if user else None
                self.command(argv, 10, env=env)
                return True
            except ReleaseError:
                return False

        return {"cron_active": succeeds("systemctl", "is-active", "--quiet", "cron.service")
                               or succeeds("systemctl", "is-active", "--quiet", "crond.service"),
                "atd_available": succeeds("systemctl", "is-active", "--quiet", "atd.service")
                                 and succeeds("at", "-V") and succeeds("atq"),
                "user_manager": succeeds("systemctl", "--user", "show-environment", user=True),
                "worker_timer": succeeds("systemctl", "--user", "is-active", "--quiet", "polyu-release.timer", user=True)}

    def observer_check(self):
        fail("observer-mode-required", self.scheduler() == "observer")
        state = self.state()
        fail("observer-active-rollout", not state["tx"] or state["tx"]["phase"] not in ACTIVE)
        live = self.inventory()
        fail("observer-runtime-unhealthy", self.ready(live))
        self.verify_runtime_config(self.root)
        if state["current"]:
            manifest = state["current"]
            self.checked_bundle(manifest)
            self.verify_operations_file(manifest)
            self.owned(live, manifest, exact=True)

    def observer_sample(self, ident, outcome):
        fail("invalid-observer-sample", self.scheduler() == "observer" and valid(ident, RUN)
             and outcome in ("healthy", "unhealthy"))
        state = self.state()
        prev = state.get("observer_probe") or {}
        run = tuple(map(int, ident.split("-")))
        if prev.get("id") and run <= tuple(map(int, prev["id"].split("-"))):
            return
        misses = prev.get("misses", 0) + 1 if outcome == "unhealthy" else 0
        state["observer_probe"] = {"id": ident, "misses": misses}
        if outcome == "healthy":
            self.observer_check()
            state["monitor_at"] = time.time()
        if misses >= 2 and state["current"] and not state["freeze"]:
            incident = {"id": ident, "source": state["current"]["source"], "reason": "observer-health-checks-failed"}
            state["freeze"] = incident
            state["alerts"].setdefault(ident, {**incident, "synthetic": False})
        self.save(state)

    def docker(self, *args, timeout=30, env=None, data=None):
        return self.command(["docker", *args], timeout, env, data)

    def docker_ready(self):
        try:
            return bool(self.docker("info", "--format", "{{.ServerVersion}}", timeout=5))
        except ReleaseError:
            return False

    def compose(self, bundle, *args, timeout=45, entry=None):
        files = ["-f", str(entry or bundle / FILES[0])]
        if entry is None and bundle != self.root:
            files.extend(["-f", str(bundle / "images.json")])
        return self.docker("compose", "--project-name", self.project, "--project-directory", str(self.root),
                           "--env-file", str(self.env_file), *files, *args, timeout=timeout)

    def image(self, ref):
        image = json.loads(self.docker("image", "inspect", "--format", "{{json .}}", ref))
        image_id = image.get("Id")
        labels = (image.get("Config") or {}).get("Labels") or {}
        fail("invalid-image-id", valid(image_id, "sha256:" + DIGEST))
        return {"id": image_id, "digests": image.get("RepoDigests") or [],
                "revision": labels.get("org.opencontainers.image.revision"), "descriptor": image.get("Descriptor")}

    def running_image_descriptor(self, runtime):
        cid = runtime.get("container")
        if not valid(cid, DIGEST):
            return None
        container = json.loads(self.docker("container", "inspect", "--format", "{{json .}}", cid))
        fail("running-image-identity-changed", container.get("Id") == cid and container.get("Image") == runtime["id"])
        return container.get("ImageManifestDescriptor")

    def inventory(self):
        lines = self.docker("ps", "-aq", "--filter", f"label=com.docker.compose.project={self.project}",
                            "--filter", "label=com.docker.compose.oneoff=False").splitlines()
        found = {}
        if lines:
            fmt = '{{ index .Config.Labels "com.docker.compose.service" }} {{.Image}} {{.Id}} {{.State.StartedAt}} {{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}'
            for line in self.docker("inspect", "--format", fmt, *lines).splitlines():
                service, image, container, started_at, status, health = line.split()
                if service in SERVICE_ORDER:
                    fail("duplicate-compose-service", service not in found)
                    found[service] = {"id": image, "container": container, "started_at": started_at,
                                      "status": status, "health": health}
        return found

    def commissioning_snapshot(self):
        config = self.config(self.root)
        self.verify_runtime_config(self.root)
        live = self.inventory()
        fail("commissioning-runtime-unhealthy", self.ready(live))
        container_ids = [live[service]["container"] for service in SERVICE_ORDER]
        runtime = {}
        for line in self.docker("inspect", "--format", "{{json .}}", *container_ids).splitlines():
            item = json.loads(line)
            fail("duplicate-commissioning-container", item["Id"] not in runtime)
            mounts = sorted(item["Mounts"] or [], key=lambda mount: mount["Destination"])
            runtime[item["Id"]] = {"config": item["Config"], "host_config": item["HostConfig"], "mounts": mounts,
                                   "networks": item["NetworkSettings"]["Networks"]}
        fail("commissioning-runtime-config-unavailable", set(runtime) == set(container_ids))
        site = self.verify_site(self.news(config), "commissioning")
        fail("commissioning-origin-public-mismatch", site == self.verify_site(self.news(config), "commissioning", public=True))
        return {"inventory": live, "runtime_config": hashlib.sha256(encode(runtime)).hexdigest(), "site": site,
                "compose": hashlib.sha256(encode(config)).hexdigest(), "env": digest(self.env_file),
                "files": {name: digest(self.root / name) for name in FILES}}

    def commission_verify(self, governance, source, capture, expected_controller=None):
        fail("invalid-commissioning-anchor", valid(governance, SHA) and valid(source, SHA))
        fail("commissioning-controller-mismatch", capture or expected_controller == self.version)
        self.directory.mkdir(mode=0o700, exist_ok=True)
        fail("untrusted-commissioning-directory", not self.directory.is_symlink()
             and self.directory.stat().st_uid == os.geteuid() and not self.directory.stat().st_mode & 0o077)
        path = self.directory / ("commission-" + governance + ".json")
        with self.locked(wait=False):
            state = self.state()
            fail("commissioning-production-frozen-or-active", not state["tx"] and not state["freeze"])
            snapshot = {"source": source, "runtime": self.commissioning_snapshot()}
            prior = read(path, None)
            if capture and prior is None:
                fail("commissioning-existing-enrollment", state["current"] is None)
                files = self.configured_images(self.config(self.root))
                fail("commissioning-unexpected-base", len(files) == len(IMAGES)
                     and all(ref.endswith((":" + source[:12], ":" + source)) for ref in files.values()))
                write_bytes(path, encode(snapshot))
            else:
                fail("commissioning-runtime-drift", snapshot == prior)
            if not capture:
                fail("commissioning-baseline-not-enrolled", state["current"] and state["current"]["source"] == source)
            return {"source": source, "runtime_unchanged": True, "services": len(SERVICE_ORDER)}

    def ready(self, inventory):
        return all(inventory.get(svc, {}).get("status") == "running"
                   and inventory[svc]["health"] == "healthy" for svc in SERVICE_ORDER)

    def owned(self, inventory, *manifests, exact=False):
        for service in SERVICE_ORDER:
            if service not in inventory and not exact:
                continue
            allowed = {manifest["inventory"][service] for manifest in manifests}
            if inventory.get(service, {}).get("id") not in allowed:
                raise VersionError(f"unexpected-image:{service}")

    def config(self, bundle):
        return json.loads(self.compose(bundle, "--profile", "*", "config", "--format", "json"))

    def configured_images(self, cfg):
        configured = {svc: cfg["services"][svc]["image"] for svc in IMAGES}
        for svc, name in IMAGES.items():
            repo = r"ghcr\.io/[a-z0-9][a-z0-9-]*/polyu-agent-" + name
            fail(f"invalid-configured-image:{svc}", valid(configured[svc],
                 f"(?:sha256:{DIGEST}|{repo}(?::[0-9a-f]{{12,40}}|@sha256:{DIGEST}))"))
        return configured

    def operations_file(self, bundle):
        return encode({"name": self.project, "include": [{
            "path": [str(bundle / FILES[0]), str(bundle / "images.json")], "project_directory": str(self.root),
        }]})

    def verify_operations_file(self, *known):
        path = self.root / FILES[0]
        actual = path.read_bytes()
        for manifest in known:
            bundle = self.bundle_directory / manifest["bundle"]
            configured = self.operations_file(bundle) if manifest.get("operations_managed") else (bundle / FILES[0]).read_bytes()
            if actual == configured:
                return
        raise ReleaseError("production-compose-changed")

    def verify_runtime_config(self, bundle):
        expected = dict(line.split() for line in self.compose(bundle, "config", "--hash", "*").splitlines())
        containers = self.docker("ps", "-q", "--filter", f"label=com.docker.compose.project={self.project}",
                                 "--filter", "label=com.docker.compose.oneoff=False").splitlines()
        fmt = '{{index .Config.Labels "com.docker.compose.service"}} {{index .Config.Labels "com.docker.compose.config-hash"}}'
        running = dict(line.split() for line in self.docker("inspect", "--format", fmt, *containers).splitlines())
        fail("runtime-compose-config-mismatch", all(valid(expected.get(svc), DIGEST) and expected[svc] == running.get(svc)
                                                    for svc in SERVICE_ORDER))

    def news(self, cfg):
        value = cfg["services"]["polyu-app"].get("environment", {}).get("RAG_NEWS_ENABLED", "false")
        fail("invalid-news-configuration", str(value).lower() in ("true", "false"))
        return str(value).lower() == "true"

    def checked_bundle(self, manifest):
        bundle = self.bundle_files(manifest)
        fail("production-configuration-changed", self.env_pin() == manifest["env_pin"])
        return bundle

    def bundle_files(self, manifest):
        bundle = self.bundle_directory / manifest["bundle"]
        fail("bundle-checksum-mismatch",
             all(digest(bundle / name) == pin for name, pin in manifest["files"].items()))
        fail("production-init-files-changed", all(digest(self.root / name) == manifest["files"][name] for name in FILES[1:]))
        return bundle

    def materialize(self, source, ident, images):
        stage = Path(tempfile.mkdtemp(prefix=".stage-", dir=self.bundle_directory))
        try:
            for name in FILES:
                write_bytes(stage / name, (source / name).read_bytes())
            override = {"services": {svc: {"image": images[svc]["id"]} for svc in ROLL}}
            write_bytes(stage / "images.json", encode(override))
            bundle = self.bundle_directory / ident
            stage.rename(bundle)
            sync_dir(self.bundle_directory)
            return bundle
        finally:
            if stage.exists():
                shutil.rmtree(stage)

    def manifest(self, bundle, request, images, inventory, news):
        return {"bundle": bundle.name, "source": request["source"], "build": request["build"], "audit": request.get("audit"),
                "compatibility": request["compatibility"], "controller": self.version,
                "files": {name: digest(bundle / name) for name in (*FILES, "images.json")},
                "images": images, "inventory": inventory, "news": news, "env_pin": self.env_pin()}

    def public_manifest(self, manifest):
        if manifest is None:
            return None
        return {k: manifest.get(k) for k in ("bundle", "source", "build", "audit", "compatibility", "controller", "files", "images", "news")}

    def verify_site(self, news, nonce, public=False):
        try:
            return probe(ORIGIN, news, nonce, origin=None if public else "127.0.0.1", deadline=self.tick_deadline)
        except (ProbeError, OSError, subprocess.TimeoutExpired) as exc:
            raise ReleaseError(("public:" if public else "origin:") + (str(exc) if isinstance(exc, ProbeError)
                                                                      else "probe-unavailable")) from exc

    def baseline_identity(self, source, owner, expected, config, live):
        fail("baseline-expected-digests-required", isinstance(expected, dict) and expected.keys() == IMAGES.keys())
        images = {}
        checks = {}
        for service, name in IMAGES.items():
            repo = f"ghcr.io/{owner}/polyu-agent-{name}"
            identity = expected[service]
            fail(f"invalid-baseline-expected-digest:{service}", isinstance(identity, dict)
                 and identity.keys() == {"ref", "manifest", "config"} and
                 valid(identity["ref"], re.escape(repo) + "@sha256:" + DIGEST) and
                 all(valid(identity[key], "sha256:" + DIGEST) for key in ("manifest", "config")))
            index = identity["ref"].split("@", 1)[1]
            target = {"index": index, "manifest": identity["manifest"], "config": identity["config"]}
            configured = config["services"][service]["image"]
            configured_valid = configured in (f"{repo}:{source[:12]}", f"{repo}:{source}", identity["ref"],
                                                f'{repo}@{identity["manifest"]}', *target.values())
            local = self.image(configured) if configured_valid else {}
            runtime = live.get(service, {})
            local_id, runtime_id = local.get("id"), runtime.get("id")
            # A single-platform reference may be both the root and the platform manifest.
            kind = next((key for key in ("config", "manifest", "index") if target[key] == local_id), "unknown")
            running_kind = next((key for key in ("config", "manifest", "index") if target[key] == runtime_id), "unknown")
            descriptor = local.get("descriptor")
            classic = kind == "config" and descriptor is None
            target_matches = (kind in ("index", "manifest") and isinstance(descriptor, dict)
                              and descriptor.get("digest") == local_id
                              and descriptor.get("mediaType") in (INDEX_MEDIA if kind == "index" else MANIFEST_MEDIA))
            platform = self.running_image_descriptor(runtime) if not classic else None
            platform_matches = (isinstance(platform, dict) and platform.get("digest") == identity["manifest"]
                                and platform.get("mediaType") in MANIFEST_MEDIA)
            if platform_matches and "platform" in platform:
                details = platform["platform"]
                platform_matches = (isinstance(details, dict)
                                    and (details.get("os"), details.get("architecture")) == BASELINE_PLATFORM)
            verified = configured_valid and local_id == runtime_id and (classic or target_matches and platform_matches)
            checks[service] = {"configured_reference": configured_valid, "configured_identity": kind,
                               "running_identity": running_kind, "target_descriptor": target_matches,
                               "running_platform": platform_matches, "verified": verified}
            images[service] = {"id": local_id, "ref": identity["ref"]}
        return images, checks

    def image_evidence(self, source, owner, expected):
        fail("invalid-baseline", valid(source, SHA) and valid(owner, r"[a-z0-9][a-z0-9-]*"))
        state = self.state()
        fail("commissioning-existing-enrollment", state["current"] is None)
        fail("commissioning-production-frozen-or-active", not state["tx"] and not state["freeze"])
        live = self.inventory()
        fail("observer-runtime-unhealthy", self.ready(live))
        self.verify_runtime_config(self.root)
        _, checks = self.baseline_identity(source, owner, expected, self.config(self.root), live)
        self.report_image_evidence(checks)

    def report_image_evidence(self, checks):
        print("PolyUGuide image identity " + json.dumps(checks, separators=(",", ":")), flush=True)
        for service, check in checks.items():
            fail(f"baseline-image-mismatch:{service}", check["verified"])

    def baseline(self, source, owner, compatibility, workflow, ident, external, expected_digests=None):
        fail("invalid-baseline", valid(source, SHA) and valid(owner, r"[a-z0-9][a-z0-9-]*")
             and valid(compatibility, TOKEN) and valid(workflow, RUN) and valid(ident, RUN) and valid(external, DIGEST))
        state = self.state()
        fail("release-in-progress", not state["tx"] or state["tx"]["phase"] not in ACTIVE)
        current = state["current"]
        if current is None or expected_digests is not None:
            fail("baseline-expected-digests-required", isinstance(expected_digests, dict) and expected_digests.keys() == IMAGES.keys())
        observer = self.scheduler() == "observer" and self.monitor_ready(state)
        fail("release-worker-not-ready", observer or self.watchdog_ready())
        config_pin = self.env_pin()
        live = self.inventory()
        fail("baseline-unhealthy", self.ready(live))
        cfg = self.config(self.root)
        if current:
            fail("revalidation-requires-current-baseline", source == current["source"] and workflow == current["build"]
                 and compatibility == current["compatibility"])
            if expected_digests is not None:
                expected, checks = self.baseline_identity(source, owner, expected_digests, cfg, live)
                fail("revalidation-digests-mismatch", expected == current["images"] and
                     all(row["verified"] for row in checks.values()))
            self.bundle_files(current)
            self.verify_operations_file(current)
            self.owned(live, current, exact=True)
            self.validate_local_images(current)
        else:
            images, checks = self.baseline_identity(source, owner, expected_digests, cfg, live)
            self.report_image_evidence(checks)
        self.verify_runtime_config(self.root)
        news = self.news(cfg)
        fingerprint = self.verify_site(news, ident)
        fail("baseline-host-public-fingerprint-mismatch", self.verify_site(news, ident, public=True) == fingerprint)
        fail("baseline-actions-fingerprint-mismatch", fingerprint == external)
        fail("production-configuration-changed", self.env_pin() == config_pin)
        if current:
            current.update(news=news, env_pin=config_pin, controller=self.version)
        else:
            bundle = self.materialize(self.root, f"baseline-{ident}", images)
            request = {"source": source, "build": workflow, "compatibility": compatibility}
            current = self.manifest(bundle, request, images, {svc: live[svc]["id"] for svc in SERVICE_ORDER}, news)
        state["current"] = current
        self.save(state)
        return self.public_manifest(current)

    def maintenance_evidence(self, source, workflow, compatibility):
        state = self.state()
        previous = state["current"]
        fail("maintenance-requires-existing-baseline", previous is not None)
        fail("release-in-progress", not state["tx"] or state["tx"]["phase"] not in ACTIVE)
        fail("invalid-maintenance-baseline", valid(source, SHA) and valid(workflow, RUN) and valid(compatibility, TOKEN)
             and source != previous["source"] and source not in state["blocked"])
        config_pin = self.env_pin()
        files = {name: digest(self.root / name) for name in FILES}
        live = self.inventory()
        fail("baseline-unhealthy", self.ready(live))
        cfg = self.config(self.root)
        images = {}
        for svc in IMAGES:
            repo = previous["images"][svc]["ref"].split("@", 1)[0]
            reference_pattern = re.escape(repo) + "@sha256:" + DIGEST
            configured = cfg["services"][svc]["image"]
            fail(f"maintenance-image-not-immutable:{svc}", valid(configured, reference_pattern) or valid(configured, "sha256:" + DIGEST))
            local = self.image(configured)
            refs = sorted(ref for ref in local["digests"] if valid(ref, reference_pattern))
            unchanged_es = svc == "polyu-es" and local["id"] == previous["inventory"][svc]
            fail(f"maintenance-image-mismatch:{svc}", local["id"] == live[svc]["id"] and refs
                 and configured in (local["id"], *refs) and (unchanged_es or local["revision"] == source))
            images[svc] = {"id": local["id"], "ref": refs[0] if configured == local["id"] else configured}
        self.verify_runtime_config(self.root)
        news = self.news(cfg)
        fingerprint = self.verify_site(news, "maintenance-" + workflow)
        fail("maintenance-host-public-fingerprint-mismatch", self.verify_site(news, "maintenance-" + workflow, public=True) == fingerprint)
        fail("maintenance-files-changed", self.env_pin() == config_pin and
             all(digest(self.root / name) == checksum for name, checksum in files.items()))
        return {"previous": previous["source"], "source": source, "build": workflow, "compatibility": compatibility,
                "images": images, "inventory": {svc: live[svc]["id"] for svc in SERVICE_ORDER},
                "files": files, "env_pin": config_pin, "compose_pin": self.maintenance_compose_pin(cfg),
                "news": news, "fingerprint": fingerprint}

    def enroll_maintenance(self):
        approval = maintenance_approval()
        state = self.state()
        approved_at = approval.get("approved_at") if isinstance(approval, dict) else None
        fail("invalid-maintenance-approval", type(approved_at) is int and approved_at > state.get("maintenance_at", 0)
             and 0 <= time.time() - approved_at <= MAINTENANCE_APPROVAL_TTL and isinstance(approval.get("baseline"), dict))
        expected = approval["baseline"]
        fail("release-worker-not-ready", self.worker_ready())
        actual = self.maintenance_evidence(expected.get("source"), expected.get("build"), expected.get("compatibility"))
        fail("maintenance-approval-mismatch", actual == expected and time.time() - approved_at <= MAINTENANCE_APPROVAL_TTL)
        ident = "maintenance-" + secrets.token_hex(16)
        bundle = self.materialize(self.root, ident, actual["images"])
        current = self.manifest(bundle, actual, actual["images"], actual["inventory"], actual["news"])
        fail("maintenance-files-changed", current["env_pin"] == actual["env_pin"] and
             all(current["files"][name] == actual["files"][name] for name in FILES)
             and self.maintenance_compose_pin(self.config(self.root)) == actual["compose_pin"])
        fail("maintenance-approval-expired", time.time() - approved_at <= MAINTENANCE_APPROVAL_TTL)
        self.save({**state, "current": current, "freeze": None, "repair": None, "maintenance_at": approved_at})
        return self.public_manifest(current)

    def stage(self, ident, registry_user, token):
        fail("invalid-run", valid(ident, RUN))
        source = self.inbox / ident
        request = read(source / "request.json", {})
        state = self.state()
        current = state["current"]
        fail("no-verified-baseline", current is not None)
        fail("independent-watchdog-required", self.watchdog_ready())
        fail("release-monitor-not-ready", self.monitor_ready(state))
        fail("release-not-armed", self.alert_tested(state))
        fail("release-frozen", not state["freeze"])
        fail("release-incident-awaits-delivery", all(event["synthetic"] or event.get("confirmed")
                                                    for event in state["alerts"].values()))
        fail("release-in-progress", not state["tx"] or state["tx"]["phase"] not in ACTIVE)
        fail("invalid-request", valid(registry_user, r"[a-z0-9][a-z0-9-]*") and token
             and valid(request.get("source"), SHA) and valid(request.get("build"), RUN)
             and request.get("audit") in ("configured-unconfirmed", "skipped")
             and request.get("previous") == current["source"] and request["source"] != current["source"]
             and request.get("compatibility") == current["compatibility"] and request.get("controller") == self.version
             and ident != (state["tx"] or {}).get("id"))
        fail("source-quarantined", request["source"] not in state["blocked"])
        fail("reviewed-repair-required", not state["repair"] or state["repair"] == request["source"])
        base = self.checked_bundle(current)
        self.verify_operations_file(current)
        old_cfg = self.config(base)
        inventory = self.inventory()
        self.owned(inventory, current, exact=True)
        fail("current-unhealthy", self.ready(inventory))
        self.verify_runtime_config(self.root)
        fail("stateful-image-alias-changed", self.image(old_cfg["services"]["polyu-es"]["image"])["id"]
             == current["inventory"]["polyu-es"])
        fail("current-public-fingerprint-mismatch",
             self.verify_site(current["news"], ident) == self.verify_site(current["news"], ident, public=True))

        images = {"polyu-es": current["images"]["polyu-es"]}
        with tempfile.TemporaryDirectory(dir=self.directory, prefix=".docker-") as auth:
            write_bytes(Path(auth) / "config.json", encode({"auths": {"ghcr.io": {}}}))
            env = {"DOCKER_CONFIG": auth}
            self.docker("login", "ghcr.io", "--username", registry_user, "--password-stdin",
                        env=env, data=token.encode())
            for svc in ROLL:
                ref = request.get("images", {}).get(svc)
                repo = f"ghcr.io/{registry_user}/polyu-agent-{IMAGES[svc]}"
                fail("invalid-registry-reference", valid(ref, re.escape(repo) + "@sha256:" + DIGEST))
                self.docker("pull", ref, env=env, timeout=180)
                local = self.image(ref)
                fail(f"candidate-image-mismatch:{svc}", local["revision"] == request["source"] and ref in local["digests"])
                images[svc] = {"id": local["id"], "ref": ref}
        bundle = self.materialize(source, ident, images)
        fail("initialization-sql-change-requires-maintenance",
             all(digest(bundle / name) == current["files"][name] for name in FILES[1:]))
        candidate_cfg = self.config(bundle)
        with tempfile.TemporaryDirectory(dir=self.directory) as check:
            entry = Path(check) / FILES[0]
            entry.write_bytes(self.operations_file(bundle))
            operations = json.loads(self.compose(self.root, "--profile", "*", "config", "--format", "json", entry=entry))
        fail("operations-compose-mismatch", operations == candidate_cfg)
        old_related = {key: value for key, value in old_cfg.items() if key != "services"}
        new_related = {key: value for key, value in candidate_cfg.items() if key != "services"}
        fail("compose-infrastructure-change-requires-maintenance",
             old_related == new_related and old_cfg["services"].keys() == candidate_cfg["services"].keys()
             and all(candidate_cfg["services"][svc] == old_cfg["services"][svc]
                     for svc in old_cfg["services"] if svc not in ROLL))
        for svc in ROLL:
            old = {key: value for key, value in old_cfg["services"][svc].items() if key != "image"}
            new = {key: value for key, value in candidate_cfg["services"][svc].items() if key != "image"}
            fail(f"compose-service-topology-change:{svc}", old == new)
        pinned = {**current["inventory"], **{svc: images[svc]["id"] for svc in IMAGES}}
        candidate = self.manifest(bundle, request, images, pinned, self.news(candidate_cfg))
        candidate["operations_managed"] = True
        self.validate_local_images(current, candidate)
        self.checked_bundle(current)
        if state["tx"]:
            write_bytes(self.directory / "results" / f'{state["tx"]["id"]}.json', encode(self.status(state["tx"])))
        state["tx"] = {"id": ident, "phase": "queued", "candidate": candidate,
                       "deadline": time.time() + PRE_SWITCH}
        self.save(state)

    def validate_local_images(self, *manifests):
        for image_id in {image["id"] for manifest in manifests for image in manifest["images"].values()}:
            fail("release-image-not-cached", self.image(image_id)["id"] == image_id)

    def roll(self, manifest, other=None):
        bundle = self.checked_bundle(manifest)
        inventory = self.inventory()
        self.owned(inventory, manifest, *((other,) if other else ()))
        self.validate_local_images(manifest)
        self.compose(bundle, "up", "-d", "--no-deps", "--pull", "never", "--no-build", "polyu-mcp", timeout=100)
        mcp_deadline = time.monotonic() + self.budget(MCP_WAIT)
        while time.monotonic() < mcp_deadline:
            inventory = self.inventory()
            self.owned(inventory, manifest, *((other,) if other else ()))
            mcp = inventory.get("polyu-mcp", {})
            if mcp.get("id") == manifest["inventory"]["polyu-mcp"] and mcp.get("health") == "healthy":
                break
            time.sleep(self.budget(3))
        else:
            raise ReleaseError("mcp-not-ready")
        # Force the app to reconnect to MCP even when recovery reuses the app image.
        self.compose(bundle, "up", "-d", "--no-deps", "--pull", "never", "--no-build",
                     "--force-recreate", "polyu-app", timeout=100)
        self.compose(bundle, "up", "-d", "--no-deps", "--pull", "never", "--no-build", "polyu-nginx", timeout=100)

    def queue_recovery(self, state, reason):
        state["tx"].update(phase="recovery-queued", reason=reason, recovery_attempts=0)
        self.save(state)

    def freeze(self, state, reason):
        tx = state["tx"]
        state["freeze"] = {"id": tx["id"], "source": tx["candidate"]["source"], "reason": reason}
        state["alerts"].setdefault(tx["id"], {**state["freeze"], "synthetic": False})
        tx.update(phase="frozen", reason=reason)
        if tx["candidate"]["source"] not in state["blocked"]:
            state["blocked"].append(tx["candidate"]["source"])
        self.save(state)

    def monitor_baseline(self, state):
        current = state["current"]
        if not current or state["freeze"] or (state["tx"] and state["tx"]["phase"] in ACTIVE):
            return
        sampled_at = time.time()
        previous = state.get("baseline_probe") or {}
        if sampled_at - previous.get("at", 0) < 60:
            return
        misses = previous.get("misses", 0)
        reason = None
        try:
            inventory = self.inventory()
            self.owned(inventory, current, exact=True)
            fail("baseline-unhealthy", self.ready(inventory))
            self.verify_site(current["news"], "idle-baseline")
            misses = 0
        except ReleaseError:
            misses += 1
            if misses >= 3:
                reason = "baseline-origin-or-runtime-unhealthy"
        if reason is None and state.get("monitor_at") and not self.monitor_ready(state):
            reason = "independent-monitor-stale"
        state["baseline_probe"] = {"at": sampled_at, "misses": misses}
        if reason:
            ident = f"9{time.time_ns() // 1000000}-1"
            state["freeze"] = {"id": ident, "source": current["source"], "reason": reason}
            state["alerts"][ident] = {**state["freeze"], "synthetic": False}
        self.save(state)

    def tick(self):
        fail("independent-watchdog-required", self.scheduler() == "watchdog")
        self.tick_deadline = time.monotonic() + TICK_BUDGET
        try:
            self.advance()
            self.monitor_baseline(self.state())
            self.heartbeat()
        finally:
            self.tick_deadline = None

    def advance(self):
        state = self.state()
        tx = state["tx"]
        if not tx or tx["phase"] not in ACTIVE:
            return
        current, candidate = state["current"], tx["candidate"]
        phase = tx["phase"]
        try:
            if phase == "queued":
                fail("queued-release-expired-before-switch", time.time() <= tx["deadline"])
                fail("release-monitor-not-ready", self.monitor_ready(state))
                self.checked_bundle(current)
                self.checked_bundle(candidate)
                self.verify_operations_file(current)
                self.validate_local_images(current, candidate)
                inventory = self.inventory()
                self.owned(inventory, current, exact=True)
                fail("previous-version-unhealthy-before-switch", self.ready(inventory))
                self.verify_runtime_config(self.root)
                tx["phase"] = "switching"
                self.save(state)
                self.roll(candidate, current)
                tx.update(phase="warming", deadline=time.time() + READINESS)
                self.save(state)
                return
            if phase == "switching":
                self.queue_recovery(state, "interrupted-switch")
                return
            if phase in ("recovery-queued", "recovering"):
                self.resume_recovery(state)
                return
            if phase == "promoting":
                self.promote(state)
                return

            recovering = phase == "recovery-warming"
            expected = current if recovering else candidate
            started = time.time()
            if phase == "observing":
                if started < tx["next_probe"]:
                    if started >= tx["since"] + OBSERVATION_LIMIT:
                        self.freeze(state, "release-observation-unconfirmed")
                    return
            self.checked_bundle(expected)
            stamp = f'{tx["id"]}-{int(started)}'
            frontend, local_error = self.sample_origin(expected, stamp)
            public_error = self.sample_public(expected, stamp, frontend) if frontend else None

            now = time.time()
            if recovering:
                if not local_error and not public_error:
                    self.verify_runtime_config(self.checked_bundle(current))
                    self.publish_operations(current, current, candidate)
                    current["operations_managed"] = True
                    if candidate["source"] not in state["blocked"]:
                        state["blocked"].append(candidate["source"])
                    state["repair"] = "required"
                    tx["phase"] = "recovered"
                elif now > tx["deadline"]:
                    self.freeze(state, "recovery-probes-failed:" + (local_error or public_error))
                    return
            elif phase == "warming":
                if not local_error:
                    tx.update(phase="observing", fingerprint=frontend, since=now, next_probe=now + INTERVAL,
                              failures=0, public_failures=0, external=None)
                elif now > tx["deadline"]:
                    self.queue_recovery(state, "readiness-failed:" + local_error)
                    return
            else:
                local_error = local_error or (None if frontend == tx["fingerprint"] else "frontend-content-drift")
                if self.observe(state, started, now, local_error, public_error):
                    return
            self.save(state)
        except (ReleaseError, OSError, ValueError) as exc:
            reason = str(exc) if isinstance(exc, ReleaseError) else "release-state-or-command-output-unavailable"
            if tx["phase"] == "queued":
                if isinstance(exc, VersionError):
                    self.freeze(state, reason)
                else:
                    tx.update(phase="aborted", reason=reason)
                    self.save(state)
            elif tx["phase"] in ("recovery-queued", "recovering", "recovery-warming"):
                self.freeze(state, tx["phase"] + "-failed:" + reason)
            elif tx["phase"] == "promoting":
                self.queue_recovery(state, "promotion-failed:" + reason)
            else:
                self.queue_recovery(state, reason)

    def resume_recovery(self, state):
        tx = state["tx"]
        now = time.time()
        wait_until = tx.get("docker_wait_until")
        if wait_until is not None and now >= wait_until:
            self.freeze(state, "recovery-docker-unavailable")
            return
        if not self.docker_ready():
            if wait_until is None:
                tx["docker_wait_until"] = now + DOCKER_RECOVERY_WAIT
                self.save(state)
            return
        current, candidate = state["current"], tx["candidate"]
        self.verify_operations_file(current, candidate)
        base = self.checked_bundle(current)
        self.validate_local_images(current)
        inventory = self.inventory()
        self.owned(inventory, current, candidate)
        fail("stateful-inventory-incomplete", all(svc in inventory for svc in SERVICE_ORDER if svc not in ROLL))
        interrupted = tx["phase"] == "recovering"
        restored = interrupted and self.ready(inventory) and all(inventory[svc]["id"] == current["inventory"][svc]
                                                              for svc in SERVICE_ORDER)
        if restored:
            try:
                self.verify_runtime_config(base)
            except ReleaseError:
                restored = False
        if not restored:
            attempts = tx.get("recovery_attempts", 1 if interrupted else 0)
            fail("recovery-attempt-limit", attempts < MAX_RECOVERY_ATTEMPTS)
            tx.update(phase="recovering", recovery_attempts=attempts + 1)
            self.save(state)
            self.roll(current, candidate)
        tx.pop("docker_wait_until", None)
        tx.update(phase="recovery-warming", deadline=time.time() + READINESS)
        self.save(state)

    def sample_origin(self, expected, stamp):
        try:
            inventory = self.inventory()
            self.owned(inventory, expected)
            fail("container-unhealthy", self.ready(inventory))
            return self.verify_site(expected["news"], stamp), None
        except VersionError:
            raise
        except ReleaseError as exc:
            return None, str(exc)

    def sample_public(self, expected, stamp, frontend):
        try:
            fail("public-fingerprint-mismatch", self.verify_site(expected["news"], stamp, public=True) == frontend)
            return None
        except ReleaseError as exc:
            return str(exc)

    def observe(self, state, started, now, local_error, public_error):
        tx = state["tx"]
        external = read(self.directory / "results" / f'{tx["id"]}.external.json', {})
        tx["external"] = external or None
        deadline = tx["since"] + OBSERVATION_LIMIT
        observed_at = external.get("at", 0)
        result = external.get("result") if 0 <= now - observed_at <= EXTERNAL_FRESH else None
        previous = tx.get("last_sample_at")
        if previous is None or not 0 < now - previous <= MAX_SAMPLE_GAP:
            tx.update(failures=0, public_failures=0, healthy_samples=0, healthy_since=None)
        tx["last_sample_at"] = now
        tx["failures"] = tx["failures"] + 1 if local_error else 0
        if public_error and not local_error and result == "failed":
            if tx.get("used_external_at") != observed_at:
                tx["public_failures"] += 1
                tx["used_external_at"] = observed_at
        else:
            tx["public_failures"] = 0
        tx["next_probe"] = started + INTERVAL
        tx["last_probe"] = {"origin": local_error or "passed", "public": public_error or ("skipped" if local_error else "passed"),
                            "actions": result or "unavailable"}
        if not local_error and not public_error and result == "passed":
            tx["healthy_since"] = tx.get("healthy_since") or now
            tx["healthy_samples"] = tx.get("healthy_samples", 0) + 1
        else:
            tx.update(healthy_since=None, healthy_samples=0)
        if tx["failures"] >= 3:
            self.queue_recovery(state, "repeated-origin-failure:" + local_error)
        elif now >= deadline or (not external and now - tx["since"] >= EXTERNAL_WAIT):
            self.freeze(state, "release-observation-unconfirmed")
        elif tx["public_failures"] >= 3:
            self.queue_recovery(state, "public-failure-confirmed-by-actions:" + public_error)
        elif tx["healthy_samples"] >= MIN_HEALTHY_SAMPLES and now - tx["healthy_since"] >= OBSERVE:
            tx.update(phase="promoting", promotion_deadline=min(deadline, now + EXTERNAL_FRESH))
            self.save(state)
        else:
            return False
        return True

    def promote(self, state):
        tx = state["tx"]
        candidate = tx["candidate"]
        bundle = self.checked_bundle(candidate)
        inventory = self.inventory()
        self.owned(inventory, candidate, exact=True)
        fail("candidate-unhealthy-before-promotion", self.ready(inventory))
        self.verify_runtime_config(bundle)
        fail("promotion-evidence-expired", time.time() < tx["promotion_deadline"])
        self.publish_operations(candidate, state["current"])
        self.save({**state, "current": candidate, "repair": None, "tx": {**tx, "phase": "verified"}})

    def publish_operations(self, manifest, *previous):
        path = self.root / FILES[0]
        operations = self.operations_file(self.bundle_directory / manifest["bundle"])
        if path.read_bytes() != operations:
            self.verify_operations_file(*previous)
            write_bytes(path, operations)

    def monitor_ready(self, state):
        last = state["monitor_at"]
        return last is not None and 0 <= time.time() - last <= MONITOR_FRESH

    def record_monitor(self):
        state = self.state()
        state["monitor_at"] = time.time()
        self.save(state)

    def alert_tested(self, state):
        return bool(state["alerts"].get(state["alert_test"], {}).get("confirmed"))

    def create_test_alert(self, ident):
        state = self.state()
        fail("invalid-alert-test", valid(ident, RUN) and state["current"] is not None)
        state["alert_test"] = ident
        state["alerts"].setdefault(ident, {"id": ident, "reason": "simulated-incident", "synthetic": True})
        self.save(state)

    def claim_alert(self, ident, claimant):
        state = self.state()
        event = state["alerts"].get(ident)
        fail("invalid-alert-claim", event and valid(claimant, RUN))
        lease = event.get("lease")
        if event.get("confirmed") or (lease and lease["run"] != claimant and time.time() - lease["at"] < ALERT_LEASE):
            return False
        event["lease"] = {"run": claimant, "at": time.time()}
        self.save(state)
        return True

    def confirm_alert(self, ident, claimant):
        state = self.state()
        event = state["alerts"].get(ident)
        fail("invalid-alert-confirmation", event and valid(claimant, RUN) and event.get("lease", {}).get("run") == claimant)
        event["confirmed"] = claimant
        self.save(state)

    def pending_alerts(self):
        return sorted((event for event in self.state()["alerts"].values() if not event.get("confirmed")),
                      key=lambda event: event["synthetic"])

    def status(self, tx):
        return {**{key: tx[key] for key in ("id", "phase", "reason", "fingerprint", "external", "last_probe",
                                          "healthy_samples", "healthy_since", "recovery_attempts", "docker_wait_until") if key in tx},
                "candidate": self.public_manifest(tx["candidate"])}

    def acknowledge(self, ident, fingerprint, result):
        state = self.state()
        tx = state["tx"]
        fail("stale-or-invalid-external-probe", tx and tx["id"] == ident and tx["phase"] == "observing"
             and valid(fingerprint, DIGEST) and hmac.compare_digest(tx["fingerprint"], fingerprint)
             and result in ("passed", "failed"))
        write_bytes(self.directory / "results" / f"{ident}.external.json", encode({"result": result, "at": time.time()}))

    def repair(self, good, replacement):
        fail("independent-watchdog-required", self.watchdog_ready())
        state = self.state()
        fail("invalid-repair", valid(good, SHA) and valid(replacement, SHA)
             and replacement not in state["blocked"] and replacement != good and state["current"]
             and good == state["current"]["source"] and (state["freeze"] or state["repair"])
             and (not state["tx"] or state["tx"]["phase"] not in ACTIVE))
        self.checked_bundle(state["current"])
        self.verify_operations_file(state["current"])
        inventory = self.inventory()
        self.owned(inventory, state["current"], exact=True)
        fail("last-verified-version-unhealthy", self.ready(inventory))
        news = state["current"]["news"]
        fail("last-verified-public-fingerprint-mismatch",
             self.verify_site(news, replacement) == self.verify_site(news, replacement, public=True))
        state.update(freeze=None, repair=replacement)
        self.save(state)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("/opt/polyu"))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("version")
    commands.add_parser("tick")
    commands.add_parser("inspect")
    for action in ("commission-start", "commission-check"):
        commission = commands.add_parser(action)
        commission.add_argument("governance")
        commission.add_argument("source")
        if action == "commission-check":
            commission.add_argument("expected_controller")
    image_evidence = commands.add_parser("image-evidence")
    image_evidence.add_argument("source")
    image_evidence.add_argument("owner")
    image_evidence.add_argument("expected_digests", type=json.loads)
    enroll = commands.add_parser("enroll")
    enroll.add_argument("source")
    enroll.add_argument("owner")
    enroll.add_argument("compatibility")
    enroll.add_argument("workflow")
    enroll.add_argument("ident")
    enroll.add_argument("external")
    enroll.add_argument("--expected-digests-json", type=json.loads)
    evidence = commands.add_parser("maintenance-evidence")
    evidence.add_argument("source")
    evidence.add_argument("workflow")
    evidence.add_argument("compatibility")
    commands.add_parser("maintenance-enroll")
    st = commands.add_parser("submit")
    st.add_argument("ident")
    st.add_argument("owner")
    poll = commands.add_parser("status")
    poll.add_argument("ident")
    ack = commands.add_parser("ack")
    ack.add_argument("ident")
    ack.add_argument("fingerprint")
    ack.add_argument("result")
    commands.add_parser("alert-test").add_argument("ident")
    for action in ("alert-claim", "alert-ack"):
        alert = commands.add_parser(action)
        alert.add_argument("ident")
        alert.add_argument("claimant")
    commands.add_parser("alert-check")
    commands.add_parser("alert-confirmed").add_argument("ident")
    commands.add_parser("monitor-beat")
    commands.add_parser("worker-check")
    commands.add_parser("watchdog-check")
    commands.add_parser("scheduler-mode")
    commands.add_parser("scheduler-capabilities")
    commands.add_parser("observer-check")
    observer = commands.add_parser("observer-sample")
    observer.add_argument("ident")
    observer.add_argument("outcome")
    repair = commands.add_parser("repair")
    repair.add_argument("good")
    repair.add_argument("replacement")
    args = parser.parse_args()
    controller = Controller(args.root)
    try:
        if args.command == "version":
            print(controller.version)
            return
        if args.command in ("commission-start", "commission-check"):
            print(json.dumps(controller.commission_verify(args.governance, args.source,
                                                       capture=args.command == "commission-start",
                                                       expected_controller=getattr(args, "expected_controller", None))))
            return
        if args.command == "image-evidence":
            controller.image_evidence(args.source, args.owner, args.expected_digests)
            return
        if args.command == "scheduler-mode":
            print(controller.scheduler())
            return
        if args.command == "scheduler-capabilities":
            print(json.dumps(controller.scheduler_capabilities()))
            return
        state = controller.state()
        if args.command == "inspect":
            try:
                live = controller.inventory()
                cfg = controller.config(controller.root)
                configured = controller.configured_images(cfg)
                news = controller.news(cfg)
                origin, origin_error = None, None
                try:
                    origin = controller.verify_site(news, "inspect")
                except ReleaseError as exc:
                    origin_error = str(exc)
                public_error = controller.sample_public({"news": news}, "inspect", origin)
                print(json.dumps({"current": controller.public_manifest(state["current"]), "configured": configured,
                                  "running": live, "all_healthy": controller.ready(live), "news": news,
                                  "legacy_files": {name: digest(controller.root / name) for name in FILES},
                                  "fingerprint": origin, "origin_error": origin_error, "public_error": public_error,
                                  "public_matches_origin": origin is not None and public_error is None,
                                  "transaction": controller.status(state["tx"]) if state["tx"] else None,
                                  "freeze": state["freeze"], "repair": state["repair"],
                                  "worker_ready": controller.watchdog_ready(), "monitor_ready": controller.monitor_ready(state),
                                  "scheduler": controller.scheduler(),
                                  "alerts_pending": len(controller.pending_alerts()),
                                  "alert_tested": controller.alert_tested(state), "controller": controller.version}))
            except (KeyError, ValueError) as exc:
                raise ReleaseError("invalid-production-compose") from exc
            return
        if args.command == "status":
            fail("invalid-run", valid(args.ident, RUN))
            tx = state["tx"]
            status = (controller.status(tx) if tx and tx["id"] == args.ident
                      else read(controller.directory / "results" / f"{args.ident}.json"))
            fail("unknown-release-run", status is not None)
            print(json.dumps(status))
            return
        if args.command == "ack":
            controller.acknowledge(args.ident, args.fingerprint, args.result)
            return
        if args.command == "alert-confirmed":
            fail("invalid-alert-query", valid(args.ident, RUN))
            fail("alert-not-confirmed", state["alerts"].get(args.ident, {}).get("confirmed"))
            return
        if args.command == "alert-check":
            print(json.dumps(controller.pending_alerts()))
            return
        if args.command in ("worker-check", "watchdog-check"):
            fail("independent-watchdog-required", controller.watchdog_ready())
            if args.command == "watchdog-check":
                fail("verified-recovery-baseline-required", state["current"] is not None)
            return
        with controller.locked(wait=False):
            if args.command == "tick":
                controller.tick()
            elif args.command == "enroll":
                print(json.dumps(controller.baseline(args.source, args.owner, args.compatibility, args.workflow, args.ident,
                                                     args.external, args.expected_digests_json)))
            elif args.command == "maintenance-evidence":
                fail("use-deployment-account", os.geteuid() != 0)
                print(json.dumps(controller.maintenance_evidence(args.source, args.workflow, args.compatibility)))
            elif args.command == "maintenance-enroll":
                fail("use-deployment-account", os.geteuid() != 0)
                print(json.dumps(controller.enroll_maintenance()))
            elif args.command == "submit":
                controller.stage(args.ident, args.owner, input().strip())
            elif args.command == "repair":
                controller.repair(args.good, args.replacement)
            elif args.command == "alert-test":
                controller.create_test_alert(args.ident)
            elif args.command == "alert-claim":
                print(json.dumps(controller.claim_alert(args.ident, args.claimant)))
            elif args.command == "alert-ack":
                controller.confirm_alert(args.ident, args.claimant)
            elif args.command == "monitor-beat":
                fail("independent-watchdog-required", controller.watchdog_ready())
                controller.record_monitor()
            elif args.command == "observer-check":
                controller.observer_check()
            elif args.command == "observer-sample":
                controller.observer_sample(args.ident, args.outcome)
    except (ReleaseError, OSError, EOFError, ValueError) as exc:
        parser.exit(1, f"release: {str(exc) if isinstance(exc, ReleaseError) else 'state-or-input-unavailable'}\n")


if __name__ == "__main__":
    main()
