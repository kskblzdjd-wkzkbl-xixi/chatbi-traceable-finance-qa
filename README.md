# CHATBI — 可追溯的财务问答系统（含合同审查 Agent）

> **面试官 10 秒看懂**
>
> **一句话**：用自然语言查合同台账、付款进度和财务指标，也能问制度、问审批流、审查合同；每个数字答案都带「口径 / 来源表 / 数据截止 / 执行 SQL」四件套，不让模型编数字。
>
> **3 个硬指标**（仓库已有实测，不重新吹大）：
> 1. **答案准确率**：开发集 **96.7%（87/90）** / 留出集 **91.7%（22/24）**（118 题分层评估，qwen3:8b + 真实 MySQL；留出集三轮同为 22/24）。
> 2. **测试**：pytest 单测 **498 项** / 58 个测试文件（本机实测 497 passed / 1 skipped，跳过项需外部 MySQL 开关）。
> 3. **并发边界**：本地闭环历史 **20 并发 7/20 done（35%）**；2026-12-23 本地单 Agent 重测 20 并发 20/20 done（e2e P50 85.1s / P95 151.9s）；**云上 A10 双 vLLM（多 Agent 复核）20 并发 20/20 done，调优后 e2e P50 60.5s / P95 102.6s；40 并发提交 34 接受 + 6 个 503 受控拒绝；60 分钟浸泡 116/116 done**（见 [云上 vLLM 运维测试矩阵](docs/云上vLLM运维测试矩阵与实测结果.md)；50 并发未重跑；仍不是生产高可用）。
>
> **1 个真实端到端演示入口**：`.\start-chatbi.ps1` → 打开 `http://127.0.0.1:8000`；完整验收路径与证据见 [本地闭环验收](docs/deploy_acceptance_local_ollama_xinference.md) 与 [P0 场景实测](eval_reports/deploy_acceptance/user_usage_scenarios_20261222/isolation_runs_20261223/P0_ISOLATION_RESULTS.md)。（仓库暂未附录屏文件。）
>
> **封盘边界（不吹牛）**：当前是**本地闭环验收 + 云上 vLLM 双模型验证 / 面试封盘版**，不是生产高可用上线。历史实测本地 20 并发仅 7/20；P0 隔离时发现的 SQLite 队列竞态、外部模型无超时/熔断、侧门 API 未接 RBAC 已于 2026-12-23 源码修复并补单测（见 [P0 整改记录](#p0-整改补记2026-12-23)）；同轮补跑云上 A10 双 vLLM 20 并发 / 队列上限 / 60 分钟浸泡（T1–T16），并修复 `JOB_TTL` 对 MySQL 不生效、同 session 合同号槽位继承（见 [云上 vLLM 运维测试矩阵](docs/云上vLLM运维测试矩阵与实测结果.md)）。**仍无真实用户/生产流量，鉴权/TLS/限流仍是上线前提**。完整边界见[本地闭环封盘状态](#本地闭环封盘状态2026-12-23)与[不做什么](#不做什么边界)。
>
> **数据口径**：在线演示库是**合成数据**；3.54 亿条公开数据只在仓库外做清洗/离线验证，**没有进在线问答链路**；仓库不含真实企业敏感信息或客户数据。
> 知识库持续更新：`scripts/update_kb.py` 先判定 `noop / incremental / full`；`--apply` 自动备份 → 更新 → 检索探针 → 失败回滚；provider 不一致触发全量重建（118 块）。本地副本回滚已演练，**生产原地回滚仍未演练**。

**架构一图流**（完整架构与状态机见下方 [架构](#架构)，交互式全景图：[`docs/architecture-map.html`](docs/architecture-map.html)）：

```
浏览器 static/index.html
   │ POST /api/chat → job_id；POST /api/agent/review → job_id；GET /api/job/{id}
FastAPI server.py（单 worker 串行队列 / 轮询 / 审计 / 人工确认台 /review.html）
   │ LangGraph 状态机 graph.py：问题 → classify 路由
   ├─ SQL：生成 → 五层护栏 → MySQL 真数 → 口径/来源表/数据截止/SQL 四件套
   ├─ RAG：Qdrant(可回退 FAISS) + BM25 → RRF → 重排 → 参考来源原文
   ├─ 审批规则引擎（确定性）／澄清／闲聊
   └─ 合同审查 Agent：定位合同 → 子表取数 → 规则体检 → 制度取证 → 报告
多 Agent 监督复核（可选，默认关闭）→ 分歧/高风险 → 人工确认队列
依赖：MySQL 只读业务库｜Ollama qwen3:8b/4b + bge-m3｜DeepSeek Flash 1214（多 Agent）｜Spark SQL 离线分析（可选）
```

> 下面是完整版说明（原版详细介绍与详细特性后移至架构之后，按需查细节）。

## 为什么不让模型直接回答

财务场景下，一个数字错了就是事故。这个项目的所有设计都围绕一句话：**模型可以生成 SQL，但数字必须来自数据库，且每个数字可追溯。**

行业里 CFO 和学者反复点名的三个风险，正好对应本项目的三处设计：

| 来源 | 原话 | 对应设计 |
|---|---|---|
| 复旦管院张新教授（2026 复旦 MPAcc 圆桌） | AI 在"**复杂会计逻辑、长链路计算和严格的法条引用**"上仍明显不足，会出现"幻觉"或迎合性错误 | 五层 SQL 护栏 + SQL 白名单 + 失败回填反思 |
| 帆软 CFO 濮丹丹（新理财专访） | "**大模型幻觉存在财务数据失真风险**" | 数字只从 SQL 结果取，不让模型编 |
| 前程无忧 CFO 张丹（财能书院演讲） | 数据治理不到位时，"**AI 幻觉问题会被急剧放大**" | 0 行换表兜底 + 118 条评估锚点全部打真实库校准 |

所以本系统的链路是：

```
用户问题 → 意图路由 → 模型生成 SQL → 五层护栏校验 → MySQL 执行 → 真数返回
                                                          ↓
                              答案 + 口径 + 来源表 + 数据截止 + 执行 SQL
```

制度类问题走 RAG（向量 + BM25 混合检索），答案必须附「参考来源」，同样不让模型凭空作答。

## 不做什么（边界）

明确不碰的，避免功能堆砌：

- **不做核算、制证、过账、银企对账、个税申报** —— 厂商财务机器人已覆盖（对账 2 小时→2 分钟）
- **不做财务共享中心的派单/波峰波谷调度** —— 那是流程问题，不是问答问题
- **不做预算编制、成本分摊建模** —— 需要建模，不是问答能解决的
- **不做预测与决策** —— 财务成熟度 L1–L3 阶段是"查询与解释"，不吹成"智能决策"

## 为什么做这个（需求调研依据）

100 条从业者场景 + 25 篇 CFO 专访/财务 BP 访谈之后，我发现财务人真正卡住的不是"查得慢"，而是**"查出来的数不敢用"**——14 条痛点全在说"不知道这个数哪来的"。项目定位因此从"财务智能检索"改成"**可追溯的财务问答系统**"。

痛点 → 设计 → 代码位置的逐条对照见 [docs/需求调研与设计依据.md](docs/需求调研与设计依据.md)。

## 架构

> 🗺️ **交互式全架构全景图**：[`docs/architecture-map.html`](docs/architecture-map.html)（浏览器直接打开，离线单文件）：8 层架构树 + 5 条端到端链路 + 多 Agent 监督/人工确认 + 数据湖仓→ADS 映射 + 评测治理 + 技术栈/仓库地图；点击任意节点查看细节。

```
浏览器 static/index.html（极光玻璃态：轮询 + 排队位次 + 重试 + SQL/报告卡 + 反馈闭环 + 服务探活）
        │  POST /api/chat → job_id ；POST /api/agent/review → job_id ；GET /api/job/{id} → 结果
FastAPI 网关 server.py（中间件：X-Request-Id + JSON 日志 + 安全响应头；/api/health、/api/metrics、/metrics（Prometheus 文本）、/api/feedback；LLM 180s 超时保护）
        │  持久化 state_store.py → data/chatbi.sqlite（jobs / audit / feedback；检查点独立 SqliteSaver）
        │
后台单 worker 线程（串行队列 · 队列上限 · 同 session 429 · 会话淘汰）
        │  app_graph.invoke（单进程；checkpointer = SqliteSaver）
LangGraph 状态机（graph.py）
  START → classify（信号路由 + 实体校验/指标校验）─┬─ rule（审批流规则引擎：支出类型/金额/单据 → 确定性审批链）
                    ├─ clarify（泛问反问补齐 / 实体或指标不存在 → 明确说没有，不做猜测）
                    ├─ rag   [混合检索: Qdrant 向量(可回退 FAISS) + BM25 → RRF → LLM + 参考来源 + 命中语料原文 sources]
                    │        └ 数字落地校验（答案数字必须能在语料原文找到，否则退回原文摘录）→ 无命中则如实拒答
                    ├─ gen_sql(LLM) → validate(黑名单/白名单/语义) ─┬─ ok → run_sql(超时/缓存/LIKE回退)
                    │                                                 ├─ retry → gen_sql（≤3）
                    │                                                 └─ fail
                    └─ chat（闲聊）
外部依赖：MySQL(只读业务库) ｜ Ollama(qwen3:8b + qwen3:4b + bge-m3) ｜ DeepSeek API(openai/deepseek-flash，多 Agent 规划与审查) ｜ Qdrant(本地持久化，可回退 FAISS) + BM25 ｜ SQLite(状态/审核队列) ｜ PySpark 3.5(离线分析，可选)

合同审查 Agent（独立入口 POST /api/agent/review，与 /api/chat 共用单 worker 队列）：
  contract_agent.run_review → ① resolve_contract（项目名/合同编号）
    → ② get_contract_facts（主表 + 相对方/变更/验收/付款阶段/收款阶段）
    → ③ approval_flow（复用审批规则引擎：签约/变更后/单笔付款三阶段审批链推导）
    → ④ rule_check（11 条确定性规则 → findings + 风险等级，含变更跨阈值/付款超阈值）
    → ⑤ policy_retrieve（复用混合检索+重排，为每条 finding 配制度依据）
    → ⑥ [可选] llm_comment（仅基于工具事实写 2-3 句评语，CHATBI_AGENT_LLM）
    → ⑦ compose_report（结构化报告 + trace，不依赖 LLM 猜数字）

Spark SQL 离线分析（spark_analytics.py，独立脚本不在在线请求链路；纯 Spark SQL：多表 join/聚合/条件标记）：
  MySQL 6 张合同台账表 → SparkSession(local[2]) → spark_contract_metrics（每合同指标+风险标记）
                                               → spark_project_summary（项目级收付款汇总）
  在线 Agent 读取这两张结果表（项目汇总写入报告、trace 记录 spark_offline_metrics；表缺失自动回退明细层）

多 Agent 监督闭环（multi_agent.py，旁路复核，回答主链路不被篡改；CHATBI_MULTI_AGENT=1 开启）：
  question + result(intent/sql/answer/db_rows/sources/report/trace)
    → Planner（DeepSeek Flash 1214 / openai/deepseek-flash）：拆步骤、选工具、定检查点
    → Executors（qwen3:8b + qwen3:4b 独立复核）：核对数字/口径/证据，交叉验证
    → 确定性检查：SQL 只读白名单 + DB 执行真值 + RAG 证据/数字落地 + 审批规则
    → Reviewer（DeepSeek Flash 1214）：最终审查 pass / flag / uncertain
    → flag/uncertain/分歧/高风险 → 带上一轮原因做多轮复审（同一结果，不重查/不重生成；默认最多 2 轮）
    → 仍不通过 或 财务 SQL/规则/Agent 默认 requires_human=True
    → 写入 state_store.review_queue（待人工确认）
  结果返回 result.multi_agent；前端渲染「多 Agent 监督结果」卡片
  人工确认台 static/review.html ↔ GET /api/review、POST /api/review/{id}/decision
  → 批准/驳回写入 review_queue + review_events 审计（操作人/角色/备注）；RBAC 开启时仅 admin/finance 可决定
```

状态机 `FinanceState`（15 个字段）：`question / intent / sql / validation / retry_count / answer / source / slots(实体槽位) / history(Reducer 累加，含答案摘要) / sources(命中语料原文) / entity_missing / metric_missing / sql_rows / sql_columns / sql_row_count`。
三层职责边界：**LangGraph 管控制流、LangChain 管能力层、裸 Python 管规则层**。

### 关键设计取舍（ADR 摘要）

| 决策 | 取舍理由 |
|---|---|
| workflow 而非自主 agent | 财务场景可控性优先：拓扑写死、LLM 只在节点内生成/分类 |
| 意图分类用 LLM 枚举 + 规则兜底 | 小模型自报置信度校准差，不设置信阈值；明显闲聊规则硬过滤省一次调用 |
| 混合检索（向量+BM25→RRF） | 向量管语义/换问法，BM25 管专名/数字/精确词；RRF 无需分数归一化 |
| 检索按 domain 领域加权 | 语料混装「财务制度 + 项目云手册」后同词跨域会串扰；按问句信号词给命中域加权（1.0 vs 0.6），比上 reranker 轻 |
| 重排用轻量确定性信号而非 cross-encoder | 本机无 torch/GPU，bge-reranker 约 1GB 依赖不划算；`reranker.py` 用词面覆盖+实体命中+MMR，接口固定，生产可换 cross-encoder |
| 多轮追问做「检索改写」而非改写原问题 | 指代消解只补检索句（上一轮问题+当前问题），回答仍针对原问题，避免改写漂移进最终答案 |
| SQL 护栏分语法层与语义层 | 反思重试只在校验失败时触发；"语法对但语义错"的静默失败必须主动制造失败信号 |
| 提交 job + 轮询 + 单 worker 队列 | 长请求 30s+ 撞穿透网关超时；单 Ollama 并发抢算力会雪崩 → 排队不崩 |
| SQLite 持久化（任务/审计/检查点） | 零外部依赖单机够用；state_store 接口隔离，未来换 Postgres/Redis 只改一层 |
| 静态话术保底 ≠ 关键词检索 | 兜底是固定话术；关键词检索是 BM25 混合检索一路——名实要对得上 |
| 审批流走确定性规则引擎 | 审批链是明确规则（金额阈值/支出类型/单据类型），不该让 LLM 编；规则节点输出确定、可测、可解释，RAG 只负责解释制度原文 |
| 检索仍保留 FAISS 向量 + BM25 混合，不做全量塞上下文（LLM Wiki） | 当前 118 段全量注入虽可行（约几万 token），但延迟/成本随知识库线性涨且无法溯源；混合检索 top-4（`CHATBI_RAG_TOP_K` 默认 4）每问只喂 4 段、附来源。知识库到几十万字时全量注入不可行——留检索层才是可扩展架构 |
| 合同审查 Agent 用「有界工具编排」而非自由 ReAct | 财务审查 SOP 明确（查合同→查子表→体检→取证→报告）；规则与数字交给确定性工具/规则，LLM 不参与猜数；步骤上限 5 类工具，避免本地小模型函数调用不稳定、无限循环与成本失控（workflow where possible, agent where needed） |
| Agent 的审批流用规则推导，LLM 只可选写评语 | 审批链是明确阈值规则（50 万/单位分档），由 `approval_rules` 确定性推导；LLM 仅在 `CHATBI_AGENT_LLM=1` 时基于工具事实写 2-3 句评语且禁止新增数字/结论；8 例确定性断言锁定 |
| Spark SQL 只做离线分析，不进在线链路 | 在线问答/Agent 需要秒级响应（本地 Ollama 已是瓶颈）；Spark 启动 ~20s 适合离线预计算指标与风险标记，结果表供在线读取；数据量小是 demo 约束（价值在离线/在线分层演示 + 巩固 Spark），结果表缺失自动回退明细层 |
| 本地默认 Ollama 限流，生产可切 vLLM | 本地开发/回退基线用 Ollama 时，`CHATBI_OLLAMA_POOL`（默认 1）信号量把「同时打给模型的请求数」卡住，超出排队等许可而不是一起抢核；2026-12-22 已在 RTX 5070 Ti 12GB 上真实验收 `LLM_PROVIDER=vllm` + Qwen3-4B-AWQ（20/50 并发通过、多 Agent 真实冒烟通过），切换只替换 LLM 客户端层，队列/任务/轮询接口不变；详见 `docs/deploy_acceptance_vllm_real.md` |
| RBAC 在 SQL 层收窄，不动表结构 | 演示库只有 9 张表、没有多租户列；改表要迁移 + 回填。用「角色表级白名单 + 部门行级条件」在 SQL 上收窄，开关默认关闭、不传 role 时行为完全不变；生产可平滑换成数据库行级安全（RLS）或统一鉴权网关 |
| 告警规则写成纯函数 | `alerting.check_alerts(state)` 只做「状态快照 → 告警列表」的纯计算，不读全局、不碰网络，所以阈值语义能在无 MySQL/无 Ollama 的环境里直接单测，规则改动不怕回归 |

## 详细特性（完整版，按需查阅）

> 基于 **LangGraph 状态机工作流 + 混合检索 RAG + NL2SQL 安全护栏 + 有界工具 Agent + 多 Agent 监督审查 + 人工确认队列 + Spark SQL 离线分析** 的企业财务场景 AI 应用（个人项目）：用自然语言查合同台账、付款进度与财务报表指标，也能问制度口径、问审批规则，还能对合同做多步审查并输出带证据与工具轨迹的风险报告；每个数字级回答都经多 Agent 交叉复核，分歧/高风险结果进入人工确认台批准或驳回。
> **核心定位：可追溯** —— 每个数字答案都附「口径 / 来源表 / 数据截止 / 执行 SQL」四件套（`metrics.py` 指标口径字典），业务方拿去汇报经得起追问；不让模型直接编数字，而是模型生成 SQL → 五层护栏校验 → 数据库执行 → 拿真数回来。
> 前端为极光玻璃拟态动态界面（历史三套主题已备份）；数据层按「真实公开数据为主、调研/schema 补缺」组织：以 SEC 公开财报（FSDS / submissions / companyfacts）与 USAspending 联邦合同/援助归档等公开真实数据做清洗、标注、画像与规模验证（已完成 75 个原始 ZIP 约 9.99 GiB / 解压 69.35 GiB 的全量扫描清洗与规则预标注，3.54 亿条原始记录，状态见文档），用真实集团财务调研 + 公开模型调研补企业内部合同/付款 schema，演示行数据明确标注为合成、不冒充真实企业数据；仓库不包含任何真实企业敏感信息或客户数据（见 [数据与知识域](#数据与知识域)）。
> 业务背景与数据边界说明：[docs/业务背景与数据边界.md](docs/业务背景与数据边界.md)（真实集团财务调研背景 + 真实台账 schema + 合成行数据）；公开数据源、许可、清洗标注与边界见 [docs/数据源与数据边界说明.md](docs/数据源与数据边界说明.md)。


- **可追溯四件套（口径 / 来源表 / 数据截止 / SQL）**：`metrics.py` 定义 20 个核心指标的口径字典（定义、公式、来源表、负责方、更新时间）；答案下方自动带出「可追溯信息」卡片，SQL 路另附执行 SQL 卡片；数据截止日期 `CHATBI_DATA_AS_OF` 可配置；`eval_trace.py` 单独评估「可追溯通过率」（10 条）
- **多 Agent 监督审查（防错数 / 防假数）**：`multi_agent.py` 实现三角色协同——**DeepSeek Flash 1214**（`openai/deepseek-flash`）负责总体规划（拆步骤、选工具、定检查点）与最终审查；**qwen3:8b + qwen3:4b** 两个独立执行模型做并发交叉复核（线程池、结果保序、客户端缓存复用、超时/轻量熔断）；中间叠加确定性检查（SQL 只读/白名单、数据库执行行 `db_rows` 真值、RAG 证据/数字落地、审批规则）。任一模型 `flag/uncertain`、模型分歧、确定性检查失败或复核失败 → 带上一轮原因做**多轮复审**（`review_mode="re_review_only"`，只重规划检查步骤并复审同一结果，不重新检索/生成/执行 SQL；默认最多 2 轮）→ 仍不通过或财务 SQL/规则/Agent 高风险结果 → `requires_human=True` 自动进入人工确认队列。覆盖**查数（SQL/RAG）、审批规则、合同审查 Agent** 全链路；复核只校验不篡改原回答，数字真值按 intent 取对应证据；`CHATBI_MULTI_AGENT=1` 开启（默认关闭，测试通过 `tests/conftest.py` 默认关闭真实外呼）。前端在回答下方展示「**多 Agent 监督结果**」卡片：verdict/consensus、Planner/Executors/Reviewer 模型分工、复核轮次、执行模型理由、最终审查理由/建议、人工确认状态与 `review_id` 跳转
- **人工确认队列与审核台（human-in-the-loop）**：`state_store.py` 维护 `review_queue` + `review_events` 审计日志（入队/批准/驳回、操作人、角色、备注）；`POST /api/chat`、`POST /api/agent/review` 的多 Agent 复核结果 `requires_human=true` 时自动入队并返回 `review_id`；`/api/review` 查询待办/历史/统计；`POST /api/review/{id}/decision` 批准或驳回；前端审核台 **`/review.html`** 支持按状态筛选、查看多 Agent 复核详情并提交决定；RBAC 开启时仅 `admin` / `finance` 可批准或驳回，`auditor` 只读 403。人工确认覆盖**查数结果与 Agent 审批流**，未确认前 `requires_human` 保持待处理，不自动放行
- **幻觉防线（实体校验 / 指标校验 / 数字落地校验）**：`sql` 意图先过实体校验（词表取自库内公司/项目/部门/相对方/合同名）与指标校验（`metrics.py` 指标名与关键词 + 字段中文名 + 报表指标项），问题里出现字典里没有的实体或指标（如「华夏公司」「违约罚息金额」）→ 走 `clarify` 明确说没有、不做猜测，不让模型静默忽略或硬套到相近列；RAG 回答做数字落地校验（答案里的数字必须能在命中语料原文里找到，否则退回原文摘录）；`eval_hallucination.py` 20 条压力集 20/20、幻觉/越界作答率 0%
- **LangGraph 状态机工作流（workflow + reflection，不是黑盒 agent）**：意图路由 → `rag` / `sql` / `chat` / `clarify` / `rule` 五路；SQL 生成、SQL 反思修复由 LLM 在节点内完成，执行拓扑由状态机写死——用确定性拓扑约束 LLM 的不确定性；**审批流走确定性规则引擎**（不是让 LLM 编审批链）
- **NL2SQL 安全护栏（5 层）**：黑名单危险词过滤 → 表/列白名单校验（防幻觉臆造列）→ 聚合语义校验（汇总问法必须 SUM/COUNT，未聚合判失败）→ 强制 LIMIT + 查询超时（`max_execution_time=5000`）执行验证 → 失败报错回填 LLM 反思重试 ≤3 次；执行后另有聚合空值自检：结果全 NULL 时自动放宽为 `LIKE` 重查一次（零额外 LLM 调用，治实体名截断）；只读演示库短 TTL 结果缓存；**支持 6 张合同台账主子表的多表 JOIN**（主表 + 变更/相对方/验收/付款阶段/收款阶段）
- **混合检索 RAG（两阶段：召回 + 精排）**：bge-m3 向量 + 字符二元组 BM25 双路召回 → RRF 融合 + 领域加权（`domain` 财务制度/项目云手册，命中域 ×1.0、跨域 ×0.6）→ **轻量重排** `reranker.py`（词面覆盖 + 实体数字命中 + MMR 去冗余，接口固定可换 bge-reranker cross-encoder）→ top-4（`CHATBI_RAG_TOP_K`）→ LLM 分条作答并附「参考来源」；**向量索引支持 Qdrant 本地持久化**（`vector_store.py` 适配层，`VECTOR_BACKEND=auto` 默认优先 Qdrant、缺失自动回退 FAISS；`scripts/migrate_faiss_to_qdrant.py` 只迁移已有向量，不重算 embedding）；**多轮追问检索改写**（`那施工类的呢？` 拼上一轮问题再检索，不改写原问题）；任一路失效不拖垮另一路；两层降级：混合检索（主力）→ 静态话术保底（固定兜底句）
- **反馈闭环 + 轻量安全层**：前端每条回答 👍/👎 → `POST /api/feedback` 落 SQLite `feedback` 表（`/api/metrics` 出好评率）；`security.py` 做日志/审计 PII 脱敏（手机号/身份证/银行卡）+ 输出敏感类别词过滤；索引清单 `rag_index/index_meta.json`（语料数/内容指纹/构建时间/领域分布）
- **澄清节点**：`sql` 意图下「既无时间、又无对象」的泛问（如"付了多少钱？"）→ 反问补齐时间范围/对象，不硬猜
- **多轮对话记忆（持久化）**：LangGraph Checkpointer = `SqliteSaver`（重启不丢）+ `history` Reducer（问题+意图+答案摘要）+ 轻量实体槽位（季度/合同类型/公司/报表月份），对"那施工类呢"式追问做显式指代消解；追问意图漂移用确定性规则兜底
- **多用户并发（排队不雪崩）**：`POST /api/chat` 立即返回 `job_id`（提交/轮询分离，避开网关 ~100s 超时被动断连），后端默认**单 worker 串行队列**执行（本地 Ollama 单实例不被并发抢崩）；部署升级支持 `CHATBI_STATE_BACKEND=mysql` + 进程内多 worker 池（`CHATBI_WORKERS`，租约/心跳/崩溃回收，已离线单测并完成真实 MySQL 与 vLLM 联合验收），前端轮询 `/api/job/{id}` 显示排队位次 + 预计等待（`eta_s` 基于最近 20 个任务平均耗时）；同 session 防重（429）、全局队列上限默认 30（满 503 且前端自动等 5s 重试；2026-12-23 已修复 SQLite/MySQL 入队的 TOCTOU 竞态：槽位检查与占位在同一临界区，见 `tests/test_p0_queue_rbac_endpoints.py`）、审批类问题在 classify 直接短路进确定性规则引擎（不调 LLM，毫秒级）、可选访问口令、前端轮询容错
- **工程化底座**：任务/审计/反馈/审核队列落状态库（默认 SQLite WAL；`CHATBI_STATE_BACKEND=mysql` 切 MySQL 共享表；`auth.py` 身份令牌/反代头绑定）；`scripts/deploy_smoke.py` 与 `scripts/load_test.py` 提供部署冒烟/并发压测脚本；结构化 JSON 日志（含 request_id）；`/api/health` 依赖探活 + `/api/metrics`；pytest 单测 **498 项**（58 个测试文件）+ GitHub Actions CI；Dockerfile + docker-compose 一键起
- **数据与知识持续更新（版本联动，不静默漂移）**：`finance_rules.py` 统一数据清洗/标注/口径规则源；`scripts/update_data_pipeline.py` 批次 sha256 diff + 版本联动台账（默认 dry-run，`--apply` 幂等）；`rag_policy.py` + `scripts/check_rag_ingest.py` 管来源白名单/单块长度/top-k 预算/语料变更→相关评测题；`scripts/update_kb.py` 知识库更新工作流（dry-run 预估 full/incremental/noop、备份、探针、失败自动回滚、history）；`knowledge_assets/asset_manifest.json` 资产指纹校验（损坏可检出，`--update` 修复）
- **独立答题模型评测（不自问自答、不自我验证）**：`scripts/run_public_answer_eval.py` 对公开固定评测集（51 题，文本/数值/空值/布尔）——固定题面 + `source_records` 白名单输入（不泄露 truth / rubric / evidence）交给独立答题模型（qwen3:4b）作答 → 确定性规则判分 → 另一独立模型（qwen3:8b，强制 solver≠reviewer）盲评 + canary 检查 → JSONL 可恢复落盘与分来源/题型/陷阱统计；dry-run/fake 只算链路演练，报告明确标注 `independent_answer_eval_not_human_gold`
- **可观测性（P0 增强）**：`/metrics` 输出 **Prometheus 文本格式**（手写实现，不引入 `prometheus_client` 依赖）——`chatbi_jobs_total` / `chatbi_jobs_failed_total` / `chatbi_queue_depth` / `chatbi_request_duration_seconds`（summary：`_count`/`_sum`）/ `chatbi_llm_calls_total` / `chatbi_sql_rejected_total`，另附运行时长与当前告警数；`alerting.py` 用**纯函数**实现 3 条阈值规则（队列深度 > 20 / 单请求耗时 > 60s / 失败率 > 20%，样本 < 5 不判失败率），命中结果同时出现在 `/api/metrics` 的 `alerts` 字段
- **RBAC 部门级数据隔离（P0 增强，默认关闭）**：`security.py` 内置 `ROLE_DEFS`（admin / finance / auditor：表级 `allowed_tables` + 行级 `dept_scope`）、`can_access_table()`、`apply_row_scope()`；开启 `CHATBI_RBAC_ENABLED=1` 后由 `sqlglot` AST 对所有引用 `dept` 字段表的 SELECT 作用域强制追加本部门条件（多表/JOIN 用 `AND`、子查询逐层覆盖，不再因 SQL 出现 `dept` 字符串或已有 `dept` 条件而跳过）；`/api/table_sample`、`/api/query_rows` 同样接入表级权限与部门行级过滤；越权表/未知角色/解析失败 fail-closed，**不改数据库表结构**
- **并发信号量 + 定时调度（P1 增强）**：`asyncio.Semaphore`（`CHATBI_OLLAMA_POOL`，默认 1）限制同时打给 Ollama 的请求数，超出排队而不是并发抢；`scheduler.py` 零依赖定时器（`threading.Thread` + `Event.wait`，`ENABLE_SCHEDULER=1` 开启）按 `SCHEDULE_INTERVAL_SECONDS` 定时跑 `spark_analytics.py`，失败只记日志不崩

- **前端（极光玻璃拟态）**：动态极光背景 + 毛玻璃主窗体；欢迎卡片、快捷问题 chips（标签即实际发送问题范围，悬停看完整问题）、思考/排队状态文案、SQL 卡片一键复制、可追溯信息卡（来源表可点「查看样本」：分页翻完 + 只看负值行；「查看本次查询命中的行」按 SQL WHERE 还原明细）、RAG 回答附「参考依据 · 命中语料原文」卡片、Agent 报告卡（风险徽章 + 发现卡 + 制度依据 + 可折叠工具轨迹）、**多 Agent 监督结果卡（结论/模型分工/复核轮次/最终审查/人工确认 review_id 与跳转审核台）**、顶栏「人工确认台」入口（`/review.html` 审核队列 + 审计轨迹）、👍/👎 反馈闭环、服务在线探活、访问口令 localStorage 记忆、响应式适配；历史主题备份：`index_aurora.html`（极光初版）/ `index_magazine.html`（杂志风）/ `index_classic.html`（经典蓝）
- **数据/知识域**：公开真实数据为主数据源（SEC FSDS / submissions / companyfacts、USAspending 合同归档，仓库外采集与清洗标注进行中，见 [数据源与数据边界说明](docs/数据源与数据边界说明.md)）；在线演示库为合成 3 表（合同/付款/报表）+ **6 张合同台账主子表**（合同主表 + 变更/相对方/验收/付款阶段/收款阶段子表，schema 取自行业数据字典，数据脱敏虚构）；知识语料共 **118 段** = 制度口径 22 段 + 脱敏行业扩展 15 段（差旅标准/审批流/报销单据/合同台账/担保/项目云摘要）+ **项目云业务手册 PDF 抽取摘要 81 段**（立项/预算/进度/收尾/分析/前期/文档/风险/智能助理/计划/资源）
- **合同审查 Agent（有界多步工具编排）**：`POST /api/agent/review`（复用任务队列/轮询/限流/脱敏）；`contract_agent.py` 工具链——定位合同（项目名/合同编号）→ 拉主表+相对方/变更/验收/付款阶段/收款阶段 → 审批流推导（复用 `approval_rules` 阈值口径：签约审批 / 变更后审批 / 单笔付款审批三阶段）→ 确定性规则体检（11 条：未验收先付款/超结算付款/变更频繁/变更占比≥10%/未结算已付/主表-子表付款不一致/主表-子表收款不一致/应收未收/未付尾款/变更跨审批阈值/单笔付款超审批阈值）→ 制度取证（复用混合检索+重排给每条发现配依据）→ 可选 LLM 综合评语（`CHATBI_AGENT_LLM=1`，默认 0=纯确定性秒级报告；开启后仅基于工具事实 2-3 句）→ 结构化审查报告（风险等级 + 证据 + 工具调用 trace）；**数字与风险判定全部来自工具/规则，可审计、可评测**；前端输入「审查…」或点「合同审查 Agent」芯片出报告卡
- **Spark SQL 离线分析（非 ETL 管道）**：`spark_analytics.py`（PySpark 3.5.9 `local[2]`，独立离线任务不在在线请求链路）用 Spark SQL 做多表 LEFT JOIN + GROUP BY 聚合 + CASE WHEN 风险标记，产出 `spark_contract_metrics`（8 行 × 34 列：每合同指标/风险标记）与 `spark_project_summary`（5 行项目汇总）；在线合同审查 Agent 读取结果表并写入报告与 trace（`spark_offline_metrics`），表缺失/未生成时静默回退明细层；`eval_spark.py` 6 项校验
- **量化评估**：20 条 Golden Set（全链路，对外公布基线，逐字不改）+ **分层评估集扩到 118 条单轮题**（单表 25 / 多表 JOIN 20 / 聚合 15 / RAG 制度 15 / 审批规则 10 / 安全 5 / 变更 8 + 基线 20）+ 多轮追问题库 10 组（`eval_set.MULTITURN_QAS`）+ 12 题 RAG 双版本对比 + 10 题向量探针 + 扩展语料抽查（8 题）+ **多表 JOIN 评估（5 题）** + 检索级指标（Hit@K/MRR/Recall@K）+ 审批规则引擎（14 题）+ 安全层（13 项）+ 多轮追问（4 组）+ **合同审查 Agent（8 例）** + 一键回归 `eval_harness.py`（pytest + 15 个评估/自检步骤，共 16 步）+ 200 题主评测集 `eval_bench.py`（开卷 155 / 闭卷 45，独立跑）+ 评测集自检 `verify_bench.py` + 文档数字自检 `check_docs.py`；共 17 个 `eval_*.py` 评估脚本

## 快速开始（约 10 分钟）

### 0. 前置环境

- Python 3.11+（实测 3.13），MySQL 8+（本机 `127.0.0.1:3306`）
- （可选，仅 Spark 离线分析需要）Java 8+ 与 PySpark 3.5（`pip install pyspark`；本机实测 PySpark 3.5.9 + Java 1.8）；不跑离线分析时 Agent 自动回退明细层，全功能可用
- [Ollama](https://ollama.com) 运行中，已拉取两个模型：
  ```bash
  ollama pull qwen3:8b      # 对话 / SQL 生成模型
  ollama pull bge-m3        # 向量模型
  ```

### 1. 安装依赖

```bash
git clone <repo-url> chatbi
cd chatbi
pip install -r requirements.txt        # 运行依赖
pip install -r requirements-dev.txt    # （可选）测试依赖 pytest/httpx
```

### 2. 灌数据（建库 + 写入 100 合同 / 7 付款 / 78 报表指标）

```bash
python load_data.py
```

> 重新灌数会清空业务表；如已生成 Spark 离线结果表，请重跑 `python spark_analytics.py` 刷新（否则 Agent 会自动回退明细层，不影响使用）。

**想跑规模数据（约 10 万行级）？** 先生成再灌：

```bash
python generate_ledger_synthetic.py --scale 100   # 固定种子幂等：约 2.5 万份合同 + 明细子表 ≈ 16 万行
python load_data.py                               # 再灌进 MySQL
```

> `--scale` 默认 1（8 份合同的演示小数据，输出与历史版本逐字一致）；`--scale 100` 会覆盖 `synthetic/` 里的小数据，恢复演示数据请重跑不带 `--scale` 的命令。规模数据只改行数，不改分布口径（项目/类型/部门仍是有限枚举，聚合结果依然可解释）。


### 3. 构建向量索引

```bash
python build_index.py
```

> 仓库已附带 `rag_index/`；语料变更（`rag_corpus.py` / `rag_corpus_ext.py` / `rag_corpus_pdf.py`）后需重建。

### 4. Spark SQL 离线分析（可选，约 25s）

```bash
python spark_analytics.py   # 生成/刷新 spark_contract_metrics（8 行）与 spark_project_summary（5 行）
python eval_spark.py        # 校验 6 项：结果表行数/风险标记/项目汇总/Agent 读取离线层
```

> 纯 Spark SQL 离线任务（`local[2]`，不进在线请求链路）：读 MySQL 6 张台账表 → 临时视图 → LEFT JOIN/聚合/CASE WHEN 风险标记 → 写回结果表；Agent 读取结果并在报告/trace 中展示，表不存在自动回退明细层。

### 5. 上线前自检 & 启动服务

```bash
python preflight.py   # 上线前自检：MySQL 9 表 / Ollama 模型 / FAISS 语料指纹 / Spark 结果表 / 服务健康
python server.py
```

浏览器打开 **http://127.0.0.1:8000**，试着问：

| 类型 | 提问 |
|---|---|
| SQL 路（被多 Agent 复核） | 天晟2026年二季度服务类收款合同税额合计多少？ |
| 澄清 | 付了多少钱？ → 反问补齐时间/对象 |
| RAG 路 | 对甲签证为什么要三方确认？ / 去西藏出差伙食补助是多少？ |
| 多轮追问 | 先问"天晟二季度服务类收款合同有多少个"，再问"那施工类的呢？" |
| 合同审查 Agent（被多 Agent 复核） | 审查滨海应急指挥平台项目的合同 / 审查 HT-2026-007 合同（风险徽章 + 证据 + 工具轨迹） |
| 审批规则（被多 Agent 复核） | 经营性支出超过50万元需要谁审批？ |
| 人工确认台 | 打开 **http://127.0.0.1:8000/review.html** 查看待确认队列、多 Agent 复核详情与审计日志 |

#### 5.1 开启多 Agent 审查与人工确认

`.env` 配置（示例）：

```bash
CHATBI_MULTI_AGENT=1
OPENAI_API_KEY=sk-...                 # DeepSeek API Key
OPENAI_BASE_URL=https://api.deepseek.com
OPENAI_MODEL=deepseek-flash           # DeepSeek Flash 1214
# 可选：覆盖多 Agent 角色与超时/熔断
# MULTI_AGENT_PLANNER_MODEL=openai/deepseek-flash
# MULTI_AGENT_REVIEWER_MODEL=openai/deepseek-flash
# MULTI_AGENT_EXECUTORS=ollama/qwen3:8b,ollama/qwen3:4b
# MULTI_AGENT_LLM_TIMEOUT_S=60.0
# MULTI_AGENT_CIRCUIT_FAIL_THRESHOLD=3
# MULTI_AGENT_CIRCUIT_COOLDOWN_S=30.0
```

说明：默认关闭多 Agent（`CHATBI_MULTI_AGENT=0`），旧链路与测试不受影响；开启后每条回答会附带 `result.multi_agent`，前端渲染「多 Agent 监督结果」卡片。任意 `flag/uncertain`、模型分歧、确定性检查失败或高风险 SQL/规则/Agent 结果会 `requires_human=true` 并自动进入 `review_queue`（`/review.html`）；RBAC 开启时仅 `admin`/`finance` 可批准或驳回，`auditor` 只读。

### 6. 测试与评估

```bash
python -m pytest -q        # 单测 498 项（护栏/路由/槽位/混合检索/API/审批/Agent/Spark 回退/监控告警/RBAC/变更/调度/口径/幻觉防线/人工确认与别名/领域 schema/数据更新/RAG 边界/Qdrant 与更新工作流/独立答题评测/公开 ADS 湖仓与问答映射/多 Agent 监督闭环/RAG 新知识块/评测版本绑定/P0 并发与 RBAC 回归）
python eval_harness.py     # 一键回归：pytest + 15 个评估/自检步骤（共 16 步）→ reports/eval_summary.txt
```

单独复现：

```bash
python eval_set.py        # 全量分层评估集 118 条（含 20 条基线）→ eval_report.txt（历史报告归档于 reports/archive/2026-12-23/）
python eval_set.py --baseline   # 只跑对外公布的 20 条 Golden Set
python eval_rag_v2.py     # 12 题 RAG 双版本对比 → reports/eval_report_rag_compare.txt
python probe_rag_v2.py    # 向量主路径探针（全 Y = 未静默降级）
python eval_ext.py        # 扩展知识域抽查（8 题）
python eval_pdf.py        # PDF 语料抽查（6 题，项目云手册）
python eval_join.py       # 多表 JOIN NL2SQL 评估（5 题，合同台账主子表）
python eval_retrieval.py  # 检索级评估（Hit@1/3/5、MRR、Recall@5）→ reports/eval_retrieval_report.txt
python eval_approval.py   # 审批规则引擎评估（14 题，确定性秒出）
python eval_safety.py     # 安全层评估（13 项：PII 脱敏/敏感词过滤/SQL 护栏，确定性秒出）
python eval_multiturn.py  # 多轮追问评估（4 组双轮：槽位继承/指代消解/检索改写）
python eval_agent.py      # 合同审查 Agent 评估（8 例：定位/取数/审批流/规则/取证/报告，确定性秒出，输出 reports/eval_agent_report.txt）
python spark_analytics.py # Spark SQL 离线分析（先生成 spark_contract_metrics / spark_project_summary 两张结果表）
python eval_spark.py      # 校验 Spark 结果表 + Agent 读取离线层（6 项）
python eval_hallucination.py    # 幻觉 / 拒答压力集（20 条，需 MySQL + Ollama）
python eval_bench.py --split open    # 200 题主评测集开卷（155 题；--split closed 闭卷 45 题，需 MySQL + Ollama）
python verify_bench.py    # 评测集自检（不调 LLM，需 MySQL）
python scripts/run_public_answer_eval.py --mode live   # 公开固定评测集 51 题独立答题评测（solver qwen3:4b ≠ reviewer qwen3:8b，需 Ollama）
python scripts/update_kb.py            # 知识库更新 dry-run 预检（noop/incremental/full + 备份/探针/回滚工作流）
python scripts/check_rag_ingest.py     # RAG 入库边界检查（来源白名单/块长/top-k 预算/语料快照）
python scripts/check_knowledge_assets.py  # 知识资产指纹校验（别名/评测集/SQL 切片/RAG 索引）
python check_docs.py      # 文档数字自检（不调 LLM、不连 MySQL）
```

### 7. Docker 一键起（可选）

```bash
cp .env.example .env
docker compose up --build      # app:8000 + mysql:3306；Ollama / Spark 离线分析跑宿主机
```

**生产化部署升级（模板与手册）**：`docs/部署架构与运维手册.md`、`.env.prod.example`、`docker-compose.prod.yml`、`deploy/nginx.conf`、`deploy/prometheus/`、`deploy/grafana/`、`deploy/observability.compose.yml`、`docs/deploy-readiness-checklist.md`。当前已具备 vLLM（`LLM_PROVIDER=vllm` / `vllm/qwen3-*`）、Qdrant Server（`QDRANT_URL`）、MySQL 状态后端/租约队列/进程内多 worker 池（`CHATBI_STATE_BACKEND=mysql`、`CHATBI_WORKERS`）、MySQL 共享 LangGraph 检查点（`CHATBI_CHECKPOINT_BACKEND=mysql`，默认仍 sqlite）、身份绑定（`auth.py`、`CHATBI_AUTH_ENABLED=1`）、部署冒烟/压测/备份恢复脚本与 Prometheus 告警/Grafana 看板资产。真实验收记录：本地 MySQL 状态表/2-4 workers/认证/RBAC/审核 409 与 20 并发 **20/20 通过**；50 并发 **提交 50/50 接受、孤儿 0**，但当前共享 Ollama 推理吞吐下 300s 内仅 5/50 完成（瓶颈在模型吞吐，不冒充通过）；Docker Qdrant Server 全量重建 131 块、检索 6/6 一致、noop/快照/回滚护栏通过；MySQL dump/临时库恢复 **38/38 对象、23283/23283 行一致**、SQLite 在线备份/恢复 `integrity_check=ok`、Qdrant 快照恢复到全新容器 131/131 点一致；Nginx 配置 `nginx -t` + 容器实测反代/`/metrics` 内网限制/安全头/限流、`docker compose config` 解析通过；Prometheus `promtool` 6 条告警规则通过并真实抓取到指标；MySQL 共享检查点跨独立进程读写真实通过；真实 vLLM 已在 RTX 5070 Ti 12GB（WSL + torch cu130 + vLLM 0.35 + Qwen3-4B-AWQ）联调通过：quick 冒烟 6/6、20 并发 20/20 done（e2e P50 27.0s/P95 44.6s）、50 并发 50/50 done（e2e P50 47.3s/P95 88.9s）、多 Agent（DeepSeek Flash Planner/Supervisor + vLLM 执行/复核）真实冒烟通过并 `requires_human=true` 入队；真实 Xinference bge-m3（CPU 独立环境，1024 维）已验收：临时 Qdrant 131 块全量重建 + 检索 Hit@1 19/20、MRR 0.975；发现 CPU 重建 86s 超过原 30s 超时并新增可配置 `EMBED_TIMEOUT_SECONDS`；生产切 Xinference 前需全量重建索引；Grafana 11.3.0 容器实跑（provisioning 数据源/12 面板看板/数据源代理读取 6 条规则）通过；MySQL 队列 + 4 worker + 真实 vLLM 联合并发 20/50 并发均 100% 完成（50 并发 e2e P50 20.2s/P95 33.4s，优于 SQLite 单 worker 47.3s/88.9s）；`CHATBI_MULTI_AGENT=1`（DeepSeek Flash + 真实 vLLM 4B 执行/复核）20/50 并发均 20/20、50/50 完成且多 Agent 全量生效（P50 60.9s / 122.7s，无降级）；数据库最小权限账号 `chatbi_app`（脚本 `scripts/db_least_privilege.py`，业务表/视图只读 + 6 状态表 DML + 启动兼容 CREATE/SHOW VIEW，8 项越权被拒）与自动备份 `scripts/auto_backup.py`（--once/--keep/常驻信号退出 + 备份恢复演练 38/38 对象一致）已验证；Alertmanager 告警路由/抑制与 Loki 写入查询已通过临时容器实测（Loki/Promtail/Alertmanager 独立 overlay，真实企业微信/飞书/邮件送达未验、Promtail 需 Linux 主机实跑）；真实双 vLLM 8B+4B + DeepSeek 单题多 Agent 验收已完成（8B flag、4B pass、Supervisor pass、requires_human 入队）；仍待：双 vLLM + Xinference 联合常驻、整栈 Docker Compose/GPU 实跑、Redis、DeepSeek 配额熔断/自动回退 Ollama。另有**本地闭环验收（8015 临时实例：Ollama `qwen3:8b`/`qwen3:4b` + DeepSeek Flash Planner/Supervisor + Xinference `bge-m3` CPU + 本地 Qdrant + SQLite 单 worker）**：Xinference 重编码全量重建 118 块、检索 Hit@1 19/20 / MRR 0.975 / Recall@5 100%；SQL 多 Agent 答案 2402.49、8B/4B/Supervisor 均 pass、`requires_human=true`/`review_id=1`；RAG 4 条来源、pass、`review_id=2`；人工审核 `POST /api/review/1/decision` 批准 HTTP 200、`review_events` 留痕，`review_id=2` 仍 pending。该闭环不是双 vLLM + Xinference 同时常驻验收（118 块也不同于旧 Xinference 独立验收的 131 块），详见 `docs/deploy_acceptance_local_ollama_xinference.md`；用户使用/上线失败场景集（S01–S16，含基线映射与上线决策）见 `eval_reports/deploy_acceptance/user_usage_scenarios_20261222/`。详见 `docs/deploy_acceptance_mysql_real.md`、`docs/deploy_acceptance_qdrant_server.md`、`docs/deploy_acceptance_backup_restore.md`、`docs/deploy_acceptance_nginx_compose.md`、`docs/deploy_observability.md`、`docs/deploy_acceptance_checkpoint_mysql.md`、`docs/deploy_acceptance_vllm_mysql_workers.md`、`docs/deploy_acceptance_multi_agent_concurrency.md`、`docs/deploy_acceptance_db_backup_hardening.md`、`docs/deploy_acceptance_observability_hardening.md`、`docs/deploy_acceptance_local_ollama_xinference.md` 与部署手册状态标注。

### 8. 监控 / 权限 / 定时调度（可选，全部默认关闭）

| 能力 | 开关（`.env`） | 说明 |
|---|---|---|
| Prometheus 指标 | 无（始终开启） | `curl http://127.0.0.1:8000/metrics` 拿 Prometheus 文本；`/api/metrics` 里同时有 `alerts` |
| 告警阈值 | 见 `alerting.THRESHOLDS` | 队列深度 > 20（warning）/ 单请求 > 60s（warning）/ 失败率 > 20% 且样本 ≥ 5（critical） |
| 部门级数据隔离 | `CHATBI_RBAC_ENABLED=1` | 请求体带 `role`（admin/finance/auditor）+ `dept`；finance 只看本部门，auditor 全部门只读但看不到财务月报；`/api/table_sample`、`/api/query_rows` 同样走 AST 行级隔离与表权限 |
| Ollama 并发上限 | `CHATBI_OLLAMA_POOL=1` | `asyncio.Semaphore` 控并发，超出排队等许可 |
| 定时跑 Spark 离线分析 | `ENABLE_SCHEDULER=1` + `SCHEDULE_INTERVAL_SECONDS=3600` | 零依赖定时器（`threading.Thread` + `Event.wait`），失败只记日志不崩 |

```bash
# 验证示例（需先启动 server.py）
curl -s http://127.0.0.1:8000/metrics            # Prometheus 文本
curl -s http://127.0.0.1:8000/api/metrics        # JSON：含 alerts / ollama_pool_size / rbac_enabled
curl -s -X POST http://127.0.0.1:8000/api/chat -H "Content-Type: application/json" \
     -d '{"question":"我们部门付款合计多少？","session_id":"rbac-1","role":"finance","dept":"工程管理部"}'
```

**为什么本地默认仍保留信号量限流？** 本地开发/回退基线走 Ollama（qwen3:8b/4b + bge-m3），在共享单实例上盲目放大并发只会互相争抢算力；`asyncio.Semaphore` 把并发压到 `CHATBI_OLLAMA_POOL`，配合单 worker 串行队列、同会话 429、队列上限 503 保证排队不雪崩。**生产推理路径已支持并真实验收 vLLM**：2026-12-22 在 RTX 5070 Ti 12GB（WSL + torch cu130 + vLLM 0.35）上用 Qwen3-4B-AWQ 跑通 `LLM_PROVIDER=vllm`，20 并发 20/20、50 并发 50/50、多 Agent 冒烟均通过；切换只需替换 LLM 客户端配置，队列/轮询/指标接口不变。详见 `docs/deploy_acceptance_vllm_real.md`。

**MySQL 队列 + 多 worker + vLLM 与多 Agent 并发**：`CHATBI_STATE_BACKEND=mysql` + `CHATBI_WORKERS=4` + 真实 vLLM 4B 下 20/50 并发 20/20、50/50 done（50 并发 e2e P50 20.2s/P95 33.4s）；`CHATBI_MULTI_AGENT=1`（Planner/Reviewer=DeepSeek Flash，执行/复核=真实 vLLM 4B，两个角色共用单一 4B 端点）20/50 并发 20/20、50/50 done 且多 Agent 全量生效（P50 60.9s / 122.7s，无降级；审核记录自动入队，压测生成的 pending 记录已清理）。详见 `docs/deploy_acceptance_vllm_mysql_workers.md`、`docs/deploy_acceptance_multi_agent_concurrency.md`。最小权限数据库与自动备份见 `docs/deploy_acceptance_db_backup_hardening.md`，Alertmanager/Loki 日志告警见 `docs/deploy_acceptance_observability_hardening.md`。

**本地闭环封盘状态（2026-12-23；以下为整改前历史证据，当前修复见 P0 整改补记与第二轮）**：封盘提交 `3895894`（本地 Ollama 双模型 + Xinference `bge-m3` 闭环验收）→ `0b7b071`（P0 隔离场景实测证据）→ `7a4285d`（P0 结果与封盘边界；GitHub Actions run `51224685955` success）。场景集与证据入口：`eval_reports/deploy_acceptance/user_usage_scenarios_20261222/`（S01–S16 映射见 `ops_scenarios.json` / `OPS_SCENARIO_MATRIX.md` / `DECISION_RULES.md` / `BASELINE_STATUS.md`；隔离实测见 `isolation_runs_20261223/P0_ISOLATION_RESULTS.md` 及同目录 JSON）。**口径边界**：这是本地闭环验收/面试封盘版，不是生产高可用上线；实测单用户 SQL 61.108s / RAG 98.916s，5 并发 5/5 done（P95 195.671s），20 并发 7/20 done（35%，13 timeout）、50 并发未跑；S05 本地 SQLite `MAX_QUEUE=1` 仍全部 HTTP 200（无队列拒单），S10 DeepSeek 死端点时 health 仍 `ok` 且任务 running 超过 60s 未结束，S13 本地未鉴权。上线前必须补 DeepSeek 超时/熔断/降级、队列拒单策略、鉴权/TLS/限流；S03 并发 50、正式持续浸泡、S16 多 API 副本/独立 worker、生产原地回滚、双 vLLM + Xinference 纵向对比留待服务器阶段。

### P0 整改补记（2026-12-23）

- **队列 TOCTOU**：`_enqueue` 在 `_jobs_lock` 内完成同会话检查 + 槽位检查 + queued 占位；MySQL 分支新增 `state_store.enqueue_job_atomic`（`GET_LOCK` + 同事务写入 job/query_log）；4 并发 `MAX_QUEUE=1` 单测只接受 1 个请求，其余 429/503。SQLite 槽位按 queued+running 计数（比旧语义更严格）。**重测结果**：单 Agent 路径 20 并发 **20/20 done**（submit 20/20、timeout 0、job_error 0；queue_wait P50 75.0s、e2e P50 85.1s/P95 151.9s）；50 并发与多 Agent 开启下 20 并发未重跑，不混称。
- **RBAC AST 化**：`security.py` 用 `sqlglot` 重写 `apply_row_scope`/`referenced_tables`，解析失败/多语句/非只读/越权表 fail-closed；finance 角色无论 SQL 是否出现 `dept` 字符串、别名或已有 `dept` 条件，都被强制追加本部门条件；多表/JOIN 用 AND，子查询/派生表/CTE 逐作用域覆盖；`/api/table_sample`、`/api/query_rows` 已补表级权限 + 行级过滤（认证开启时角色/部门只取自身份）。
- **多 Agent 诚实化与性能**：`run_reviewers` 改为 `ThreadPoolExecutor` 并发且保持输入顺序；`build_llm` 进程内缓存复用；新增 `MULTI_AGENT_LLM_TIMEOUT_S`（默认 60s）与轻量熔断环境变量；把“回炉重查”统一改称**多轮复审**（`review_mode="re_review_only"`，不重检索/不重生成/不重执行 SQL），不再宣称不存在的行为。
- **细节修复**：RAG 明确拒答时不再追加【参考来源】、清空命中语料卡片；`/api/health` 在多 Agent 开启且配置外部 Key 时增加 `external_llm` 探活；修正合成报表比率类科目量级（资产负债率由脏值改为合理值 43.94，`eval_set.py` 锚点同步；历史评测报告保留作历史证据）。
- **回归**：`python -m pytest -q` 全量 498 项（497 passed / 1 skipped，58 个测试文件）；`python check_docs.py` 通过。
- **补完与 live 复验（2026-12-23 第二轮）**：`graph.py` 的 `check_sql_whitelist` 改 `sqlglot` AST（只读/单语句/表白名单/系统库拒绝/CTE/窗口/别名），4 处 `pymysql.connect` 改线程本地复用连接（`ping(reconnect=True)` + 异常回滚重建）；新增 `bench_v2_holdout_sql.py`（14 题 JOIN/窗口/同比/环比率复杂 SQL，**真实 MySQL 复验 14/14**）与 `eval_faithfulness.py`（独立 judge；无配置明确 `skipped`，不伪造分数）；根目录历史报告/日志归档到 `reports/archive/2026-12-23/`，README 首屏改为“面试官 10 秒看懂”；`eval_summary` 等脚本默认输出改 `reports/`（`eval_set.py`/`eval_bench.py` 受绑定约束暂留原路径）。
- **live 冒烟结果**：真实服务 `/api/health` → 200（mysql/ollama/external_llm 均 ok）；RBAC 开启后 auditor 拉 `fin_report_tb` 403、finance 跨部门 `query_rows` 0 行、缺角色 403；单轮图链路 SQL **8.7s** / RAG **6.0s**；多 Agent 全链路 SQL **127.77s** / RAG **46.65s**（`review_mode=re_review_only`、`rerun=false`）——**仍未达 10s 目标**，瓶颈在外部 planner/supervisor 多轮串联，不能宣称延迟已解决。**交互演示/10s 目标请保持 `CHATBI_MULTI_AGENT=0`**（走单轮链路，实测 8.7s/6.0s）；多 Agent 仅作为显式开启的“深审模式”，不混称实时链路。
- **复杂 SQL + faithfulness 实测补记**：`bench_v2_holdout_sql.py --verify-db` 真实 MySQL **14/14 PASS**；`eval_faithfulness.py` 用独立 DeepSeek judge 对 2 条真实 RAG 冒烟输出评测：17 claims → **15 supported / 2 uncertain / 0 unsupported**，claim 支持率 **0.8824**，样本忠实率 1/2（1 条 uncertain；仅 2 条冒烟，不是正式基准分数）；无独立 judge 时明确 `skipped`、不伪造分数。
- **20 并发重测**：隔离 8010 + 临时 SQLite 状态库 + 单 Agent 模式（`CHATBI_MULTI_AGENT=0`），`scripts/load_test.py --concurrency 20 --total 20`：**submit 20/20 accepted、done 20/20、failed 0、timeout 0**；`queue_wait P50 75.0s / e2e P50 85.1s / P95 151.9s`（报告 `reports/live20_after_fix.json`，被 `.gitignore` 忽略，仅本地证据）。

## API

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/chat` | `{question, session_id, role?, dept?}` → `{job_id, status, queue_position}`；空问 400 / 同会话在跑 429 / 队列满 503（2026-12-23 修复队列竞态后已有并发单测覆盖；SQLite 槽位按 queued+running 计数，严格于旧语义）；`role`/`dept` 仅在 `CHATBI_RBAC_ENABLED=1` 时生效 |
| POST | `/api/agent/review` | 合同审查 Agent：`{question, session_id}`（如「审查滨海应急指挥平台项目的合同」/「审查 HT-2026-007 合同」）→ 复用 job 轮询；结果为 `{answer, intent:'agent', report:{risk_level, contracts(含 approval_flow / spark_metrics), findings, sources, llm_comment, spark}, trace}` |
| GET | `/api/job/{id}` | `{status, queue_position?/result?/error?}`；已完成结果持久化，重启后仍可查 |
| POST | `/api/feedback` | `{job_id, session_id, rating(1/-1), comment?}` → 点赞/点踩落库，返回 `feedback_up/down/total` |
| GET | `/api/review` | 人工确认队列：`status=pending/approved/rejected/all&limit=50` → `{status, items, events, review_pending/approved/rejected/total}`；多 Agent 判为需人工时自动入队；`events` 为最近 20 条审核操作审计日志（入队/批准/驳回、操作人、角色、备注） |
| POST | `/api/review/{review_id}/decision` | `{decision:'approved'|'rejected', reviewer?, role?, note?}` → 写入人工确认结果并返回更新后的记录；RBAC 开启时仅 `admin`/`finance` 可决定，`auditor` 403；操作写入 `review_events` 审计 |
| GET | `/api/metric-aliases` | 科目别名维度：`status=all/mapped/candidate/confirmed` → `{status, stats, items}`；候选未人工确认不自动并入正式口径 |
| GET | `/api/health` | 依赖探活：`{status, checks:{mysql,ollama,external_llm?}, queue_len}`；多 Agent 开启且配置外部 Key 时额外探活外部审查模型 |
| GET | `/api/metrics` | 进程计数：提交/完成/错误/队列/审计行数/运行时长 + `feedback_*`/`review_*` + `alerts`（命中告警）+ `ollama_pool_size` / `rbac_enabled` |
| GET | `/metrics` | Prometheus 文本格式（手写，无第三方依赖）：jobs/失败数/队列深度/耗时 summary/LLM 调用数/SQL 拒绝数/告警数 |
| GET | `/api/stats` | 队列与活跃任务概览 |
| GET | `/api/table_sample` | 源表样本：`table` 白名单校验，`limit/offset` 分页，`negative=1` 只看负值行；RBAC 开启时支持 `role/dept` 表权限与部门行级过滤；返回 `columns/rows/total/matched/negative_rows`（前端「查看样本 / 只看负值行」） |
| GET | `/api/query_rows` | 按答案 SQL 的 WHERE 条件还原「本次查询命中的明细行」（白名单 + 仅单表 SELECT；RBAC 开启时强制表权限与部门行级范围，防止显式 `dept='其他部门'` 绕过；JOIN/分组时回退提示用样本弹层） |

可选鉴权：`.env` 设 `CHATBI_ACCESS_TOKEN` 后，`/api/*` 需带 `X-Access-Token` 头或 `?token=`；前端从链接 `?token=` 自动携带。

## 数据与知识域

- **公开真实数据（主数据源，用于清洗标注 / 数据画像 / 规模验证；采集在仓库外 `chatbi_public_data`，不进 Git）**：只采官方公开来源，来源 URL、许可说明、大小、sha256 与边界见 [docs/数据源与数据边界说明.md](docs/数据源与数据边界说明.md)。
  - **SEC Financial Statement Data Sets**：季度 XBRL 财报结构化数据；`manifest.jsonl` 记录 71 个 completed ZIP（覆盖 2009q1–2026q3；ZIP 内成员解压后约 30.03 GiB）
  - **SEC submissions**：EDGAR 批量申报元数据；`submissions.zip` completed（约 1.32 GiB 压缩 / 解压 5.46 GiB，1,003,493 个成员，997,907 个公司主文件 + 5,585 个历史 part）
  - **SEC companyfacts**：XBRL company facts 批量归档；`companyfacts.zip` completed（约 1.33 GiB 压缩 / 解压 18.29 GiB，21,063 个公司 JSON）
  - **USAspending Award Data Archive Contracts Delta / Assistance Delta**：美国联邦合同与援助交易归档；Contracts `1,190,233,396` 字节（解压 7.66 GiB，4 CSV）与 Assistance `804,162,804` 字节（解压 7.91 GiB，6 CSV）均已 completed 并写入 manifest（URL、许可、sha256、zip 完整性 ok）
  - `manifest.json` 最终快照（`generated_at` 2026-12-21T14:37:19Z）：目标 10.00 GiB、**75 个文件 / 10,723,270,517 字节 / 9.9868 GiB**；10GB 阶段目标已达成，20GB 仍是计划口径不是已落盘事实
  - 全量清洗/规则预标注/画像（`scripts/audit_full_finance_data.py`，规则版本 `v2-full-20261221`）：全量扫描 **354,067,666** 条原始行/记录（FSDS 188,865,277、companyfacts 127,814,626、submissions 27,890,913、USAspending 9,496,850），clean **345,984,509**、quarantine **8,083,157**；clean 抽样导出 81,163 条、人工复核队列 2,068 条（`human_reviewed=false`，规则预标注不是人工金标）。通用数据吸收模型、26 个场景模板（`scenario_templates_v2.md`）、100 个科目别名候选（41 个种子映射 / 59 个待人工确认）与财务方向改进清单见数据源文档；全量统计不是逐行落库，不能与旧 Spark 抽样 v1 数字混比
- **合成演示数据（调研 / schema 补缺，不冒充真实数据）**：企业内部合同/付款/审批场景无合法公开数据，由 `generate_synthetic_data.py` 生成，保留真实企业台账 schema 与业务形态（三表结构、会计科目、合同类型枚举、季度/月度口径），公司与金额全部虚构。
  - `contract_tb` 100 条（34 条服务类）｜ `payment_tb` 7 条（19 列 = 1 主键 + 18 业务列）｜ `fin_report_tb` 78 条（万元）
  - 预设锚点：服务类税额合计 `2402.49`、滨海应急指挥平台未付款 `1200000`、营业总收入本年累计 `1564` 等
  - **合同台账主子表 6 张**（`generate_ledger_synthetic.py` 生成，schema 取自行业合同台账数据字典）：`contract_main_tb` 8 条 + `contract_change_tb` 变更 7 条 / `contract_party_tb` 相对方 16 条 / `contract_acceptance_tb` 验收 5 条 / `contract_pay_stage_tb` 付款阶段 10 条 / `contract_receive_stage_tb` 收款阶段 2 条；表间以 `contract_no` 关联，供多表 JOIN 查询
  - **领域 schema v2（13 张新表 + 3 个视图，只增不改老表）**：`scripts/schema_v2_additive.sql` 已在本地 MySQL 8.4.9 实库执行（执行前备份，备份文件不入 Git）；`scripts/import_schema_v2_slice.py` 将合成切片（批次 `sqlslice-ff0b130084b1`：主体 8 / 交易 15 / 付款计划 10 / 付款 10 / 收款 2 / 分摊 12）按幂等键导入并逐合同对账，精确差异 0、未解释余额 0；清单 `knowledge_assets/sql_slice/demo_slice_v1.json` 明确标注为合成演示切片，亿级公开数据仍走仓库外 Spark/Parquet
- **制度语料（共 118 段）**：`rag_corpus.py` 22 段（财务口径/业务规则/背景）；`rag_corpus_ext.py` 15 段**脱敏行业扩展语料**（差旅住宿/伙食/补贴标准、报销审批流金额阈值、报销单据类型、合同台账数据字典、担保台账字段、项目云立项/健康度/风险流程）——来源为集团财务共享基础数据资料与项目云手册的脱敏提炼；`rag_corpus_pdf.py` **81 段项目云（YonBIP）业务手册 PDF 抽取摘要**（立项/预算/进度/收尾/分析/前期/文档/风险/智能助理/计划/资源，脱敏业务口径；原件不入库，仅本地学习）
- **审批流规则引擎**：`approval_rules.py` 把审批口径做成确定性规则——经营性支出 ≤50 万走「分管领导→总经理」、>50 万加签「董事长」；投资/融资性支出到「董事长」（还本付息到总经理）；费用报销通用链 + 超额度加签董事长；按单位分档阈值（脱敏示例 单位A 40 万）
- **Spark SQL 离线分析结果表**（运行 `spark_analytics.py` 生成；手工触发，可用 `ENABLE_SCHEDULER=1` 接定时调度）：`spark_contract_metrics` 8 行 × 34 列（合同基础信息 + 变更/验收/付款阶段/收款阶段聚合 + 变更占比/付款比例 + `flag_acceptance_missing` / `flag_over_settlement` / `flag_change_frequent` / `flag_change_ratio_high` / `flag_payment_over_limit` / `flag_approval_escalation` / `flag_pay_mismatch` + `etl_batch`）；`spark_project_summary` 5 行（项目级合同数/金额/已付/应付/已收/未收/风险标记数）；在线 Agent 优先读取，缺失时静默回退明细层
- **公开数据 Spark 验证（独立规模验证线）**：`scripts/spark_sec_analysis.py` 对 SEC FSDS 抽样（8 个 ZIP 合计 933.0 MiB、每文件最多 10 万行，PySpark 3.5.9 / `local[2]`）实跑清洗、规则标注、Parquet 分区与 Spark SQL 聚合；不替代在线业务表，是抽样验证，不冒充 10GB 全量
- **规模数据（可选）**：`python generate_ledger_synthetic.py --scale 100` 在基准 8 份合同之上按固定种子扩样（约 2.5 万份合同 / 16 万行明细），用于演示「数据量放大后 Spark 离线分析才有意义」；`--scale 1`（默认）与历史输出逐字一致

## 数据来源与合规边界

- **数据分层**：公开真实数据（SEC / USAspending，见 [docs/数据源与数据边界说明.md](docs/数据源与数据边界说明.md)）为数据画像与规模验证的主数据源；表结构（字段 / 主外键 / 业务约束）与业务形态取自真实集团财务台账，并由调研 + 公开财务模型调研补齐企业内部合同/付款 schema，再由**明确标注的合成演示数据**补行数据（公司、项目、人名、金额均为造数），不在公开美国数据上硬套企业口径。
- **禁止编造与冒充**：不编造真实企业、真实合同、真实金额；合成数据只标为演示/合成，不冒充真实数据；SEC 公开财报 / USAspending 联邦合同授予数据不冒充中国企业内部合同/付款台账。
- **客户敏感数据**：仓库内**不含任何真实企业数据与客户名称**；不使用客户/集团内部敏感数据，不把真实脱敏账套入库；`data/` 已在 `.gitignore` 排除，采集的公开数据目录在仓库外、不进 Git，由采集脚本记录 URL/许可/sha256 且可复核；演示数据由 `generate_synthetic_data.py` 固定 seed 生成、可复现。
- **清洗标注与人工确认**：公开数据走 `scripts/audit_full_finance_data.py`（全量 v2 规则）与 `scripts/clean_label_finance_data.py`（试点导出）做数值/日期/单位/币种校验、去重、异常隔离与规则预标注；规则预标注不是人工金标，异常/未映射/高风险项进人工复核队列（本次全量导出 2,068 条候选），关键结论需人工确认。
- **独立评审不自我验证**：数字以数据库执行结果、证据段、规则引擎为准，独立复核模型与主生成分离，分歧/失败/高风险转人工确认（`multi_agent.py` 默认关闭）；**评测集围绕主数据构建**，现有的 118 / 200 题成绩基于合成演示库，不冒充公开真实数据成绩。
- 真实企业环境应只在企业内网运行；公开仓库只放脚本、文档、合成演示小数据与脱敏知识语料。

## 量化评估

> 118 条分层评估的完整实测成绩单、10 处修复清单与面试讲法见 [docs/78-CHATBI-118条分层评估实测成绩单.md](docs/78-CHATBI-118条分层评估实测成绩单.md)；给老师的项目评审材料见 [docs/给老师的项目评审材料.md](docs/给老师的项目评审材料.md)；从打补丁到封版的完整复盘（四轮数据、9 处补丁审计、封版判断标准）见 [docs/阶段复盘-从打补丁到封版.md](docs/阶段复盘-从打补丁到封版.md)。

| 评估 | 结果 |
|---|---|
| 20 条 Golden Set 全链路 | 意图 20/20 · SQL 10/10 · RAG 7/7 · CHAT 3/3（综合 20/20）——对外公布基线，`python eval_set.py --baseline` 复现 |
| 分层评估集（118 条单轮） | 单表 25 / 多表 JOIN 20 / 聚合 15 / RAG 制度 15 / 审批规则 10 / 安全 5 / 变更 8 + 基线 20；锚点全部取自真实库数值或语料原文（`python eval_set.py`，需 MySQL + Ollama） |
| **分层评估集实测（开发集 / 留出集分离）** | 118 条按问题 md5 确定性拆成 **94 开发集 + 24 留出集**（`python eval_set.py --dev` / `--holdout`，划分可复现）。**开发集 87/90 = 96.7%**（意图 89/90 · SQL 60/62 · RAG 15/16 · CHAT 12/12 · 安全 4/4）；**留出集 22/24 = 91.7%**（意图 23/24 · SQL 15/16 · RAG 6/7 · CHAT 1/1）。两集相差 5 个点，即过拟合代价；**留出集三轮均为 22/24 但失败题每轮不同**（8B 小模型方差约 ±2 题），唯一稳定失败为"城际交通坐飞机"（知识库无此语料，属正确拒答）（qwen3:8b + 真实 MySQL） |
| **200 题主评测集（v1，开卷 / 闭卷分离）** | 200 题（基线 20 / 单表 40 / 多表 JOIN 35 / 聚合 25 / 变更 15 / RAG 30 / 审批 20 / 安全 15）按问题 md5 确定性拆成 **开卷开发集 155 题 + 闭卷留出集 45 题**；4B 实测：**开卷 153/155 = 98.7%**（基线 20/20、单表 30/30、JOIN 26/26、聚合 19/19、变更 11/11、RAG 21/23、审批 15/15、安全 11/11）；**闭卷 44/45 = 97.8%**（单表 10/10、JOIN 9/9、聚合 6/6、变更 4/4、RAG 6/7、审批 5/5、安全 4/4；闭卷为字段字典/路由微调前的验收版本，按纪律不回头调参）。报告：`reports/archive/2026-12-23/eval_bench_open_4b_after_routing_report.txt` / `reports/archive/2026-12-23/eval_bench_closed_4b_report.txt` |
| **三模型同题 70 题对比** | 60 开卷分层 + 10 幻觉/拒答：qwen3:4b **70/70**、deepseek-flash **70/70**、qwen3:8b **67/70 = 95.7%**（失败 `join-32` / `rag-04` / `rag-26`）；单轮分不作能力排名；复测定位 8B 三题为采样方差、`changed/reason` 字段字典缺口、报销/差旅路由边界，后两项已做通用修复并复测 3/3。报告：`reports/archive/2026-12-23/eval_models_4b_report.txt` / `reports/archive/2026-12-23/eval_models_deepseek_report.txt` / `reports/archive/2026-12-23/eval_models_8b_report.txt` |
| **RAG 评测规格 v2（测量系统债治理）** | 字面锚点改为要点判分（`must_facts + any_of + forbid + 证据段`）；判分器自检 **134 PASS**；v1 37 道 RAG 题 top-4 检索覆盖诊断 **37/37**（完全不可检索 0）；开卷 23 题 4B：v1 22/23 → v2 23/23；v2.1 10 题 pilot 4B 10/10（95% 置信错误率上限约 26%–31%，只当 pilot）；v2.2 30 题全新留出集 4B **30/30**（95% 置信错误率上限约 12%；一次性验收后封存，不再调参）。报告：`reports/archive/2026-12-23/rag_retrieval_diagnostic_report.txt` / `reports/archive/2026-12-23/bench_v2_open_4b_report.txt` / `reports/archive/2026-12-23/bench_v2_holdout_v2_4b_report.txt` |
| RAG 双版本对比（12 题） | 静态话术版 6/12 → 向量版 12/12（「怎么防止对方虚开发票」原锚点误用「规范」，已按语料原文修正为「合规」） |
| 向量探针（10 题） | 10/10（qwen3:8b 回归全过；原 4b 下「合同变更了钱怎么算？」偶发不稳的薄弱问法已命中） |
| 扩展语料抽查（8 题） | 8/8 全过（`python eval_ext.py`） |
| PDF 语料抽查（6 题） | 6/6 全过（`python eval_pdf.py`） |
| 检索级指标（20 题） | Hit@1 95% · Hit@3 100% · Hit@5 100% · MRR 0.975 · Recall@5 100% |
| 多表 JOIN 评估（5 题） | 5/5（`python eval_join.py`，qwen3:8b 回归全过；4b 下曾因采样波动出现 4/5） |
| 审批规则引擎评估（14 题） | 14/14 = 100%（`python eval_approval.py`，确定性秒出） |
| 安全层评估（13 项） | 13/13 = 100%（`python eval_safety.py`：PII 脱敏/敏感词过滤/SQL 护栏） |
| 多轮追问评估（4 组双轮） | 4/4 = 100%（`python eval_multiturn.py`：槽位继承/指代消解/检索改写；修复追问 sql 漂 chat 后复测通过） |
| 合同审查 Agent 评估（8 例） | 8/8 = 100%（`python eval_agent.py`：多合同聚合/变更规则/未验收先付款/应收未收/付款超审批阈值/低风险尾款与审批链分档/兜底，确定性断言，生成 `reports/archive/2026-12-23/eval_agent_report.txt`） |
| Spark SQL 离线分析（6 项） | 6/6 = 100%（`python eval_spark.py`：8 行合同指标表 / 5 行项目汇总 / 风险标记与 Agent 读取离线层） |
| **可追溯评估层（10 条）** | **10/10 = 100%**（`python eval_trace.py`：口径 / 来源表 / 数据截止 / SQL 四件套齐全；数据类 8 条 + 制度类 2 条） |
| **幻觉 / 拒答压力集（20 条）** | **20/20 = 100%**（`python eval_hallucination.py`：实体不存在 5 / 指标不存在 5 / 超范围时间 4 / 库外语料 6；判分要求澄清、0 行或拒答，答案数字必须能在依据里找到；幻觉/越界作答率 0/20，报告见 `reports/archive/2026-12-23/eval_hallucination_report.txt`） |
| 前端冒烟（17 项） | **17/17**（`python smoke_ui.py`：无头 Edge 真点 5 个示例 + 命中行 + 样本弹层翻页/只看负值行 + 参考依据原文 + Agent 报告卡 + 无 JS 异常/console error/4xx/5xx） |
| pytest 单测 | 498 项（本机实测 497 passed / 1 skipped；1 项跳过需 `CHATBI_TEST_MYSQL=1` 且可访问 MySQL；58 个测试文件；护栏/路由/槽位/混合检索/API/审批/Agent/Spark 回退 + 监控告警 8 / RBAC 11 / 变更场景 7 / 定时调度 5 / 评估暴露问题修复 9 / 语义路由与口径 5 / 指标口径与可追溯 4 / 幻觉防线 6 / 人工确认与别名 5 / 领域 schema 与切片导入 / 数据更新流水线 / RAG 边界与资产指纹 / Qdrant 后端与知识库更新工作流 / 独立答题评测 / 公开 ADS 湖仓与问答映射 / 多 Agent 监督闭环 / RAG 新知识块 / 评测版本绑定 / P0 并发与 RBAC AST 回归） |
| 知识库换库与持续更新 | FAISS → Qdrant 本地持久化迁移 **118/118** 块（向量复用 118、embedded=0、离线逐条核对一致）；`scripts/compare_vector_backends.py` 20 题 top-5 顺序一致 20/20、Hit@3 均 20/20（纯检索延迟 FAISS 0.268ms / Qdrant 1.072ms，本地小规模）；`update_kb.py` 生产 dry-run `mode=noop`；RAG 入库边界检查 118 块 PASS（财务制度 33 / 项目云手册 85）；`check_knowledge_assets.py` 指纹校验通过；公开数据批次 diff/版本联动与切片对账有单测覆盖 |
| **公开固定评测集 v1 · 独立答题评测（51 题）** | **qwen3:4b 独立作答 49/51 = 96.1%**（solver_errors=0、parse_failures=0；来源：SEC FSDS 10/10、companyfacts 10/10、submissions 10/10、USAspending Contracts 10/11、Assistance 9/10；题型：lookup 34/34、filter 11/11、compare 1/1、aggregate 3/5=60%；陷阱薄弱项：aggregate 60%、zero/zero_negative_obligation 71.4%、negative 75%、currency 85.7%）。**盲评模型 qwen3:8b（solver≠reviewer）**：pass/fail/uncertain = 43/6/2，canary 2/2；判分 vs 盲评：同过 43 / 判对盲评非 pass 6（其中 4 条为盲评按 rubric 严格要求去尾零格式、判分按数值等价接受；2 条盲评因证据未含字段原文记 uncertain）/ 判错盲评非 pass 2 / 判错盲评 pass 0。solver 输入仅 question+source_records，不泄露 truth/rubric/evidence；结果标签 `independent_answer_eval_not_human_gold`（非人工金标）；dry-run/fake 仅链路演练。报告：`eval_reports/public/independent_answer_eval_v1.md` |
| **公开数据湖仓与 ADS 问答映射（15）** | ODS 3.54 亿行 → Spark/Parquet DWD（合同全量 3,671,500 行，剔除作废 27,296 行后 3,644,204 行；SEC 8-ZIP 抽样 661,937 行；5 源 clean 抽样 81,163 条）→ DWS 5 表 → MySQL ADS 5 表：`pub_contract_agency_year_tb` 951 / `pub_contract_naics_year_tb` 10,000（DWS 12,451 按金额取前万） / `pub_contract_state_year_tb` 1,689 / `pub_fsds_tag_year_tb` 10,000（DWS 58,338 截断抽样） / `pub_assistance_agency_year_tb` 122；DWS↔ADS 与 MySQL 对账差异 0；`check_public_ads.py --with-db` PASS；真实 Ollama 问答 3 题（机构年度 TopN=DoD 193,428,602,003.20 USD / 交易数 117,890 / NAICS 336411=31,389,150,274.96 USD）带来源/scope/batch 可追溯 |
| **多 Agent 监督闭环（06）** | 规划 Reviewer=`openai/deepseek-flash`（DeepSeek Flash 1214），执行复核=`ollama/qwen3:8b`+`qwen3:4b`；规划→执行复核→最终审查→分歧/失败/高风险进人工确认，最多回炉轮次可配（默认 2）；SQL 传 DB 执行行证据、RAG 传证据段、Agent/规则传报告与确定性结果；live 冒烟：SQL 付款合计 800000.00 首轮 pass（48.1s，requires_human=True）、合同审查 Agent pass（57.4s）、审批规则 pass（46.3s），报告见 `eval_reports/multi_agent/` |
| **RAG 新知识块与评测版本绑定（10/11/12）** | `build_knowledge_blocks.py` 生成 13 个新知识块（指标别名 6 + 质量报告 1 + 公开 ADS 字典 6），合并语料 131 块，policy PASS；**已 apply 到生产 Qdrant：118→131 块（added=13 embedded=13，检索探针 PASS，更新前备份 `20261222_114913_qdrant` 可回滚；生产 dry-run 现为 noop 131）**；修复备份复制 Qdrant `qdrant_data/.lock` 导致 Windows 失败；静态基线语料 `rag_corpus.CORPUS` 仍为 118（`check_docs` 口径）；公开 ADS 评测集 8 题覆盖 5 表、真值 MySQL 复算；`check_eval_versions.py` 5 项绑定通过；`plan_eval_expansion.py` 仅输出受影响题清单与扩题草案（不自动改固定集、不调 LLM 编真值） |
| 并发压测 | 5 用户 × 2 轮仿真：10/10 成功、锚点 8/8、总墙钟 ~358s；**20 用户同时提问（SQL/审批/Agent/RAG/闲聊 各 4 人，共 1327 次请求）：修复前 13 受理 + 7 个 503、中位 111.3s、最慢 162.2s；首轮修复后 20/20 受理并完成、中位 113.8s、最慢 214.5s；最终加固（队列 30 + 审批快路径 + Agent 默认确定性 + LLM 超时 + 安全头 + 503 自动重试 + ETA）后 20/20 受理并完成、0 错/0 超时、中位 100.8s、最慢 159.3s，健康检查全程 ok**；同会话 429 / 队列满 503 均验证 |

## 项目结构

```
chatbi/
├── graph.py                  # LangGraph 主图：路由/澄清/审批规则/NL2SQL 护栏/混合检索 RAG/记忆
├── metrics.py                # 指标口径字典：20 个核心指标（定义/公式/来源表/负责方）+ 可追溯四件套生成
├── approval_rules.py         # 审批流规则引擎（确定性规则：支出类型/金额/单据 → 审批链）
├── contract_agent.py         # 合同审查 Agent：工具层 + 三阶段审批流推导 + 11 条规则体检 + 制度取证 + 报告与 trace（读 Spark 离线结果）
├── spark_analytics.py        # Spark SQL 离线分析：合同指标/风险标记宽表 + 项目汇总（纯 Spark SQL，不在在线链路）
├── settings.py               # 统一配置入口（.env，零配置可跑）
├── server.py                 # FastAPI 网关：中间件/健康检查/指标/任务队列/轮询
├── state_store.py            # SQLite 持久层：jobs / audit / feedback
├── load_data.py              # 建库 + 灌数（基础 3 表 + 合同台账主子表 6 张）
├── generate_synthetic_data.py# 合成数据生成器（固定 seed）
├── generate_ledger_synthetic.py # 合同台账主子表合成数据生成器（脱敏虚构）
├── rag_corpus.py             # 22 段制度语料 + 合并扩展语料（ext + pdf）+ domain_of
├── rag_corpus_ext.py         # 15 段脱敏行业扩展语料
├── rag_corpus_pdf.py         # 81 段项目云手册 PDF 抽取摘要
├── reranker.py               # 检索第二阶段：轻量重排（词面覆盖/实体命中/MMR，可换 cross-encoder）
├── security.py               # PII 脱敏 + 输出安全过滤 + RBAC（角色表权限 / 部门行级过滤）
├── alerting.py               # 告警规则（纯函数）：队列深度 / 慢请求 / 失败率三条阈值
├── scheduler.py              # 零依赖定时器（threading.Thread + Event.wait），默认关闭
├── build_index.py            # bge-m3 向量化 + 索引构建（--backend qdrant|faiss）+ index_meta.json 清单
├── vector_store.py           # 向量库适配层：Qdrant 本地持久化 / FAISS 加载与后端选择（auto 优先 Qdrant）
├── qdrant_index.py           # Qdrant 全量/增量构建、FAISS→Qdrant 向量迁移与离线核对
├── rag_policy.py             # RAG 入库边界：来源白名单/块长/top-k 预算/语料快照变更→评测题
├── finance_rules.py          # 财务数据清洗/标注/口径统一规则源
├── multi_agent.py            # 多 Agent 监督闭环：规划(DeepSeek Flash 1214)→执行复核(qwen3:8b+4b)→最终审查→人工确认（默认关闭，环境变量开启）
├── preflight.py              # 上线前自检：MySQL 9 表 / Ollama 模型 / FAISS 语料指纹 / Spark 结果表 / 服务健康
├── eval_set.py               # 评估集：20 条基线 + 分层扩层至 118 条单轮题 + 多轮题库 10 组
├── eval_hallucination.py     # 幻觉 / 拒答压力集（20 条：实体/指标不存在、超范围时间、库外语料）
├── smoke_ui.py               # 前端冒烟（17 项，无头 Edge 真点主流程）
├── start-chatbi.ps1 / start-tunnel.ps1  # 一键启动（幂等 + 健康自检，-Open 免口令 / -Lan 局域网）与临时隧道脚本
├── eval_trace.py             # 可追溯评估层（10 条：口径/来源表/数据截止/SQL）
├── eval_rag_v2.py            # 12 题 RAG 双版本对比
├── probe_rag_v2.py           # 向量主路径探针
├── eval_ext.py               # 扩展知识域抽查
├── eval_pdf.py               # PDF 语料抽查（6 题，项目云手册）
├── eval_join.py              # 多表 JOIN NL2SQL 评估（5 题）
├── eval_retrieval.py         # 检索级指标评估（Hit@K/MRR/Recall@K）
├── eval_approval.py          # 审批规则引擎评估（14 题，确定性）
├── eval_safety.py            # 安全层评估（PII 脱敏/敏感词过滤/SQL 护栏）
├── eval_multiturn.py         # 多轮追问评估（槽位继承/指代消解/检索改写）
├── eval_agent.py             # 合同审查 Agent 评估（8 例确定性断言，输出 reports/eval_agent_report.txt）
├── eval_spark.py             # Spark SQL 离线分析结果 + Agent 集成验证（6 项）
├── eval_bench.py             # 200 题主评测集（开卷 155 / 闭卷 45，判分器 + 题条，独立跑）
├── verify_bench.py           # 评测集自检（不调 LLM，需 MySQL：锚点/选表/护栏/审批/语料可复现）
├── eval_harness.py           # 一键回归（pytest + 15 个评估/自检步骤，共 16 步）→ reports/eval_summary.txt
├── check_docs.py             # 文档数字自检（AST/import 实测代码数字比对 README / 评审材料）
├── demo.py                   # 三场景演示 → demo_out.txt
├── static/index.html         # 极光玻璃拟态前端（多 Agent 监督结果卡/可追溯卡/Agent 报告卡；备份：index_aurora / index_magazine / index_classic.html）
├── static/review.html        # 人工确认审核台（待确认/已批准/已驳回队列 + 多 Agent 复核详情 + 审计日志）
├── tests/                    # pytest 单测 498 项（58 个文件：护栏/路由/槽位/检索/API/审批/Agent/Spark 回退/告警/RBAC/变更/调度/口径/幻觉防线/多 Agent 监督/人工确认/别名/领域 schema/数据更新/RAG 边界/Qdrant/更新工作流/独立答题评测/公开 ADS 湖仓/问答接入/评测版本绑定/季度槽位归一化/P0 并发与 RBAC 回归）
├── scripts/                  # 数据/知识治理脚本（build_public_warehouse.py、import_public_ads.py、check_public_ads.py、build_public_ads_eval.py、check_eval_versions.py、plan_eval_expansion.py、build_knowledge_blocks.py、update_kb.py、migrate_faiss_to_qdrant.py、update_data_pipeline.py、check_rag_ingest.py、check_knowledge_assets.py、run_public_answer_eval.py、schema_v2_additive.sql 等）
├── knowledge_assets/         # 知识资产清单与指纹（asset_manifest.json、public_ads/ ADS manifest/字典/评测集、rag_blocks/ 新知识块快照、别名表、SQL 切片清单）
├── eval_reports/             # 评测报告与证据（公开评测集、schema/RAG/独立答题评测）
├── reports/                  # 评估报告归档（reports/archive/2026-12-23/ 历史报告与日志）与脚本默认输出目录（运行期产物不入库）
├── synthetic/                # 合成数据 CSV
├── rag_index/                # FAISS 索引（基线，含 manifest/历史清单）
├── data/                     # 运行时 SQLite 状态库（不入库）
├── Dockerfile / docker-compose.yml
├── .github/workflows/ci.yml  # GitHub Actions：pytest + 确定性评估（eval_approval/eval_safety）+ check_docs
└── requirements.txt / requirements-dev.txt / .env.example / LICENSE
```

## License

MIT © 2026 李世舟

