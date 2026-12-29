#!/usr/bin/env python3
"""Check the public read-only contract and fingerprint the served frontend."""

import argparse
import hashlib
import json
import re
import subprocess
import tempfile
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit


class ProbeError(RuntimeError):
    pass


class Modules(HTMLParser):
    def __init__(self):
        super().__init__()
        self.paths = set()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "script" and attrs.get("type") == "module" and attrs.get("src"):
            src = attrs["src"]
            if re.fullmatch(r"/assets/[A-Za-z0-9_.-]+\.(?:m?js)", src):
                self.paths.add(src)
            else:
                raise ProbeError("cross-origin-or-invalid-module")


def probe(site, news, nonce, origin=None, ca_file=None, deadline=None):
    url = urlsplit(site)
    if (url.scheme != "https" or not url.hostname or url.username or url.password
            or url.path or url.query or url.fragment):
        raise ProbeError("invalid-probe-site")
    if not re.fullmatch(r"[A-Za-z0-9-]{1,96}", nonce):
        raise ProbeError("invalid-probe-nonce")

    deadline = min(deadline or float("inf"), time.monotonic() + 100)

    def get(path, media, label, limit=512 * 1024, timeout=15):
        remaining = min(timeout, deadline - time.monotonic())
        if remaining <= 0:
            raise ProbeError("probe-budget-exhausted")
        separator = "&" if "?" in path else "?"
        with tempfile.TemporaryDirectory() as tmp:
            body = Path(tmp) / "body"
            args = ["curl", "-q", "--silent", "--compressed", "--noproxy", "*", "--proto", "=https",
                    "--connect-timeout", "8", "--max-time", str(remaining), "--max-filesize", str(limit),
                    "--header", "Cache-Control: no-cache", "--output", str(body),
                    "--write-out", "%{http_code}|%{content_type}", site + path + separator + "release=" + nonce]
            if origin:
                args.extend(["--resolve", f"{url.hostname}:{url.port or 443}:{origin}"])
            if ca_file:
                args.extend(["--cacert", str(ca_file)])
            try:
                result = subprocess.run(args, capture_output=True, text=True, timeout=min(remaining + 1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired as exc:
                raise ProbeError(label + ":timeout") from exc
            status, _, content_type = result.stdout.partition("|")
            if result.returncode:
                kind = {5: "dns", 6: "dns", 7: "connection", 18: "partial-transfer", 28: "timeout",
                        35: "tls", 51: "tls", 56: "transfer", 60: "certificate", 63: "size-limit"}
                raise ProbeError(label + ":" + kind.get(result.returncode, "transport"))
            if status != "200":
                raise ProbeError(label + ":http-" + (status if re.fullmatch(r"[0-9]{3}", status) else "invalid"))
            if content_type.split(";")[0].lower() not in media:
                raise ProbeError(label + ":content-type")
            data = body.read_bytes()
            if not data or len(data) > limit:
                raise ProbeError(label)
            return data

    home = get("/", {"text/html"}, "home-or-tls")
    modules = Modules()
    try:
        modules.feed(home.decode("utf-8"))
    except UnicodeError as exc:
        raise ProbeError("invalid-home-html") from exc
    if not 1 <= len(modules.paths) <= 4:
        raise ProbeError("missing-or-excessive-vite-modules")
    assets = {}
    for path in sorted(modules.paths):
        data = get(path, {"application/javascript", "text/javascript", "application/ecmascript"},
                   "vite-module-missing", 8 * 1024 * 1024, timeout=50)
        assets[path] = hashlib.sha256(data).hexdigest()

    def api(path, label):
        data = get("/api/ragent" + path, {"application/json"}, label)
        try:
            envelope = json.loads(data)
        except (UnicodeError, ValueError) as exc:
            raise ProbeError(label) from exc
        if not isinstance(envelope, dict):
            raise ProbeError(label)
        return envelope

    identity = api("/user/me", "anonymous-identity")
    if (identity.get("code") != "A000001" or identity.get("message") != "未登录或登录已过期"
            or identity.get("data") is not None):
        raise ProbeError("anonymous-identity")
    if news:
        feed = api("/public/news/list?page=1&size=1", "news-list")
        payload = feed.get("data")
        if (feed.get("code") != "0" or not isinstance(payload, dict)
                or not isinstance(payload.get("records"), list)):
            raise ProbeError("news-list")
    fingerprint = {"home": hashlib.sha256(home).hexdigest(), "modules": assets}
    return hashlib.sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", default="https://polyuguide.com")
    parser.add_argument("--nonce", required=True)
    parser.add_argument("--news", action="store_true")
    parser.add_argument("--expected")
    args = parser.parse_args()
    try:
        fingerprint = probe(args.site, args.news, args.nonce)
    except (ProbeError, OSError, subprocess.TimeoutExpired) as exc:
        parser.exit(1, f"read-only probe failed: {exc if isinstance(exc, ProbeError) else 'unavailable'}\n")
    if args.expected and args.expected != fingerprint:
        parser.exit(1, "public frontend fingerprint differs from release origin\n")
    print(fingerprint)


if __name__ == "__main__":
    main()
