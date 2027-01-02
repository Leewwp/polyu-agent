#!/usr/bin/env bash
set -euo pipefail
umask 077

root=/opt/polyu
run="$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"
[[ "$run" =~ ^[1-9][0-9]{0,18}-[1-9][0-9]{0,5}$ ]]
[[ "$GITHUB_REF" == refs/heads/main && "$GITHUB_SHA" =~ ^[0-9a-f]{40}$ ]]
owner=$(printf '%s' "$GITHUB_REPOSITORY_OWNER" | LC_ALL=C tr '[:upper:]' '[:lower:]')
inbox="$root/.release-inbox/$run"
program='/usr/bin/python3 -B /opt/polyu/.release-controller/current/release.py'
timer='export XDG_RUNTIME_DIR=/run/user/$(id -u); systemctl --user is-enabled --quiet polyu-release.timer && systemctl --user is-active --quiet polyu-release.timer'
local_tmp=$(mktemp -d)
trap 'rm -rf -- "$local_tmp"' EXIT
source resources/release/ssh_transport.sh
pin_production_host "$local_tmp" || { echo 'The trusted production SSH host settings are invalid.' >&2; exit 1; }
opts=(-F "$local_tmp/ssh_config")
remote=production
cleanup() {
    if [[ ${created:-0} == 1 ]]; then
        ssh "${opts[@]}" "$remote" "rm -rf -- $inbox" < /dev/null >/dev/null 2>&1 || true
    fi
    rm -rf -- "$local_tmp"
}
trap cleanup EXIT

connect() {
    ssh "${opts[@]}" "$remote" "$@"
}

upload() {
    connect "umask 077; mkdir -p -- $root/.release-inbox && mkdir -- $inbox"
    created=1
    scp "${opts[@]}" "$@" "$remote:$inbox/"
}

github_main() {
    [[ "$(gh api "repos/$GITHUB_REPOSITORY/git/ref/heads/main" --jq .object.sha)" == "$GITHUB_SHA" ]]
}

validate_build() {
    local build_commit=$1
    [[ "$BUILD_RUN" =~ ^[1-9][0-9]{0,18}$ ]]
    gh api "repos/$GITHUB_REPOSITORY/actions/runs/$BUILD_RUN" > "$local_tmp/build.json"
    jq -e --arg sha "$build_commit" '
      .path == ".github/workflows/deploy.yml" and .head_branch == "main" and .head_sha == $sha and
      .conclusion == "success" and (.event == "push" or .event == "workflow_dispatch")
    ' "$local_tmp/build.json" >/dev/null
    build_attempt=$(jq -er '.run_attempt | select(type == "number" and . >= 1)' "$local_tmp/build.json")
}

jobs_for_attempt() {
    gh api --paginate "repos/$GITHUB_REPOSITORY/actions/runs/$1/attempts/$2/jobs?per_page=100"
}

deployed_legacy() {
    jobs_for_attempt "$BUILD_RUN" "$build_attempt" | jq -es '
      any(.[].jobs[]; (.name == "deploy" or .name == "legacy-deploy") and .conclusion == "success" and
        any(.steps[]; .name == "Pull images and rolling restart" and .conclusion == "success"))
    ' >/dev/null
}

historical_oci() {
    local auth setup_config
    validate_build "$PREVIOUS"
    deployed_legacy
    auth="$local_tmp/history-docker"
    mkdir "$auth"
    setup_config=${DOCKER_CONFIG:-$HOME/.docker}
    if [[ -x "$setup_config/cli-plugins/docker-buildx" ]]; then
        mkdir "$auth/cli-plugins"
        ln -s "$(cd "$setup_config/cli-plugins" && pwd -P)/docker-buildx" "$auth/cli-plugins/docker-buildx"
    fi
    if ! DOCKER_CONFIG="$auth" docker buildx version >/dev/null 2>&1; then
        echo '::error::Buildx is unavailable with the isolated registry credentials.'
        exit 1
    fi
    printf '%s\n' '{"auths":{"ghcr.io":{}}}' > "$auth/config.json"
    printf '%s\n' "$GH_TOKEN" | DOCKER_CONFIG="$auth" docker login ghcr.io -u "$owner" --password-stdin >/dev/null 2>&1
    if ! expected=$(DOCKER_CONFIG="$auth" python3 -B resources/release/history.py "$GITHUB_REPOSITORY" \
            --run "$BUILD_RUN" --attempt "$build_attempt" --sha "$PREVIOUS" --image-identity --verify-registry 2>/dev/null); then
        echo '::error::Historical OCI image evidence could not be independently verified.'
        exit 1
    fi
    if ! jq -e 'type == "object" and length == 4 and all(.[]; type == "object" and
        ((keys | sort) == ["config", "manifest", "ref"]) and
        (.ref | test("^ghcr[.]io/[a-z0-9/-]+@sha256:[a-f0-9]{64}$")) and
        all(.manifest, .config; test("^sha256:[a-f0-9]{64}$")))' <<<"$expected" >/dev/null; then
        echo '::error::Historical OCI image evidence is malformed.'
        exit 1
    fi
}

public_probe() {
    local nonce=$1 expected=$2 news=$3
    [[ "$expected" =~ ^[0-9a-f]{64}$ ]]
    set -- --nonce "$nonce" --expected "$expected"
    if [[ "$news" == true ]]; then set -- "$@" --news; fi
    python3 -B resources/release/probe.py "$@"
}

confirm_incident() {
    local id=$1 delivery=$2 delivery_run=${2%-*} delivery_attempt=${2#*-} job_id
    [[ "$id" =~ ^[1-9][0-9]{0,18}-[1-9][0-9]{0,5}$ && "$delivery" =~ ^[1-9][0-9]{0,18}-[1-9][0-9]{0,5}$ ]] || return 1
    gh api "repos/$GITHUB_REPOSITORY/actions/runs/$delivery_run" | jq -e '
      .head_branch == "main" and
      ((.path == ".github/workflows/deploy.yml" and .event == "workflow_dispatch") or
       (.path == ".github/workflows/production-monitor.yml" and .event == "schedule"))
    ' >/dev/null || return 1
    job_id=$(jobs_for_attempt "$delivery_run" "$delivery_attempt" | jq -ers --arg run "$delivery_run" --argjson attempt "$delivery_attempt" '
      [.[].jobs[] | select(.name == "production")] | select(length == 1) | .[0] |
      select((.id | type) == "number" and (.run_id | type) == "number" and
        (.run_id | tostring) == $run and .run_attempt == $attempt and
        .conclusion == "failure" and
        any(.steps[]; .name == "Emit guarded release incident" and .conclusion == "failure")) | .id
    ') || return 1
    [[ "$job_id" =~ ^[1-9][0-9]{0,18}$ ]] || return 1
    GH_FORCE_TTY= GH_PAGER=cat gh api "repos/$GITHUB_REPOSITORY/actions/jobs/$job_id/logs" \
        --allow-escape-sequences </dev/null 2>/dev/null | python3 -B -c '
from datetime import datetime
import re
import sys

receipt = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{1,9}Z "
    r"PolyUGuide incident receipt ([1-9][0-9]{0,18}-[1-9][0-9]{0,5})"
)
# Permit complete color sequences in ordinary log lines. Other controls could
# hide a receipt-looking line inside a terminal command spanning several lines.
printable = r"[^\x00-\x08\x0a-\x1f\x7f-\x9f]*"
log_line = re.compile(printable + r"(?:\x1b\[[0-9:;]*m" + printable + r")*")
found = False
for raw in sys.stdin.buffer:
    if not raw.endswith(b"\n"):
        sys.exit(1)
    try:
        line = raw[:-1].removesuffix(b"\r").decode("utf-8")
    except UnicodeDecodeError:
        sys.exit(1)
    if not log_line.fullmatch(line):
        sys.exit(1)
    match = receipt.fullmatch(line)
    if match:
        if found or match[1] != sys.argv[1]:
            sys.exit(1)
        datetime.fromisoformat(line[:19])
        found = True
sys.exit(not found)
' "$id" >/dev/null 2>&1 || return 1
    connect "$program alert-ack $id $delivery"
}

reconcile_incidents() {
    local emit=$1 wanted=${2:-} pending id delivery claimed event
    if [[ "$emit" != emit-only ]]; then
        pending=$(connect "$program alert-check")
        while IFS=$'\t' read -r id delivery; do
            if [[ -n "$wanted" && "$wanted" != "$id" ]]; then continue; fi
            if [[ -n "$delivery" ]]; then
                confirm_incident "$id" "$delivery" || true
            fi
        done < <(jq -r '.[] | [.id, (.lease.run // "")] | @tsv' <<<"$pending")
    fi
    if [[ "$emit" == false ]]; then return 0; fi
    pending=$(connect "$program alert-check")
    while IFS= read -r event; do
        id=$(jq -er '.id' <<<"$event")
        [[ "$id" =~ ^[1-9][0-9]{0,18}-[1-9][0-9]{0,5}$ ]]
        if [[ -n "$wanted" && "$wanted" != "$id" ]]; then continue; fi
        claimed=$(connect "$program alert-claim $id $run")
        if [[ "$claimed" == true ]]; then
            printf 'Incident %s\n' "$id" >> "$GITHUB_STEP_SUMMARY"
            printf 'incident=%s\n' "$id" >> "$GITHUB_OUTPUT"
            printf 'synthetic=%s\n' "$(jq -er 'if .synthetic == true then "true" else "false" end' <<<"$event")" >> "$GITHUB_OUTPUT"
            return 0
        fi
    done < <(jq -c '.[]' <<<"$pending")
    return 0
}

checkout_controller() {
    python3 -B - "$@" <<'PY' | connect "/usr/bin/python3 -B -"
import json
import sys
from pathlib import Path
sys.path.insert(0, "resources/release")
from release import controller_version

directory = Path("resources/release")
print("import sys, types")
print("p = sys.modules['probe'] = types.ModuleType('probe')")
print("exec(" + json.dumps((directory / "probe.py").read_text(), ensure_ascii=False) + ", p.__dict__)")
print("sys.argv = " + repr(["release.py", *sys.argv[1:]]))
print("EMBEDDED_VERSION = " + repr(controller_version(directory)))
print((directory / "release.py").read_text())
PY
}

verified_site() {
    local report fingerprint news
    report=$(connect "$program inspect") || return 1
    jq -e '.all_healthy and .public_matches_origin' <<<"$report" >/dev/null || return 1
    fingerprint=$(jq -er '.fingerprint' <<<"$report") || return 1
    news=$(jq -er '.news | select(type == "boolean") | tostring' <<<"$report") || return 1
    public_probe "$run-monitor" "$fingerprint" "$news" >/dev/null
}

case "$OPERATION" in
    legacy)
        github_main
        connect "$program watchdog-check" >/dev/null
        connect "test ! -f $root/release-state/control.json || /usr/bin/python3 -c 'import json, sys; sys.exit(json.load(open(\"$root/release-state/control.json\"))[\"current\"] is not None)'" \
            >/dev/null || { echo 'Guarded release is enrolled or unavailable.' >&2; exit 1; }
        upload deploy/polyu-prod.compose.yaml resources/database/schema_pg.sql resources/database/init_data_pg.sql
        github_main
        { printf '%s\n' "$GH_TOKEN"; cat resources/release/legacy_roll.sh; } |
            connect "IFS= read -r GHCR_TOKEN && export GHCR_TOKEN && exec /usr/bin/bash -se -- '$owner' '${GITHUB_SHA:0:12}' '$run'" \
                >/dev/null 2>&1 || { echo 'The protected legacy rollout did not complete.' >&2; exit 1; }
        ;;
    snapshot)
        github_main
        [[ "$PREVIOUS" =~ ^[0-9a-f]{40}$ ]]
        checkout_controller commission-start "$GITHUB_SHA" "$PREVIOUS" |
            jq -c '{source, runtime_unchanged, services}' | sed 's/^/PolyUGuide snapshot /'
        ;;
    scheduler-check)
        checkout_controller scheduler-capabilities | jq -c '{cron_active, atd_available, user_manager, worker_timer}' |
            sed 's/^/PolyUGuide scheduler /'
        ;;
    inspect)
        snapshot=null
        if [[ -n "$PREVIOUS" ]]; then
            [[ "$PREVIOUS" =~ ^[0-9a-f]{40}$ ]]
            version=$(python3 -B resources/release/release.py version)
            [[ "$version" =~ ^[0-9a-f]{64}$ ]]
            snapshot=$(connect "$program commission-check $GITHUB_SHA $PREVIOUS $version")
        fi
        report=$(checkout_controller inspect)
        jq -c --argjson snapshot "$snapshot" '{snapshot: $snapshot, current: (if .current then .current | {source, build} else null end), all_healthy,
                public_matches_origin, transaction: (if .transaction then .transaction | {id, phase} else null end),
                frozen: (.freeze != null), scheduler, worker_ready, monitor_ready, alert_tested, alerts_pending, controller}'             <<<"$report" | sed 's/^/PolyUGuide inspection /'
        ;;
    install|install-observer)
        github_main
        mode=watchdog
        if [[ "$OPERATION" = install-observer ]]; then mode=observer; fi
        upload resources/release/install.sh resources/release/release.py resources/release/probe.py
        if connect "/usr/bin/bash $inbox/install.sh $run $mode" > "$local_tmp/monitor-install.log" 2>&1; then
            printf 'Guarded deployment %s installed.\n' "$mode"
        else
            sed -n -E 's/^(PolyUGuide monitor install failed at [a-z-]+\.).*/\1/p' "$local_tmp/monitor-install.log"
            echo 'Guarded deployment worker installation did not complete.' >&2
            exit 1
        fi
        ;;
    image-evidence)
        github_main
        [[ "$PREVIOUS" =~ ^[0-9a-f]{40}$ && "$BUILD_RUN" =~ ^[1-9][0-9]{0,18}$ ]]
        [[ "$(connect "$program scheduler-mode")" == observer ]]
        historical_oci
        checkout_controller image-evidence "$PREVIOUS" "$owner" "$expected"
        ;;
    enroll)
        github_main
        [[ "$PREVIOUS" =~ ^[0-9a-f]{40}$ && "$COMPATIBILITY" =~ ^[A-Za-z0-9-]{1,64}$ && "$BUILD_RUN" =~ ^[1-9][0-9]{0,18}$ ]]
        pins=
        mode=$(connect "$program scheduler-mode")
        if [[ "$mode" = observer ]]; then
            connect "$program observer-check"
            before=$(connect "$program inspect")
        else
            before=$(connect "$timer && $program worker-check && $program inspect")
        fi
        if jq -e '.current == null' <<<"$before" >/dev/null; then
            historical_oci
            pins="--expected-digests-json '$expected'"
            workflow="$BUILD_RUN-$build_attempt"
        else
            workflow=$(jq -er '.current.build' <<<"$before")
            [[ "$workflow" =~ ^[1-9][0-9]{0,18}-[1-9][0-9]{0,5}$ && ${workflow%-*} == "$BUILD_RUN" ]]
        fi
        fingerprint=$(jq -er '.fingerprint' <<<"$before")
        if ! public_probe "$run" "$fingerprint" "$(jq -r '.news' <<<"$before")" >/dev/null; then
            echo '::error::The Actions public probe did not confirm the host origin. Review the host and Actions probe results above.'
            exit 1
        fi
        enrolled=0
        connect "$program enroll $PREVIOUS $owner $COMPATIBILITY $workflow $run $fingerprint $pins" \
            > "$local_tmp/enrollment.log" 2>&1 || enrolled=$?
        sed -n -E '/^PolyUGuide image identity \{/p; /^release: [a-z0-9:-]+$/p' "$local_tmp/enrollment.log"
        (( enrolled == 0 ))
        ;;
    alert-test)
        github_main
        connect "$program alert-test $run"
        ;;
    alert-ack)
        [[ -z "$ALERT_RUN" || "$ALERT_RUN" =~ ^[1-9][0-9]{0,18}-[1-9][0-9]{0,5}$ ]]
        reconcile_incidents false "$ALERT_RUN"
        if [[ -n "$ALERT_RUN" ]]; then connect "$program alert-confirmed $ALERT_RUN"; fi
        ;;
    monitor)
        [[ "$MONITOR_ENABLED" == enabled ]]
        mode=$(connect "$program scheduler-mode")
        if [[ "$mode" = observer ]]; then
            reconcile_incidents false
            outcome=unhealthy
            if connect "$program observer-check" && verified_site; then outcome=healthy; fi
            connect "$program observer-sample $run $outcome"
            reconcile_incidents emit-only
            [[ "$outcome" = healthy ]]
        else
            reconcile_incidents true
            connect "$timer && $program worker-check"
            verified_site
            connect "$program monitor-beat"
        fi
        ;;
    observe)
        [[ "$MONITOR_ENABLED" == enabled && "$PREVIOUS" =~ ^[0-9a-f]{40}$ ]]
        version=$(python3 -B resources/release/release.py version)
        [[ "$version" =~ ^[0-9a-f]{64}$ ]]
        for sample in {0..10}; do
            receipt=$(connect "$program commission-check $GITHUB_SHA $PREVIOUS $version")
            report=$(connect "$program inspect")
            jq -e '.current and .all_healthy and .public_matches_origin and .alert_tested and
                   ((.scheduler == "observer") or (.scheduler == "watchdog" and .worker_ready)) and
                   .monitor_ready and (.alerts_pending == 0) and
                   (.freeze == null) and (.transaction == null)' <<<"$report" >/dev/null
            fingerprint=$(jq -er '.fingerprint' <<<"$report")
            public_probe "$run-observation-$sample" "$fingerprint" "$(jq -r '.news' <<<"$report")" >/dev/null
            jq -c --argjson sample "$sample" --argjson time "$(date +%s)" '
                {sample: $sample, time: $time, source, runtime_unchanged, services}
            ' <<<"$receipt" | sed 's/^/PolyUGuide monitor sample /'
            if (( sample < 10 )); then sleep 60; fi
        done
        ;;
    repair)
        github_main
        [[ "$PREVIOUS" =~ ^[0-9a-f]{40}$ && "$TARGET" == "$GITHUB_SHA" ]]
        connect "$program repair $PREVIOUS $TARGET"
        ;;
    release)
        connect "$program watchdog-check" >/dev/null
        [[ "$PREVIOUS" =~ ^[0-9a-f]{40}$ && "$TARGET" == "$GITHUB_SHA" && "$TARGET" != "$PREVIOUS" ]]
        [[ "$COMPATIBILITY" =~ ^[A-Za-z0-9-]{1,64}$ ]]
        reconcile_incidents false
        github_main
        git merge-base --is-ancestor "$PREVIOUS" "$TARGET"
        git diff --quiet "$PREVIOUS" "$TARGET" -- resources/database/ resources/docker/polyu-es-stack-9.4.2.Dockerfile resources/docker/elasticsearch-analysis-ik-9.4.2.zip || {
            echo "::error::The full release range changes database or ES/IK inputs. Use the supervised maintenance path."
            exit 1
        }
        git diff --quiet "$PREVIOUS" "$TARGET" -- pom.xml ':(glob)**/pom.xml' mvnw mvnw.cmd .mvn \
            ':(glob)**/.mvn/**' .github/workflows/backend.yml deploy/backend.Dockerfile deploy/mcp.Dockerfile .dockerignore || {
            echo "::error::The full release range changes Maven build or audit inputs. Use the supervised maintenance path."
            exit 1
        }
        validate_build "$TARGET"
        mkdir "$local_tmp/digests"
        gh run download "$BUILD_RUN" --repo "$GITHUB_REPOSITORY" --dir "$local_tmp/digests" \
            --pattern "release-digest-$build_attempt-*"
        gh run download "$BUILD_RUN" --repo "$GITHUB_REPOSITORY" --dir "$local_tmp/digests" \
            --name "release-audit-$build_attempt"
        case $(< "$local_tmp/digests/audit") in
            configured|verified|true) audit=configured-unconfirmed ;;
            skipped|false) audit=skipped ;;
            *) echo "::error::Unknown dependency audit evidence."; exit 1 ;;
        esac
        printf 'OSS Index audit evidence: `%s`. Maven build and audit inputs match the previous verified version.\n' "$audit" >> "$GITHUB_STEP_SUMMARY"
        images='{}'
        for item in backend:polyu-app frontend:polyu-nginx mcp:polyu-mcp es-ik:polyu-es; do
            image=${item%:*}
            service=${item#*:}
            digest=$(< "$local_tmp/digests/release-digest-$build_attempt-$image/digest")
            [[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]]
            images=$(jq --arg svc "$service" --arg ref "ghcr.io/$owner/polyu-agent-$image@$digest" '. + {($svc): $ref}' <<<"$images")
        done
        version=$(python3 -B resources/release/release.py version)
        jq -n --arg source "$TARGET" --arg previous "$PREVIOUS" --arg compatibility "$COMPATIBILITY" \
            --arg controller "$version" --arg build "$BUILD_RUN-$build_attempt" --arg audit "$audit" --argjson images "$images" \
            '{source:$source, previous:$previous, compatibility:$compatibility, controller:$controller, build:$build, audit:$audit, images:$images}' \
            > "$local_tmp/request.json"
        upload deploy/polyu-prod.compose.yaml resources/database/schema_pg.sql resources/database/init_data_pg.sql "$local_tmp/request.json"
        github_main
        printf '%s\n' "$GH_TOKEN" | connect "$timer && $program submit $run $owner"
        end=$((SECONDS + 2160))
        for (( step=0; SECONDS < end; step++ )); do
            if cargo=$(connect "$program status $run"); then
                phase=$(jq -er '.phase' <<<"$cargo")
                case "$phase" in
                    observing)
                        expected=$(jq -er '.fingerprint' <<<"$cargo")
                        [[ "$expected" =~ ^[0-9a-f]{64}$ ]]
                        result=failed
                        if public_probe "$run-$step" "$expected" "$(jq -r '.candidate.news' <<<"$cargo")" >/dev/null; then result=passed; fi
                        connect "$program ack $run $expected $result" || true
                        ;;
                    verified|recovered|aborted|frozen)
                        jq '{id, phase}' <<<"$cargo"
                        echo "Release $run ended in $phase." >> "$GITHUB_STEP_SUMMARY"
                        if [[ "$phase" == frozen ]]; then reconcile_incidents true "$run"; fi
                        [[ "$phase" == verified ]]
                        exit
                        ;;
                esac
            fi
            sleep 20
        done
        echo "::error::Actions observation timed out. The independent host timer retains ownership of release $run."
        exit 1
        ;;
    *) exit 2 ;;
esac
