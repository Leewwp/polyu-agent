# PostgreSQL 数据库脚本

## 全量初始化

- [schema_pg.sql](schema_pg.sql) 是当前检出的完整表结构。
- [init_data_pg.sql](init_data_pg.sql) 是对应的初始化数据。

在空的 PostgreSQL 16 数据库中按上述顺序执行，确认 pgvector 可用。使用[部署 Compose](../../deploy/polyu-prod.compose.yaml)时，PostgreSQL 只在空数据卷首启运行这两份文件。

## 增量升级

`upgrades/` 按正式发布版本划分目录，目录名是这批变更将随之发布的版本号。当前开发中的版本是 v2.0.0，新的数据库升级脚本统一放在 `upgrades/v2.0.0/`；`upgrades/v1.1.0/` 是上一版本的历史脚本

目录内的脚本使用首次提交日期和变更含义命名：

- 默认格式：`yyMMdd_变更含义.sql`
- 同一天有多个脚本时：`yyMMdd_两位顺序号_变更含义.sql`

已有环境先核实当前结构、已执行清单和目标应用版本。从最旧的待执行版本目录开始，按文件名顺序逐个运行适用的升级脚本，用 `psql -X -v ON_ERROR_STOP=1 -f` 在首个错误处停止。生产升级命令见[部署指南](../../deploy/README.md#数据库升级新环境首启外)。

已经对外提供或被其他开发者执行过的升级脚本保持原目录原名不变，新的数据库变更继续在现行目录追加独立脚本

## 长期记忆确认

[确认功能升级脚本](upgrades/v2.0.0/270101_agent_memory_forget_confirmation.sql) 为消息增加确认状态和目标 ID 两列，为现役游标增加遗忘边界列。部分索引覆盖有确认状态或目标 ID 的消息。新库由 `schema_pg.sql` 建好这些结构。已有库先核验[游标升级脚本](upgrades/v2.0.0/261019_agent_memory_cursor.sql)定义的现役游标和记忆来源字段。

### 施加与核验

1. 保持应用配置 `agent.memory.forget-confirmation-enabled=false`。用启动参数设置时，传入 `--agent.memory.forget-confirmation-enabled=false`。核验目标库及备份，记录脚本的 SHA-256、目标环境、候选应用版本与执行结果。用 `psql -X -v ON_ERROR_STOP=1 -f` 单独执行升级文件。
2. 在维护窗口执行。升级需要消息与游标表的排他锁，创建索引会扫描消息表。锁等待超过 5 秒时，事务失败。相同定义可重复执行，遇到冲突定义时保留原结构并报错。
3. 执行下列只读查询。预期三列均可空且无默认值，类型依次为 `character varying(16)`、`text`、`character varying(20)`。索引应有效，键顺序为 `(user_id, conversation_id, id)`，谓词为 `memory_review IS NOT NULL OR memory_review_targets IS NOT NULL`。

```sql
SELECT table_name, column_name, data_type, character_maximum_length, is_nullable, column_default
FROM information_schema.columns
WHERE table_schema = 'public'
  AND ((table_name = 't_agent_message' AND column_name IN ('memory_review', 'memory_review_targets'))
    OR (table_name = 't_agent_memory_cursor' AND column_name = 'forget_message_id'))
ORDER BY CASE table_name WHEN 't_agent_message' THEN 0 ELSE 1 END, column_name;

SELECT indisvalid, indisready, pg_get_indexdef(indexrelid)
FROM pg_index
WHERE indexrelid = to_regclass('public.idx_agent_memory_review_pending');
```

### 回退

保留新增结构是应用回退的默认做法。回退至没有确认保护的二进制前，先停止旧实例的记忆任务，令所有运行实例以 `agent.memory.long-term-enabled=false` 启动，并确认旧进程和在途记忆写入已退出。当前版本关闭确认入口后仍保护已有确认状态和遗忘边界。旧版本缺少这项保护，回退时仍需关闭整个长期记忆功能。停用长期记忆期间，聊天仍会入库，之后的恢复需核对积压消息、待确认状态和游标。

- **直接运行 JAR**。在 JAR 后追加应用参数，例如 `java -jar app.jar --agent.memory.long-term-enabled=false`。
- **使用部署 Compose**。在现有 `APP_JAVA_OPTS` 末尾追加 `-Dagent.memory.long-term-enabled=false`，保留原 JVM 参数。若尚未设置 `APP_JAVA_OPTS`，先采用 Compose 中的默认 JVM 参数，再追加该属性。Compose 将它传为 `JAVA_OPTS`，后端入口在 `-jar` 之前传给 JVM。用更新后的配置重新创建后端容器，使属性生效。

只有维护窗口确认无需保留确认结构时，才单独运行 [回退文件](rollbacks/270101_agent_memory_forget_confirmation.sql)。它位于升级目录之外。文件在同一事务内锁住消息、游标与记忆表，检查确认状态、目标 ID、遗忘边界和来源为 `CONFIRMED` 的记忆行。软删消息和终态也参与检查。任何痕迹、异常定义或额外依赖都阻止删除结构。出现拒绝时保留数据，继续使用支持保护的应用版本，或保持长期记忆停用。备份恢复同样需要保留已确认遗忘的效果。验收时在一次性 PostgreSQL 16 和 pgvector 实例上比对全新初始化与从升级前结构施加脚本所得的目录定义，并覆盖重复执行、冲突定义、保留数据时拒绝回退及空结构回退。
