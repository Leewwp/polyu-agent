#!/usr/bin/env bash
set -Eeuo pipefail
export LC_ALL=C
install_stage=invocation
trap 'printf "PolyUGuide monitor install failed at %s.\n" "$install_stage" >&2' ERR
stop() {
    printf 'PolyUGuide monitor install failed at %s. %s\n' "$install_stage" "$1" >&2
    exit 1
}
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
mode=${2:-watchdog}
[[ "$mode" = watchdog || "$mode" = observer ]] || stop 'Unknown installation mode.'

release_unit_files() {
    systemctl "$1" list-unit-files --no-legend --no-pager 2>/dev/null |
        awk '$1 == "polyu-release.service" || $1 == "polyu-release.timer"'
}

if [[ "$mode" = observer ]]; then
    install_stage=observer-preflight
    /usr/bin/python3 -B -c 'import sys; sys.exit(sys.version_info < (3, 9))'
    for manager in --system --user; do
        loaded=$(systemctl "$manager" list-units --all --plain --no-legend --no-pager 2>/dev/null |
            awk '($1 == "polyu-release.service" || $1 == "polyu-release.timer") && $2 != "not-found"') ||
            stop 'The existing release units could not be inspected.'
        files=$(release_unit_files "$manager") || stop 'The registered release units could not be inspected.'
        [[ -z "$loaded" && -z "$files" ]] || stop 'An independent release unit is already registered.'
    done
    [[ ! -L "$state" && ! -L "$program" ]] || stop 'The observer path is not private.'
    install -d -m 0700 "$state" "$state/bundles" "$state/results" "$program"
    exec 9<>"$state/lock"
    flock -n 9
    install_stage=observer-state
    /usr/bin/python3 -B - "$state" <<'PY'
import json, os, secrets, sys
from pathlib import Path

state = Path(sys.argv[1])
for name in ("scheduler.json", "control.json", "config.key"):
    if (state / name).is_symlink():
        sys.exit("An observer state path is not private.")
scheduler = state / "scheduler.json"
if scheduler.exists() and json.loads(scheduler.read_text()).get("mode") != "observer":
    sys.exit("The independent watchdog requires separate migration.")
control = state / "control.json"
if control.exists():
    tx = json.loads(control.read_text()).get("tx")
    if tx and tx["phase"] not in ("aborted", "frozen", "recovered", "verified"):
        sys.exit("A release transaction is active.")
key = state / "config.key"
if not key.exists():
    with key.open("xb") as handle:
        handle.write(secrets.token_bytes(32))
        handle.flush()
        os.fsync(handle.fileno())
PY
    install_stage=observer-install
    observer_stage=$(mktemp -d "$program/.observer.XXXXXXXX")
    trap 'rm -rf -- "$observer_stage"; rm -f -- "$program/.next-$run_id" "$state/.scheduler-$run_id"' EXIT
    install -m 0644 "$inbox/release.py" "$inbox/probe.py" "$inbox/install.sh" "$observer_stage/"
    version=$(/usr/bin/python3 -B "$observer_stage/release.py" version)
    [[ "$version" =~ ^[0-9a-f]{64}$ ]]
    [[ ! -L "$program/$version" ]]
    if [[ ! -d "$program/$version" ]]; then mv -T "$observer_stage" "$program/$version"; fi
    if [[ -e "$program/current" || -L "$program/current" ]]; then
        existing=$(readlink "$program/current")
        [[ ${existing%/*} = "$program" && ${existing##*/} =~ ^[0-9a-f]{64}$ ]] ||
            stop 'The existing controller is outside the managed path.'
    fi
    ln -s "$program/$version" "$program/.next-$run_id"
    printf '{"mode":"observer","controller":"%s"}\n' "$version" > "$state/.scheduler-$run_id"
    mv -Tf -- "$state/.scheduler-$run_id" "$state/scheduler.json"
    mv -Tf -- "$program/.next-$run_id" "$program/current"
    printf 'Guarded deployment observer installed.\n'
    exit 0
fi

install_stage=user-systemd
systemctl --user show-environment >/dev/null 2>&1
install_stage=system-unit-conflict
for unit in polyu-release.service polyu-release.timer; do
    if systemctl is-enabled --quiet "$unit" || systemctl is-active --quiet "$unit"; then
        stop 'An existing system release unit conflicts with the deployment user timer.'
    fi
done
install_stage=python-compatibility
/usr/bin/python3 -B -c 'import sys; sys.exit(sys.version_info < (3, 9))'
install_stage=systemd-compatibility
systemd_version=$(systemctl --version | awk 'NR == 1 {print $2}')
[[ "$systemd_version" =~ ^[0-9]+$ && "$systemd_version" -ge 240 ]] || stop 'The user manager needs systemd 240 or newer.'
install_stage=compose-version
compose_version=$(docker compose version --short)
[[ -n "$compose_version" ]]
install_stage=linger-state
original_linger=$(loginctl show-user "$EUID" --property=Linger --value)
[[ "$original_linger" = yes || "$original_linger" = no ]] || stop 'The original linger state is unavailable.'
vendor_bus() {
    local unit=$1 fragment dropins path
    local -a dropin_paths
    fragment=$(systemctl --user show "$unit" --property=FragmentPath --value) || return 1
    [[ "$fragment" =~ ^(/usr)?/lib/systemd/user/(dbus\.socket|dbus\.service|dbus-broker\.service)$ ]] || return 1
    dropins=$(systemctl --user show "$unit" --property=DropInPaths --value) || return 1
    [[ -n "$dropins" ]] || return 0
    read -r -a dropin_paths <<<"$dropins"
    for path in "${dropin_paths[@]}"; do
        [[ "$path" =~ ^(/usr)?/lib/systemd/user/ ]] || return 1
    done
}
if [[ "$original_linger" = no ]]; then
    install_stage=other-user-units
    units_enabled=$(systemctl --user list-unit-files --state=enabled,enabled-runtime --no-legend --no-pager)
    units_active=$(systemctl --user list-units --state=active,activating --type=service,timer,socket,path --plain --no-legend --no-pager)
    while IFS= read -r unit; do
        case "$unit" in
            dbus.socket|dbus.service|dbus-broker.service)
                vendor_bus "$unit" || stop 'The user bus has a non-vendor definition or override.' ;;
            polyu-release.service|polyu-release.timer) ;;
            *.service)
                if awk -v unit="$unit" '$1 == unit {found=1} END {exit !found}' <<<"$units_enabled" ||
                   [[ $(systemctl --user show "$unit" --property=MainPID --value) != 0 ]]; then
                    stop 'Enabling linger would extend unrelated user units.'
                fi
                ;;
            *) stop 'Enabling linger would extend unrelated user units.' ;;
        esac
    done < <(printf '%s\n%s\n' "$units_enabled" "$units_active" | awk 'NF {print $1}' | sort -u)
fi
unit_stamp="$state/systemd-units.json"
unit_hashes() {
    /usr/bin/python3 - "$units" "$unit_stamp" "$1" <<'PY'
import hashlib, json, sys, tempfile
from pathlib import Path

units, stamp = map(Path, sys.argv[1:3])
hashes = {name: hashlib.sha256((units / name).read_bytes()).hexdigest()
          for name in ("polyu-release.service", "polyu-release.timer")}
if sys.argv[3] == "record":
    with tempfile.NamedTemporaryFile(dir=stamp.parent, mode="w", delete=False) as handle:
        json.dump(hashes, handle)
    Path(handle.name).replace(stamp)
else:
    sys.exit(json.loads(stamp.read_text()) != hashes)
PY
}
verify_user_units() {
    local require_loaded=$1 unit path existing files dropins paths
    paths=$(systemd-analyze --user unit-paths) || return 1
    [[ -n "$paths" ]] || return 1
    for unit in polyu-release.service polyu-release.timer; do
        if ! existing=$(systemctl --user show "$unit" --property=FragmentPath --value 2>/dev/null); then
            files=$(release_unit_files --user) || return 1
            if awk -v unit="$unit" '$1 == unit {present=1} END {exit !present}' <<<"$files"; then return 1; fi
            existing=
        fi
        if [[ -n "$existing" ]]; then
            [[ "$existing" = "$units/$unit" ]] || return 1
            dropins=$(systemctl --user show "$unit" --property=DropInPaths --value) || return 1
            [[ -z "$dropins" ]] || return 1
        elif (( require_loaded == 1 )); then
            return 1
        fi
        [[ ! -L "$units/$unit" ]] || return 1
        while IFS= read -r path; do
            [[ "$path" = /* ]] || return 1
            for suffix in .wants .requires .upholds .d; do
                [[ ! -e "$path/$unit$suffix" && ! -L "$path/$unit$suffix" ]] || return 1
            done
        done <<<"$paths"
    done
}
install_stage=user-unit-conflict
verify_user_units 0 || stop 'A release unit, dependency, or override is outside the managed contract.'
if [[ -e "$units/polyu-release.service" || -e "$units/polyu-release.timer" ]]; then
    [[ -f "$unit_stamp" && ! -L "$unit_stamp" ]] && unit_hashes check >/dev/null 2>&1 ||
        stop 'Existing user release units lack a matching ownership record.'
fi

install_stage=compose-include
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
printf 'services:\n  compat:\n    image: scratch\n' > "$scratch/base.yaml"
printf 'services:\n  compat:\n    image: compat-probe\n' > "$scratch/override.yaml"
printf 'include:\n  - path: [base.yaml, override.yaml]\n' > "$scratch/top.yaml"
[[ $(docker compose -f "$scratch/top.yaml" config --images 2>/dev/null) = compat-probe ]]
install_stage=production-compose-config
docker compose --project-name polyu-prod --project-directory "$root" --env-file "$root/polyu-prod.env" \
    -f "$root/polyu-prod.compose.yaml" config --format json >/dev/null 2>&1

install_stage=release-state
[[ ! -L "$state" && ! -L "$program" && ! -L "$units" ]] || stop 'A managed directory is a symbolic link.'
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
    [[ ${original_current%/*} = "$program" && ${original_current##*/} =~ ^[0-9a-f]{64}$ ]] ||
        stop 'The controller pointer is outside the managed path.'
else
    [[ ! -e "$program/current" ]]
fi
for unit in polyu-release.service polyu-release.timer; do
    if [[ -f "$units/$unit" ]]; then cp -- "$units/$unit" "$scratch/$unit"; fi
done
if [[ -f "$unit_stamp" ]]; then cp -- "$unit_stamp" "$scratch/unit-stamp"; fi
if [[ -f "$state/scheduler.json" ]]; then cp -- "$state/scheduler.json" "$scratch/scheduler"; fi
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
            if [[ -f "$scratch/unit-stamp" ]]; then
                mv -f -- "$scratch/unit-stamp" "$unit_stamp" || systemd_restored=0
            else
                rm -f -- "$unit_stamp" || systemd_restored=0
            fi
            if [[ -f "$scratch/scheduler" ]]; then
                mv -f -- "$scratch/scheduler" "$state/scheduler.json" || systemd_restored=0
            else
                rm -f -- "$state/scheduler.json" || systemd_restored=0
            fi
            systemctl --user daemon-reload || systemd_restored=0
            if (( was_enabled == 1 )); then systemctl --user enable polyu-release.timer || systemd_restored=0; fi
            if (( was_active == 1 )); then systemctl --user start polyu-release.timer || systemd_restored=0; fi
        fi
        if (( linger_changed == 1 )); then
            /usr/bin/loginctl --no-ask-password disable-linger "$EUID" >/dev/null 2>&1 || systemd_restored=0
            [[ $(loginctl show-user "$EUID" --property=Linger --value) = no ]] || systemd_restored=0
        fi
        printf 'failed_stage=%s\nfailure_restored=%s\n' "$install_stage" "$systemd_restored" >> "$receipt"
        if (( systemd_restored == 0 )); then echo 'Deployment user timer restoration requires inspection.' >&2; fi
    fi
    rm -rf -- "$stage" "$scratch"
    rm -f -- "$program/.next-$run_id" "$units/.polyu-release.service-$run_id" "$units/.polyu-release.timer-$run_id" "$state/.scheduler-$run_id"
}
trap restore EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

install_stage=controller-install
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
    install_stage=enable-user-linger
    /usr/bin/loginctl --no-ask-password enable-linger "$EUID" >/dev/null 2>&1
    linger_changed=1
    [[ $(loginctl show-user "$EUID" --property=Linger --value) = yes ]]
fi
install_stage=activate-user-timer
units_changed=1
mv -Tf "$program/.next-$run_id" "$program/current"
for unit in polyu-release.service polyu-release.timer; do
    mv -f -- "$units/.$unit-$1" "$units/$unit"
done
systemctl --user daemon-reload
install_stage=user-unit-reload
verify_user_units 1 || stop 'The reloaded release units have unexpected dependencies or overrides.'
install_stage=activate-user-timer
printf '{"mode":"watchdog","controller":"%s"}\n' "$version" > "$state/.scheduler-$run_id"
mv -Tf -- "$state/.scheduler-$run_id" "$state/scheduler.json"
systemctl --user enable polyu-release.timer
systemctl --user restart polyu-release.timer
systemctl --user is-active --quiet polyu-release.timer
unit_hashes record
installed=1
printf 'installed=yes\nlinger_after=yes\n' >> "$receipt"
flock -u 9
printf 'Guarded deployment worker installed.\n'
