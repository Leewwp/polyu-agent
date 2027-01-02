import argparse
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
OLD_SCHEMA_REVISION = "c19e2d27217a2fac4fb8d4f41c468220367f0801"
MEMORY_MIGRATION = "270101_agent_memory_forget_confirmation.sql"
MIGRATIONS = (
    "261112_agent_tool_call.sql",
    "261112_agent_tool_permission.sql",
    MEMORY_MIGRATION,
)
ES_DOCKERFILE = "resources/docker/polyu-es-stack-9.4.2.Dockerfile"
ES_CHECK = "resources/docker/check-es-plugin-compat.py"
CANCEL_CLASSES = {
    "framework": ("StreamTaskPendingCancelTest", "StreamTaskRace135Test"),
    "agent": ("AgentStreamPendingCancelTest", "AgentStreamRace135Test"),
}
SCENARIOS = {
    "es-ik-version": "Candidate matches its own IK ZIP, incompatible FROM is rejected",
    "es-ik-image": "Actual candidate image builds for the selected platform",
    "build-backend": "Maven Wrapper packages the candidate",
    "build-frontend": "Node 24 installs locked dependencies and builds the candidate",
    "browser-dependency": "Locked Playwright can launch Chromium",
    "fresh-database": "Schema and initialization load into an empty PostgreSQL volume",
    "upgrade-restore": "Old fixture upgrades twice and restores from its pre-upgrade backup",
    "stack-readiness": "Two JVMs and the fixture services run before assertions",
    "user-flows": "Live HTTP covers roles, SSE, shares, sources and object bytes",
    "browser": "Chromium covers login, stop, reask, reload and history",
    "cleanup": "This Compose project's containers, volumes and networks are removed",
}


class Failure(Exception):
    pass


def require(condition, message):
    if not condition:
        raise Failure(message)


class Run:
    def __init__(self, args, output):
        self.args = args
        self.output = output
        self.project = "polyuverify" + uuid.uuid4().hex[:12]
        self.env = dict(os.environ)
        self.env.update(
            VERIFY_JAR=str(output / "runtime" / "app.jar"),
            PLAYWRIGHT_SKIP_BROWSER_GC="1",
            VERIFY_DIST=str(output / "runtime" / "dist"),
        )
        self.compose_args = [
            "docker", "compose", "--env-file", os.devnull, "-p", self.project,
            "-f", str(HERE / "compose.yaml"),
        ]
        self.results = {
            "project": self.project,
            "revision": self.capture(["git", "rev-parse", "HEAD"]).stdout.strip(),
            "tracked_changes": self.capture(["git", "status", "--porcelain", "--untracked-files=no"]).stdout.splitlines(),
            "fault": args.fault,
            "flags": {"classifier": True, "shares": True, "memory": False, "run_slots_per_user": 1},
            "inputs": "synthetic users, campus prompts, fixture model/object, historical schema without user data",
            "scenarios": {
                name: {"expected": expectation, "status": "not-run"}
                for name, expectation in SCENARIOS.items()
            },
        }
        self.persist()

    def persist(self):
        pending = self.output / "result.new"
        pending.write_text(json.dumps(self.results, indent=2) + "\n")
        pending.replace(self.output / "result.json")

    def capture(self, argv, **kwargs):
        return subprocess.run(argv, cwd=ROOT, env=self.env, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              timeout=kwargs.pop("timeout", 30), **kwargs)

    def command(self, name, argv, *, timeout=300, input_data=None, cwd=ROOT, expected=0):
        path = self.output / f"{name}.log"
        with path.open("ab") as log:
            print(f"$ {' '.join(str(item) for item in argv)}", flush=True, file=sys.stderr)
            with subprocess.Popen(argv, cwd=cwd, env=self.env, start_new_session=True,
                                  stdin=subprocess.PIPE if input_data is not None else subprocess.DEVNULL,
                                  stdout=log, stderr=subprocess.STDOUT) as result:
                try:
                    result.communicate(input=input_data, timeout=timeout)
                except BaseException:
                    # The Docker CLI can have a separate Compose plugin in its process group.
                    try:
                        os.killpg(result.pid, signal.SIGTERM)
                        try:
                            result.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            os.killpg(result.pid, signal.SIGKILL)
                        else:
                            # Reap the leader before checking whether the plugin survived it.
                            os.killpg(result.pid, 0)
                            os.killpg(result.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    result.wait()
                    raise
            log.write(f"\nexit={result.returncode}\n".encode())
        require(result.returncode == expected, f"expected exit {expected}, got {result.returncode}; see {path}")
        return path

    def compose(self, name, *argv, **kwargs):
        return self.command(name, [*self.compose_args, *argv], **kwargs)

    def stage(self, name, operation):
        start = time.monotonic()
        result = self.results["scenarios"][name]
        result["status"] = "evidence-insufficient"
        self.persist()
        try:
            result["actual"] = operation()
            result["status"] = "pass"
        except BaseException as exc:
            result["actual"] = str(exc)
            result["status"] = "fail"
            raise
        finally:
            result["elapsed_seconds"] = round(time.monotonic() - start, 3)
            result["evidence"] = sorted(path.name for path in self.output.glob(f"{name}*") if path.is_file())
            self.persist()

    def es_versions(self):
        check = [sys.executable, "-I", "-B", ES_CHECK]
        self.command("es-ik-version-positive", check)
        paths = (
            ES_DOCKERFILE, "resources/docker/elasticsearch-analysis-ik-9.4.2.zip",
            "resources/docker/polyu-es-stack-9.4.2.compose.yaml",
            ".github/workflows/deploy.yml", ".github/workflows/es-plugin-compat.yml",
            "pom.xml", "rag/pom.xml",
        )
        with tempfile.TemporaryDirectory(prefix="ik-mismatch-") as tmp:
            candidate = Path(tmp)
            for relative in paths:
                target = candidate / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / relative, target)
            dockerfile = candidate / ES_DOCKERFILE
            source = dockerfile.read_text()
            changed, count = re.subn(r"(?m)^(FROM\s+\S+):\d+\.\d+\.\d+\b",
                                     r"\1:999.999.999", source)
            require(count == 1, "cannot create an unambiguous incompatible FROM")
            dockerfile.write_text(changed)
            evidence = self.command("es-ik-version-negative", [*check, "--repo-root", tmp], expected=1)
            require("version mismatch: ES server base image is 999.999.999" in evidence.read_text(),
                    "negative fixture did not fail on the version mismatch")
        return "positive exit 0, incompatible FROM exit 1 with version mismatch"

    def es_image(self):
        self.command("es-ik-image", [
            "docker", "build", "--platform", self.args.es_platform,
            "--iidfile", self.output / "es-ik-image-id", "-f", ES_DOCKERFILE, "resources/docker",
        ], timeout=360)
        image = (self.output / "es-ik-image-id").read_text().strip()
        name = self.project + "-ik"
        owner = f"polyu.verification={self.project}"
        filters = ["--filter", f"name=^/{name}$", "--filter", f"label={owner}"]
        try:
            created = self.capture(["docker", "create", "--network", "none", "--platform", self.args.es_platform,
                                    "--name", name, "--label", owner, "-e", "discovery.type=single-node",
                                    "-e", "xpack.security.enabled=false",
                                    "-e", "ES_JAVA_OPTS=-Xms512m -Xmx512m -XX:ActiveProcessorCount=2", image])
            require(created.returncode == 0, "could not create isolated ES container")
            cid = created.stdout.strip()
            self.command("es-ik-image-start", ["docker", "start", cid])
            deadline = time.monotonic() + 150
            while time.monotonic() < deadline:
                response = self.capture(["docker", "exec", cid, "curl", "-fsS", "--max-time", "5",
                                         "-H", "Content-Type: application/json", "-d",
                                         json.dumps({"analyzer": "ik_max_word", "text": "香港理工大学"}),
                                         "http://127.0.0.1:9200/_analyze"])
                if response.returncode == 0:
                    tokens = [item["token"] for item in json.loads(response.stdout)["tokens"]]
                    require(tokens and "香港" in tokens, "unexpected IK tokenizer response")
                    (self.output / "es-ik-image-tokens.json").write_text(json.dumps(tokens, ensure_ascii=False))
                    return f"{self.args.es_platform}, ik_max_word returned {len(tokens)} tokens"
                time.sleep(3)
            raise Failure("ES did not answer the IK analysis request")
        finally:
            owned = self.capture(["docker", "ps", "-aq", "--no-trunc", *filters])
            require(owned.returncode == 0, "cannot verify ownership of the IK container")
            for container in owned.stdout.splitlines():
                try:
                    self.command("es-ik-image-logs", ["docker", "logs", "--tail", "80", container])
                finally:
                    self.command("es-ik-image-remove", ["docker", "rm", "-fv", container])
            remaining = self.capture(["docker", "ps", "-aq", *filters])
            require(remaining.returncode == 0 and not remaining.stdout.strip(), "IK container still present")

    def build_backend(self):
        switches = ["-o"] if self.args.maven_offline else []
        self.command("build-backend", ["java", "-version"])
        if self.args.quality:
            yaml = (ROOT / ".github/workflows/backend.yml").read_text()
            match = re.search(r"(?m)^\s+-Dtest='(![^']+)'$", yaml)
            require(match is not None, "CI backend exclusion list is missing")
            test_selection = match[1]
        else:
            test_selection = ",".join(name for classes in CANCEL_CLASSES.values() for name in classes)
        self.command("build-backend-tests", [
            "./mvnw", "-B", *switches, "clean", "test",
            "-Dsurefire.failIfNoSpecifiedTests=false", "-Dtest=" + test_selection,
        ], timeout=600)
        totals = {}
        for module in ("framework", "infra-ai", "system", "rag", "agent", "bootstrap", "mcp-server"):
            reports = list((ROOT / module / "target/surefire-reports").glob("TEST-*.xml"))
            parsed = [ET.parse(path).getroot().attrib for path in reports]
            counts = {case["name"].rsplit(".", 1)[-1]: int(case["tests"]) - int(case.get("skipped", 0))
                      for case in parsed}
            for name in CANCEL_CLASSES.get(module, ()):
                require(counts.get(name, 0) > 0, f"{module}/{name} executed zero tests")
            totals[module] = sum(counts.values())
        (self.output / "build-backend-test-counts.json").write_text(json.dumps(totals, indent=2) + "\n")
        self.command("build-backend", ["./mvnw", "-B", *switches, "-DskipTests", "package"], timeout=600)
        artifact = ROOT / "bootstrap/target/bootstrap-0.0.1-SNAPSHOT.jar"
        require(artifact.is_file(), "bootstrap JAR does not exist")
        Path(self.env["VERIFY_JAR"]).parent.mkdir()
        shutil.copyfile(artifact, self.env["VERIFY_JAR"])
        return f"Maven packaged the candidate after {sum(totals.values())} tests"

    def build_frontend(self):
        frontend = ROOT / "frontend"
        require(not any((frontend / name).exists() for name in (".env.local", ".env.production", ".env.production.local")),
                "run acceptance in a clean checkout without Vite overrides")
        require(self.capture(["git", "diff", "--quiet", "HEAD", "--", "frontend/.env"]).returncode == 0,
                "tracked frontend environment differs from the tested revision")
        version = self.capture(["node", "-p", "process.versions.node"])
        require(version.returncode == 0 and version.stdout.startswith("24."), "Node 24 is required")
        node_env = {key: self.env.pop(key) for key in list(self.env)
                    if key.startswith("VITE_") or key == "NODE_OPTIONS"}
        try:
            self.command("build-frontend", ["node", "--version"])
            self.command("build-frontend", ["npm", "ci", "--no-audit"], cwd=ROOT / "frontend")
            if self.args.quality:
                for script in ("typecheck", "lint", "test", "check:waitfor"):
                    self.command("build-frontend", ["npm", "run", script], cwd=ROOT / "frontend")
                original_registry = self.env.get("npm_config_registry")
                self.env["npm_config_registry"] = "https://registry.npmjs.org"
                try:
                    self.command("build-frontend-audit", ["node", "scripts/npm-audit-gate.mjs"],
                                 cwd=ROOT / "frontend")
                finally:
                    if original_registry is None:
                        self.env.pop("npm_config_registry")
                    else:
                        self.env["npm_config_registry"] = original_registry
            self.command("build-frontend", ["npm", "run", "build", "--", "--outDir", self.env["VERIFY_DIST"]],
                         cwd=ROOT / "frontend")
        finally:
            self.env.update(node_env)
        require((Path(self.env["VERIFY_DIST"]) / "index.html").is_file(), "frontend index.html missing")
        return "Node " + version.stdout.strip() + ", locked install and production bundle"

    def browser_deps(self):
        self.command("browser-dependency", ["npm", "ci", "--no-audit"], cwd=HERE)
        self.command("browser-dependency", ["node", "node_modules/playwright/cli.js", "install", "chromium"], cwd=HERE)
        self.command("browser-dependency", ["node", "--input-type=module", "-e",
                     "import { chromium } from 'playwright'; const b = await chromium.launch(); await b.close();"], cwd=HERE)
        return "locked Chromium launched"

    def sql(self, name, source, database="ragent"):
        return self.compose(name, "exec", "-T", "db", "psql", "-X", "-v", "ON_ERROR_STOP=1",
                            "-U", "postgres", "-d", database, input_data=source)

    def fresh_database(self):
        self.compose("fresh-database-start", "up", "-d", "--wait", "--wait-timeout", "90", "db")
        for filename in ("schema_pg.sql", "init_data_pg.sql"):
            self.sql("fresh-database", (ROOT / "resources/database" / filename).read_bytes())
        pwd = uuid.uuid4().hex
        self.env["VERIFY_PASSWORD"] = pwd
        self.sql("fresh-database", f"""
            INSERT INTO t_user (id, username, password, role) VALUES
              ('100001', 'verify-user', '{pwd}', 'user'),
              ('100002', 'verify-admin', '{pwd}', 'admin');
            INSERT INTO t_knowledge_base (id, name, embedding_model, collection_name, created_by) VALUES
              ('100100', 'Synthetic campus reference', 'qwen-emb-8b', 'verify_fixture', 'verify-admin');
        """.encode())
        self.sql("fresh-database", (HERE / "source-fixture.sql").read_bytes())
        return "initialized schema and created two temporary accounts"

    def database_upgrade(self):
        historical = self.capture(["git", "show", f"{OLD_SCHEMA_REVISION}:resources/database/schema_pg.sql"])
        require(historical.returncode == 0, "historical schema missing; use a Git checkout with full history")
        self.sql("upgrade-restore", b"CREATE DATABASE legacy; CREATE DATABASE restored;")
        self.sql("upgrade-restore", historical.stdout.encode(), "legacy")
        self.sql("upgrade-restore", b"""
            INSERT INTO t_user(id, username, password, role) VALUES ('980','upgrade-fixture','fixture','user');
            INSERT INTO t_agent_conversation(id, conversation_id, user_id, title)
                VALUES ('981','982','980','Old conversation');
            INSERT INTO t_agent_message(id, conversation_id, user_id, role, content)
                VALUES ('983','982','980','assistant','Legacy answer');
        """, "legacy")
        backup = self.capture([*self.compose_args, "exec", "-T", "db", "pg_dump", "-U", "postgres", "legacy"])
        require(backup.returncode == 0, "pre-upgrade pg_dump failed")
        def migrate():
            for migration in MIGRATIONS:
                self.sql("upgrade-restore", (ROOT / "resources/database/upgrades/v2.0.0" / migration).read_bytes(), "legacy")
        migrate()
        preserved = """
            IF NOT EXISTS (SELECT FROM t_agent_message WHERE id='983' AND content='Legacy answer')
                THEN RAISE EXCEPTION 'legacy message missing'; END IF;
        """
        self.sql("upgrade-restore", f"""
            DO $$ BEGIN {preserved} END $$;
            INSERT INTO t_agent_tool_call
                (id, conversation_id, user_id, message_id, block_index, tool_name, decision, status)
                VALUES ('984','982','980','983',0,'fixture','ALLOW','done');
            INSERT INTO t_agent_tool_permission (id, role, tool_id, decision)
                VALUES ('985','user','mcp:fixture','DENY');
            UPDATE t_agent_message SET memory_review='PENDING', memory_review_targets='986' WHERE id='983';
            INSERT INTO t_agent_memory_cursor (user_id, forget_message_id) VALUES ('980','983');
        """.encode(), "legacy")
        migrate()
        self.sql("upgrade-restore", f"""
            DO $$ BEGIN {preserved}
                IF NOT EXISTS (SELECT FROM t_agent_tool_call WHERE id='984' AND status='done')
                    OR NOT EXISTS (SELECT FROM t_agent_tool_permission WHERE id='985' AND decision='DENY')
                    THEN RAISE EXCEPTION 'new writes cannot be read'; END IF;
            END $$;
        """.encode(), "legacy")
        self.sql("upgrade-restore", backup.stdout.encode(), "restored")
        self.sql("upgrade-restore", f"""
            DO $$ BEGIN {preserved}
                IF to_regclass('t_agent_tool_call') IS NOT NULL OR to_regclass('t_agent_tool_permission') IS NOT NULL
                    THEN RAISE EXCEPTION 'restored schema contains new tables'; END IF;
            END $$;
        """.encode(), "restored")
        self.memory_migration()
        return (f"Restored a pre-upgrade logical dump of {OLD_SCHEMA_REVISION}; "
                f"{len(MIGRATIONS)} scripts passed both runs and memory rollback guards passed")

    def memory_migration(self):
        root = ROOT / "resources/database"
        upgrade = (root / "upgrades/v2.0.0" / MEMORY_MIGRATION).read_bytes()
        rollback = (root / "rollbacks" / MEMORY_MIGRATION).read_bytes()

        def catalog(database):
            result = self.capture([*self.compose_args, "exec", "-T", "db", "psql", "-XAt",
                                   "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", database], input="""
                SELECT attrelid::regclass, attname, format_type(atttypid, atttypmod),
                       attnotnull, atthasdef, attcollation::regcollation, attidentity, attgenerated
                FROM pg_attribute
                WHERE attnum > 0 AND NOT attisdropped AND (
                  (attrelid='public.t_agent_message'::regclass AND attname IN ('memory_review','memory_review_targets'))
                  OR (attrelid='public.t_agent_memory_cursor'::regclass AND attname='forget_message_id'))
                ORDER BY attname;
                SELECT pg_get_indexdef(indexrelid), indisvalid, indisready
                FROM pg_index WHERE indexrelid=to_regclass('public.idx_agent_memory_review_pending');
            """)
            require(result.returncode == 0, f"cannot inspect memory schema in {database}")
            return result.stdout.splitlines()

        def rejected(database, script, reason):
            result = self.capture([*self.compose_args, "exec", "-T", "db", "psql", "-X",
                                   "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", database],
                                  input=script.decode())
            require(result.returncode == 3 and reason in result.stdout,
                    f"expected migration guard in {database}: {reason}; got {result.stdout}")

        fresh = catalog("ragent")
        require(len(fresh) == 4 and catalog("legacy") == fresh, "fresh and upgraded memory schemas differ")
        require(not catalog("restored"), "pre-upgrade backup contains new memory structures")
        rejected("legacy", rollback, "存在长期记忆确认状态、目标或遗忘边界")
        self.sql("upgrade-restore", b"""
            DO $$ BEGIN
                IF NOT EXISTS (SELECT FROM t_agent_message WHERE id='983'
                               AND memory_review='PENDING' AND memory_review_targets='986')
                   OR NOT EXISTS (SELECT FROM t_agent_memory_cursor WHERE user_id='980' AND forget_message_id='983')
                   THEN RAISE EXCEPTION 'memory state lost'; END IF;
            END $$;
        """, "legacy")
        self.sql("upgrade-restore", upgrade, "restored")
        self.sql("upgrade-restore", rollback, "restored")
        require(not catalog("restored"), "empty memory rollback left schema changes")
        self.sql("upgrade-restore", b"ALTER TABLE t_agent_message ADD COLUMN memory_review integer;", "restored")
        conflict = catalog("restored")
        rejected("restored", upgrade, "长期记忆确认列与预期结构冲突")
        require(catalog("restored") == conflict, "rejected upgrade left partial schema changes")

    def ready(self):
        self.compose("stack-readiness", "up", "-d", "--wait", "--wait-timeout", "100", "web")
        port = self.capture([*self.compose_args, "port", "web", "8080"])
        address = port.stdout.strip()
        require(port.returncode == 0 and re.fullmatch(r"127\.0\.0\.1:\d+", address),
                f"invalid loopback address: {address!r}")
        self.env["VERIFY_BASE"] = "http://" + address
        self.compose("stack-readiness", "up", "-d", "--wait", "--wait-timeout", "100", "app", "peer")
        self.command("stack-readiness", ["node", "flows.mjs", "ready"], cwd=HERE, timeout=100)
        identities = self.capture([*self.compose_args, "ps", "-q", "app", "peer"]).stdout.splitlines()
        require(len(set(identities)) == 2, "two different app containers are required")
        (self.output / "stack-readiness-jvms.json").write_text(json.dumps(identities, indent=2))
        return "both app instances answer engine metadata through separate routes"

    def probe(self, name, mode):
        self.env["VERIFY_EVIDENCE"] = str(self.output)
        if self.args.fault == "missing-peer" and mode == "api":
            self.compose("user-flows-fault", "stop", "peer")
        self.command(name, ["node", "flows.mjs", mode], cwd=HERE)
        for prefix in ("run-lock", "run-permit"):
            keys = self.capture([*self.compose_args, "exec", "-T", "redis", "redis-cli",
                                 "--scan", "--pattern", f"ragent:agent:{prefix}:*"])
            require(keys.returncode == 0 and not keys.stdout.strip(), f"leftover Redis {prefix}: {keys.stdout}")
        return f"{mode} assertions completed; Redis run locks and permits released"

    def cleanup(self):
        for command, label in ((("ps", "-a", "-q"), "containers"),
                               (("network", "ls", "-q"), "networks"),
                               (("volume", "ls", "-q"), "volumes")):
            remaining = self.capture(["docker", *command,
                                      "--filter", f"label=com.docker.compose.project={self.project}"])
            require(remaining.returncode == 0 and not remaining.stdout.strip(),
                    f"{label} still present or cannot be checked: {remaining.stdout.strip()}")
        self.remove_runtime()
        return "zero project containers, networks and volumes; static runtime files removed"

    def remove_runtime(self):
        runtime = self.output / "runtime"
        if runtime.exists():
            shutil.rmtree(runtime)

    def pin_local_docker(self):
        host = self.env.get("DOCKER_HOST")
        if not host or self.env.get("DOCKER_CONTEXT"):
            context = self.capture(["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"])
            require(context.returncode == 0, "cannot resolve Docker context")
            host = context.stdout.strip()
        require(host.startswith("unix:///") and Path(host[7:]).is_socket(),
                "acceptance requires a local Docker Unix socket")
        self.env.pop("DOCKER_CONTEXT", None)
        self.env["DOCKER_HOST"] = host

    def execute(self):
        self.stage("es-ik-version", self.es_versions)
        if not self.args.es_only or self.args.es_platform:
            self.pin_local_docker()
        if self.args.es_platform:
            self.stage("es-ik-image", self.es_image)
        else:
            self.results["scenarios"]["es-ik-image"]["status"] = "not-applicable"
        if self.args.es_only:
            for name in SCENARIOS.keys() - {"es-ik-version", "es-ik-image"}:
                self.results["scenarios"][name]["status"] = "not-applicable"
            self.persist()
            return
        failed = False
        has_stack = False
        try:
            self.stage("build-backend", self.build_backend)
            self.stage("build-frontend", self.build_frontend)
            self.stage("browser-dependency", self.browser_deps)
            has_stack = True
            self.stage("fresh-database", self.fresh_database)
            self.stage("upgrade-restore", self.database_upgrade)
            self.stage("stack-readiness", self.ready)
            self.stage("user-flows", lambda: self.probe("user-flows", "api"))
            self.stage("browser", lambda: self.probe("browser", "browser"))
        except BaseException:
            failed = True
            raise
        finally:
            try:
                if has_stack:
                    self.stage("cleanup", self.teardown)
                else:
                    self.remove_runtime()
            except Exception as exc:
                print(f"Cleanup failed for {self.project}: {exc}", file=sys.stderr)
                if not failed:
                    raise

    def teardown(self):
        # Retain the original exception while letting the bounded cleanup finish.
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        try:
            self.compose("cleanup-stack", "logs", "--no-color", timeout=25)
        except (Failure, OSError, subprocess.TimeoutExpired) as exc:
            print(f"Compose logs unavailable: {exc}", file=sys.stderr)
        try:
            self.compose("cleanup", "down", "-v", "--remove-orphans", "--timeout", "5", timeout=60)
        finally:
            try:
                result = self.cleanup()
                time.sleep(1)
                self.cleanup()
            finally:
                self.remove_runtime()
        return result


def interrupted(signum, _frame):
    raise KeyboardInterrupt(f"received signal {signum}")


def main():
    parser = argparse.ArgumentParser(description="Run isolated PolyUGuide acceptance checks")
    parser.add_argument("--output", type=Path, help="new evidence directory (default: a temporary directory)")
    parser.add_argument("--maven-offline", action="store_true", help="use prepopulated Maven cache")
    parser.add_argument("--quality", action="store_true", help="also run backend CI, frontend checks and audit")
    parser.add_argument("--es-only", action="store_true", help="only run ES compatibility checks")
    parser.add_argument("--es-platform", choices=("linux/amd64", "linux/arm64"), help="also build the actual ES+IK image")
    parser.add_argument("--fault", choices=("missing-peer",), help="deliberately stop the second JVM during verification")
    args = parser.parse_args()
    require(not (args.es_only and (args.fault or args.quality)), "--es-only cannot run application checks")
    signal.signal(signal.SIGTERM, interrupted)
    if args.output:
        output = args.output.resolve()
        output.mkdir(parents=True, exist_ok=False, mode=0o700)
    else:
        output = Path(tempfile.mkdtemp(prefix="polyu-verification-"))
    print(f"Evidence: {output}", flush=True)
    if args.es_only:
        Run(args, output).execute()
        return
    lock = ROOT / ".output" / "verify-polyu.lock"
    lock.parent.mkdir(exist_ok=True)
    with lock.open("a") as lease:
        try:
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Failure("this checkout is already running acceptance") from None
        Run(args, output).execute()


if __name__ == "__main__":
    try:
        main()
    except (Failure, OSError, KeyboardInterrupt, subprocess.TimeoutExpired) as exc:
        print(f"Verification failed: {exc}", file=sys.stderr)
        sys.exit(1)
