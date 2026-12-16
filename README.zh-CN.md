<p align="center">
  <img src="./assets/readme/hero.zh-CN.svg" width="100%" alt="polyu-agent — 香港理工大学校园信息问答助手（非官方）：提问即答，每条回答都标注来源官网原文">
</p>

<p align="center">
  <a href="README.md"><img src="https://img.shields.io/badge/English-2f81f7?style=flat-square" alt="English"></a>
  <a href="README.zh-CN.md"><img src="https://img.shields.io/badge/简体中文-d0d7de?style=flat-square" alt="简体中文"></a>
</p>

<p align="center">
  <a href="https://github.com/Leewwp/polyu-agent/actions/workflows/deploy.yml"><img src="https://github.com/Leewwp/polyu-agent/actions/workflows/deploy.yml/badge.svg" alt="Deploy"></a>
  <a href="https://github.com/Leewwp/polyu-agent/actions/workflows/backend.yml"><img src="https://github.com/Leewwp/polyu-agent/actions/workflows/backend.yml/badge.svg" alt="CI Backend"></a>
  <a href="https://github.com/Leewwp/polyu-agent/actions/workflows/frontend.yml"><img src="https://github.com/Leewwp/polyu-agent/actions/workflows/frontend.yml/badge.svg" alt="CI Frontend"></a>
  <a href="./LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-blue.svg" alt="License: Apache-2.0"></a>
</p>

![PolyUGuide 对话页：提问「图书馆的开放时间是怎样的？」，回答给出图书馆与 24 小时学习中心开放时间、公共假期开放时间表](docs/screenshots/chat-answer-zh.png)

**线上体验：** [polyuguide.com](https://polyuguide.com) —— 无需注册，游客每日限量试用。点击回答中的「N 篇来源」徽章可展开引用文档名、内容摘录与官网原文链接。

> [!IMPORTANT]
> **非官方。** 本项目为个人独立项目，与香港理工大学无官方关联。回答内容来自公开官网信息，仅供参考，一切以学校官方发布为准。

## 这是什么

PolyU 信息分散在数十个部门站点（教务处 AR、学生事务处 SAO、包玉刚图书馆、ITS……），想弄清"怎么订游泳池""图书馆打印机怎么用""Add/Drop 怎么操作"这类问题，往往要翻多个文档，或去小红书求助有经验的人。

polyu-agent 把这些公开页面聚合成一个带引用溯源的问答助手，也就是 [polyuguide.com](https://polyuguide.com) 背后的代码。项目基于 [nageoffer/ragent](https://github.com/nageoffer/ragent)（Apache-2.0，基线钉 tag 1.1.0）二次开发：底座提供混合检索引擎、摄取管线、模型路由与管理端，二开工作集中在业务域内容工程、检索链路落地与多语言化。

## 有什么不同

- **只有公开官网页面能成为答案。** 官方答案数据来源限于符合准入规则的公开网页（polyu.edu.hk 及各部门站点，按 host 检查 robots.txt、访问属性和条款）。需要 NetID/SSO、认证会话、个性化信息或标记为 internal / confidential / staff only 的内容不进入知识库；门户域名下的公开正文按页面级规则判断。
- **每条回答都给出处。** 回答内联引用标注 + 来源面板（文档名、内容摘录、官网原文链接）；Agentic 链工具块带可折叠的「N 篇来源」徽章。无证据时拒答，过期信息引用受控。
- **资讯是来源，不是证据。** 媒体与政府渠道（如 SCMP Education、HKSAR GIA）标记为非官方，不进入问答知识库；卡片始终链回原发布方，摘要由 AI 依据 feed 标题与描述生成——从不声称基于付费墙后的全文。
- **真实问题驱动评测集。** 社交平台问题只作为脱敏后的真实需求与口语化问法来源；社区回答不是标准答案，帖子不复制。线上失败问题只保留脱敏场景与诊断信息，异步生成知识缺口报告。

## 工作原理

![一个回答是怎么产生的：官网公开页通过准入规则进入按域划分的知识库，NetID/SSO 与内部内容被拒之门外；提问经意图树路由、pgvector 与 Elasticsearch 混合检索后给出带引用的回答，无证据则拒答](assets/readme/how-it-works.zh-CN.svg)

Agentic 链还可经意图树 MCP 挂载门调用仓内自建工具：图书馆往年试卷检索（按课程代码返回试卷库检索深链，试卷正文受 PolyU NetID 登录墙保护）、校园资讯检索（关键词 × 主题 × 时间窗）、校历关键日期查询。技能手册走 `load_skill` 渐进式披露。

## 界面

资讯流把 AI 双语摘要卡片、分类筛选、当日热点榜与关键日期放在一起，中英文一键切换。

| 中文 | English |
| :--- | :--- |
| ![资讯流（中文）：当日热点榜、关键日期、分类筛选与 AI 摘要卡片](docs/screenshots/news-feed-zh.png) | ![切换为英文后的同一资讯流](docs/screenshots/news-feed-en.png) |

关于页承载项目自述、非官方声明与反馈渠道：

![关于页：项目自述、非官方声明、赞赏区与反馈入口](docs/screenshots/about-zh.png)

## 自行运行

- **本地**：环境与启动以上游文档与默认配置为准（[nageoffer/ragent](https://github.com/nageoffer/ragent) README、`bootstrap/src/main/resources/application.yaml`）。运行时文件存储复用同机私有 S3 兼容存储（MinIO），不使用托管对象存储服务。检索采用 pgvector 向量 + Elasticsearch 关键词双通道融合（ES 9.4.2 + IK，经词法检索实测达标后开启，保留整体回退开关）；Milvus / LightRAG 默认关闭。
- **生产**：容器镜像、单机编排与部署流水线见 [deploy/README.md](./deploy/README.md)。

## 目录结构

- `bootstrap/` — Spring Boot 启动模块（主配置、生产 profile、应用装配）
- `framework/` / `infra-ai/` — 底座框架层与 AI 基础设施（模型路由、中间件适配、通用支撑）
- `rag/` — 检索域（知识库与摄取、意图树、查询改写、评测、资讯抓取与热度）
- `agent/` — Agentic 问答链路（ReAct、确认卡、追踪）
- `mcp-server/` — MCP 工具服务（往年试卷检索、资讯检索、关键日期查询），经意图树 MCP 挂载门接入智能体
- `system/` — 用户、认证、审计、数据保留等系统面
- `frontend/` — React 前端（Vite + zustand + Tailwind）
- `resources/` — 建表 SQL 与增量升级脚本、知识语料、演示初始化器、本地中间件编排
- `deploy/` — 生产部署（镜像、compose 编排、网关配置、部署指南）
- `evaluation/` — 可复跑的 RAGAS 检索评测工具链
- `docs/` — 底座文档（架构图、发布说明、示例）
- `assets/readme/` — 本 README 使用的视觉素材

## 当前状态

站点已上线运行。主要能力：

- **知识库** —— 280+ 条官方来源在库（含多语言版本），采集、解析、入库与存储/检索一致性对账；URL 来源文档按 cron 增量刷新，chunk 档位经评测冻结。
- **检索** —— pgvector + Elasticsearch（IK）双通道融合，回退开关保留；人工审核核心评测集持续维护；可复跑的 RAGAS 检索评测工具链见 `evaluation/`。
- **问答** —— 多模型 Chat 路由（主位 + 故障转移 + 熔断自愈）、场景化双语提示词、意图树路由、无答案拒答与过期信息引用控制。
- **资讯、日报与日程** —— 多型抓取器（sitemap / RSS / JSON API / HTML 列表）+ 热度模型 + 主题聚类，全局检索支持排序方向与分类范围；固定窗口日报（前一日 08:00 → 当日 08:00 HKT）存为独立快照，在 `/daily` 页提供并输出两档 RSS 订阅；校历关键日期提供公开查询接口与可订阅的 iCalendar 日程订阅。
- **账号** —— 邮箱注册/验证（注册需唯一用户名）、用户名或邮箱双通道登录、个人中心自助管理、账号注销（30 天冷静期内可恢复，到期硬删并一并删除名下分享快照，原分享链接随之失效）、匿名试用配额、公开分享（答案分享与会话分享两种粒度，均为不可变快照；会话分享范围为完整对话 / 选择问答两档）。
- **平台** —— 首发正式支持简体中文与英文（繁体中文先做兼容性冒烟）；≤860px 统一移动形态；匿名反馈与后台管理、markdown 可编辑的关于页；资讯 RSS、sitemap.xml、llms.txt / robots.txt 与 IndexNow 推送。
- **站点文本** —— 隐私声明 / 服务条款 / 非官方声明页脚常驻，隐私声明含第三方模型传输披露与数据保留期说明。
- **安全** —— bcrypt 密码哈希与存量透明升级、管理接口服务端角色校验与写操作审计日志、登录限速与失败锁定、数据保留期自动清理、CORS 单域白名单、上传文档源 SSRF 守卫、网关层响应头收敛。
- **工程** —— CI 门禁（后端质量门 / 前端 lint+test+build / 依赖巡检 / gitleaks 全历史秘密扫描 / CodeQL / 镜像漏洞扫描 / 依赖漏洞审计）与生产部署流水线。

日报、关键日期、答案分享（默认开启）与关于页赞赏区按部署以功能开关控制。

## 路线图

- **近期**：上线压测；匿名试用与开放注册启用（功能开关）
- **语料扩充**：从首发高价值来源向全站机制扩充

  | 维度 | 首发目标 |
  | --- | --- |
  | 知识库语料 | 100–300 个高价值官方来源（高频问题域优先），全站扩充为后续机制 |
  | 意图树 | 随评测基线从 3 域 10–15 意图扩展至 15–25 意图 |
  | 评测集 | 30–60 道人工审核核心题（后续扩至 80–100 条）；约 20 道词法检索挑战题为规划项 |

- **资讯流正式开放**：定时发现 → 自动分类 → 信息流展示
- **国际化**：繁体中文正式支持
- **机动扩展**：LightRAG 图通道；视合规与反馈评估与校方接触可能

## 谱系与许可

本项目为开源底座二次开发，非从零自研。底座能力——混合检索引擎、摄取管线、模型路由与容错、管理端——来自 [nageoffer/ragent](https://github.com/nageoffer/ragent)。上游 main 分支正向 2.0 演进，本项目不整体跟随，仅按需摘合上游修复与改进（摘合记录见提交历史 cherry-pick 尾注）。谱系固定以 1.1.0 为基线（commit `f64de341`），并保留其 Apache-2.0 许可证：[LICENSE](./LICENSE)。
