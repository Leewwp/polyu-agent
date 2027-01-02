# 贡献指南

感谢关注本项目！欢迎通过 issue 与 pull request 参与贡献。

## 开始之前

- 本项目基于 [nageoffer/ragent](https://github.com/nageoffer/ragent)（Apache-2.0）二次开发。涉及底座模块（`framework/`、`infra-ai/`、`system/` 等）且与 PolyU 业务无关的通用改动，建议直接向上游仓库提交，本项目会按需跟进。
- 重大改动（新模块、依赖引入、破坏性变更）请先开 issue 讨论，避免返工。
- 提交前请确认没有重复的 issue / PR。

## 产品约束

界面与回答需兼顾中英文用户。保留官方来源引用、证据不足时的拒答、分享撤销和访客限额。涉及界面时同时检查键盘操作与移动端布局。示例使用脱敏或合成数据。

## 本地开发

后端使用 JDK 17。前端建议使用与 CI 一致的 Node.js 24 系列，至少 24.15.0，以满足 [jsdom 的版本要求](frontend/package-lock.json)。项目介绍见 [自行运行](README.zh-CN.md#自行运行) 或 [Running it yourself](README.md#running-it-yourself)。

### 后端

从仓库根目录执行一个无需中间件的测试类。用 `-am` 同时构建依赖模块。检查输出中 `AgentTraceScenarioTest` 实际执行的用例数和结果。

```bash
./mvnw -pl agent -am test -Dtest=AgentTraceScenarioTest -Dsurefire.failIfNoSpecifiedTests=false
```

要复现 CI 的单元测试，请使用[后端工作流](.github/workflows/backend.yml)中 `Unit quality gate` 的完整命令，包括排除参数。直接运行 `./mvnw test` 还会选中需要 PostgreSQL、Redis、Milvus 或真实模型访问的集成测试。运行前核对[测试环境说明](rag/src/test/resources/application.yaml)，避免无意发起外部请求。

本地启动前按[应用配置](bootstrap/src/main/resources/application.yaml)准备[中间件](resources/docker/)和[数据库](resources/database/README.md)，并通过本地环境提供需要的模型与存储配置。本地配置和密钥留在仓库之外。首次运行或修改其他后端模块后，先安装依赖构件，再启动 bootstrap。

```bash
./mvnw -pl bootstrap -am install -DskipTests
./mvnw -pl bootstrap spring-boot:run
```

### 前端

按[前端测试说明](frontend/TESTING.md)安装依赖、运行检查或调试 API 代理。CI 的具体步骤见[前端工作流](.github/workflows/frontend.yml)。

### 文档

在仓库根目录运行以下离线检查。需要 Python 3.9 或更高版本。新增文件加入 Git 索引后才会纳入检查。

```bash
python3 -B -m unittest discover -s .github/checks
python3 -B .github/checks/documentation.py
```

文档工作流 `.github/workflows/documentation.yml` 检查公开 Markdown 的本地链接、图片与标题锚点，跳过示例语料和测试夹具。检查器还会对照前端脚本和部署配置，核对两份 README、贡献指南、前端测试指南、PDF 示例、版本索引及部署指南中的 npm 命令和 `*_ENABLED` 名称。输出中的 `findings` 给出文件、行号与类别，`unavailable` 列出缺失或无法读取的输入。任一列表非空都会使检查失败。外部网址需另行验证。

## Pull Request 要求

- **CI 全绿是硬门**：后端质量门 / 秘密扫描 / 依赖巡检 + 前端 lint / test / build，未通过无法合并。
- **不引入任何密钥或凭据**（真实密钥、内部地址、个人隐私信息）；仓库已开启 secret scanning 与 push protection。
- 新增依赖需在 PR 说明用途与选型理由；安全相关依赖升级优先处理。
- 单一关注点、小步提交；提交信息遵循 `type(scope): 摘要` 风格（中英文均可，与仓库历史一致）。
- 涉及 UI 的改动请附前后截图或可复现步骤。

## 安全问题

安全漏洞不要开公开 issue / PR，请按 [SECURITY.md](./SECURITY.md) 走私密漏洞报告。

## 许可证

提交即表示你同意贡献以 Apache-2.0 许可证随本项目发布。
