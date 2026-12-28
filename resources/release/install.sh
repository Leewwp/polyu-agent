#!/usr/bin/env bash
set -euo pipefail
umask 077
: "${1:?release run ID}" "${2:?deployment user}"
[[ "$1" =~ ^[1-9][0-9]{0,18}-[1-9][0-9]{0,5}$ && "$2" =~ ^[a-z_][a-z0-9_-]*$ ]]
(( EUID == 0 ))
root=/opt/polyu
inbox="$root/.release-inbox/$1"
state="$root/release-state"
program=/usr/local/lib/polyu-release
user=$2
group=$(id -gn "$user")
install -d -m 0700 -o "$user" -g "$group" "$state" "$state/bundles" "$state/results"
touch "$state/lock"
chown "$user:$group" "$state/lock"
exec 9<>"$state/lock"
flock -n 9
python3 - "$state" <<'PY'
import json, os, secrets, sys
from pathlib import Path

state = Path(sys.argv[1])
control = state / "control.json"
if control.exists():
    tx = json.loads(control.read_text()).get("tx")
    if tx and tx["phase"] not in ("aborted", "frozen", "recovered", "verified"):
        sys.exit("A release is still active")
key = state / "config.key"
if not key.exists():
    with key.open("xb") as f:
        f.write(secrets.token_bytes(32))
        f.flush()
        os.fsync(f.fileno())
PY
chown "$user:$group" "$state/config.key"
install -d -m 0755 "$program"
stage=$(mktemp -d "$program/.stage.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
chmod 0755 "$stage"
install -m 0644 "$inbox/release.py" "$inbox/probe.py" "$inbox/install.sh" "$stage/"
version=$(/usr/bin/python3 -B "$stage/release.py" version)
[[ "$version" =~ ^[0-9a-f]{64}$ ]]
version_dir="$program/$version"
if [[ ! -d "$version_dir" ]]; then mv -T "$stage" "$version_dir"; fi
echo "$version"
ln -s "$version_dir" "$program/.next-$1"
mv -Tf "$program/.next-$1" "$program/current"
cat > /etc/systemd/system/polyu-release.service <<EOF
[Unit]
Description=PolyUGuide guarded release worker
Wants=docker.service
After=docker.service network-online.target

[Service]
Type=exec
User=$user
Group=$group
UMask=0077
WorkingDirectory=$root
ExecStart=/usr/bin/python3 -B $program/current/release.py tick
RuntimeMaxSec=12min
TimeoutStopSec=10s
NoNewPrivileges=yes
EOF
cat > /etc/systemd/system/polyu-release.timer <<'EOF'
[Unit]
Description=Resume PolyUGuide guarded releases and recovery

[Timer]
OnActiveSec=5s
OnUnitInactiveSec=20s
AccuracySec=2s
Unit=polyu-release.service

[Install]
WantedBy=timers.target
EOF
systemctl daemon-reload
flock -u 9
systemctl enable polyu-release.timer
systemctl restart polyu-release.timer
systemctl is-active --quiet polyu-release.timer
