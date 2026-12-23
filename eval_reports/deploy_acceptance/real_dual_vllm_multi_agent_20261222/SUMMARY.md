# 真实双 vLLM + DeepSeek 多 Agent 审核验收（2026-12-22）

## 目标
补齐真实双本地模型：vLLM 同时服务 `chatbi-qwen3-8b-awq` 与 `chatbi-qwen3-4b-awq`，DeepSeek Flash 负责 Planner 与 Supervisor，多 Agent 审核后进入人工确认队列。

## 环境
- GPU：RTX 5070 Ti Laptop 12GB，WSL2 + vLLM 0.35.0 + torch 2.14.0+cu130
- 模型：`/home/wsl/models/Qwen3-8B-AWQ`（5.7GB，ModelScope 下载）、`/home/wsl/models/Qwen3-4B-AWQ`（2.5GB）
- 双端点：
  - 8001：`chatbi-qwen3-8b-awq`，`--max-model-len 6144 --kv-cache-dtype fp8 --gpu-memory-utilization 0.60 --attention-backend TRITON_ATTN --enforce-eager`
  - 8002：`chatbi-qwen3-4b-awq`，`--max-model-len 1536 --kv-cache-dtype fp8 --gpu-memory-utilization 0.29 --attention-backend TRITON_ATTN --enforce-eager`
  - 均设置 `VLLM_DISABLED_KERNELS=MarlinLinearKernel,ExllamaLinearKernel,ConchLinearKernel,MacheteLinearKernel,CutlassW4A8LinearKernel`
- 客户端：`VLLM_BASE_URL_8B=http://127.0.0.1:8001/v1`，`VLLM_BASE_URL_4B=http://127.0.0.1:8002/v1`
- 临时验收实例：8014，SQLite 状态库 `state_dual_vllm_6144.db`，Ollama 已临时停止

## 配置
```env
CHATBI_MULTI_AGENT=1
LLM_PROVIDER=vllm
LLM_MODEL=chatbi-qwen3-8b-awq
MULTI_AGENT_PLANNER_MODEL=openai/deepseek-flash
MULTI_AGENT_REVIEWER_MODEL=openai/deepseek-flash
MULTI_AGENT_EXECUTORS=vllm/chatbi-qwen3-8b-awq,vllm/chatbi-qwen3-4b-awq
VLLM_BASE_URL_8B=http://127.0.0.1:8001/v1
VLLM_BASE_URL_4B=http://127.0.0.1:8002/v1
```

## 实测结果
问题：`2026年二季度服务类收款合同税额合计多少？`
- 意图：`sql`
- 主模型生成的 SQL：`SELECT SUM(tax_amount) FROM contract_tb WHERE source_month = '2026Q2' AND contract_type='服务'`
- 回答：`2402.49`，来源 `SQL查询 1 行`
- `models`：
  - planner：`openai/deepseek-flash`
  - executors：`vllm/chatbi-qwen3-8b-awq`、`vllm/chatbi-qwen3-4b-awq`
  - supervisor：`openai/deepseek-flash`
- 双模型分别复核：
  - 8B：`flag`（对证据数量为 0 提出疑点）
  - 4B：`pass`（确认 2402.49 与 SQL 结果一致）
  - Supervisor：`pass`，解释 8B 疑点不成立
- 最终：`verdict=flag`（存在执行模型分歧），`requires_human=true`，`deterministic_pass=true`
- `review_queue`：写入 pending，`review_id=1`，`review_events` 记录 `enqueued`，`review.html` HTTP 200
- 证据：`dual_vllm_multi_agent_sql_result.json`

## 关键发现
1. 8B 的 `gen_sql` 提示词约 4097 input tokens，4096 上下文会直接 400；提升到 6144 后 SQL 正常生成。
2. 12GB 单卡 + Windows 桌面占用约 1.3~2GB 时，双模型必须使用 FP8 KV、Triton attention、低上下文（4B 1536）和精确显存切分才能同时常驻。
3. 尝试按约定启动 CPU Xinference（bge-m3）时，WSL 仅 7.3GB 内存且主机可用内存不足，WSL 无响应；为保住双 vLLM，未继续启动 Xinference，当前 8014 健康检查 `embedding=down`。
4. 因此本次真实验收覆盖 SQL 查数多 Agent 审核链路；RAG 知识检索链路需在内存更充足（建议 32GB 主机 RAM 或独立 embedding 服务/GPU）的环境中再联合验收，不能冒充已通过。
