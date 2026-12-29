#!/usr/bin/env bash
set -euo pipefail
umask 077
: "${1:?release run ID}"
[[ "$1" =~ ^[1-9][0-9]{0,18}-[1-9][0-9]{0,5}$ ]]
(( EUID != 0 ))
run_id=$1

root=/opt/polyu
inbox="$root/.release-inbox/$run_id"
state="$root/release-state"
program="$root/.release-controller"
units="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
export XDG_RUNTIME_DIR="/run/user/$EUID"

systemctl --user show-environment >/dev/null
for unit in polyu-release.service polyu-release.timer; do
    if systemctl is-enabled --quiet "$unit" || systemctl is-active --quiet "$unit"; then
        echo 'An existing system release unit conflicts with the deployment user timer.' >&2
        exit 1
    fi
done
/usr/bin/python3 -B -c 'import sys; sys.exit(sys.version_info < (3, 9))'
systemd_version=$(systemctl --version | awk 'NR == 1 {print $2}')
[[ "$systemd_version" =~ ^[0-9]+$ && "$systemd_version" -ge 240 ]]
compose_version=$(docker compose version --short)
[[ -n "$compose_version" ]]
original_linger=$(loginctl show-user "$EUID" --property=Linger --value)
[[ "$original_linger" = yes || "$original_linger" = no ]]
if [[ "$original_linger" = no ]]; then
    units_enabled=$(systemctl --user list-unit-files --state=enabled,enabled-runtime --no-legend --no-pager)
    if [[ -n $(awk '$1 != "polyu-release.timer" && NF {print $1}' <<<"$units_enabled") ]]; then
        echo 'Enabling linger would extend unrelated user units.' >&2
        exit 1
    fi
fi
for unit in polyu-release.service polyu-release.timer; do
    if ! existing=$(systemctl --user show "$unit" --property=FragmentPath --value); then
        files=$(systemctl --user list-unit-files "$unit" --no-legend --no-pager)
        [[ -z "$files" ]] || exit 1
        existing=
    fi
    if [[ -n "$existing" && "$existing" != "$units/$unit" ]]; then
        echo 'An existing user release unit is outside the managed path.' >&2
        exit 1
    fi
    [[ ! -L "$units/$unit" ]]
done

scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
printf 'services:\n  compat:\n    image: scratch\n' > "$scratch/base.yaml"
printf 'services:\n  compat:\n    image: compat-probe\n' > "$scratch/override.yaml"
printf 'include:\n  - path: [base.yaml, override.yaml]\n' > "$scratch/top.yaml"
[[ $(docker compose -f "$scratch/top.yaml" config --images) = compat-probe ]]
docker compose --project-name polyu-prod --project-directory "$root" --env-file "$root/polyu-prod.env" \
    -f "$root/polyu-prod.compose.yaml" config --format json >/dev/null

[[ ! -L "$state" && ! -L "$program" && ! -L "$units" ]]
install -d -m 0700 "$state" "$state/bundles" "$state/results" "$program"
mkdir -p -m 0700 "$units"
exec 9<>"$state/lock"
flock -n 9
/usr/bin/python3 - "$state" <<'PY'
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
installed=0
linger_changed=0
units_changed=0
was_enabled=0
was_active=0
systemctl --user is-enabled --quiet polyu-release.timer && was_enabled=1
systemctl --user is-active --quiet polyu-release.timer && was_active=1
original_current=$(readlink "$program/current" || true)
if [[ -n "$original_current" ]]; then
    [[ ${original_current%/*} = "$program" && ${original_current##*/} =~ ^[0-9a-f]{64}$ ]]
else
    [[ ! -e "$program/current" ]]
fi
for unit in polyu-release.service polyu-release.timer; do
    if [[ -f "$units/$unit" ]]; then cp -- "$units/$unit" "$scratch/$unit"; fi
done
receipt="$state/install-$run_id"
printf 'linger_before=%s\nsystemd=%s\ncompose=%s\n' "$original_linger" "$systemd_version" "$compose_version" > "$receipt"
/usr/bin/python3 --version >> "$receipt"
restore() {
    local systemd_restored=1 unit
    if (( installed == 0 )); then
        if (( units_changed == 1 )); then
            systemctl --user disable --now polyu-release.timer >/dev/null 2>&1 || systemd_restored=0
            if [[ -n "$original_current" ]]; then
                ln -sfn -- "$original_current" "$program/current" || systemd_restored=0
            else
                rm -f -- "$program/current" || systemd_restored=0
            fi
            for unit in polyu-release.service polyu-release.timer; do
                if [[ -f "$scratch/$unit" ]]; then
                    mv -f -- "$scratch/$unit" "$units/$unit" || systemd_restored=0
                else
                    rm -f -- "$units/$unit" || systemd_restored=0
                fi
            done
            systemctl --user daemon-reload || systemd_restored=0
            if (( was_enabled == 1 )); then systemctl --user enable polyu-release.timer || systemd_restored=0; fi
            if (( was_active == 1 )); then systemctl --user start polyu-release.timer || systemd_restored=0; fi
        fi
        if (( linger_changed == 1 )); then
            /usr/bin/loginctl --no-ask-password disable-linger "$EUID" >/dev/null 2>&1 || systemd_restored=0
            [[ $(loginctl show-user "$EUID" --property=Linger --value) = no ]] || systemd_restored=0
        fi
        printf 'failure_restored=%s\n' "$systemd_restored" >> "$receipt"
        if (( systemd_restored == 0 )); then echo 'Deployment user timer restoration requires inspection.' >&2; fi
    fi
    rm -rf -- "$stage" "$scratch"
    rm -f -- "$program/.next-$run_id" "$units/.polyu-release.service-$run_id" "$units/.polyu-release.timer-$run_id"
}
trap restore EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

install -m 0644 "$inbox/release.py" "$inbox/probe.py" "$inbox/install.sh" "$stage/"
version=$(/usr/bin/python3 -B "$stage/release.py" version)
[[ "$version" =~ ^[0-9a-f]{64}$ ]]
version_dir="$program/$version"
if [[ ! -d "$version_dir" ]]; then mv -T "$stage" "$version_dir"; fi
ln -s "$version_dir" "$program/.next-$run_id"
cat > "$units/.polyu-release.service-$run_id" <<EOF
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
cat > "$units/.polyu-release.timer-$run_id" <<'EOF'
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
if [[ "$original_linger" = no ]]; then
    /usr/bin/loginctl --no-ask-password enable-linger "$EUID"
    linger_changed=1
    [[ $(loginctl show-user "$EUID" --property=Linger --value) = yes ]]
fi
units_changed=1
mv -Tf "$program/.next-$run_id" "$program/current"
for unit in polyu-release.service polyu-release.timer; do
    mv -f -- "$units/.$unit-$1" "$units/$unit"
done
systemctl --user daemon-reload
systemctl --user enable polyu-release.timer
systemctl --user restart polyu-release.timer
systemctl --user is-active --quiet polyu-release.timer
installed=1
printf 'installed=yes\nlinger_after=yes\n' >> "$receipt"
flock -u 9
printf 'Guarded deployment worker installed.\n'
