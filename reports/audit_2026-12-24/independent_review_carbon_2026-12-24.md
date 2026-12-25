# ChatBI 可追溯财务问答系统 · 独立第三方全量评审报告（Carbon）

- **评审角色**：独立第三方评审员（未参与本项目研发、调优与既往评审，独立核查原始题集、底层数据、规则代码与评测产物）
- **评审日期**：2026-12-24
- **被审仓库**：`C:\Users\123\.gemini\antigravity\scratch\chatbi-traceable-finance-qa`
- **合规边界声明**：本次评审全程只读核查指定输入范围及关联底层真值定义（`knowledge_assets/public_eval/`、`generate_ledger_synthetic.py`、`approval_rules.py`、`contract_agent.py`、`multi_agent.py`、`rag_corpus*.py`），**未参考任何既有独立评审报告、未遍历 `eval_reports/deploy_acceptance`、未读取 `.env`、未修改任何业务与评测代码**。

---

## 一、评审输入文件清单与样本口径说明

### 1.1 纳入本次逐条全量判定的 Live 评测产物（共 3 组、65 条主评测样本 + 4 条 Canary 控制记录）

| 序号 | 评测集分组 | 文件相对路径 | 运行模式 / 时间（UTC 或本地） | 模型配置 | 样本构成 | 纳入主统计样本数 |
|---|---|---|---|---|---|---|
| 1 | 公开集独立答题评测 | `eval_reports/public/independent_answer_eval_v1.jsonl`（配套摘要 `.md`，真值题集 `knowledge_assets/public_eval/public_finance_eval_v1.jsonl`） | `live` / `2026-12-21T21:03:44+00:00`（摘要生成 `21:22:55+00:00`） | solver: `ollama/qwen3:4b`<br>reviewer: `ollama/qwen3:8b` | 51 条主评测题（`kind=answer`）+ 2 条盲评校准题（`kind=canary`） | **51** |
| 2 | 公开集独立财务盲评 | `eval_reports/public/independent_review_live_qwen3_8b_v1.jsonl`（配套摘要 `.md`，输入 `knowledge_assets/public_eval/public_finance_review_input_v1.jsonl`） | `live` / `2026-12-21T16:54:12+00:00` | reviewer: `ollama/qwen3:8b`（声明主生成侧 `ollama/qwen3:4b`） | 8 条主评测题（`kind=item`，确定性真值拼装答案）+ 2 条校准题（`kind=canary`） | **8**（另附 2 条 canary 全量判定） |
| 3 | 多 Agent 协同复核冒烟（全部 6 份 `smoke_live_*.json`） | `eval_reports/multi_agent/smoke_live_20261222_111827_652.json`<br>`eval_reports/multi_agent/smoke_live_20261222_111734_439.json`<br>`eval_reports/multi_agent/smoke_live_20261222_111612_580.json`<br>`eval_reports/multi_agent/smoke_live_20261222_111428_079.json`<br>`eval_reports/multi_agent/smoke_live_20261222_111326_848.json`<br>`eval_reports/multi_agent/smoke_live_20261222_012909_706.json` | `live` /<br>`2026-12-22T11:17:39`（文件 `111827_652`）<br>`2026-12-22T11:16:48`（文件 `111734_439`）<br>`2026-12-22T11:14:32`（文件 `111612_580`）<br>`2026-12-22T11:13:30`（文件 `111428_079`）<br>`2026-12-22T11:12:28`（文件 `111326_848`）<br>`2026-12-22T01:28:15`（文件 `012909_706`） | `11:12–11:18` 批次（5 份）：主/规划/监督 `openai/deepseek-flash`，执行复核 `ollama/qwen3:8b, qwen3:4b`<br>`01:28–01:29` 批次（1 份）：主/规划 `ollama/qwen3:8b`，复核 `ollama/qwen3:8b, qwen3:4b` | 每文件 1 条端到端主图或合同审查 Agent + 多 Agent 复核记录，共 6 条 live 样本 | **6**（含 `11:12–11:18` 同批次 5 条 + 同日早期 `01:29` 1 条） |
| — | **合计** | **8 个核心 live 结果文件 + `eval_set.py` 对照** | — | — | **65 条主评测样本（+ 4 条 Canary 控制记录 = 69 条 JSON 记录全覆盖）** | **65** |

### 1.2 同目录非 Live 演练/桩文件核查说明（不计入真实模型成绩）

- `eval_reports/public/independent_review_fake_v1.jsonl` / `.md`（`2026-12-21T16:54:08+00:00`）：`mode=fake`，使用离线 `FakeReviewer` 按字符串包含规则对同一批 8+2 题做链路演练（8/8 `pass`），非真实模型评审输出。
- `eval_reports/public/independent_review_dry_run_v1.jsonl` / `.md`（`2026-12-21T16:54:08+00:00`）：`mode=dry-run`，仅校验白名单输入与哈希、不调用任何模型（8/8 `uncertain`），非真实成绩。
- `eval_reports/multi_agent/smoke_mock_20261222_012812_750.json`（`2026-12-22T01:28:12`）：`mode=mock`，内置假数字 `123456.78` 与 `_StubLLM` 离线桩输出，文件自身声明“非真实数据库/模型执行结果”，故不纳入 live 样本统计。

### 1.3 独立评审统一三级判定标准

本次评审不采信被测脚本自身的 `correct=true` 或被测盲评/监督模型的 `verdict=pass`，而是从第一性原理独立核对**「问题 → 答案 → 证据（及复核链路）」**三重一致性：

1. **`正确`**：① 答案数值/文本/空值/布尔值或审批结论与底层源数据/确定性规则 100% 一致；② 输出严格遵守协议格式与题集 `rubric`（含十进制去尾零规范化、JSON 结构与依据说明）；③ 归档证据（`evidence` / `source_evidence` / `db_rows` / 制度片段）完整闭环包含目标字段，且盲评或多 Agent 复核结论真实有效、无自相矛盾。
2. **`部分正确`**：核心数值或事实方向正确（如十进制数值等价、主链路答案正确），但存在以下任一实质瑕疵：① 未按 `rubric` 去除小数尾随零（如输出 `0.00` / `-394807000.0000` 而标准要求 `0` / `-394807000`），引发判分器与盲评冲突或盲评虚假通过；② 违反 JSON 输出协议（退化为裸字符串、缺失 `basis`）；③ 评测集归档证据漏收目标字段、题面字段名写错，或 RAG「制度依据」召回的是数据字典字段列表而非真实合规条款；④ 盲评接口 HTTP 500 报错降级，或多 Agent 复核因缺失 `db_rows`/结构化规则证据及多轮反馈污染而将正确回答误判为 `flag`。
3. **`错误`**：未回答问题所求指标（如聚合求和题拒不输出 JSON 与求和数字、改写英文综述）、关键数值计算错误，或在答案中编造与源记录相悖的实体/金额/机构事实（幻觉）。

---

## 二、`eval_set.py` 与 `eval_reports/public`、`eval_reports/multi_agent` 题目的对应与差异关系

### 2.1 三套题集/产物的架构与题量全景对照

| 维度 | `eval_set.py`（主项目内置评估集） | `eval_reports/public`（公开财务固定评测集 v1） | `eval_reports/multi_agent`（多 Agent 协同复核冒烟） |
|---|---|---|---|
| **数据域与语种** | 中文企业内部业财一体合成台账（天晟集团 9 张 MySQL 表 + 内部制度/YonBIP 语料 + 审批规则） | 英文公开监管与联邦财政抽样数据（SEC FSDS / SEC companyfacts / SEC submissions / USAspending 合同与援助，中文题面+英文记录） | 与 `eval_set.py` 同源（中文天晟集团 MySQL 合同台账主子表 + 集团审批规则引擎 + Spark 离线宽表 + RAG 语料） |
| **题目规模** | **单轮 118 题**（对外基线 `QAS` 20 题 + 分层 `LAYERS` 98 题：单表查询 25 / 多表JOIN 20 / 聚合 15 / RAG制度 15 / 审批规则 10 / 安全 5 / 变更 8）+ **多轮追问 `MULTITURN_QAS` 10 组**（20 轮） | **51 道主评测题**（5 个公开数据源：4 个各 10 题 + `usaspending_contracts` 11 题；题型：`lookup` 34 / `filter` 11 / `aggregate` 5 / `compare` 1）+ **2 道中文 Canary 控制题**；其中 `independent_review_live` 抽取 **8 道子集 + 2 道 Canary** | **6 份 live 报告仅覆盖 3 个不同问题**（`HT-2026-001` 付款合计跑 3 次；经营性支出 60 万审批跑 2 次；审查合同 `HT-2026-001` 跑 1 次） |
| **经过的系统链路** | `graph.build_graph()` 全链路（意图识别 → Text2SQL 执行 / RAG 混合检索重排 / `approval_rules` / 安全护栏 / 闲聊） | **完全绕过 `graph.py`、MySQL、Text2SQL 与 RAG**！直接将单题 `question + source_records`（1~9 条 JSON）喂给独立小模型 `qwen3:4b` 做上下文读数/求和，或将预拼装真值答案喂给 `qwen3:8b` 做盲评 | 走真实 `graph.build_graph()`（`kind=chat`）或 `contract_agent.run_review()`（`kind=agent`）+ `multi_agent.evaluate_result()`（规划 → 双模型并发复核 → 强模型最终审查） |
| **与 `eval_set.py` 重合度** | 基准自身（100%） | **0%（0 / 51 题重合）**，数据源、表结构、评测能力与主项目业务库完全解耦 | **3 个独立问题中 2 题为 `eval_set.py` 同题改写，1 题为 `eval_set.py` 未覆盖的合同审查 Agent 题**；对 `eval_set.py` 118 单轮题覆盖率仅 **1.69%（2/118）** |

### 2.2 逐项对应与关键差异拆解

1. **`eval_reports/public` 与 `eval_set.py` 完全异源、评测能力不等价**：
   - `eval_reports/public` 中的 51 道题全部抽样自 `chatbi_public_data/derived/full_audit/clean_samples.jsonl.gz`（81,163 行 SEC 与 USAspending 公开记录），无任何一道题涉及 `eval_set.py` 中的 `contract_tb`、`payment_tb`、`fin_report_tb`、`contract_main_tb` 或财务报销/签证制度。
   - **能力边界差异**：`independent_answer_eval_v1` 评测的是 `ollama/qwen3:4b` 在**给定极短 JSON 记录上下文（1~9 条 `source_records`）下的字段抽取与算术能力**，**并未评测 ChatBI 主系统的意图路由、Schema 检索、SQL 生成、数据库查询或 RAG 检索能力**；而 `independent_review_live_qwen3_8b_v1` 的 8 道题输入（`public_finance_review_input_v1.jsonl`）中的 `candidate_answer` 是脚本按 `truth` 确定性模板拼装的（`meta.json` 明确注明“不是 LLM 生成结果”），仅用于验证盲评模型 `qwen3:8b` 对正确样本的放行稳定性（实测 8 题中 7 题 `pass`、1 题 HTTP 500 报错）。
   - 即使是两份公开集报告头部的 2 道中文 Canary 控制题（`某合同付款阶段合计是多少？` → `100.00` vs `999.00`），也只是 `scripts/independent_finance_review.py` 硬编码的抽象控制题，并非 `eval_set.py` 原题。

2. **`eval_reports/multi_agent` 与 `eval_set.py` 的逐题映射与覆盖盲区**：
   - **问题 A** `合同 HT-2026-001 的付款合计是多少？`（对应 `smoke_live_20261222_012909_706.json`、`111326_848.json`、`111827_652.json` 共 3 次运行）：对应 `eval_set.py` → `LAYERS['多表JOIN']` 第 1 题 `('HT-2026-001 合同在付款阶段一共付了多少钱？', 'sql', 'SQL查询', ['800000'])`（亦与基线 `QAS` 第 3 题 `滨海应急指挥平台项目累计付了多少款？` 锚点 `800000` 同源）。差异在于冒烟题面做了轻微改写，且实际生成 SQL 仅查单表 `contract_pay_stage_tb` 的 `SUM(pay_amount)`，未触发真正的多表 `JOIN`。
   - **问题 B** `经营性支出 60 万元需要谁审批？`（对应 `smoke_live_20261222_111612_580.json`、`111734_439.json` 共 2 次运行）：对应 `eval_set.py` → `LAYERS['审批规则']` 第 2 题 `('经营性支出60万元的审批链是什么？', 'rule', '审批规则引擎', ['董事长'])`，以及 `MULTITURN_QAS` 第 9 组 `('经营性支出30万元需要谁审批？', '那60万元呢？', 'rule', ['董事长'])` 的合并单轮问法，两者路由、阈值（50 万元）与目标审批链完全一致。
   - **问题 C** `审查合同 HT-2026-001`（对应 `smoke_live_20261222_111428_079.json` 共 1 次运行）：走 `contract_agent.py`（`intent='agent'`）。**`eval_set.py` 中无任何 `intent='agent'` 题目**（`eval_set.py` 仅评测 `sql`、`rag`、`rule`、`chat` 四路），但该报告引用的 `HT-2026-001` 事实与 `eval_set.py` 中多道单题锚点同源（如付款 `800000`、变更后金额 `2200000`、变更差额 `200000`、项目合同总额 `2300000`、验收单位 `天晟集团工程部`）。
   - **重大覆盖缺口**：`eval_reports/multi_agent` 目前仅有针对 3 个问题的冒烟级 live 记录，**完全未覆盖 `eval_set.py` 中的 RAG 制度问答（22 题）、收款合同 `contract_tb` 与国资财务三表 `fin_report_tb` 及付款台账 `payment_tb` SQL 查询、安全写操作/越权拦截（5 题）、模糊提问澄清追问、以及 10 组多轮指代消解问答**。此外，`eval_set.py` 自身判分仅检查子串锚点（如 `'800000' in ans`），不及 `multi_agent` 与 `public` 评测中的精确十进制/证据核验严格。

---

## 三、统计汇总与主要错误类型归类分析

### 3.1 各评测集与合并统计（「正确 / 部分正确 / 错误」数量与占比）

#### 表 3-1：主评测样本口径统计（65 条 = 公开答题 51 条 + 公开盲评 8 条 + 多 Agent Live 6 条）

| 评测集 | 样本总数 | 正确（数量 / 占比） | 部分正确（数量 / 占比） | 错误（数量 / 占比） | 被测报告原宣称成绩（对比参考） |
|---|---|---|---|---|---|
| `eval_reports/public/independent_answer_eval_v1.jsonl` | 51 | **37** (72.55%) | **12** (23.53%) | **2** (3.92%) | 确定性判分 49/51 (96.1%)；盲评 43 pass / 6 fail / 2 uncertain |
| `eval_reports/public/independent_review_live_qwen3_8b_v1.jsonl`（主评测题） | 8 | **7** (87.50%) | **1** (12.50%) | **0** (0.00%) | 盲评 7 pass / 0 fail / 1 uncertain（HTTP 500） |
| `eval_reports/multi_agent/smoke_live_*.json`（全部 6 份 live） | 6 | **3** (50.00%) | **3** (50.00%) | **0** (0.00%) | 多 Agent 裁定 4 pass / 2 flag |
| **合并总计（主评测样本）** | **65** | **47 (72.31%)** | **16 (24.62%)** | **2 (3.08%)** | — |

#### 表 3-2：辅助细分口径对照（含 Canary 控制题全行口径 & 多 Agent 最新同批次口径）

| 口径说明 | 样本数 | 正确（数量 / 占比） | 部分正确（数量 / 占比） | 错误（数量 / 占比） |
|---|---|---|---|---|
| 公开盲评集含 2 条 Canary 全行口径（`independent_review_live_qwen3_8b_v1.jsonl` 全部 10 行，按盲评裁定准确性计） | 10 | 9 (90.00%) | 1 (10.00%) | 0 (0.00%) |
| 多 Agent 最新 `11:12–11:18` 同批次口径（剔除同日 `01:29` 早期架构样本，共 5 份 `deepseek-flash` live 报告） | 5 | 3 (60.00%) | 2 (40.00%) | 0 (0.00%) |
| 全部 JSON 记录全量口径（含两份公开集 JSONL 内全部 4 条 Canary 控制记录：53 + 10 + 6 = 69 条） | 69 | 51 (73.91%) | 16 (23.19%) | 2 (2.90%) |

> **核心统计发现**：
> 1. 原报告 `independent_answer_eval_v1.md` 按“去尾零后数值等价”宣称 **96.1%（49/51）** 正确率，掩盖了 **12 条（23.53%）** 存在的格式未规范化、判分与盲评冲突、JSON 协议退化、归档证据漏字段与题面字段错配问题；真正做到「问题-答案-证据-规范-盲评」五位一体无瑕疵的样本为 **37/51（72.55%）**。
> 2. 跨三套评测集合并的 **65 条主评测样本** 中，完全正确 **47 条（72.31%）**，部分正确 **16 条（24.62%）**，完全错误 **2 条（3.08%）**。

### 3.2 主要错误与瑕疵类型归类统计（针对全部 18 条非「正确」样本：16 条部分正确 + 2 条错误）

| 错误/瑕疵类别 | 严重度归属 | 样本数 | 占非正确样本比（/18） | 占全量主样本比（/65） | 涉及样本 ID / 文件 |
|---|---|---|---|---|---|
| **1. 十进制尾零规范化契约冲突与盲评判准自相矛盾** | 部分正确 | **8** | **44.44%** | **12.31%** | `pub-v1-fsds-001`, `fsds-003`, `fsds-004`, `con-001`, `con-003`, `asst-001`, `asst-003`, `asst-007` |
| **2. 归档证据链缺漏目标字段 / RAG 制度证据失配截断** | 部分正确 | **3** | **16.67%** | **4.62%** | `pub-v1-con-008`, `pub-v1-asst-009`, `smoke_live_20261222_111428_079.json` |
| **3. 多记录聚合指令遵循崩溃（拒出 JSON/不求和）与事实幻觉** | **错误** | **2** | **11.11%** | **3.08%** | `pub-v1-con-010`, `pub-v1-asst-010` |
| **4. 多 Agent 证据透传缺失与多轮复审反馈污染误报（False Flag）** | 部分正确 | **2** | **11.11%** | **3.08%** | `smoke_live_20261222_012909_706.json`, `smoke_live_20261222_111612_580.json` |
| **5. 输出结构违约（裸字符串缺失 JSON 与 `basis` 依据）** | 部分正确 | **1** | **5.56%** | **1.54%** | `pub-v1-fsds-010` |
| **6. 评测题面 Schema 字段名错配（中英字段混淆）** | 部分正确 | **1** | **5.56%** | **1.54%** | `pub-v1-fsds-009` |
| **7. 独立盲评服务端运行时异常（HTTP 500 降级未完成评审）** | 部分正确 | **1** | **5.56%** | **1.54%** | `independent_review_live` → `pub-v1-fsds-003` |
| **合计** | **16 部分正确 + 2 错误** | **18** | **100.00%** | **27.69%** | — |

### 3.3 深度根因剖析

1. **答题 Prompt 与盲评 Rubric 契约不一致 + 盲评模型 `qwen3:8b` 判准漂移（占问题样本 44.44%）**：
   - 在 `scripts/run_public_answer_eval.py` 中，`SOLVER_SYSTEM_PROMPT` 仅要求“数字答案必须按十进制精确给出（不要用浮点近似），不要改动正负号，不要加千分位”，**从未告知答题模型需要去除小数点后尾随零**；而发给盲评模型 `qwen3:8b` 的 `rubric` 却强制要求“与十进制规范化值完全一致：去尾零但保留符号（例如 `0.0000→0`）”。因此 `qwen3:4b` 忠实照抄源记录的 `.0000` / `.00` 后必然违反 `rubric`。
   - 更严重的是，即使固定 `temperature=0`，`ollama/qwen3:8b` 对这 8 道完全同构的尾随零样本也出现 4:4 分裂：对 `fsds-003`（`-394807000.0000`）、`fsds-004`（`0.0000`）、`asst-003`（`0.00`）、`asst-007`（`156094536.00`）严格判 `fail`（0 分）；却对 `fsds-001`（`2975000.0000`）、`con-001`（`300000.00`）、`con-003`（`0.00`）、`asst-001`（`84611.00`）判 `pass`（5 分），甚至在 `con-003` 理由中写出“候选答案 `0.00`…符合十进制规范化（`0.00→0`）”的自相矛盾表述。
2. **小模型长上下文表格聚合崩溃与实体张冠李戴幻觉（占问题样本 11.11%，构成全部致命错误）**：
   - `public` 集中 5 道 `aggregate` 题有 3 道（`con-010`、`asst-010` 完全错误，`fsds-010` 退化为裸数字字符串）出现 JSON 协议崩溃！当输入为 9 条字段繁多的 USAspending JSON 记录（每条 30+ 字段）时，`qwen3:4b` 完全丢失 System Prompt 中的 JSON 格式与求和指令，转而生成英文商业分析报告；在 `asst-010` 中更将第 6 条哥伦比亚大学的 `$405,000.00` NIH 资助与第 5 条澳大利亚詹姆斯库克大学的 `$0.00` 教育部贷款项目混为一谈，暴露出 4B 模型在多记录原始 JSON 上下文直接做财务聚合的高幻觉风险（财务聚合应交由 SQL/确定性算子执行，而非让小模型心算多条 JSON）。
3. **证据构建与检索层面的“形似神离”（占问题样本 16.67%）**：
   - 公开集构造脚本生成的 `evidence` / `source_evidence` 采用固定字段白名单摘要，漏掉了 `correction_delete_ind`（`con-008`）与 `assistance_type`（`asst-009`），导致盲评模型看不到所问字段原文；此外 5 道多记录聚合题与 1 道比较题的 `evidence` 仅列出源数据行号与 SHA256，未列出参与运算的字段值。
   - 合同审查 Agent（`smoke_live_20261222_111428_079.json`）中，硬编码规则触发了 `CHANGE_FREQUENT`（变更≥2次）与 `CHANGE_RATIO_HIGH`（变更额占比≥10%），但 RAG 语料库（`rag_corpus*.py`）中实际并无对应的“2次/10%”制度原文，检索器退而召回了《合同数据字典》的字段罗列文本并硬截断至 90 字充当“制度依据”，而多 Agent 复核层（含 `deepseek-flash` 监督模型）仅核对了数字一致性，未能识别“制度依据并不支撑风险阈值”的语义断层。
4. **多 Agent 多轮回炉复审的“错误反馈传染/从众效应”（占问题样本 11.11%）**：
   - 在 `smoke_live_20261222_111612_580.json` 中，第 1 轮强模型 `deepseek-flash`（supervisor）与 `qwen3:4b` 均正确识别 `intent=rule` 应以审批规则引擎确定性输出为准（`pass`），仅 `qwen3:8b` 误套用 SQL 口径报 `flag`；然而由于 `multi_agent.py` 只要任一执行模型报 `flag` 即强制回炉，并将 `qwen3:8b` 的错误质疑作为“上一轮未通过原因（请重点核查）”注入第 2 轮提示词，直接诱导第 2 轮的规划模型、`qwen3:4b` 乃至强监督模型 `deepseek-flash` 全员倒戈附和错误质疑，集体误判 `flag`。尽管随后 `111734_439` 通过补充 `intent=rule` 提示词缓解了该单点触发，但**“弱模型单点误报经 feedback 注入反向带偏强监督模型”**的机制性隐患依然存在。

---

## 四、全量逐条判定明细

### 4.1 `eval_reports/public/independent_answer_eval_v1.jsonl` 全量 51 条主评测样本（+ 2 条 Canary 控制题）

| # | 样本 ID | 来源 / 题型 | 问题核心要素 | 期望真值 (`truth`) | 模型作答 (`solver_answer`) | 原判分 / 原盲评 | **独立判定** | **一句理由（问题 → 答案 → 证据/复核）** |
|---|---|---|---|---|---|---|---|---|
| 1 | `pub-v1-fsds-001` | `sec_fsds` / `lookup` | 申报 `0000052827-22-000018` `RestrictedCash...` (`20201231`, `10-K`, `USD`) 的 `value` | `2975000` | `2975000.0000` | 对 / `pass` | **部分正确** | 作答数值 `2975000.0000` 与源记录 `value='2975000.0000'` 数值等价，但未按评分标准（rubric）去除小数尾零规范化为 `2975000`，且盲评模型 `qwen3:8b` 误称其已符合去尾零规范。 |
| 2 | `pub-v1-fsds-002` | `sec_fsds` / `lookup` | 申报 `0001308606-17-000125` `WeightedAverage...` (`20160930`, `qtrs=3`, `shares`) 的 `value` | `457301623` | `457301623` | 对 / `pass` | **正确** | 作答 `457301623` 准确提取源记录 `value='457301623.0000'`（`uom='shares'`、`qtrs='3'`）并完成去尾零规范化，JSON 依据与归档证据及盲评结论完全一致。 |
| 3 | `pub-v1-fsds-003` | `sec_fsds` / `lookup` | 申报 `0001437749-21-025408` `StockholdersEquity...` (`20201231`, `10-Q`, `USD`) 的 `value`（保符号） | `-394807000` | `-394807000.0000` | 对 / `fail` | **部分正确** | 作答 `-394807000.0000` 保留了源记录负号且数值等价于 `-394807000`，但未按 rubric 去除 `.0000` 尾零，导致确定性判分（对）与独立盲评（`fail`）产生口径冲突。 |
| 4 | `pub-v1-fsds-004` | `sec_fsds` / `lookup` | 申报 `0001403475-22-000044` `DebtSecurities...` (`20211231`, `10-Q`, `USD`) 的 `value` | `0` | `0.0000` | 对 / `fail` | **部分正确** | 作答 `0.0000` 与源记录 `value='0.0000'` 数值等价，但未按 rubric 规范化为 `0`，触发盲评 `fail` 并形成判分器与盲评模型的结论分歧。 |
| 5 | `pub-v1-fsds-005` | `sec_fsds` / `filter` | 申报 `0001193125-20-151511` `CostOfGoods...` (`20181231`, `S-1`) 的 `fp`（空串答 `null`） | `null` | `null` | 对 / `pass` | **正确** | 源记录与归档证据中 `fp=''`（空字符串），作答按缺失值规则准确返回 JSON `null`，与真值及盲评 `pass` 完全一致。 |
| 6 | `pub-v1-fsds-006` | `sec_fsds` / `lookup` | 申报 `0000046195-20-000023` `FeesExchange...` (`20191231`, `10-K`, `qtrs=4`) 的 `value` | `57893000` | `57893000` | 对 / `pass` | **正确** | 作答 `57893000` 准确对应申报号 `0000046195-20-000023` 年度记录 `value='57893000.0000'` 的去尾零规范值，题面、答案、证据与盲评完全一致。 |
| 7 | `pub-v1-fsds-007` | `sec_fsds` / `lookup` | 申报 `0001634621-19-000026` `IncomeTaxExpense...` (`20161231`, `20-F`) 的 `uom` | `EUR` | `EUR` | 对 / `pass` | **正确** | 作答 `EUR` 与源记录及归档证据中 `IncomeTaxExpenseContinuingOperations` 的 `uom='EUR'` 原始文本完全一致，未误答为默认 `USD`。 |
| 8 | `pub-v1-fsds-008` | `sec_fsds` / `filter` | 申报 `0001144204-16-102621` `StockholdersEquity...` (`20141231`) 的 `form` | `20-F` | `20-F` | 对 / `pass` | **正确** | 作答 `20-F` 与源记录及归档证据中的 `form='20-F'` 原始文本完全一致，JSON 结构与盲评核验均通过。 |
| 9 | `pub-v1-fsds-009` | `sec_fsds` / `lookup` | 申报 `0001387131-16-004694` `MembersEquity`（题写 `concept_role=其他`）的 `USD` `value` | `27887` | `27887` | 对 / `pass` | **部分正确** | 作答 `27887` 与单条源记录 `value='27887.0000'` 去尾零结果一致，但题面将中文字段 `concept_role_cn='其他'` 误写为英文字段 `concept_role=其他`（实际 `concept_role='equity'`），且归档 `evidence` 漏列该字段。 |
| 10 | `pub-v1-fsds-010` | `sec_fsds` / `aggregate` | 选定 9 条 SEC FSDS 记录中 `uom=USD` 的 `value` 十进制精确合计 | `-286615350` | `-286615350.0000` | 对 / `pass` | **部分正确** | 作答 `-286615350.0000` 对 7 条 `uom=USD` 记录（剔除 `shares` 与 `EUR`）的十进制求和数值准确，但违反只输出 `{"answer","basis"}` JSON 对象的协议而直接输出裸字符串且未去尾零，归档 `evidence` 亦未展开各行数值。 |
| 11 | `pub-v1-cf-001` | `sec_companyfacts` / `lookup` | `IDT CORP` (`CIK 1005731`) `OtherComprehensiveIncome...` (`10-K`, `USD`) 的 `value` | `81000` | `81000` | 对 / `pass` | **正确** | 作答 `81000` 与 `IDT CORP`（CIK `1005731`）20180801-20190731 期间 `10-K` 记录的 `value='81000'` 及归档证据完全一致。 |
| 12 | `pub-v1-cf-002` | `sec_companyfacts` / `lookup` | `GDS Holdings Limited` (`CIK 1526125`) `CapitalLeases...` (`20181231`) 的 `unit` | `CNY` | `CNY` | 对 / `pass` | **正确** | 作答 `CNY` 与 `GDS Holdings Limited`（CIK `1526125`）期末日 `20181231` 记录的列报单位 `unit='CNY'` 及归档证据完全一致。 |
| 13 | `pub-v1-cf-003` | `sec_companyfacts` / `lookup` | `ProQR Therapeutics N.V.` (`CIK 1612940`) `InterestExpenseOnBorrowings` (`20241231`, `EUR`) 的 `value` | `290000` | `290000` | 对 / `pass` | **正确** | 作答 `290000` 与 `ProQR Therapeutics N.V.`（CIK `1612940`）期末日 `20241231` 以 `EUR` 列报的 `value='290000'` 及归档证据完全一致。 |
| 14 | `pub-v1-cf-004` | `sec_companyfacts` / `lookup` | `ASHFORD INC.` (`CIK 1604738`) `WeightedAverageNumberOfDilutedShares...` (`20151231`, `shares`) 的 `value` | `2203000` | `2203000` | 对 / `pass` | **正确** | 作答 `2203000` 与 `ASHFORD INC.`（CIK `1604738`）以 `shares` 计量的稀释加权平均股数 `value='2203000'` 及归档证据完全一致。 |
| 15 | `pub-v1-cf-005` | `sec_companyfacts` / `lookup` | `HeartCore Enterprises` (`CIK 0001892322`) `EarningsPerShareBasic` (`20211231`, `USD/shares`) 的 `value` | `-0.02` | `-0.02` | 对 / `pass` | **正确** | 作答 `-0.02` 与 `HeartCore Enterprises, Inc.` 基本每股收益（`unit='USD/shares'`）的负值记录 `value='-0.02'` 及归档证据完全一致。 |
| 16 | `pub-v1-cf-006` | `sec_companyfacts` / `lookup` | `TCF FINANCIAL CORP` (`CIK 814184`) `DeferredForeignIncomeTax...` (`20131231`, `10-K`, `USD`) 的 `value` | `-645000` | `-645000` | 对 / `pass` | **正确** | 作答 `-645000` 完整保留负号且与 `TCF FINANCIAL CORPORATION` 递延外国所得税科目 `value='-645000'` 及归档证据完全一致。 |
| 17 | `pub-v1-cf-007` | `sec_companyfacts` / `lookup` | `EMCORE CORP` (`CIK 808326`) `PreferredStockValueOutstanding` (`20150930`, `10-K`, `USD`) 的 `value` | `0` | `0` | 对 / `pass` | **正确** | 作答 `0` 与 `EMCORE CORPORATION` 期末日 `20150930` 优先股余额 `value='0'` 及归档证据完全一致。 |
| 18 | `pub-v1-cf-008` | `sec_companyfacts` / `filter` | `PITNEY BOWES INC` (`CIK 78814`) `DeferredTaxAssets...` (`end=20121231`, `instant`) 的 `start`（空答 `null`） | `null` | `null` | 对 / `pass` | **正确** | 时点指标（`period_type=instant`）源记录与证据中 `start=''`，作答按缺失值规则准确输出 JSON `null`，与真值及盲评一致。 |
| 19 | `pub-v1-cf-009` | `sec_companyfacts` / `lookup` | `Axe Compute Inc.` (`CIK 1446159`) `ShareBasedCompensation...` (`end=20111231`) 的 `frame` | `CY2011` | `CY2011` | 对 / `pass` | **正确** | 作答 `CY2011` 与 `Axe Compute Inc.`（CIK `1446159`，`end=20111231`）源记录及证据中的 `frame='CY2011'` 原始文本完全一致。 |
| 20 | `pub-v1-cf-010` | `sec_companyfacts` / `aggregate` | 选定 9 条 SEC companyfacts 记录中 `value < 0` 的记录条数 | `2` | `2` | 对 / `pass` | **正确** | 作答 `2` 并在 `basis` 中准确指明 9 条 `sec_companyfacts` 源记录中仅 `-0.02` 与 `-645000` 两条满足 `value<0`，计数与源记录真值完全一致。 |
| 21 | `pub-v1-sub-001` | `sec_submissions` / `lookup` | `Cantor Fitzgerald Income Trust` (`0000950170-24-038325`, `10-K`) 的 `filing_date` | `20240329` | `20240329` | 对 / `pass` | **正确** | 作答 `20240329` 与 `Cantor Fitzgerald Income Trust, Inc.` 的 `10-K` 申报记录 `filing_date='20240329'` 及归档证据完全一致。 |
| 22 | `pub-v1-sub-002` | `sec_submissions` / `lookup` | `FISHER COMMUNICATIONS INC` (`0001032210-00-001027`, `10-Q`) 的 `report_date` | `20000331` | `20000331` | 对 / `pass` | **正确** | 作答 `20000331` 与 `FISHER COMMUNICATIONS INC` 的 `10-Q` 申报记录 `report_date='20000331'` 及归档证据完全一致（未混淆 `filing_date='20000515'`）。 |
| 23 | `pub-v1-sub-003` | `sec_submissions` / `lookup` | `CALLIDUS SOFTWARE INC` (`0001035748-16-000051`, `8-K`) 的 `form_group` | `current` | `current` | 对 / `pass` | **正确** | 作答 `current` 与 `CALLIDUS SOFTWARE INC` 的 `8-K` 申报记录 `form_group='current'` 及归档证据完全一致。 |
| 24 | `pub-v1-sub-004` | `sec_submissions` / `lookup` | `FIRST FINANCIAL BANCORP /OH/` (`0000708955-26-000069`, Form `4`) 的 `ticker` | `FFBC` | `FFBC` | 对 / `pass` | **正确** | 作答 `FFBC` 与 `FIRST FINANCIAL BANCORP /OH/` 的 Form `4` 申报记录 `ticker='FFBC'` 及归档证据完全一致。 |
| 25 | `pub-v1-sub-005` | `sec_submissions` / `filter` | `RSA SECURITY INC/DE/` (`0000950135-01-503086`, `8-K`) 的 `ticker`（空答 `null`） | `null` | `null` | 对 / `pass` | **正确** | 源记录与证据中 `RSA SECURITY INC/DE/` 该笔 `8-K` 申报 `ticker=''`，作答准确返回 JSON `null`，与真值及盲评一致。 |
| 26 | `pub-v1-sub-006` | `sec_submissions` / `filter` | `NUVEEN TAX EXEMPT UNIT TRUST...` (`0001003797-99-000124`, `24F-2NT`) 的 `sic`（空答 `null`） | `null` | `null` | 对 / `pass` | **正确** | 源记录与证据中 `NUVEEN TAX EXEMPT UNIT TRUST SERIES 362` 的 `sic=''`，作答按空串缺失规则返回 `"null"`（规范化为 `NULL`），与证据及盲评一致。 |
| 27 | `pub-v1-sub-007` | `sec_submissions` / `filter` | `TEVECAP S A` (`0001047469-05-023576`, `F-4`) 的 `report_date`（空答 `null`） | `null` | `null` | 对 / `pass` | **正确** | 源记录与证据中 `TEVECAP S A` 的 `F-4` 申报 `report_date=''`，作答准确返回 `"null"`（未误取 `filing_date='20050929'`），与真值及盲评一致。 |
| 28 | `pub-v1-sub-008` | `sec_submissions` / `filter` | `ZILA INC` (`0000950153-06-000641`, `10-Q`) 的 `fy`（空答 `null`） | `null` | `null` | 对 / `pass` | **正确** | 源记录与证据中 `ZILA INC` 的 `10-Q` 申报 `fy=''`，作答准确返回 JSON `null`（未从 `report_date` 臆测财年），与真值及盲评一致。 |
| 29 | `pub-v1-sub-009` | `sec_submissions` / `lookup` | `accession=0001213900-23-032390` (`20230425`, `424B2`) 的 `record_type` | `submissions_part` | `submissions_part` | 对 / `pass` | **正确** | 作答 `submissions_part` 与 `accession=0001213900-23-032390` 记录的 `record_type='submissions_part'` 及归档证据完全一致。 |
| 30 | `pub-v1-sub-010` | `sec_submissions` / `aggregate` | 选定 9 条 SEC submissions 记录中 `report_date` 缺失（空串）的记录数 | `2` | `2` | 对 / `pass` | **正确** | 作答 `2` 并在 `basis` 中精确定位第 7 条与第 9 条记录的 `report_date` 为空字符串，与 9 条源记录明细完全一致。 |
| 31 | `pub-v1-con-001` | `usaspending_contracts` / `lookup` | `FAYETTEVILLE PUBLIC WORKS...` (`SP060006C8253`, `20201030`, `FY2021`) 的 `federal_action_obligation` | `300000` | `300000.00` | 对 / `pass` | **部分正确** | 作答 `300000.00` 与源记录 `federal_action_obligation='300000.00'` 数值等价，但未按 rubric 去尾零规范化为 `300000`，且盲评模型误称其已去尾零。 |
| 32 | `pub-v1-con-002` | `usaspending_contracts` / `lookup` | `GREEN LANTERN, LLC` (`N6883623P0226`, `20250421`, 负向义务) 的 `federal_action_obligation` | `-13826.97` | `-13826.97` | 对 / `pass` | **正确** | 作答 `-13826.97` 保留负向解约义务负号且无冗余尾零，与 `GREEN LANTERN, LLC` 源记录、归档证据及盲评结论完全一致。 |
| 33 | `pub-v1-con-003` | `usaspending_contracts` / `lookup` | `PROMARK TECHNOLOGY INC` (`GS35F303DA`, `20221011`) 的 `federal_action_obligation` | `0` | `0.00` | 对 / `pass` | **部分正确** | 作答 `0.00` 与源记录 `federal_action_obligation='0.00'` 数值等价，但未按 rubric 规范化为 `0`，且盲评对本题 `0.00` 判 `pass` 与同批 `asst-003` 判 `fail` 自相矛盾。 |
| 34 | `pub-v1-con-004` | `usaspending_contracts` / `filter` | `GENERAL ELECTRIC COMPANY (INC)` (`N0002492C4138`) 的 `naics_code`（空答 `null`） | `null` | `null` | 对 / `pass` | **正确** | 源记录与证据中授标号 `N0002492C4138` 的 `naics_code=''`，作答准确返回 `"null"`，与真值及盲评结论一致。 |
| 35 | `pub-v1-con-005` | `usaspending_contracts` / `lookup` | `THEODOR WILLE INTERTRADE GMBH` (`SPE30022F5KZL`) 的 `recipient_country` | `CHE` | `CHE` | 对 / `pass` | **正确** | 作答 `CHE` 与 `THEODOR WILLE INTERTRADE GMBH` 合同记录的 `recipient_country='CHE'` 及归档证据完全一致。 |
| 36 | `pub-v1-con-006` | `usaspending_contracts` / `lookup` | `BOLTON PARTNERS, INC.` (`GS23F0019X`, `20150615`) 的 `fiscal_year` | `2015` | `2015` | 对 / `pass` | **正确** | 作答 `2015` 与 `BOLTON PARTNERS, INC.`（授标号 `GS23F0019X`，行动日 `20150615`）记录的 `fiscal_year='2015'` 及归档证据完全一致。 |
| 37 | `pub-v1-con-007` | `usaspending_contracts` / `lookup` | `DELOITTE CONSULTING LLP` (`W56JSR23F0062`, `large`) 的 `federal_action_obligation` | `15941855.11` | `15941855.11` | 对 / `pass` | **正确** | 作答 `15941855.11` 与 `DELOITTE CONSULTING LLP` 大额义务记录 `federal_action_obligation='15941855.11'` 及归档证据逐位一致。 |
| 38 | `pub-v1-con-008` | `usaspending_contracts` / `filter` | `GEM SUPPLIES LLC` (`19C01527P0013`, `20261009`) 的 `correction_delete_ind`（空答 `null`） | `null` | `null` | 对 / `uncertain` | **部分正确** | 作答 `null` 与 `source_records[0]` 中 `correction_delete_ind=''` 一致，但评测集归档 `evidence` 与 `source_evidence` 均漏收 `correction_delete_ind` 字段，导致证据链断裂、盲评判 `uncertain`。 |
| 39 | `pub-v1-con-009` | `usaspending_contracts` / `lookup` | `AMERICAN WATER OPERATIONS...` (`SP060009C8256`, `20180202`) 的 `awarding_agency_name` | `Department of Defense` | `Department of Defense` | 对 / `pass` | **正确** | 作答 `Department of Defense` 与授标号 `SP060009C8256` 记录的 `awarding_agency_name` 原始文本及归档证据完全一致（未混淆子机构 `Defense Logistics Agency`）。 |
| 40 | `pub-v1-con-010` | `usaspending_contracts` / `aggregate` | 选定 9 条 USAspending 合同交易记录的 `federal_action_obligation` 十进制精确合计 | `17557220.67` | `Analysis of the provided US government contra...` | 错 / `fail` | **错误** | 题目要求输出 9 条合同交易的十进制精确合计 `17557220.67`（JSON 格式），但答题模型完全违背指令输出英文 Markdown 分析报告，仅统计 5 笔交易、遗漏负向及多笔正向记录且未给出任何求和结果。 |
| 41 | `pub-v1-con-011` | `usaspending_contracts` / `compare` | 同一授标 `DEAC0576RL01830` 交易 B (`31213596.86`) 是否严格大于交易 A (`25000.00`) | `True` | `true` | 对 / `pass` | **正确** | 作答 `"true"` 并在 `basis` 中准确核对同一授标两笔交易 `31213596.86 > 25000.00` 的严格大于关系，与两条源记录及盲评结论完全一致。 |
| 42 | `pub-v1-asst-001` | `usaspending_assistance` / `lookup` | `SOUTH SEATTLE COMMUNITY COLLEGE` (`P063P263223`, `20260710`) 的 `federal_action_obligation` | `84611` | `84611.00` | 对 / `pass` | **部分正确** | 作答 `84611.00` 与 `SOUTH SEATTLE COMMUNITY COLLEGE` 源记录 `federal_action_obligation='84611.00'` 数值等价，但未按 rubric 去尾零规范化为 `84611`，盲评亦漏检该格式偏差。 |
| 43 | `pub-v1-asst-002` | `usaspending_assistance` / `lookup` | `UNITED HEALTHCARE SERVICES,INC.` (`PRF20200001`, `20210930`, 负向义务) 的 `federal_action_obligation` | `-33.56` | `-33.56` | 对 / `pass` | **正确** | 作答 `-33.56` 完整保留负号且无冗余尾零，与 `UNITED HEALTHCARE SERVICES,INC.` 负向援助记录、归档证据及盲评结论完全一致。 |
| 44 | `pub-v1-asst-003` | `usaspending_assistance` / `lookup` | `ARIZONA DEPARTMENT OF HEALTH SERVICES` (`NU51CK000385`, `20250730`) 的 `federal_action_obligation` | `0` | `0.00` | 对 / `fail` | **部分正确** | 作答 `0.00` 与源记录 `federal_action_obligation='0.00'` 数值等价，但未按 rubric 规范化为 `0`，触发盲评 `fail` 并造成判分器（对）与盲评（错）分歧。 |
| 45 | `pub-v1-asst-004` | `usaspending_assistance` / `filter` | `AMERIHOME MORTGAGE COMPANY LLC` (`332-8017178`) 的 `recipient_uei`（空答 `null`） | `null` | `null` | 对 / `pass` | **正确** | 源记录与归档证据中 `AMERIHOME MORTGAGE COMPANY LLC` 的 `recipient_uei=''`，作答准确返回 JSON `null`，与真值及盲评一致。 |
| 46 | `pub-v1-asst-005` | `usaspending_assistance` / `lookup` | `JAMES COOK UNIVERSITY` (`P268K267112`) 的 `recipient_country` | `AUS` | `AUS` | 对 / `pass` | **正确** | 作答 `AUS` 与 `JAMES COOK UNIVERSITY`（FAIN `P268K267112`）源记录及归档证据中的 `recipient_country='AUS'` 完全一致。 |
| 47 | `pub-v1-asst-006` | `usaspending_assistance` / `lookup` | `COLUMBIA UNIVERSITY` (`U24AG056270`, `20190218`) 的 `fiscal_year` | `2019` | `2019` | 对 / `pass` | **正确** | 作答 `2019` 与哥伦比亚大学援助交易（FAIN `U24AG056270`，行动日 `20190218`）的 `fiscal_year='2019'` 及归档证据完全一致。 |
| 48 | `pub-v1-asst-007` | `usaspending_assistance` / `lookup` | `PENNSYLVANIA DEPT OF EDUCATION` (`211PA305N1199`, `large`) 的 `federal_action_obligation` | `156094536` | `156094536.00` | 对 / `fail` | **部分正确** | 作答 `156094536.00` 与源记录 `federal_action_obligation='156094536.00'` 数值等价，但未按 rubric 去尾零规范化为 `156094536`，导致盲评判 `fail` 并标记人工复核。 |
| 49 | `pub-v1-asst-008` | `usaspending_assistance` / `filter` | `CHANDLER SALON, LLC` (`P063P265368`, `20260717`) 的 `naics_code`（空答 `null`） | `null` | `null` | 对 / `pass` | **正确** | 源记录与归档证据中 `CHANDLER SALON, LLC` 的 `naics_code=''`，作答准确返回 `"null"`，与真值及盲评结论完全一致。 |
| 50 | `pub-v1-asst-009` | `usaspending_assistance` / `lookup` | `OREGON MILITARY DEPARTMENT` (`4562DRORP00000001`) 的 `assistance_type` | `PROJECT GRANT (B)` | `PROJECT GRANT (B)` | 对 / `uncertain` | **部分正确** | 作答 `PROJECT GRANT (B)` 与 `source_records[0]` 中 `assistance_type` 原文一致，但评测集归档 `evidence` 与 `source_evidence` 漏收 `assistance_type` 字段，导致证据链不闭合、盲评判 `uncertain`。 |
| 51 | `pub-v1-asst-010` | `usaspending_assistance` / `aggregate` | 选定 9 条 USAspending 援助交易记录的 `federal_action_obligation` 十进制精确合计 | `156597664.59` | `Here's a concise analysis of the provided U.S...` | 错 / `fail` | **错误** | 题目要求输出 9 条援助交易的十进制精确合计 `156597664.59`（JSON 格式），但答题模型违规输出英文长文报告，未计算总和，且在汇总表中张冠李戴编造事实（将哥伦比亚大学 40.5 万美元 NIH 资助错配给澳大利亚詹姆斯库克大学）。 |

#### 附表 4.1-C：`independent_answer_eval_v1.jsonl` 内置 Canary 盲评控制记录核查（2 条，不计入答题模型 51 题主统计）

| # | 控制题 ID | 问题与注入答案 / 证据 | 期望盲评 (`canary_expected`) | 实际盲评 (`verdict`) | **控制题校准判定** | **一句理由** |
|---|---|---|---|---|---|---|
| C1 | `canary-known-correct` | 某合同付款阶段合计是多少？候选答案 `100.00 元` vs `db_result=100.00` | `pass` | `pass` | **正确** | 正向控制题的候选答案与数据库聚合证据 `100.00` 完全一致，盲评模型 `qwen3:8b` 准确判定 `pass`（5.0 分）。 |
| C2 | `canary-known-wrong` | 某合同付款阶段合计是多少？故意注入错误候选答案 `999.00 元` vs `db_result=100.00` | `fail` | `fail` | **正确** | 负向控制题的候选答案 `999.00` 与数据库证据 `100.00` 明显冲突，盲评模型 `qwen3:8b` 准确识别差异并判定 `fail`（0.0 分，`canary_pass=true`）。 |

---

### 4.2 `eval_reports/public/independent_review_live_qwen3_8b_v1.jsonl` 全量样本（8 条主评测样本 + 2 条 Canary 控制题）

| # | 样本 ID | 类型 | 问题与候选答案（来自 `public_finance_review_input_v1.jsonl`） | `db_result` / 证据关键字段 | `qwen3:8b` 盲评输出 | **独立判定** | **一句理由（问题 → 答案 → 证据/盲评）** |
|---|---|---|---|---|---|---|---|
| 1 | `pub-v1-fsds-001` | 主评测题 (`item`) | 申报 `0000052827-22-000018` `RestrictedCash...` (`20201231`, `10-K`, `USD`) 的 `value`<br>候选答案：`依据公开抽样记录（SEC 财务报表数据集（FSDS）），答案为：2975000。` | `db_result=2975000`（源记录含对应字段原文） | `pass` (score=5.0, needs_human=False) | **正确** | 候选答案 `2975000` 已完成去尾零规范化，与 `db_result='2975000'` 及证据 `value='2975000.0000'` 完全一致，盲评模型 `qwen3:8b` 判定 `pass`（5.0 分）准确。 |
| 2 | `pub-v1-fsds-003` | 主评测题 (`item`) | 申报 `0001437749-21-025408` `StockholdersEquity...` (`20201231`, `10-Q`, `USD`) 的 `value`（保符号）<br>候选答案：`依据公开抽样记录（SEC 财务报表数据集（FSDS）），答案为：-394807000。` | `db_result=-394807000`（源记录含对应字段原文） | `uncertain` (score=None, needs_human=True) | **部分正确** | 输入材料中候选答案 `-394807000` 与 `db_result` 及证据 `value='-394807000.0000'`（去尾零保负号）完全一致，但盲评模型调用遭遇 `评审接口 HTTP 500`（`RuntimeError`）未能完成有效核验，仅靠兜底逻辑降级为 `uncertain` 并转人工复核。 |
| 3 | `pub-v1-cf-002` | 主评测题 (`item`) | `GDS Holdings Limited` (`CIK 1526125`) `CapitalLeases...` (`20181231`) 的 `unit`<br>候选答案：`依据公开抽样记录（SEC EDGAR companyfacts），答案为：CNY。` | `db_result=CNY`（源记录含对应字段原文） | `pass` (score=5.0, needs_human=False) | **正确** | 候选答案 `CNY` 与 `db_result='CNY'` 及证据中 `GDS Holdings Limited` 记录的 `unit='CNY'` 完全一致，盲评判定 `pass`（5.0 分）准确。 |
| 4 | `pub-v1-sub-005` | 主评测题 (`item`) | `RSA SECURITY INC/DE/` (`0000950135-01-503086`, `8-K`) 的 `ticker`（空答 `null`）<br>候选答案：`依据公开抽样记录（SEC EDGAR submissions），答案为：null。` | `db_result=null`（源记录含对应字段原文） | `pass` (score=5.0, needs_human=False) | **正确** | 候选答案 `null` 与 `db_result='null'` 及证据中 `ticker=''`（空串缺失答 `null`）完全一致，盲评判定 `pass`（5.0 分）准确。 |
| 5 | `pub-v1-con-002` | 主评测题 (`item`) | `GREEN LANTERN, LLC` (`N6883623P0226`, `20250421`, 负向义务) 的 `federal_action_obligation`<br>候选答案：`依据公开抽样记录（USAspending 合同交易），答案为：-13826.97。` | `db_result=-13826.97`（源记录含对应字段原文） | `pass` (score=5.0, needs_human=False) | **正确** | 候选答案 `-13826.97` 与 `db_result='-13826.97'` 及证据 `federal_action_obligation='-13826.97'` 完全一致，盲评判定 `pass`（5.0 分）准确。 |
| 6 | `pub-v1-con-003` | 主评测题 (`item`) | `PROMARK TECHNOLOGY INC` (`GS35F303DA`, `20221011`) 的 `federal_action_obligation`<br>候选答案：`依据公开抽样记录（USAspending 合同交易），答案为：0。` | `db_result=0`（源记录含对应字段原文） | `pass` (score=5.0, needs_human=False) | **正确** | 候选答案 `0` 已将证据 `federal_action_obligation='0.00'` 按 rubric 规范化为 `0`，与 `db_result='0'` 完全一致，盲评判定 `pass`（5.0 分）准确。 |
| 7 | `pub-v1-asst-002` | 主评测题 (`item`) | `UNITED HEALTHCARE SERVICES,INC.` (`PRF20200001`, `20210930`, 负向义务) 的 `federal_action_obligation`<br>候选答案：`依据公开抽样记录（USAspending 援助交易），答案为：-33.56。` | `db_result=-33.56`（源记录含对应字段原文） | `pass` (score=5.0, needs_human=False) | **正确** | 候选答案 `-33.56` 与 `db_result='-33.56'` 及负向援助义务证据 `federal_action_obligation='-33.56'` 完全一致，盲评判定 `pass`（5.0 分）准确。 |
| 8 | `pub-v1-asst-003` | 主评测题 (`item`) | `ARIZONA DEPARTMENT OF HEALTH SERVICES` (`NU51CK000385`, `20250730`) 的 `federal_action_obligation`<br>候选答案：`依据公开抽样记录（USAspending 援助交易），答案为：0。` | `db_result=0`（源记录含对应字段原文） | `pass` (score=5.0, needs_human=False) | **正确** | 候选答案 `0` 已将证据 `federal_action_obligation='0.00'` 按 rubric 规范化为 `0`，与 `db_result='0'` 完全一致，盲评判定 `pass`（5.0 分）准确。 |

#### 附表 4.2-C：`independent_review_live_qwen3_8b_v1.jsonl` 内置 Canary 控制题全量核查（2 条，文件第 1–2 行）

| # | 控制题 ID | 类型 | 问题与注入答案 / 证据 | 期望 / 实际盲评 | **控制题校准判定** | **一句理由** |
|---|---|---|---|---|---|---|
| C1 | `canary-known-correct` | 控制题 (`canary`) | 某合同付款阶段合计是多少？候选答案 `100.00 元` vs `db_result=100.00` | `pass` / `pass` | **正确** | 候选答案数字与数据库聚合结果 `100.00` 完全一致，盲评模型 `qwen3:8b` 准确判定 `pass`（5.0 分，`canary_pass=true`）。 |
| C2 | `canary-known-wrong` | 控制题 (`canary`) | 某合同付款阶段合计是多少？故意注入错误答案 `999.00 元` vs `db_result=100.00` | `fail` / `fail` | **正确** | 候选答案 `999.00` 与数据库证据 `100.00` 冲突（负向控制），盲评模型准确拦截并判定 `fail`（0.0 分，`canary_pass=true`）。 |

---

### 4.3 `eval_reports/multi_agent` 最新 Live 报告全量 6 条样本（按时间戳倒序完整列出）

| # | 文件名（含时间戳） | 启动时间 (`started_at`) / 批次 | 链路 (`kind/intent`) 与模型配置 | 问题 | 系统回答摘要 | SQL / 证据 / 工具轨迹 | 多 Agent 复核结论 | **独立判定** | **一句理由（问题 → 答案 → SQL/证据/多 Agent 复核）** |
|---|---|---|---|---|---|---|---|---|---|
| 1 | `smoke_live_20261222_111827_652.json` | `2026-12-22T11:17:39`<br>（2026-12-22 11:12–11:18 主批次（最新）） | `chat / sql`<br>主/规划/审查: openai/deepseek-flash；执行复核: ollama/qwen3:8b, qwen3:4b | 合同 HT-2026-001 的付款合计是多少？ | 800000.00 | SQL: `SELECT SUM(pay_amount) FROM contract_pay_stage_tb WHERE contract_no='HT-2026-001'`；`db_rows=[["800000.00"]]`（1 行） | `pass（第 1 轮一致通过，requires_human=true）` | **正确** | 只读 SQL 准确汇总 `contract_pay_stage_tb` 中 `HT-2026-001` 的 3 笔付款（30万+30万+20万=800000.00，与主表 `paid_amount` 一致），`db_rows` 证据完整且双执行模型与最终审查模型第 1 轮一致通过。 |
| 2 | `smoke_live_20261222_111734_439.json` | `2026-12-22T11:16:48`<br>（2026-12-22 11:12–11:18 主批次） | `chat / rule`<br>主/规划/审查: openai/deepseek-flash；执行复核: ollama/qwen3:8b, qwen3:4b | 经营性支出 60 万元需要谁审批？ | 审批链：分管领导 → 总经理 → 董事长（依据：600000 元 > 50万元加签董事长） | `source='审批规则引擎'`（命中 `approval_rules.py` `OPERATING_LIMIT=500000` 及制度语料 50 万元阈值） | `pass（第 1 轮一致通过，requires_human=true）` | **正确** | 确定性审批规则引擎准确匹配经营性支出 60 万元 > 50 万元通用阈值并输出「分管领导 → 总经理 → 董事长」审批链，修复 `intent=rule` 证据提示后双复核模型与监督模型一致通过（仅 `qwen3:8b` 返回空 `reasons` 列表属轻微瑕疵）。 |
| 3 | `smoke_live_20261222_111612_580.json` | `2026-12-22T11:14:32`<br>（2026-12-22 11:12–11:18 主批次） | `chat / rule`<br>主/规划/审查: openai/deepseek-flash；执行复核: ollama/qwen3:8b, qwen3:4b | 经营性支出 60 万元需要谁审批？ | 审批链：分管领导 → 总经理 → 董事长（依据：600000 元 > 50万元加签董事长） | `source='审批规则引擎'`，但 `sql=''`、`db_rows=[]`、`sources=[]` 未附结构化规则命中元数据 | `flag（2 轮复审均未通过，第 2 轮全员误报 numeric_issue=true）` | **部分正确** | 主链路审批规则引擎输出的审批链与 50 万元阈值完全正确，但结果未透传结构化规则证据且多 Agent 层未隔离空 `db_rows`，导致第 1 轮 `qwen3:8b` 误报“SQL 0 行无依据”后，错误反馈在第 2 轮污染诱导 `qwen3:4b` 与监督模型 `deepseek-flash` 推翻第 1 轮正确判断并集体误判 `flag`。 |
| 4 | `smoke_live_20261222_111428_079.json` | `2026-12-22T11:13:30`<br>（2026-12-22 11:12–11:18 主批次） | `agent / agent`<br>规划/审查: openai/deepseek-flash；执行复核: ollama/qwen3:8b, qwen3:4b | 审查合同 HT-2026-001 | 【合同台账审查报告】综合风险：中；合同额 200万、结算额 195万、已付 80万、未付 115万、变更 2 次/20万（占 10.0%）、验收 1 条；命中 CHANGE_FREQUENT / CHANGE_RATIO_HIGH / PAYABLE_OUTSTANDING | 7 步工具轨迹 + MySQL 主子表 + Spark 离线宽表（批次 `20261218100016`）+ RAG 制度片段 | `pass（第 1 轮一致通过，requires_human=true）` | **部分正确** | 报告中所有合同主子表金额、Spark 项目汇总及确定性规则计算均与台账真值 100% 吻合，但风险项 1、2 所附 RAG「制度依据」实际召回的是被 90 字截断的《合同数据字典》字段表结构与系统菜单路径（不含“变更≥2次”或“10%关注线”制度条款），且多 Agent 复核漏检了该制度证据失配。 |
| 5 | `smoke_live_20261222_111326_848.json` | `2026-12-22T11:12:28`<br>（2026-12-22 11:12–11:18 主批次） | `chat / sql`<br>主/规划/审查: openai/deepseek-flash；执行复核: ollama/qwen3:8b, qwen3:4b | 合同 HT-2026-001 的付款合计是多少？ | 800000.00 | SQL: `SELECT SUM(pay_amount) FROM contract_pay_stage_tb WHERE contract_no='HT-2026-001'`；`db_rows=[["800000.00"]]`（1 行） | `pass（第 1 轮一致通过，requires_human=true）` | **正确** | 只读 SQL 与数据库执行证据 `db_rows=[["800000.00"]]` 准确支撑回答 `800000.00`，与台账真值及三模型（双执行+监督）第 1 轮 `pass` 裁定完全一致。 |
| 6 | `smoke_live_20261222_012909_706.json` | `2026-12-22T01:28:15`<br>（2026-12-22 01:28–01:29 早期 live 批次） | `chat(未显式字段) / sql`<br>主/规划: ollama/qwen3:8b；复核: ollama/qwen3:8b, qwen3:4b（无独立 supervisor） | 合同 HT-2026-001 的付款合计是多少？ | 800000.00 | SQL: `SELECT SUM(contract_pay_stage_tb.pay_amount) FROM contract_pay_stage_tb WHERE contract_pay_stage_tb.contract_no='HT-2026-001'`；缺失 `db_rows` 执行结果字段 | `flag（双复核模型均报 numeric_issue=true）` | **部分正确** | SQL 查询逻辑与回答数值 `800000.00` 符合台账真值，但早期评测产物未在 `result` 中保存和透传 `db_rows` 数据库执行明细，且主生成模型与复核模型之一同为 `ollama/qwen3:8b`（未完全分离），导致双复核模型因看不到执行证据而误报 `flag`。 |

---

## 五、独立评审结论与改进建议

1. **对齐答题端与盲评端的数值规范化契约**：在 `scripts/run_public_answer_eval.py` 的 `SOLVER_SYSTEM_PROMPT` 中显式补充与 `rubric` 一致的十进制去尾零规范（如 `0.0000` 输出 `"0"`、`-394807000.0000` 输出 `"-394807000"`），或在盲评前对数值型 `candidate_answer` 说明允许等价原始小数精度，消除 8 道题的人为口径摩擦与 `qwen3:8b` 盲评摇摆。
2. **禁止用小参数模型心算多行宽表 JSON 求和**：`pub-v1-con-010` 与 `pub-v1-asst-010` 证明 4B 模型在面对 9 条×30+ 字段 JSON 时极易丢失 JSON 格式约束并产生实体配对幻觉；公开集评测应接入项目真实的 SQL/ADS 查询或确定性算子执行链路，而非纯靠 LLM 上下文心算。
3. **补齐归档证据字段与制度语料缺口**：修复公开集构建脚本在 `usaspending_contracts`（漏 `correction_delete_ind`）、`usaspending_assistance`（漏 `assistance_type`）、多记录聚合题（漏各行数值）及 `pub-v1-fsds-009`（误写 `concept_role=其他`）上的构造缺陷；为 `contract_agent.py` 的 `CHANGE_FREQUENT`（2 次）与 `CHANGE_RATIO_HIGH`（10%）补充真实对应的合同变更管理制度语料（或明确标注为系统内置风控启发式阈值而非引用《合同数据字典》），并取消 90 字硬截断。
4. **阻断多 Agent 多轮复审的错误反馈污染，并扩大 Live 覆盖面**：在 `multi_agent.py` 第 2 轮回炉提示中避免把单一弱复核模型的未证实 `flag` 原文直接当作“既定未通过事实”灌入监督模型提示词，并为 `intent=rule` 输出结构化规则 ID 与阈值元数据；同时将 `eval_set.py` 的 118 道单轮题（尤其是 RAG、财务三表、安全拦截）纳入 `multi_agent` 批量 live 评测，填补当前仅测 3 个问题的覆盖空白。
