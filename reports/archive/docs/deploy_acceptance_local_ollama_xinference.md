# 本地闭环验收报告：Ollama 双模型 + Xinference bge-m3 + DeepSeek（2026-12-22）

> 证据目录：`eval_reports/deploy_acceptance/local_ollama_xinference_20261222/`
> 结论：本地临时实例 8015 上完成 **Ollama 双模型（`qwen3:8b` + `qwen3:4b`）+ DeepSeek Flash（Planner/Supervisor）+ Xinference `bge-m3`（CPU）+ 本地 Qdrant + SQLite 单 worker** 的业务闭环验收：Xinference 重编码全量重建 118 块并复跑检索评测；SQL 多 Agent 返回 `2402.49` 且 8B/4B/Supervisor 均 `pass`，`requires_human=true`、`review_id=1`；RAG 返回 4 条来源且 `verdict=pass`、`review_id=2`；人工审核 `POST /api/review/1/decision` 批准 HTTP 200，状态 `pending→approved` 与 `review_events` 审计事件落库。该闭环证明“本地可运行、可复现、可人工确认”，**不等于**目标架构“双 vLLM + Xinference 同时常驻”验收。

## 1. 架构与运行环境

| 项 | 本轮取值 | 证据/说明 |
|---|---|---|
| CHATBI 实例 | `http://127.0.0.1:8015`，临时验收实例，SQLite 单 worker | 验证完成后可按需停止；Ollama 模型保留 |
| 主 LLM | Ollama `qwen3:8b` | `llm=ok` |
| 多 Agent 执行/复核 | `ollama/qwen3:8b` + `ollama/qwen3:4b` | 两个本地执行/复核模型 |
| 多 Agent Planner / Supervisor | `openai/deepseek-flash`（DeepSeek Flash API） | 规划与最终审查 |
| Embedding | Xinference `bge-m3`（CPU，`http://127.0.0.1:9997/v1`，1024 维，`EMBED_TIMEOUT_SECONDS=300`） | `embedding=ok`；Ollama `bge-m3:latest` 仅保留作旧基线与回退 |
| 向量索引 | 本地 Qdrant 目录 `rag_index_qdrant`，由 Xinference 重编码后全量重建为 118 块 | 见第 2 节 |
| 状态库 | SQLite 单 worker，证据目录内 `state.sqlite`（运行时产物，不提交） | `state_backend=sqlite` |
| `/api/health` 快照 | `status=ok`、`version=2.0.0`、`checks={mysql:ok, llm:ok, embedding:ok}`、`queue_len=0`、`state_backend=sqlite` | `health.json`；`mysql=ok` 为业务库只读探活，不代表状态库走 MySQL |
| 本机硬件边界 | 12GB 显存 / WSL 约 7.3GB 内存 / 主机约 15GB 内存 | 双 vLLM + Xinference 同时常驻放不下；完整目标留待 24GB 显存 / 32GB 内存服务器验收 |

## 2. 索引重建与检索评测

| 步骤 | 命令 | 结果 |
|---|---|---|
| 预检（dry-run） | `python scripts/update_kb.py` | `mode=full`，`fallback=embed_provider 变化`，语料 `chunks=118` |
| 全量重建 | `python scripts/update_kb.py --apply --backend qdrant` | `mode=full`，`added=118`，`embedded=118`，`embedding_calls=1`，检索探针 PASS |
| 检索评测 | `python eval_retrieval.py` | 见下表 |

| 指标 | 结果 |
|---|---|
| Hit@1 | **19/20 = 95.0%** |
| Hit@3 | **20/20 = 100.0%** |
| Hit@5 | **20/20 = 100.0%** |
| MRR | **0.975** |
| Recall@5 | **100.0%** |

注意事项：

- 本轮语料实际为 **118 块**；此前 Xinference 独立验收中的 **131 块**是另一轮临时索引口径（临时 Qdrant 目录），两个数字不能混用或当成同一索引。
- 重建本地 Qdrant 索引前需先停止占用 `rag_index_qdrant` 的旧实例：本次旧 8000 实例持有 `qdrant_data` 锁，首次 `update_kb --apply` 失败，停止后重跑成功。
- `embed_provider` 变化会触发 full rebuild，本轮按预期全量重编码，未复用旧 Ollama 向量。

## 3. SQL 多 Agent 审核闭环

- 问题：`2026年二季度服务类收款合同税额合计多少？`
- 任务：job `25a1a5e4fd10`，session `local_closure_sql`
- 结果：`answer=2402.49`，`intent=sql`，`source=SQL查询 1 行`，`db_row_count=1`
- SQL：`SELECT SUM(tax_amount) FROM contract_tb WHERE source_month = '2026Q2' AND contract_type='服务'`
- 数据口径：metric=税额、`source_table=contract_tb`、`data_batch=sqlslice-afe2474b49fb`

| 角色 | 模型 | 结论 |
|---|---|---|
| Planner | `openai/deepseek-flash` | 规划 4 步（sql_generator / rag_retriever / verifier_models / human_review），`planner_source=llm` |
| 执行/复核 1 | `ollama/qwen3:8b` | `pass`（数字 2402.49 与 SQL 执行结果一致，分类/季度条件匹配） |
| 执行/复核 2 | `ollama/qwen3:4b` | `pass`（数字与 `db_rows` 一致） |
| Supervisor | `openai/deepseek-flash` | `pass`（数字一致、口径与确定性检查通过、无分歧） |

- 聚合结论：`verdict=pass`、`consensus=pass`、`deterministic_pass=true`、`reason=规划-执行-审查一致通过（第 1 轮）`。
- 确定性检查：`answer_present` / `source_present` / `sql_present` / `db_execution_truth` 全部通过；`human_confirmation` 未通过表示“高风险/关键数字需要用户确认”，不是复核失败。
- 人工确认：`requires_human=true`、`review_id=1` 入队；人工批准前 `status=pending`、`meta_json.human_confirmation=pending`。
- 证据：`sql_multi_agent_result.json`。

> **与历史双 vLLM 验收的边界（不得混写）**：本地 8015 的 `review_id=1` 在本轮是 `verdict=pass`（Ollama 8B/4B 与 DeepSeek Supervisor 均 pass、确定性检查通过，仅 `requires_human=true`）。历史目录 `eval_reports/deploy_acceptance/real_dual_vllm_multi_agent_20261222/` 是另一轮双 vLLM（8B + 4B，实例 8014，`embedding=down`）结果：8B `flag`、4B `pass`、Supervisor `pass`、最终 `verdict=flag`、`review_id=1`。两套证据属于不同实例、不同模型服务，只可分别引用；历史双 vLLM 证据仅标为“目标架构/历史验证”。

## 4. RAG 闭环

- 问题：`对甲签证为什么要三方确认？`
- 任务：job `fd6138abb84a`，session `local_closure_rag`
- 结果：`intent=rag`，`source=RAG混合检索(向量+BM25)`；返回答案与 **4 条来源**（`签证`/`收款`，来源文档 `57号口径`/`50号调研`）
- 多 Agent：Planner/Supervisor=`openai/deepseek-flash`，执行/复核=`ollama/qwen3:8b` + `ollama/qwen3:4b`；两模型与 Supervisor 均 `pass`
- 确定性检查：`answer_present` / `source_present` / `evidence_coverage`（sources=4）/ `number_grounding` 通过；`human_confirmation` 需人工确认
- 人工确认：`verdict=pass`、`requires_human=true`、`review_id=2` 入队；`/review.html` HTTP 200
- 本轮仅对 `review_id=1` 执行了人工批准，**`review_id=2` 仍为 `pending`**
- 证据：`rag_result.json`。

## 5. 人工审核闭环（已实测）

| 项 | 值 |
|---|---|
| 接口 | `POST http://127.0.0.1:8015/api/review/1/decision` |
| 请求体 | `decision=approved`、`role=finance`、`reviewer=agent-a-local-closure`、附确认备注 |
| HTTP 结果 | **200**，`ok=true` |
| 目标记录 | `review_id=1`（job `25a1a5e4fd10`，问题“2026年二季度服务类收款合同税额合计多少？”，答案 `2402.49`） |

| 观测项 | 操作前 | 操作后 |
|---|---|---|
| `review_id=1` 状态 | `pending` | **`approved`** |
| reviewer / decided_ts | `null` | `agent-a-local-closure` / `1797953418.8290558` |
| 队列统计 | `pending=2, approved=0, rejected=0, total=2` | **`pending=1, approved=1, rejected=0, total=2`** |
| `review_events` 条数 | 2（id=1/2 均为 `enqueued`） | 3（新增 **id=3**，`action=approved`，`reviewer=agent-a-local-closure`，`role=finance`） |
| `review_id=2`（RAG） | `pending` | **仍 `pending`** |
| `/review.html` | — | HTTP 200（15728 B） |

- 一致性：`GET /api/review` 返回与只读查询 `state.sqlite` 的 `review_queue` / `review_events` 一致。
- 实现注意：批准后 `review_queue.status=approved`，但 `meta_json.human_confirmation` 仍为 `pending`（现有 `decide_review_item` 只更新状态/审核人/备注/时间，未回写 meta）；审核结论以 `status` 字段为准，本轮未改代码。
- 鉴权边界：8015 未启用认证/口令（未配置 `CHATBI_AUTH_ENABLED=1` 与 `CHATBI_ACCESS_TOKEN`），`/api/review*` 无凭据可调用且 `role` 取自请求体，仅适合本地闭环演示；生产需启用认证并要求 `admin`/`finance` 角色令牌。
- 证据：`review_action_result.json`、`EVIDENCE_AUDIT.md`、`SUMMARY.md` 第 5 节“人工审核闭环”。

## 6. 复现命令与环境口径

> 以下为本轮证据（`SUMMARY.md` / `health.json` / 各结果 JSON）对应的等价复现口径，不是逐字采集的启动脚本；密钥通过本地环境或 `.env` 注入，不写入仓库与文档。

前置服务：

- Ollama 运行于 `http://127.0.0.1:11434`，已拉取 `qwen3:8b`、`qwen3:4b`（`bge-m3` 仅回退保留）：`curl http://127.0.0.1:11434/api/tags`
- Xinference 以 CPU 提供 `bge-m3`（`http://127.0.0.1:9997/v1`），见 `docs/deploy_acceptance_xinference_real.md`：`curl http://127.0.0.1:9997/v1/models`
- DeepSeek：`OPENAI_BASE_URL=https://api.deepseek.com`、`OPENAI_MODEL=deepseek-flash`、`OPENAI_API_KEY` 由本地环境注入

启动 8015 临时实例（PowerShell 环境变量示例）：

```powershell
$env:PORT='8015'
$env:LLM_PROVIDER='ollama'
$env:LLM_MODEL='qwen3:8b'
$env:OLLAMA_URL='http://127.0.0.1:11434'
$env:EMBED_PROVIDER='xinference'
$env:EMBED_BASE_URL='http://127.0.0.1:9997/v1'
$env:EMBED_MODEL='bge-m3'
$env:EMBED_API_KEY='local'
$env:EMBED_TIMEOUT_SECONDS='300'
$env:CHATBI_STATE_BACKEND='sqlite'
$env:CHATBI_STATE_DB='eval_reports/deploy_acceptance/local_ollama_xinference_20261222/state.sqlite'
$env:CHATBI_MULTI_AGENT='1'
$env:MULTI_AGENT_PLANNER_MODEL='openai/deepseek-flash'
$env:MULTI_AGENT_REVIEWER_MODEL='openai/deepseek-flash'
$env:MULTI_AGENT_EXECUTORS='ollama/qwen3:8b,ollama/qwen3:4b'
$env:OPENAI_BASE_URL='https://api.deepseek.com'
$env:OPENAI_MODEL='deepseek-flash'
$env:OPENAI_API_KEY='<本地注入，勿写入仓库>'
python server.py
```

验证命令：

```powershell
# 健康检查
curl.exe -s http://127.0.0.1:8015/api/health

# 索引 dry-run / 全量重建 / 检索评测（重建前先停止占用 rag_index_qdrant 的旧实例）
python scripts/update_kb.py
python scripts/update_kb.py --apply --backend qdrant
python eval_retrieval.py

# SQL 多 Agent 问题
curl.exe -s -X POST http://127.0.0.1:8015/api/chat -H "Content-Type: application/json" -d '{"question":"2026年二季度服务类收款合同税额合计多少？","session_id":"local_closure_sql"}'
# 轮询用上一步返回的 job_id
curl.exe -s http://127.0.0.1:8015/api/job/<job_id>

# RAG 问题
curl.exe -s -X POST http://127.0.0.1:8015/api/chat -H "Content-Type: application/json" -d '{"question":"对甲签证为什么要三方确认？","session_id":"local_closure_rag"}'

# 人工审核
curl.exe -s "http://127.0.0.1:8015/api/review?status=all"
curl.exe -s -X POST http://127.0.0.1:8015/api/review/1/decision -H "Content-Type: application/json" -d '{"decision":"approved","role":"finance","reviewer":"agent-a-local-closure","note":"本地闭环人工确认：SQL 查询结果 2402.49 与数据库执行结果一致，qwen3:8b/4b 复核与 DeepSeek Supervisor 均 pass，确定性检查通过，批准。"}'
curl.exe -s -o NUL -w "%{http_code}" http://127.0.0.1:8015/review.html
```

## 7. 证据路径与提交口径

证据目录：`eval_reports/deploy_acceptance/local_ollama_xinference_20261222/`

| 文件 | 内容 | 提交建议 |
|---|---|---|
| `SUMMARY.md` | 本地闭环验收摘要（含第 5 节人工审核闭环） | 建议提交 |
| `health.json` | `/api/health` 快照 | 建议提交 |
| `sql_multi_agent_result.json` | SQL 多 Agent 结果（答案 2402.49、verdict=pass、review_id=1） | 建议提交 |
| `rag_result.json` | RAG 多 Agent 结果（4 条来源、verdict=pass、review_id=2） | 建议提交 |
| `review_action_result.json` | 人工审核操作前后状态、接口响应、`review_events` 与只读校验 | 建议提交 |
| `EVIDENCE_AUDIT.md` | 证据目录审计清单（含排除项与风险提示） | 建议提交 |
| `state.sqlite` / `state.sqlite-wal` / `state.sqlite-shm` | 运行时状态库及 WAL/SHM 产物 | **必须排除**，不得提交或引用为提交文件 |

- `.gitignore` 已补充忽略 `eval_reports/deploy_acceptance/**/state*.sqlite*` 与 `state*.db*`；封盘提交仍须按建议清单逐文件添加，禁止对证据目录整体 `git add -A`。
- 历史目录 `real_dual_vllm_multi_agent_20261222/` 的 `state_dual_vllm*.db*`、vLLM 日志与探针 JSON 同样排除；其 `scripts/*.sh` 含本机路径/用户名（非密钥），是否提交由 Supervisor 决定。
- 封盘提交 hash 与 CI 结果待 Supervisor 执行后更新；本文不写未发生的 commit hash 或 CI 结论。

## 8. 用户使用 / 上线失败场景集（封盘必交）

- 目录：`eval_reports/deploy_acceptance/user_usage_scenarios_20261222/`
- 文件：`ops_scenarios.json`（S01–S16，含优先级/执行范围/模拟方式/用户可见现象/上线决策/指标/通过判定）、`OPS_SCENARIO_MATRIX.md`、`DECISION_RULES.md`、`BASELINE_STATUS.md`
- 口径：**场景定义与基线映射已完成，不等于已执行压测/故障注入**；当前只确认 S02 单用户 SQL/RAG/人工审核等已有证据，其余场景按 `BASELINE_STATUS.md` 逐步在隔离实例执行，破坏性场景需单独批准。
- 本场景集是本次封盘必须提交的内容，后续双 vLLM + Xinference 服务器版本沿用同一套场景做纵向对比。

## 9. 边界与不宣称

- **模型服务不是双 vLLM 同时上线**：当前运行是 Ollama `qwen3:8b`/`qwen3:4b` + Xinference `bge-m3`（CPU）本地闭环；“双 vLLM + Xinference 同时常驻”未在本机验收，历史双 vLLM 证据只作目标架构/历史验证。
- **118 ≠ 131**：本轮本地闭环为 118 块；旧 Xinference 独立验收的 131 块是另一轮临时索引，不可混写。
- **SQLite 单 worker ≠ MySQL 4 worker 20/50 并发验收**：本轮只证明业务链路与人工审核闭环，未做 20/50 并发压测；MySQL 队列 + 4 worker 的并发结论见 `docs/deploy_acceptance_vllm_mysql_workers.md`、`docs/deploy_acceptance_multi_agent_concurrency.md`。
- **CPU Embedding 吞吐不代表生产**：Xinference CPU 全量重建需 `EMBED_TIMEOUT_SECONDS=300`；生产建议 GPU Xinference 或独立实例并启用鉴权/同步 `EMBED_API_KEY`。
- **人工审核仅本地演示级别**：8015 认证关闭、`role` 取自请求体；生产必须启用 `CHATBI_AUTH_ENABLED=1` 与 `admin`/`finance` 角色令牌，并保护 `/review.html` 与 `/api/review*`。
- **`review_id=2` 仍 pending**：本轮只批准 `review_id=1`，不把未处理项写成已处理。
- **硬件边界**：本机 12GB 显存 / WSL 7.3GB / 主机约 15GB 内存，无法同时常驻 8B + 4B 双 vLLM + bge-m3；完整目标（双 vLLM + Xinference + 全栈）需在 24GB 显存 / 32GB 内存服务器上再次联合验收。
- 8015 为临时验收实例，后续由 Supervisor 决定是否停止；Ollama 模型保留。
