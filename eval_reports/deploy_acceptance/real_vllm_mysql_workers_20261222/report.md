# MySQL 队列 + 4 worker + 真实 vLLM 联合并发验收（2026-12-22）

## 1. 目标与配置

- 目的：补齐“MySQL 任务队列 + 进程内多 worker + 真实 vLLM”联合并发验收，验证相对 SQLite 单 worker 的长尾改善。
- 服务实例：`127.0.0.1:8012`（独立实例；验收结束后已停止，避免与 8013 共用 MySQL 队列）。
- 关键环境变量：
  - `LLM_PROVIDER=vllm`、`LLM_MODEL=chatbi-qwen3-4b-awq`
  - `VLLM_BASE_URL=http://127.0.0.1:8001/v1`（WSL 真实 vLLM 0.35 + Qwen3-4B-AWQ，TRITON_ATTN + TritonW4A16）
  - `CHATBI_STATE_BACKEND=mysql`、`CHATBI_WORKERS=4`、`CHATBI_OLLAMA_POOL=4`、`CHATBI_MAX_QUEUE=100`
  - `CHATBI_MULTI_AGENT=0`
  - `CHATBI_STATE_DB` 仅作检查点隔离用的临时 SQLite（`state_8012.sqlite`），任务/审计状态走 MySQL。
- 启动前置：清理本地 MySQL `jobs` 中历史旧 queued/running 34 条为 error（`superseded before vllm+mysql acceptance cleanup`），队列为空后开始。

## 2. 验收结果

| 场景 | 并发/总数 | 成功 | 耗时 | submit P50 | queue_wait P50 / P95 | e2e P50 / P95 / P99 / max |
|---|---:|---:|---:|---:|---:|---:|
| MySQL + 4 worker + vLLM | 20 / 20 | 20/20 done（0 error/超时） | 36.093s | 3.812s | 21.482s / 26.421s | 25.802s / 33.024s / 35.435s / 36.038s |
| MySQL + 4 worker + vLLM | 50 / 50 | 50/50 done（0 error/超时） | 40.827s | 2.711s | 14.596s / 27.460s | 20.161s / 33.414s / 36.774s / 38.279s |

对照（同为 Qwen3-4B-AWQ vLLM，但 SQLite 单 worker）：

| 场景 | 成功 | e2e P50 | e2e P95 |
|---|---:|---:|---:|
| SQLite 单 worker，20 并发 | 20/20 | 27.017s | 44.646s |
| SQLite 单 worker，50 并发 | 50/50 | 47.318s | 88.880s |

结论：
- 4 worker + MySQL 队列下 20/50 并发均 100% 终态成功，无提交拒绝、无 job error、无超时。
- 50 并发长尾明显优于 SQLite 单 worker：e2e P50 47.3s → 20.2s，P95 88.9s → 33.4s。
- 20 并发 P50 与单 worker 接近（25.8s vs 27.0s），但 P95 下降（44.6s → 33.0s）；当前瓶颈主要是 4 worker 排队（queue_wait P50 21.5s），单任务执行约 4s，不是 vLLM 算力打满。
- 局限：单卡 12GB + 单 vLLM 4B 端点；未做 8B+4B 双模型；未做多 API 副本/独立 worker 容器；未做故障注入。

## 3. 证据文件

- `load_20_mysql_vllm_w4.json` / `load_20_mysql_vllm_w4.log`
- `load_50_mysql_vllm_w4.json` / `load_50_mysql_vllm_w4.log`
- 服务启动日志摘要见本报告“配置”；vLLM 证据见 `eval_reports/deploy_acceptance/real_vllm_env_20261222_163553/`
- 压测工具：`python scripts/load_test.py --base-url http://127.0.0.1:8012 --concurrency 20/50 --total 20/50 --timeout 300 --output ... --label ...`

## 4. 边界

- 50 并发仅 4 worker，e2e 仍约 20-38s；生产需结合 SLO 调整 `CHATBI_WORKERS`/GPU 容量/队列上限。
- 仅在本地 Windows + WSL vLLM 环境验收，不是整栈 Docker Compose/GPU 验收。
- 本报告只证明该配置下的并发与长尾表现，不证明 Qwen3-8B、Xinference+vLLM 联合常驻或生产级 RTO。
