# CHATBI — 可追溯的财务问答系统（含合同审查 Agent）

> **面试官 10 秒看懂**
>
> **一句话**：用自然语言查合同台账、付款进度和财务指标，也能问制度、问审批流、审查合同；每个数字答案都带「口径 / 来源表 / 数据截止 / 执行 SQL」四件套，不让模型编数字。
>
> **3 个关键指标**（均为仓库内实测数据）：
> 1. **答案准确率（同库主口径）**：**200 题主评测集（2026-12-25 新口径）**——开卷 155 题两轮 **148/155 = 95.5%**、**151/155 = 97.4%**（第 2 轮含 2 次 Ollama 单题超时，剔除超时 151/153 = 98.7%）；**新闭卷留出 45 题一次性验收 43/45 = 95.6%**（qwen3:8b + 真实 MySQL，单轮有 ±2 题方差；新闭卷按 `md5('v2:'+question)` 重拆，与 v1 旧闭卷零重叠）。**这是「同库稳定复现」口径，不是跨库泛化能力**：T1 已把 21 道与 few-shot 相似度 >= 0.8 的题标为 seen 分栏；T2-B0 零 few-shot 开卷 **149/155 = 96.1%**、T2-B1 同库新问法 20 题 **19/20 = 95.0%**；换库零 few-shot（B2）尚未做。118 题整改回归集新锚点三轮 94.7% / 98.2% / 94.7%（均值 95.9%）与 200 题 v1（4B：开卷 153/155、闭卷 44/45）为历史口径，分开报、不混用。
> 2. **测试**：pytest 单测 **529 项** / 61 个测试文件（本机实测 528 passed / 1 skipped，跳过项需外部 MySQL 开关；以 `python -m pytest --collect-only` 收集数为准）。
> 3. **并发边界**：本地 Ollama（8B+4B）单 Agent 路径 20 并发 **20/20 done**（e2e P50 85.1s / P95 151.9s）；云上 A10 双 vLLM（8B-AWQ + 4B-AWQ，多 Agent 复核，**MySQL 队列 + 4 worker 线程 / 调用池 4**）20 并发 **20/20 done**，e2e P50 60.5s / P95 102.6s（单 worker 对照 P50 191.2s / P95 370.0s）；40 并发提交 34 接受 + 6 个 503 受控拒绝；60 分钟浸泡 116/116 done。**仍不是生产高可用**（50 并发未重跑、无真实用户流量）。
>
> **1 个真实端到端演示入口**：`.\start-chatbi.ps1` → 打开 `http://127.0.0.1:8000`。
>
> **边界与限制**：当前是**本地闭环验收 + 云上 vLLM 双模型验证版**，不是生产高可用上线。鉴权 / TLS / 限流是上线前提；多 Agent 全链路偏慢（约 100s+），交互演示请保持 `CHATBI_MULTI_AGENT=0`（单轮 SQL 8.7s / RAG 6.0s）。云上并发、浸泡与运维矩阵见 [云上 vLLM 运维测试矩阵](docs/云上vLLM运维测试矩阵与实测结果.md)。
>
> **数据口径**：在线演示库是**合成数据**；3.54 亿条公开数据只在仓库外做清洗 / 离线验证，**没有进在线问答链路**；仓库不含真实企业敏感信息或客户数据。
>
> **AI / Agent 接手请先读**：[AGENTS.md](AGENTS.md)（项目使用说明书：怎么跑、哪里不能碰、能接什么活、交付标准）。

**架构一图流**（完整架构与状态机见下方 [架构](#架构)，交互式全景图：[`docs/architecture-map.html`](docs/architecture-map.html)）：

```
浏览器 static/index.html（轮询 + 排队位次 + SQL/报告卡 + 多 Agent 监督卡 + 审核台 /review.html）
   │ POST /api/chat → job_id；POST /api/agent/review → job_id；GET /api/job/{id} → 结果
FastAPI server.py（任务队列 / 多 worker 线程池 / 审计 / 人工确认 / 指标 /metrics）
   ├─ /api/chat → worker → LangGraph 状态机 graph.py（classify 路由）
   │      ├─ rule   审批规则引擎（确定性，不调 LLM）
   │      ├─ clarify 泛问反问补齐 / 实体或指标不存在 → 明确说没有
   │      ├─ rag    Qdrant 向量 + BM25 → RRF → 轻量重排 → LLM + 参考来源
   │      ├─ gen_sql → validate（五层护栏 + AST）↔ 反思重试 ≤3 → run_sql → 四件套 / fail
   │      └─ chat   闲聊
   ├─ /api/agent/review → worker → contract_agent.run_review（独立于 LangGraph 的有界工具链）
   │      定位合同 → 主子表取数 → 审批流推导 → 11 条规则体检 → 制度取证 → 报告 + trace
   └─ 结果产出后：可选多 Agent 旁路复核（multi_agent.evaluate_result，默认关闭；不篡改原回答）
          分歧 / 复核失败 / 高风险 → requires_human → review_queue（/review.html 人工确认）
依赖：MySQL（只读业务库）｜Ollama（qwen3:8b + qwen3:4b + bge-m3）｜DeepSeek Flash（多 Agent 规划/审查）
      可选：vLLM（云上 8B/4B 双端点）｜Qdrant 本地持久化（默认向量库）/ FAISS 回退 ｜ Spark SQL 离线分析
```

## 为什么不让模型直接回答

财务场景下，一个数字错了就是事故。这个项目的所有设计都围绕一句话：**模型可以生成 SQL，但数字必须来自数据库，且每个数字可追溯。**

| 来源 | 原话 | 对应设计 |
|---|---|---|
| 复旦管院张新教授（2026 复旦 MPAcc 圆桌） | AI 在"**复杂会计逻辑、长链路计算和严格的法条引用**"上仍明显不足，会出现"幻觉"或迎合性错误 | 五层 SQL 护栏 + SQL 白名单 + 失败回填反思 |
| 帆软 CFO 濮丹丹（新理财专访） | "**大模型幻觉存在财务数据失真风险**" | 数字只从 SQL 结果取，不让模型编 |
| 前程无忧 CFO 张丹（财能书院演讲） | 数据治理不到位时，"**AI 幻觉问题会被急剧放大**" | 0 行换表回退（已知语义漂移风险，见「已知边界」）+ 200 题主评测集 / 118 题回归集锚点全部打真实库校准 |

```
用户问题 → 意图路由 → 模型生成 SQL → 五层护栏校验 → MySQL 执行 → 真数返回
                                                          ↓
                              答案 + 口径 + 来源表 + 数据截止 + 执行 SQL
```

制度类问题走 RAG（向量 + BM25 混合检索），答案必须附「参考来源」，同样不让模型凭空作答。

## 不做什么（边界）

- **不做核算、制证、过账、银企对账、个税申报** —— 厂商财务机器人已覆盖
- **不做财务共享中心的派单/波峰波谷调度** —— 那是流程问题，不是问答问题
- **不做预算编制、成本分摊建模** —— 需要建模，不是问答能解决的
- **不做预测与决策** —— 财务成熟度 L1–L3 阶段是"查询与解释"，不吹成"智能决策"

## 为什么做这个（需求调研依据）

100 条从业者场景 + 25 篇 CFO 专访/财务 BP 访谈之后，我发现财务人真正卡住的不是"查得慢"，而是**"查出来的数不敢用"**——14 条痛点全在说"不知道这个数哪来的"。项目定位因此从"财务智能检索"改成"**可追溯的财务问答系统**"。

痛点 → 设计 → 代码位置的逐条对照见 [docs/需求调研与设计依据.md](docs/需求调研与设计依据.md)。

## 架构

> 交互式全架构全景图：[`docs/architecture-map.html`](docs/architecture-map.html)（浏览器直接打开，离线单文件）：8 层架构树 + 5 条端到端链路 + 多 Agent 监督/人工确认 + 数据湖仓→ADS 映射 + 评测治理 + 技术栈/仓库地图。

```
浏览器 static/index.html（极光玻璃态：轮询 + 排队位次 + 重试 + SQL/报告卡 + 多 Agent 监督卡 + 反馈闭环 + 服务探活）
        │  POST /api/chat → job_id ；POST /api/agent/review → job_id ；GET /api/job/{id} → 结果
FastAPI 网关 server.py（X-Request-Id + JSON 日志 + 安全响应头；/api/health、/api/metrics、/metrics、/api/feedback；LLM 180s 超时保护）
        │  持久化 state_store.py → data/chatbi.sqlite（jobs / audit / feedback / review_queue）
        │  MySQL 状态后端时：jobs 队列 + 租约/心跳 + 多 worker 线程池（CHATBI_WORKERS）+ MySQL 检查点
后台 worker 线程（队列上限 30 · 同 session 429 · 会话淘汰 · JOB_TTL 过期清理）
        │
        ├── kind=chat  → app_graph.invoke（LangGraph；checkpointer = SqliteSaver / MySQL Saver）
        │     START → classify（信号路由 + 实体校验/指标校验）
        │        ├─ rule    审批规则引擎（支出类型/金额/单据 → 确定性审批链）
        │        ├─ clarify 泛问反问补齐 / 实体或指标不存在 → 明确说没有，不做猜测
        │        ├─ rag     [Qdrant 向量(bge-m3，可回退 FAISS) + BM25 → RRF → 领域加权 → 轻量重排 → LLM + 参考来源 + 命中原文]
        │        │           └ 数字落地校验（答案数字必须能在语料原文找到，否则退回原文摘录）→ 无命中如实拒答
        │        ├─ gen_sql(LLM) → validate(黑名单/白名单/AST/语义) ─┬─ ok → run_sql(超时/缓存/LIKE回退) → END
        │        │                                                   ├─ retry → gen_sql（≤3）
        │        │                                                   └─ fail → END
        │        └─ chat    闲聊
        │
        ├── kind=agent → contract_agent.run_review（独立于 LangGraph 的确定性工具链，不经过 graph 节点）
        │     resolve_contract → get_contract_facts（主表 + 相对方/变更/验收/付款/收款子表）
        │       → approval_flow（签约/变更后/单笔付款三阶段审批链）→ rule_check（11 条确定性规则）
        │       → policy_retrieve（混合检索 + 重排取证）→ [可选] llm_comment → compose_report + trace
        │
        └── 结果产出后（chat / agent 均适用）：可选多 Agent 旁路复核 multi_agent.evaluate_result
              Planner(DeepSeek Flash) → Executors(qwen3:8b + qwen3:4b 并发) → 确定性检查 → Reviewer(DeepSeek Flash)
              → flag/uncertain/分歧/高风险 → 多轮复审（re_review_only）→ requires_human → review_queue
              （旁路只校验、不篡改原回答；CHATBI_MULTI_AGENT=1 开启，默认关闭）

离线：spark_analytics.py（PySpark local[2]）读 MySQL 6 张台账表 → spark_contract_metrics / spark_project_summary
      → 在线合同审查 Agent 读取结果表（缺失自动回退明细层）
外部依赖：MySQL(只读业务库) ｜ Ollama(qwen3:8b + qwen3:4b + bge-m3) ｜ DeepSeek API(openai/deepseek-flash；未配 Key 时多 Agent 规划/审查回退 qwen3:8b)
          可选：vLLM(OpenAI 兼容双端点) ｜ Qdrant 本地持久化(默认) / FAISS(回退) ｜ Spark(PySpark 3.5 离线分析)
```

状态机 `FinanceState`（17 个字段）：`question / intent / sql / validation / retry_count / answer / source / slots(实体槽位) / history(Reducer 累加，含答案摘要) / sources(命中语料原文) / entity_missing / metric_missing / sql_rows / sql_columns / sql_row_count / role / dept`（后两个为 RBAC 身份，执行前收窄 SQL）。
三层职责边界：**LangGraph 管控制流、LangChain 管能力层、裸 Python 管规则层**。

### 关键设计取舍（ADR 摘要）

| 决策 | 取舍理由 |
|---|---|
| workflow 而非自主 agent | 财务场景可控性优先：拓扑写死、LLM 只在节点内生成/分类 |
| 意图分类用 LLM 枚举 + 规则兜底 | 小模型自报置信度校准差，不设置信阈值；明显闲聊规则硬过滤省一次调用 |
| 混合检索（向量+BM25→RRF） | 向量管语义/换问法，BM25 管专名/数字/精确词；RRF 无需分数归一化 |
| 检索按 domain 领域加权 | 语料混装「财务制度 + 项目云手册」后同词跨域会串扰；按问句信号词给命中域加权（1.0 vs 0.6），比上 reranker 轻 |
| 重排用轻量确定性信号而非 cross-encoder | 本机无 GPU 跑重排不划算（bge-reranker 约 1GB 依赖）；`reranker.py` 用词面覆盖+实体命中+MMR，接口固定，生产可换 cross-encoder |
| 多轮追问做「检索改写」而非改写原问题 | 指代消解只补检索句（上一轮问题+当前问题），回答仍针对原问题，避免改写漂移进最终答案 |
| SQL 护栏分语法层与语义层 | 反思重试只在校验失败时触发；"语法对但语义错"的静默失败必须主动制造失败信号 |
| 提交 job + 轮询 + 队列 | 长请求 30s+ 撞网关超时；模型并发抢算力会雪崩 → 排队不崩 |
| 状态持久化接口隔离 | 默认 SQLite 零依赖单机可跑；`CHATBI_STATE_BACKEND=mysql` 切共享状态与多 worker；接口隔离，换存储只改一层 |
| 审批流走确定性规则引擎 | 审批链是明确规则（金额阈值/支出类型/单据类型），不该让 LLM 编；规则节点输出确定、可测、可解释 |
| 不做全量塞上下文（LLM Wiki） | 118 段全量注入虽可行，但延迟/成本随知识库线性涨且无法溯源；混合检索 top-4（`CHATBI_RAG_TOP_K` 默认 4）每问只喂 4 段、附来源 |
| 合同审查 Agent 用「有界工具编排」而非自由 ReAct | 审查 SOP 明确（查合同→查子表→体检→取证→报告）；规则与数字交给确定性工具/规则，步骤上限 5 类工具，避免小模型函数调用不稳定与无限循环 |
| Spark SQL 只做离线分析，不进在线链路 | 在线问答需要秒级响应；Spark 启动 ~20s 适合离线预计算指标与风险标记，结果表供在线读取，缺失自动回退明细层 |
| 推理后端可切换（Ollama / vLLM） | 本地开发/演示用 Ollama 双模型（8B+4B）单机闭环；并发放大时切 vLLM（OpenAI 兼容接口），只替换 LLM 客户端层，队列/轮询/指标接口不变 |
| RBAC 在 SQL 层收窄，不动表结构 | 演示库没有多租户列；用「角色表级白名单 + 部门行级条件」在 SQL 上收窄，开关默认关闭、不传 role 时行为完全不变 |
| 告警规则写成纯函数 | `alerting.check_alerts(state)` 只做「状态快照 → 告警列表」的纯计算，不读全局、不碰网络，阈值语义可直接单测 |

## 核心能力

- **可追溯四件套（口径 / 来源表 / 数据截止 / SQL）**：`metrics.py` 定义 **20 个核心指标**的口径字典（定义、公式、来源表、负责方、更新时间）；答案下方自动带出「可追溯信息」卡片，SQL 路另附执行 SQL 卡片；数据截止日期 `CHATBI_DATA_AS_OF` 可配置；`eval_trace.py` 单独评估「可追溯通过率」。
- **NL2SQL 安全护栏（5 层）**：黑名单危险词过滤 → 表/列白名单校验（防幻觉臆造列）→ 聚合语义校验（汇总问法必须 SUM/COUNT）→ 强制 LIMIT + 查询超时（`max_execution_time=5000`）执行验证 → 失败报错回填 LLM 反思重试 ≤3 次；`sqlglot` AST 校验（只读/单语句/表白名单/系统库拒绝/CTE/窗口/别名）；执行后结果全 NULL 自动放宽为 `LIKE` 重查一次（治实体名截断）；支持 6 张合同台账主子表的多表 JOIN。
- **混合检索 RAG（召回 + 精排）**：bge-m3 向量（**Qdrant 本地持久化** `rag_index_qdrant/`，默认 `VECTOR_BACKEND=auto` 有 Qdrant 索引即用、缺失回退 FAISS `rag_index/`）+ 字符二元组 BM25 双路召回 → RRF 融合 + 领域加权（财务制度 / 项目云手册，命中域 ×1.0、跨域 ×0.6）→ 轻量重排 `reranker.py`（词面覆盖 + 实体数字命中 + MMR）→ top-4 → LLM 分条作答并附「参考来源」与命中原文；`CHATBI_VECTOR_BACKEND=auto`（默认）/ `qdrant` / `faiss`（强制回退）；配 `QDRANT_URL` 可切 Qdrant Server；任一路失效不拖垮另一路；多轮追问做检索改写。
- **多 Agent 监督审查（防错数 / 防假数）**：`multi_agent.py` 三角色协同——**DeepSeek Flash**（`openai/deepseek-flash`）负责规划与最终审查；**qwen3:8b + qwen3:4b** 两个独立模型并发交叉复核（线程池、结果保序、客户端缓存复用、超时/轻量熔断）；中间叠加确定性检查（SQL 只读/白名单、`db_rows` 真值、RAG 证据/数字落地、审批规则）。任一模型 `flag/uncertain`、模型分歧、确定性检查失败或复核失败 → 带上一轮原因做**多轮复审**（`review_mode="re_review_only"`，只重规划检查步骤并复审同一结果，不重新检索/生成/执行 SQL；默认最多 2 轮）→ 仍不通过或财务 SQL/规则/Agent 高风险结果 → `requires_human=True` 自动进入人工确认队列。复核只校验不篡改原回答；`CHATBI_MULTI_AGENT=1` 开启（默认关闭）。
- **人工确认队列与审核台（human-in-the-loop）**：`state_store.py` 维护 `review_queue` + `review_events` 审计日志（入队/批准/驳回、操作人、角色、备注）；多 Agent 复核 `requires_human=true` 时自动入队并返回 `review_id`；前端审核台 **`/review.html`** 支持按状态筛选、查看多 Agent 复核详情并提交决定；RBAC 开启时仅 `admin` / `finance` 可批准或驳回，`auditor` 只读 403。
- **幻觉防线（实体校验 / 指标校验 / 数字落地校验）**：`sql` 意图先过实体校验（词表取自库内公司/项目/部门/相对方/合同名）与指标校验（`metrics.py` 指标名与关键词 + 字段中文名 + 报表指标项），问题里出现字典里没有的实体或指标 → 走 `clarify` 明确说没有、不做猜测；RAG 回答做数字落地校验；`eval_hallucination.py` 20 条压力集 20/20、幻觉/越界作答率 0%。
- **LangGraph 状态机工作流**：意图路由 → `rag` / `sql` / `chat` / `clarify` / `rule` 五路；执行拓扑由状态机写死，LLM 只在节点内生成/分类；审批流走确定性规则引擎。状态 `FinanceState`（17 个字段）：`question / intent / sql / validation / retry_count / answer / source / slots / history / sources / entity_missing / metric_missing / sql_rows / sql_columns / sql_row_count / role / dept`。三层职责边界：**LangGraph 管控制流、LangChain 管能力层、裸 Python 管规则层**。
- **澄清节点**：`sql` 意图下「既无时间、又无对象」的泛问（如"付了多少钱？"）→ 反问补齐时间范围/对象，不硬猜。
- **多轮对话记忆（持久化）**：LangGraph Checkpointer（默认 `SqliteSaver`，重启不丢；`CHATBI_CHECKPOINT_BACKEND=mysql` 可多 worker 共享）+ `history` Reducer（问题+意图+答案摘要）+ 轻量实体槽位（季度/合同类型/公司/报表月份/合同号），对"那施工类呢""那它的合同金额呢"式追问做显式指代消解；追问意图漂移用确定性规则兜底。
- **多用户并发（排队不雪崩）**：`POST /api/chat` 立即返回 `job_id`（提交/轮询分离），后端队列执行；默认单 worker 串行（适配本地 Ollama 单实例）；单机部署可切 `CHATBI_STATE_BACKEND=mysql` + `CHATBI_WORKERS=N` 启动多 worker 线程池（租约/心跳/崩溃回收、`enqueue_job_atomic` 原子入队），并可用 `CHATBI_OLLAMA_POOL` 控制同时打给模型的请求数；同 session 防重（429）、全局队列上限默认 30（满 503）、已完成任务 `JOB_TTL` 过期清理；审批类问题在 classify 直接短路进确定性规则引擎（不调 LLM，毫秒级）；可选访问口令；前端轮询容错 + 排队位次 + ETA 估算。
- **合同审查 Agent（有界多步工具编排）**：`POST /api/agent/review`（复用任务队列/轮询/限流/脱敏）；`contract_agent.py` 工具链——定位合同 → 拉主表+相对方/变更/验收/付款阶段/收款阶段 → 审批流推导（签约审批 / 变更后审批 / 单笔付款审批三阶段）→ 规则体检（11 条确定性规则：未验收先付款/超结算付款/变更频繁/变更占比≥10%/未结算已付/主表-子表付款不一致/主表-子表收款不一致/应收未收/未付尾款/变更跨审批阈值/单笔付款超审批阈值）→ 制度取证 → 可选 LLM 评语（`CHATBI_AGENT_LLM=1`，默认 0=纯确定性秒级报告）→ 结构化审查报告（风险等级 + 证据 + 工具调用 trace）。
- **审批规则引擎**：`approval_rules.py` 确定性推导审批链——经营性支出 ≤50 万走「分管领导→总经理」、>50 万加签「董事长」；投资/融资性支出到「董事长」（还本付息到总经理）；费用报销通用链 + 超额度加签董事长；按单位分档阈值（脱敏示例 单位A 40 万）。
- **Spark SQL 离线分析（非在线链路）**：`spark_analytics.py`（PySpark 3.5.9 `local[2]`）用 Spark SQL 做多表 LEFT JOIN + GROUP BY 聚合 + CASE WHEN 风险标记，产出 `spark_contract_metrics`（8 行 × 34 列）与 `spark_project_summary`（5 行项目汇总）；在线合同审查 Agent 读取结果表并写入报告与 trace，表缺失自动回退明细层；`eval_spark.py` 6 项校验。
- **反馈闭环 + 轻量安全层**：前端每条回答 👍/👎 → `POST /api/feedback` 落库（`/api/metrics` 出好评率）；`security.py` 做日志/审计 PII 脱敏（手机号/身份证/银行卡）+ 输出敏感类别词过滤。
- **RBAC 部门级数据隔离（默认关闭）**：`security.py` 内置 `ROLE_DEFS`（admin / finance / auditor：表级 `allowed_tables` + 行级 `dept_scope`）；开启 `CHATBI_RBAC_ENABLED=1` 后由 `sqlglot` AST 对所有引用 `dept` 字段表的 SELECT 强制追加本部门条件（多表/JOIN 用 `AND`、子查询逐层覆盖）；`/api/table_sample`、`/api/query_rows` 同样接入；越权表/未知角色/解析失败 fail-closed，不改数据库表结构。
- **可观测性**：`/metrics` 输出 Prometheus 文本格式（手写，无第三方依赖）——`chatbi_jobs_total` / `chatbi_jobs_failed_total` / `chatbi_queue_depth` / `chatbi_request_duration_seconds` / `chatbi_llm_calls_total` / `chatbi_sql_rejected_total`；`alerting.py` 纯函数实现 3 条阈值规则（队列深度 > 20 / 单请求耗时 > 60s / 失败率 > 20%，样本 < 5 不判失败率），命中结果同时出现在 `/api/metrics` 的 `alerts` 字段。
- **定时调度**：`scheduler.py` 零依赖定时器（`threading.Thread` + `Event.wait`，`ENABLE_SCHEDULER=1` 开启）按 `SCHEDULE_INTERVAL_SECONDS` 定时跑 `spark_analytics.py`，失败只记日志不崩。
- **数据与知识持续更新**：`finance_rules.py` 统一清洗/标注/口径规则源；`scripts/update_data_pipeline.py` 批次 sha256 diff + 版本联动台账；`rag_policy.py` + `scripts/check_rag_ingest.py` 管来源白名单/块长/top-k 预算；`scripts/update_kb.py` 知识库更新工作流（dry-run 预估 full/incremental/noop、备份、探针、失败自动回滚）；`knowledge_assets/asset_manifest.json` 资产指纹校验。
- **前端（极光玻璃拟态）**：动态极光背景 + 毛玻璃主窗体；欢迎卡片、快捷问题 chips、排队/思考状态文案、SQL 卡片一键复制、可追溯信息卡（来源表可点「查看样本」分页 + 只看负值行；「查看本次查询命中的行」）、RAG 参考依据卡、Agent 报告卡、多 Agent 监督结果卡（verdict/consensus、模型分工、复核轮次、人工确认 review_id）、顶栏「人工确认台」入口、👍/👎 反馈、服务探活、访问口令记忆、响应式适配。

## 快速开始（约 10 分钟）

### 0. 前置环境

- Python 3.11+（实测 3.13），MySQL 8+
- （可选，仅 Spark 离线分析需要）Java 8+ 与 PySpark 3.5；不跑离线分析时 Agent 自动回退明细层，全功能可用
- [Ollama](https://ollama.com) 运行中，已拉取模型：
  ```bash
  ollama pull qwen3:8b      # 对话 / SQL 生成 / 多 Agent 复核
  ollama pull qwen3:4b      # 多 Agent 第二复核模型（可选，未拉取时多 Agent 会报错）
  ollama pull bge-m3        # 向量模型
  ```

### 1. 安装依赖

```bash
git clone <repo-url> chatbi
cd chatbi
pip install -r requirements.txt        # 运行依赖
pip install -r requirements-dev.txt    # （可选）测试依赖 pytest/httpx
```

### 2. 灌数据（建库 + 写入 100 合同 / 7 付款 / 78 报表指标 + 6 张台账主子表）

```bash
python load_data.py
```

> 重新灌数会清空业务表；如已生成 Spark 离线结果表，请重跑 `python spark_analytics.py` 刷新。
>
> **库与 `synthetic/*.csv` 必须同步**：`synthetic/` 是数据源，改了 CSV（例如 2026-12-23 把 13 个财务比率科目改成合理值）之后必须重跑 `python load_data.py`，否则 MySQL 里仍是旧值，评测锚点与库数据对不上（2026-12-24 审计整改时就踩过：库里资产负债率仍是旧值 123906.98，而锚点已是 43.94）。

**想跑规模数据（约 10 万行级）？**

```bash
python generate_ledger_synthetic.py --scale 100   # 固定种子幂等：约 2.5 万份合同 + 明细子表 ≈ 16 万行
python load_data.py                               # 再灌进 MySQL
```

### 3. 构建向量索引（Qdrant / FAISS）

```bash
python build_index.py                    # 重建 FAISS 基线索引（rag_index/）
python build_index.py --backend qdrant   # 重建 / 增量更新 Qdrant 本地持久化索引（rag_index_qdrant/）
```

> 仓库已附带 `rag_index/`（FAISS 基线/回退，入库）；**`rag_index_qdrant/`（Qdrant 本地持久化）不入 Git，需本地构建**（本机已构建，故本机默认走 Qdrant；新克隆后请先跑 `python build_index.py --backend qdrant`，或 `scripts/migrate_faiss_to_qdrant.py` 从 FAISS 迁移）。向量模型 bge-m3（1024 维）；语料变更（`rag_corpus.py` / `rag_corpus_ext.py` / `rag_corpus_pdf.py`）后需重建。后端选择由 `CHATBI_VECTOR_BACKEND=auto`（默认：Qdrant 索引就绪则用 Qdrant，否则回退 FAISS）/ `qdrant` / `faiss` 控制；配置 `QDRANT_URL` 可切 Qdrant Server。

### 4. Spark SQL 离线分析（可选，约 25s）

```bash
python spark_analytics.py   # 生成/刷新 spark_contract_metrics 与 spark_project_summary
python eval_spark.py        # 校验 6 项
```

### 5. 启动服务

```bash
python preflight.py   # 上线前自检：MySQL / Ollama 模型 / FAISS 语料指纹 / Spark 结果表 / 服务健康
python server.py      # 或：.\start-chatbi.ps1（幂等启动 + 健康自检；-Open 免口令，-Lan 局域网）
```

浏览器打开 **http://127.0.0.1:8000**，试着问：

| 类型 | 提问 |
|---|---|
| SQL 路 | 天晟2026年二季度服务类收款合同税额合计多少？ |
| 澄清 | 付了多少钱？ → 反问补齐时间/对象 |
| RAG 路 | 对甲签证为什么要三方确认？ / 去西藏出差伙食补助是多少？ |
| 多轮追问 | 先问"天晟二季度服务类收款合同有多少个"，再问"那施工类的呢？" |
| 合同审查 Agent | 审查滨海应急指挥平台项目的合同 / 审查 HT-2026-007 合同 |
| 审批规则 | 经营性支出超过50万元需要谁审批？ |
| 人工确认台 | http://127.0.0.1:8000/review.html |

#### 5.1 开启多 Agent 审查与人工确认

`.env` 配置（示例）：

```bash
CHATBI_MULTI_AGENT=1
OPENAI_API_KEY=sk-...                 # DeepSeek API Key（未配置时规划/审查回退 ollama/qwen3:8b）
OPENAI_BASE_URL=https://api.deepseek.com
OPENAI_MODEL=deepseek-flash           # 示例；settings 默认值 deepseek-chat，按需覆盖
# 可选：覆盖多 Agent 角色与超时/熔断（MAX_ROUNDS 也兼容旧写法 MULTI_AGENT_MAX_ROUNDS）
# MULTI_AGENT_EXECUTORS=ollama/qwen3:8b,ollama/qwen3:4b
# CHATBI_MULTI_AGENT_MAX_ROUNDS=2
# MULTI_AGENT_LLM_TIMEOUT_S=60.0
# MULTI_AGENT_CIRCUIT_FAIL_THRESHOLD=3
# MULTI_AGENT_CIRCUIT_COOLDOWN_S=30.0
```

默认关闭（`CHATBI_MULTI_AGENT=0`）；开启后每条回答附带 `result.multi_agent`，前端渲染「多 Agent 监督结果」卡片。任意 `flag/uncertain`、模型分歧、确定性检查失败或高风险结果会 `requires_human=true` 并自动进入 `review_queue`。

#### 5.2 单机多 worker 与模型后端

| 场景 | 配置 | 说明 |
|---|---|---|
| 默认本地（推荐演示） | `CHATBI_STATE_BACKEND=sqlite`、`CHATBI_WORKERS=1`、`LLM_PROVIDER=ollama` | Ollama 跑 qwen3:8b + qwen3:4b；单 worker 串行，`CHATBI_OLLAMA_POOL=1` 限流 |
| 单机多 worker（MySQL 队列） | `CHATBI_STATE_BACKEND=mysql`、`CHATBI_CHECKPOINT_BACKEND=mysql`、`CHATBI_WORKERS=4` | 后台起 N 个 worker 线程消费 MySQL 任务队列（租约/心跳/崩溃回收）；可配合 `CHATBI_OLLAMA_POOL=4` |
| 云上 vLLM 双端点 | `LLM_PROVIDER=vllm`、`VLLM_BASE_URL_8B` / `VLLM_BASE_URL_4B`（OpenAI 兼容） | 如 A10 24GB 常驻 Qwen3-8B-AWQ + Qwen3-4B-AWQ，多 Agent 执行/复核分别指过去；实测与运维矩阵见 [云上 vLLM 运维测试矩阵](docs/云上vLLM运维测试矩阵与实测结果.md) |

### 6. 测试与评估

```bash
python -m pytest -q        # 单测 529 项（61 个测试文件）
python eval_harness.py     # 一键回归：pytest + 15 个评估/自检步骤（共 16 步）→ reports/eval_summary.txt
```

单独复现常用项：

```bash
python eval_set.py --dev       # 分层评估集开发集（94 题）
python eval_set.py --holdout   # 分层评估集留出集（24 题）
python eval_bench.py --split open     # 200 题主评测集开卷（155 题；--split closed 闭卷 45 题）
$env:CHATBI_FEW_SHOT='0'; python eval_bench.py --split open  # 零 few-shot 对照（默认 1，单独口径）
python eval_generalization.py --verify   # 泛化集校验：题面零重复 + ref_sql 可执行 + 锚点命中
python eval_generalization.py            # 同库新问法 20 题（单独口径，不混入 200/118）
python eval_rag_v2.py          # 12 题 RAG 双版本对比
python probe_rag_v2.py         # 向量主路径探针
python eval_retrieval.py       # 检索级评估（Hit@K / MRR / Recall@K）
python eval_approval.py        # 审批规则引擎评估（14 题，确定性）
python eval_safety.py          # 安全层评估（13 项）
python eval_multiturn.py       # 多轮追问评估（4 组双轮）
python eval_agent.py           # 合同审查 Agent 评估（8 例，确定性）
python eval_trace.py           # 可追溯评估层（10 条）
python eval_hallucination.py   # 幻觉 / 拒答压力集（20 条，需 MySQL + Ollama）
python verify_bench.py         # 评测集自检（不调 LLM，需 MySQL）
python check_docs.py           # 文档数字自检（不调 LLM、不连 MySQL）
python scripts/run_public_answer_eval.py --mode live   # 公开固定评测集 51 题独立答题评测
python scripts/update_kb.py            # 知识库更新 dry-run 预检
python scripts/check_rag_ingest.py     # RAG 入库边界检查
python scripts/check_knowledge_assets.py  # 知识资产指纹校验
```

> 共 18 个 `eval_*.py` 评估脚本；`eval_harness.py` 把 pytest 与确定性评估串成一键回归。

### 7. Docker 与生产化模板（可选）

```bash
cp .env.example .env
docker compose up --build      # app:8000 + mysql:3306；Ollama / Spark 离线分析跑宿主机
```

模板与手册：`docs/部署架构与运维手册.md`、`.env.prod.example`、`docker-compose.prod.yml`、`deploy/nginx.conf`、`deploy/prometheus/`、`deploy/grafana/`、`deploy/observability.compose.yml`、`docs/deploy-readiness-checklist.md`。

## API

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/chat` | `{question, session_id, role?, dept?}` → `{job_id, status, queue_position}`；空问 400 / 同会话在跑 429 / 队列满 503；`role`/`dept` 仅在 `CHATBI_RBAC_ENABLED=1` 时生效 |
| POST | `/api/agent/review` | 合同审查 Agent：`{question, session_id}` → 复用 job 轮询；结果为 `{answer, intent:'agent', report:{risk_level, contracts, findings, sources, llm_comment, spark}, trace}` |
| GET | `/api/job/{id}` | `{status, queue_position?/result?/error?}`；已完成结果持久化（`JOB_TTL` 过期返回 404），重启后仍可查 |
| POST | `/api/feedback` | `{job_id, session_id, rating(1/-1), comment?}` → 点赞/点踩落库 |
| GET | `/api/review` | 人工确认队列：`status=pending/approved/rejected/all&limit=50` → `{status, items, events, review_pending/approved/rejected/total}` |
| POST | `/api/review/{review_id}/decision` | `{decision:'approved'|'rejected', reviewer?, role?, note?}` → 写入确认结果；RBAC 开启时仅 `admin`/`finance` 可决定 |
| GET | `/api/metric-aliases` | 科目别名维度：`status=all/mapped/candidate/confirmed` → `{status, stats, items}` |
| GET | `/api/health` | 依赖探活：`{status, checks:{mysql, ollama, external_llm?}, queue_len}` |
| GET | `/api/metrics` | 进程计数 + `feedback_*`/`review_*` + `alerts` + `ollama_pool_size` / `rbac_enabled` |
| GET | `/metrics` | Prometheus 文本格式（手写，无第三方依赖） |
| GET | `/api/stats` | 队列与活跃任务概览 |
| GET | `/api/table_sample` | 源表样本：`table` 白名单校验，`limit/offset` 分页，`negative=1` 只看负值行；RBAC 开启时表权限 + 部门行级过滤 |
| GET | `/api/query_rows` | 按答案 SQL 的 WHERE 条件还原「本次查询命中的明细行」（白名单 + 仅单表 SELECT；RBAC 开启时强制表权限与部门范围） |

可选鉴权：`.env` 设 `CHATBI_ACCESS_TOKEN` 后，`/api/*` 需带 `X-Access-Token` 头或 `?token=`；前端从链接 `?token=` 自动携带。

## 数据与知识域

- **公开真实数据（主数据源，用于清洗标注 / 数据画像 / 规模验证；采集在仓库外，不进 Git）**：只采官方公开来源，来源 URL、许可、大小、sha256 与边界见 [docs/数据源与数据边界说明.md](docs/数据源与数据边界说明.md)。SEC FSDS / submissions / companyfacts 与 USAspending Contracts / Assistance 归档共 75 个文件约 9.99 GiB；全量清洗扫描 354,067,666 条原始行/记录（clean 345,984,509、quarantine 8,083,157），规则预标注不是人工金标。
- **合成演示数据（不冒充真实数据）**：由 `generate_synthetic_data.py` / `generate_ledger_synthetic.py` 生成，保留真实企业台账 schema 与业务形态，公司与金额全部虚构：`contract_tb` 100 条、`payment_tb` 7 条、`fin_report_tb` 78 条；合同台账主子表 6 张（主表 8 / 变更 7 / 相对方 16 / 验收 5 / 付款阶段 10 / 收款阶段 2）；领域 schema v2 增量 13 表 + 3 视图。
- 知识语料共 **118 段**：`rag_corpus.py` 22 段（财务口径/业务规则/背景）+ `rag_corpus_ext.py` 15 段脱敏行业扩展语料 + `rag_corpus_pdf.py` 81 段项目云（YonBIP）业务手册摘要；上述制度语料（共 118 段）本机默认用 Qdrant 本地持久化索引（`rag_index_qdrant/`，本地生成、不入 Git），仓库内附带 FAISS 索引（`rag_index/`）作基线/回退；向量模型 bge-m3。
- **审批流规则引擎**：`approval_rules.py` 把审批口径做成确定性规则（见「核心能力」）。
- **公开数据 ADS 湖仓映射**：ODS 3.54 亿行 → Spark/Parquet DWD → DWS 5 表 → MySQL ADS 5 表（`pub_contract_agency_year_tb` 951 / `pub_contract_naics_year_tb` 10,000 / `pub_contract_state_year_tb` 1,689 / `pub_fsds_tag_year_tb` 10,000 / `pub_assistance_agency_year_tb` 122），DWS↔ADS 与 MySQL 对账差异 0。

### 数据来源与合规边界

- **数据分层**：公开真实数据做画像与规模验证；表结构与业务形态取自真实集团财务台账与公开调研；行数据由**明确标注的合成数据**补足（公司、项目、人名、金额均为造数），不在公开美国数据上硬套企业口径。
- **禁止编造与冒充**：不编造真实企业、真实合同、真实金额；合成数据只标为演示/合成；SEC 公开财报 / USAspending 数据不冒充中国企业内部台账。
- **客户敏感数据**：仓库内**不含任何真实企业数据与客户名称**；`data/` 已在 `.gitignore` 排除；采集的公开数据目录在仓库外、不进 Git。
- **独立评审不自我验证**：数字以数据库执行结果、证据段、规则引擎为准，独立复核模型与主生成分离，分歧/失败/高风险转人工确认；评测集围绕合成演示库构建，不冒充公开真实数据成绩。
- 真实企业环境应只在企业内网运行；公开仓库只放脚本、文档、合成演示小数据与脱敏知识语料。

## 量化评估

> **口径说明（2026-12-25）**：200 题的 95%+ 是**同库（合成演示库）稳定复现**口径，不等于跨库泛化能力。T1 已按「与 few-shot 相似度 >= 0.8」把 21 道题标为 seen 分栏；T2-B0 零 few-shot 开卷 96.1%、T2-B1 同库新问法 20 题 95.0%（19/20，失败 gen-13 题面歧义保留不修改）；换库零 few-shot（B2）尚未做。所有口径分开报、不混用，不删题、不改锚点迎合输出。

> 118 条分层评估的完整实测成绩单见 [docs/78-CHATBI-118条分层评估实测成绩单.md](docs/78-CHATBI-118条分层评估实测成绩单.md)；给老师的项目评审材料见 [docs/给老师的项目评审材料.md](docs/给老师的项目评审材料.md)。

| 评估 | 结果 |
|---|---|
| 20 条 Golden Set 全链路 | 意图 20/20 · SQL 10/10 · RAG 7/7 · CHAT 3/3（综合 20/20），`python eval_set.py --baseline` 复现 |
| 200 题主评测集（2026-12-25 新口径，**现行主评测集**） | qwen3:8b + 真实 MySQL：开卷 155 题两轮 **148/155 = 95.5%**、**151/155 = 97.4%**（第 2 轮含 2 次单题超时，剔除后 151/153 = 98.7%）；**新闭卷留出 45 题一次性验收 43/45 = 95.6%**（按 `md5('v2:'+question)` 在非旧闭卷题中分层重拆，与 v1 旧闭卷零重叠；按纪律不回头调参）；失败题公开：闭卷 single-13（印花税率 0.03% 答 0）、join-03（0 行）；开卷 join-07 / rag-28 稳定失败、rag-23 锚点空格差异、rag-30 误判闲聊、base-03/04 第 2 轮超时；归档 `reports/archive/2026-12-25/` |
| 200 题 seen / unseen 分栏（T1，单独口径） | 与 `sql_examples` 相似度 >= 0.8 记 seen（21 题：开卷 18 + 新闭卷 3；6 道完全同题）；不删题、不改锚点、不改拆分。开卷第 1 轮 seen 16/18 = 88.9%、unseen 132/137 = 96.4%；第 2 轮 seen 16/18 = 88.9%、unseen 135/137 = 98.5%；新闭卷 seen 3/3、unseen 40/42 = 95.2%；明细 `reports/archive/2026-12-25/eval_bench_seen_unseen_split.txt` |
| 泛化对照（T2-B0/B1，单独口径，不混入主口径） | **B0 零 few-shot**：`CHATBI_FEW_SHOT=0` 开卷 155 题 **149/155 = 96.1%**（seen 18/18、unseen 131/137 = 95.6%；失败 join-04、join-22、join-34、agg-02 超时、rag-28、rag-30）；**B1 同库新问法 20 题**：**19/20 = 95.0%**（失败 gen-13「付款阶段在2026年6月之后」题面歧义：模型答 90000（仅 7 月），锚点按 `pay_date > '2026-06-01'` 为 290000；保留失败不修改）；报告 `reports/archive/2026-12-25/eval_bench_open_zero_fewshot.txt`、`eval_generalization_paraphrase.txt` |
| 200 题主评测集 v1（历史口径，4B） | 开卷 155 题 / 闭卷留出 45 题；qwen3:4b：**开卷 153/155 = 98.7%**、**闭卷 44/45 = 97.8%**（旧闭卷已用于 v1 验收并封存，按纪律不回头调参） |
| 分层评估集（118 条，整改回归集） | 旧锚点历史口径：按问题 md5 拆 **94 开发集 + 24 留出集**，开发集 87/90 = 96.7%、留出集 22/24 = 91.7%；新锚点三轮全量单轮 94.7% / 98.2% / 94.7%（均值 95.9%，详见下行）；118 已降为整改回归集，不再作为对外主口径 |
| 复杂 SQL 留出集 | `bench_v2_holdout_sql.py --verify-db`：JOIN/窗口/同比/环比 14 题 **14/14 PASS**（真实 MySQL） |
| 公开固定评测集 v1 · 独立答题（51 题） | qwen3:4b 独立作答 **49/51 = 96.1%**（solver qwen3:4b ≠ reviewer qwen3:8b；标签 `independent_answer_eval_not_human_gold`）；薄弱项：aggregate 3/5、负值/零值陷阱 |
| faithfulness（独立 judge） | 最新 12 条真实 RAG 输出、70 claims：50 supported / 15 uncertain / 5 unsupported，claim 支持率 **0.7143**（样本级 4/12 = 0.3333；`eval_reports/faithfulness/20261223_rag12/faithfulness_report.json`）；无独立 judge 时明确 `skipped`，不伪造分数 |
| 检索级指标（20 题） | Hit@1 95% · Hit@3 100% · Hit@5 100% · MRR 0.975 · Recall@5 100% |
| 审批规则引擎（14 题） | 14/14 = 100%（确定性秒出） |
| 安全层（13 项） | 13/13 = 100%（PII 脱敏 / 敏感词过滤 / SQL 护栏） |
| 多轮追问（4 组双轮） | 4/4 = 100%（槽位继承 / 指代消解 / 检索改写） |
| 合同审查 Agent（8 例） | 8/8 = 100%（确定性断言） |
| Spark SQL 离线分析（6 项） | 6/6 = 100% |
| 可追溯评估层（10 条） | 10/10 = 100%（口径 / 来源表 / 数据截止 / SQL） |
| 幻觉 / 拒答压力集（20 条） | 20/20 = 100%，幻觉/越界作答率 0/20 |
| 前端冒烟（17 项） | 17/17（无头 Edge 真点主流程） |
| 新锚点重跑（2026-12-24 准确率整改后，三轮全量单轮） | 第 1 轮（槽位+字典）108/114 = 94.7%；第 2 轮（+指标口径注入）**112/114 = 98.2%**（意图 114/114 · SQL 76/78=97.4% · RAG 23/23 · CHAT 13/13 · 安全 4/4）；第 3 轮复测 108/114 = 94.7%（含 3 次 Ollama 单题超时，剔除后 111/114=97.4%）；**三轮均值 95.9%**；未过题：33（未付款金额选错表）、42（比率自算错）、10/64（单轮方差）、24/25/26（超时）；整改：report_month 槽位注入、TABLE_DOCS notes 补 3 处口径、指标字典 definition 注入 + match_metric 子串抢占修复（非判分规则）；归档 `reports/archive/2026-12-24/eval_report_after_slot_dict_run2.txt` / `run3.txt` |
| pytest 单测 | 529 项（本机实测 528 passed / 1 skipped；61 个测试文件） |
| 并发压测（本地 + 云上） | 本地 Ollama 单 Agent 20 并发 20/20 done（e2e P50 85.1s / P95 151.9s）；云上 A10 双 vLLM 多 Agent 20 并发 20/20 done（调优后 P50 60.5s / P95 102.6s）；40 并发提交 34 接受 + 6 个 503；60 分钟浸泡 116/116 done、显存稳定 18820 MiB |

## 外部评审整改（2026-12-25，T1/T2/T5/T7）

针对 2026-12-25 外部静态评审（88/100；指出评测与 few-shot 同源、判分口径与忠实度落差、规则补丁化、局部工程瑕疵与 B 档 P0）做的本轮整改，**只做 T1/T2/T5/T7，不为了分数改锚点/删题**：

| 项 | 改了什么 | 结果 / 产物 |
|---|---|---|
| **T1 seen/unseen 分栏** | `eval_bench.py` 增加 `SEEN_IDS`（与 `graph.sql_examples` 相似度 >= 0.8，21 道：开卷 18 + 新闭卷 3；6 道完全同题），报告加 `[seen]` 标记与 seen/unseen 汇总 | 开卷两轮 seen 16/18 = 88.9%、unseen 96.4% / 98.5%；新闭卷 seen 3/3、unseen 40/42 = 95.2%；`reports/archive/2026-12-25/eval_bench_seen_unseen_split.txt` |
| **T2-B0 零 few-shot** | `graph.py` 新增 `CHATBI_FEW_SHOT` 开关（默认 1；`0/false/off/no` 关闭），关闭后走无示例 prompt | 开卷 155 题 **149/155 = 96.1%**（seen 18/18、unseen 131/137 = 95.6%）；`reports/archive/2026-12-25/eval_bench_open_zero_fewshot.txt` |
| **T2-B1 同库新问法** | 新增 `eval_generalization.py`（20 题，题面不在 `sql_examples`/200/118；锚点全部只读 SQL 打真实 MySQL 校准；`--verify` 可复核） | **19/20 = 95.0%**；失败 gen-13 题面歧义（“6月之后”模型答 90000，`ref_sql` 锚点 290000），保留失败不修改；`reports/archive/2026-12-25/eval_generalization_paraphrase.txt` |
| **T5 关键字判断去正则** | 删除 `_BLOCK_KEYWORD_RE`，`find_block_keyword` 改 `_iter_sql_word_tokens` 单遍词法 token 判断（跳过字面量/反引号/注释）；补负向与绕过用例 | `graph.py`、`tests/test_sql_guard_ast.py`；AST 白名单未动 |
| **T7 B 档上线方案** | 只出方案不改 B 档代码：多租户/IDOR → 多 Agent 数据出网 → 容器最小权限 → 索引原子写 | [docs/上线前B档修复优先级-2026-12-25.md](docs/上线前B档修复优先级-2026-12-25.md) |

**本轮未做（明确列入边界）**：T2-B2 跨库零 few-shot、T3 0 行换表语义漂移收紧、T4 `_SQL_CACHE` 容量/失效与 `validate_sql`/`run_sql` 重复执行、T6 faithfulness 发布门禁。

## 第三方审计与已知边界（2026-12-24）

2026-12-24 请独立第三方（不参与本项目）做了交叉审计：Neon + Carbon 两个模型各做一次全仓审计，再按 8 个模块组并行深审（graph / server / state_store / multi_agent / contract_agent / schema+finance_rules / rag+qdrant / deploy+scripts），并用独立评审逐条复核 118 题评测。**共报出 186 条问题（去重前），其中 P0 45 条。**

**处理原则**：不追求全修，只修 8 项（A1–A8），其余 P0 全部写进本节声明；**不为评测分数加规则、不改锚点迎合输出、不隐藏审计报告**。

**P0 账本（45 条，按报告条目计）**：已修 **29 条**（A2–A8，含重复报告的同一根因）+ 部分修 **1 条**（A7 的 TLS/HSTS 只给模板）+ 未修 **15 条**（B 档声明）。

### 已修 8 项（A1–A8）

| # | 问题 | 修法 |
|---|---|---|
| A1 | 数字口径不一致：第 42 题锚点漂移（旧 `123906.98` vs 现行 `43.94`）、成绩单 7 处对不上、faithfulness 旧数 | 旧归档报告标注「旧锚点作废」；78 号成绩单按审计逐条修订并加修订记录；README 同步最新数字；用 `python load_data.py` 把 MySQL 与 `synthetic/fin_report.csv` 同步（13 个财务比率科目由旧值改为 CSV 的合理值，资产负债率 123906.98 → 43.94）；新增「新锚点重跑」基线报告 |
| A2 | RBAC fail-open：空 role/dept 放行、`/api/agent/review` 跳过 RBAC、先无隔离执行再后置重跑污染检查点 | `server.py` 入口 fail-closed 强校验（空/未知角色、部门收窄角色无 dept 一律 403）；role/dept 随状态进图，在 `validate_sql`/`run_sql` **执行前**收窄 SQL；`contract_agent` 按部门收窄且不再枚举全公司项目名 |
| A3 | `/api/query_rows` SQL 注入 + 校验/执行解析器差异 | 删除手写转义与正则切片：同一棵 sqlglot AST 完成校验与改写；dept 用 `%s` 参数化绑定，不拼进 SQL |
| A4 | MySQL 队列无 Fencing Token：租约回收后旧 worker 迟到回写把任务逆转 | 任务表加 `lease_token`；`save_job` 带 worker 时走 `WHERE job_id=? AND worker_id=? AND lease_token=? AND status='running'` 条件更新，0 行即丢弃并记审计；`RELEASE_LOCK` 异常不再静默（记日志 + 销毁连接） |
| A5 | SQL 白名单 AST 跨作用域绕过 | 单遍词法扫描（字面量/引号/反引号/注释一次识别）；整棵 AST 递归查 UNION/锁/INTO/参数/危险函数；CTE 名按词法作用域判定；列别名只在 ORDER BY/GROUP BY/HAVING 生效、不污染物理列白名单；`_relax_eq_filters` 改 AST 改写（只放宽实体名称列并转义通配符），回退 SQL 重新过白名单 |
| A6 | 表名/列白名单漂移 | 表名匹配加词边界；`invoice_no` 补进 `SAFE_COLUMNS`；`used_tables` 改 AST 取表名，选表校验改**子集**（含主表带出的子表） |
| A7 | 部署配置 | Nginx 剥离客户端 `X-Auth-*` 身份头；人工确认台 `/api/review` 与 `/review.html` 默认强制 Basic Auth（未挂载 htpasswd 时 fail-closed 500）；补 HSTS/TLS 模板说明 |
| A8 | 5 条代码级真 P0 收尾（二次封盘）：G1 P0-5 瞬态字段不重置、G3 P0-3 重试非幂等、G3 P0-2 `BaseException` 未回滚、G4 P0-2 JSON 解析/提示词边界、Carbon P0-05 `SELECT *` 放行 | ① `classify` 每轮入口重置 `intent/answer/source/sql/validation/retry_count/entity_missing/metric_missing/sources/sql_rows/sql_columns/sql_row_count`；② `_mysql_retry` 只重试 2006/2013 且 commit 阶段断连（打标）禁止重放；③ `_mysql_tx`/`_mysql_enqueue_job_atomic` 改 `except BaseException` 回滚，回滚失败即销毁连接；`RELEASE_LOCK` 校验返回值并提交，失败销毁连接；④ `_parse_json_object` 去掉首代码块盲取与贪婪正则，从后向前 `raw_decode` 取最后一个含裁决键的对象；提示词加数据边界并截断不可信字段；⑤ `SELECT *` 仅当目标表文档列全部在 `SAFE_COLUMNS` 内才放行 |

### 已知边界 / 上线前提（B 档，不修但要声明）

| 问题 | 为什么不修 | 上线前提 |
|---|---|---|
| 多租户 / IDOR / 跨用户检查点归属校验缺失（Carbon P0-04、G2 P0-6） | 项目是单机演示，没有真实多用户 | 上线前必须做多租户隔离与资源归属校验 |
| 容器以 root 运行、挂 docker.sock（G8 P0-2）、备份恢复守卫（G8 P0-4）、最小权限脚本（G8 P0-5） | 属生产运维，不在作品集范围 | 生产需非 root、只读挂载、最小权限 |
| Qdrant 本地锁冲突 / FAISS pickle 反序列化 / 索引先删后写非原子（G7 P0-1~3） | 索引是本地可信文件；换格式要重建库重跑评测 | 生产需哈希校验 + 原子写 + 独立进程 |
| `rag_policy.py` 只做离线门禁，未接在线链路（G7 P0-4） | 策略层定位是离线入库门禁 | 上线前把策略校验接入在线检索链路 |
| 多 Agent：数字真值校验未落地（G4 P0-1）、熔断半开缺失 / 嵌套线程池无墙钟超时（G4 P0-3/4） | 默认 `CHATBI_MULTI_AGENT=0`，只在复核旁路 | 开启多 Agent 前需补齐 |
| 合同审查 11 条规则单边为零盲区（G5 P0-2）、跨表无快照一致性（G5 P0-3） | 改规则等于改业务口径，需业务确认 | 业务确认口径后补规则与快照读 |
| MySQL 队列毒丸任务无最大重试上限（G3 P1-1） | SQLite 单机演示不涉及；多实例上线前补 | 上 MySQL 多实例前加 `attempt/max_attempts` 死信化 |
| `.env.prod` 被多个容器共享（G8 P0-6） | 当前为单机 compose 演示部署 | 生产按容器拆分环境变量并做密钥管理 |
| TLS/HSTS 仅模板未启用（G8 P0-3 部分修） | 需域名证书与运维口令，不入库 | 上线时启用 TLS/HSTS 并挂载 htpasswd |
| 自动化评分 95%+（主口径）与独立评审严格口径 84.75% 的差距 | 差在 RAG 语料外扩写、路由错、锚点漂移；两套口径都公开 | 对外只报可复核口径，不刷分 |
| 评测与 few-shot 同源、跨库泛化未验证（T1/T2 部分修） | T1 已做 seen/unseen 分栏；T2-B0 零 few-shot、B1 同库新问法已做；**B2 跨库零 few-shot 未做** | 对外只声称「同库稳定复现」，不声称跨库泛化；上线换库前必须重建锚点并重跑 |
| 0 行 `_swap_paid_table` 自动换表语义漂移（T3 未做） | 结果会带「(模糊回退)」与 SQL，但换表口径风险真实存在 | 高风险金额类问题建议不自动换表，或答案显式提示人工确认口径 |
| `_SQL_CACHE` 无容量上限/失效、`validate_sql` 与 `run_sql` 各执行一次（T4 未做） | 单机演示延迟可接受；重灌数据后需重启进程 | 生产前加 LRU/失效机制并合并重复执行 |
| faithfulness 未设发布门禁（T6 未做） | 当前 claim 支持率 0.7143、样本级 4/12 如实公开，无独立 judge 时 `skipped` | 上线前把 faithfulness 纳入发布门禁/固定分栏，不伪造分数 |
| P1 85 条 / P2 56 条 | 逐条改完评测口径全变，面试讲不清改了什么 | 按需逐条处理，不批量改 |

审计报告原件共 19 份已归档进仓库：`reports/audit_2026-12-24/`（`audit_2026`、`audit_carbon`、`audit_G1..G8`、`independent_review*`、`number_check`、`doc_consistency`、`test_gaps`、`holdout_new100`、`quickstart_fix`、`tests_added`、`interview_30_questions`），按"不隐藏"原则保留。

## 项目结构

```
chatbi/
├── graph.py                  # LangGraph 主图：路由/澄清/审批规则/NL2SQL 护栏/混合检索 RAG/记忆
├── metrics.py                # 指标口径字典：20 个核心指标 + 可追溯四件套生成
├── approval_rules.py         # 审批流规则引擎（确定性规则）
├── contract_agent.py         # 合同审查 Agent：工具层 + 审批流推导 + 11 条规则体检 + 取证 + 报告/trace
├── multi_agent.py            # 多 Agent 监督闭环：规划 → 执行复核(8B+4B) → 最终审查 → 人工确认
├── spark_analytics.py        # Spark SQL 离线分析：合同指标/风险标记宽表 + 项目汇总
├── settings.py               # 统一配置入口（.env，零配置可跑）
├── server.py                 # FastAPI 网关：中间件/健康检查/指标/任务队列/多 worker/轮询
├── state_store.py            # 状态持久层：SQLite / MySQL（jobs / audit / feedback / review_queue）
├── checkpoint_store.py       # LangGraph 检查点持久化（SQLite / MySQL 共享）
├── security.py               # PII 脱敏 + 输出安全过滤 + RBAC（角色表权限 / 部门行级过滤，sqlglot AST）
├── alerting.py               # 告警规则（纯函数）：队列深度 / 慢请求 / 失败率
├── scheduler.py              # 零依赖定时器，默认关闭
├── vector_store.py           # 向量库适配层：Qdrant（本地持久化，默认）/ FAISS（回退）
├── reranker.py               # 检索第二阶段：轻量重排（词面覆盖/实体命中/MMR）
├── rag_corpus.py / rag_corpus_ext.py / rag_corpus_pdf.py  # 118 段知识语料
├── rag_policy.py / finance_rules.py                        # RAG 入库边界 / 数据规则源
├── build_index.py / qdrant_index.py                        # 索引构建（FAISS / Qdrant）
├── load_data.py / generate_synthetic_data.py / generate_ledger_synthetic.py
├── preflight.py              # 上线前自检：MySQL / Ollama 模型 / FAISS 语料指纹 / Spark 结果表 / 服务健康
├── eval_*.py（18 个）         # 评估脚本：分层集/主评测集/RAG/检索/审批/安全/多轮/Agent/Spark/可追溯/幻觉/faithfulness/泛化
├── eval_harness.py           # 一键回归（pytest + 15 个评估/自检步骤，共 16 步）
├── check_docs.py             # 文档数字自检（AST/import 实测代码数字比对 README / 评审材料）
├── static/index.html         # 极光玻璃拟态前端
├── static/review.html        # 人工确认审核台
├── tests/                    # pytest 单测 529 项（61 个文件）
├── scripts/                  # 数据/知识治理、部署冒烟/压测、备份恢复、公开评测脚本
├── knowledge_assets/         # 知识资产清单与指纹
├── eval_reports/             # 评测报告与证据（含云上运维测试矩阵证据）
├── docs/                     # 架构全景图、评审材料、运维测试矩阵、部署手册、上线前B档修复优先级-2026-12-25
├── synthetic/                # 合成数据 CSV
├── rag_index_qdrant/         # Qdrant 本地持久化索引（bge-m3，本地生成、不入 Git；本机默认检索后端）
├── rag_index/                # FAISS 索引（bge-m3，入库；基线/回退）
├── data/                     # 运行时状态库（不入库）
├── Dockerfile / docker-compose.yml
├── .github/workflows/ci.yml  # GitHub Actions：pytest + 确定性评估 + check_docs
└── requirements.txt / requirements-dev.txt / .env.example / LICENSE
```

## License

MIT © 2026 李世舟
