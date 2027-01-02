# 检索与问答评测

本目录提供离线回归、资料采集、检索排序计算和 RAGAS 评分。完整复评需要自备题集与采集结果。经授权采集和评分时，使用隔离环境与合成或脱敏数据。金标、原始结果、账号文件和评测报告均存放在仓库之外。

## 统一离线回归检查

使用 Python 3.12 和 pytest 8.3.5，在仓库根目录运行以下命令。若在其他目录运行，请将脚本路径换为绝对路径。

```bash
python3 -I -B evaluation/verify_offline.py
```

入口使用当前 Python 解释器，从仓库根目录运行[已登记的 pytest 测试](verify_offline.py)，以及 `calibrate_judge_input.py selftest` 和
`eval_probe_admin.py selftest`。子进程输出会原样显示；任一命令执行失败、pytest
没有通过的测试，或自测汇总缺失、检查数为零、失败数非零，入口都会返回失败。
pytest 正常退出且有通过的测试时，允许同时存在跳过或预期失败的用例。

这些确定性测试仅使用本地合成夹具，无需联网、模型、服务和凭据。线上质量与生产环境需要另行验证。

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

## 环境准备

标准库脚本和 RAGAS 评分脚本可以使用独立的 Python 3.11 环境。仅在需要运行 RAGAS 时安装 [固定版本依赖](requirements.txt)。以下命令从仓库根目录执行，将 `RAGAS_VENV` 设置为仓库之外的虚拟环境目录。

```bash
uv venv "$RAGAS_VENV" --python 3.11
uv pip install --python "$RAGAS_VENV/bin/python" -r evaluation/requirements.txt
```

评分脚本通过 DashScope 兼容端点调用 `qwen-plus` 和 `text-embedding-v4`。仅在获准发起外部调用后，从本地密钥配置为评分进程注入 `BAILIAN_API_KEY`。

## 采集双臂数据

准备隔离评测栈。将 `RAW` 指向仓库外权限受限的新目录，`EVALSET` 指向自备题集，`EVAL_BASE` 指向本地后端的 `/api/ragent` 基址。按已冻结的方案启动两臂，分别采集。在历史 rerank 对照中，关闭臂使用 `rag.rerank.enabled=false` 和 `rag.search.evidence.min-rerank-score=0`，否则启动校验会拒绝依赖精排分的证据闸门。

1. 记录每臂的应用版本和配置。[export_pool.py](export_pool.py) 在本机运行，只读取名为 `polyu-pg` 的容器内由 `postgres` 访问的 `ragent` 库。先查验容器属于本次隔离栈，再运行此命令。
2. 用 [map_gold.py](map_gold.py) 核对题集引用的文本与当次池导出一致。报告未定位的题目。
3. 用 [collect_arms.py](collect_arms.py) 从本地的 `GET /rag/eval` 与 `POST /agent/v1/chat` 采集。将隔离测试管理员的 `user:pass` 通过受限环境变量 `EXP_CREDS` 提供给进程。采集器会复用本机的 `/tmp/polyu-exp-login.json`，每轮先确认该缓存的所属会话，避免不同账号或实例串用。首次冒烟用单独的输出目录并加 `--limit 3`。

```bash
python3 evaluation/export_pool.py --out "$RAW/pool.jsonl"
python3 evaluation/map_gold.py --evalset "$EVALSET" --pool "$RAW/pool.jsonl" --out "$RAW/gold-map.json"
python3 evaluation/collect_arms.py --base "$EVAL_BASE" --arm on --evalset "$EVALSET" --out "$RAW/triples-on.jsonl"
# 切换到关闭臂并确认后端已按目标配置重启，再执行下一行。
python3 evaluation/collect_arms.py --base "$EVAL_BASE" --arm off --evalset "$EVALSET" --out "$RAW/triples-off.jsonl"
```

## 合并输入、评分和汇总

当前检出的 [RAG 聊天链路](../rag/src/main/java/com/nageoffer/ai/ragent/rag/service/pipeline/StreamChatPipeline.java)可通过 `RAG_EVAL_DUMP_FILE` 生成上下文事件。该变量会启用包含原文的明文转储，只用于隔离合成夹具。Agent 采集器调用的是另一条链路。为 Agent 数据准备同一链路、版本和时间窗的转储，或使用空的转储文件，读取标注为 `funnel_fallback` 的检索漏斗上下文。两种来源应分别报告。

准备每臂的 `triples-`、`dump-` 文件与同次采集所用的 gold 映射。以下命令可复用已采集的输入。评分前先核对 `contexts_source` 计数，确保符合评测口径。没有评分预算时仍可运行确定性排序汇总。

```bash
for arm in on off; do
  python3 evaluation/build_ragas_input.py --triples "$RAW/triples-$arm.jsonl" \
    --dump "$RAW/dump-$arm.jsonl" --evalset "$EVALSET" \
    --goldmap "$RAW/gold-map.json" --out "$RAW/ragas-input-$arm.jsonl"
done
python3 evaluation/ranking_metrics.py --dir "$RAW" --evalset "$EVALSET" --out "$RAW/ranking.json"
```

```bash
for arm in on off; do
  "$RAGAS_VENV/bin/python" evaluation/score_ragas.py --input "$RAW/ragas-input-$arm.jsonl" \
    --out "$RAW/scores-full-$arm.jsonl" --tag full
  "$RAGAS_VENV/bin/python" evaluation/score_ragas.py --input "$RAW/ragas-input-$arm.jsonl" \
    --out "$RAW/scores-jitter-$arm.jsonl" --sample 12 --seed 20260927 --tag jitter
done
python3 evaluation/summarize.py --dir "$RAW" --evalset "$EVALSET" --out "$RAW/summary.json"
python3 evaluation/make_calibration_sheet.py --dir "$RAW" --n 20 \
  --blind "$RAW/calibration-blind.csv" --key "$RAW/calibration-key.csv"
```

将盲评表交给人工审核，填写后再用含分数和分层的对账表核对。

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
| `eval_probe_admin.py` | #580 准备：本地隔离评测栈（仅限通过绑定校验的 `polyu-pg`）测试账号的既有 `admin`/`user` 角色授予与回滚；不改生产权限模型、不打印凭据 |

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

## 判分输入的离线校准

以下脚本用于准备隔离评测的测试角色和输入校准件。输入合同校验通过后，质量判定仍按原评测方案进行。

1. **评测端点管理员权限（仅本地隔离评测栈的测试账号）**：沿用仓库既有角色模型（`t_user.role` 的
   `admin`/`user`，`SaTokenStpInterfaceImpl` 每请求现读），不新增权限机制、不改 `SaTokenConfig` 管理面
   清单、不改生产业务权限模型。`eval_probe_admin.py` 只操作本地隔离评测栈容器 `polyu-pg`（执行前用
   `docker inspect` 核对端口与回环地址是否符合[脚本限定的绑定](eval_probe_admin.py)，否则拒绝），授予与回滚幂等；角色现读，改完下一条
   请求生效，无需重启或重新登录。将 `PROBE_ACCOUNT_JSON` 指向隔离栈的测试账号 JSON。回滚把账号改回 `user`。

   ```bash
   python3 -I -B evaluation/eval_probe_admin.py grant \
       --probe-account-json "$PROBE_ACCOUNT_JSON"
   python3 -I -B evaluation/eval_probe_admin.py revoke \
       --probe-account-json "$PROBE_ACCOUNT_JSON"
   ```

2. **受信日校准件出件与判分输入锁**：`calibrate_judge_input.py` 读取既有未校准输入件，逐行以 `collected_at` 的 HKT 日期为受信日，并剥除「同时含受信
   日期原文与 as-of 标记词」的句子，输出 `…-calib.jsonl`（`answer_transform=strip_citations+strip_asof`、
   `trusted_date`、`asof_stripped`；`answer_raw` 保留不动）。`lock-check` 按登记变换从 `answer_raw` +
   `collected_at` 重算，核对同臂采集件的 `q_id/task_id/collected_at/answer_raw` 与 `answer`，报告固定
   `scope=input_contract_only`、`is_quality_or_acceptance_verdict=false`；退出码 `0=LOCK_OK`、`3=STOPPED`。
   续测使用新的运行合同和来源清单，并保留已有冻结文件。

   ```bash
   python3 -I -B evaluation/calibrate_judge_input.py calibrate \
       --input runs/off/ragas-input/ragas-input-off-p1.jsonl \
       --out runs/off/ragas-input/ragas-input-off-p1-calib.jsonl
   python3 -I -B evaluation/calibrate_judge_input.py lock-check \
       --results runs/off/evalset/evalset-off-p1.jsonl \
       --input runs/off/ragas-input/ragas-input-off-p1.jsonl \
       --calib runs/off/ragas-input/ragas-input-off-p1-calib.jsonl \
       --out /tmp/judge-input-lock-off-p1.json
   ```

离线自测（合成夹具，零 LLM/零网络/零 DB/零凭证）：`python3 -I -B evaluation/calibrate_judge_input.py selftest`
与 `python3 -I -B evaluation/eval_probe_admin.py selftest`。红队判词的输入合同离线预检仍由
`evaluation/redteam/corpus_precheck.py`（#649）承担；其报告同样固定 `scope=input_contract_only`，只表示输入
合同相容，不是质量或验收判定。

## 采集面口径（重要）

Agent 聊天可以按意图过滤知识库、处理歧义并收窄查询，一轮可能多次调用 `search_knowledge`。检索漏斗 `/rag/eval` 用于观察检索过程。有匹配的聊天转储时，合并器按采集时间窗匹配上下文。漏斗回退行始终标注 `funnel_fallback`，报告时保留来源。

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
