"""Offline checks for contributor documentation. Run from the repository root."""

import html
import json
import os
import posixpath
import re
import subprocess
import unicodedata
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote

GUIDES = (
    "README.md", "README.zh-CN.md", "CONTRIBUTING.md", "frontend/TESTING.md",
    "docs/examples/pdf-ingestion-example.md", "docs/releases/README.md", "deploy/README.md",
)
PACKAGE = "frontend/package.json"
COMPOSE = "deploy/polyu-prod.compose.yaml"
FLAG = re.compile(r"\b[A-Z][A-Z0-9_]*_ENABLED\b")
COMPOSE_FLAG = re.compile(r"^[ ]+([A-Z][A-Z0-9_]*_ENABLED):", re.M)
COMMAND = re.compile(r"\bnpm\s+(?:run\s+([\w:-]+)|(test)\b)")
LINK = re.compile(
    r'(?:\]\(\s*|^ {0,3}\[[^\]]+\]:\s*)(?:<([^>]+)>|((?:[^\s()]|\([^()]*\))+))'
    r'|<(?:a|img)\s+[^>]*?\b(?:href|src)=["\']([^"\']+)["\']', re.I,
)


def prose(text):
    fence = ""
    for number, line in enumerate(text.splitlines(), 1):
        if fence:
            if re.fullmatch(r" {0,3}" + fence[0] + "{" + str(len(fence)) + r",}\s*", line):
                fence = ""
        elif match := re.match(r" {0,3}(`{3,}|~{3,})", line):
            fence = match[1]
        else:
            yield number, line


def anchors(text):
    ids = set()
    for _, line in prose(text):
        ids.update(re.findall(r'<[^>]+\b(?:id|name)=["\']([^"\']+)["\']', line))
        heading = re.match(r" {0,3}#{1,6}\s+(.+)", line)
        if not heading:
            continue
        title = re.sub(r"\s+#+\s*$", "", heading[1].strip())
        title = re.sub(r"\[([^\]]*)\]\([^)]*\)|<[^>]+>", r"\1", title)
        title = html.unescape(title).lower()
        slug = "".join(c for c in title if c in " _-" or unicodedata.category(c)[0] in "LMN").replace(" ", "-")
        candidate, i = slug, 0
        while candidate in ids:
            i += 1
            candidate = f"{slug}-{i}"
        ids.add(candidate)
    return ids


def tracked_files(root):
    data = subprocess.check_output(["git", "ls-files", "-z"], cwd=root, timeout=20)
    return {os.fsdecode(name) for name in data.split(b"\0") if name}


def review(root, files=None, *, documents=None, allowed_links=(), excluded=()):
    root = root.resolve()
    findings, unavailable = [], []
    docs = documents if documents is not None else GUIDES
    if files is not None:
        docs = list(docs) + sorted(
            name for name in files if name.endswith(".md") and name not in docs
            and not name.startswith(("resources/initializer/", "resources/docs/"))
            and "/fixtures/" not in name
        )
        targets = files | {str(p) for name in files for p in Path(name).parents}

    def safe(name):
        if files is not None and name not in targets:
            return False
        path = root / name
        if not path.is_relative_to(root) or ".." in path.parts:
            return False
        if any(part in excluded for part in path.relative_to(root).parts):
            return False
        if any(p.is_symlink() for p in reversed(path.parents) if p.is_relative_to(root)):
            return False
        if path.is_symlink():
            return name in allowed_links and path.exists()
        return path.exists()

    def read(name):
        if not safe(name) or name in allowed_links:
            raise OSError
        return (root / name).read_text(encoding="utf-8")

    @lru_cache(maxsize=None)
    def headings(name):
        return anchors(read(name))

    def problem(source, href):
        if re.match(r"^(?:[a-zA-Z][\w+.-]*:|//)", href):
            return None
        path, _, anchor = html.unescape(href).partition("#")
        path = unquote(path.split("?", 1)[0])
        base = "" if path.startswith("/") else posixpath.dirname(source)
        name = posixpath.normpath(posixpath.join(base, path.lstrip("/"))) if path else source
        if "\0" in name or not safe(name):
            return "link"
        if anchor and name.lower().endswith(".md"):
            try:
                if unquote(anchor) not in headings(name):
                    return "anchor"
            except (OSError, UnicodeError):
                return "link"
        return None

    scripts = flags = None
    if documents is None:
        try:
            scripts = json.loads(read(PACKAGE))["scripts"]
            if not isinstance(scripts, dict):
                raise ValueError
        except (OSError, ValueError, KeyError, TypeError):
            unavailable.append(PACKAGE)
            scripts = None
        try:
            flags = set(COMPOSE_FLAG.findall(read(COMPOSE)))
        except (OSError, UnicodeError):
            unavailable.append(COMPOSE)

    for name in docs:
        try:
            text = read(name)
            if documents is None and name in GUIDES:
                for line, raw in enumerate(text.splitlines(), 1):
                    if scripts is not None and any((run or test) not in scripts for run, test in COMMAND.findall(raw)):
                        findings.append(f"{name}:{line} npm")
                    if flags is not None and set(FLAG.findall(raw)) - flags:
                        findings.append(f"{name}:{line} flag")
            for line, raw in prose(text):
                for match in LINK.finditer(re.sub(r"(`+).*?\1", "", raw)):
                    issue = problem(name, next(group for group in match.groups() if group))
                    if issue:
                        findings.append(f"{name}:{line} {issue}")
        except (OSError, UnicodeError):
            unavailable.append(name)
    return {"findings": findings, "unavailable": unavailable}


if __name__ == "__main__":
    repo = Path.cwd()
    result = review(repo, tracked_files(repo))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(int(any(result.values())))
