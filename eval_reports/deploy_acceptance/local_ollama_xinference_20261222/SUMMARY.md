# 本地闭环验收：Ollama 双模型 + Xinference bge-m3 + DeepSeek

日期：2026-12-22

## 架构

- 本地 CHATBI 实例：`http://127.0.0.1:8015`（临时验收实例，SQLite 单 worker）
- LLM：Ollama `qwen3:8b`（主模型）
- 多 Agent 执行/复核：`ollama/qwen3:8b` + `ollama/qwen3:4b`
- Planner / Supervisor：`openai/deepseek-flash`（DeepSeek Flash API）
- Embedding：Xinference `bge-m3`（CPU，`http://127.0.0.1:9997/v1`，`EMBED_TIMEOUT_SECONDS=300`）
- 状态库：`eval_reports/deploy_acceptance/local_ollama_xinference_20261222/state.sqlite`
- 向量索引：本地 Qdrant 目录 `rag_index_qdrant`（Xinference 重编码重建）

## 已验证结果

### 1. 服务就绪

- Ollama 模型：`qwen3:8b`、`qwen3:4b`、`bge-m3:latest`（`bge-m3` 仅保留作基线/回退）
- Xinference `/v1/embeddings`：`bge-m3` 返回 1024 维
- `/api/health`：`mysql=ok`、`llm=ok`、`embedding=ok`，`state_backend=sqlite`

### 2. 索引重建与检索评测

- `python scripts/update_kb.py` dry-run：`mode=full`，`fallback=embed_provider 变化`，语料 `chunks=118`
- `python scripts/update_kb.py --apply --backend qdrant`：`mode=full added=118 embedded=118 embedding_calls=1`，检索探针 PASS
- `python eval_retrieval.py`：
  - Hit@1 = 19/20 = 95.0%
  - Hit@3 = 20/20 = 100.0%
  - Hit@5 = 20/20 = 100.0%
  - MRR = 0.975
  - Recall@5 = 100.0%

### 3. SQL 多 Agent 审核闭环

- 问题：`2026年二季度服务类收款合同税额合计多少？`
- 结果：`answer=2402.49`，`intent=sql`，`source=SQL查询 1 行`
- 模型配置：
  - planner：`openai/deepseek-flash`
  - executors：`ollama/qwen3:8b`、`ollama/qwen3:4b`
  - supervisor：`openai/deepseek-flash`
- 审核结果：8B `pass`、4B `pass`、Supervisor `pass`；确定性检查通过；`requires_human=true`，`review_id=1`
- 证据：`sql_multi_agent_result.json`

### 4. RAG 闭环

- 问题：`对甲签证为什么要三方确认？`
- 结果：`intent=rag`，`source=RAG混合检索(向量+BM25)`；返回答案与 4 条来源；`verdict=pass`，`requires_human=true`
- `/review.html` 返回 HTTP 200
- 证据：`rag_result.json`

### 5. 人工审核闭环

- 审核接口：`POST /api/review/1/decision`
- 执行结果：`decision=approved`，`role=finance`，`reviewer=agent-a-local-closure`，HTTP 200
- 状态变化：`review_id=1` 由 `pending` 变为 `approved`；队列统计 `pending 2→1`、`approved 0→1`；`review_id=2`（RAG）仍为 `pending`
- 审计记录：`review_events` 新增 `id=3`，`action=approved`
- 说明：本地 8015 的 `review_id=1` `verdict=pass`（Ollama 8B/4B 与 DeepSeek Supervisor 均 pass，确定性检查通过，仅 `requires_human=true`）；历史双 vLLM 目录中的 `flag` 是另一轮结果，不能混写
- 证据：`review_action_result.json`、`EVIDENCE_AUDIT.md`

## 边界与注意事项

- 本轮本地语料实际为 **118 块**；此前 Xinference 独立验收中的 131 块是另一轮临时索引口径，两个数字不能混用或当成同一索引。
- 本地闭环使用 SQLite 单 worker，只证明 Ollama 双模型 + Xinference + DeepSeek 业务链路；MySQL 队列 + 4 worker 的 20/50 并发验收是另外的证据，不要混为一次验收。
- 本轮运行的是 **Ollama 双模型**，不是双 vLLM；双 vLLM 的验收报告保留在旧目录，当前为本地闭环已停止 WSL 中的 vLLM。
- 重建本地 Qdrant 索引前必须先停止占用 `rag_index_qdrant` 的旧实例（本次旧 8000 实例持有 `qdrant_data` 锁，导致首次 `update_kb --apply` 失败；停止后重跑成功）。
- 本机 12GB 显存 / WSL 7.3GB / 主机 15GB 内存仍偏紧；不要同时再启动双 vLLM 或重型容器，避免 WSL/主机内存压力。
- 本地 8015 实例为临时验收实例，验证完成后可按需停止；Ollama 模型保留。
