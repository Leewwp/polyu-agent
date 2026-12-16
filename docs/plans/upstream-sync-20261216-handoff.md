# 上游行为同步交接（2026-12-16）

- 产品起点：`7ff44e2c5a5c4749002b8e57f330bcbe24b4dfd4`（`origin/main`，2026-12-16 核对）
- 上游目标：`d3b541916e93b3d710c8f174e62fc926940b57a2`
- 对照实现：`origin/feat/569-upstream-window5` `3df914411df1a8a6459549d0ba74da6d276a5877`（只作证据，不合并）
- 本地集成分支：`sync/upstream-20261216`
- 已核对范围：`0f05a1565ea45ed5f9855ccf89ca2c81e4e03527..d3b541916e93b3d710c8f174e62fc926940b57a2` 共 60 个上游提交；逐提交清单见 `upstream-sync-20261216-matrix.md`

## 1. 状态口径

- **本地集成**：已提交到本地 `main` 的提交（本分支包含同一组提交）。
- **远端合入**：PR 合入 `origin/main` 后的状态与合并 SHA；以 PR 与 #638 交接评论为准。
- **启用**：确定的缺陷修复在版本内生效；新增请求字段或产品行为只完成编码/取证，保持关闭，不因合入视为启用。

本轮没有启用任何产品行为变化，没有删除 `resources/initializer`，没有引入 Jev，没有执行提示词/数据升级 SQL，也没有合并上游或 window5 分支。

## 2. 各行为交接

| 行为 | 上游源版本 | 产品落点（文件 / 本地提交） | 本地集成 | 远端合入 | 启用 | 未纳入项 | 验证缺口 | 回退点 |
|---|---|---|---|---|---|---|---|---|
| B1a 错误体安全摘要 | `0dee51b9`（错误体部分） | `infra-ai/.../http/UpstreamError.java`；`AbstractOpenAIStyleChatClient`、`AbstractOpenAIStyleEmbeddingClient`、`BaiLianRerankClient`、`RoutingVlmService`；删除 `HttpResponseHelper.readBody`；`b3deafed1de66a4c764d4e196b5d1612ddef5bae` | 已合入 | 见 PR / #638 | 缺陷修复随版本生效 | `0dee51b9` 的 JevClient 部分；内容拒收分类（另由 B1d 处理） | 无真实供应商回显样本；本地 HTTP 端点已覆盖回显标记、畸形/空响应、超长/控制字符字段；追踪未验证（本地未移植上游追踪） | `git revert b3deafed` |
| B1b 异常日志 URL 去查询串 | `fa783bc4`（查询串部分） | `framework/.../web/GlobalExceptionHandler.java`；`67eba963479850e2318ffa810924ac746172e100` | 已合入 | 见 PR / #638 | 缺陷修复随版本生效 | 上游无 cause `ClientException` 改 WARN 的策略未采用（计划边界：只去查询串） | WARN 等级/堆栈策略保持本地原样；无真实服务日志采集 | `git revert 67eba963` |
| B1c 提示词模板类加载器 | `8d089e10` | `rag/.../core/prompt/PromptTemplateLoader.java` 及本地测试构造；`aab0879dfafdf53f9347c50f163b82d93ce393f1` | 已合入 | 见 PR / #638 | 缺陷修复随版本生效 | 上游输入审核/Jev 测试构造改动（本地无对应文件） | 已在源码目录外以可执行 fat JAR 复现失败并验证修复；未覆盖其他类加载器容器 | `git revert aab0879d` |
| B1d 百炼内容审查拒收不计熔断 | `0dee51b9`（内容拒收部分，依赖 B1a） | `ModelClientErrorType`、`ModelClientException`、`UpstreamError`、`ModelRoutingExecutor`、`RoutingLLMService`；`b76a95b24d266da471dbb20a01c1d13619ea21bf` | 已合入 | 见 PR / #638 | 缺陷修复随版本生效 | 不改变重试次数、不新增跨供应商转发规则 | 无真实百炼拒收调用；已覆盖同步/流式/共用路由、连续拒收超阈值、既有失败计数不清零、普通故障熔断恢复、两种错误码、未知 400 不按文案归类 | `git revert b76a95b2` |
| B3 可选 JSON 输出字段 | `22493baa` | `framework/.../convention/ChatRequest.java`（`Boolean jsonOutput`）；`AbstractOpenAIStyleChatClient.buildRequestBody`；`ae1ec96d227e7628386a08d476436f2cd453ec32` | 已合入 | 见 PR / #638 | 仅编码契约，无调用方，未启用 | 未增加调用方、供应商配置层、默认模型变更或新重试 | 未做真实供应商调用；请求快照已覆盖 6 个客户端、同步/流式、unset/null/false 逐字节一致、true 仅新增 `response_format` | `git revert ae1ec96d` |
| B4 上下文裁剪收益与摘要提示 | `d3b54191`（裁剪决定）、`dec9a46b`（摘要提示 SQL）、`b6be55c2`（供应商相关摘要思考档） | 无代码提交；默认仍走现有压缩总开关与旧算法；`261208_agent_compaction_accumulative_facts.sql` 未执行 | 未集成 | 无合入变更 | 保持关闭（旧行为） | 新裁剪算法、摘要提示词更新、数据变更 | 缺长会话成本/上下文问题记录、固定回放集、模型凭据；`RAGENT_COMPACTION_REPLAY_SOURCE` 等未设置 | 无数据/行为变化；如需另开批次按计划 §B4 回放并留恢复步骤 |
| B5a JSON 调用 | `22493baa`（B3 仅提供契约） | 无调用方 | 未集成 | 无行为变化 | 保持关闭 | JSON 调用回退与兼容策略 | 缺真实模型凭据；未逐个命中主/降级候选验证参数接受、可解析与字段约束 | 无变更 |
| B5b 分类提示 | `2099d7c5` | 未实施 | 未集成 | 无行为变化 | 保持关闭 | 分类提示调整 | 未复现当前模型空分类，未决定采用 qwen4；缺当前模型/知识库/意图树对照环境 | 无变更 |
| B5c 多子问题 | `215395fa` | 未实施 | 未集成 | 无行为变化 | 保持关闭 | 多子问题候选保留/去重/排序 | 缺 PolyU 知识库、意图树、日期规则固定对照集与模型凭据 | 无变更 |
| B2 追踪迁移 | `74d04cf5`、`fc80f3d2`、`3634ca7d`、`efa25657` | 未移植，保留本地既有 trace | 未集成 | 无行为变化 | 保持关闭/暂缓 | 整套追踪迁移、分阶段检索 span | 未指出具体缺失调用并排除重复统计；未证明发送不影响首包/聊天结果 | 无变更 |
| B6 输入审核 | `1323e2c6` 等 | 另立项目，未实施 | 未集成 | 无行为变化 | 默认 `none` | 全部输入审核功能 | 未立项/未回放/未定阈值；不引入 Jev | 无变更 |
| B7 新供应商与可选功能 | `1fbb77d4`、`6497bcc1`、`a13efae6`、`efa66ac4`、`0449e344`、`68430ace`、`0da24bb0`、`1a91fc13`、`87885270`、`b6be55c2` 等 | 未移植，默认档位/模型/供应商不变 | 未集成 | 无行为变化 | 保持关闭/暂缓 | 新供应商、推理力度配置、技能常驻开关、Langfuse 健康检查文档；`0da24bb0` 默认候选变更不适用 | 无真实账号验证鉴权/端点/流式/思考参数/工具调用/坏响应/计费口径 | 无变更 |

## 3. 专项验收与实际应用运行（2026-12-16）

- **B1a 专项验收**：`./mvnw -pl infra-ai -am -Dtest=UpstreamErrorTest,ModelClientErrorBodyLeakTest,... test` 通过：`UpstreamErrorTest` 7 项、`ModelClientErrorBodyLeakTest` 7 项。覆盖 OpenAI 风格与百炼顶层错误码、非 JSON/空/畸形响应、超长与控制字符字段、同步/流式聊天、embedding、rerank、VLM 及共用路由；日志、异常链、对外异常消息均无回显标记，HTTP 状态分类不变。
- **B1d 专项验收**：同次运行 `RoutingLLMServiceContentRejectionTest` 3 项、`ModelRoutingExecutorTest` 10 项全部通过；覆盖同步、流式、共用路由、两种拒收码、连续拒收超过阈值仍可选、既有失败计数不被清零、普通故障按原阈值熔断与恢复、未知 400 不按文案归类。
- **实际应用运行**：`./mvnw -DskipTests package` 成功；使用本机既有 PG（127.0.0.1:5434/ragent）、Redis（127.0.0.1:6381）、MinIO（127.0.0.1:9000）、RocketMQ（127.0.0.1:9876）启动 `bootstrap-0.0.1-SNAPSHOT.jar`，设置 `SERVER_PORT=19090`、禁用本地未启动的 ES 关键词通道（`RAG_KEYWORD_TYPE=none`、`RAG_SEARCH_CHANNELS_KEYWORD_ENABLED=false`）；应用 9.455 秒启动成功（Tomcat 19090，context `/api/ragent`），MCP 未启动按现有 fail-soft 告警。请求 `GET /api/ragent/`、`/api/ragent/rag/settings/engine`、`/api/ragent/user/me?token=abc` 均返回 HTTP 200 与既有未登录业务 JSON（`code=A000001`）。未进行真实模型对话/真实上游凭据调用。

## 4. 与 #569 / #596 逐项对照

### 4.1 #596 收编的 22 笔上游提交

| 上游 SHA | 行为摘要 | window5 提交 | 当前 main 处置 | 依据 / 去向 |
|---|---|---|---|---|
| `b818b3be` | 清理构建产物、错位组件副本、脚手架 | `45e9c857` | 保留 | 本地无运行时变化；`frontend/@`、`harness`、`TESTING.md` 仍在，未做清理 |
| `1eb478c9` | 文档与过期注释清理 | `23208f3f` | 保留 | 本地文档自维护，不覆盖 |
| `4270ecb6` | 删除未用配置字段与 MySQL 旧脚本 | `42b587eb` | 保留 | 清理项；本地保留现有字段/备份脚本，不影响运行时 |
| `7fc651f0` | 注释历史叙述清理 | `d838bf6c` | 保留 | 无运行时变化 |
| `c1b9967b` | 系统设置只读接口迁 agent/改名 | `d9e678d2` | 保留 | 本地保留既有 `/rag/settings` 接口形态，不采用改名 |
| `c0cd9b8c` | 删除双引擎 Dashboard 文档 | `d7427805` | 保留 | 本地保留 `docs/dashboard-statistics.md` |
| `74d04cf5` | 上下文摘要模型调用接入追踪 | `ed873405` | 暂缓（B2） | 不导入上游整套追踪；无具体缺失调用证据 |
| `4d2bc127` | 迁移初始化数据与测评代码 | `6f1b5406` | 保留 | 计划 §8 不删除 `resources/initializer`，现有测试仍依赖 |
| `c0af436b` | 灌数与测评入口指向 ragenteval | `260be094` | 保留 | 本地无 `BitSchemaInitializer`，未迁移 |
| `1fbb77d4` | 接入混元与 Kimi 供应商 | `a75aca40` | 暂缓（B7） | 新供应商仅在显式配置与真实账号验证后考虑 |
| `6497bcc1` | 混元/Kimi 思考参数适配 | `c5183898` | 暂缓（B7） | 依赖 `1fbb77d4`，本地无对应实现 |
| `a13efae6` | 主 Agent 支持 `reasoning_effort` | `9b37d662` | 暂缓（B7） | 可选产品配置，默认路线不变 |
| `63694569` | 初始化脚本路径与提示修正 | `16138218` | 保留 | 本地无 `BitSchemaInitializer`，不适用 |
| `efa66ac4` | ZenMux 聚合网关支持 | `107d4100` | 暂缓（B7） | 本地无 ZenMux provider/formatter，默认档位不变 |
| `6e6d471d` | Jev 结构化判断模型 | `43b8ae22` | 保留 | 计划明确不引入 Jev，本轮未引入 |
| `aa19100d` | 历史工具结果裁剪占位后缀 | `7dd2d69b` | 暂缓（另列候选/B4） | 改变默认上下文提示文本，需单独评审 |
| `caac0fff` | 精排/回答上下文带文档名 | `d8fdc35d` | 保留 | PolyU 明确不将文档名放进上下文，保留本地约束 |
| `39050832` | 向量文本章节前缀单测 | `571bf5b1` | 保留 | 本地 `ChunkAssembler` 已有等价行为，仅测试候选 |
| `03c0d160` | 激活智能体只写 active 列 | `4b1a8386` | 暂缓（独立正确性候选） | 本地仍有同缺陷，建议单独立项修复，不随同步批量带入 |
| `6a485f4a` | 知识库工具交回资料原文 | `b828bc1f` | 暂缓（另列候选） | 产品行为/提示词与本地口径冲突，保留本地合成路径与 PolyU 提示词 |
| `0449e344` | ZenMux Claude/Gemini/GPT 与回复完整性校验 | `ca6a82e8` | 暂缓（B7/另列候选） | 供应商部分暂缓；回复完整性、缺工具结果状态属独立行为候选 |
| `fc80f3d2` | 检索分阶段追踪与模型降级 span | `139014a5` | 暂缓（B2） | 本地无 `KnowledgeSearchSpans`，整套追踪迁移暂缓 |

### 4.2 #596 本仓自建提交

| window5 提交 | 行为摘要 | 当前 main 处置 | 依据 / 去向 |
|---|---|---|---|
| `1d820fc5` | HttpClientConfigTest 适配守卫客户端 | 保留 | 仅 window5 分支测试依赖，当前 main 不改 |
| `3523a4f7` | 关态证明②同题同库检索回放 | 缺失 | 依赖 window5 检索路径，当前 main 未移植 |
| `b9b0c32b` | 关态证明①知识库工具关态快照 | 缺失 | 依赖 window5 作答路径，当前 main 未移植 |
| `e0874985` | 回放 harness 跨日比较 | 缺失 | 仅 window5 harness 内使用 |
| `6d277d8f` | 知识库作答形态开关 | 缺失 | 未移植；默认仍走本地合成路径，无新开关 |
| `72079b8d` | 资料原文渲染器围栏中和 | 缺失 | 本地无 `KnowledgeEvidenceRenderer`，未移植 |
| `848abf51` | idx 29 停止流程测试处置 | 缺失 | 依赖 window5 idx 29 代码，未移植 |
| `bf4a303e` | 种子内置助手两槽回合成口径 | 保留 | 不覆盖 PolyU 种子/提示词；本地数据未改 |
| `2fdb20f7` | 资料原文提示词稿与纪律条目对照表 | 保留 | 不覆盖 PolyU 提示词/种子；未执行数据变更 |
| `d4fab3f1` | 内置助手人设 md5 与快照注释 | 缺失 | window5 测试资产，未移植 |
| `175276d4` | 注释编号/过期引用清理 | 保留 | 无运行时变化，未逐字移植 |
| `240fe381` | 并行工具调用断言不比顺序 | 缺失 | 依赖未移植的回复完整性/工具执行路径 |
| `b6aef1b9` | 种子文末注释块现状化 | 保留 | 不覆盖 PolyU 种子；无运行时变化 |

### 4.3 #569 十三条硬要求与验收项

| # | 要求 | 处置 | 依据 |
|---|---|---|---|
| 1 | 22 笔按拓扑序 cherry-pick、保留源 SHA 尾注 | 缺失（不整窗合并） | 本轮按 B0 的 60 提交行为级清单处理，禁止整体重放 window5 |
| 2 | idx 27 以 `knowledge-answer-form` 开关收编 | 缺失 | 未移植；默认仍为本地合成路径，无该开关 |
| 3 | 两项关态证明 | 缺失 | 依赖未移植的 window5 检索/作答路径 |
| 4 | 围栏中和接入新渲染器、意图规则 | 缺失 | 本地无新渲染器；既有路径未改动 |
| 5 | `include-doc-name` 显式 false、证据闸门 0.40 | 保留 | 本地禁止文档名进上下文；检索与闸门未改 |
| 6 | 系统设置迁 agent 并改名 `/system/settings` | 保留 | 本地保留既有 `/rag/settings` 接口与权限清单 |
| 7 | 删除 `resources/initializer/**`、迁移 LiveTest | 保留 | 计划 §8 不删除初始化数据；现有测试入口仍可读 |
| 8 | 删除 `frontend/TESTING.md` 并改 W39 | 保留 | 本地文档/测试资产保持现状，未做清理 |
| 9 | idx 30 与 idx 27 分两笔提交 | 暂缓（B2） | idx 30 对应追踪迁移，归 B2 |
| 10 | idx 29 保留我方 4 行与语言中间件顺序 | 暂缓（B7） | 对应供应商/思考参数适配，未移植 |
| 11 | yaml 双解析与 Spotless | 保留 | 本轮未改 `application.yaml`，无需重跑 yaml 双解析 |
| 12 | 资料原文形态提示词稿与纪律条目对照表 | 保留 | 不覆盖 PolyU 提示词/种子，保留本地口径 |
| 13 | wire-points 与日报 MCP 过期表述更正 | 保留 | 本地无对应文档变更，未引入 |

**替代项：无。** 本轮没有用 window5 提交替换任何 #596 项；上游行为只按 `upstream-sync-20261216.md` 的 B0 清单逐项处置。

## 5. 旧票与下游阻塞处置

- **#569**：历史集成窗暂停重复派工；本轮不再整窗合并、不恢复 `resources/initializer` 删除、不切换默认作答形态。保留原票与子票（#570、#572–#576）谱系，未合入项按上表“暂缓/缺失/保留”处理，不作为新施工入口。
- **#596**：draft PR 保留作历史集成记录，不再作为合并入口；其上 33 笔提交与下游阻塞票按本节及上表对照，不能整体重复合并。
- **下游阻塞票**：
  - #617（`KnowledgeEvidenceRenderer` `strip()`）：当前 main 无 `KnowledgeEvidenceRenderer`，仍不具备修复前提；若另行立项资料原文渲染器再评估。
  - #618（span 写异常消息/上游响应体）：`infra-ai` 客户端错误体回显已由 B1a 处理；但 `KnowledgeSearchSpans` 与 `ModelRoutingExecutor` span 写入在 main 不存在（B2 暂缓），整票仍依赖追踪迁移立项。
  - #619（两个未用前端依赖）：当前 main 仍保留 `frontend/@/components/ui/progress.tsx`、`tabs.tsx`（引用这两个依赖），#619 所述“已无引用”前提不成立；清理方向另行处理。
  - #621（`agent.trace.enabled=true` 启动失败）：main 上既有缺陷，不依赖 #596 代码；可独立排期，但本轮不处理。
  - #608（`CitationContextEnricher` 缺陷）、#616（Anthropic usage 口径）：依赖 window5/U4 引入的代码，当前 main 不具备前提，继续暂缓。
  - #577（门轮准备 G1）：关联 window5 资料原文门轮，window5 暂停后保留冻结记录，不重开旧协议。
- **建议**：后续以本轮合入后的远端 `main` SHA 为新基线另开任务；B4/B5/B2/B6/B7 各自按重评条件独立立项，不互相阻塞。

## 6. 验证缺口与剩余风险

- 无真实模型/供应商凭据：B1a/B1d 的供应商错误码边界用本地 HTTP 与错误码单测验证；B3 只验证客户端编码；B4/B5 全部未回放。
- 应用运行验证使用本机既有中间件与禁用 ES 关键词通道的配置，未覆盖完整生产中间件拓扑、真实登录/对话流量和前端。
- 既有测试环境缺口：rag 模块在 `./mvnw test` 中有 38 个既有的缺 Redis（127.0.0.1:6381）上下文加载错误，与基线一致；本轮未新增失败。
- 本轮合入后的远端 `main` 将作为下一次核对的起点；继承 B2/B4/B5/B6/B7 与另列候选所有未决项。
