# CHATBI · 可追溯的财务问答系统

用自然语言查询合同台账、付款进度与财务指标，也支持制度问答、审批规则推导和合同审查。**模型只负责生成 SQL，数字来自数据库；每个数字答案都带「口径 / 来源表 / 数据截止 / 执行 SQL」四件套。**

技术栈：FastAPI · LangGraph · LangChain · MySQL · Ollama / vLLM · Qdrant / FAISS · sqlglot · PySpark。

## 项目背景

个人项目：从需求调研、数据建模、核心链路实现到评测与部署验证完整落地。目标是解决财务场景中「查数慢、口径不一致、数字不敢用」三个问题，并把 LLM 应用做成可测试、可追溯、可部署的工程系统。

## 技术难点与解决思路

| 难点 | 解决思路 | 落地位置 |
|---|---|---|
| NL2SQL 语法正确但语义错或越权 | 单遍词法扫描 + `sqlglot` AST 只读校验 + 表/列白名单 + 聚合语义校验 + 失败回填重试 + 只读账号与 LIMIT | `graph.py`、`tests/test_sql_guard_ast.py` |
| RAG 答案数字没有依据 | 向量 + BM25 混合检索；答案数字必须能在证据段找到，否则退回原文摘录或拒答 | `graph.py`、`evals/eval_faithfulness.py` |
| 长请求超时与模型并发雪崩 | 提交 job + 轮询；SQLite 单机或 MySQL 队列 + 多 worker；Fencing Token、租约、限流与同会话防重 | `server.py`、`state_store.py` |
| 评测自证与过拟合 | 固定锚点、留出集一次性验收；seen/unseen 分栏、零 few-shot 对照、同库新问法单独口径 | `evals/eval_bench.py`、`evals/eval_generalization.py` |
| 多 Agent 复核可能改答案或编数字 | 旁路复核只校验、不重写原回答；叠加确定性检查；分歧与高风险进入人工确认队列 | `multi_agent.py`、`static/review.html` |
| 合同审查 SOP 复杂且规则多 | 有界工具链：定位合同 → 主子表取数 → 审批流推导 → 11 条确定性规则 → 制度取证 → 报告与 trace | `contract_agent.py` |

---

## 核心能力

- **可追溯四件套**：`metrics.py` 维护 20 个核心指标的口径字典；答案附带口径、来源表、数据截止与执行 SQL，`eval_trace.py` 单独评估可追溯性。
- **NL2SQL 安全护栏**：黑名单词法检查 → `sqlglot` AST 只读校验 → 表/列白名单 → 聚合语义校验 → 强制 LIMIT 与执行超时 → 失败回填重试；支持 6 张合同台账主子表 JOIN。
- **混合检索 RAG**：bge-m3 向量（Qdrant 本地持久化，可回退 FAISS）+ BM25 → RRF → 领域加权 → 轻量重排 → top-4，答案附参考来源与命中原文。
- **审批规则引擎**：审批链由 `approval_rules.py` 确定性推导，不调用 LLM；支持支出类型、金额阈值、单据类型与单位分档。
- **合同审查 Agent**：`contract_agent.py` 完成定位合同 → 主子表取数 → 三阶段审批流推导 → 规则体检（11 条确定性规则）→ 制度取证 → 结构化报告与 trace。
- **多 Agent 复核与人工确认**：可选 DeepSeek Flash 规划/审查 + qwen3:8b/4b 并发交叉复核；分歧、失败或高风险结果进入 `review_queue`，由 `/review.html` 人工确认。
- **幻觉防线**：实体校验、指标校验、RAG 数字落地校验；库外实体或指标明确澄清，不猜测。
- **工程化**：FastAPI 任务队列与轮询、SQLite/MySQL 状态后端、多 worker、RBAC 部门级行过滤、Prometheus 指标、告警、备份恢复、Docker Compose、GitHub Actions。

## 关键指标

> 评测口径：合成演示库 `finance_chatbi` + qwen3:8b + 真实 MySQL。**以下为同库评测结果，不代表跨库泛化能力**；失败题与边界公开，不删题、不改锚点迎合输出。

| 评测 | 结果 |
|---|---|
| 200 题主评测集 · 开卷 155 题 | 95.5% / 97.4%（重复两次） |
| 200 题主评测集 · 闭卷 45 题 | 95.6%（一次性验收，不据此调参） |
| seen / unseen 分栏 | 21 道 seen（开卷 18 + 闭卷 3）；开卷 seen 16/18、unseen 96.4% / 98.5%；闭卷 seen 3/3、unseen 40/42 |
| 零 few-shot 对照 | 149/155 = 96.1%（seen 18/18、unseen 131/137 = 95.6%） |
| 同库新问法 20 题 | 19/20 = 95.0%（失败 1 题为题面歧义，保留不修改） |
| 118 题分层回归集 | 重复三次 94.7% / 98.2% / 94.7%，均值 95.9% |
| 专项评估 | 审批规则 14/14 · 安全层 13/13 · 多轮 4/4 · 合同审查 Agent 8/8 · Spark 6/6 · 可追溯 10/10 · 幻觉压力 20/20 |
| 公开固定评测集（51 题） | qwen3:4b 独立作答 49/51 = 96.1% |
| 检索级指标（20 题） | Hit@1 95% · Hit@3 100% · Hit@5 100% · MRR 0.975 |
| faithfulness（独立 judge） | claim 支持率 0.7143（样本级 4/12）；无独立 judge 时标记 `skipped` |
| pytest 单测 | 552 项（本机实测 551 passed / 1 skipped；67 个测试文件） |
| 并发边界 | 本地单 Agent 20 并发 20/20；云上双 vLLM 20 并发 20/20；60 分钟浸泡 116/116 |

## 架构

交互式全景图：[`docs/architecture-map.html`](docs/architecture-map.html)（离线单文件，浏览器直接打开）。

```
浏览器 static/index.html（轮询 + 排队位次 + SQL/报告卡 + 多 Agent 复核卡 + 审核台）
        │ POST /api/chat → job_id；POST /api/agent/review → job_id；GET /api/job/{id}
FastAPI server.py（中间件 / 健康检查 / 指标 / 任务队列 / 多 worker / 限流）
        │ 状态持久化 state_store.py（SQLite / MySQL：jobs / audit / feedback / review_queue）
        │ MySQL 模式：租约、心跳、Fencing Token、多 worker 线程池、共享检查点
        │
        ├── chat  → LangGraph graph.py（classify 路由）
        │     ├─ rule    审批规则引擎（确定性）
        │     ├─ clarify 泛问澄清 / 实体或指标不存在 → 明确说明
        │     ├─ rag     Qdrant/FAISS + BM25 → RRF → 重排 → LLM + 参考来源
        │     ├─ gen_sql → validate（词法 + AST + 白名单 + 语义）↔ 重试 ≤3 → run_sql → 四件套
        │     └─ chat    闲聊
        │
        ├── agent → contract_agent.run_review（有界工具链）
        │     定位合同 → 主子表取数 → 审批流推导 → 11 条规则体检 → 制度取证 → 报告 + trace
        │
        └── 可选多 Agent 旁路复核（multi_agent.py，默认关闭）
              Planner → Executors(8B + 4B 并发) → 确定性检查 → Reviewer
              → 分歧/失败/高风险 → 人工确认队列

离线：spark_analytics.py（PySpark）读 MySQL 台账表 → spark_contract_metrics / spark_project_summary
外部依赖：MySQL ｜ Ollama（qwen3:8b / qwen3:4b / bge-m3）｜ DeepSeek API（可选）
可选：vLLM 双端点 ｜ Qdrant 本地持久化 / FAISS 回退 ｜ Spark 离线分析
```

状态机 `FinanceState`（17 个字段）：`question / intent / sql / validation / retry_count / answer / source / slots / history / sources / entity_missing / metric_missing / sql_rows / sql_columns / sql_row_count / role / dept`。三层职责边界：**LangGraph 管控制流、LangChain 管能力层、裸 Python 管规则层**。

### 关键设计取舍

| 决策 | 取舍理由 |
|---|---|
| 工作流而非自主 Agent | 财务场景可控性优先：拓扑固定，LLM 只在节点内生成或分类 |
| 意图分类用 LLM 枚举 + 规则兜底 | 小模型置信度校准差，不设置信阈值；明显闲聊规则硬过滤 |
| 混合检索（向量 + BM25 → RRF） | 向量管语义与换问法，BM25 管专名、数字与精确词 |
| 领域加权而非上 cross-encoder | 本机无 GPU；按问句信号词给命中域加权，轻量且可解释 |
| SQL 护栏分语法层与语义层 | 反思重试只在校验失败时触发；语义错必须主动制造失败信号 |
| 提交 job + 轮询 + 队列 | 长请求避免网关超时；模型并发抢算力会雪崩，排队不崩 |
| 审批流走确定性规则引擎 | 金额阈值、支出类型、单据类型是明确规则，不应让 LLM 编造 |
| 合同审查用有界工具编排 | 审查 SOP 明确，数字交给确定性工具，避免小模型自由 ReAct 不稳定 |
| RBAC 在 SQL 层收窄 | 不改表结构，按角色表白名单 + 部门行级条件在 AST 上收窄，默认关闭 |
| 状态存储接口隔离 | 默认 SQLite 单机可跑；切 MySQL 只改存储层，支持多 worker 与共享检查点 |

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

## 测试与评估

pytest 单测 **552 项**（67 个测试文件；本机实测 551 passed / 1 skipped）。

干净环境复现（不调 LLM、不连 MySQL）：

```bash
python -m venv .venv && .venv\Scripts\activate   # Windows；Linux/macOS: source .venv/bin/activate
pip install -r requirements-dev.txt
python scripts/repro_check.py                    # 依赖导入 + pytest 552 项 + check_docs
```

> 建议 Python 3.11–3.13（实测 3.13）。若 Windows 安装 `faiss-cpu` 失败：先 `python -m pip install -U pip`，仍失败则改用 Python 3.11/3.12 或可用的镜像源；`faiss` 仅作为检索回退后端，核心测试不依赖外部服务。

```bash
python -m pytest -q        # 单测 552 项（67 个测试文件）
python evals/eval_harness.py     # 一键回归：pytest + 15 个评估/自检步骤（共 16 步）
python check_docs.py       # 文档数字自检
python verify_bench.py     # 200 题结构与锚点自检（PASS 1839 / FAIL 0）
```

常用评测命令：

```bash
python evals/eval_bench.py --split open        # 200 题主评测集开卷（155 题）
python evals/eval_bench.py --split closed      # 200 题主评测集闭卷（45 题）
python evals/eval_generalization.py --verify   # 泛化集校验：题面零重复 + ref_sql 可执行 + 锚点命中
python evals/eval_generalization.py            # 同库新问法 20 题（单独口径）
$env:CHATBI_FEW_SHOT='0'; python evals/eval_bench.py --split open   # 零 few-shot 对照
python evals/eval_set.py                       # 118 题分层回归集
python evals/eval_trace.py                     # 可追溯评估层（10 条）
python evals/eval_retrieval.py                 # 检索级评估
python evals/eval_approval.py                  # 审批规则引擎（14 题）
python evals/eval_safety.py                    # 安全层（13 项）
python evals/eval_hallucination.py             # 幻觉 / 拒答压力集（20 条）
python evals/eval_agent.py                     # 合同审查 Agent（8 例）
```

共 18 个 `eval_*.py` 评估脚本；`eval_harness.py` 把 pytest 与确定性评估串成一键回归。完整口径、失败题与边界见 [docs/评测与验证.md](docs/评测与验证.md)。

## API 概览

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/chat` | `{question, session_id, role?, dept?}` → `{job_id, status, queue_position}`；空问 400 / 同会话在跑 429 / 队列满 503 |
| POST | `/api/agent/review` | 合同审查 Agent：`{question, session_id}` → 复用 job 轮询，返回审查报告与 trace |
| GET | `/api/job/{id}` | `{status, queue_position?/result?/error?}`；结果持久化，`JOB_TTL` 过期返回 404 |
| POST | `/api/feedback` | `{job_id, session_id, rating(1/-1), comment?}` → 点赞/点踩落库 |
| GET | `/api/review` | 人工确认队列：`status=pending/approved/rejected/all&limit=50` |
| POST | `/api/review/{review_id}/decision` | `{decision:'approved'|'rejected', reviewer?, role?, note?}`；RBAC 开启时仅 `admin`/`finance` 可决定 |
| GET | `/api/metric-aliases` | 科目别名维度：`status=all/mapped/candidate/confirmed` |
| GET | `/api/health` | 依赖探活：MySQL / Ollama / external_llm 与队列长度 |
| GET | `/api/metrics` | 进程计数、反馈/审核统计、告警、RBAC 状态 |
| GET | `/metrics` | Prometheus 文本格式指标 |
| GET | `/api/stats` | 队列与活跃任务概览 |
| GET | `/api/table_sample` | 源表样本：表白名单校验、分页、只看负值行；RBAC 下按表权限与部门过滤 |
| GET | `/api/query_rows` | 按答案 SQL 的 WHERE 条件还原命中明细行；仅单表 SELECT，RBAC 下强制表权限与部门范围 |

可选鉴权：设置 `CHATBI_ACCESS_TOKEN` 后，`/api/*` 需带 `X-Access-Token` 头或 `?token=`。

## 数据与边界

- **合成演示数据**：公司与金额均为虚构，由 `generate_synthetic_data.py` / `generate_ledger_synthetic.py` 固定种子生成；`contract_tb` 100 条、`payment_tb` 7 条、`fin_report_tb` 78 条，合同台账主子表 6 张，schema v2 增量 13 表 + 3 视图。
- 知识语料共 **118 段**：制度语料（共 118 段）= 财务口径与业务规则 22 段 + 脱敏行业扩展 15 段 + 项目云手册摘要 81 段；本机默认 Qdrant 本地持久化索引，仓库附带 FAISS 索引作基线/回退。
- **公开真实数据**：SEC FSDS / submissions / companyfacts 与 USAspending 归档（约 9.99 GiB、3.54 亿条原始记录）用于清洗标注、数据画像与 Spark 规模验证，采集目录在仓库外、不进 Git，也不进入在线问答链路。
- **合规边界**：仓库不含真实企业数据与客户名称；公开美国数据不冒充中国企业合同/付款数据；规则预标注不是人工金标。

**已知边界（上线前待办）**：已完成多租户 / IDOR 资源归属、多 Agent 数据出网硬门禁、容器非 root / 只读 / 降权与去 `docker.sock`、索引原子写 / 写锁 / 受限反序列化 / 哈希校验、多 Agent 数字真值校验 / 熔断半开 / 墙钟超时、0 行换表仅限已付语境并标记需人工确认、`_SQL_CACHE` LRU 与失效、faithfulness 发布门禁公开（当前 0.7143 / 4/12 未达阈值）。仍待真实部署环境处理：合同规则盲区、MySQL 毒丸任务、`.env.prod` 拆分、TLS/HSTS 实际启用；跨库零 few-shot 泛化未做。详见 [docs/上线前待办.md](docs/上线前待办.md)。

## 项目结构

```
chatbi/
├── graph.py                  # LangGraph 主图：路由 / 澄清 / 审批规则 / NL2SQL 护栏 / 混合检索 RAG / 记忆
├── metrics.py                # 指标口径字典：20 个核心指标 + 可追溯四件套
├── approval_rules.py         # 审批流规则引擎（确定性）
├── contract_agent.py         # 合同审查 Agent：工具链 + 审批流 + 11 条确定性规则 + 取证 + 报告
├── multi_agent.py            # 多 Agent 复核：规划 → 执行复核（8B+4B）→ 最终审查 → 人工确认
├── spark_analytics.py        # Spark SQL 离线分析：合同指标宽表 + 项目汇总
├── server.py                 # FastAPI 网关：中间件 / 健康检查 / 指标 / 任务队列 / 多 worker
├── state_store.py            # 状态持久层：SQLite / MySQL（jobs / audit / feedback / review_queue）
├── checkpoint_store.py       # LangGraph 检查点持久化（SQLite / MySQL）
├── security.py               # PII 脱敏 + 输出安全过滤 + RBAC（表权限 / 部门行级过滤）
├── alerting.py / scheduler.py
├── vector_store.py / reranker.py / qdrant_index.py / build_index.py
├── rag_corpus.py / rag_corpus_ext.py / rag_corpus_pdf.py   # 118 段语料
├── rag_policy.py / finance_rules.py
├── load_data.py / generate_synthetic_data.py / generate_ledger_synthetic.py
├── preflight.py              # 上线前自检
├── evals/                    # 评测与自检脚本：18 个 eval_*.py + bench_v2* + probe_rag_v2
├── verify_bench.py           # 200 题结构与锚点自检
├── check_docs.py             # 文档数字自检
├── static/index.html         # 前端主界面
├── static/review.html        # 人工确认审核台
├── tests/                    # pytest 单测 552 项（67 个文件）
├── scripts/                  # 数据/知识治理、部署冒烟、压测、备份恢复、公开评测
├── knowledge_assets/         # 知识资产清单与指纹
├── eval_reports/             # 评测报告与证据
├── docs/                     # 项目文档（见下方文档导航）
├── synthetic/                # 合成数据 CSV
├── rag_index/                # FAISS 索引（入库，基线/回退）
├── rag_index_qdrant/         # Qdrant 本地持久化索引（本地生成，不入 Git）
├── data/                     # 运行时状态库（不入库）
├── Dockerfile / docker-compose.yml
├── .github/workflows/ci.yml  # GitHub Actions：pytest + 确定性评估 + check_docs
└── requirements.txt / requirements-dev.txt / .env.example / LICENSE
```

## 文档

| 文档 | 内容 |
|---|---|
| [docs/README.md](docs/README.md) | 文档导航 |
| [docs/项目概述.md](docs/项目概述.md) | 项目定位、能力概览、技术栈与设计原则 |
| [docs/架构与设计.md](docs/架构与设计.md) | 架构图、状态机、关键模块与设计取舍 |
| [docs/评测与验证.md](docs/评测与验证.md) | 评测方法、数据集、结果、失败题与口径说明 |
| [docs/部署与运维.md](docs/部署与运维.md) | 本地/多 worker/云上部署、配置、监控与运维 |
| [docs/数据与合规边界.md](docs/数据与合规边界.md) | 数据来源、合成数据、语料与合规边界 |
| [docs/需求与设计依据.md](docs/需求与设计依据.md) | 调研方法、痛点与设计对应关系 |
| [docs/上线前待办.md](docs/上线前待办.md) | 上线前优先级与已知边界 |

## License

MIT © 2026 李世舟
