# 多 Agent（DeepSeek Flash + 真实 vLLM 4B）20 / 50 并发验收（2026-12-22）

## 1. 目标与配置

- 目的：补齐 `CHATBI_MULTI_AGENT=1` 在 MySQL 队列 + 4 worker + 真实 vLLM 下的 20/50 并发验收，验证多 Agent 评审真实生效、人工确认入队与降级情况。
- 服务实例：`127.0.0.1:8013`（独立实例；验收后已停止）。
- 关键环境变量：
  - `CHATBI_MULTI_AGENT=1`、`CHATBI_MULTI_AGENT_MAX_ROUNDS=2`
  - `MULTI_AGENT_PLANNER_MODEL=openai/deepseek-flash`、`MULTI_AGENT_REVIEWER_MODEL=openai/deepseek-flash`（DeepSeek Flash 负责 Planner / 最终 Reviewer/Supervisor）
  - `MULTI_AGENT_EXECUTORS=vllm/chatbi-qwen3-4b-awq,vllm/chatbi-qwen3-4b-awq`（执行复核走真实 vLLM Qwen3-4B-AWQ）
  - `CHATBI_STATE_BACKEND=mysql`、`CHATBI_WORKERS=4`、`CHATBI_OLLAMA_POOL=4`、`CHATBI_MAX_QUEUE=100`
  - `LLM_PROVIDER=vllm`、`LLM_MODEL=chatbi-qwen3-4b-awq`、`VLLM_BASE_URL=http://127.0.0.1:8001/v1`
- 注意：两个执行/复核角色共用同一个 4B 端点，不是 8B+4B 双模型或 GPU 双实例；DeepSeek 外呼为真实计费 API，仅做验收压测。

## 2. 验收结果（干净重跑）

| 场景 | 并发/总数 | 成功 | multi_agent 生效 | 耗时 | submit P50 | queue_wait P50 / P95 | e2e P50 / P95 / P99 / max |
|---|---:|---:|---:|---:|---:|---:|---:|
| 多 Agent，MySQL + 4 worker + vLLM 4B | 20 / 20 | 20/20 done | 20/20 present+enabled | 97.648s | 4.016s | 35.708s / 72.936s | 60.877s / 97.143s / 97.524s / 97.620s |
| 多 Agent，MySQL + 4 worker + vLLM 4B | 50 / 50 | 50/50 done | 50/50 present+enabled | 226.938s | 1.205s | 104.390s / 193.202s | 122.663s / 214.091s / 221.113s / 224.901s |

- 两次均 `counts.done = total`、`job_error=0`、`timeout=0`、`submit_rejected=0`、`success_rate=1.0`。
- 结果质量抽样（最近 70 条带 `multi_agent` 的任务）：`verdict=pass` 70/70、`requires_human=true` 46/70、`degraded` 0/70；压测写入 `review_queue` 的 49 条 pending 测试记录已按 `session_id LIKE 'load-%'` 清理（不触碰历史已审批记录），清理后 `review_queue` 仅剩 1 条历史 `approved` 基线，`pending=0`。
- 日志检索未见 DeepSeek 429/限流/降级/ERROR 相关记录。

## 3. 无效运行说明（保留诚实记录）

- 首次 20 并发运行（`load_20_multi_agent.json`）时，旧 8012 实例未停干净且与 8013 共用同一 MySQL 队列，出现 4/20 由多 Agent 实例处理、16/20 由非多 Agent 实例处理（`multi_agent.present=4`）。
- 该次结果**不作为多 Agent 验收依据**；已停止残留 8012 后，将 20 并发干净重跑为 `load_20_multi_agent_clean.json`（20/20 多 Agent 生效），再执行 50 并发（`load_50_multi_agent.json`，50/50 生效）。

## 4. 结论与边界

- `CHATBI_MULTI_AGENT=1` 在 20/50 并发下多 Agent 评审均真实生效、无降级、无任务丢失；`requires_human` 审核记录能入 MySQL 队列。
- 延迟：多 Agent 引入 DeepSeek Planner/Reviewer 与 vLLM 复核，端到端明显慢于单链路（20 并发 P50 60.9s，50 并发 P50 122.7s/P95 214.1s）；生产建议先灰度/限流/异步任务与审核台容量评估，再扩大并发。
- 未实现/未验收：DeepSeek 配额限流/熔断/自动回退 Ollama；8B+4B 双模型；审核队列清理策略；真实业务审核人员流程；成本统计。不可声称生产级 AI 应用已全量多 Agent 上线。

## 5. 证据文件

- `load_20_multi_agent_clean.json` / `load_20_multi_agent_clean.log`（有效 20 并发）
- `load_50_multi_agent.json` / `load_50_multi_agent.log`（有效 50 并发）
- `load_20_multi_agent.json` / `load_20_multi_agent.log`（无效：实例混跑，仅作排查记录）
- 多 Agent 结果汇总查询命令与统计见本报告第 2 节；vLLM 证据见 `real_vllm_env_20261222_163553/`。
