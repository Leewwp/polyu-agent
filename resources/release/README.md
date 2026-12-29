# PolyUGuide 发布保护

`deploy` 工作流在 main 的发布输入变化时构建镜像。构建结果包含四个 GHCR 摘要和依赖审计是否执行的记录，保护发布复用指定构建。路径覆盖 `frontend/public/`、`frontend/index.html`、前端构建配置、`.dockerignore` 和 `resources/format/`。手动工作流名称显示 `deploy <operation> <SHA>`。

main 推送只准备镜像。监控启用时沿用已核验的生产镜像。监督维护如需使用旧发布入口，须显式启用 `POLYU_LEGACY_RELEASE` 并手动选择 `operation=legacy`。登记保护基线后，旧链拒绝写入。保护发布 `operation=release` 须有独立产品上线授权并显式启用 `POLYU_GUARDED_RELEASE`，且核对主线头、必需检查和上次已验证版本到目标的全部差异。

## 上线前预检与启用

1. 确认旧发布已完成，准备当前在线版本的完整 SHA 及对应成功 deploy run ID。设置 Actions 的 `production` 环境及 main 分支限制，确保已授权的定时作业可运行。部署、旧版滚动和镜像中继共用上述受限环境。使用环境级 `DEPLOY_HOST`、`DEPLOY_USER`、`DEPLOY_SSH_KEY`，专用密钥完成只读连通性验证后，应撤下仓库级部署密钥，防止历史工作流重新获得写权限。并把通过可信渠道确认的 SSH 主机公钥指纹保存为 `DEPLOY_HOST_FINGERPRINT`，对应的可信公钥列表保存为环境密钥 `DEPLOY_HOST_PUBLIC_KEYS`。SSH 与 SCP 均使用固定主机别名和专用 known_hosts。
2. 执行 `operation=inspect`。首次安装前也可运行，只读检查会返回容器 ID、启动时间、已运行镜像、Compose 镜像引用、文件指纹及原站和公网探针结果。宿主需要 Linux systemd、Python 3.9+、支持 Compose `include` 的 Docker Compose、curl 和 flock。生产 env 权限为 `0600`。
3. 执行 `operation=install`。程序和 systemd 用户 timer 由现有部署账户安装及运行。安装先验证现有 Compose 配置和隔离 `include` 夹具，以及 Python 3.9+、systemd 240+、同名系统和用户单位。linger 原为关闭且无其他启用的用户单位时，部署账户可通过非交互 `loginctl` 开启自身 linger。部署账户缺少已有权限或检测到冲突时安装停止。版本、原状态和失败恢复结果保存在宿主私有记录。状态目录仅部署用户可读写。活动发布期间拒绝升级，修改控制器后需重新安装。
4. 完成隔离恢复演练后执行 `operation=enroll`，传入 `previous`、`build_run` 和已审批的 `compatibility` 标识。登记核对历史 run 的实际滚动步骤、成功构建日志中与标签一致的四个镜像摘要、四个运行镜像、九个常驻容器的 Compose 配置及站点探针。兼容性标识对应批准的现行数据库和 ES 数据格式。
5. 设 `POLYU_GUARDED_MONITOR=enabled` 开启每 15 分钟的 GitHub 对账。执行 `operation=alert-test` 生成合成事件，由定时巡检在 `Emit guarded release incident` 步骤发出事件回执。调度巡检、`operation=monitor` 和发布前对账会自动核对同一 run/attempt 的告警步骤。`operation=monitor` 可立即执行与定时任务相同的核验；也可用 `operation=alert-ack` 重试事件对账。`inspect` 返回 worker、监控及合成告警的核验状态。GitHub 中的告警记录可机器确认，额外通知取决于仓库的订阅设置。
6. 执行 `operation=observe`，从独立 Actions 作业每分钟核验公网与原站，在宿主私有目录比对全部九个容器的 ID、启动时间、镜像、实际运行配置及 Compose、env、SQL。内外探针均须通过。Actions 只记录十一组结构化通过状态。

从仓库根目录触发保护发布。已有 main 构建产物缺失时，可先手动调用 `operation=build`。

```bash
gh workflow run deploy --ref main -f operation=release \
  -f previous="$PREVIOUS_VERIFIED_SHA" -f target="$REVIEWED_MAIN_SHA" \
  -f build_run="$SUCCESSFUL_BUILD_RUN_ID" -f compatibility="$DATABASE_COMPATIBILITY_ID"
```

目标必须仍是 main 头，上一版 SHA 必须与服务器记录一致。Maven POM、wrapper、配置和相关构建或审计入口有变化时，走监督维护流程。审计配置记录为 `skipped` 或 `configured-unconfirmed`。应核对 Actions 终态、宿主状态及健康结果。

## 发布、恢复与值守

- 工作流暂存 Compose 和建表 SQL，宿主先用短期 GHCR 凭据按摘要准备镜像，验证 OCI revision、现役版本、配置和上版镜像缓存，再持久化待执行事务。凭据不进入候选目录、版本清单或系统服务环境。
- 宿主按不可变 ID 启动 MCP、应用和 nginx，MCP 就绪后重启应用。ES、PG、Redis、MinIO 和 RocketMQ 使用已验证镜像与原拓扑。保护发布在归一化 Compose 中仅允许这三个滚动服务的镜像引用变化，包含继承挂载在内的配置变化均需监督维护。SQL、磁盘迁移及数据不兼容由监督维护处理。
- 发布端验证四个镜像、九个容器健康状态、原站 HTTPS、首页及模块脚本、匿名身份和已开启的资讯列表。Actions 从公网独立检查同一前端指纹及接口。探针只使用 GET。晋级需要至少十个连续健康采样，覆盖至少十分钟，采样间隔不超过两分钟。超出间隔重新计数，观察到期后冻结。连续三个原站失败样本或三个由独立 Actions 样本确认的公网失败可触发恢复。
- 状态与版本资料位于宿主 `/opt/polyu/release-state/`。启用 linger 的用户 timer 在 Actions 退出、SSH 断开或宿主重启后处理持久事务。每轮有独立运行预算，回退意图先落盘，由下一轮执行。回退中断后再次核对容器归属和上一版配置，允许一次续做。已还原的健康实例直接进入恢复验证。恢复成功时隔离问题 SHA 并要求指定已评审的修复 SHA。无法安全恢复时冻结并保存单条事件。GitHub 负责投递、重试并核验事件，宿主保留确认记录。
- 从 `/opt/polyu` 使用 `docker compose --env-file polyu-prod.env -f polyu-prod.compose.yaml`。首次确认保护版本或恢复上一版后，标准 Compose 路径原子指向已验证的配置与应用镜像，辅助容器、证书和备份仍使用原项目路径。ES 保留原引用，控制器核对其运行镜像。`inspect` 的 `current.bundle` 标明已验证清单。维护时保留所需的本机镜像和版本目录，执行 `up`、重建容器或更改部署配置前检查发布事务已结束。
- 已恢复且当前版本重新通过检查后，`operation=repair` 绑定 `previous` 与已评审修复 `target`，再执行 `release`。故障现场仍有外来版本或服务异常时，须先在受控维护中恢复并核对已知基线。事件处理和工作流状态可查 `operation=inspect`。

有计划地修改 `polyu-prod.env` 时，保留受限权限的旧配置备份，在无活动发布时应用配置，并根据变更范围按运维流程重建相应容器。实例就绪后再次运行 `enroll`，使用 `inspect` 中的当前 `source`、`build` 的 run ID 和既有兼容性标识。程序以当前镜像和 Compose 配置重新比对运行实例和内外部探针，验证通过后更新 env 指纹。若核对失败，恢复旧 env 和对应运行配置后重新检查。涉及数据库、ES 或 Compose 拓扑变更的维护使用专项流程。

## 监督维护后登记新版本

数据库、ES、Maven 或 Compose 拓扑变更按监督维护流程实施。在没有活动事务时，维护窗口持有 `/opt/polyu/release-state/lock` 的排他锁，部署经过审查的 Compose、SQL 和不可变镜像。应用镜像的 OCI revision 要与目标 SHA 一致，沿用的 ES 镜像保留原不可变标识。将当前生产 Compose 和 SQL 放在 `/opt/polyu` 的标准路径。服务就绪后释放维护锁，以部署用户生成登记依据。

```bash
umask 077
/usr/bin/python3 -B /opt/polyu/.release-controller/current/release.py \
  maintenance-evidence "$REVIEWED_SHA" "$BUILD_RUN_ID-$BUILD_ATTEMPT" "$COMPATIBILITY_ID" > maintenance-evidence.json
```

管理员独立核对审核过的目标、成功构建的 run/attempt、镜像摘要、配置和数据兼容性，并从宿主之外执行 `probe.py --nonce maintenance-<run-id> --expected <fingerprint>`。依据中 `news` 为 `true` 时加 `--news`。核对完成后，管理员用自己的权限将以下结构的 JSON 放入 `/etc/polyu-release/maintenance.json`。目录和文件必须归 root，部署用户可读，组和其他用户不可写。`baseline` 使用完整的依据对象，`approved_at` 使用批准时的 Unix 秒数。

```json
{"approved_at": 0, "baseline": {}}
```

部署用户运行 `/usr/bin/python3 -B /opt/polyu/.release-controller/current/release.py maintenance-enroll`。命令在锁内重新比对现场和审批文件，确认后基线才前进。每份批准一小时内可用且只能消费一次。维护依据留在受控目录。此入口在宿主本地执行，Actions 的 `enroll` 只重验证原基线。

## 本地可重复验收

```bash
python3 -B -m unittest discover -s resources/release -p 'test_*.py'
bash resources/release/docker-drill.sh
python3 -I -B resources/docker/check-es-plugin-compat.py
```

Docker 演练以独立 Compose 项目和随机本机端口启动九个合成服务及 TLS，并用本地镜像代替 registry 响应。它覆盖构建拒绝、合法暂存、继承挂载被拦截、模块缺失、进程在回退中断后重启、部分滚动、错版、单侧公网故障、Actions 断联、回退失败、持续采样、晋级失败后恢复、env 重验证和监督维护重新登记。
