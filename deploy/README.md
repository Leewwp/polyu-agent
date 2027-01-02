# 单机部署指南

单机 Docker Compose 部署方案：后端 fat-jar 镜像 + 前端 nginx 网关镜像 + 自托管中间件（PostgreSQL 16 + pgvector / Redis / MinIO / RocketMQ 5.2 / Elasticsearch 9.4.2 + IK）+ certbot 证书签发续期。

> 服务器 IP、SSH 密钥等接入信息由部署方自行保管，不入仓库；密钥载体 `polyu-prod.env` 同样不入仓不入镜像（模板见 `.env.example`）。

## 文件一览

| 文件 | 角色 |
| --- | --- |
| `backend.Dockerfile` | 后端镜像：Maven 3.9 系列构建 → JRE 17，入口=bootstrap fat jar，非 root 运行 |
| `mcp.Dockerfile` | MCP 工具服务镜像（#164）：mcp-server 模块 fat jar，堆 256m 对应 384m 限额 |
| `frontend-nginx.Dockerfile` | 前端+网关镜像：Vite build → nginx 直出 SPA + 反代 |
| `nginx/polyu-http.conf` | HTTP 网关（随镜像烧入）：ACME webroot + 301；http 顶层共用声明（map/resolver/limit_req zone） |
| `nginx/polyu-tls.conf` | TLS server 块（443）：/api/ /minio/ SPA；chat/stop 端点 limit_req（独立桶） |
| `polyu-prod.compose.yaml` | 九个常驻服务：应用、PostgreSQL、Redis、MinIO、RocketMQ NameServer 和 Broker、Elasticsearch、MCP、nginx。certbot 由 `tls` profile 按需运行。 |
| `.env.example` | 密钥 env 模板（占位值）；复制为 `polyu-prod.env` 填真实值，不入仓 |
| `pg-backup.sh` | PG 每日备份（crontab 调用；容器内 socket 信任连接，脚本零明文凭据） |
| `certbot-renew-alert.sh` | certbot 周日续期+notAfter≥now+20d 校验+失败 SMTP 告警（crontab 调用；凭据运行时读 polyu-prod.env，`--dry-run`/`--test-alert` 演练位） |
| `server-init.sh` | 宿主首启初始化（幂等）：vm.max_map_count、/opt/polyu 目录、broker 存储属主 |

配套文件见 [prod 应用配置](../bootstrap/src/main/resources/application-prod.yaml)和[部署工作流](../.github/workflows/deploy.yml)。

## 密钥面（不入仓 / 不入镜像 / 不入 compose）

```
deploy/.env.example ──(复制填值, 600 权限)──> polyu-prod.env ──(scp)──> 服务器 /opt/polyu/polyu-prod.env
```

CI 使用 GitHub Actions 的 production 环境密钥，仅允许 main 分支部署。

| Secret | 值 |
| --- | --- |
| `DEPLOY_HOST` | 部署机 IP |
| `DEPLOY_USER` | SSH 用户 |
| `DEPLOY_SSH_KEY` | 专用 SSH 私钥全文 |
| `DEPLOY_HOST_FINGERPRINT` | 经可信渠道核对的 SSH 主机公钥 SHA256 指纹 |
| `DEPLOY_HOST_PUBLIC_KEYS` | 与固定指纹匹配的可信主机公钥列表 |

服务器不存任何长期 GitHub 凭据：每次部署用一次性 `GITHUB_TOKEN` 登录 GHCR 拉取后即 logout。

## 首次部署前的准备

1. 配置 GitHub 的 `production` 环境和上表所列密钥。核对目标 main 提交的四个镜像均构建成功。
2. 核对 [server-init.sh](server-init.sh) 中的账号与目录。脚本要求 Linux 宿主上的管理员权限，递归调整 `/opt/polyu` 的属主，默认账号为 `ubuntu`。仅在目录和账号都符合预期的全新宿主执行。
3. 将同一提交的 [polyu-prod.compose.yaml](polyu-prod.compose.yaml)、[schema_pg.sql](../resources/database/schema_pg.sql) 和 [init_data_pg.sql](../resources/database/init_data_pg.sql) 放到新宿主的 `/opt/polyu/`，保留文件名。初始化脚本只创建目录，不会复制这些文件。已有受保护环境按维护流程处理，避免覆盖现役文件。
4. 从 [.env.example](.env.example) 生成仅部署账号可读的 `/opt/polyu/polyu-prod.env`。空用户库首启前设置 `RAGENT_BOOTSTRAP_ADMIN_PASSWORD`。生产日志只记录引导状态。引导仅在没有现有用户时执行，修改环境变量不会重置已有管理员的密码。
5. 在 `/opt/polyu` 核对镜像和配置，运行 `docker compose --env-file polyu-prod.env -f polyu-prod.compose.yaml --profile tls config --quiet`。通过后按 [TLS 指南](#tls-启用)准备证书和挂载目录。网关镜像启动时即加载 TLS 配置。
6. 新宿主需要独立的首次上线方案。当前工作流不提供空白环境的一键安装。`operation=legacy` 会先检查已登记的恢复基线，随后又要求尚未登记，无法完成首次部署。已有部署按[发布保护手册](../resources/release/README.md)核验现役版本、回退条件与上线授权。

## 日常部署

main 上的发布输入变化构建四镜像并记录 GHCR 摘要。保护发布启用后，由受信发布方在核对全部待上线变更和前序生产版本后，使用已通过检查的构建 run 发起发布。main 推送只准备镜像。发布状态、首次登记、健康探针、恢复与值守见[发布保护手册](../resources/release/README.md)。

## 数据库升级（新环境首启外）

PostgreSQL 只在空数据卷首启时按顺序应用 `schema_pg.sql` 和 `init_data_pg.sql`。已有数据库按[数据库指南](../resources/database/README.md)确定未执行的升级文件。生产升级在[监督维护流程](../resources/release/README.md#监督维护后登记新版本)内执行。先确认目标数据库、备份和升级顺序。

在宿主的 `/opt/polyu` 使用相同的 env 与 Compose 文件。将当前维护窗口审核通过的单个 SQL 文件传入 `psql`。以下变量分别指向当前环境配置的 PostgreSQL 用户和本次待执行的 SQL 文件。

```bash
docker compose --env-file polyu-prod.env -f polyu-prod.compose.yaml \
  exec -T polyu-pg psql -X -v ON_ERROR_STOP=1 -U "$PG_USER" -d ragent -f - < "$UPGRADE_SQL"
```

## 功能开关

只修改 `polyu-prod.env` 中已在 [Compose](polyu-prod.compose.yaml) 的 `polyu-app.environment` 透传的键。核对[应用配置](../bootstrap/src/main/resources/application.yaml)与对应数据库升级。受保护环境的配置变更和重新登记步骤见[发布保护手册](../resources/release/README.md#发布恢复与值守)。

| 透传开关 | 默认值 | 用途 |
| --- | --- | --- |
| `RAG_NEWS_ENABLED` | `false` | 资讯流和日报。 |
| `RAG_CALENDAR_ENABLED` | `false` | 校历关键日期。已有库需要[校历升级](../resources/database/upgrades/v2.0.0/260930_key_date_ingest.sql)。 |
| `RAG_SITE_ENABLED` | `false` | 站点反馈和关于页内容接口。 |
| `RAGENT_ANONYMOUS_ENABLED` | `false` | 游客试用及每日限额。 |
| `RAGENT_REGISTRATION_ENABLED` | `false` | 开放注册。先配置邮件发送。 |
| `SHARE_ENABLED` | `true` | 答案和会话分享。 |
| `RAG_CLASSIFIER_ENABLED` | `false` | Agent 和 RAG 共用的回答前分类器守卫。 |
| `RAG_ASOF_ENABLED` | `false` | 在有日期证据的检索块中注入日期事实。已有库需要[分块日期字段升级](../resources/database/upgrades/v2.0.0/261029_11_kb_chunk_date_metadata.sql)。 |

## 本机发布演练

在仓库根目录运行 [Docker 演练脚本](../resources/release/docker-drill.sh)。该脚本使用独立 Compose 项目、临时 TLS 和本机随机端口测试发布、探针及回退。运行条件和覆盖范围见[本地可重复验收](../resources/release/README.md#本地可重复验收)。

```bash
bash resources/release/docker-drill.sh
```

### 使用实际镜像冒烟

从仓库根目录构建需要验证的镜像。MCP、Elasticsearch 和 MinIO 可使用已构建的对应版本。

```bash
docker build -f deploy/backend.Dockerfile -t polyu-backend:smoke .
docker build -f deploy/frontend-nginx.Dockerfile -t polyu-frontend:smoke .
```

在独立目录复制 Compose、两份数据库初始化文件和环境模板，配置测试用镜像、凭据与空闲的 `HOST_PORT_*`。准备独立的 `rmq-store/` 目录，Linux 宿主由 UID 3000 写入。用自己生成的测试证书满足网关的证书路径，并启用本机的证书信任。用 `docker compose -p "$SMOKE_PROJECT" --env-file smoke.env -f polyu-prod.compose.yaml config --quiet` 检查插值，然后以相同项目名和 env 文件运行 `up -d`。

检查容器健康状态、HTTPS 首页、经网关的 `/api/ragent/user/me` 应用响应和 Elasticsearch 的本机 `/_cluster/health`。Elasticsearch 健康端点需使用本次测试的配置凭据。结束时使用相同的 Compose 选项运行 `down`。只有确认该项目的卷为可丢弃的测试数据时才追加 `--volumes`。

## TLS 启用

网关镜像同时加载 [HTTP 配置](nginx/polyu-http.conf)和 [TLS 配置](nginx/polyu-tls.conf)。自托管其他域名时，在构建前替换两份配置中的域名和证书路径。准备匹配证书和 Nginx 可读的私钥，将其挂载到 Compose 的 `CERTS_DIR`。设置 `ASSETS_PUBLIC_URL` 为 `https://<域名>/minio/ragent-assets`。

新宿主尚未取得证书时，项目网关无法启动。先为两个域名设置 DNS。使用 Certbot 的 webroot 模式时，由独立的临时 HTTP 服务在 80 端口提供 `/.well-known/acme-challenge/`，该服务应读取 Compose 的 `CERTBOT_WWW` 目录。成功签发后，先释放临时服务占用的端口，再启动项目网关。已有匹配证书时跳过签发。证书签发命令在宿主的 `/opt/polyu` 执行，`SITE_DOMAIN` 和 `ACME_EMAIL` 由部署方提供。

```bash
docker compose --env-file polyu-prod.env -f polyu-prod.compose.yaml --profile tls run --rm certbot \
  certonly --webroot -w /var/www/certbot \
  -d "$SITE_DOMAIN" -d "www.$SITE_DOMAIN" \
  --email "$ACME_EMAIL" --agree-tos --no-eff-mail
```

网关启动后，HTTP 提供 ACME challenge 并将其他请求重定向到 HTTPS。检查首页和后端 API，同时验证两个域名的 TLS 证书。使用 [certbot-renew-alert.sh](certbot-renew-alert.sh)配置续期任务。脚本在续期后重载 nginx 并核验证书剩余有效期。

## 备份和监控

### 每日备份

[pg-backup.sh](pg-backup.sh) 在 PostgreSQL 容器中执行逻辑备份，检查文件非空和 gzip 完整性。默认写入 `/opt/polyu/backups/`，保留策略由 `RETAIN_DAYS` 控制。定时任务如果把日志写入这个目录，先创建目录并限制访问权限，再安装定时任务。检查定时任务的退出状态和最近成功时间。

每次恢复演练只选一个已核对的备份。将 `BACKUP` 设为该文件，`RESTORE_DB` 设为隔离环境中创建的空库，`PG_USER` 设为该环境的用户。使用支持 pgvector 的 PostgreSQL 16 实例。

```bash
set -o pipefail
gzip -t "$BACKUP" && gzip -dc "$BACKUP" | psql -X -v ON_ERROR_STOP=1 -U "$PG_USER" -d "$RESTORE_DB"
```

恢复后抽查会话、分享和文档元数据。单独核对同一时间点的对象存储、索引和未完成任务。数据库备份不包含这些服务的数据。隔离测试步骤见[本地验收](../resources/verification/polyu/README.md)。

### 服务监控

观察磁盘、内存和 CPU 使用量。外部探测分别检查首页和 API 响应，排除网关错误页。生产巡检、告警回执和健康观察见[发布保护](../resources/release/README.md)。

### 网关限流

[请求分类](nginx/polyu-http.conf)和 [TLS 网关](nginx/polyu-tls.conf)为提问和停止请求设置独立计数。提问限速为每分钟 10 次，突发上限为 20。停止限速为每分钟 30 次，突发上限为 30。超限返回 HTTP 429。单条 SSE 只在建立连接时计一次。浏览器重送会产生新的 HTTP 请求。
