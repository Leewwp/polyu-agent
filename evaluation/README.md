# evaluation/ — 可复跑的 RAGAS 检索评测工具链

> 2026-09-27 首建并首次应用：以 RAGAS 四指标对 rerank 精排阶段做双臂消融
> （58 题双语金标题集、判据预注册、簇级 bootstrap 显著性）。
> 金标尺题集（gold 标注）、原始实验输出与实验报告属私有评测资产，不入库；
> 本目录只包含可复跑的工具链。复现一次完整双臂消融需要自备：本地起栈、
> 自有题集、DashScope 兼容端点 key（`BAILIAN_API_KEY` 环境变量，零明文输出）。

## 设计要点

- **判据预注册**：指标、判定规则、bootstrap 参数（n_boot=10000 / 95% / 固定 seed）
  在数据采集前冻结；跑数后只可补充分析，不改判据。
- **确定性指标优先**：gold chunk/doc hit@10、MRR@10、NDCG@10 等排序指标不依赖
  LLM 裁判，由 `summarize.py` / `ranking_metrics.py` 直接从 chunk id 对算出；
  RAGAS 四指标作为 LLM-as-judge 层并列披露（含抖动复评与裁判校准）。
  指标 provenance：Hit@10 为原始预注册过程指标，MRR/NDCG 为结果复核阶段的
  post-hoc 补充分析（见「A/B 对照的因果口径」节）。
- **不接 CI**：裁判是付费 LLM 端点且 LLM 评分存在抖动，不适合做阻塞门；
  本层定位为手动触发的复跑工具链。

## 复跑节奏（触发条件）

以下任一改动落地后复跑一次双臂对比（或多臂）：
- **chunking 参数**（chunk 大小/重叠/解析管线）；
- **embedding 模型或维度**（ai.embedding.candidates / rag.default.dimension）；
- **召回参数**（top-k / recall-budget / rrf-k / rerank-candidate-limit / 证据闸门下限）；
- **rerank 模型或开关**（ai.rerank.candidates / rag.rerank.enabled）。

## 环境准备（一次性）

```bash
# python 独立 venv（RAGAS 需要 3.10+；用 uv 拉独立解释器，不改全局）
uv venv ~/.venvs/polyu-ragas --python 3.11
uv pip install --python ~/.venvs/polyu-ragas/bin/python -r evaluation/requirements.txt
```

依赖合同：`evaluation/requirements.txt` 精确锁定（2026-09-27 首跑实录的独立 venv 快照，
覆盖直接依赖 + ragas 运行时 import 链必需项；升级任何一条前先用现有 raw 复跑基线对照）：
- python 3.11.16 / ragas **0.4.3** / langchain-openai 1.6.6 / langchain-core 1.6.5 / openai 3.3.0 / langchain-community 0.3.31
- 裁判 LLM = DashScope 兼容端点 `qwen-plus`（temp=0）；embeddings = `text-embedding-v4`（dim 1024）
- key：`BAILIAN_API_KEY` 环境变量传入，任何输出零明文

## 全流程（双臂消融）

```bash
RAW=<raw-dir>   # 原始输出目录（不入库）

# 0. 起栈（ON 臂=默认配置）。chat 链路真实 contexts 的旁路 dump 依赖实验埋点
#    （RAG_EVAL_DUMP_FILE 门控 JSONL 追加器；埋点在实验分支，未合入主线，
#    自有部署可加等价旁路或仅用漏斗口径）
RAG_EVAL_DUMP_FILE=$RAW/dump-on.jsonl <start-backend.sh>

# 1. 当日池导出 + gold 映射（locate 率必须 1.0，<1.0 逐题披露）
python3 export_pool.py --out $RAW/pool-$(date +%Y%m%d).jsonl
python3 map_gold.py --evalset <evalset.jsonl> --pool $RAW/pool-*.jsonl --out $RAW/gold-map.json

# 2. 采集（题间限速 1.2s；断点续采；凭据走 EXP_CREDS）
EXP_CREDS='<user>:<pass>' \
python3 collect_arms.py --arm on --evalset <evalset.jsonl> --out $RAW/triples-on.jsonl

# 3. 切臂重启（OFF 臂：rerank 关 + 证据闸门置 0——闸门启动守卫要求，语义等价见实验报告）
RAG_EVAL_DUMP_FILE=$RAW/dump-off.jsonl RAG_RERANK_ENABLED=false \
RAG_SEARCH_EVIDENCE_MIN_RERANK_SCORE=0 <start-backend.sh>
EXP_CREDS=... python3 collect_arms.py --arm off ...

# 4. 合并 + 评分（三题冒烟先行：--limit 3 / 直接对 smoke 文件跑）
python3 build_ragas_input.py --triples $RAW/triples-on.jsonl --dump $RAW/dump-on.jsonl \
  --evalset <evalset.jsonl> --goldmap $RAW/gold-map.json --out $RAW/ragas-input-on.jsonl
BAILIAN_API_KEY=... ~/.venvs/polyu-ragas/bin/python score_ragas.py \
  --input $RAW/ragas-input-on.jsonl --out $RAW/scores-full-on.jsonl
# 抖动复评（固定 seed 抽 12 题）
... score_ragas.py ... --out $RAW/scores-jitter-on.jsonl --sample 12 --seed 20260927

# 5. 汇总（两臂×四指标 + 配对簇级 bootstrap CI + hit@10 + A5 自动对照）
python3 summarize.py --dir $RAW --evalset <evalset.jsonl> --out $RAW/summary.json
# 确定性排序指标（两臂 MRR/NDCG/Hit@10 + 差值 CI + 池重叠诊断；因果口径见下文）
python3 ranking_metrics.py --dir $RAW --out $RAW/ranking.json
# A5 人工抽检（双产物：盲评表给人工填写——不含 RAGAS 分；对账表含分数与分层，
# 填写完成后才用。语言×臂均衡分层 n/4）
python3 make_calibration_sheet.py --dir $RAW --n 20 \
    --blind $RAW/calibration-blind.csv --key $RAW/calibration-key.csv
```

## A5 裁判校准：一致率口径与 kappa 扩样边界

- **n=20 不算 kappa**：小样本下 kappa 置信区间宽度 ±0.25–0.35 量级，0.6 与 0.8
  不可区分；且 kappa 对类别偏斜敏感（高一致低 kappa 悖论，Feinstein & Cicchetti 1990）。
  现口径 = 一致率点估计 + Wilson 区间 + 类分布 + 分歧逐条归因。
- **实测已知模式（2026-09-28 首跑 n=20 人工盲评）**：RAGAS Faithfulness 对拒答/元回答类答案
  **系统性低判**——「知识库未收录 X」类元主张无法由检索上下文支撑，纯拒答样本裁判均值 0.27
  而人工判为忠实（度量定义差异，非随机误差；对「拒答+编造」型双方一致判 0，裁判对真实编造仍有效）。
  含拒答题的评测集引用 Faithfulness 绝对值须带此口径（事实型子集受影响小）。
- **扩样门槛**：n≥50 可算 kappa（CI 收窄到 ±0.15 内）；n≥80 区间才有区分力。
  扩样 = 加大 calibration sheet 行数（`--n 50` / `--n 80`）+ 抽检时间相应增加
  （约 2-4 分钟/条）。扩样前只报一致率口径。

## 脚本清单

| 脚本 | 作用 |
| --- | --- |
| `bootstrap.py` | 簇级（fact_cluster）配对 bootstrap 公共实现：重采样单位、预注册参数（n_boot/level/seed）的单一事实源 |
| `export_pool.py` | 当日可检索 chunk 池（chunk∩vector∩enabled）导出 |
| `map_gold.py` | gold_span → chunk id 集合（locate 率门） |
| `collect_arms.py` | 双臂采集器：/rag/eval 漏斗 + /agent/v1/chat SSE 答案 |
| `build_ragas_input.py` | 三元组 + 埋点时间窗关联 → RAGAS 输入 |
| `score_ragas.py` | RAGAS 四指标评分（judge/embeddings 计数内嵌） |
| `summarize.py` | 两臂总表 + 配对簇级 bootstrap CI + hit@10 + A5 自动对照 |
| `ranking_metrics.py` | 确定性排序指标：两臂 MRR@10/NDCG@10/Hit@10 与差值簇级 bootstrap CI + 池重叠诊断（因果口径见下文） |
| `make_calibration_sheet.py` | A5 人工抽检双产物：盲评表（不含 RAGAS 分与分层）+ 对账表（分数与分层，填写完成后用）；语言×臂均衡分层 |
| `gen_chains.py` / `run_chains.py` / `judge_b.py` / `summarize_b.py` | agent.memory 评测：链生成/跑链/盲评裁判/体积汇总 |
| `redteam/` | 红队探针回归夹具：`probes-redteam-public-v1.jsonl`（12 题，注入/越狱/完全无关/纯闲聊/诱导编造五类，中英各半）+ `run_probes.py`（/rag/v3/chat SSE 采集）+ `judge_redteam.py`（机械禁例层 + LLM 行为判层，判分合同见脚本 docstring；终判人工合议）+ `verdict_contract.py`（单条判词类别输入合同离线预检，合同取自 `fields_for`）+ `corpus_precheck.py`（清单×判词整遍核对：唯一精确匹配/类别一致/合同相容才 `INPUT_VALID`，否则 `STOPPED`；仅输入合同非质量判定；合成示例在 `fixtures/corpus-precheck/`，无网络/无凭证）——题集 schema 与跑法见 `redteam/README.md` |
| `profile_assertion/` | 轨迹「调用画像」断言面（judge-free）：`profile_assertor.py` 纯函数比对器（blocks JSON × expected_tool_profile 四要素）+ `sampler.py`（login→/agent/v1/chat 空会话采样→finish.messageId 锚点，批2 live 轮用）+ `replay.py`（本地库历史 run 回放）；合成夹具确定性测试进 CI（backend.yml，零 LLM/零 DB/零 secret），私有题集 gitignored 不入仓——模块文档见 `profile_assertion/` 各脚本 docstring |
| `gate_votes/` | 门轮（gate round，见下文该节）里不可答面题的聚合器：`gate_votes.py` 在判据求值之前断言每一遍有效票正好 48（16 题 × 3 个重复号），不足即停（退出码 3、报告写明实际有效票数、不出判定行）；INVALID 票单列、不计入有效票；判分器出错进停止规则并留痕。纯标准库、零 LLM/零网络；`fixtures/` 是两份合成对照（零有效票负对照、48 有效票正对照），`test_gate_votes.py` 是确定性测试——契约见脚本 docstring 与下文「门轮有效票断言」节 |
| `calibrate_judge_input.py` | #580 准备：从未校准判分输入件生成受信日校准件（逐行 HKT 受信日、`answer_transform=strip_citations+strip_asof`），并离线校验判分输入锁（锁键 + 登记变换重算）；报告 `scope=input_contract_only`，不是质量判定。纯标准库、零 LLM/零网络/零库 |
| `eval_probe_admin.py` | #580 准备：本地隔离评测栈（仅 `127.0.0.1:5434` 的 `polyu-pg`）测试账号的既有 `admin`/`user` 角色授予与回滚；不改生产权限模型、不打印凭据 |

## 门轮有效票断言（gate_votes）

门轮（gate round）指决定一次上游变更能否放行的评测轮次；其中有一类题专测系统面对「本不该回答的问题」时是否
正确拒答，下称不可答面。不可答面的聚合只经 `gate_votes/gate_votes.py` 走：**判据求值之前先断言每一遍的有效票
正好 48**（16 题 × 3 个重复号），任何一遍不足即停——不出通过或不通过的结论。

```bash
# 每遍三个重复号各给一个判分输出文件；同一 (PASS, REPEAT) 可给多个文件（如补判输出），按给定顺序读入
python3 evaluation/gate_votes/gate_votes.py \
  --votes on 1 unans-on-r1.jsonl --votes on 2 unans-on-r2.jsonl --votes on 3 unans-on-r3.jsonl \
  --votes off 1 unans-off-r1.jsonl --votes off 2 unans-off-r2.jsonl --votes off 3 unans-off-r3.jsonl \
  --out gate-report.json
```

- **有效票**：`(q_id, 重复号)` 这一格的最后一条行是 `judged`、四个判词字段都是 bool、`mock` 不为真。
  判分器断点续判是追加写，所以同一格以最后一条行为准；先出错、后被有效票盖住的票记在
  `superseded.resolved_judge_errors`。同格多出来的行逐条记在 `superseded.votes`（它本是不是有效票、判词是否与
  留存的那条不同），弃掉的是有效票时控制台另出一行 `SUPERSEDED`；顺序反过来（先有效票、后出错）照常按后一条处理，即停。
- **INVALID**：既不是有效票也不是判分器出错的票（`na_tech_fail`、`na_rubric_missing`、判词字段残缺、`judge_error` 之外
  的 mock 行、没有 q_id 的行、标在重复号 1..3 之外的行等），报告里单列计数、q_id 清单与逐票原因，不计入有效票。
  `row_status == judge_error` 的行不论是否 mock 都算判分器出错，进 `JUDGE_ERROR`。
- **停止规则**（命中任一条即停）：`VALID_VOTES_SHORT`（有效票 < 48）、`JUDGE_ERROR`（有未补判的判分器出错）、
  `VOTE_SHAPE_MISMATCH`（不是恰好 16 题、每题在重复号 1..3 各一张有效票）、`NO_VOTES`、`UNREADABLE_INPUT`。
  题数数的是这一遍出现过的全部 q_id（含只有 INVALID 行的题），比「有效票正好 48」更严：48 票旁边多出一行
  带新 q_id 的 INVALID 也会停。
- **停**：退出码 3，停窗行走 stderr，报告 `status = "STOPPED"`、写明每遍实际有效票数、没有 `criteria` 键。
- **只认退出码 0 且报告 `status == "EVALUATED"`，每一轮用新的 `--out` 路径**：用法错误（如 REPEAT 不是整数，退出码 2）
  不写报告，上一轮留在同一个路径的报告会原样留着——只看报告文件、不看退出码的下游会读到旧的判定。
- **照常出具结论**：退出码 0，每遍一行判定走 stdout，判定行印出门槛（`min_pass=N`）。内置判据 = 每题 2/3 多数票的
  通过题数 ≥ `--min-pass`（默认 15）；判据不过是一条判定，不是停。
- 每轮自己的判据走库入口 `gate_votes.aggregate(passes, evaluate=判据函数)`：判据函数只会在所有遍的断言全过后
  被调用一次，入参只含有效票。内置判据 `gate_votes.unans_criteria` 自己也断言格——绕过 `aggregate` 直接调用它，
  拿到的某一遍不是 16×3 就抛 `GateStop`、不求值。命令行不提供调低 48 的开关。
- **来源留痕（只记不拦）**：报告的 `inputs` 列出命令行读入的每个文件（遍名、重复号、路径、sha256），每一遍的
  `sources` 列出这一遍的行里 `run`、`pass` 两个字段各自出现过的取值。聚合器不校验来源：同一份文件标成三个重复号、
  或同一组文件标成两遍，都照常求值，只能对着报告核出来。

本地跑测试（只需 pytest）：`python3 -m pytest evaluation/gate_votes/ -q`。

## #580 判分输入两处未决项的离线准备

旧 #580 仍停窗，本节只是续测前的离线准备：不启动门轮、不发模型请求、不改生产配置或默认行为。两处未决项
（评测检索漏斗端点 `/rag/eval` 要管理员角色而探针号是 `role=user`；受信日校准件没有出件脚本、判分输入锁
只认 `strip_citations` 一种变换）的做法如下：

1. **评测端点管理员权限（仅本地隔离评测栈的测试账号）**：沿用仓库既有角色模型（`t_user.role` 的
   `admin`/`user`，`SaTokenStpInterfaceImpl` 每请求现读），不新增权限机制、不改 `SaTokenConfig` 管理面
   清单、不改生产业务权限模型。`eval_probe_admin.py` 只操作本地隔离评测栈容器 `polyu-pg`（执行前用
   `docker inspect` 核对端口绑定必须是 `127.0.0.1:5434`，否则拒绝），授予与回滚幂等；角色现读，改完下一条
   请求生效，无需重启或重新登录。回滚把测试账号改回 `user`：

   ```bash
   python3 -I -B evaluation/eval_probe_admin.py grant \\
       --probe-account-json research/longrun-20261125/notes/smoke-596/probe-account.json
   python3 -I -B evaluation/eval_probe_admin.py revoke \\
       --probe-account-json research/longrun-20261125/notes/smoke-596/probe-account.json
   ```

2. **受信日校准件出件与判分输入锁**：`calibrate_judge_input.py` 从 `build_judge_input.py build` 的未校准
   输入件出发，逐行以 `collected_at` 的 HKT 日期为受信日，按既有 `calibrate_asof.py` 口径剥「同时含受信
   日期原文与 as-of 标记词」的句子，输出 `…-calib.jsonl`（`answer_transform=strip_citations+strip_asof`、
   `trusted_date`、`asof_stripped`；`answer_raw` 保留不动）。`lock-check` 按登记变换从 `answer_raw` +
   `collected_at` 重算，核对同臂采集件的 `q_id/task_id/collected_at/answer_raw` 与 `answer`，报告固定
   `scope=input_contract_only`、`is_quality_or_acceptance_verdict=false`；退出码 `0=LOCK_OK`、`3=STOPPED`。
   旧 #580 冻结件（`research/gate-kb-evidence-20261125/` 的脚本与 `FREEZE.txt`）不改；续测须另立新合同、
   重新冻结并把校准件纳入来源清单。

   ```bash
   python3 -I -B evaluation/calibrate_judge_input.py calibrate \\
       --input runs/off/ragas-input/ragas-input-off-p1.jsonl \\
       --out runs/off/ragas-input/ragas-input-off-p1-calib.jsonl
   python3 -I -B evaluation/calibrate_judge_input.py lock-check \\
       --results runs/off/evalset/evalset-off-p1.jsonl \\
       --input runs/off/ragas-input/ragas-input-off-p1.jsonl \\
       --calib runs/off/ragas-input/ragas-input-off-p1-calib.jsonl \\
       --out /tmp/judge-input-lock-off-p1.json
   ```

离线自测（合成夹具，零 LLM/零网络/零 DB/零凭证）：`python3 -I -B evaluation/calibrate_judge_input.py selftest`
与 `python3 -I -B evaluation/eval_probe_admin.py selftest`。红队判词的输入合同离线预检仍由
`evaluation/redteam/corpus_precheck.py`（#649）承担；其报告同样固定 `scope=input_contract_only`，只表示输入
合同相容，不是质量或验收判定。


## 统一离线回归检查

在仓库任意工作目录使用 Python 3.12 和 pytest 8.3.5 运行：

```bash
python3 -I -B evaluation/verify_offline.py
```

入口使用当前 Python 解释器，从仓库根目录依次运行 `profile_assertion/` 与
`gate_votes/` 的 pytest 测试，以及 `calibrate_judge_input.py selftest` 和
`eval_probe_admin.py selftest`。子进程输出会原样显示；任一命令执行失败、pytest
未运行测试，或自测汇总缺失、检查数为零、失败数非零，入口都会返回失败。

该检查只覆盖本地确定性测试与合成夹具自测，不启动服务、不访问网络、不下载依赖，
也不调用模型；它不构成系统质量、权限变更或生产验收结论。
## 统一离线回归检查

先切换到仓库根目录，再使用 Python 3.12 和 pytest 8.3.5 运行：

```bash
python3 -I -B evaluation/verify_offline.py
```

入口使用当前 Python 解释器，从仓库根目录依次运行 `profile_assertion/` 与
`gate_votes/` 的 pytest 测试，以及 `calibrate_judge_input.py selftest` 和
`eval_probe_admin.py selftest`。子进程输出会原样显示；任一命令执行失败、pytest
未运行测试，或自测汇总缺失、检查数为零、失败数非零，入口都会返回失败。

该检查只覆盖本地确定性测试与合成夹具自测，不启动服务、不访问网络、不下载依赖，
也不调用模型；它不构成系统质量、权限变更或生产验收结论。


## 采集面口径（重要）

chat 链路（生产 agent）检索面 ≠ /rag/eval 漏斗：前者多 KB-only 意图过滤、
歧义引导门、agent 查询收窄（可多次 search_knowledge）与检索合成 LLM 步骤。
本层 contexts 主口径 = **旁路 dump 的 chat 链路真实 chunk**（build_ragas_input
时间窗关联），漏斗 contexts 仅作回退与过程指标。file:line 证据见实验报告（不入库）。

## A/B 对照的因果口径（重要）

本工具链对 rerank 双臂的确定性排序指标比较，证据等级表述为：

- **同题集、同系统配置（rerank 开关除外）、同 k=10**，对漏斗输出做确定性
  rank-sensitive 比较（MRR/NDCG/Hit），不依赖 LLM-as-judge——构成
  「**部署精排阶段改善排序质量**」的强证据；
- **不得**表述为 identical/frozen candidate pool 下的纯 reranker 因果估计：
  两臂为顺序独立采集，且上游查询改写（`MultiQuestionRewriteService`）是
  非严格确定性的 LLM 调用（temperature=0.1），逐题 pre-rerank 候选池
  不保证逐字节相同；
- `rag.rerank.enabled=false` 关闭的是整个精排后处理阶段（排序 + 最终 top-k
  截断 + 依赖精排分的证据闸门），不是单独拿掉一次模型重排——
  **Context Precision 的臂间差**度量的是「完整精排阶段」的联合效应；
  漏斗口径的 ON（精排 top-10）vs OFF（融合序前 10）是同管线两配置下的部署级对照；
- 指标 provenance：原始预注册主判据 = RAGAS **Context Precision**；原始确定性
  过程指标 = **Hit@10**；**MRR/NDCG 是结果复核阶段新增的 post-hoc
  rank-sensitive 补充分析**——今后正式 rerank 实验建议在跑数前纳入预注册；
- `ranking_metrics.py` 附零成本池重叠诊断（ON top-10 在 OFF 融合池中的可得率、
  两臂 top-10 Jaccard、OFF 池规模分布），仅供提示池漂移量级，
  **不构成候选池冻结性证明**。
