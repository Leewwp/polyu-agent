#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
command -v docker >/dev/null
command -v openssl >/dev/null
python3 -B docker_drill.py
