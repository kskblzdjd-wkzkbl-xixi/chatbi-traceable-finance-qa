# AGENTS.md · 项目使用说明书

> 面向接手或审查本项目的 AI 工程师。先读完本文件，再按需读 `README.md` 与 `docs/`。

## 0. 阅读顺序

1. `AGENTS.md`（本文件）
2. `README.md`（项目概览、关键指标、快速开始）
3. `docs/架构与设计.md`
4. `docs/评测与验证.md`
5. `docs/部署与运维.md`
6. `docs/数据与合规边界.md`
7. `docs/需求与设计依据.md`
8. `docs/上线前待办.md`
9. `docs/architecture-map.html`（离线交互式架构图）

## 1. 项目是什么

**CHATBI = 可追溯的财务问答系统**：NL2SQL（MySQL）+ RAG 制度问答 + 审批规则引擎 + 多轮追问 + 合同审查 Agent + 安全护栏。定位是**本地闭环验收 + 云上 vLLM 双模型验证版**，不是生产多租户上线版本。

三层分工：**LangGraph 管控制流 / LangChain 管能力层 / 裸 Python 管规则层**。

| 文件 | 职责 | 改动注意 |
|---|---|---|
| `graph.py` | LangGraph 主图：路由 / 澄清 / NL2SQL 护栏 / 混合检索 RAG / 多轮状态 | 护栏改动必须补负向用例（`tests/test_sql_guard_ast.py` 等） |
| `server.py` | FastAPI：`/api/chat`、`/api/agent/review`、`/api/job/{id}`、`/api/health`、`/api/query_rows`、审核台 `/review.html` | 入口身份校验、RBAC、AST 改写、参数化绑定 |
| `security.py` | 表级/行级 RBAC（fail-closed）、部门条件幂等 | 不要引入 fail-open 分支 |
| `state_store.py` | 任务队列、Fencing Token、租约回收、MySQL/SQLite 状态后端 | 条件更新、断连重试、`BaseException` 回滚 |
| `multi_agent.py` | 旁路复核闸门（只判 `pass/flag/uncertain`，不重写 SQL、不重新执行）；默认关闭 | 不进准确率评测链路；开启前看 `docs/上线前待办.md` |
| `contract_agent.py` | 合同审查 Agent（确定性报告为主，`CHATBI_AGENT_LLM=0`） | 部门范围隔离，找不到不枚举全公司项目名 |
| `schema_index.py` | schema linking：候选表缩减、`TABLE_DOCS` 字典 | 表/列白名单与 `graph.py` 同步 |
| `metrics.py` | 20 个核心指标口径字典 + 公开指标 + 可追溯四件套 | 口径改动会影响锚点与评测 |
| `approval_rules.py` / `finance_rules.py` | 审批规则引擎、清洗/标注/口径规则源 | 规则与测试同步 |
| `rag_corpus*.py` / `rag_policy.py` / `vector_store.py` / `qdrant_index.py` / `reranker.py` | 118 段语料、双路召回 + RRF + 重排、Qdrant/FAISS 后端 | 语料变更需重建索引 |
| `static/` | 前端 `index.html`、`review.html` 等 | 改前端跑 `smoke_ui.py` |
| `deploy/`、`docker-compose*.yml`、`Dockerfile` | 部署模板（Nginx 剥头、Basic Auth、TLS/HSTS、可观测性） | 不要削弱鉴权与剥离头 |
| `evals/eval_*.py`、`evals/bench_v2*.py`、`verify_bench.py`、`check_docs.py` | 评测与自检（评测脚本集中在 `evals/`） | **判分与锚点不可为了分数改动** |
| `synthetic/*.csv`、`load_data.py` | 合成数据源与灌库 | 改 CSV 必须重跑 `python load_data.py` |

## 2. 上手

前置：Python 3.11+（实测 3.13）、MySQL 8+、Ollama 运行中（`qwen3:8b`、`qwen3:4b`、`bge-m3`）；Spark 仅可选。

```bash
git clone https://github.com/kskblzdjd-wkzkbl-xixi/chatbi-traceable-finance-qa.git chatbi
cd chatbi
pip install -r requirements.txt
pip install -r requirements-dev.txt
cp .env.example .env
ollama pull qwen3:8b && ollama pull qwen3:4b && ollama pull bge-m3
python load_data.py
python build_index.py --backend qdrant
python preflight.py
python server.py
```

打开 `http://127.0.0.1:8000`；审核台 `http://127.0.0.1:8000/review.html`。

## 3. 常用命令

```bash
python -m pytest -q                 # 单测 552 项（67 个测试文件；实测 551 passed / 1 skipped）
python check_docs.py                # 文档数字自检（不调 LLM、不连 MySQL）
python verify_bench.py              # 200 题结构与锚点自检（PASS 1839 / FAIL 0）
python evals/eval_bench.py --split open   # 200 题开卷（155）
python evals/eval_bench.py --split closed # 200 题闭卷（45，一次性验收）
python evals/eval_generalization.py --verify  # 泛化集校验
python evals/eval_generalization.py           # 同库新问法 20 题（单独口径）
python evals/eval_set.py                  # 118 题分层回归集
python evals/eval_set.py --baseline       # 20 条 Golden Set
python evals/eval_harness.py              # 一键回归：pytest + 15 个评估/自检（共 16 步）
python evals/eval_retrieval.py            # Hit@K / MRR
python evals/eval_faithfulness.py         # faithfulness（独立 judge）
python evals/eval_hallucination.py        # 幻觉 / 拒答 20 条
python evals/eval_safety.py               # 安全 13 项
python evals/eval_approval.py             # 审批规则 14 题
python evals/eval_agent.py                # 合同审查 Agent 8 例
python evals/eval_trace.py                # 可追溯评估层 10 条
python smoke_ui.py                  # 前端冒烟（需本机服务 + Edge）
```

零 few-shot 对照（PowerShell）：

```powershell
$env:CHATBI_FEW_SHOT='0'; python evals/eval_bench.py --split open
```

## 4. 评测口径与红线

1. **不改锚点、不改判分迎合输出**；不为分数加规则。
2. **不隐藏失败题**；失败题公开并分诊（模型错 / 锚点错 / 判分错 / 环境错 / 抖动）。
3. **不混用口径**：200 题主评测集、118 题回归集、泛化对照、专项集、公开评测集分开报。
4. **同库不等于泛化**：主评测集基于合成演示库，对外不声称跨库泛化能力；换库前重建锚点并重跑。
5. **不把公开数据说成在线问答数据**。
6. **不伪造未运行的结果**；数字先跑命令验证再落笔。
7. **不削弱安全**：RBAC fail-closed、AST 白名单、参数化、入口鉴权、Nginx 剥头。
8. **不提交密钥/大文件**：`.env`、`raw/`、`rag_index_qdrant/`、`data/`、大备份 SQL。
9. 改 `synthetic/*.csv` 必须重跑 `python load_data.py`。
10. 提交前必须 `pytest` 与 `check_docs.py` 通过。

## 5. 交付格式

完成改动后给出：

1. 改动清单：文件 + 行号 + 动机 + 风险 + 回滚方式；新增/修改的测试。
2. 命令结果：`pytest`、`check_docs.py`、`verify_bench.py` 实际输出摘要。
3. 评测报告：路径 + 口径头 + 失败题与分诊（如涉及评测）。
4. 文档同步：README / docs 改了哪几处，数字是否 `check_docs` 一致。
5. 未做/没把握的：明确列出，不隐瞒。
6. Git：提交信息写清动机、风险与回滚方式。
