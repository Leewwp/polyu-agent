#!/usr/bin/env bash
set -euo pipefail
umask 077
owner=$1
IMG_TAG=$2
run=$3
[[ "$owner" =~ ^[a-z0-9][a-z0-9-]*$ && "$IMG_TAG" =~ ^[0-9a-f]{12}$ && "$run" =~ ^[1-9][0-9]{0,18}-[1-9][0-9]{0,5}$ ]]
cd /opt/polyu
if [[ -f release-state/control.json ]] && ! /usr/bin/python3 -c \
    'import json, sys; sys.exit(json.load(open("release-state/control.json"))["current"] is not None)'; then
    echo 'Guarded release is enrolled.' >&2
    exit 1
fi
for file in polyu-prod.compose.yaml schema_pg.sql init_data_pg.sql; do
    install -m 600 ".release-inbox/$run/$file" "$file"
done
if [ ! -f polyu-prod.env ]; then
  echo "polyu-prod.env 缺失：按 deploy/.env.example 填值生成 polyu-prod.env 并 scp 到 /opt/polyu/（deploy/README.md 首启章节）"
  exit 1
fi
# IMAGE_MCP 为 #164 新增键：存量 polyu-prod.env 没有它，sed 对不存在的键是静默 no-op，
# 故先缺键自动补占位行再 sed 覆写（免人工记得上服务器改 env；补了也过不了校验就 fail 的老路）
grep -q '^IMAGE_MCP=' polyu-prod.env || echo 'IMAGE_MCP=ghcr.io/placeholder' >> polyu-prod.env
sed -i \
  -e "s|^IMAGE_BACKEND=.*|IMAGE_BACKEND=ghcr.io/$owner/polyu-agent-backend:$IMG_TAG|" \
  -e "s|^IMAGE_FRONTEND=.*|IMAGE_FRONTEND=ghcr.io/$owner/polyu-agent-frontend:$IMG_TAG|" \
  -e "s|^IMAGE_ES=.*|IMAGE_ES=ghcr.io/$owner/polyu-agent-es-ik:$IMG_TAG|" \
  -e "s|^IMAGE_MCP=.*|IMAGE_MCP=ghcr.io/$owner/polyu-agent-mcp:$IMG_TAG|" \
  polyu-prod.env
# 校验 sed 真正生效（env 缺键时此处即失败，不把哑配置带进 compose）
for k in IMAGE_BACKEND IMAGE_FRONTEND IMAGE_ES IMAGE_MCP; do
  grep -q "^$k=.*$IMG_TAG" polyu-prod.env || { echo "polyu-prod.env 缺 $k 或未更新"; exit 1; }
done
printf '%s' "$GHCR_TOKEN" | docker login ghcr.io -u "$owner" --password-stdin
# 只拉本 CI 构建的应用镜像：基础设施镜像（pg/redis/minio/rocketmq）常驻服务器
# 归运维面管理，不随部署强拉——裸 compose pull 曾因 minio/minio 自 Docker Hub 整仓
# 下架（404）堵死整条部署链（2026-09-16 run 35006241041 实录，D18）
DOCKER_CONFIG="$docker_auth" docker compose --env-file polyu-prod.env -f polyu-prod.compose.yaml pull polyu-app polyu-nginx polyu-es polyu-mcp
rm -rf -- "$docker_auth"
trap - EXIT
# 部署序（#164）：先起 mcp-server 并等 healthcheck 通过，再滚动其余服务——
# app 的 MCP 客户端是启动期一次性连接（@PostConstruct 无自动重连），server 未就位时
# 滚 app 会留下「服务正常但缺工具」的状态直到下次重启。编排层不用 depends_on
# service_healthy（会阻塞 app 容器创建，与 fail-soft 验收冲突），顺序由本脚本保障。
# 等不到 healthy 直接失败：静默缺工具比部署红更难排查。
docker compose --env-file polyu-prod.env -f polyu-prod.compose.yaml up -d polyu-mcp
MCP_CID=$(docker compose --env-file polyu-prod.env -f polyu-prod.compose.yaml ps -q polyu-mcp)
# 45×5s=225s > compose healthcheck 预算（start_period 60s + interval 15s×10）：慢启动也让本脚本
# 比 compose 自己先判负，部署侧报错比容器卡 starting 好排查
for i in $(seq 1 45); do
  [ "$(docker inspect --format '{{.State.Health.Status}}' "$MCP_CID")" = "healthy" ] && break
  sleep 5
done
docker inspect --format '{{.State.Health.Status}}' "$MCP_CID" | grep -q healthy || {
  echo "polyu-mcp 未在 225s 内转 healthy，中止滚动（app 免于带缺工具状态重启）"; exit 1;
}
docker compose --env-file polyu-prod.env -f polyu-prod.compose.yaml up -d --remove-orphans
docker image prune -f
