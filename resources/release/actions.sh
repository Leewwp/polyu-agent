#!/usr/bin/env bash
set -euo pipefail
umask 077

root=/opt/polyu
run="$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"
[[ "$run" =~ ^[1-9][0-9]{0,18}-[1-9][0-9]{0,5}$ ]]
[[ "$DEPLOY_HOST" =~ ^[A-Za-z0-9.-]+$ && "$DEPLOY_USER" =~ ^[a-z_][a-z0-9_-]*$ ]]
[[ "$DEPLOY_HOST_FINGERPRINT" =~ ^SHA256:[A-Za-z0-9+/]{43}$ ]]
[[ "$GITHUB_REF" == refs/heads/main && "$GITHUB_SHA" =~ ^[0-9a-f]{40}$ ]]
owner=$(printf '%s' "$GITHUB_REPOSITORY_OWNER" | LC_ALL=C tr '[:upper:]' '[:lower:]')
inbox="$root/.release-inbox/$run"
program='/usr/bin/python3 -B /opt/polyu/.release-controller/current/release.py'
timer='export XDG_RUNTIME_DIR=/run/user/$(id -u); systemctl --user is-enabled --quiet polyu-release.timer && systemctl --user is-active --quiet polyu-release.timer'
local_tmp=$(mktemp -d)
trap 'rm -rf -- "$local_tmp"' EXIT
printf '%s\n' "$DEPLOY_KEY" > "$local_tmp/key"
unset DEPLOY_KEY
ssh-keyscan -T 10 "$DEPLOY_HOST" > "$local_tmp/scanned" 2>/dev/null
while IFS= read -r key; do
    printf '%s\n' "$key" > "$local_tmp/line"
    if [[ $(ssh-keygen -lf "$local_tmp/line" -E sha256 | awk '{print $2}') == "$DEPLOY_HOST_FINGERPRINT" ]]; then
        printf '%s\n' "$key" >> "$local_tmp/known"
    fi
done < "$local_tmp/scanned"
[[ -s "$local_tmp/known" ]]
opts=(-i "$local_tmp/key" -o "UserKnownHostsFile=$local_tmp/known" -o StrictHostKeyChecking=yes -o BatchMode=yes
      -o IdentitiesOnly=yes -o ConnectTimeout=10 -o ServerAliveInterval=10 -o ServerAliveCountMax=2)
remote="$DEPLOY_USER@$DEPLOY_HOST"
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

public_probe() {
    local nonce=$1 expected=$2 news=$3
    local options=()
    [[ "$expected" =~ ^[0-9a-f]{64}$ ]]
    if [[ "$news" == true ]]; then options=(--news); fi
    python3 -B resources/release/probe.py --nonce "$nonce" --expected "$expected" "${options[@]}"
}

confirm_incident() {
    local id=$1 delivery=$2 delivery_run=${2%-*} delivery_attempt=${2#*-} job_id
    [[ "$id" =~ ^[1-9][0-9]{0,18}-[1-9][0-9]{0,5}$ && "$delivery" =~ ^[1-9][0-9]{0,18}-[1-9][0-9]{0,5}$ ]] || return 1
    gh api "repos/$GITHUB_REPOSITORY/actions/runs/$delivery_run" | jq -e '
      .path == ".github/workflows/deploy.yml" and .head_branch == "main" and
      (.event == "workflow_dispatch" or .event == "schedule")
    ' >/dev/null || return 1
    job_id=$(jobs_for_attempt "$delivery_run" "$delivery_attempt" | jq -ers '
      .[].jobs[] | select(.name == "production" and .conclusion == "failure" and
        any(.steps[]; .name == "Emit guarded release incident" and .conclusion == "failure")) | .id
    ') || return 1
    [[ "$job_id" =~ ^[1-9][0-9]{0,18}$ ]] || return 1
    gh api "repos/$GITHUB_REPOSITORY/actions/jobs/$job_id/logs" > "$local_tmp/incident-$job_id.log" || return 1
    grep -Eq "PolyUGuide incident receipt $id[[:space:]]*$" "$local_tmp/incident-$job_id.log" || return 1
    connect "$program alert-ack $id $delivery"
}

reconcile_incidents() {
    local emit=$1 wanted=${2:-} pending id delivery claimed event
    pending=$(connect "$program alert-check")
    while IFS=$'\t' read -r id delivery; do
        if [[ -n "$wanted" && "$wanted" != "$id" ]]; then continue; fi
        if [[ -n "$delivery" ]]; then
            confirm_incident "$id" "$delivery" || true
        fi
    done < <(jq -r '.[] | [.id, (.lease.run // "")] | @tsv' <<<"$pending")
    if [[ "$emit" != true ]]; then return 0; fi
    pending=$(connect "$program alert-check")
    while IFS= read -r event; do
        id=$(jq -er '.id' <<<"$event")
        [[ "$id" =~ ^[1-9][0-9]{0,18}-[1-9][0-9]{0,5}$ ]]
        if [[ -n "$wanted" && "$wanted" != "$id" ]]; then continue; fi
        claimed=$(connect "$program alert-claim $id $run")
        if [[ "$claimed" == true ]]; then
            jq '{id,source,reason,synthetic}' <<<"$event"
            printf 'Incident %s\n\n```json\n%s\n```\n' "$id" "$(jq '{id,source,reason,synthetic}' <<<"$event")" >> "$GITHUB_STEP_SUMMARY"
            printf 'incident=%s\n' "$id" >> "$GITHUB_OUTPUT"
            return 0
        fi
    done < <(jq -c '.[]' <<<"$pending")
    return 0
}

case "$OPERATION" in
    inspect)
        python3 -B - <<'PY' | connect "/usr/bin/python3 -B -"
import json
import sys
from pathlib import Path
sys.path.insert(0, "resources/release")
from release import controller_version

directory = Path("resources/release")
print("import sys, types")
print("p = sys.modules['probe'] = types.ModuleType('probe')")
print("exec(" + json.dumps((directory / "probe.py").read_text(), ensure_ascii=False) + ", p.__dict__)")
print("sys.argv = ['release.py', 'inspect']")
print("EMBEDDED_VERSION = " + repr(controller_version(directory)))
print((directory / "release.py").read_text())
PY
        ;;
    install)
        github_main
        upload resources/release/install.sh resources/release/release.py resources/release/probe.py
        connect "/usr/bin/bash $inbox/install.sh $run"
        ;;
    enroll)
        github_main
        [[ "$PREVIOUS" =~ ^[0-9a-f]{40}$ && "$COMPATIBILITY" =~ ^[A-Za-z0-9-]{1,64}$ && "$BUILD_RUN" =~ ^[1-9][0-9]{0,18}$ ]]
        pins=
        before=$(connect "$timer && $program inspect")
        if jq -e '.current == null' <<<"$before" >/dev/null; then
            validate_build "$PREVIOUS"
            deployed_legacy
            expected=$(python3 -B resources/release/history.py "$GITHUB_REPOSITORY" --run "$BUILD_RUN" --attempt "$build_attempt" --sha "$PREVIOUS")
            pins="--expected-digests-json '$expected'"
            workflow="$BUILD_RUN-$build_attempt"
        else
            workflow=$(jq -er '.current.build' <<<"$before")
            [[ "$workflow" =~ ^[1-9][0-9]{0,18}-[1-9][0-9]{0,5}$ && ${workflow%-*} == "$BUILD_RUN" ]]
        fi
        jq '{all_healthy,origin_error,public_error,public_matches_origin}' <<<"$before"
        fingerprint=$(jq -er '.fingerprint' <<<"$before")
        if ! public_probe "$run" "$fingerprint" "$(jq -r '.news' <<<"$before")"; then
            echo '::error::The Actions public probe did not confirm the host origin. Review the host and Actions probe results above.'
            exit 1
        fi
        connect "$program enroll $PREVIOUS $owner $COMPATIBILITY $workflow $run $fingerprint $pins"
        ;;
    alert-test)
        github_main
        connect "$program alert-test $run"
        reconcile_incidents true "$run"
        ;;
    alert-ack)
        [[ -z "$ALERT_RUN" || "$ALERT_RUN" =~ ^[1-9][0-9]{0,18}-[1-9][0-9]{0,5}$ ]]
        reconcile_incidents true "$ALERT_RUN"
        ;;
    monitor)
        [[ "$MONITOR_ENABLED" == enabled ]]
        reconcile_incidents true
        connect "$timer && $program worker-check && $program monitor-beat"
        report=$(connect "$program inspect")
        jq -e '.all_healthy and .public_matches_origin' <<<"$report" >/dev/null
        public_probe "$run-monitor" "$(jq -er '.fingerprint' <<<"$report")" "$(jq -r '.news' <<<"$report")" >/dev/null
        ;;
    observe)
        [[ "$MONITOR_ENABLED" == enabled ]]
        for sample in {0..10}; do
            report=$(connect "$timer && $program inspect")
            jq -e '.current and .all_healthy and .public_matches_origin and .alert_tested and
                   .worker_ready and .monitor_ready and (.alerts_pending == 0) and
                   (.freeze == null) and (.transaction == null)' <<<"$report" >/dev/null
            fingerprint=$(jq -er '.fingerprint' <<<"$report")
            public_probe "$run-observation-$sample" "$fingerprint" "$(jq -r '.news' <<<"$report")" >/dev/null
            jq -c --argjson sample "$sample" --argjson time "$(date +%s)" '
                {sample: $sample, time: $time, running, fingerprint, controller, current, configured, legacy_files}
            ' <<<"$report" | sed 's/^/PolyUGuide monitor sample /'
            if (( sample < 10 )); then sleep 60; fi
        done
        ;;
    repair)
        github_main
        [[ "$PREVIOUS" =~ ^[0-9a-f]{40}$ && "$TARGET" == "$GITHUB_SHA" ]]
        connect "$program repair $PREVIOUS $TARGET"
        ;;
    release)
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
                        if public_probe "$run-$step" "$expected" "$(jq -r '.candidate.news' <<<"$cargo")"; then result=passed; fi
                        connect "$program ack $run $expected $result" || true
                        ;;
                    verified|recovered|aborted|frozen)
                        echo "$cargo" | jq .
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
