#!/usr/bin/env bash
set -euo pipefail
umask 077
: "${1:?release run ID}"
[[ "$1" =~ ^[1-9][0-9]{0,18}-[1-9][0-9]{0,5}$ ]]
(( EUID != 0 ))
if [[ $(loginctl show-user "$EUID" --property=Linger --value) != yes ]]; then
    /usr/bin/loginctl --no-ask-password enable-linger "$EUID" || sudo -n /usr/bin/loginctl enable-linger "$EUID"
    [[ $(loginctl show-user "$EUID" --property=Linger --value) == yes ]]
fi
if systemctl is-enabled --quiet polyu-release.timer || systemctl is-active --quiet polyu-release.timer; then
    echo 'Disable the existing system release timer before installing the deployment user timer.' >&2
    exit 1
fi
export XDG_RUNTIME_DIR="/run/user/$EUID"
systemctl --user show-environment >/dev/null
root=/opt/polyu
inbox="$root/.release-inbox/$1"
state="$root/release-state"
program="$root/.release-controller"
units="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
install -d -m 0700 "$state" "$state/bundles" "$state/results" "$program"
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
stage=$(mktemp -d "$program/.stage.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
install -m 0644 "$inbox/release.py" "$inbox/probe.py" "$inbox/install.sh" "$stage/"
version=$(/usr/bin/python3 -B "$stage/release.py" version)
[[ "$version" =~ ^[0-9a-f]{64}$ ]]
version_dir="$program/$version"
if [[ ! -d "$version_dir" ]]; then mv -T "$stage" "$version_dir"; fi
echo "$version"
ln -s "$version_dir" "$program/.next-$1"
mv -Tf "$program/.next-$1" "$program/current"
mkdir -p -- "$units"
cat > "$units/.polyu-release.service-$1" <<EOF
[Unit]
Description=PolyUGuide guarded release worker

[Service]
Type=exec
UMask=0077
WorkingDirectory=$root
ExecStart=/usr/bin/python3 -B $program/current/release.py tick
RuntimeMaxSec=12min
TimeoutStopSec=10s
NoNewPrivileges=yes
EOF
cat > "$units/.polyu-release.timer-$1" <<'EOF'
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
for unit in polyu-release.service polyu-release.timer; do
    mv -f -- "$units/.$unit-$1" "$units/$unit"
done
systemctl --user daemon-reload
flock -u 9
systemctl --user enable polyu-release.timer
systemctl --user restart polyu-release.timer
systemctl --user is-active --quiet polyu-release.timer
