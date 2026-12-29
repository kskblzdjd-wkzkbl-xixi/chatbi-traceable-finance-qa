# CHATBI · 可追溯的财务问答与合同审查系统

![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-2.0-009688?logo=fastapi&logoColor=white)
![LangGraph](https://img.shields.io/badge/LangGraph-StateGraph-1C3C3C)
![MySQL](https://img.shields.io/badge/MySQL-8%2B-4479A1?logo=mysql&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)
![Version](https://img.shields.io/badge/version-3.5-blue)
![Tests](https://img.shields.io/badge/pytest-556%20tests-0A7D32)
![License](https://img.shields.io/badge/License-MIT-blue)

> 用自然语言查询合同台账、付款进度与财务指标，也支持制度问答、审批规则推导和合同审查。**模型只负责生成 SQL，数字来自数据库；每个数字答案都带「口径 / 来源表 / 数据截止 / 执行 SQL」四件套。**

**技术栈**：FastAPI · LangGraph · LangChain · MySQL · Ollama / vLLM · Qdrant / FAISS · sqlglot · PySpark · Docker · Prometheus / Grafana

**当前版本**：v3.5（2026-12-30 封盘）；历史版本见 [CHANGELOG.md](CHANGELOG.md)。

**一句话定位**：这不是一个“会聊天的 Demo”，而是一个**可追溯、可复核、可部署**的财务问答系统；模型的不确定性被关进护栏，失败可降级，复核可转人工，评测结果与边界公开。

---

## 目录

- [项目速览（先看数字）](#项目速览先看数字)
- [项目背景](#项目背景)
- [工程能力地图](#工程能力地图)
- [核心亮点](#核心亮点)
- [技术栈](#技术栈)
- [系统架构](#系统架构)
- [请求全链路](#请求全链路)
- [核心能力详解](#核心能力详解)
- [工程化与上线加固](#工程化与上线加固)
- [评测与验证](#评测与验证)
- [数据与知识库](#数据与知识库)
- [API 概览](#api-概览)
- [快速开始](#快速开始)
- [部署与运维](#部署与运维)
- [项目结构](#项目结构)
- [关键设计取舍](#关键设计取舍)
- [已知边界与上线前待办](#已知边界与上线前待办)
- [文档导航](#文档导航)
- [License](#license)

---

## 项目速览（先看数字）

| 维度 | 最终结果 |
|---|---|
| **200 题主评测集** | qwen3:8b 开卷 155 题两轮 **95.5% / 97.4%**；新闭卷 45 题 **43/45 = 95.6%** |
| **118 题分层回归集** | 留出集 **22/24 = 91.7%**（v3.5 多 Agent 支线复核同值：Base 22/24、审核 flag 2、R1 采纳 1、无净提升）；开发集历史记录 **87/90 = 96.7%**（旧 90 题口径，当前 md5 拆 94 开发 + 24 留出，开发侧未重跑）；整集三轮历史均值 95.9% |
| **116 专项独立留出集** | 199 道有效题：Base **83.9%**；审核召回 **80.65%**；误报 **7.19%**；R1 最终 **88.94%（+5.0pp）** |
| **跨库最小竖切片** | 全新零售库 3 表、20 题零 few-shot：**20/20 = 100%**（首次 19/20） |
| **专项评测** | 审批 14/14 · 安全 13/13 · 多轮 4/4 · 合同审查 Agent 8/8 · 可追溯 10/10 · 幻觉压力 20/20 · Spark 6/6 |
| **检索级指标** | 20 题：Hit@1 95% · Hit@3 100% · Hit@5 100% · MRR 0.975 |
| **并发与稳定性** | 本地单 Agent 20 并发 20/20；云上双 vLLM 20 并发 20/20（4 worker P50 60.5s / P95 102.6s）；40 并发 34 接受 + 6×503；60 分钟浸泡 116/116 |
| **工程底座** | 556 项 pytest 单测（68 个测试文件）；20 个 `eval_*.py` 评估脚本；GitHub Actions CI |
| **如实公开的边界** | faithfulness v3.5 已过门禁但样本级 8/10=80% 擦线（2 条拒答无 claim 不计入判定）；116 选择性门漏错 16.13% > 5%，自动重跑未上线 |

> 评测口径：合成演示库 `finance_chatbi` + qwen3:8b + 真实 MySQL。**主评测集证明同库稳定复现，不等同于跨库泛化能力**；失败题与边界公开，不删题、不改锚点迎合输出。

---

## 项目背景

个人项目：从需求调研、数据建模、核心链路实现、评测体系到部署与上线前加固完整落地。目标不是做一个“会聊天的 Demo”，而是解决财务场景中三个真实问题：

| 问题 | 系统做法 |
|---|---|
| 数从哪来、敢不敢用 | 每个数字答案附「口径 / 来源表 / 数据截止 / 执行 SQL」四件套 |
| 模型会不会编数 | 模型只生成 SQL，数字由 MySQL 执行结果返回；RAG 答案做数字落地校验 |
| 制度与审批规则散落 | 制度问题走混合检索 RAG 并附来源；审批链走确定性规则引擎；合同审查走有界工具链 |

项目来自 100 条公开场景 + 25 篇访谈提炼的财务痛点调研，最终把定位从“查得快”调整为“**可追溯、可复核、可部署的财务问答系统**”：验收标准从“答对”变成“能被追问下去”。调研过程、痛点簇与“不做什么”见 [docs/需求与设计依据.md](docs/需求与设计依据.md)。

> 当前定位：**本地闭环验收 + 云上 vLLM 双模型验证版**，不是生产多租户上线版本。已实现的工程能力、真实评测结果与未完成边界都在本文如实列出，不夸大、不伪造分数。

---

## 工程能力地图

> 这一节回答一个问题：**除了“能跑”，这个项目体现了哪些工程能力？**

| 工程能力 | 具体实现 | 可验证证据 |
|---|---|---|
| **复杂工作流编排** | LangGraph 状态机：意图路由、SQL 校验重试回路、RAG 分支、澄清、审批短路、Checkpointer 持久化 | 200 题主评测 95.5% / 97.4%；118 留出 22/24 = 91.7%（多 Agent 支线复核同值） |
| **AI 应用落地与评测** | 多 Agent 旁路复核（Planner → Executors → 确定性检查 → Supervisor）；只审核不自答、不改原答案；R1 带反馈重跑 | 116 专项：审核召回 80.65%、误报 7.19%、R1 最终 88.94%（+5.0pp） |
| **SQL 安全与确定性护栏** | 单遍词法扫描 + sqlglot AST 白名单 + 聚合/季度语义 + LIMIT 50 / 5s 试跑 + 失败回填重试 ≤3；校验器异常 fail-closed | 安全层 13/13；幻觉压力 20/20；SQL 护栏单测与 AST 用例 |
| **检索增强生成（RAG）** | bge-m3 向量 + BM25 → RRF → 领域加权 → 轻量重排 → top-4；数字落地校验；无依据拒答 | 检索 Hit@3 100%、MRR 0.975；幻觉压力 20/20；faithfulness 0.9259（25/27）/ 8/10 通过门禁 |
| **高并发与可靠性** | FastAPI job 队列 + 轮询；MySQL 租约 + 心跳 + Fencing Token；同会话防重 / 队列上限 503 / TTL；Ollama 调用池 | 20 并发 20/20；40 并发 34 接受 + 6×503；60 分钟浸泡 116/116 |
| **数据治理与可追溯** | 20 个指标口径字典、四件套、语料策略 `rag_policy`、知识库更新 dry-run/回滚、索引原子写与写锁 | 可追溯 10/10；语料 118 段；增量更新 + 探针 + 回滚 |
| **安全与合规** | RBAC 表级/部门行级过滤、PII 脱敏、多租户/IDOR 资源归属、多 Agent 数据出网硬门禁、容器非 root/只读/降权 | 安全 13/13；容器与出网门禁单测；preflight 自检 |
| **可观测与运维** | Prometheus 指标、结构化 JSON 日志 + request_id、审计留痕、告警规则、备份恢复、最小权限数据库账号 | `/metrics`、`/api/metrics`、`/api/health`；备份恢复脚本；上线检查清单 |
| **工程化与发布门禁** | pytest 556 项、20 个评估脚本、`check_docs` 文档数字自检、`verify_bench` 锚点校验、GitHub Actions CI、干净环境复现脚本 | `repro_check.py`、CI 配置、评测报告与失败题公开 |
| **诚实边界管理** | 选择性门漏错 16.13% 未达 5% → 自动重跑保持关闭；faithfulness v3.5 0.9259 / 8/10 擦线过门禁并公开原始口径；不删题、不改锚点 | README、`docs/上线前待办.md`、`docs/116-多Agent复核专项评测.md` |

---

## 核心亮点

- **可追溯四件套**：`metrics.py` 维护 20 个核心指标的口径字典；数字答案附带口径、来源表、数据截止与执行 SQL；`eval_trace.py` 单独评估可追溯性（10/10）。
- **NL2SQL 五层护栏**：单遍词法扫描 → `sqlglot` AST 只读校验 → 表/列白名单 → 聚合/季度语义校验 → 强制 LIMIT 与 5000ms 超时 → 失败回填重试 ≤3 次；校验器异常 fail-closed。
- **混合检索 RAG**：bge-m3 向量（Qdrant 本地持久化，可回退 FAISS）+ BM25 → RRF → 领域加权 → 轻量重排 → top-4；答案附参考来源与命中原文；数字必须能在证据段落地，否则退回原文摘录或拒答。
- **审批规则引擎**：审批链由 `approval_rules.py` 确定性推导，不调用 LLM；支持支出类型、金额阈值、单据类型与单位分档；专项评测 14/14。
- **合同审查 Agent**：`contract_agent.py` 完成定位合同 → 主子表取数 → 三阶段审批流推导 → 11 条确定性规则体检 → 制度取证 → 结构化报告与 trace；专项评测 8/8。
- **多 Agent 旁路复核**：可选 Planner（DeepSeek Flash）→ 本地 8B/4B 并发 Executors → 确定性检查 → Supervisor（DeepSeek Flash）终审 → 人工确认；复核只校验、不篡改原回答；分歧/失败/高风险进入 `review_queue`，由 `/review.html` 人工确认。116 专项：审核召回 **80.65%**、误报 **7.19%**、R1 最终 **88.94%（+5.0pp）**。
- **多轮对话**：LangGraph Checkpointer 持久化（SQLite / MySQL）+ 槽位继承 + 指代消解 + 检索改写；多轮专项 4/4。
- **并发与任务队列**：提交 job + 轮询；SQLite 单机或 MySQL 队列 + 多 worker；租约、心跳、Fencing Token、同会话防重、队列上限与 TTL。
- **评测不自证**：200 题主评测集、118 题回归集、seen/unseen 分栏、零 few-shot 对照、同库新问法 20 题、跨库最小竖切片 20 题、20 个 `eval_*.py` 评估脚本、固定锚点与失败题公开。
- **上线前加固**：多租户 / IDOR 资源归属、多 Agent 数据出网硬门禁、容器非 root / 只读 / 降权、索引原子写 / 写锁 / 受限反序列化、SQL 缓存 LRU、同构表换表需人工确认、faithfulness 发布门禁公开。
- **工程底座**：FastAPI 13 个 API、SQLite/MySQL 状态后端、RBAC 部门级行过滤、PII 脱敏、Prometheus 指标与告警、备份恢复、Docker Compose、Nginx 模板、GitHub Actions、556 项 pytest 单测。

---

## 技术栈

| 层 | 选型 | 说明 |
|---|---|---|
| 接口 | FastAPI、静态 HTML/JS 前端 | 两段式「提交 job + 轮询结果」；人工确认台 `/review.html` |
| 编排 | LangGraph 状态机、LangChain 能力层、裸 Python 规则层 | 三层职责边界：LangGraph 管控制流、LangChain 管能力层、裸 Python 管规则层 |
| 模型 | Ollama（qwen3:8b / qwen3:4b / bge-m3）或 vLLM OpenAI 兼容端点；可选 DeepSeek API | 本地闭环与并发放大可切换，只替换 LLM 客户端层 |
| 数据 | MySQL 8+ 业务库、SQLite / MySQL 状态与检查点 | 合成演示库 + 公开 ADS 小表；状态表与业务表分离 |
| 检索 | Qdrant 本地持久化（默认）/ FAISS 回退、BM25、RRF、轻量重排 | 语料 118 段；支持增量更新、探针与回滚 |
| SQL 护栏 | sqlglot AST、单遍词法扫描 | 表/列白名单、CTE/子查询作用域、危险函数拦截 |
| 离线 | PySpark 3.5 | 合同指标宽表与项目汇总；公开数据湖仓分层 |
| 工程 | pytest、GitHub Actions、Docker Compose、Nginx、Prometheus / Grafana / Loki | 最小权限容器、可观测性、备份恢复与发布门禁 |

---

## 系统架构

交互式全景图：[docs/architecture-map.html](docs/architecture-map.html)（离线单文件，浏览器直接打开）。

```text
浏览器 static/index.html（轮询 + 排队位次 + SQL/报告卡 + 多 Agent 复核卡 + 审核台）
        │ POST /api/chat → job_id；POST /api/agent/review → job_id；GET /api/job/{id}
FastAPI server.py（中间件 / 健康检查 / 指标 / 任务队列 / 多 worker / 限流 / 资源归属）
        │ 状态持久化 state_store.py（SQLite / MySQL：jobs / audit / feedback / review_queue / resource_owners）
        │ MySQL 模式：租约、心跳、Fencing Token、多 worker 线程池、共享检查点
        │
        ├── chat  → LangGraph graph.py（classify 路由）
        │     ├─ rule    审批规则引擎（确定性，不调 LLM）
        │     ├─ clarify 泛问澄清 / 实体或指标不存在 → 明确说明
        │     ├─ rag     Qdrant/FAISS + BM25 → RRF → 重排 → LLM + 参考来源 + 数字落地
        │     ├─ gen_sql → validate（词法 + AST + 白名单 + 语义）↔ 重试 ≤3 → run_sql → 四件套
        │     └─ chat    闲聊
        │
        ├── agent → contract_agent.run_review（有界工具链）
        │     定位合同 → 主子表取数 → 审批流推导 → 11 条规则体检 → 制度取证 → 报告 + trace
        │
        └── 可选多 Agent 旁路复核（multi_agent.py，默认关闭）
              Planner（DeepSeek Flash）→ Executors（本地 8B + 4B 并发）+ 确定性检查
              → Supervisor（DeepSeek Flash）终审 → pass / flag / uncertain
              → 分歧/失败/高风险 → 人工确认队列 / 可选 R1 带反馈重跑

离线：spark_analytics.py（PySpark）读 MySQL 台账表 → spark_contract_metrics / spark_project_summary
外部依赖：MySQL ｜ Ollama（qwen3:8b / qwen3:4b / bge-m3）｜ DeepSeek API（可选）
可选：vLLM 双端点 ｜ Qdrant 本地持久化 / FAISS 回退 ｜ Spark 离线分析
```

状态机 `FinanceState`（18 个字段）：`question / intent / sql / validation / retry_count / answer / source / slots / history / sources / entity_missing / metric_missing / sql_rows / sql_columns / sql_row_count / role / dept / review_feedback`。

---

## 请求全链路

1. **提交任务**：`POST /api/chat` 或 `POST /api/agent/review` 校验请求体（2000 字上限、同会话防重、队列上限），写入 `jobs` 并返回 `job_id`；认证开启时写入 `resource_owners` 归属。
2. **排队执行**：worker 领取任务（SQLite 单机或 MySQL 租约 + 心跳），调用主链路或合同审查 Agent；长请求不阻塞网关。
3. **意图路由**：`classify` 做九道确定性闸门 + LLM 兜底分类，分流到 `rule / clarify / rag / sql / chat / blocked`；写操作、数据库元数据、库外实体或指标前置拦截/澄清。
4. **SQL 支路**：`schema_index` 缩小候选表 → `gen_sql` 生成只读 SQL → `validate_sql` 五层护栏并真实执行校验 → `run_sql` 复用校验结果或执行 → 输出数字与四件套。
5. **RAG 支路**：检索改写 → 向量 + BM25 → RRF → 领域加权 → 轻量重排 → top-4 → LLM 按证据作答 → 数字落地校验 → 参考来源。
6. **合同审查支路**：定位合同 → 主子表取数 → 三阶段审批流推导 → 11 条确定性规则 → 制度取证 → 结构化报告与 trace。
7. **可选复核**：多 Agent 旁路只校验不重写；Planner → Executors + 确定性检查 → Supervisor 终审；分歧/失败/高风险进入人工确认队列。
8. **结果落库与返回**：`/api/job/{id}` 轮询取结果；结果持久化、TTL 过期返回 404；反馈、审计、指标与告警同步记录。

---

## 核心能力详解

### 1. 可追溯四件套与口径字典

- `metrics.py` 维护 **20 个核心指标**的结构化口径字典，关键词最长优先匹配。
- 每个数字答案附带「口径 / 来源表 / 数据截止 / 执行 SQL」四件套；前端渲染「可追溯信息」卡片。
- `eval_trace.py` 独立评估可追溯性（10 条，10/10），与正确率分开报。

### 2. NL2SQL 安全护栏

| 层 | 做什么 | 代码位置 |
|---|---|---|
| ① 词法检查 | 单遍词法扫描，剥离字符串字面量/反引号/注释；拦截写操作关键字 | `graph.py` `find_block_keyword` |
| ② AST 校验 | `sqlglot` 解析 MySQL 方言：只读、单语句、表/列白名单、系统库拒绝、CTE/子查询作用域、危险函数 | `graph.py` `check_sql_whitelist` |
| ③ 语义校验 | 汇总类问题必须 SUM/COUNT；季度槽位与 `source_month` 过滤一致；选表必须落在候选表子集内 | `graph.py` `validate_sql` |
| ④ 执行保护 | 强制 LIMIT 50、`max_execution_time=5000`、只读账号、SQL 结果缓存 | `graph.py` `validate_sql` / `run_sql` |
| ⑤ 失败回填 | 校验失败把错误信息回填给模型重试，最多 3 次；仍失败明确报错 | `graph.py` `route_validate` |

**空结果兜底**：
- 0 行 / 全 NULL 时，先对实体名称列做 AST 级 `LIKE` 放宽（不改枚举列口径）。
- 仅当问题明确问「已付/付款」时，才允许同构表重查（`payment_tb ↔ contract_main_tb` 的 `paid_amount`），并在结果中标记 `同构表回退·口径需确认` 与 `fallback.requires_confirmation=True`；泛金额问题不自动换表。
- 所有回退改写后的 SQL 重新经过危险词与白名单校验。

### 3. 混合检索 RAG 与幻觉防线

- 语料：**118 段**（财务口径与业务规则 22 段 + 脱敏行业扩展 15 段 + 项目云手册摘要 81 段）。
- 向量：bge-m3（1024 维），Qdrant 本地持久化默认，FAISS 回退。
- 检索：向量 + BM25 字符 bigram → RRF（k=60）→ 领域加权（1.0 / 0.6）→ 轻量重排（词面覆盖 + 实体数字 + MMR）→ top-4、2400 字预算。
- 回答防线：Prompt 要求严格基于证据；无命中拒答；数字必须能在命中语料原文找到，否则退回原文摘录；输出参考来源与命中原文。
- `rag_policy.py` 单一规则源：来源白名单、单块长度 10–600、原始明细特征拒绝、上下文预算、语料快照 diff → 受影响评测题；已接入 `build_index.py` 与 `preflight.py`。

### 4. 审批规则引擎

- `approval_rules.py` 按支出类型、金额阈值、单据类型与单位分档确定性推导审批链，不调用 LLM。
- 审批类问题在 `classify` 短路，响应毫秒级；专项评测 14/14（含 3 条非审批不误入）。

### 5. 合同审查 Agent

- 有界工具链（固定 SOP，不让小模型自由 ReAct）：定位合同 → 主子表取数 → 三阶段审批流推导（签约 / 变更后 / 单笔付款）→ 规则体检（11 条确定性规则）→ 制度取证 → 结构化报告与 trace。
- 覆盖 6 张合同台账主子表；专项评测 8/8。

### 6. 多 Agent 旁路复核与人工确认

- **角色分工**：Planner（默认 `openai/deepseek-flash`）决定复核重点 → Executors（默认 `ollama/qwen3:8b` + `ollama/qwen3:4b` 并发，也可用 vLLM 双端点）交叉复核 → 确定性检查 → Supervisor（`openai/deepseek-flash`）终审，只输出 `pass / flag / uncertain`。
- **只校验不重写**：主回答仍由原链路生成；多轮复审仅重新规划检查步骤并复审同一结果，不重新检索/生成/执行 SQL。
- **确定性检查**：回答非空、来源标签、SQL 已生成且来源为 SQL 查询、**回答数字必须能在 `db_rows` 中找到（归一化比对）**、RAG 证据与参考来源、规则/Agent 确定性输出；0 行结果强制 `flag`；澄清路径不按 SQL 缺失判失败。
- **证据注入**：问题、答案、SQL、`db_rows`、RAG 来源、动态 schema/指标字典口径、列画像（空值率/distinct/样例）、确定性风险信号（0 行、retry、fallback、截断等）、前两轮历史。
- **可靠性**：熔断状态机（closed → open → half-open 单探测）、模型调用超时、整轮复核墙钟超时、异常隔离。
- **数据边界**：`CHATBI_MULTI_AGENT=1` 时外部模型端点必须是本机或内网；公网端点直接拒绝执行（`verdict=refused`、进入人工确认），不发送 `db_rows` / SQL。
- **人工确认**：分歧、失败或高风险结果写入 `review_queue`，由 `/review.html` 审核；RBAC 开启时仅 `admin` / `finance` 可决定。
- **116 专项最终结果**：200 题独立留出集、199 有效；Base 83.9%；审核 pass 161 / flag 38；召回 80.65%（25/31）、误报 7.19%（12/167）、Precision 67.57%、F1 73.53%；R1 采纳 15、修复 10/25=40%、改坏 0/12=0%，最终 88.94%（+5.0pp）；选择性门漏错 16.13% 未达 5%，`MULTI_AGENT_RERUN` 保持关闭。详见 [docs/116-多Agent复核专项评测.md](docs/116-多Agent复核专项评测.md)。

### 7. 多轮记忆、澄清与幻觉防线

- LangGraph Checkpointer 持久化（SQLite / MySQL）；槽位继承 + 指代消解（如「那施工类的呢？」）+ 检索改写。
- 实体校验 / 指标校验：库外公司、项目、指标明确澄清，不静默忽略、不硬套相近列。
- 写操作与数据库元数据/账号密码查询前置拦截。

### 8. 安全与权限

- **RBAC**：`security.py` 三角色（admin / finance / auditor）表级白名单 + 部门行级条件；在 SQL AST 上收窄，多表 JOIN 用 AND、子查询逐层覆盖；`/api/table_sample`、`/api/query_rows` 同样接入；未知角色或解析失败 fail-closed。
- **PII 脱敏与输出过滤**：输出与日志处脱敏；安全响应头（nosniff / DENY / no-referrer / CSP 模板）。
- **访问控制**：可选 `CHATBI_ACCESS_TOKEN`；`CHATBI_AUTH_ENABLED=1` 时支持签名令牌/反代头身份，反代模板剥离客户端自带的 `X-Auth-*` 头。

---

## 工程化与上线加固

### 任务队列、并发与状态后端

- 两段式接口：`POST /api/chat` 返回 `job_id`，`GET /api/job/{id}` 轮询结果；结果持久化，`JOB_TTL` 过期返回 404。
- SQLite 单机模式（`CHATBI_WORKERS=1`）开箱即用；MySQL 模式支持多 worker、租约、心跳、Fencing Token、崩溃回收与共享检查点。
- 同会话防重（429）、队列上限（503）、空问校验（400）、限流与模型并发池。

### 多租户与资源归属（P0-1）

- 身份包含 `tenant`（反代头 `X-Auth-Tenant` 或签名令牌 `tenant`，默认 `default`）、`user`、`role`、`dept`。
- `resource_owners(resource_type, resource_id, tenant_id, user_id)` 记录 job 与人工确认归属（SQLite + MySQL）。
- `/api/job/{id}`、`/api/feedback`、`/api/review*` 按 `tenant + user` 校验，跨用户返回 404（不泄露存在性）；`admin` 跨租户访问记审计日志。
- 认证开启时会话键与 LangGraph `thread_id` 使用 `tenant:user:session_id`，防止猜到 `session_id` 跨用户续写/读取历史。

### 多 Agent 数据出网硬门禁（P0-2）

- `settings.multi_agent_egress_allowed()` 校验端点是否本机/内网（支持 localhost、回环、私有网段、链路本地地址；域名解析后全部内网才放行）。
- `server.py` 在多 Agent 复核入口检查 Planner / Executors / Supervisor 端点，任一指向公网即拒绝执行；`preflight.py` 自检报 FAIL。

### 容器最小权限与部署守卫（P1-1）

- `Dockerfile`：非 root 用户 `10001:10001` 运行，仅 `/app/data` 可写，`HOME=/tmp`。
- `docker-compose.yml` / `docker-compose.prod.yml` 的 `app`：`read_only: true`、`tmpfs: /tmp`、`cap_drop: ALL`、`no-new-privileges:true`。
- 日志采集：`deploy/logging.compose.yml` 不直挂 `docker.sock`，Promtail 只读挂载 `/var/lib/docker/containers` 静态采集（无法按 compose 项目自动过滤，需宿主目录隔离）。
- 备份恢复：`scripts/backup_restore.py` 拒绝系统库/同名源库（除非显式 `--allow-same-db`）、目标已存在需 `--overwrite`/`--recreate`、SQLite 生产路径保护、sha256 与行数/内容摘要校验。
- 数据库最小权限：`scripts/db_least_privilege.py` 创建 `chatbi_app`（业务表/视图只读 + 状态表 DML + 启动兼容 CREATE）并验证越权拒绝；`scripts/auto_backup.py` 定时备份与保留清理。
- Nginx：审核台 Basic Auth fail-closed、`/metrics` 仅内网、剥离 `X-Auth-*`；TLS/HSTS 为按注释启用的模板，证书由运维注入。

### 索引原子写与反序列化安全（P1-2）

- `index_io.py`：
  - 原子 JSON 写（临时文件 + `fsync` + `os.replace`）；
  - 索引写锁（记录 pid/owner，超时可查、过期锁回收）；
  - FAISS 原子保存（临时目录写全 → 记录 `index.faiss` / `index.pkl` sha256 → 逐文件替换，manifest 最后提交，失败回滚旧文件）；
  - FAISS 加载校验 sha256，`index.pkl` 使用受限 `Unpickler`（只允许 `Document` / `InMemoryDocstore` 等白名单类型），拒绝任意 pickle 类型。
- `incremental_index.py` / `qdrant_index.py` 更新流程加写锁；Qdrant 本地全量重建先写临时目录，成功后原子切换 `qdrant_data`，失败保留旧索引。
- 构建/启动门禁：`build_index.py` 构建前校验 `rag_policy`（`--strict-policy` 可拒绝），`preflight.py` 增加语料策略与上下文预算自检。

### SQL 缓存、换表护栏与发布门禁

- `_SQL_CACHE` 改为 LRU（默认 128，`CHATBI_SQL_CACHE_MAX`）+ TTL 300s；`validate_sql` 命中非空结果时写入缓存，`run_sql` 复用，避免同一条 SQL 执行两遍；`load_data.py` 灌数后清空进程内缓存。
- 同构表回退仅限已付/付款语境，结果标记需人工确认；泛金额问题不自动换表。
- 发布门禁：`scripts/repro_check.py` 干净环境复现（依赖导入 + pytest + check_docs）；`check_docs.py` 核对文档数字与代码一致；`verify_bench.py` 校验 200 题结构与锚点；GitHub Actions 跑 pytest + 确定性评估 + check_docs。
- faithfulness 发布门禁：claim 支持率门禁 >= 0.85、样本级 >= 0.80；2026-12-30 v3.5 当前生成层 prompt 重跑（独立 judge deepseek-flash，12 条 RAG12）：0.9259（25/27 claims）/ 8/10 = 80.0%（2 条拒答无 claim 不计入判定），**两项通过（样本级擦线）**；基线 0.6818（45/66）/ 5/12；无独立 judge 时标记 `skipped`。

### 可观测性

- `/metrics`：Prometheus 文本指标（任务数、失败数、队列深度、请求耗时、LLM 调用、SQL 拒绝、告警数等）。
- `/api/metrics`：进程计数、反馈/审核统计、告警、RBAC 状态。
- `alerting.py` 纯函数告警规则：队列深度、慢请求、失败率（样本数不足时不判失败率）。
- 结构化 JSON 日志带 `X-Request-Id`；审计日志记录任务、审核与反馈事件。
- 提供 Prometheus / Grafana / Loki / Promtail / Alertmanager 配置模板与离线校验测试。

---

## 评测与验证

### 评测原则

- **生成与验证分离**：模型生成回答，判分由确定性锚点、数据库真值、证据段与规则完成；不让模型给自己打分。
- **固定测试集**：题面、锚点、`ref_sql` 固定；留出集一次性验收，不据此调参。
- **不改锚点迎合输出**：失败题公开并分诊；不删题、不替换题重算成绩。
- **口径分开报**：主评测集、回归集、泛化对照、专项集各自独立，不混用。
- **同库边界**：主评测集基于合成演示库 `finance_chatbi`，证明的是同库稳定复现，不等同于跨库泛化能力。

### 数据集

| 数据集 | 入口 | 规模与说明 |
|---|---|---|
| 200 题主评测集 | `evals/eval_bench.py` | 基线 20 / 单表 40 / 多表 JOIN 35 / 聚合排名 25 / 变更场景 15 / RAG 30 / 审批 20 / 安全 15；按层内 `md5(question)` 拆 155 开卷 + 45 闭卷；闭卷一次性验收 |
| 118 题分层回归集 | `evals/eval_set.py` | 20 条 Golden Set + 分层扩展 98 条；按问题文本 md5 拆 94 开发 + 24 留出；作为回归集使用 |
| 116 专项独立留出集 | `evals/eval_modelcap_runner.py` | 40 题开发探针 + 200 题新题（SQL 70 / RAG 55 / 路由 30 / 审批 15 / 安全 10 / 完整性 20）；sha256 冻结；199 有效 |
| 同库新问法 20 题 | `evals/eval_generalization.py` | 题面不在 `sql_examples` / 200 / 118 中；锚点全部由只读 SQL 打真实 MySQL 校准；`--verify` 可复核 |
| 跨库最小竖切片 20 题 | `evals/eval_cross_db_slice.py` | 全新零售库 `chatbi_xdb_retail`（3 张表、表名/列名/期间字段不同）；零 few-shot；单独口径 |
| 幻觉 / 拒答压力集 | `evals/eval_hallucination.py` | 20 条：实体不存在、指标不存在、超范围时间、库外语料 |
| 可追溯评估层 | `evals/eval_trace.py` | 10 条：数据类 8 + 制度类 2，检查四件套齐全 |
| 审批规则引擎 | `evals/eval_approval.py` | 14 题：11 审批 + 3 非审批不误入，确定性断言 |
| 安全层 | `evals/eval_safety.py` | 13 项：PII 脱敏、敏感词过滤、SQL 护栏 |
| 多轮追问 | `evals/eval_multiturn.py` | 4 组双轮：槽位继承、指代消解、检索改写 |
| 合同审查 Agent | `evals/eval_agent.py` | 8 例：定位、取数、审批流、规则、取证、报告 |
| Spark 离线分析 | `evals/eval_spark.py` | 6 项：结果表行数、风险标记、项目汇总、Agent 读取 |
| 检索级评估 | `evals/eval_retrieval.py` | 20 题：Hit@K / MRR / Recall@K |
| 公开固定评测集 | `scripts/run_public_answer_eval.py` | 51 题：独立答题模型作答 → 确定性规则判分 → 另一独立模型盲评 |
| faithfulness | `evals/eval_faithfulness.py` | 12 条真实 RAG 输出（v3.5 实测 27 claims，2 条拒答无 claim）；无独立 judge 时标记 `skipped` |

### 当前结果

> 评测口径：合成演示库 `finance_chatbi` + qwen3:8b + 真实 MySQL。**以下为同库评测结果，不代表跨库泛化能力**；失败题与边界公开，不删题、不改锚点迎合输出。

| 评测 | 结果 |
|---|---|
| 200 题主评测集 · 开卷 155 题 | 95.5% / 97.4%（重复两次） |
| 200 题主评测集 · 闭卷 45 题 | 95.6%（一次性验收，不据此调参） |
| seen / unseen 分栏 | 21 道 seen（开卷 18 + 闭卷 3）；开卷 seen 16/18、unseen 96.4% / 98.5%；闭卷 seen 3/3、unseen 40/42 |
| 零 few-shot 对照 | 149/155 = 96.1%（seen 18/18、unseen 131/137 = 95.6%） |
| 同库新问法 20 题 | 19/20 = 95.0%（失败 1 题为题面歧义，保留不修改） |
| 跨库最小竖切片 20 题 | 20/20 = 100%（首次 19/20 = 95.0%；全新零售库 3 表、零 few-shot；仅简单 schema 竖切片，不代表生产跨库泛化） |
| 118 题分层回归集 | 留出 22/24 = 91.7%（v3.5 多 Agent 支线复核同值：Base 22/24、审核 flag 2、R1 采纳 1、无净提升）；开发集历史 87/90 = 96.7%（旧 90 题口径，当前 94 开发未重跑）；整集三轮历史均值 95.9% |
| 116 专项独立留出集（199 有效） | Base 83.9% · 审核召回 80.65% · 误报 7.19% · R1 最终 88.94%（+5.0pp）；选择性门漏错 16.13% 未达 5%，自动重跑关闭 |
| 专项评估 | 审批规则 14/14 · 安全层 13/13 · 多轮 4/4 · 合同审查 Agent 8/8 · Spark 6/6 · 可追溯 10/10 · 幻觉压力 20/20 |
| 公开固定评测集（51 题） | qwen3:4b 独立作答 49/51 = 96.1% |
| 检索级指标（20 题） | Hit@1 95% · Hit@3 100% · Hit@5 100% · MRR 0.975 |
| faithfulness（独立 judge，2026-12-30 v3.5） | claim 支持率 **0.9259（25/27）**、样本级 **8/10 = 80.0%**（2 条拒答无 claim 不计入判定；1 条 unfaithful、1 条 uncertain）；门禁 ≥0.85 / ≥0.80 **两项通过（样本级擦线）**；基线 0.6818（45/66）/ 5/12 |
| pytest 单测 | 556 项（本机实测 555 passed / 1 skipped；68 个测试文件） |
| 并发边界 | 本地单 Agent 20 并发 20/20；云上双 vLLM 20 并发 20/20；60 分钟浸泡 116/116 |

**seen / unseen 口径**：题目与 `graph.sql_examples` 的 19 条示例问题做 `difflib.SequenceMatcher`，最高相似度 >= 0.8 记为 seen；只加标记，不删题、不改锚点、不改开卷/闭卷拆分。

**零 few-shot 口径**：`CHATBI_FEW_SHOT=0` 关闭 SQL 生成提示词中的示例，其余配置不变；对照有 few-shot 的 95.5% / 97.4%，零 few-shot 为 96.1%，落在同库重复评测的波动区间内。

### 116 模型能力错误专项评测（误差导向独立留出集）

- **数据集**：40 题开发探针 + 200 题独立留出集 `evals/holdout_modelcap_v1.json`（SQL 70 / RAG 55 / 路由多轮 30 / 审批 15 / 安全澄清 10 / 完整性 20，sha256 冻结；199 有效，`cap-comp-002` 300s 超时排除）。
- **审核架构**：主回答由本地 qwen3:8b 生成；旁路 Planner（DeepSeek Flash）→ 本地 qwen3:8b/4b 并发 Executors → 确定性检查 → Supervisor（DeepSeek Flash）终审；只输出 pass / flag / uncertain，**不自答、不改原答案**；flag / uncertain 进入人工确认或带反馈 R1 重跑。
- **出网边界说明**：116 是离线评测脚本直调 `multi_agent.build_llm`，经用户授权使用公网 DeepSeek Flash，**不经过 `server.py` 生产出网门禁**；生产运行时 `CHATBI_MULTI_AGENT=1` 仍只允许本机/内网端点，公网端点拒绝执行。
- **最终结果**：Base 严格正确 **167/199 = 83.9%**；审核 pass 161 / flag 38，TP 25 / FN 6 / FP 12 / TN 155；**召回 80.65%（25/31）、误报 7.19%（12/167）**、Precision 67.57%、F1 73.53%、Accuracy 90.45%。
- **R1 带反馈重跑**：采纳 15 题，修复 10 题（**10/25 = 40.0%**），改坏 0 题（**0/12 = 0%**）；最终 **177/199 = 88.94%**，相对 Base 净提升 **+5.0pp**。
- **选择性审核门**：C/D 漏错率 **16.13%（5/31）** > 5% 门槛，最终 175/199 = 87.94%（相对 B -1.0pp）；`MULTI_AGENT_RERUN` 保持关闭。
- **本地自评校准**：high 88.8% / medium 68.8% / low 33.3%；自评只作为 D 联合门的辅助信号，不单独放行、不参与 R1 feedback。
- **边界公开**：6 个漏检、12 个误报、1 个确定性缺陷 `cap-comp-003`（`LIMIT 50` 截断真值 61 行）；同 schema / 同语料，不代表跨企业泛化。详见 [docs/116-多Agent复核专项评测.md](docs/116-多Agent复核专项评测.md)。

### 发布门禁现状（一项通过 / 一项关闭）

- **faithfulness 发布门禁（v3.5 已通过）**：2026-12-30 重跑 claim 支持率 **0.9259（25/27）** / 样本级 **8/10 = 80.0%**，达到 0.85 / 0.80 阈值（样本级擦线）；2 条拒答无 claim 不计入判定，未用生成模型自评；基线为 0.6818（45/66）/ 5/12；没有独立 judge 时仍标记 `skipped`。
- **116 选择性审核门**：C/D 漏错率 **16.13%（5/31）** > 5% 门槛 → `MULTI_AGENT_RERUN` 保持关闭，只保留人工确认；跳过审核会漏掉 5 个模型错，不能接受。
- 原则：**指标没达标就不上线；门禁结果、分母口径与失败题公开，不用模糊表述换分。**

### 失败题公开

- **主评测集闭卷**：`single-13`（印花税率 0.03% 答 0，模型 SQL 口径错）、`join-03`（实体过滤过严导致 0 行，模型错）。
- **主评测集开卷**：`join-07`（0 行）、`rag-28`（误路由 SQL）、`rag-30`（误路由闲聊或答案未命中）、`base-08` / `base-10`（选列或过滤错）、`base-03` / `base-04`（单题超时，属环境波动）。
- **零 few-shot 对照**：`join-04`、`join-22`、`join-34`、`agg-02`（单题超时）、`rag-28`、`rag-30`。
- **同库新问法**：`gen-13`「付款阶段在2026年6月之后支付的款项合计是多少？」为题面歧义：模型按「6 月之后 = 7 月起」答 90000，校准 SQL 按 `pay_date > '2026-06-01'` 锚点为 290000；保留失败，不修改锚点。
- **116 专项**：6 个漏检（`cap-rag-010/033/049`、`cap-route-003/021`、`cap-comp-020`）、12 个误报、1 个确定性缺陷 `cap-comp-003`；详见 116 文档。
- **独立评审**：严格口径 84.75%（旧锚点、早期版本代码），与自动判分口径不同，两者均公开、不混用。

### 跨库最小竖切片（2026-12-25 新增）

- **新库**：`chatbi_xdb_retail`，3 张表 `store_sales_tb` / `store_cost_tb` / `supplier_contract_tb`，表名、列名、期间字段（`period_label`）与 `finance_chatbi` 完全不同。
- **口径**：20 题全部为新库问题、零 few-shot（prompt 无示例 SQL，仅给表结构/字段取值说明）；锚点由只读 `ref_sql` 打真实 MySQL 校准；不启用演示库的指标字典、槽位、季度归一化、同构表换表特判。
- **结果**：**20/20 = 100%**（首次 **19/20 = 95.0%**）。`xdb-19`（房租+人工费用合计）首次模型多加了未要求的 `approved=1` 过滤；在数据中放入一条未审批的房租/人工记录后，该题首次失败、第 2 次重试修正通过，说明“重试 + 数据设计”能抓出“答案碰巧对”的假阳性。
- **边界**：仅 3 张表、简单单表聚合与标量子查询，schema/取值说明较完整，没有多轮、复杂 JOIN、口径歧义和真实企业脏数据；**不能据此宣称生产跨库泛化**。
- **复现**：

```bash
python evals/eval_cross_db_slice.py --init-db --verify
python evals/eval_cross_db_slice.py --run
```

历史报告已保留在本地归档（原 `reports/archive/2026-12-25/eval_cross_db_slice.txt`，不随当前版本发布）。

### 复现命令

```bash
python -m pytest -q
python check_docs.py
python verify_bench.py
python evals/eval_bench.py --split open
python evals/eval_bench.py --split closed
python evals/eval_generalization.py --verify
python evals/eval_generalization.py
CHATBI_FEW_SHOT=0 python evals/eval_bench.py --split open
python evals/eval_cross_db_slice.py --init-db --verify
python evals/eval_cross_db_slice.py --run
python evals/eval_set.py
python evals/eval_trace.py
python evals/eval_retrieval.py
python evals/eval_approval.py
python evals/eval_safety.py
python evals/eval_hallucination.py
python evals/eval_agent.py
python evals/eval_modelcap_runner.py --stage run --tag probe --dataset evals/probe_40_modelcap.json
```

共 20 个 `eval_*.py` 评估脚本；`eval_harness.py` 把 pytest 与确定性评估串成一键回归（共 16 步，pytest + 15 个评估/自检步骤）。完整口径、失败题与边界见 [docs/评测与验证.md](docs/评测与验证.md)。

---

## 数据与知识库

### 数据分层

| 层级 | 内容 | 用途 | 是否入库 |
|---|---|---|---|
| 公开真实数据 | SEC FSDS / submissions / companyfacts、USAspending Contracts / Assistance 归档，约 9.99 GiB、3.54 亿条原始记录 | 清洗标注、数据画像、Spark 规模验证、公开 ADS 问答表 | 采集目录在仓库外，不进 Git |
| 合成演示数据 | 固定种子生成的合同、付款、财务报表、合同台账主子表与 schema v2 增量表 | 在线问答与评测的演示业务库 | `synthetic/*.csv` 入库，`data/` 不入库 |
| 知识语料 | 财务口径、业务规则、脱敏行业资料、项目云手册摘要，共 118 段 | RAG 制度问答与合同审查取证 | 语料源码入库，索引本地生成 |

### 合成演示数据规模

- `contract_tb` 100 条、`payment_tb` 7 条、`fin_report_tb` 78 条。
- 合同台账主子表 6 张：主表 8 / 变更 7 / 相对方 16 / 验收 5 / 付款阶段 10 / 收款阶段 2。
- schema v2 增量 13 表 + 3 视图；公司与金额全部虚构，固定种子可复现。

### 知识语料与索引

- 知识语料共 **118 段**：制度语料（共 118 段）= 财务口径与业务规则 22 段 + 脱敏行业扩展 15 段 + 项目云手册摘要 81 段。
- 向量模型 bge-m3（1024 维）；默认 Qdrant 本地持久化索引（`rag_index_qdrant/`，本地生成、不入 Git）；仓库附带 FAISS 索引（`rag_index/`）作基线/回退。
- 更新工作流：`scripts/update_kb.py` dry-run 预估 full/incremental/noop → 备份 → 策略校验 → 哈希 diff 只嵌入新增/修改 → Qdrant upsert/delete → manifest/history → 探针 → 失败自动回滚；`--rollback latest`。

### 公开数据与 ADS 表

公开数据经 Spark / Parquet 分层处理后，进入 5 张 MySQL ADS 问答表：

| 表 | 内容 |
|---|---|
| `pub_contract_agency_year_tb` | 美国联邦合同按授标机构与财年汇总（USD） |
| `pub_contract_naics_year_tb` | 美国联邦合同按 NAICS 行业与财年汇总（USD） |
| `pub_contract_state_year_tb` | 美国联邦合同按受援州与财年汇总（USD） |
| `pub_fsds_tag_year_tb` | SEC EDGAR FSDS 科目与财年汇总（按 uom 区分单位） |
| `pub_assistance_agency_year_tb` | 美国联邦援助按机构与财年汇总（抽样） |

这些表只用于公开数据问答；客户合同、付款、项目、部门问题仍使用合成演示库的原表，两套数据不混用。

### 数据与知识更新命令

```bash
python load_data.py                      # 从 synthetic/*.csv 重建业务库（并清空进程内 SQL 缓存）
python build_index.py --backend qdrant   # 重建 Qdrant 索引（--strict-policy 可强制语料门禁）
python scripts/update_data_pipeline.py   # 批次 sha256 diff 与版本联动
python scripts/check_rag_ingest.py       # RAG 入库边界检查
python scripts/update_kb.py              # 知识库更新预检（dry-run）
python scripts/check_knowledge_assets.py # 资产指纹校验
```

### 合规边界

- 仓库内不含任何真实企业数据与客户名称；`data/` 已在 `.gitignore` 排除。
- 公开美国财报与联邦合同数据不冒充中国企业合同或付款数据。
- 规则预标注不是人工金标；关键结论以数据库执行结果、证据段、规则引擎与人工确认为准。
- 真实企业环境应只在企业内网运行，替换真实数据前需重新做数据授权、脱敏/最小化、权限、审计、备份与评测锚点校准。

---

## API 概览

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/chat` | `{question, session_id, role?, dept?}` → `{job_id, status, queue_position}`；空问 400 / 同会话在跑 429 / 队列满 503 |
| POST | `/api/agent/review` | 合同审查 Agent：`{question, session_id}` → 复用 job 轮询，返回审查报告与 trace |
| GET | `/api/job/{id}` | `{status, queue_position?/result?/error?}`；结果持久化，`JOB_TTL` 过期返回 404；按租户+用户校验归属 |
| POST | `/api/feedback` | `{job_id, session_id, rating(1/-1), comment?}` → 点赞/点踩落库 |
| GET | `/api/review` | 人工确认队列：`status=pending/approved/rejected/all&limit=50`；按角色/租户过滤 |
| POST | `/api/review/{review_id}/decision` | `{decision:'approved'|'rejected', reviewer?, role?, note?}`；RBAC 开启时仅 `admin`/`finance` 可决定 |
| GET | `/api/metric-aliases` | 科目别名维度：`status=all/mapped/candidate/confirmed` |
| GET | `/api/health` | 依赖探活：MySQL / Ollama / external_llm 与队列长度 |
| GET | `/api/metrics` | 进程计数、反馈/审核统计、告警、RBAC 状态 |
| GET | `/metrics` | Prometheus 文本格式指标 |
| GET | `/api/stats` | 队列与活跃任务概览 |
| GET | `/api/table_sample` | 源表样本：表白名单校验、分页、只看负值行；RBAC 下按表权限与部门过滤 |
| GET | `/api/query_rows` | 按答案 SQL 的 WHERE 条件还原命中明细行；仅单表 SELECT，RBAC 下强制表权限与部门范围 |

可选鉴权：设置 `CHATBI_ACCESS_TOKEN` 后，`/api/*` 需带 `X-Access-Token` 头或 `?token=`。认证与 RBAC 开启方式见 `.env.prod.example` 与 [docs/部署与运维.md](docs/部署与运维.md)。

---

## 快速开始

### 前置环境

- Python 3.11+（实测 3.13）、MySQL 8+
- Ollama 运行中并拉取模型：`qwen3:8b`、`qwen3:4b`、`bge-m3`
- 可选：Java 8+ 与 PySpark 3.5（仅离线分析需要）

### 启动

```bash
git clone <repo-url> chatbi
cd chatbi
pip install -r requirements.txt
pip install -r requirements-dev.txt
cp .env.example .env

ollama pull qwen3:8b && ollama pull qwen3:4b && ollama pull bge-m3
python load_data.py                      # 建库并灌入合成演示数据
python build_index.py --backend qdrant   # 构建 Qdrant 本地索引（新克隆必需）
python preflight.py                      # 环境自检
python server.py                         # 或 .\start-chatbi.ps1
```

打开 `http://127.0.0.1:8000`；人工确认台 `http://127.0.0.1:8000/review.html`。

### 示例问题

| 类型 | 提问 |
|---|---|
| SQL 查询 | 天晟2026年二季度服务类收款合同税额合计多少？ |
| 澄清 | 付了多少钱？→ 反问澄清时间或对象 |
| 制度问答 | 对甲签证为什么要三方确认？ |
| 多轮追问 | 先问「天晟二季度服务类收款合同有多少个」，再问「那施工类的呢？」 |
| 合同审查 | 审查滨海应急指挥平台项目的合同 |
| 审批规则 | 经营性支出超过50万元需要谁审批？ |

### 配置模式

| 场景 | 关键配置 | 说明 |
|---|---|---|
| 本地演示（默认） | `CHATBI_STATE_BACKEND=sqlite`、`CHATBI_WORKERS=1`、`LLM_PROVIDER=ollama` | 单 worker 串行，`CHATBI_OLLAMA_POOL=1` 限流 |
| 单机多 worker | `CHATBI_STATE_BACKEND=mysql`、`CHATBI_CHECKPOINT_BACKEND=mysql`、`CHATBI_WORKERS=4` | MySQL 任务队列 + 租约/心跳/崩溃回收 |
| 云上 vLLM | `LLM_PROVIDER=vllm`、`VLLM_BASE_URL_8B` / `VLLM_BASE_URL_4B` | OpenAI 兼容双端点，多 Agent 执行与复核分别指向 |
| 多 Agent 复核 | `CHATBI_MULTI_AGENT=1` + `OPENAI_API_KEY` / `OPENAI_BASE_URL` | 默认关闭；结果只复核、不篡改原回答；外部模型端点仅允许本机/内网，公网地址拒绝执行 |
| 索引安全 | `CHATBI_INDEX_LOCK_TIMEOUT_S`（默认 30）、`CHATBI_SQL_CACHE_MAX`（默认 128） | 写锁超时与 SQL 缓存容量可配 |

### 测试与复现

pytest 单测 **556 项**（68 个测试文件；本机实测 555 passed / 1 skipped）。

干净环境复现（不调 LLM、不连 MySQL）：

```bash
python -m venv .venv && .venv\Scripts\activate   # Windows；Linux/macOS: source .venv/bin/activate
pip install -r requirements-dev.txt
python scripts/repro_check.py                    # 依赖导入 + pytest 556 项 + check_docs
```

> 建议 Python 3.11–3.13（实测 3.13）。若 Windows 安装 `faiss-cpu` 失败：先 `python -m pip install -U pip`，仍失败则改用 Python 3.11/3.12 或可用的镜像源；`faiss` 仅作为检索回退后端，核心测试不依赖外部服务。

```bash
python -m pytest -q        # 单测 556 项（68 个测试文件）
python evals/eval_harness.py     # 一键回归：pytest + 15 个评估/自检步骤（共 16 步）
python check_docs.py       # 文档数字自检
python verify_bench.py     # 200 题结构与锚点自检（PASS 1839 / FAIL 0）
```

---

## 部署与运维

### Docker 与 Compose

```bash
cp .env.example .env
docker compose up -d --build        # app + mysql；Ollama 跑宿主机
```

- `Dockerfile` 以非 root `10001:10001` 运行；`app` 容器只读根文件系统、`cap_drop: ALL`、`no-new-privileges`，仅 `/app/data` 与 `/tmp` 可写。
- `docker-compose.prod.yml` 是目标生产蓝图模板（MySQL / Qdrant Server / vLLM / Xinference / app / nginx / 可选 Redis），**未在真实 GPU / Docker / 域名 TLS 环境验证**；当前仓库代码默认单进程 + 进程内队列，多副本/独立 worker 需按模板继续迁移并压测。
- 生产 Compose/Nginx：所有调试端口只绑 `127.0.0.1`；公网入口只暴露 Nginx。
- 本地临时隧道 `start-tunnel.ps1`：仅用于临时演示，**fail-closed**——要求 `CHATBI_AUTH_ENABLED=1` + `CHATBI_ACCESS_TOKEN` 长度 ≥16 且不是默认 demo token；token 不写入 URL；SSH 使用 `StrictHostKeyChecking=accept-new`；生产仍走 Nginx/TLS。
- `deploy/nginx.conf`：反向代理、限流、`/metrics` 仅内网、审核台 Basic Auth（fail-closed）、剥离 `X-Auth-*`、安全响应头；TLS/HSTS 为按注释启用的占位，证书与 htpasswd 由运维注入，不入库。
- `deploy/logging.compose.yml`：Loki + Promtail；不直挂 `docker.sock`，只读挂载 `/var/lib/docker/containers` 静态采集。
- `deploy/prometheus/`、`deploy/grafana/`、`deploy/observability.compose.yml`：指标抓取、告警规则与看板模板。

### 备份与恢复

```bash
python scripts/backup_restore.py backup-mysql --output data/backups/mysql/finance.sql
python scripts/backup_restore.py backup-sqlite --source data/chatbi.sqlite --output data/backups/sqlite/chatbi.sqlite
python scripts/backup_restore.py restore-mysql --backup <backup.sql> \
    --source-db finance_chatbi --target-db chatbi_restore_drill_<ts>
python scripts/backup_restore.py restore-sqlite --backup <backup.sqlite> --target <target.sqlite>
```

- 备份文件带 sha256 与行数/内容摘要；恢复前校验目标库/路径、覆盖保护与校验和。
- 业务数据可由 `synthetic/*.csv` + `python load_data.py` 重建；Qdrant 索引可由 `python build_index.py --backend qdrant` 重建。
- 索引更新带写锁与原子切换；FAISS 加载校验 `index.faiss` / `index.pkl` sha256 并用受限 Unpickler；损坏时自动回退全量重建。
- 重新灌数后 `load_data.py` 会清空进程内 SQL 缓存（跨进程仍受 300s TTL 约束），并重跑 `python spark_analytics.py` 刷新离线结果表。

### 数据库最小权限与自动备份

```bash
python scripts/db_least_privilege.py apply --app-user chatbi_app \
    --password-file /secure/chatbi_app.pass --generate-password --json-out apply.json
python scripts/db_least_privilege.py verify --app-user chatbi_app \
    --password-file /secure/chatbi_app.pass --json-out verify.json
python scripts/auto_backup.py --once --output-dir /var/backups/chatbi --keep 14
```

### 上线检查清单

- [ ] MySQL 业务账号最小权限；应用使用只读业务账号
- [ ] Nginx 已剥离客户端 `X-Auth-*` 头；审核台启用 Basic Auth
- [ ] TLS/HSTS 已启用（需域名证书与 htpasswd）
- [ ] `CHATBI_ACCESS_TOKEN` 或等价入口鉴权已配置
- [ ] 多 worker 场景确认 MySQL 队列、租约与检查点配置
- [ ] 备份与恢复演练通过
- [ ] `/api/health`、`/metrics`、告警规则可用
- [ ] 多租户 / IDOR、数据不出网、容器最小权限、索引原子写已复核
- [ ] `pytest`、`check_docs.py`、`verify_bench.py` 通过
- [ ] 真实环境验证：`.env.prod` 按容器拆分、TLS/HSTS、容器与日志路径、备份恢复演练

---

## 项目结构

```text
chatbi/
├── graph.py                  # LangGraph 主图：路由 / 澄清 / 审批规则 / NL2SQL 护栏 / 混合检索 RAG / 记忆
├── metrics.py                # 指标口径字典：20 个核心指标 + 可追溯四件套
├── approval_rules.py         # 审批流规则引擎（确定性）
├── contract_agent.py         # 合同审查 Agent：工具链 + 审批流 + 11 条确定性规则 + 取证 + 报告
├── multi_agent.py            # 多 Agent 复核：规划 → 执行复核 → 确定性检查 → Supervisor 终审 → 人工确认
├── spark_analytics.py        # Spark SQL 离线分析：合同指标宽表 + 项目汇总
├── server.py                 # FastAPI 网关：中间件 / 健康检查 / 指标 / 任务队列 / 多 worker / 资源归属
├── state_store.py            # 状态持久层：SQLite / MySQL（jobs / audit / feedback / review_queue / resource_owners）
├── checkpoint_store.py       # LangGraph 检查点持久化（SQLite / MySQL）
├── auth.py                   # 身份解析：tenant / user / role / dept、签名令牌与反代头
├── security.py               # PII 脱敏 + 输出安全过滤 + RBAC（表权限 / 部门行级过滤）
├── settings.py               # 配置统一入口（LLM / Embedding / 多 Agent / 出网门禁）
├── index_io.py               # 索引原子写 / 写锁 / FAISS 受限反序列化 / sha256 校验
├── incremental_index.py      # FAISS 增量索引：chunk 哈希、manifest、原子保存
├── qdrant_index.py           # Qdrant 索引：全量/增量、Server/本地模式、原子切换
├── vector_store.py           # 向量库适配层：Qdrant / FAISS 自动回退
├── reranker.py               # 轻量确定性重排（词面覆盖 + 实体数字 + MMR）
├── build_index.py            # 索引构建入口（含 rag_policy 校验）
├── rag_corpus.py / rag_corpus_ext.py / rag_corpus_pdf.py   # 118 段语料
├── rag_policy.py             # 语料入库边界与上下文预算
├── alerting.py / scheduler.py # 纯函数告警与零依赖定时器
├── finance_rules.py / schema_index.py # 清洗口径与 schema linking
├── load_data.py / generate_synthetic_data.py / generate_ledger_synthetic.py
├── preflight.py              # 上线前自检（MySQL / LLM / 出网 / 语料策略 / 索引 / 服务）
├── verify_bench.py           # 200 题结构与锚点自检
├── check_docs.py             # 文档数字自检
├── evals/                    # 评测与自检脚本：20 个 eval_*.py + bench_v2* + probe_rag_v2 + modelcap
├── tests/                    # pytest 单测 556 项（68 个文件）
├── scripts/                  # 数据/知识治理、部署冒烟、压测、备份恢复、最小权限、公开评测
├── deploy/                   # nginx / prometheus / grafana / loki / promtail / alertmanager 模板
├── static/index.html         # 前端主界面
├── static/review.html        # 人工确认审核台
├── knowledge_assets/         # 知识资产清单与指纹
├── eval_reports/modelcap/    # 当前 116 评测摘要 / 标签 / 门控（旧报告本地归档）
├── docs/                     # 项目文档（见下方文档导航）
├── synthetic/                # 合成数据 CSV
├── rag_index/                # FAISS 索引（入库，基线/回退）
├── rag_index_qdrant/         # Qdrant 本地持久化索引（本地生成，不入 Git）
├── data/                     # 运行时状态库（不入库）
├── Dockerfile / docker-compose.yml / docker-compose.prod.yml
├── .github/workflows/ci.yml  # GitHub Actions：pytest + 确定性评估 + check_docs
└── requirements.txt / requirements-dev.txt / .env.example / LICENSE
```

---

## 关键设计取舍

| 决策 | 取舍理由 |
|---|---|
| 工作流而非自主 Agent | 财务场景可控性优先：拓扑固定，LLM 只在节点内生成或分类 |
| 意图分类用 LLM 枚举 + 规则兜底 | 小模型置信度校准差，不设置信阈值；明显闲聊/审批/写操作规则硬过滤 |
| 混合检索（向量 + BM25 → RRF） | 向量管语义与换问法，BM25 管专名、数字与精确词 |
| 领域加权而非上 cross-encoder | 本机无 GPU；按问句信号词给命中域加权，轻量且可解释 |
| SQL 护栏分语法层与语义层 | 反思重试只在校验失败时触发；语义错必须主动制造失败信号 |
| 提交 job + 轮询 + 队列 | 长请求避免网关超时；模型并发抢算力会雪崩，排队不崩 |
| 审批流走确定性规则引擎 | 金额阈值、支出类型、单据类型是明确规则，不应让 LLM 编造 |
| 合同审查用有界工具编排 | 审查 SOP 明确，数字交给确定性工具，避免小模型自由 ReAct 不稳定 |
| 多 Agent 只旁路复核不改写 | 复核不能把对的改错；分歧/失败/高风险转人工确认 |
| RBAC 在 SQL 层收窄 | 不改表结构，按角色表白名单 + 部门行级条件在 AST 上收窄，默认关闭 |
| 状态存储接口隔离 | 默认 SQLite 单机可跑；切 MySQL 只改存储层，支持多 worker 与共享检查点 |
| 索引原子写 + 受限反序列化 | 索引构建中断不破坏旧索引；不信任任意 pickle 对象 |
| 多 Agent 公网端点拒绝 | `db_rows`/SQL 属于敏感数据，外部模型仅允许本机/内网 |
| 数字真值以数据库为准 | LLM 复核只做补充；回答数字必须能在 `db_rows` 中找到 |

---

## 已知边界与上线前待办

**已实现并有离线单测**：
- 多租户 / IDOR 资源归属（job / review / feedback / 会话键隔离）
- 多 Agent 数据出网硬门禁（公网端点拒绝执行）
- 容器非 root / 只读 / 降权 / 去 `docker.sock`
- 索引原子写 / 写锁 / 受限反序列化 / 哈希校验 / Qdrant 本地原子切换
- 多 Agent 数字真值校验 / 熔断半开 / 墙钟超时
- 0 行换表仅限已付语境并标记需人工确认
- `_SQL_CACHE` LRU + TTL + 灌数清缓存
- `rag_policy` 入库 / 启动门禁
- 跨库最小竖切片：全新零售库 3 表 / 20 题零 few-shot / 首次 19/20、重试后 20/20（仅简单 schema，不等于生产跨库泛化）
- 116 专项：199 有效题，Base 83.9%、审核召回 80.65%、误报 7.19%、R1 最终 88.94%（+5.0pp）；选择性门漏错 16.13% > 5%，`MULTI_AGENT_RERUN` 保持关闭
- faithfulness 发布门禁公开（2026-12-30 v3.5：0.9259 / 8/10 = 80.0% 两项通过、样本级擦线；基线 0.6818 / 5/12）

**仍待真实部署环境处理**：
- 合同审查规则盲区、跨表无快照
- MySQL 队列毒丸任务最大重试 / 死信
- `.env.prod` 按容器拆分与 secret 管理
- TLS/HSTS 实际启用、htpasswd 与证书过期告警
- 真实容器 / 宿主日志路径 / 整栈 GPU Compose / 备份恢复演练
- 真实企业跨库泛化：当前只有最小竖切片证据，仍需换真实口径库重建锚点、schema linking 与口径映射后重跑

详见 [docs/上线前待办.md](docs/上线前待办.md)。

---

## 文档导航

| 文档 | 内容 |
|---|---|
| [docs/README.md](docs/README.md) | 文档导航 |
| [docs/项目概述.md](docs/项目概述.md) | 项目定位、能力概览、技术栈与设计原则 |
| [docs/架构与设计.md](docs/架构与设计.md) | 架构图、状态机、关键模块与设计取舍 |
| [docs/评测与验证.md](docs/评测与验证.md) | 评测方法、数据集、结果、失败题与口径说明 |
| [116 多 Agent 复核专项评测](docs/116-多Agent复核专项评测.md) | 116 专项：误差导向独立留出集、多 Agent 复核架构与最终结果 |
| [docs/部署与运维.md](docs/部署与运维.md) | 本地/多 worker/云上部署、配置、监控与运维 |
| [docs/数据与合规边界.md](docs/数据与合规边界.md) | 数据来源、合成数据、语料与合规边界 |
| [docs/需求与设计依据.md](docs/需求与设计依据.md) | 调研方法、痛点与设计对应关系 |
| [docs/上线前待办.md](docs/上线前待办.md) | 上线前优先级与已知边界 |
| [docs/architecture-map.html](docs/architecture-map.html) | 交互式架构全景图（离线单文件） |

---

## License

MIT © 2026 李世舟
