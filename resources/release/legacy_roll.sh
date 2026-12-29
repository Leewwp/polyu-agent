#!/usr/bin/env bash
set -euo pipefail
umask 077
owner=$1
IMG_TAG=$2
run=$3
[[ "$owner" =~ ^[a-z0-9][a-z0-9-]*$ && "$IMG_TAG" =~ ^[0-9a-f]{12}$ && "$run" =~ ^[1-9][0-9]{0,18}-[1-9][0-9]{0,5}$ ]] || exit 2
cd /opt/polyu
if [[ -f release-state/control.json ]] && ! /usr/bin/python3 -c \
    'import json, sys; sys.exit(json.load(open("release-state/control.json"))["current"] is not None)'; then
    echo 'Guarded release is enrolled.' >&2
    exit 1
fi
[[ -f polyu-prod.env ]] || { echo 'The production env file is missing.' >&2; exit 1; }
inbox=".release-inbox/$run"
for file in polyu-prod.compose.yaml schema_pg.sql init_data_pg.sql; do
    [[ -f "$inbox/$file" ]]
done

docker_auth=$(mktemp -d)
staged=
cleanup() {
    rm -rf -- "$docker_auth"
    if [[ -n "$staged" ]]; then rm -rf -- "$staged"; fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
staged=$(mktemp -d .legacy-stage.XXXXXXXX)
printf '%s\n' '{"auths":{"ghcr.io":{}}}' > "$docker_auth/config.json"
printf '%s\n' "$GHCR_TOKEN" | DOCKER_CONFIG="$docker_auth" docker login ghcr.io -u "$owner" --password-stdin >/dev/null
unset GHCR_TOKEN

install -m 600 polyu-prod.env "$staged/polyu-prod.env"
grep -q '^IMAGE_MCP=' "$staged/polyu-prod.env" || echo 'IMAGE_MCP=ghcr.io/placeholder' >> "$staged/polyu-prod.env"
sed -i \
    -e "s|^IMAGE_BACKEND=.*|IMAGE_BACKEND=ghcr.io/$owner/polyu-agent-backend:$IMG_TAG|" \
    -e "s|^IMAGE_FRONTEND=.*|IMAGE_FRONTEND=ghcr.io/$owner/polyu-agent-frontend:$IMG_TAG|" \
    -e "s|^IMAGE_ES=.*|IMAGE_ES=ghcr.io/$owner/polyu-agent-es-ik:$IMG_TAG|" \
    -e "s|^IMAGE_MCP=.*|IMAGE_MCP=ghcr.io/$owner/polyu-agent-mcp:$IMG_TAG|" \
    "$staged/polyu-prod.env"
for k in IMAGE_BACKEND IMAGE_FRONTEND IMAGE_ES IMAGE_MCP; do
    grep -q "^$k=.*:$IMG_TAG$" "$staged/polyu-prod.env"
done
DOCKER_CONFIG="$docker_auth" docker compose --project-directory "$PWD" --env-file "$staged/polyu-prod.env" \
    -f "$inbox/polyu-prod.compose.yaml" pull polyu-app polyu-nginx polyu-es polyu-mcp
rm -rf -- "$docker_auth"
for file in polyu-prod.compose.yaml schema_pg.sql init_data_pg.sql; do
    install -m 600 "$inbox/$file" "$staged/$file"
done
for file in polyu-prod.compose.yaml schema_pg.sql init_data_pg.sql polyu-prod.env; do
    mv -fT -- "$staged/$file" "$file"
done

compose=(docker compose --env-file polyu-prod.env -f polyu-prod.compose.yaml)
"${compose[@]}" up -d polyu-mcp
mcp_container=$("${compose[@]}" ps -q polyu-mcp)
for _ in $(seq 1 45); do
    [[ $(docker inspect --format '{{.State.Health.Status}}' "$mcp_container") == healthy ]] && break
    sleep 5
done
docker inspect --format '{{.State.Health.Status}}' "$mcp_container" | grep -qx healthy
"${compose[@]}" up -d --remove-orphans
docker image prune -f
