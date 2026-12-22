# 多 Agent（DeepSeek Flash + 真实 vLLM 4B）20 / 50 并发验收（2026-12-22）

## 1. 目的与配置

补齐 `CHATBI_MULTI_AGENT=1` 在 MySQL 队列 + 4 worker + 真实 vLLM 下的 20/50 并发验收，验证多 Agent 评审真实生效、人工确认入队与降级情况。

- 独立实例：`127.0.0.1:8013`，验收后已停止。
- 角色配置：
  - Planner / 最终 Reviewer（Supervisor）：`openai/deepseek-flash`（真实外部 API）。
  - 执行/复核：`MULTI_AGENT_EXECUTORS=vllm/chatbi-qwen3-4b-awq,vllm/chatbi-qwen3-4b-awq`，两个角色共用同一个真实 vLLM 4B 端点（**不是 8B+4B 双模型/双实例**）。
- 应用环境：`CHATBI_MULTI_AGENT=1`、`CHATBI_MULTI_AGENT_MAX_ROUNDS=2`、`CHATBI_STATE_BACKEND=mysql`、`CHATBI_WORKERS=4`、`CHATBI_OLLAMA_POOL=4`、`CHATBI_MAX_QUEUE=100`、`LLM_PROVIDER=vllm`。
- 模型服务与 8012 验收共用 WSL 真实 vLLM（Qwen3-4B-AWQ，8192 context，gpu util 0.70）。

## 2. 验收结果（干净重跑）

| 场景 | 并发/总数 | 成功 | multi_agent 生效 | 总耗时 | submit P50 | queue_wait P50 / P95 | e2e P50 / P95 / P99 / max |
|---|---:|---:|---:|---:|---:|---:|---:|
| 多 Agent，MySQL + 4 worker + vLLM 4B | 20 / 20 | 20/20 done | 20/20 present+enabled | 97.648s | 4.016s | 35.708s / 72.936s | 60.877s / 97.143s / 97.524s / 97.620s |
| 多 Agent，MySQL + 4 worker + vLLM 4B | 50 / 50 | 50/50 done | 50/50 present+enabled | 226.938s | 1.205s | 104.390s / 193.202s | 122.663s / 214.091s / 221.113s / 224.901s |

- 两次均 `job_error=0`、`timeout=0`、`submit_rejected=0`、`success_rate=1.0`。
- 质量抽样（最近 70 条带 `multi_agent` 的任务）：`verdict=pass` 70/70、`requires_human=true` 46/70、`degraded` 0/70。
- 日志检索未见 DeepSeek 429/限流/降级/ERROR 记录；真实 DeepSeek 调用产生少量验收费用。
- 压测写入 `review_queue` 的 49 条 pending 记录已按 `session_id LIKE 'load-%'` 清理，仅保留历史 `approved` 记录 1 条；不把压测记录混入真实业务审核。

## 3. 无效运行诚实记录

首次 20 并发（`load_20_multi_agent.json`）时，旧 8012 实例未停干净且与 8013 共用同一 MySQL 队列，导致 16/20 任务被非多 Agent 实例处理（`multi_agent.present=4`）。该次结果**不作为多 Agent 验收依据**；停止残留 8012 后，将 20 并发干净重跑为 `load_20_multi_agent_clean.json`（20/20 多 Agent 生效），再执行 50 并发（`load_50_multi_agent.json`，50/50 生效）。

## 4. 结论与边界

- `CHATBI_MULTI_AGENT=1` 在 20/50 并发下多 Agent 评审真实生效、无降级、无任务丢失；`requires_human` 记录能进入 MySQL 审核队列。
- 延迟明显高于单链路：20 并发 P50 60.9s；50 并发 P50 122.7s/P95 214.1s。生产需先灰度、限流、容量规划与审核台容量评估，不宜默认对所有用户全量开启。
- 未实现/未验收：DeepSeek 配额限流/熔断/自动回退 Ollama；8B+4B 双模型；多 Agent 成本统计与预算控制；真实业务审核流程；生产级压测 3 轮稳定值。
- 证据目录：`eval_reports/deploy_acceptance/real_multi_agent_concurrency_20261222/`（`report.md`、有效 20/50 JSON/log、无效运行记录、`multi_agent_verdict_summary.json`）。
