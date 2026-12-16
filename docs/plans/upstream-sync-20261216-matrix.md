# 上游行为同步 B0 清单（2026-12-16）

- 产品基线：`origin/main` `7ff44e2c5a5c4749002b8e57f330bcbe24b4dfd4`
- 上游目标：`d3b541916e93b3d710c8f174e62fc926940b57a2`（2026-12-16 查询 `refs/heads/main` 一致）
- 对照实现：`origin/feat/569-upstream-window5` `3df914411df1a8a6459549d0ba74da6d276a5877`
- 清单来源范围：`0f05a1565ea45ed5f9855ccf89ca2c81e4e03527..d3b541916e93b3d710c8f174e62fc926940b57a2`，共 60 个提交（前段 29 个至 `fc80f3d2`，后段 31 个）
- 生成日期：2026-12-16
- 状态：B1a/B1b/B1c/B1d/B3 已实现验证并合入本地 main；其余仅登记处置

## 1. B0 运行基线

- 工作区：原始工作区 `/Users/pp/Desktop/file/code/project/polyu-agent`（分支 `docs/readme-redesign-20261216`）未改动，保留未跟踪 `docs/plans/`；开发/验证在独立 worktree `/Users/pp/orca/workspaces/polyu-agent/pufferfish` 与临时基线 worktree 完成。`git worktree list` 已核对。
- 主线：`git fetch origin` 后 `origin/main` = `7ff44e2c5a5c4749002b8e57f330bcbe24b4dfd4`，与计划产品基线一致；本地 `main` 从该 SHA 开始逐批 fast-forward 合入。
- 工具版本：OpenJDK Temurin 21.0.12+8-LTS；Apache Maven 3.10.2（mvnw）；Node v26.15.0；npm 11.21.3；macOS 26.5 aarch64；locale zh_CN；TZ Asia/Shanghai。
- 配置来源：`bootstrap/src/main/resources/application.yaml`；rag 测试隔离覆盖 `rag/src/test/resources/application.yaml`（engine=workflow，PG 127.0.0.1:5434，Redis 127.0.0.1:6381）。
- 初始化版本/数据：`resources/initializer/bit-selection` 数据集存在（4 个知识库、69 篇文档、42 个意图、15 条示例问题、5 份技能；业务库约束 695 SPU/1420 SKU/8 订单/7 券）；未引入外部 `ragenteval` 仓库；`resources/regression` 仅 `README.md`。
- 实际候选顺序与开关（默认配置）：
  - `ragent.engine.type=agent`；`ai.chat.default-tier=standard`，`deep-thinking-tier=deep`。
  - fast=`[qwen-flash, qwen-plus]`（timeout 15000）；standard=`[minimaxm3, qwen-plus, deepseek-flash]`（timeout 120000）；deep=`[deepseek-flash]`（timeout 180000）。
  - `ragent.agent.trace.enabled=false`（capture-content=true）；`ragent.agent.audit.enabled=false`；`ragent.agent.tool-permission.enabled=false`；`ragent.agent.memory.summary-enabled=true`、`long-term-enabled=true`。
  - `rag.keyword.type=es`、`rag.vector.type=pg`、`rag.graph.type=none`、`rag.rerank.enabled=true`、`rag.classifier.enabled=false`、`rag.calendar.enabled=false`、`rag.news.enabled=false`、`share.enabled=true`、`ragent.registration.enabled=false`、`ragent.anonymous.enabled=false`。
- 基线自动化检查（基线 SHA 7ff44e2c，独立 worktree）：
  - `./mvnw test` 失败在 `rag`：framework 36/36 通过；infra-ai 34/34 通过；system 211 项（15 跳过：`UserServiceImplDeleteIntegrationTest` 4、`AccountDeletionCascadeIntegrationTest` 11，均因缺外部中间件）；rag 1179 项（38 errors、2 skipped），错误均为缺少本机 Redis 127.0.0.1:6381 导致 Spring 上下文加载失败（`RagentCoreApplicationTests` 1、`InvoiceIndexDocumentTests` 3、`NewsQueryServiceTests` 23、`SimpleIntentClassifierTests` 2、`SiliconFlowEmbeddingServiceTests` 1、`MultiQuestionRewriteServiceTests` 1、`QueryRewriteTests` 5、`ConversationMessageServiceTests` 1、`MilvusCollectionTests` 1）；agent/bootstrap/mcp-server 因 rag 失败 SKIPPED。
  - 依赖条件跳过的测试（未设置环境变量）：`AgentCompactionReplayLiveTest`（`RAGENT_COMPACTION_REPLAY_SOURCE`）、`AgentConversationSummarizerLiveTest`（`RAGENT_LIVE_SUMMARY_TEST`）、`AgentMemoryDatabaseTest`（`RAGENT_LIVE_MEMORY_TEST`）、`AgentToolCallAuditReplayTest`（`RAGENT_AUDIT_REPLAY`）、`WebSearchChannelLiveTest`（`YDC_API_KEY`）等。
  - `./mvnw -DskipTests package`：BUILD SUCCESS（13.154 s），产出 `bootstrap/target/bootstrap-0.0.1-SNAPSHOT.jar`。
  - 服务/凭据现状：127.0.0.1 的 PG(5432/5434)、Redis(6379/6381) 未监听；`BAILIAN_API_KEY`/`DEEPSEEK_API_KEY`/`MINIMAX_API_KEY`/`SILICONFLOW_API_KEY`/`OPENAI_API_KEY` 均未设置；Docker daemon 未运行。因此涉及真实模型/知识库/数据库的回放项在 B0 标为阻断（见 §5）。
- 最终状态复跑（main + docs 分支代码，全部 B1a/B1b/B1c/B1d/B3 合入后）：
  - `./mvnw test -fae`：framework 41/41 通过、infra-ai 59/59 通过、system 211 项（15 跳过）、mcp-server 56/56 通过；rag 1185 项（0 failures、38 个与基线完全相同的环境错误、2 skipped），错误清单与基线逐类一致（缺 Redis 127.0.0.1:6381 导致的上下文加载失败），未新增失败；agent/bootstrap 因 rag 依赖失败 SKIPPED（本轮未改这两个模块业务代码）。
  - `./mvnw -DskipTests package`：BUILD SUCCESS（13.191 s）。

## 2. 全量清单

处置取值：已有等价、待修复、待回放、暂缓、不适用、已被后续取代（无此类行）。目标实现/基线位置列统一以 `7ff44e2c` 标注 PolyU 基线 SHA。

| # | 完整上游 SHA | 行为 | 目标实现 | PolyU 基线 SHA 与代码/测试位置 | 差异 | 处置 | 批次 | 证据 | 重评条件 |
|---|---|---|---|---|---|---|---|---|---|
| 1 | `b818b3be460245faad9a645048c4da69daf9ed8c` | 清理前端构建产物、错位的 @/ 组件副本与一次性脚手架 | 无运行时目标实现 | 7ff44e2c: frontend/@、frontend/fcheck.mjs、frontend/harness 仍存在；仅清理项 | 无运行时行为 | 不适用 | 未列入 | B0 静态核对；无合入变更 | 独立前端清理需求 |
| 2 | `1eb478c9c3342ea8f31e70828c224ad6569abeaf` | 修正过期 README/docs/assets 图片并更新 application.yaml 过期注释 | 无运行时目标实现（仅文档与注释） | 7ff44e2c: docs/ 与 README 自维护；application.yaml 图谱注释保留本地口径 | 仅文档与注释 | 不适用 | 未列入 | B0 静态核对；无合入变更 | 文档单独维护 |
| 3 | `4270ecb610195b39c0704f64c58e996c8df61223` | 删除未使用的 GuidanceProperties 字段、初始化器无用方法与 MySQL 旧脚本 | 无运行时行为变化 | 7ff44e2c: rag/.../GuidanceProperties.java:38-44；resources/database/backups/schema_table.sql | 清理项；本地仍保留 ambiguityScoreRatio/ambiguityMargin 与 MySQL backups | 不适用 | 未列入 | B0 静态核对；无合入变更 | 若做独立清理再评估 |
| 4 | `7fc651f09b2e87f66e3d3c50579b7b0dac127c8d` | 清理注释中的历史叙述 | 无 | 7ff44e2c: 无运行时行为差异 | 仅注释/测试文案 | 不适用 | 未列入 | B0 静态核对；无合入变更 | 不适用 |
| 5 | `40285aa84a0b2dfcce74f98605648090617a0703` | 停止跟踪 .claude/settings.local.json | 无 | 7ff44e2c: git ls-files .claude 为空 | 本地未跟踪 .claude | 已有等价 | 未列入 | B0 静态核对；本地已有实现/未跟踪状态，无合入变更 | 不适用 |
| 6 | `c1b9967b11d9a29f5375ed793faec4daadd3e0c5` | 优化主 Agent 配置与系统配置只读接口（SystemSettingsController + 前端） | 无对应实现 | 7ff44e2c: rag/.../RAGSettingsController.java；无 SystemSettingsController | 本地仅有 RAGSettingsController，接口形态/前端页面不同 | 不适用 | 未列入 | B0 静态核对；无合入变更 | 另列为独立产品/前端需求 |
| 7 | `c0cd9b8c200ea03c97f26fadfc48c265cfddba4b` | 删除双引擎 Dashboard 文档 | 无 | 7ff44e2c: docs/dashboard-statistics.md 存在 | 仅文档；本地保留 docs/dashboard-statistics.md | 不适用 | 未列入 | B0 静态核对；无合入变更 | 文档单独维护 |
| 8 | `74d04cf5975f3a9c0bd4243f28b8cbc38fe0d7c0` | 上下文摘要模型调用接入链路追踪（AgentSummaryTracer 等） | B2 暂缓；无对应实现 | 7ff44e2c: agent/src/main/java/.../agent/trace 无 AgentSummaryTracer | 本地无 AgentSummaryTracer；追踪迁移整套暂缓 | 暂缓 | B2 | B0 核对；处置与重评条件见 §5；无合入变更 | 先指出具体缺失调用并排除重复统计后单独立项 |
| 9 | `59c9719f51d62a7ae78115959e6745bbefe08fa2` | 比特严选售后窗口按自然日计算并给截止日期 | 无对应模块 | 7ff44e2c: mcp-server 仅 polyu 查询工具；无 Bit*Executor | 本地 mcp-server 无比特严选执行器/业务库 | 不适用 | 未列入 | B0 静态核对；无合入变更 | 如引入该业务域另列 |
| 10 | `08d57d84c565d2e402a78567013eadda9a609506` | 补充比特严选工具能力边界与用券说明 | 无对应模块 | 7ff44e2c: 无 Bit*Executor | 本地无比特严选工具 | 不适用 | 未列入 | B0 静态核对；无合入变更 | 同上 |
| 11 | `2a84543cd33c48b4c39bc8293c9b6c504c66c8cb` | 比特严选日期计算与展示固定 Asia/Shanghai | 无对应模块 | 7ff44e2c: 无 Bit*Executor | 本地无比特严选工具 | 不适用 | 未列入 | B0 静态核对；无合入变更 | 同上 |
| 12 | `4d2bc127505e9fa6a6c73f871a26e5600fb0123f` | 迁移初始化数据和测评相关代码（删除 resources/initializer 225 文件并改入口） | 不迁移；保留 resources/initializer | 7ff44e2c: resources/initializer/** 存在且被测试/初始化器引用；resources/regression 仅 README | 计划 §8 禁止删除初始化数据；现有 AgentConversationSummarizerLiveTest 直接读取 resources/initializer/bit-selection/prompts | 不适用 | 未列入 | B0 静态核对；无合入变更 | 外部 ragenteval 仓库固定版本、证明新环境/恢复/测试不依赖后再单独变更 |
| 13 | `c0af436bbbd5d253d133c4d3aba2515f78c14726` | 灌数与测评入口改指向 ragenteval | 无对应实现 | 7ff44e2c: 无 BitSchemaInitializer；AgentConversationSummarizerLiveTest 仍读本地提示词 | 依赖初始化迁移与 BitSchemaInitializer（本地无） | 不适用 | 未列入 | B0 静态核对；无合入变更 | 随初始化迁移另立变更 |
| 14 | `1fbb77d463138a1441de73e3d670a2b1f099f791` | 接入腾讯云混元与月之暗面 Kimi 供应商 | B7 暂缓；无对应实现 | 7ff44e2c: infra-ai/.../enums/ModelProvider.java 无对应枚举；bootstrap application.yaml 无对应 provider | 本地 ModelProvider/application.yaml 无 hunyuan/kimi | 暂缓 | B7 | B0 核对；处置与重评条件见 §5；无合入变更 | 显式配置且真实账号验证鉴权/端点/流式/工具/计费后 |
| 15 | `6497bcc14105baf78d08640d9c853b3c6f2fc8b7` | 主 Agent、摘要与长期记忆适配混元和 Kimi 思考参数 | B7 暂缓；无对应实现 | 7ff44e2c: AgentEngineConfiguration 仅 DeepSeekFormatter 分支 | 依赖 1fbb77d4 两家供应商；本地无对应适配 | 暂缓 | B7 | B0 核对；处置与重评条件见 §5；无合入变更 | 随供应商接入且真实调用验证后 |
| 16 | `a13efae64dc69b16180767bcf52377fd10c9c65a` | 主 Agent 支持配置 reasoning_effort | B7 暂缓；无配置项 | 7ff44e2c: grep reasoning_effort 仅 trace/AgentMemoryJudge 使用固定 low，无配置项 | 本地 AgentProperties/application.yaml 无该配置；属可选产品配置 | 暂缓 | B7 | B0 核对；处置与重评条件见 §5；无合入变更 | 显式需求与真实供应商验证后 |
| 17 | `636945693c0f93e9953ec746d2970d01b2222c69` | 修正初始化脚本路径与提示信息（.gitattributes/测试/BitSchemaInitializer） | 无对应实现 | 7ff44e2c: 无 BitSchemaInitializer | 本地 BitSchemaInitializer 不存在且初始化未迁移 | 不适用 | 未列入 | B0 静态核对；无合入变更 | 随初始化/业务域另列 |
| 18 | `efa66ac473ecb892144560a156e804d616850cab` | 新增 ZenMux 聚合网关支持及请求适配器 | B7 暂缓；无对应实现 | 7ff44e2c: 无 ZenMuxFormatter/ZENMUX 枚举 | 本地无 ZenMux provider/formatter | 暂缓 | B7 | B0 核对；处置与重评条件见 §5；无合入变更 | 显式配置、真实账号验证后单独立项 |
| 19 | `6e6d471dffdba5fe8b5fa4504175a218ba4836bd` | 新增 Jev 结构化判断模型及相关支持 | 不引入 Jev | 7ff44e2c: 无 Jev* 文件/依赖 | 计划 B1 明确不引入 Jev；本地无 infra-ai/jev 与 Jev 意图分类 | 不适用 | 未列入 | B0 静态核对；无合入变更 | 如另立项需评估新增 SDK 与依赖 |
| 20 | `d8b1cfc1b80a7383aa7c92fa93dcfd906f3f94e6` | 优化订单查询工具支持按月查询并更新描述 | 无对应模块 | 7ff44e2c: 无 BitOrder*Executor / OrderMapper | 本地无比特严选订单域 | 不适用 | 未列入 | B0 静态核对；无合入变更 | 如引入该业务域另列 |
| 21 | `aa19100de6d69c25c709669b844cca0819b81e4f` | 历史工具结果裁剪占位后缀改为「，需要时可重新调用」 | B4/候选；本地占位固定后缀 ] | 7ff44e2c: agent/.../AgentContextTrimmer.java:48-54 EVICTED_SUFFIX=] | 默认上下文提示词文本变化，影响默认裁剪路径 | 暂缓 | 另列候选 | B0 核对；处置与重评条件见 §5；无合入变更 | 完成默认行为/回放评估后单独立项 |
| 22 | `caac0fff82ba93a59e794fd2d5e3d85bd9e0a3c8` | 精排与回答上下文带文档名（含开关与后处理顺序） | 不适用；现有实现冲突 | 7ff44e2c: rag/.../DefaultContextFormatter.java:202；DefaultContextFormatterTest.java:40,105-109 | PolyU 明确禁止文档名进上下文（DefaultContextFormatterTest 断言），来源列表自维护 | 不适用 | 未列入 | B0 静态核对；无合入变更 | 若改变来源/文档名政策需产品评审 |
| 23 | `39050832bdc0f0dc283fc96ddf50c998cde2459b` | 补充向量文本章节前缀单测 | 已有等价（行为在本地 ChunkAssembler） | 7ff44e2c: rag/.../ChunkAssembler.java:90-105 | 上游仅新增测试；本地已有相同章节前缀逻辑但无该测试文件 | 已有等价 | 未列入 | B0 静态核对；本地已有实现/未跟踪状态，无合入变更 | 无需重评 |
| 24 | `896390dc0668fb175dd054bc7a49f2fabf59bec4` | 售后单查询结果附带状态说明 | 无对应模块 | 7ff44e2c: 无 BitAfterSale*Executor | 本地无比特严选售后域 | 不适用 | 未列入 | B0 静态核对；无合入变更 | 如引入该业务域另列 |
| 25 | `03c0d160ab526844a1c35cef87f781990f7949f3` | 激活智能体只写 active 列，避免整行写回覆盖并发修改 | 独立正确性缺陷候选；本地存在同缺陷 | 7ff44e2c: rag/.../AgentProfileAdminServiceImpl.java:205-215 updateById(target) | 本地 activate 仍 mustLoad 后 target.setActive(1)+updateById(target)；按计划另列候选未移植 | 暂缓 | 另列候选 | B0 核对；处置与重评条件见 §5；无合入变更 | 单独立项评审修复（只写 id+active，补并发回归测试） |
| 26 | `6a485f4a8afe0b8d1517fff2668711502edc6b2d` | 知识库工具交回资料原文由主 Agent 读后作答（含证据渲染器/升级 SQL） | 现有实现冲突；未移植 | 7ff44e2c: rag/.../KnowledgeSearchFacade.java:90-142；agent/.../KnowledgeSearchTool.java | 本地 KnowledgeSearchFacade 仍合成答案并执行引用/来源口径，提示词与种子数据为 PolyU 自维护 | 暂缓 | 另列候选 | B0 核对；处置与重评条件见 §5；无合入变更 | 产品决定采用资料原文方案并完成问答复核/回放后 |
| 27 | `a6798e2eb80842d7c4f17488db6bb3c6e79f5e85` | 订单、购物车与售后结果补足易误读信息 | 无对应模块 | 7ff44e2c: 无 Bit*Executor | 本地无比特严选交易域 | 不适用 | 未列入 | B0 静态核对；无合入变更 | 如引入该业务域另列 |
| 28 | `0449e344d31e7c2210ca12ac2f7754da9b568368` | 接入 ZenMux Claude/Gemini/GPT；所有供应商校验回复完整性；缺工具结果补状态；摘要素材清理；追踪 | B7 暂缓；早期行为另列候选 | 7ff44e2c: AgentEngineConfiguration.java 仅 OpenAIChatModel；无 AnthropicMessagesChatModel/OpenAIStreamCompletionTransport/AgentMissingToolResults | 本地无 ZenMux/Anthropic 适配；回复完整性校验与缺工具结果修复属独立正确性/行为候选，本轮不自动移植 | 暂缓 | B7/另列候选 | B0 核对；处置与重评条件见 §5；无合入变更 | 供应商部分按 B7；回复完整性/状态修复单独立项并验证现有模型 |
| 29 | `fc80f3d2d1614c92ea7ed12e19333bea834b74f6` | 知识库检索分阶段追踪、阶段失败标 ERROR、模型降级 WARNING（含 ModelRoutingExecutor/线程池改动） | B2 暂缓 | 7ff44e2c: 无 KnowledgeSearchSpans；ModelRoutingExecutor 无 span 标记 | 本地无 KnowledgeSearchSpans/分阶段追踪；计划明确整套追踪迁移暂缓 | 暂缓 | B2 | B0 核对；处置与重评条件见 §5；无合入变更 | 有具体缺失调用证据、排除重复统计、证明不进入首包等待路径后 |
| 30 | `0dee51b9679c13358056356d1f1ec7af8485906d` | 上游错误体只记错误码；百炼内容审查拒收不计熔断 | B1a/B1d 已修复并合入 | 7ff44e2c: infra-ai/.../chat/AbstractOpenAIStyleChatClient.java:129-137,205-214；infra-ai/.../embedding/AbstractOpenAIStyleEmbeddingClient.java:147-155；infra-ai/.../rerank/BaiLianRerankClient.java:117-125；infra-ai/.../vlm/RoutingVlmService.java:84-91；infra-ai/.../http/HttpResponseHelper.java:42；infra-ai/.../model/ModelRoutingExecutor.java:86-88；infra-ai/.../chat/RoutingLLMService.java:159-163 | 本地无 JevClient；UpstreamError/错误读取 4 类客户端 + 同步/流式/共用路由已适配 | 待修复 | B1a/B1d | 已合入 b3deafed（B1a）、b76a95b2（B1d）；测试 UpstreamErrorTest、ModelClientErrorBodyLeakTest、RoutingLLMServiceContentRejectionTest、ModelRoutingExecutorTest；合并后回归测试见各批记录 | 已解决（后续回归由相关测试守护） |
| 31 | `fa783bc4ca530da3f40cba479b1f0e061f329e58` | 无 cause ClientException 单行 WARN；异常日志 URL 去查询串 | B1b 已修复并合入（仅 URL 部分） | 7ff44e2c: framework/.../web/GlobalExceptionHandler.java:103,112,179-182 | 本地 GlobalExceptionHandler.getUrl 已去查询串；按计划边界保留原 ERROR/堆栈，不改 WARN 等级 | 待修复 | B1b | 已合入 67eba963；新增 GlobalExceptionHandlerTest(5)；合并后回归测试见各批记录 | 已解决；WARN 等级变更不采用（如另议单独立项） |
| 32 | `1323e2c66631dba7cd56c4c8bbf8dc1b2fec9c0f` | 提问入口用户输入审核（拒绝/故障不进 Agent） | B6 另立项目；本地无对应实现 | 7ff44e2c: 无 AgentInputGuard/InputRiskDetector | 本地无 AgentInputGuard/InputGuard 配置；本轮不实施 | 暂缓 | B6 | B0 核对；处置与重评条件见 §5；无合入变更 | 另立项评审，默认 none，与 B3 解耦 |
| 33 | `3f76094b8259043de63899890eb6e3e9141761a8` | 输入审核新增 Jev 判定 | B6 另立项目；本地无对应实现 | 7ff44e2c: 无 Jev/InputGuard | 依赖 Jev 与输入审核，本轮不实施 | 暂缓 | B6 | B0 核对；处置与重评条件见 §5；无合入变更 | B6 立项时评估，不引入 Jev 除非另行决策 |
| 34 | `baf838865ec52be832f8051782c639b5b720d3aa` | LangFuse 运行 trace 补入口审核节点 | B6/B2 暂缓；本地无对应实现 | 7ff44e2c: 无 AgentInputReviewContext | 依赖输入审核节点；本轮不实施 | 暂缓 | B6/B2 | B0 核对；处置与重评条件见 §5；无合入变更 | 随 B6/B2 另立项 |
| 35 | `f40faeee9c7729a15fc63aef0c8daf2aeaf96b3c` | 精简检索上下文和改写接口（内部重构） | 不适用（无实际调用依赖） | 7ff44e2c: 本地检索/改写接口独立 | 计划 B5 明确没有实际调用依赖不移植，不替换现有检索链 | 不适用 | 未列入 | B0 静态核对；无合入变更 | 如未来有实际调用依赖再评估 |
| 36 | `3634ca7d1fcc2d63e7ec9c2ed5c37b1a0077d83f` | 记录模型调用及 Token 用量（ModelGenerationSpans 等） | B2 暂缓；本地无对应实现 | 7ff44e2c: 无 infra-ai/.../infra/trace | 本地 infra-ai 无 trace 包与 ModelGenerationSpans | 暂缓 | B2 | B0 核对；处置与重评条件见 §5；无合入变更 | 先记录当前 span/用量字段/关闭网络活动并指出具体缺口 |
| 37 | `efa2565735af6a02bc40b434930529834af0d3b8` | 补齐 Langfuse 用量和知识库检索追踪 | B2 暂缓；本地无对应实现 | 7ff44e2c: 无 AgentIdentitySpanProcessor/AgentMemoryJudgeTracer 等 | 依赖追踪基础设施与分阶段检索追踪 | 暂缓 | B2 | B0 核对；处置与重评条件见 §5；无合入变更 | 同上；目标固定不移动 |
| 38 | `215395fa62aa9fb7ecbe4ee6501352f0c5e52c06` | 按子问题独立保留意图候选 | B5c 待回放；未移植 | 7ff44e2c: IntentResolver/DefaultIntentClassifier 现状；无真实凭据与对照环境（环境检查见下） | 默认关闭；保留旧路径，需 PolyU 知识库/意图树/日期对照集回放 | 待回放 | B5c | B0 核对：前置条件缺失，阻断证据见 §5；无合入变更 | 具备真实模型、知识库与固定对照集，独立比较候选保留/去重/排序/召回/预算后 |
| 39 | `5649eb195c9a5e0e06067fd827ae6f909b156c2c` | 购物车回执写明本商品件数；工单不补用户未说过排查 | 无对应模块 | 7ff44e2c: 无 BitCartUpdate/BitTicketSubmit | 本地无比特严选交易域 | 不适用 | 未列入 | B0 静态核对；无合入变更 | 如引入该业务域另列 |
| 40 | `dd197d83f5ca8ecad2509cc8f49a8d29eaf84cf5` | 输入审核提示放行规则咨询与本人业务办理，补误拦回放 | B6 另立项目；本地无对应实现 | 7ff44e2c: 无 input-risk-review.st | 本轮不实施输入审核 | 暂缓 | B6 | B0 核对；处置与重评条件见 §5；无合入变更 | 随 B6 立项评审 |
| 41 | `567a1245bbf5391e4298059cf7d8d287c13a920e` | 输入审核改用 standard 档模型并补回放用例 | B6 另立项目；本地无对应实现 | 7ff44e2c: 无 LlmInputRiskDetector | 本轮不实施 | 暂缓 | B6 | B0 核对；处置与重评条件见 §5；无合入变更 | 随 B6 立项评审 |
| 42 | `68430aced4312c07b837f4ce77d00b299a9af45f` | 新增技能常驻开关供测评对照组 | B7 暂缓；未实现 | 7ff44e2c: 无 AgentSkillMaskingMiddleware/ResidentSkillPrompt | 仅对照实验用途，不进入默认路线 | 暂缓 | B7 | B0 核对；处置与重评条件见 §5；无合入变更 | 有明确对照实验需求时纳入 |
| 43 | `d5531f4182a8923328fd76c003b0e85e76b0081f` | 商品搜索截断时抬头报总款数并注明其余未列出 | 无对应模块 | 7ff44e2c: 无 BitProductSearchMcpExecutor | 本地无比特严选商品搜索域 | 不适用 | 未列入 | B0 静态核对；无合入变更 | 如引入该业务域另列 |
| 44 | `8d089e103d9e69aaba950c55b8332134260ca384` | 提示词模板改用本类类加载器读取 | B1c 已修复并合入 | 7ff44e2c: rag/.../core/prompt/PromptTemplateLoader.java:37,116-119；各测试 new PromptTemplateLoader(new DefaultResourceLoader()) | 本地 PromptTemplateLoader 已去 ResourceLoader，改用 ClassPathResource(ClassLoader)；测试构造同步更新 | 待修复 | B1c | 已合入 aab0879d；基线可执行 JAR 源码外探针失败→修复后 LOADED；PromptTemplateLoaderTest(6)；合并后回归测试见各批记录 | 已解决（fat JAR 探针与单测守护） |
| 45 | `0da24bb0bfc27c9d8ddd5dd5da921c726196a6e0` | 精简模型候选，standard 档首选换 qwen4-35b-a3b | 不适用（修改默认候选不属于同步范围） | 7ff44e2c: bootstrap application.yaml ai.chat.tiers.standard | 本地标准档保持 minimaxm3→qwen-plus→deepseek-flash | 不适用 | 未列入 | B0 静态核对；无合入变更 | 产品/评测另议，不随同步变更 |
| 46 | `22493baa1dd6d2601fca82a7f4feb445479ee9a8` | ChatRequest 新增 jsonOutput，true 时发送 response_format | B3 已实现并合入 | 7ff44e2c: framework/.../convention/ChatRequest.java:112；infra-ai/.../chat/AbstractOpenAIStyleChatClient.java:278-280 | framework ChatRequest + AbstractOpenAIStyleChatClient 已加可空 Boolean 与条件写入；无调用方 | 待修复 | B3 | 已合入 ae1ec96d；ChatRequestJsonOutputTest(5)，infra-ai 59 项通过；合并后回归测试见各批记录 | 已解决；真实供应商兼容性待 B5a 回放 |
| 47 | `fd7523c62475dbd4c173157984200b26b34196b0` | 输入审核开启 JSON 输出模式并放宽输出上限 300 | B6 另立项目；本地无对应实现 | 7ff44e2c: 无 LlmInputRiskDetector | B3 仅提供请求契约，未启用输入审核调用方 | 暂缓 | B6 | B0 核对；处置与重评条件见 §5；无合入变更 | 随 B6 立项；仅实际使用 JSON 时依赖 B3 |
| 48 | `ac2e6f24b2799a6a65ac811e44d995a2a69550d1` | 输入审核提示放行替他人询问/办理，拦冒名与绕过验证 | B6 另立项目；本地无对应实现 | 7ff44e2c: 无 input-risk-review.st | 本轮不实施 | 暂缓 | B6 | B0 核对；处置与重评条件见 §5；无合入变更 | 随 B6 立项评审 |
| 49 | `2099d7c58aec2b553b789e934f8f1909856ed0e5` | 意图识别说准关键实体并开启 JSON 输出模式 | B5b 待回放；未移植 | 7ff44e2c: DefaultIntentClassifier.java / prompt/intent-classifier.st；无真实凭据与固定对照集 | 仅当前模型复现同类空分类或决定采用 qwen4 时试验；不因移植换模型；默认关闭 | 待回放 | B5b | B0 核对：前置条件缺失，阻断证据见 §5；无合入变更 | 当前模型复现空分类或决定采用 qwen4，且完成分类回放（空/错/漏分）后 |
| 50 | `6e717c6e5c41c9f46e52ed1a5b3f45ad807c1549` | 商品搜索 keyword 说明改整串包含匹配 | 无对应模块 | 7ff44e2c: 无 BitProductSearchMcpExecutor | 本地无比特严选商品搜索域 | 不适用 | 未列入 | B0 静态核对；无合入变更 | 如引入该业务域另列 |
| 51 | `907dffbb12a58dab84594047fa0293eccad34aa1` | 提示词配置知识库工具改名「知识库工具声明」，帮助文案按调用链写准；种子数据注释 | 已有等价（名称/注释）；文案差异不移植 | 7ff44e2c: AgentPromptSlot.java:49；resources/database/init_data_pg.sql:92；KnowledgeSearchFacade.java:90 | 本地 AgentPromptSlot.KNOWLEDGE_TOOL_DESCRIPTION 已叫「知识库工具声明」，init_data_pg.sql 注释同名；本地知识库工具仍合成答案，帮助文案/KB_ANSWER 作用域不同 | 已有等价 | 未列入 | B0 静态核对；本地已有实现/未跟踪状态，无合入变更 | 若产品改用资料原文方案随 6a485f4a 一起评审 |
| 52 | `b09f0ad486d3f088523319141fa4933fd66dd1b1` | 下单/支付确认卡批准前显示商品、金额、收货信息（含 MCP 预览协议扩展） | 无对应业务域；确认卡预览未实现 | 7ff44e2c: agent/.../confirm/AgentConfirmDenialMiddleware.java；无 AgentConfirmPreviews/McpToolProxy 预览 | 本地有确认卡基础设施但无比特严选订单/支付工具与预览；属独立产品功能 | 不适用 | 未列入 | B0 静态核对；无合入变更 | 如另建确认卡预览需求单独立项 |
| 53 | `ac855aa2978ffece01c03150b48148b6692a8319` | 下单确认卡没用券时写明「优惠券：未使用」 | 无对应模块 | 7ff44e2c: 无 BitOrderCreateMcpExecutor | 本地无比特严选下单域 | 不适用 | 未列入 | B0 静态核对；无合入变更 | 如引入该业务域另列 |
| 54 | `1a91fc13c273cad1ba439f4cbe344b6eb7fdef5b` | Langfuse README 说明 web/worker 无健康检查，就绪看 /api/public/health | B7 暂缓（仅文档） | 7ff44e2c: resources/docker/langfuse/README.md；compose 中 web/worker 无 healthcheck | 本地 README 仍写「六个容器全部 healthy」；同一 compose 栈可另行核对后更新 | 暂缓 | B7 | B0 核对；处置与重评条件见 §5；无合入变更 | 运维文档单独核对，不进入默认路线 |
| 55 | `ad846a771b4e678e2b85efc3a3b541f0ceaa5713` | 收货地址截断时注明「（后续地址已隐藏）」 | 无对应模块 | 7ff44e2c: 无 BitToolSupport | 本地无比特严选地址/收货域 | 不适用 | 未列入 | B0 静态核对；无合入变更 | 如引入该业务域另列 |
| 56 | `dec9a46b9cc6b54142aef40acc688a7a77c152bd` | 内置压缩提示词区分改口覆写与事实累加（init_data_pg.sql + 升级 SQL） | B4 待回放；未执行 | 7ff44e2c: resources/initializer/bit-selection/prompts/context-compaction.txt 与 init_data_pg.sql；未执行 resources/database/upgrades/v2.0.0/261208_agent_compaction_accumulative_facts.sql | 属数据/提示词变更，不是代码提交；摘要内容与裁剪决定分开，需回放证明更准确且费用可接受 | 待回放 | B4 | B0 核对：前置条件缺失，阻断证据见 §5；无合入变更 | 隔离环境具备摘要回放集/凭据，回放证明更准确且费用可接受；执行前备份旧行与恢复方案 |
| 57 | `8788527016b8de57a610e24d4178599206ceb67f` | 接入智谱 GLM 与 MiniMax（Agent formatter/思考参数/配置） | 部分已有等价（MiniMax）；未移植 | 7ff44e2c: infra-ai/.../chat/MiniMaxChatClient.java；ModelProvider.java:56-60；无 ZHIPU/MiniMaxReasoningFormatter | 本地已有 ModelProvider.MINIMAX、MiniMaxChatClient、application.yaml minimax provider（standard 首选 minimaxm3）；缺少 zhipu 与 agent 侧 MiniMaxReasoningFormatter | 暂缓 | B7 | B0 核对；处置与重评条件见 §5；无合入变更 | 按 B7 只保留本地缺少的协议差异，不建第二套同名枚举/客户端/Bean；真实账号验证后 |
| 58 | `b6be55c2a4f19100d6f01a835d30d17334b4543e` | 压缩摘要对 ZenMux 上游压到最低思考档 | B7/B4 暂缓；未移植 | 7ff44e2c: AgentConversationSummarizer.java；无 ZenMux | 依赖 ZenMux 供应商未接入；摘要思考参数调整需真实回放 | 暂缓 | B7/B4 | B0 核对；处置与重评条件见 §5；无合入变更 | 随 ZenMux 接入与 B4 回放评估后 |
| 59 | `5be1ef56197a493824851ef7b40ba617df163ba7` | 入口审核放行时把审核模型调用补记到 input_guard 下 | B6/B2 暂缓；本地无对应实现 | 7ff44e2c: 无 AgentInputGuard/ModelGenerationSpans | 依赖输入审核与追踪基础设施 | 暂缓 | B6/B2 | B0 核对；处置与重评条件见 §5；无合入变更 | 随 B6/B2 另立项 |
| 60 | `d3b541916e93b3d710c8f174e62fc926940b57a2` | 上下文裁剪按收益动手，裁剪够用时不压缩（三项判断/新算法开关） | B4 待回放；未移植 | 7ff44e2c: agent/.../AgentContextCompactionMiddleware.java / AgentContextTrimmer.java / AgentMemoryProperties.java；RAGENT_COMPACTION_REPLAY_SOURCE 未设置 | 默认关闭新算法；保持现有压缩总开关优先与旧路径；缺少成本/上下文问题记录与回放集 | 待回放 | B4 | B0 核对：前置条件缺失，阻断证据见 §5；无合入变更 | 记录长会话成本/上下文问题，具备隔离回放集与凭据，验证收益边界/摘要次数/费用/关键事实后默认关闭合入 |

## 3. 双向差集与混合提交核对

- `git rev-list --reverse 0f05a156..d3b54191` 返回 60 个完整 SHA；清单来源集合去重后 60 个。
- 缺失来源：0 个；额外来源：0 个（脚本按集合与顺序逐项断言通过）。
- 混合提交已按行为拆分核对：
  - `0dee51b9`：拆为 B1a 错误体安全摘要（含本地 4 类实际客户端：chat 同步/流式、embedding、rerank、VLM）与 B1d 百炼内容拒收分类/熔断豁免；上游 `JevClient` 改动因本地无 Jev 不适用；`HttpResponseHelper.readBody` 删除已同步。
  - `fa783bc4`：仅采用日志 URL 去查询串（B1b）；无 cause `ClientException` 改单行 WARN 与计划 B1b 边界冲突，未采用，保留本地 ERROR/堆栈策略。
  - `8d089e10`：采用 `PromptTemplateLoader` 类加载器修复及本地测试构造更新；上游对输入审核/Jev 测试的构造改动本地无对应文件。
  - `22493baa`：完整采用 B3 请求字段与条件编码；未增加调用方。
  - `87885270`：本地已有 MiniMax 枚举/客户端/provider 配置，不重复引入；智谱 GLM 与 Agent 侧 MiniMax formatter 未移植（B7）。
  - `0449e344`：ZenMux 供应商与模型接入归 B7；回复完整性校验、缺失工具结果补状态等独立行为列为另列候选，未随供应商一起移植。
  - `fc80f3d2`：检索分阶段追踪及 `ModelRoutingExecutor` span 标记归 B2 暂缓；未合入追踪实现。
  - `8d089e10`/`87885270`/`907dffbb` 的种子数据或前端改动仅登记，不覆盖 PolyU 自维护的初始化数据与提示词。
- 处置计数：不适用 25、已有等价 3、待修复 4、待回放 4、暂缓 24。

## 4. B1d 各路径拒收行为对照（实现前基线 → 实现后）

| 路径 | 基线遇到 content rejection | 实现后（B1d） | SSE/响应与终止语义 |
|---|---|---|---|
| 同步路由（`RoutingLLMService.chat` → `ModelRoutingExecutor`，chat/embedding/rerank 共用） | 按 400 记为失败、`markFailure`，继续下一候选；全部失败抛 `RemoteException` | 识别两个百炼错误码后 `releaseHalfOpenPermit`，不 `markFailure`/不 `markSuccess`/不清零既有失败计数，继续下一候选 | 不终止首轮路由；成功则返回成功候选；全部失败仍抛 `RemoteException`（message 仅含安全摘要，cause 为 `ModelClientException`） |
| 流式路由（`RoutingLLMService.streamChat` 首包前） | `ProbeResult.ERROR` 按失败 `markFailure`、`handle.cancel()`、切换下一候选；全部失败 `notifyAllFailed` | 拒收同样释放半开名额、不计失败/不清零计数、取消旧句柄、切换下一候选 | 首包前错误未提交，不向 SSE 推送错误；下一候选成功则继续同一 SSE；全部失败由 `notifyAllFailed` 调用 `callback.onError(RemoteException)` 结束 |
| 流式启动同步异常路径（`client.streamChat` 同步抛出） | `markFailure` 后切换下一候选 | 拒收时 `releaseHalfOpenPermit` 后切换，其余异常仍 `markFailure` | 与基线相同，无额外重试或新的跨供应商转发规则 |
| 普通服务故障（5xx/网络/未知 400） | 按原阈值 `markFailure`，降级/熔断/半开 | 不变；未知 400 即使 message 含 `data_inspection_failed` 也按状态码 `CLIENT_ERROR` 计失败 | 保持原响应/SSE 结束方式 |
| 连续拒收超过阈值 | 两次拒收即可能熔断候选 | 连续拒收超过阈值候选仍可选；既有失败计数不被拒收清零；普通失败累计到原阈值仍熔断并可半开恢复 | 模型可用性不被同类输入拖垮 |

## 5. B4/B5 阻断证据与其余项处置

### B4（待回放，默认关闭）
- 计划要求先有长会话成本/上下文问题记录与可用回放集，再改变摘要；当前无此类记录，`RAGENT_COMPACTION_REPLAY_SOURCE`/`RAGENT_COMPACTION_REPLAY_TARGET`/`RAGENT_COMPACTION_REPLAY_SUITE` 未设置，`RAGENT_LIVE_SUMMARY_TEST` 未设置，且无模型凭据与 `resources/regression` 回放素材（仅 README）。
- 因此未实现 `d3b54191` 的收益裁剪算法，也未改动默认压缩路径/摘要提示词；`dec9a46b` 对应提示词 SQL 与 `resources/database/upgrades/v2.0.0/261208_agent_compaction_accumulative_facts.sql` 未执行、未修改本地初始化数据。默认仍走现有压缩开关与旧算法；开关/数据回退方案见计划 §8。
- 重评条件：隔离环境具备真实摘要凭据与固定回放集（用户改口/多步操作/查询明细/撤销/暂缓/引用原话/无结论对话），确认成本/上下文问题，新算法独立开关默认关/缺省走旧路径，完成水位与收益边界、摘要调用次数/输入字符/token/缓存/费用/关键事实对照后。

### B5（三种实验分别独立，默认关闭，未捆绑）
- **B5a JSON 调用**：B3 仅证明客户端编码契约（请求快照）；缺少真实供应商凭据，无法验证主/降级候选接受 `response_format`、输出可解析并满足字段约束；保持关闭，无调用方。重评：对真实路由逐个强制命中主/降级候选回放，注入参数拒绝/格式忽略/空值/截断/尾随内容/字段错误，只在无副作用且有剩余预算时按旧解析路径有限回退并记录额外调用；任一候选不兼容即保持关闭。
- **B5b 分类提示（2099d7c5）**：未复现当前模型空分类，也未决定采用 qwen4；不换模型、不改分类提示。缺少当前模型/知识库/意图树对照环境与凭据。重评：仅当前模型复现同类空分类或已决定采用 qwen4 时，比较空分类/错分/漏分并保留本地约束。
- **B5c 多子问题（215395fa）**：保留旧路径，未移植按子问题独立保留意图候选。缺少真实模型、当前知识库/意图树/日期规则对照集（至少单问题、多问题、同对象多约束、歧义、当前日期、校历、资讯、无答案），无法比较最终检索库/过滤条件/来源/回答上下文。重评：具备上述环境与固定样本后独立评估候选保留/去重/排序/召回与上下文预算。

### B2 暂缓
- `74d04cf5`、`fc80f3d2`、`3634ca7d`、`efa25657` 整套追踪迁移未移植；本地现有 trace 实现保留。未导入上游整套追踪实现，未把 `capture-content` 改为默认开，追踪关闭时无新增网络请求。重评：能指出具体缺失调用（用量/缓存 token/思考 token/检索数据）并排除重复统计，且证明发送不进入请求等待路径/不改变聊天结果与首包时间。

### B6 另立项目（本轮不实施）
- `1323e2c6`、`3f76094b`、`baf83886`、`dd197d83`、`567a1245`、`fd7523c6`、`ac2e6f24`、`5be1ef56` 均未实施；无输入审核代码/配置/前端改动，默认保持无审核。重评：单独立项，按计划 §B6 分离评审关闭状态接线、审核模型规则、前端、可选适配器；默认 none；拒绝不留空会话/部分消息/附件/任务；故障策略单独评审；超时/计费/并发额度与主模型分离；先内测小流量并达到预设误拦率/P50/P95/首包/失败率/费用阈值。

### B7 暂缓供应商与可选功能
- 新供应商/适配（`1fbb77d4`、`6497bcc1`、`a13efae6`、`efa66ac4`、`0449e344` 供应商部分、`b6be55c2`）、技能常驻开关（`68430ace`）、Langfuse 健康检查文档（`1a91fc13`）均未进入默认路线；`0da24bb0` 修改默认候选明确不适用。本地默认档位/模型/供应商保持 `7ff44e2c` 配置不变。
- 重评：仅显式配置且真实账号验证鉴权/端点/流式结束/思考参数/工具调用/坏响应/计费口径后；不建第二套同名枚举/客户端/Bean；`0da24bb0` 不随同步执行；技能常驻仅对照实验；Langfuse 文档仅在部署拓扑一致时单独采用。

### 另列候选（无自动移植）
- 独立正确性缺陷：`03c0d160`（激活智能体只写 active，本地同缺陷）；`0449e344` 中的回复完整性/缺工具结果状态修复。建议单独立项修复并补回归测试，不随同步批量带入。
- 默认行为/提示词候选：`aa19100d` 裁剪占位后缀、`6a485f4a` 资料原文方案、`907dffbb` 剩余帮助文案、`b09f0ad4` 确认卡预览、`c1b9967b` 系统设置接口、`4270ecb6`/`b818b3be` 清理项等。需产品/回放/独立评审后再决定。

## 6. 执行记录（按计划 §10 模板汇总）

### B0 / 已完成 / 2026-12-16 / 执行 Agent
- 上游来源：`0f05a156..d3b54191` 共 60 提交；产品起点 `7ff44e2c5a5c4749002b8e57f330bcbe24b4dfd4`。
- 验证：60/60 清单与双向差集；基线测试/构建结果见 §1；未决项：B4/B5 待回放，B2/B6/B7 暂缓。
- 合入决定：B0 无代码变更；后续逐批合入见各记录。

### B1a / 已合入 / 2026-12-16 / 执行 Agent
- 上游来源：`0dee51b9` 错误体部分；产品起点 `7ff44e2c`；分支 `sync/20261216-b1a-error-body`；提交 `b3deafed`。
- 缺口与复现：聊天同步/流式、embedding、rerank、VLM 非 2xx 时把整段 body 写入日志/异常；默认值：不变；依赖：无。
- 允许差异：本地保留安全 WARN 行（仅摘要字段），上游部分客户端删除该行；未引入 CONTENT_REJECTED（留给 B1d）。
- 验证：`./mvnw -pl infra-ai -am test` 46 项通过；新增 `UpstreamErrorTest`(6) 与 `ModelClientErrorBodyLeakTest`(7)，覆盖回显标记、畸形/空响应、超长/控制字符字段、同步/流式聊天、embedding/rerank/VLM 与共用路由；日志/异常链/对外异常无标记；状态分类/候选顺序不变。
- 合入决定：已并入本地 main `b3deafed`；启用：缺陷修复随版本生效；回退：独立提交 revert；重评：无需（回归测试守护）。

### B1b / 已合入 / 2026-12-16 / 执行 Agent
- 上游来源：`fa783bc4` 查询串部分；产品起点 `7ff44e2c`；分支 `sync/20261216-b1b-log-url`；提交 `67eba963`。
- 缺口与复现：`getUrl` 拼接 queryString，GET question 原文入日志；abstractException 两处直取完整 URL。
- 允许差异：未采用上游无 cause ClientException 改 WARN，保留原 ERROR/堆栈策略（计划 B1b 边界）。
- 验证：`./mvnw -pl framework -am -Dtest=GlobalExceptionHandlerTest test` 5 项通过；覆盖无查询串/重复及编码参数/客户端与服务端异常/有 cause 与无 cause/未捕获异常；路径保留，响应码/消息不变。
- 合入决定：已并入本地 main；回退：独立提交 revert；重评：WARN 等级若另议单独立项。

### B1c / 已合入 / 2026-12-16 / 执行 Agent
- 上游来源：`8d089e10`；产品起点 `7ff44e2c`；分支 `sync/20261216-b1c-prompt-loader`；提交 `aab0879d`。
- 缺口与复现：基线 `7ff44e2c` 构建的 fat JAR 复制到源码目录外 `/tmp`，注入探针类以 JarLauncher 启动：commonPool 与 systemTccl 线程 TCCL=AppClassLoader、`visibleByTccl=false`，`PromptTemplateLoader(new DefaultResourceLoader()).load("prompt/user-question-rewrite.st")` 抛「提示词模板路径不存在：prompt/user-question-rewrite.st」。
- 允许差异：无；依赖：无。
- 验证：修复后同条件探针 commonPool/systemTccl 均 `RESULT=LOADED chars=3132`；`PromptTemplateLoaderTest`(6) 覆盖 TCCL 盲区、普通路径、classpath: 前缀、UTF-8 中文、分段加载/渲染、缓存、缺失模板/section；相关 rag 测试 67 项通过；`./mvnw -DskipTests package` 成功。
- 合入决定：已并入本地 main；回退：独立提交 revert；重评：无需。

### B1d / 已合入 / 2026-12-16 / 执行 Agent
- 上游来源：`0dee51b9` 内容拒收部分，依赖 B1a；产品起点 `7ff44e2c`（B1a 合入后）；分支 `sync/20261216-b1d-content-rejection`；提交 `b76a95b2`。
- 缺口与复现：400 `data_inspection_failed`/`DataInspectionFailed` 按普通 400 计入失败，2 次可熔断。路径对照见 §4。
- 允许差异：本地 `RoutingLLMService` 额外覆盖流式启动同步异常路径；其余无额外重试/跨供应商变更；默认值：无配置项，缺陷修复生效。
- 验证：`./mvnw -pl infra-ai -am test` 54 项通过（新增 `RoutingLLMServiceContentRejectionTest` 3 项，扩展 `ModelRoutingExecutorTest` 3 项、`UpstreamErrorTest` 2 项）；`./mvnw -pl rag -Dtest=RoutingLLMServiceHalfOpenRecoveryTest,ModelSelectorTest,ChatTierConfigValidatorTest test` 21 项通过；覆盖同步/流式/共用路由、连续拒收超阈值、既有失败计数不清零、普通故障按阈值熔断与恢复、两种错误码、未知 400 不凭文案归类。
- 合入决定：已并入本地 main；启用：缺陷修复随版本生效；回退：独立提交 revert；重评：无需。

### B3 / 已合入 / 2026-12-16 / 执行 Agent
- 上游来源：`22493baa`；产品起点 `7ff44e2c`（B1d 合入后）；分支 `sync/20261216-b3-json-output`；提交 `ae1ec96d`。
- 缺口与复现：无 `jsonOutput` 请求字段；默认值：未设置/null/false 不发送；依赖：无；未增加调用方/供应商配置/默认模型/重试。
- 允许差异：测试扩展覆盖全部 6 个 OpenAI 风格客户端、同步/流式捕获与请求复制/序列化。
- 验证：`./mvnw -pl infra-ai -am test` 59 项通过；`ChatRequestJsonOutputTest`(5)：unset/null/false 请求体逐字节一致且无 `response_format`；true 仅新增 `response_format:{"type":"json_object"}` 且去掉该字段后与基线一致；本地 HTTP 捕获同步/流式最终请求。未做真实供应商调用。
- 合入决定：已并入本地 main；启用：仅契约，无调用方；回退：独立提交 revert；重评：真实调用前由 B5a 验证候选兼容性。

### B4 / 待回放（默认关闭） / 2026-12-16 / 执行 Agent
- 上游来源：`d3b54191`（裁剪决定）、`dec9a46b`（摘要提示，数据变更）、`b6be55c2`（ZenMux 摘要思考档，依赖供应商）；产品起点 `7ff44e2c`；分支/提交：无代码提交。
- 缺口与复现：未记录长会话成本/上下文问题；无回放集/凭据（见 §5）；默认值：保持现有压缩总开关与旧算法；依赖：真实摘要服务、回放集、数据备份恢复演练。
- 验证：仅完成基线检查与前置条件核对；未执行回放/摘要单测之外的新算法验证；`dec9a46b` SQL 未执行。
- 合入决定：不合入新算法/不改提示词；启用决定：保持关闭；回退步骤：无数据变化；重评：见 §5 B4。

### B5a / B5b / B5c / 待回放（默认关闭） / 2026-12-16 / 执行 Agent
- 上游来源：`22493baa`（B5a 契约已由 B3 合入）、`2099d7c5`（B5b）、`215395fa`（B5c）；产品起点 `7ff44e2c`；无对应启用提交。
- 缺口与复现：均缺真实模型凭据、知识库/意图树/日期对照环境与固定回放集（§5）；默认关闭、互不捆绑、未换模型；`f40faeee` 不适用。
- 验证：无真实回放执行；前置条件检查记录见 §1/§5；如需复跑，按计划 §7 补 `RAGENT_COMPACTION_REPLAY_SOURCE`/`RAGENT_LIVE_SUMMARY_TEST` 等环境与凭据并记录实际执行数。
- 合入决定：均不合入行为变化；启用决定：保持关闭；回退：无变更；重评：各自独立阈值与回放条件见 §5 B5。

### B2 / B6 / B7 / 暂缓或另立项目 / 2026-12-16 / 执行 Agent
- 上游来源：B2 `74d04cf5`/`fc80f3d2`/`3634ca7d`/`efa25657`；B6 `1323e2c6`/`3f76094b`/`baf83886`/`dd197d83`/`567a1245`/`fd7523c6`/`ac2e6f24`/`5be1ef56`；B7 `1fbb77d4`/`6497bcc1`/`a13efae6`/`efa66ac4`/`0449e344`/`68430ace`/`0da24bb0`/`1a91fc13`/`87885270`/`b6be55c2` 等。
- 缺口与复现：按计划本轮仅登记处置，未导入上游追踪/审核/供应商实现；默认路径、配置、启动要求与外部调用不变。
- 验证：未执行这些批次的功能验证（无实施）；现有自动化测试守护默认路径未被修改。
- 合入决定：不合入；启用决定：保持关闭/不适用；回退：无变更；重评：具体缺口或实际需求出现时按 §5 条件单独立项。

### 本轮交接汇总
- 已核对：60/60 上游提交；清单缺失 0、额外来源 0。
- 已合入本地 main：B1a `b3deafed`、B1b `67eba963`、B1c `aab0879d`、B1d `b76a95b2`、B3 `ae1ec96d`（均独立提交、可单独回退）。
- 仍关闭/未实施：B4 新裁剪算法与摘要提示词（默认旧路径）；B5a/b/c（无调用方/默认关闭）；B6 输入审核；B7 新供应商与可选功能；B2 追踪迁移。
- 未决行为：B4 收益裁剪与摘要提示、B5a JSON 真实兼容性、B5b 空分类、B5c 多子问题、B6 输入审核、B7 供应商/可选功能、B2 用量/追踪缺口，以及另列候选（`03c0d160` 等）。
- 受阻原因：真实模型凭据/知识库/数据库/Redis 不可用且无 B4/B5 固定回放集。
- 下一步：下次核对起点为本轮目标 `d3b54191`，继承所有未决项；先补齐隔离回放环境再按 B4/B5 条件逐项评审。

## 7. 专项验收与实际应用运行（2026-12-16 补充）

- B1a 定向验收：`UpstreamErrorTest` 7 项、`ModelClientErrorBodyLeakTest` 7 项通过（均覆盖回显标记不入日志/异常链/对外异常，状态分类不变）。
- B1d 定向验收：`RoutingLLMServiceContentRejectionTest` 3 项、`ModelRoutingExecutorTest` 10 项通过（同步/流式/共用路由、拒收不计熔断、既有计数不清零、普通故障熔断恢复、未知 400 不按文案归类）。
- 实际应用运行：`./mvnw -DskipTests package` 后使用本机 PG 5434/Redis 6381/MinIO 9000/RocketMQ 9876 启动 `bootstrap-0.0.1-SNAPSHOT.jar`，`SERVER_PORT=19090`、`RAG_KEYWORD_TYPE=none`、`RAG_SEARCH_CHANNELS_KEYWORD_ENABLED=false`；9.455 秒启动成功（context `/api/ragent`），`GET /api/ragent/`、`/api/ragent/rag/settings/engine`、`/api/ragent/user/me?token=abc` 返回 HTTP 200 与既有未登录 JSON（`A000001`）；MCP 未启动按 fail-soft 记录；未进行真实模型调用。
- 交接见 `upstream-sync-20261216-handoff.md`（与 #569/#596 逐项对照、旧票与下游阻塞处置、远端合入状态以 PR / #638 评论为准）。
