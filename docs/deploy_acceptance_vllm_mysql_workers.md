# 真实 vLLM + MySQL 队列 + 4 worker 联合并发验收（2026-12-22）

## 1. 目的与配置

补齐“MySQL 任务队列 + 进程内多 worker + 真实 vLLM”联合并发验收，验证多 worker 是否能改善 SQLite 单 worker 的长尾延迟。

- 独立实例：`127.0.0.1:8012`，验收后已停止（避免与 8013 共用同一 MySQL 队列）。
- 模型服务：真实 vLLM 0.35 + `Qwen3-4B-AWQ`（WSL + torch 2.14.0+cu130 + RTX 5070 Ti 12GB，TRITON_ATTN + TritonW4A16），`VLLM_BASE_URL=http://127.0.0.1:8001/v1`；Ollama bge-m3 保留本地回退。
- 应用环境：`LLM_PROVIDER=vllm`、`LLM_MODEL=chatbi-qwen3-4b-awq`、`CHATBI_STATE_BACKEND=mysql`、`CHATBI_WORKERS=4`、`CHATBI_OLLAMA_POOL=4`、`CHATBI_MAX_QUEUE=100`、`CHATBI_MULTI_AGENT=0`；`CHATBI_STATE_DB` 仅作检查点隔离的临时 SQLite，状态/任务走 MySQL。
- 前置：本地 MySQL `jobs` 中历史旧 queued/running 34 条已标记为 error（`superseded before vllm+mysql acceptance cleanup`），队列清空后测试。

## 2. 验收结果

| 场景 | 并发/总数 | 成功 | 总耗时 | submit P50 | queue_wait P50 / P95 | e2e P50 / P95 / P99 / max |
|---|---:|---:|---:|---:|---:|---:|
| MySQL + 4 worker + vLLM | 20 / 20 | 20/20 done，0 error/超时 | 36.093s | 3.812s | 21.482s / 26.421s | 25.802s / 33.024s / 35.435s / 36.038s |
| MySQL + 4 worker + vLLM | 50 / 50 | 50/50 done，0 error/超时 | 40.827s | 2.711s | 14.596s / 27.460s | 20.161s / 33.414s / 36.774s / 38.279s |

对照历史 SQLite 单 worker（同为真实 vLLM Qwen3-4B-AWQ）：

| 场景 | 成功 | e2e P50 | e2e P95 |
|---|---:|---:|---:|
| SQLite 单 worker，20 并发 | 20/20 | 27.017s | 44.646s |
| SQLite 单 worker，50 并发 | 50/50 | 47.318s | 88.880s |

结论：
- MySQL 队列 + 4 worker + vLLM 在 20/50 并发均 100% 终态成功，无提交拒绝、无任务错误、无超时。
- 50 并发长尾明显改善：e2e P50 47.3s → 20.2s，P95 88.9s → 33.4s。
- 20 并发 P50 与单 worker 接近（25.8s vs 27.0s），但 P95 下降（44.6s → 33.0s）；当前 queue_wait P50 21.5s，单任务执行约 4s，主要受 4 worker 并发数限制，不是 GPU 算力打满。
- 仍未做：8B+4B 双模型、多 API 实例副本、独立 worker 容器、故障注入、生产级 SLO 容量评估。

## 3. 证据

- 证据目录：`eval_reports/deploy_acceptance/real_vllm_mysql_workers_20261222/`
  - `report.md`
  - `load_20_mysql_vllm_w4.json` / `.log`
  - `load_50_mysql_vllm_w4.json` / `.log`
- 压测命令：`python scripts/load_test.py --base-url http://127.0.0.1:8012 --concurrency 20/50 --total 20/50 --timeout 300 --output ...`
- vLLM 环境证据见 `docs/deploy_acceptance_vllm_real.md` 与 `eval_reports/deploy_acceptance/real_vllm_env_20261222_163553/`。
- 验收后已停止 8012 实例与 vLLM 服务以释放显存；旧实例 8000 与 Ollama 未改动。
