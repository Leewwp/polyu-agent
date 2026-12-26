#!/usr/bin/env python3
"""ES server image <-> analysis-ik plugin version consistency gate.

Why this exists
---------------
Elasticsearch loads a JVM plugin only when the plugin's
``plugin-descriptor.properties`` declares ``elasticsearch.version`` equal to
the running server version (exact match). The ES *base image* and the IK
*plugin ZIP* therefore have to be released in lockstep: a Dependabot bump of
``docker.elastic.co/elasticsearch/elasticsearch`` alone breaks the image build
(``elasticsearch-plugin install`` exits 70, deploy skipped; #629 -> run
49962742092).

This check parses the *actual* Dockerfile instructions (not file names):
  * resolves the single FROM base image tag (comments ignored; multi-stage /
    unparseable / variable tags are rejected as ambiguous),
  * finds the ZIP actually COPYied and installed by ``elasticsearch-plugin``,
  * reads ``plugin-descriptor.properties`` directly from the ZIP and compares
    its ``name`` and ``elasticsearch.version`` with the server tag,
  * verifies the ZIP SHA256 against the Dockerfile header record (and optional
    checksum sidecar files),
  * verifies compose / deploy.yml build matrix / deploy trigger paths / this
    workflow's PR trigger paths still point at the checked files.

Scope split (client vs plugin)
------------------------------
* Server <-> plugin: MUST match exactly (plugin API is verified at load time).
* App Java client ``co.elastic.clients:elasticsearch-java``: version-managed by
  the Spring Boot BOM in pom.xml (``spring-boot.version``); the 9.x client is
  compatible with ES 9.x servers across minor/patch releases and does NOT need
  to equal the server version (e.g. 9.4.9 client <-> 9.4.2 server is fine).
  It is not asserted here; inspect the resolved version offline with:
    ./mvnw -B -o -pl rag dependency:list \
      -DincludeGroupIds=co.elastic.clients \
      -DincludeArtifactIds=elasticsearch-java
  Dependabot stays enabled for /resources/docker: when it proposes an ES image
  bump, this PR check fails until the IK ZIP (and its recorded SHA256) is
  updated to the same version. Do not disable Dependabot to silence it.

Pure standard library, offline, no secrets. Usage:
    python3 -I -B resources/docker/check-es-plugin-compat.py [--repo-root DIR]
"""

import argparse
import hashlib
import json
import re
import shlex
import sys
import zipfile
from pathlib import Path
from urllib.parse import urlparse

DOCKERFILE_REL = "resources/docker/polyu-es-stack-9.4.2.Dockerfile"
ZIP_REL = "resources/docker/elasticsearch-analysis-ik-9.4.2.zip"
COMPOSE_REL = "resources/docker/polyu-es-stack-9.4.2.compose.yaml"
DEPLOY_REL = ".github/workflows/deploy.yml"
WORKFLOW_REL = ".github/workflows/es-plugin-compat.yml"
SCRIPT_REL = "resources/docker/check-es-plugin-compat.py"
ROOT_POM_REL = "pom.xml"
RAG_POM_REL = "rag/pom.xml"

EXPECTED_PLUGIN_NAME = "analysis-ik"
VERSION_RE = re.compile(r"^v?\d+(?:\.\d+)+$")
HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")


class Report:
    def __init__(self):
        self.errors = []
        self.infos = []
        self.oks = []

    def error(self, msg):
        self.errors.append(msg)
        print("[error] " + msg)

    def info(self, msg):
        self.infos.append(msg)
        print("[info] " + msg)

    def ok(self, msg):
        self.oks.append(msg)
        print("[ok] " + msg)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


# --------------------------------------------------------------------------
# Tiny indentation-based YAML subset helpers (stdlib only, no PyYAML needed)
# --------------------------------------------------------------------------
def yaml_lines(text):
    """Return [(indent, stripped_text)] skipping blank and comment lines."""
    out = []
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        out.append((len(raw) - len(raw.lstrip(" ")), raw.strip()))
    return out


def strip_yaml_scalar(value):
    v = value.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
        v = v[1:-1]
    # drop trailing " # comment" outside quotes (simple heuristic)
    if " #" in v and not v.startswith(("'", '"')):
        v = v.split(" #", 1)[0].rstrip()
    return v


def find_key_block(items, start, end, key):
    """Find unique `key:` inside items[start:end]; return (indent, body_start, body_end)."""
    hits = []
    pat = re.compile(r"^" + re.escape(key) + r"\s*:(?:\s|$)")
    i = start
    while i < end:
        ind, txt = items[i]
        if pat.match(txt):
            body_end = i + 1
            while body_end < end and items[body_end][0] > ind:
                body_end += 1
            hits.append((ind, i + 1, body_end))
        i += 1
    if len(hits) == 0:
        return None
    if len(hits) > 1:
        return ("ambiguous", hits)
    return hits[0]


def find_key_value(items, start, end, key):
    """Return unique scalar/block value text for `key:` in items[start:end]."""
    hits = []
    pat = re.compile(r"^" + re.escape(key) + r"\s*:(?:\s+|$)(.*)$")
    for i in range(start, end):
        ind, txt = items[i]
        m = pat.match(txt)
        if m:
            hits.append((ind, strip_yaml_scalar(m.group(1)), i))
    return hits


def parse_paths_list(items, start, end, paths_indent):
    """Collect list items under a `paths:` block (indent > paths_indent, `- value`)."""
    vals = []
    for i in range(start, end):
        ind, txt = items[i]
        if ind <= paths_indent:
            continue
        if txt.startswith("- "):
            vals.append(strip_yaml_scalar(txt[2:]))
        elif txt == "-":
            vals.append("")
    return vals


def trigger_paths(text, trigger_key, report, label):
    """Extract `on.<trigger_key>.paths` list from a GitHub Actions workflow."""
    items = yaml_lines(text)
    top = [i for i, (ind, txt) in enumerate(items) if ind == 0 and re.match(r"^['\"]?on['\"]?\s*:", txt)]
    if len(top) != 1:
        report.error("%s: cannot locate unique top-level `on:` trigger block (found %d)" % (label, len(top)))
        return None
    on_idx = top[0]
    on_indent = items[on_idx][0]
    on_end = on_idx + 1
    while on_end < len(items) and items[on_end][0] > on_indent:
        on_end += 1
    trig = find_key_block(items, on_idx + 1, on_end, trigger_key)
    if trig is None:
        report.error("%s: missing `on.%s` trigger" % (label, trigger_key))
        return None
    if trig[0] == "ambiguous":
        report.error("%s: multiple `on.%s` blocks are ambiguous" % (label, trigger_key))
        return None
    t_indent, t_body_start, t_body_end = trig
    paths = find_key_block(items, t_body_start, t_body_end, "paths")
    if paths is None:
        report.error("%s: `on.%s` has no `paths` filter; required paths cannot be verified" % (label, trigger_key))
        return None
    if paths[0] == "ambiguous":
        report.error("%s: multiple `on.%s.paths` blocks are ambiguous" % (label, trigger_key))
        return None
    p_indent, p_body_start, p_body_end = paths
    vals = parse_paths_list(items, p_body_start, p_body_end, p_indent)
    if not vals:
        report.error("%s: `on.%s.paths` is empty" % (label, trigger_key))
        return None
    return vals


# --------------------------------------------------------------------------
# Dockerfile parsing
# --------------------------------------------------------------------------
def dockerfile_instructions(text):
    """Return [(start_line, instruction_text)] with comments stripped and
    line continuations joined. Honors `# escape=` directive."""
    lines = text.splitlines()
    escape = "\\"
    for raw in lines:
        s = raw.strip()
        if not s:
            continue
        if s.startswith("#"):
            m = re.match(r"^#\s*escape\s*=\s*(\S)\s*$", s, re.I)
            if m:
                escape = m.group(1)
            continue
        break
    instrs = []
    buf = ""
    start_line = None
    for idx, raw in enumerate(lines, 1):
        s = raw.rstrip("\r\n")
        if buf == "":
            if not s.strip() or s.lstrip().startswith("#"):
                continue
            start_line = idx
        else:
            if s.lstrip().startswith("#"):
                continue
        if s.rstrip().endswith(escape):
            buf += s.rstrip()[:-1].rstrip() + " "
        else:
            buf += s
            instrs.append((start_line, buf.strip()))
            buf = ""
            start_line = None
    if buf.strip():
        instrs.append((start_line, buf.strip()))
    return instrs


def parse_image_tag(image_ref, line_no, report):
    """Return (image_ref, version_tag) or (None, None)."""
    if "$" in image_ref or "{" in image_ref:
        report.error("Dockerfile:%d FROM image %r contains an unresolved variable; version cannot be resolved"
                     % (line_no, image_ref))
        return None, None
    if "@" in image_ref:
        name, digest = image_ref.split("@", 1)
        last_part = name.rsplit("/", 1)[-1]
        if ":" not in last_part:
            report.error("Dockerfile:%d FROM image %r uses digest %r without a version tag; version cannot be parsed"
                         % (line_no, image_ref, digest))
            return None, None
        image_ref_no_digest = name
    else:
        image_ref_no_digest = image_ref
    last_part = image_ref_no_digest.rsplit("/", 1)[-1]
    if ":" not in last_part:
        report.error("Dockerfile:%d FROM image %r has no version tag; version cannot be parsed"
                     % (line_no, image_ref))
        return None, None
    tag = last_part.rsplit(":", 1)[1]
    if not VERSION_RE.match(tag):
        report.error("Dockerfile:%d FROM image %r has non-version tag %r; version cannot be parsed"
                     % (line_no, image_ref, tag))
        return None, None
    return image_ref, tag


def split_copy_args(args, line_no, report):
    """Return (sources, dest) for COPY args, or None on unsupported/ambiguous form."""
    stripped = args.strip()
    if stripped.startswith("["):
        try:
            arr = json.loads(stripped)
        except ValueError as exc:
            report.error("Dockerfile:%d COPY JSON form cannot be parsed: %s" % (line_no, exc))
            return None
        if not isinstance(arr, list) or len(arr) < 2:
            report.error("Dockerfile:%d COPY JSON form needs at least one source and a destination" % line_no)
            return None
        return [str(x) for x in arr[:-1]], str(arr[-1])
    try:
        tokens = shlex.split(stripped)
    except ValueError as exc:
        report.error("Dockerfile:%d COPY args cannot be tokenized: %s" % (line_no, exc))
        return None
    while tokens and tokens[0].startswith("--"):
        flag = tokens.pop(0)
        if flag.startswith("--from="):
            report.error("Dockerfile:%d COPY --from=... is not supported by this offline check; "
                         "cannot verify ZIP provenance" % line_no)
            return None
    if len(tokens) < 2:
        report.error("Dockerfile:%d COPY needs at least one source and a destination" % line_no)
        return None
    return tokens[:-1], tokens[-1]


def parse_dockerfile(text, report):
    """Return dict with base image, version, zip copy, plugin install or None."""
    instrs = dockerfile_instructions(text)
    stages = []
    current = None
    for line_no, instr in instrs:
        parts = instr.split(None, 1)
        if not parts:
            continue
        cmd = parts[0].upper()
        args = parts[1] if len(parts) > 1 else ""
        if cmd == "FROM":
            tokens = args.split()
            while tokens and tokens[0].startswith("--"):
                tokens.pop(0)
            if not tokens:
                report.error("Dockerfile:%d FROM instruction has no image" % line_no)
                return None
            image_ref = tokens[0]
            alias = None
            if len(tokens) >= 3 and tokens[1].lower() == "as":
                alias = tokens[2]
            current = {
                "line": line_no,
                "image": image_ref,
                "alias": alias,
                "copies": [],
                "installs": [],
            }
            stages.append(current)
            continue
        if current is None:
            report.error("Dockerfile:%d instruction %s appears before any FROM" % (line_no, cmd))
            return None
        if cmd == "COPY":
            parsed = split_copy_args(args, line_no, report)
            if parsed is None:
                continue
            sources, dest = parsed
            for src in sources:
                if src.lower().endswith(".zip"):
                    current["copies"].append({"line": line_no, "src": src, "dest": dest})
        elif cmd == "RUN":
            for m in re.finditer(r"elasticsearch-plugin\s+install\b([^;&|\n]*)", args):
                rest = m.group(1)
                try:
                    toks = shlex.split(rest)
                except ValueError:
                    toks = rest.split()
                target = None
                for tok in toks:
                    if tok.startswith("--"):
                        continue
                    target = tok
                    break
                current["installs"].append({"line": line_no, "raw": rest.strip(), "target": target})

    if not stages:
        report.error("Dockerfile: no FROM instruction found")
        return None
    if len(stages) > 1:
        report.error("Dockerfile: found %d FROM stages (multi-stage); refusing ambiguous base image resolution"
                     % len(stages))
        return None
    stage = stages[0]
    if stage["image"].lower() in [s["alias"].lower() for s in stages if s.get("alias")]:
        report.error("Dockerfile:%d FROM references another stage alias %r; version cannot be resolved"
                     % (stage["line"], stage["image"]))
        return None

    image_ref, version = parse_image_tag(stage["image"], stage["line"], report)

    if len(stage["copies"]) == 0:
        report.error("Dockerfile: no COPY instruction for a plugin .zip was found")
        copy = None
    elif len(stage["copies"]) > 1:
        report.error("Dockerfile: multiple ZIP COPY instructions found (ambiguous): %s"
                     % ", ".join("%s:%d -> %s" % (c["src"], c["line"], c["dest"]) for c in stage["copies"]))
        copy = None
    else:
        copy = stage["copies"][0]

    if len(stage["installs"]) == 0:
        report.error("Dockerfile: no `elasticsearch-plugin install` instruction found")
        install = None
    elif len(stage["installs"]) > 1:
        report.error("Dockerfile: multiple `elasticsearch-plugin install` instructions found (ambiguous)")
        install = None
    else:
        install = stage["installs"][0]

    install_path = None
    if install is not None:
        target = install["target"]
        if not target:
            report.error("Dockerfile:%d elasticsearch-plugin install has no target" % install["line"])
        elif target.startswith("file://"):
            parsed_url = urlparse(target)
            install_path = parsed_url.path
            if not install_path:
                report.error("Dockerfile:%d elasticsearch-plugin install file URL has no path: %r"
                             % (install["line"], target))
        elif target.startswith("http://") or target.startswith("https://"):
            report.error("Dockerfile:%d elasticsearch-plugin install uses remote URL %r; "
                         "cannot verify ZIP offline — COPY the local ZIP instead" % (install["line"], target))
        else:
            report.error("Dockerfile:%d unsupported elasticsearch-plugin install target %r "
                         "(expected file:///... from a COPY)" % (install["line"], target))

    if copy is not None and install_path is not None and copy["dest"] != install_path:
        report.error("Dockerfile: COPY destination %r does not match installed plugin path %r"
                     % (copy["dest"], install_path))

    return {
        "image": image_ref,
        "version": version,
        "copy": copy,
        "install_path": install_path,
    }


# --------------------------------------------------------------------------
# ZIP / plugin descriptor / digest
# --------------------------------------------------------------------------
def read_plugin_descriptor(zip_path, report):
    try:
        zf = zipfile.ZipFile(str(zip_path), "r")
    except (zipfile.BadZipFile, OSError) as exc:
        report.error("ZIP %s cannot be opened: %s" % (zip_path, exc))
        return None
    with zf:
        names = zf.namelist()
        root_hits = [n for n in names if n == "plugin-descriptor.properties"]
        nested_hits = [n for n in names
                       if n != "plugin-descriptor.properties" and n.rstrip("/").split("/")[-1] == "plugin-descriptor.properties"]
        if len(root_hits) == 0:
            if nested_hits:
                report.error("ZIP %s has plugin-descriptor.properties only at nested path(s) %s; "
                             "expected at archive root" % (zip_path, nested_hits))
            else:
                report.error("ZIP %s is missing plugin-descriptor.properties" % zip_path)
            return None
        if len(root_hits) > 1:
            report.error("ZIP %s contains duplicate plugin-descriptor.properties entries" % zip_path)
            return None
        try:
            raw = zf.read(root_hits[0])
        except (zipfile.BadZipFile, KeyError, OSError) as exc:
            report.error("ZIP %s descriptor cannot be read: %s" % (zip_path, exc))
            return None
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        report.error("ZIP %s descriptor is not UTF-8: %s" % (zip_path, exc))
        return None

    props = {}
    for lineno, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if not s or s.startswith("#") or s.startswith("!"):
            continue
        if "=" in s:
            key, value = s.split("=", 1)
        elif ":" in s:
            key, value = s.split(":", 1)
        else:
            report.error("ZIP %s descriptor line %d is malformed: %r" % (zip_path, lineno, line))
            return None
        key = key.strip()
        value = value.strip()
        if not key:
            report.error("ZIP %s descriptor line %d has empty key" % (zip_path, lineno))
            return None
        if key in props:
            report.error("ZIP %s descriptor has duplicate key %r (ambiguous)" % (zip_path, key))
            return None
        props[key] = value

    missing = [k for k in ("name", "elasticsearch.version") if not props.get(k)]
    if missing:
        report.error("ZIP %s descriptor is missing required key(s): %s" % (zip_path, ", ".join(missing)))
        return None
    if props["name"] != EXPECTED_PLUGIN_NAME:
        report.error("ZIP %s descriptor name=%r does not match expected plugin %r"
                     % (zip_path, props["name"], EXPECTED_PLUGIN_NAME))
    plugin_es_version = props["elasticsearch.version"]
    if not VERSION_RE.match(plugin_es_version):
        report.error("ZIP %s descriptor elasticsearch.version=%r cannot be parsed as a version"
                     % (zip_path, plugin_es_version))
        return None
    return props


def collect_recorded_digests(dockerfile_text, zip_path, repo_root):
    records = []
    for m in re.finditer(r"SHA256[:\s=]*([0-9a-fA-F]{64})", dockerfile_text):
        records.append((m.group(1).lower(), "Dockerfile header comment"))
    sidecars = [Path(str(zip_path) + ".sha256")]
    for name in ("SHA256SUMS", "SHA256SUMS.txt", "checksums.sha256"):
        sidecars.append(zip_path.parent / name)
    seen_files = set()
    for sidecar in sidecars:
        try:
            key = str(sidecar.resolve())
        except OSError:
            key = str(sidecar)
        if key in seen_files or not sidecar.is_file():
            continue
        seen_files.add(key)
        try:
            content = sidecar.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for line in content.splitlines():
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            parts = s.split(None, 1)
            if len(parts) != 2 or not HEX64_RE.match(parts[0]):
                continue
            fname = parts[1].strip().lstrip("*").strip()
            if Path(fname).name == zip_path.name or Path(fname).name == "elasticsearch-analysis-ik-9.4.2.zip":
                records.append((parts[0].lower(), sidecar.name))
    return records


def verify_digest(dockerfile_text, zip_path, repo_root, report):
    actual = sha256_file(zip_path)
    records = collect_recorded_digests(dockerfile_text, zip_path, repo_root)
    if not records:
        report.error("ZIP %s: no recorded SHA256 found (Dockerfile header comment or checksum sidecar); "
                     "cannot verify archive integrity against a repository record" % zip_path)
        return actual
    unique = sorted(set(d for d, _ in records))
    if len(unique) > 1:
        detail = "; ".join("%s (%s)" % (d, src) for d, src in records)
        report.error("ZIP %s: conflicting recorded SHA256 values: %s" % (zip_path, detail))
        return actual
    recorded = unique[0]
    if recorded != actual:
        srcs = ", ".join(sorted(set(src for _, src in records)))
        report.error("ZIP %s: SHA256 mismatch: actual %s != recorded %s (%s)"
                     % (zip_path, actual, recorded, srcs))
    else:
        report.ok("ZIP SHA256 matches repository record: %s" % actual)
    return actual


# --------------------------------------------------------------------------
# Compose / deploy matrix / trigger paths / workflow
# --------------------------------------------------------------------------
def check_compose(repo_root, canonical_dockerfile, report):
    compose_path = repo_root / COMPOSE_REL
    if not compose_path.is_file():
        report.error("compose file missing: %s" % COMPOSE_REL)
        return
    items = yaml_lines(compose_path.read_text(encoding="utf-8"))
    build_hits = [i for i, (ind, txt) in enumerate(items) if re.match(r"^build\s*:(?:\s|$)", txt)]
    if not build_hits:
        report.error("%s: no `build:` block found" % COMPOSE_REL)
        return
    if len(build_hits) > 1:
        report.error("%s: multiple `build:` blocks found (%d); ambiguous build target"
                     % (COMPOSE_REL, len(build_hits)))
        return
    bi = build_hits[0]
    base_indent, after_build_text = items[bi]
    inline = re.match(r"^build\s*:\s*(.+)$", after_build_text)
    context_val = None
    dockerfile_val = None
    if inline and inline.group(1).strip():
        context_val = strip_yaml_scalar(inline.group(1))
    else:
        block_end = bi + 1
        while block_end < len(items) and items[block_end][0] > base_indent:
            block_end += 1
        contexts = find_key_value(items, bi + 1, block_end, "context")
        dockerfiles = find_key_value(items, bi + 1, block_end, "dockerfile")
        if len(contexts) > 1:
            report.error("%s: multiple `context:` keys in build block (ambiguous)" % COMPOSE_REL)
            return
        if len(dockerfiles) > 1:
            report.error("%s: multiple `dockerfile:` keys in build block (ambiguous)" % COMPOSE_REL)
            return
        if contexts:
            context_val = contexts[0][1]
        if dockerfiles:
            dockerfile_val = dockerfiles[0][1]
    if context_val is None:
        context_val = "."
    if dockerfile_val is None:
        dockerfile_val = "Dockerfile"
    compose_dir = compose_path.parent
    ctx_dir = (compose_dir / context_val).resolve()
    df_candidate = Path(dockerfile_val)
    if not df_candidate.is_absolute():
        df_candidate = (ctx_dir / df_candidate).resolve()
    else:
        df_candidate = df_candidate.resolve()
    if not df_candidate.is_file():
        report.error("%s: build.dockerfile resolves to missing file %s" % (COMPOSE_REL, df_candidate))
        return
    if df_candidate != canonical_dockerfile.resolve():
        report.error("%s: build target %s (context=%r, dockerfile=%r) does not point to %s"
                     % (COMPOSE_REL, df_candidate, context_val, dockerfile_val, DOCKERFILE_REL))
    else:
        report.ok("compose build points to %s" % DOCKERFILE_REL)
    if ctx_dir != canonical_dockerfile.parent.resolve():
        report.error("%s: build context %s does not match Dockerfile directory %s"
                     % (COMPOSE_REL, ctx_dir, canonical_dockerfile.parent))
    else:
        report.ok("compose build context is %s" % DOCKERFILE_REL.rsplit("/", 1)[0])


def check_deploy(repo_root, canonical_dockerfile, report):
    deploy_path = repo_root / DEPLOY_REL
    if not deploy_path.is_file():
        report.error("deploy workflow missing: %s" % DEPLOY_REL)
        return
    text = deploy_path.read_text(encoding="utf-8")
    items = yaml_lines(text)

    # 1) es-ik matrix entry
    es_ik_hits = []
    pat = re.compile(r"^-\s+name\s*:\s*['\"]?es-ik['\"]?$")
    for i, (ind, txt) in enumerate(items):
        if pat.match(txt):
            es_ik_hits.append((i, ind))
    if len(es_ik_hits) == 0:
        report.error("%s: no build matrix entry with `- name: es-ik` found" % DEPLOY_REL)
    elif len(es_ik_hits) > 1:
        report.error("%s: multiple `- name: es-ik` matrix entries found (%d); ambiguous"
                     % (DEPLOY_REL, len(es_ik_hits)))
    else:
        idx, base_indent = es_ik_hits[0]
        end = idx + 1
        while end < len(items) and items[end][0] > base_indent:
            end += 1
        contexts = find_key_value(items, idx + 1, end, "context")
        dockerfiles = find_key_value(items, idx + 1, end, "dockerfile")
        if len(contexts) != 1:
            report.error("%s: es-ik matrix entry must have exactly one `context:` (found %d)"
                         % (DEPLOY_REL, len(contexts)))
        if len(dockerfiles) != 1:
            report.error("%s: es-ik matrix entry must have exactly one `dockerfile:` (found %d)"
                         % (DEPLOY_REL, len(dockerfiles)))
        if len(contexts) == 1 and len(dockerfiles) == 1:
            context_val = contexts[0][1]
            dockerfile_val = dockerfiles[0][1]
            df_candidate = (repo_root / dockerfile_val).resolve()
            ctx_dir = (repo_root / context_val).resolve()
            if not df_candidate.is_file():
                report.error("%s: es-ik matrix dockerfile %r resolves to missing file %s"
                             % (DEPLOY_REL, dockerfile_val, df_candidate))
            elif df_candidate != canonical_dockerfile.resolve():
                report.error("%s: es-ik matrix dockerfile %r does not point to %s"
                             % (DEPLOY_REL, dockerfile_val, DOCKERFILE_REL))
            else:
                report.ok("deploy matrix es-ik dockerfile points to %s" % DOCKERFILE_REL)
            if ctx_dir != canonical_dockerfile.parent.resolve():
                report.error("%s: es-ik matrix context %r does not match Dockerfile directory %s"
                             % (DEPLOY_REL, context_val, canonical_dockerfile.parent))
            else:
                report.ok("deploy matrix es-ik context is %s" % context_val)

    # 2) push trigger paths on main
    paths = trigger_paths(text, "push", report, DEPLOY_REL)
    if paths is not None:
        for required in (DOCKERFILE_REL, ZIP_REL):
            if required not in paths:
                report.error("%s: on.push.paths is missing %r; changes to it will not trigger deploy build"
                             % (DEPLOY_REL, required))
        if DOCKERFILE_REL in paths and ZIP_REL in paths:
            report.ok("deploy push trigger paths include Dockerfile and IK ZIP")


def check_self_workflow(repo_root, report):
    wf_path = repo_root / WORKFLOW_REL
    if not wf_path.is_file():
        report.error("PR check workflow missing: %s" % WORKFLOW_REL)
        return
    text = wf_path.read_text(encoding="utf-8")
    if "secrets." in text or "secrets[" in text:
        report.error("%s: workflow references repository secrets; this check must require zero secrets" % WORKFLOW_REL)
    if "pull_request" not in text:
        report.error("%s: workflow is not triggered by pull_request" % WORKFLOW_REL)
    if not re.search(r"runs-on\s*:\s*ubuntu-latest", text):
        report.error("%s: workflow must run on ubuntu-latest" % WORKFLOW_REL)
    if SCRIPT_REL not in text:
        report.error("%s: workflow does not invoke %s" % (WORKFLOW_REL, SCRIPT_REL))
    paths = trigger_paths(text, "pull_request", report, WORKFLOW_REL)
    if paths is not None:
        required_paths = [DOCKERFILE_REL, ZIP_REL, COMPOSE_REL, SCRIPT_REL, DEPLOY_REL, WORKFLOW_REL,
                          ROOT_POM_REL, RAG_POM_REL]
        for required in required_paths:
            if required not in paths:
                report.error("%s: pull_request.paths is missing %r; relevant PR changes would skip this check"
                             % (WORKFLOW_REL, required))
        if all(p in paths for p in required_paths):
            report.ok("PR check workflow triggers on relevant files and itself")


# --------------------------------------------------------------------------
# Java client compatibility note (non-blocking; recorded in output)
# --------------------------------------------------------------------------
def report_client_compatibility(repo_root, report):
    root_pom = repo_root / ROOT_POM_REL
    rag_pom = repo_root / RAG_POM_REL
    bom_version = None
    if root_pom.is_file():
        m = re.search(r"<spring-boot\.version>\s*([^<\s]+)\s*</spring-boot\.version>",
                      root_pom.read_text(encoding="utf-8"))
        if m:
            bom_version = m.group(1)
    if not rag_pom.is_file():
        report.error("rag/pom.xml missing; cannot verify Java ES client declaration")
        return
    rag_text = rag_pom.read_text(encoding="utf-8")
    if "co.elastic.clients" not in rag_text or "elasticsearch-java" not in rag_text:
        report.error("%s: co.elastic.clients:elasticsearch-java dependency declaration not found" % RAG_POM_REL)
    else:
        report.ok("Java client %s declares co.elastic.clients:elasticsearch-java" % RAG_POM_REL)
        if re.search(r"<artifactId>\s*elasticsearch-java\s*</artifactId>\s*<version>", rag_text):
            report.info("Java client elasticsearch-java has an explicit <version> in rag/pom.xml; "
                        "re-check compatibility when upgrading")
        else:
            report.info("Java client elasticsearch-java is BOM-managed (no explicit version in rag/pom.xml)")
    if bom_version:
        report.info("Spring Boot BOM spring-boot.version=%s (root pom.xml); resolve actual client version via "
                    "`./mvnw -B -o -pl rag dependency:list -DincludeGroupIds=co.elastic.clients "
                    "-DincludeArtifactIds=elasticsearch-java`" % bom_version)
    else:
        report.info("spring-boot.version not found in root pom.xml; resolve client version via Maven")
    report.info("Compatibility policy: elasticsearch-java 9.x client is compatible with ES 9.x servers across "
                "minor/patch releases (no exact version lock required); server image <-> IK plugin "
                "elasticsearch.version MUST match exactly.")
    report.info("Dependabot reminder: keep docker ecosystem updates for /resources/docker enabled; an ES image "
                "bump PR must also update the IK ZIP and its recorded SHA256 to the same version.")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check ES server image / IK plugin version consistency offline.")
    default_root = Path(__file__).resolve().parents[2]
    parser.add_argument("--repo-root", default=str(default_root),
                        help="repository root to check (default: derived from script location)")
    args = parser.parse_args(argv)
    repo_root = Path(args.repo_root).resolve()
    report = Report()
    print("repo-root: %s" % repo_root)

    dockerfile_path = repo_root / DOCKERFILE_REL
    if not dockerfile_path.is_file():
        report.error("Dockerfile missing: %s" % DOCKERFILE_REL)
        print("RESULT: FAIL (%d error(s))" % len(report.errors))
        return 1
    dockerfile_text = dockerfile_path.read_text(encoding="utf-8")

    parsed = parse_dockerfile(dockerfile_text, report)
    server_version = None
    if parsed is not None:
        server_version = parsed["version"]
        if parsed["image"] is not None and server_version is not None:
            report.ok("Dockerfile FROM base image: %s (server version %s)" % (parsed["image"], server_version))
        copy = parsed["copy"]
        if copy is not None:
            build_context = dockerfile_path.parent.resolve()
            zip_path = (build_context / copy["src"]).resolve()
            if not zip_path.is_file():
                report.error("Dockerfile COPY source %r resolves to missing file %s"
                             % (copy["src"], zip_path))
            else:
                report.ok("Dockerfile COPY installs ZIP %s -> %s" % (copy["src"], copy["dest"]))
                props = read_plugin_descriptor(zip_path, report)
                verify_digest(dockerfile_text, zip_path, repo_root, report)
                if props is not None:
                    report.ok("ZIP descriptor: name=%s version=%s elasticsearch.version=%s"
                              % (props["name"], props.get("version", "<absent>"), props["elasticsearch.version"]))
                    if server_version is not None:
                        if props["elasticsearch.version"] != server_version:
                            report.error("version mismatch: ES server base image is %s but installed plugin %s "
                                         "targets elasticsearch.version=%s (plugin refuses to load; build exits 70)"
                                         % (server_version, props["name"], props["elasticsearch.version"]))
                        else:
                            report.ok("ES server version %s matches IK plugin elasticsearch.version %s"
                                      % (server_version, props["elasticsearch.version"]))

    canonical_dockerfile = repo_root / DOCKERFILE_REL
    check_compose(repo_root, canonical_dockerfile, report)
    check_deploy(repo_root, canonical_dockerfile, report)
    check_self_workflow(repo_root, report)
    report_client_compatibility(repo_root, report)

    print("summary: ok=%d info=%d error=%d" % (len(report.oks), len(report.infos), len(report.errors)))
    if report.errors:
        print("RESULT: FAIL (%d error(s))" % len(report.errors))
        return 1
    print("RESULT: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
