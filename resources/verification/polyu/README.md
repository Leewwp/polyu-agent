# Local acceptance

Run from a full Git checkout with a local Docker Unix socket, Docker Compose v2, Python 3.9+, JDK 17,
Node 24, npm and the Chromium host dependencies. On ARM, Docker must
support running the linux/amd64 RocketMQ image. The first run downloads
public build dependencies, container images and a locked Chromium version.

```sh
resources/verification/polyu/verify --output /tmp/polyu-evidence
```

The directory must be new. Use `--maven-offline` with a populated Maven
Wrapper cache. The default backend gate runs the four pending-cancel and
Race135 suites and checks that each executed tests. Add `--quality` to run
the complete CI backend unit selection and
frontend typecheck, lint, unit tests, wait-for gate and npm audit. The audit
requires an npm registry that serves the audit endpoint.

- The application uses a fresh composition with an empty PostgreSQL volume,
  Redis, object storage and two JVMs. Nginx binds a random loopback port,
  proxies the frontend and API, and supplies two distinct app routes. The
  JVMs and their dependencies live on an internal network.
- The HTTP checks exercise authenticated roles, Chinese and English rule
  refusal, persisted history, public sharing and revocation, published source
  projection, and uploaded object readback. The model fixture supplies
  latency and deterministic text for the two-JVM stop/reask checks. Browser
  checks exercise login, immediate stop, reask and history on refresh at
  390 px in Chinese and 1440 px in English. Fixture text and seeded source
  data provide deterministic evidence for plumbing.
- The database check installs the current schema and seed files into a fresh
  database. A separate database gets the schema immediately preceding the
  two tool governance migrations, a synthetic conversation, and two runs
  of both tool migrations and the memory confirmation migration. The check
  compares the new memory columns and index with the fresh database and
  verifies that rollback refuses to remove recorded confirmation data.
  A third database restores the pre-upgrade dump and checks the old schema
  and data. It also tests rollback without confirmation data and verifies
  that a conflicting column causes the entire upgrade to roll back.
- The ES gate checks the real repository Dockerfile and IK archive, then
  changes only the FROM version in a temporary fixture and requires the
  specific mismatch failure. `--es-only` runs this gate without starting the
  stack. Add `--es-platform linux/amd64` or `--es-platform linux/arm64` to
  build the actual image for that platform and exercise IK tokenization in a network-isolated container.

`result.json` records the Git revision, scenario status, durations and
associated logs or screenshots. Every required scenario must pass for exit
zero. To exercise failure propagation and cleanup, run with
`--fault missing-peer`. The second JVM stops after the readiness check,
required HTTP checks fail and the command exits nonzero. Cleanup checks
for remaining containers, volumes and networks with this run's Compose
project label. If the process receives SIGKILL, use the printed evidence
directory's `result.json` to identify that project before cleaning up.

The stack exercises local service behavior with synthetic data and a fixture
model. Real generation quality, MCP tooling and arbitrary historical
upgrades require their own acceptance evidence.
