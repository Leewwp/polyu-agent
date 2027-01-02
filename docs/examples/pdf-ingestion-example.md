# 用 PDF 验证摄取流水线

在隔离的开发环境创建一条流水线，上传一个可公开使用的测试 PDF，再按任务 ID 查看分块结果。示例需要 Bash、curl、jq 和已获授权的测试账号。流水线会写入数据，模型增强和向量化可能调用外部服务。执行前确认模型配置、费用授权与测试索引。

## 1. 准备请求

从仓库根目录进入 `docs/examples`。按测试环境调整 [流水线定义](pdf-pipeline-request.json) 的增强模型和分块参数。直接上传时，核对应用的默认向量配置，使用独立测试库和索引。节点按 `nextNodeId` 连接，依次获取文件、解析、增强、分块和索引。每个节点的 `nodeId` 唯一，最后一个节点没有后继。避免环路与指向不存在节点的引用。

在同一个 Bash 会话中运行下面的命令。`API_BASE` 指向隔离后端的 `/api/ragent`，末尾不加斜杠。`COOKIE_FILE` 指向该测试环境的 curl Cookie 文件，`PDF_FILE` 指向测试 PDF。用具备摄取权限的账号，不要把会话信息放入仓库或命令历史。

```bash
cd docs/examples
set -euo pipefail
: "${API_BASE:?请指定测试环境的 API 根地址}"
: "${COOKIE_FILE:?请指定测试环境的 Cookie 文件路径}"
: "${PDF_FILE:?请指定测试 PDF 路径}"
test -r "$COOKIE_FILE"
test -r "$PDF_FILE"
```

## 2. 创建流水线

服务返回的业务码 `code` 为字符串 `"0"` 时，读取 `data.id`。保留字符串格式以免丢失精度。重复执行会再次发起创建请求。已有流水线时可直接设置 `PIPELINE_ID` 并跳到下一步。

```bash
PIPELINE_ID=$(curl -fsS -b "$COOKIE_FILE" "$API_BASE/ingestion/pipelines" \
  -H 'Content-Type: application/json' --data-binary @pdf-pipeline-request.json |
  jq -er 'select(.code == "0") | .data.id | strings | select(length > 0)')
```

## 3. 上传文件

`pipelineId` 是必需的请求参数，文件字段名为 `file`。上传接口直接返回执行结果。任务 ID 位于 `data.taskId`。

```bash
TASK_ID=$(curl -fsS -b "$COOKIE_FILE" \
  "$API_BASE/ingestion/tasks/upload?pipelineId=$PIPELINE_ID" -F "file=@$PDF_FILE" |
  jq -er 'select(.code == "0") | .data.taskId | strings | select(length > 0)')
```

## 4. 核对结果

```bash
curl -fsS -b "$COOKIE_FILE" "$API_BASE/ingestion/tasks/$TASK_ID" |
  jq -e 'select(.code == "0") | .data | {id, status, chunkCount, errorMessage}'
curl -fsS -b "$COOKIE_FILE" "$API_BASE/ingestion/tasks/$TASK_ID/nodes" |
  jq -e 'select(.code == "0") | .data'
```

状态为 `completed` 时，核对 `chunkCount` 和节点记录。`failed` 时查看 `errorMessage` 和失败节点。`pending` 或 `running` 表示尚未结束。若创建或上传未返回 ID，先查业务错误、权限与实际任务列表，避免重复写入。

接口定义见 [流水线控制器](../../rag/src/main/java/com/nageoffer/ai/ragent/ingestion/controller/IngestionPipelineController.java) 和 [任务控制器](../../rag/src/main/java/com/nageoffer/ai/ragent/ingestion/controller/IngestionTaskController.java)。前端请求示例见 [ingestionService.ts](../../frontend/src/services/ingestionService.ts)。
