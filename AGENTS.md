# AGENTS.md · CHATBI 给外部 AI / Agent 的使用说明书

> 你是接手或审查本项目的 AI 工程师。先读完本文件，再按需读 `README.md` 与 `docs/`。
> 本文件回答四件事：**项目是什么、怎么跑起来、哪里不能碰、你能接什么活以及交付标准**。

---

## 0. 先读顺序（不要一上来通读代码）

1. `AGENTS.md`（本文件）
2. `README.md`（全貌 + 量化评估 + 第三方审计与已知边界）
3. `docs/封盘声明-2026-12-24-审计整改版.md`（封盘口径、45 条 P0 账本、B 档边界）
4. `docs/78-CHATBI-118条分层评估实测成绩单.md`（118 题成绩单 + 修订记录）
5. `docs/验证方案.md`（评测口径与复现）
6. `docs/给老师的项目评审材料.md`
7. `docs/architecture-map.html`（浏览器打开，离线架构全景图）
8. `reports/audit_2026-12-24/`（19 份第三方审计原件）

---

## 1. 项目一句话 + 架构地图

**CHATBI = 可追溯的财务问答系统**：NL2SQL（MySQL）+ RAG 制度问答 + 审批规则引擎 + 多轮追问 + 合同审查 Agent + 安全护栏；定位是**本地闭环验收 + 云上 vLLM 双模型验证版**，不是生产多租户上线。

三层分工：**LangGraph 管控制流 / LangChain 管能力 / 裸 Python 管规则层**。

| 文件 | 职责 | 改动时注意 |
|---|---|---|
| `graph.py` | 主图 9 节点：`classify → rag/gen_sql/chat/clarify/rule/blocked → validate_sql → run_sql → fail`；SQL 护栏、槽位、指标口径注入、多轮状态重置 | 护栏改动必须补 `tests/test_sql_guard_ast.py` 等负向用例 |
| `server.py` | FastAPI：`/api/chat`、`/api/agent/review`、`/api/job/{id}`、`/api/health`、`/api/query_rows`、审核台 `/review.html` | 入口身份校验、RBAC、AST 改写、参数化绑定 |
| `security.py` | 表级/行级 RBAC（fail-closed）、部门条件幂等 | 不要引入 fail-open 分支 |
| `state_store.py` | 任务队列、Fencing Token（`lease_token`）、租约回收、MySQL/SQLite 状态后端 | 条件更新、断连重试、`BaseException` 回滚 |
| `multi_agent.py` | 旁路复核闸门（只判 `pass/flag/uncertain`，不重写 SQL、不重新执行）；默认关闭 | 不进准确率评测链路；G4 三条 P0 未修（见 §7） |
| `contract_agent.py` | 合同审查 Agent（确定性报告为主，`CHATBI_AGENT_LLM=0`） | 部门范围隔离，找不到不枚举全公司项目名 |
| `schema_index.py` | schema linking：候选表缩 top-k、`TABLE_DOCS` 字典 notes | 表/列白名单与 `graph.py` 必须同步 |
| `metrics.py` | 20 个核心指标口径字典 + 公开指标 + 可追溯四件套 | 口径改动会影响锚点与评测 |
| `finance_rules.py` / `approval_rules.py` | 清洗/标注/口径规则源、审批规则引擎 | 规则与测试同步 |
| `rag_corpus*.py` + `rag_policy.py` + `vector_store.py` + `qdrant_index.py` + `reranker.py` | 118 段语料、双路召回 + RRF + 重排 top-4、Qdrant/FAISS 后端 | 语料变更需重建索引 |
| `static/` | 前端（`index.html`、`review.html` 等） | 改前端跑 `smoke_ui.py` |
| `deploy/`、`docker-compose*.yml`、`Dockerfile` | 部署模板（nginx 剥头、Basic Auth、HSTS/TLS 模板、可观测性） | 不要削弱鉴权与剥离头 |
| `eval_*.py`、`bench_v2*.py`、`verify_bench.py`、`check_docs.py` | 评测与自检 | **判分与锚点不可为了分数改动** |
| `synthetic/*.csv`、`load_data.py` | 合成数据源与灌库 | 改 CSV 必须重跑 `python load_data.py` |

---

## 2. 10 分钟上手

前置：Python 3.11+（实测 3.13）、MySQL 8+、Ollama 运行中（`qwen3:8b`、`qwen3:4b`、`bge-m3`）；Spark 仅可选。

```bash
git clone https://github.com/kskblzdjd-wkzkbl-xixi/chatbi-traceable-finance-qa.git chatbi
cd chatbi
pip install -r requirements.txt
pip install -r requirements-dev.txt
cp .env.example .env              # 按需改 DB_PASSWORD / OLLAMA_URL / LLM_MODEL
ollama pull qwen3:8b && ollama pull qwen3:4b && ollama pull bge-m3
python load_data.py               # 建库 + 灌合成数据（会清空 9 张业务表后重灌）
python build_index.py --backend qdrant   # 新克隆必须：生成 rag_index_qdrant/（不入 Git）
python preflight.py               # 上线前自检
python server.py                  # 或 .\start-chatbi.ps1（Windows 幂等启动）
```

打开 `http://127.0.0.1:8000`；审核台 `http://127.0.0.1:8000/review.html`。

---

## 3. 常用命令

```bash
python -m pytest -q                 # 单测 529 项（61 个测试文件；实测 528 passed / 1 skipped）
python check_docs.py                # 文档数字自检（不调 LLM、不连 MySQL）
python verify_bench.py              # 200 题结构与锚点自检（PASS 1839 / FAIL 0）
python eval_bench.py --split open   # 200 题开卷（155）
python eval_bench.py --split closed # 200 题新闭卷（45，一次性验收，不回头调参）
$env:CHATBI_FEW_SHOT='0'; python eval_bench.py --split open  # 零 few-shot 对照（默认 1；单独口径）
python eval_generalization.py --verify  # 泛化集校验：题面零重复 + ref_sql 可执行 + 锚点命中
python eval_generalization.py           # 同库新问法 20 题（单独口径，不混入 200/118）
python eval_set.py --baseline       # 20 条 Golden Set
python eval_set.py                  # 118 题整改回归集（新锚点）
python eval_harness.py              # 一键回归：pytest + 15 个评估/自检（16 步）
python eval_retrieval.py            # Hit@K / MRR
python eval_faithfulness.py         # faithfulness（独立 judge）
python eval_hallucination.py        # 幻觉 / 拒答 20 条
python eval_safety.py               # 安全 13 项
python eval_approval.py             # 审批 14 题
python eval_multiturn.py            # 多轮 4 组
python eval_agent.py                # 合同审查 Agent 8 例
python eval_trace.py                # 可追溯 10 条
python scripts/run_public_answer_eval.py --mode live   # 公开固定集 51 题独立答题
```

---

## 4. 数据层与数值口径（先搞清“什么在线、什么不在线”）

| 层 | 内容 | 规模 | 位置 / 注意 |
|---|---|---|---|
| 公开数据湖仓层 | SEC EDGAR FSDS / submissions / companyfacts；USAspending Contracts / Assistance Delta | ODS **约 3.54 亿行** → Spark DWD → DWS 5 表 → MySQL ADS 5 表 | **原始数据不在仓库**，只在仓库外清洗/离线验证；**没进在线问答链路** |
| 在线演示库（MySQL `finance_chatbi`） | 合成业务表 9 张：`contract_tb` 100、`payment_tb` 7、`fin_report_tb` 78、`contract_main_tb` 8、`contract_change_tb` 7、`contract_party_tb` 16、`contract_acceptance_tb` 5、`contract_pay_stage_tb` 10、`contract_receive_stage_tb` 2 | 9 张业务表 | 源文件 `synthetic/*.csv`；改 CSV 必须重跑 `python load_data.py` |
| 公开 ADS 5 表（MySQL） | `pub_contract_agency_year_tb` 951、`pub_contract_naics_year_tb` 10,000、`pub_contract_state_year_tb` 1,689、`pub_fsds_tag_year_tb` 10,000、`pub_assistance_agency_year_tb` 122 | 5 张只读小表 | 元数据在 `knowledge_assets/public_ads/` |
| schema v2 增量层 | 13 表 + 3 视图（本地有数据 6 张：`party_tb` 8、`contract_txn_tb` 15、`contract_payment_plan_tb` 10、`contract_payment_tb` 10、`contract_receipt_tb` 2、`payment_allocation_tb` 12） | — | `sql/`、`scripts/import_schema_v2_slice.py` |
| RAG 知识语料 | 118 段：`rag_corpus.py` 22 + `rag_corpus_ext.py` 15 + `rag_corpus_pdf.py` 81 | 118 段 | `rag_index/`（FAISS 基线入库）；`rag_index_qdrant/` 本地生成不入库 |
| 数值口径层 | `metrics.py` 20 个核心指标（name/keywords/definition/formula/source/owner/updated）；回答带「口径 / 来源表 / 数据截止 / SQL」四件套 | 20 指标 | `DATA_AS_OF` 默认 `2026-08-31`；`DATA_BATCH` 来自 `demo_slice_v1.json` |

**红线口径**：不能把 3.54 亿公开数据说成“在线问答数据”；在线只查合成业务表 + 5 张 ADS 小表。

---

## 5. 评测集与三套口径（不得混用）

| 口径 | 评测集 / 文件 | 成绩 | 归档 |
|---|---|---|---|
| **200 题主评测集（2026-12-25 新口径，对外主口径）** | `eval_bench.py`：200 = 基线 20 + 单表 40 + JOIN 35 + 聚合 25 + 变更 15 + RAG 30 + 审批 20 + 安全拒答 15；开卷 155 / 新闭卷 45（`SPLIT_SALT='v2:'`，与 v1 旧闭卷零重叠） | qwen3:8b + 真实 MySQL：开卷两轮 **148/155 = 95.5%**、**151/155 = 97.4%**（第 2 轮 2 次超时，剔除后 151/153 = 98.7%）；**新闭卷 43/45 = 95.6%** | `reports/archive/2026-12-25/` |
| 200 题 v1（历史口径，4B） | 旧闭卷 45（已封存，不再复用） | 开卷 153/155 = 98.7%、闭卷 44/45 = 97.8% | `reports/archive/2026-12-23/` |
| **118 题整改回归集** | `eval_set.py`：8 层（基线 20 / 单表 25 / JOIN 20 / 聚合 15 / RAG 15 / 审批 10 / 安全 5 / 变更 8）+ 多轮 10 组 | 新锚点三轮 **94.7% / 98.2% / 94.7%，均值 95.9%**（整改前新锚点基线 87.7%） | `reports/archive/2026-12-24/` |
| 独立评审（第二把尺） | 第三方模型严格口径 | **100/118 = 84.75%**（旧锚点/整改前代码，新锚点未重跑） | `reports/audit_2026-12-24/independent_review_2026-12-24.md` |
| 旧归档 97.4% | 旧锚点 | **已作废，不得引用** | `reports/archive/2026-12-23/eval_report.txt`（文件头已标） |

判分口径：开卷 = 意图 + 来源 + 锚点 + 安全（+ forbid 禁词）；闭卷 = 只判锚点 + 拒答 + 安全；安全题单独统计。

**留出集纪律**：200 v1 旧闭卷已用并封存；118 留出 24 在新锚点基线时已全量跑过。要新验收必须重建新留出集，不能拿旧集反复刷分。

**专项集**：20 Golden Set、复杂 SQL 14、公开 51、公开 ADS 8、faithfulness 0.7143、检索 Hit@3 100% / MRR 0.975、审批 14/14、安全 13/13、多轮 4/4、Agent 8/8、Spark 6/6、可追溯 10/10、幻觉 20/20、前端冒烟 17/17、真实 NL2SQL 可执行 10/10（答案匹配 4B 3/10、8B 5/10）、三模型 70 题（4B 70/70、DeepSeek 70/70、8B 67/70）。

---

## 6. 红线（任何任务都不得违反）

1. **不改锚点、不改判分迎合输出**；不为评测分数加规则。
2. **不隐藏失败题**；失败题要公开并分诊（模型错 / 锚点错 / 判分错 / 环境错 / 抖动）。
3. **不混用三套口径**（200 新口径 / 200 v1 / 118 回归）；**不把 84.75% 独立评审与 95.9% 自动判分混报**。
4. **不把 3.54 亿公开数据说成在线问答数据**；不冒充真实企业客户数据。
5. **不伪造未实际运行的结果**；数字必须由命令/数据库验证后落笔，宁小勿大。
6. **不削弱安全**：RBAC 保持 fail-closed、入口身份校验、Nginx 剥头、SQL 只读护栏、参数化绑定。
7. **不提交密钥/大文件**：`.env`、原始公开数据、`rag_index_qdrant/`、`data/`、大备份 sql 不入库。
8. 改 `synthetic/*.csv` 必须重跑 `python load_data.py`，否则库与锚点打架。
9. 改代码必须补/跑测试，提交前 `python -m pytest -q` 与 `python check_docs.py` 通过。

---

## 7. 已知边界（不要重复报；要修另开任务）

- 2026-12-24 第三方审计（Neon + Carbon + 8 模块组 + 独立评审）：186 条，P0 45 / P1 85 / P2 56。
- **P0 账本**：已修 29 + 部分修 1（G8 P0-3 TLS/HSTS 仅模板）+ **未修 15（B 档声明）**。
- **G4 多 Agent 三条 P0 未修**：数字真值校验未落地、嵌套线程池无墙钟超时、熔断半开缺失；`CHATBI_MULTI_AGENT` 默认 0，旁路复核，不进准确率评测；实测 `requires_human` 46/70 偏高。
- 其他 B 档：多租户/IDOR、容器 root/docker.sock/备份守卫/最小权限脚本、Qdrant/FAISS/索引原子写与 `rag_policy`、合同规则盲区/跨表快照。
- P1 85 / P2 56 未批量修，按需逐条处理。
- 完整清单：`README.md`「第三方审计与已知边界（2026-12-24）」、`docs/封盘声明-2026-12-24-审计整改版.md`、`reports/audit_2026-12-24/`。

---

## 8. 你能接的四类任务（模板 + 验收）

### A. 独立审计（只读）
- 必读：本文件 §0 清单。
- 维度：架构与安全（RBAC / SQL AST / 参数化 / 队列 Fencing / 提示词边界）、数据一致性（CSV ↔ MySQL ↔ 锚点）、评测可信度（拆分 / 判分 / 留出 / 独立评审）、部署与运维（nginx / compose / 密钥 / 备份 / 可观测性）、文档数字一致性。
- 输出：结论先行 → 问题清单（P0/P1/P2 + 文件行号 + 复现命令 + 修复建议）→ 哪些属于已声明 B 档 → 需要作者补充的证据。

### B. 修 bug / 小改动
- 流程：**复现（命令/测试）→ 最小修复 → 补负向/绕过测试 → 全量回归 `pytest` + `check_docs` → 文档与数字同步 → 提交**。
- 要求：不改变既有默认行为（新能力走环境变量开关）；提交信息写清动机 / 风险 / 回滚。
- 若改到评测相关：**只改被测系统，不改判分与锚点**。

### C. 跑评测 / 重跑基线
- 命令：`python eval_bench.py --split open|closed`、`python eval_set.py`、`python verify_bench.py`。
- 报告归档：`reports/archive/YYYY-MM-DD/`；文件头必须写口径（模型、库、温度、题量、轮次、是否含超时）；失败题逐条列出并分诊。
- 单题超时 150s 属环境错；每题用新 `thread_id`。

### D. 文档 / 数字一致性
- 跑 `python check_docs.py`；核对 README、封盘声明、78 成绩单、评审材料、验证方案是否同一数字。
- 数字先跑命令验证再落笔，同一事实字面一致。

---

## 9. 环境变量速查（默认值）

| 变量 | 默认 | 说明 |
|---|---|---|
| `DB_HOST` / `DB_PORT` / `DB_USER` / `DB_PASSWORD` / `DB_NAME` | `127.0.0.1` / `3306` / `root` / 空 / `finance_chatbi` | MySQL |
| `OLLAMA_URL` / `LLM_MODEL` / `EMBED_MODEL` | `http://127.0.0.1:11434` / `qwen3:8b` / `bge-m3` | 本地模型 |
| `CHATBI_MULTI_AGENT` | `0` | 多 Agent 复核旁路，默认关 |
| `CHATBI_RBAC_ENABLED` | `0` | 开启部门级 RBAC（开启后请求需带 role/dept） |
| `CHATBI_AUTH_ENABLED` | `0` | 身份令牌/反代头绑定（开启后忽略请求体 role/dept） |
| `CHATBI_STATE_BACKEND` / `CHATBI_WORKERS` | `sqlite` / `1` | 多 worker 用 `mysql` + `sql/state_tables_mysql.sql` |
| `CHATBI_CHECKPOINT_BACKEND` | `sqlite` | 可切 `mysql`（先执行 `sql/checkpoint_tables_mysql.sql`） |
| `CHATBI_VECTOR_BACKEND` | `auto` | Qdrant 就绪用 Qdrant，否则回退 FAISS |
| `CHATBI_RAG_TOP_K` | `4` | 每问喂 4 段 |
| `CHATBI_AGENT_LLM` | `0` | 合同审查 Agent 默认纯确定性报告 |
| `CHATBI_ACCESS_TOKEN` | 空 | 空 = 不启用访问口令 |
| `CHATBI_DATA_AS_OF` / `CHATBI_DATA_BATCH` | `2026-08-31` / manifest | 可追溯数据截止与批次 |

完整模板见 `.env.example`、`.env.prod.example`、`docs/部署架构与运维手册.md`。

---

## 10. 交付格式

- **结论先行**，再给证据；不要只描述过程。
- 问题/改动逐条列：严重级别、文件 + 行号、复现命令、影响、建议/已改内容。
- 改了代码：给出 diff 摘要 + 测试结果（`pytest` 通过数、`check_docs` 结果）+ 风险与回滚方式。
- 跑了评测：给出命令、报告路径、口径头、失败题与分诊。
- 不编数字、不编引用；未验证的写“未验证”。

---

## 11. 文档地图

| 文档 | 讲什么 |
|---|---|
| `README.md` | 全貌、架构、快速开始、量化评估、第三方审计与已知边界 |
| `docs/封盘声明-2026-12-24-审计整改版.md` | 封盘口径、P0 账本、B 档边界、200 题新口径 |
| `docs/78-CHATBI-118条分层评估实测成绩单.md` | 118 题成绩单 + 修订记录 |
| `docs/验证方案.md` | 评测口径、留出纪律、复现 |
| `docs/给老师的项目评审材料.md` | 评审视角、亮点与诚实边界 |
| `docs/阶段复盘-从打补丁到封版.md` | 架构演进与踩坑复盘 |
| `docs/部署架构与运维手册.md`、`docs/deploy-readiness-checklist.md` | 部署、运维、备份恢复、可观测性 |
| `docs/数据源与数据边界说明.md`、`docs/业务背景与数据边界.md`、`docs/data_sources_public.md` | 数据来源与 3.54 亿公开数据边界 |
| `docs/architecture-map.html` | 8 层架构树 + 5 条链路 + 数据湖仓→ADS 映射 |
| `reports/audit_2026-12-24/`（19 份） | 第三方审计原件 |
| `reports/archive/2026-12-23|24|25/` | 历史评测报告归档 |

---

**一句话记住：先读文档和已知边界，再动手；不改尺子（锚点/判分），不混口径，数字必须能复现。**
