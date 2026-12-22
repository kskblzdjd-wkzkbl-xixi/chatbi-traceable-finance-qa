# 真实 vLLM 推理服务验收报告（2026-12-22）

> 证据目录：`eval_reports/deploy_acceptance/real_vllm_env_20261222_163553/`
> 启动脚本：`eval_reports/deploy_acceptance/real_vllm_env_20261222_163553/scripts/start_vllm_triton.sh`
> 结论：**真实 vLLM OpenAI 兼容服务已跑通，并被 CHATBI 以 `LLM_PROVIDER=vllm` 实际调用**；quick 冒烟通过，20/20、50/50 并发端到端通过，多 Agent（DeepSeek Flash Planner/Supervisor + vLLM Qwen3-4B-AWQ 执行/复核）真实冒烟通过，并触发人工确认入队。未在真实 8B 模型、真实 Xinference bge-m3 上完成本轮验证，边界见第 7 节。

## 1. 运行环境与模型

| 项 | 值 |
|---|---|
| GPU | RTX 5070 Ti Laptop 12GB（Blackwell sm_120） |
| 驱动 / CUDA 上限 | NVIDIA 591.97 / CUDA 13.1（`nvidia-smi` 可见） |
| 运行环境 | WSL Ubuntu + `/home/wsl/chatbi-vllm` 独立 venv（不动 Windows 应用环境与 Ollama） |
| 关键依赖 | `torch 2.14.0+cu130`、`torchvision 0.29.1+cu130`、`torchaudio 2.11.0+cu130`、`vllm 0.35.0` |
| 模型 | `/home/wsl/models/Qwen3-4B-AWQ`（ModelScope/hf-mirror 下载，仓库外保存） |
| 服务端点 | `http://127.0.0.1:8001/v1`，served-model-name=`chatbi-qwen3-4b-awq` |
| 启动参数 | `--max-model-len 8192 --gpu-memory-utilization 0.70 --attention-backend TRITON_ATTN --enforce-eager` |
| 内核选择 | `VLLM_DISABLED_KERNELS=MarlinLinearKernel,ExllamaLinearKernel,ConchLinearKernel,MacheteLinearKernel,CutlassW4A8LinearKernel` → 实际选择 **TRITON_ATTN + TritonW4A16LinearKernel** |
| Embedding（本轮共用） | Ollama bge-m3（1024 维），与 vLLM 同卡共存已验证；**Xinference bge-m3 属第二步，另行验收** |

### 启动命令（可复现）

```bash
# WSL 内执行（脚本内部已设置环境变量）
bash eval_reports/deploy_acceptance/real_vllm_env_20261222_163553/scripts/start_vllm_triton.sh
# 验证
curl -sS http://127.0.0.1:8001/v1/models
```

## 2. 切换配置与 CHATBI 隔离实例

不修改仓库 `.env`，以环境变量在隔离实例（8010/8011）验证，不动 8000 端口旧 Ollama 实例：

```powershell
$env:PORT='8010'
$env:LLM_PROVIDER='vllm'
$env:LLM_MODEL='chatbi-qwen3-4b-awq'
$env:VLLM_BASE_URL='http://127.0.0.1:8001/v1'
$env:VLLM_BASE_URL_8B='http://127.0.0.1:8001/v1'
$env:VLLM_BASE_URL_4B='http://127.0.0.1:8001/v1'
$env:VLLM_API_KEY='local'
$env:CHATBI_STATE_DB='.../state_8010.sqlite'
# 多 Agent 验证实例另加：
# $env:PORT='8011'; $env:CHATBI_MULTI_AGENT='1'
# $env:MULTI_AGENT_EXECUTORS='vllm/chatbi-qwen3-4b-awq,vllm/chatbi-qwen3-4b-awq'
# $env:MULTI_AGENT_PLANNER_MODEL='openai/deepseek-flash'
# $env:MULTI_AGENT_REVIEWER_MODEL='openai/deepseek-flash'
python server.py
```

`/api/health` 验证：`status=ok`、`llm.provider=vllm`、`checks.mysql/llm/embedding` 全部 ok。

## 3. 真实功能冒烟（`deploy_smoke.py --mode quick`）

结果：**overall PASS**；6 项 required 通过、1 项可选 SKIP。日志：`smoke_quick_vllm.log`。

| 检查项 | 结果 | 关键事实 |
|---|---|---|
| health | PASS | `status=ok`，LLM/embedding/MySQL 探活通过 |
| 财务 SQL 问答 | PASS | 意图 sql，数字来自真实 SQL，可追溯四件套存在，耗时约 3.6s |
| 制度 RAG | PASS | 命中知识块并附来源；回答中不再出现 `<think>` 标签，耗时约 2.8s |
| 公开 ADS 问答 | PASS | `pub_contract_agency_year_tb`，返回 `Department of Defense \| 193428602003.20`，SQL 136 字符，耗时约 2.6s |
| 审核队列 | PASS | `/api/review?status=pending` HTTP 200 |
| metrics | PASS | 24 个指标键，queue_len=0，jobs_done=3，alerts=0 |
| 可选项 | SKIP | 多 Agent 未在 quick 冒烟内默认启用，另见第 5 节 |

## 4. 并发压测（`scripts/load_test.py`）

压测通过同一个 CHATBI 8010 实例（`CHATBI_STATE_BACKEND=sqlite`、单 worker 串行；vLLM 提供更快单任务耗时）。混合问题：SQL / RAG / 公开 ADS。

### 20 并发（total=20，timeout=300s）

| 指标 | 结果 |
|---|---|
| 提交接受 | 20/20 HTTP 200 |
| 完成 | **20/20 done，0 error，0 timeout，成功率 100%** |
| submit P50 / P95 | **2.202s / 2.219s**（含 Nginx 前置及服务端入队） |
| queue wait P50 / P95 | 23.778s / 39.465s |
| 端到端 e2e P50 / P95 / max | **27.017s / 44.646s / 45.783s** |
| 总耗时 | 45.803s |
| 对比旧 Ollama 基线 | 20 并发 e2e P50 约 87~92s、P95 约 160~163s（同口径明显下降） |

证据：`load_20_vllm.json` / `load_20_vllm.log`。

### 50 并发（total=50，timeout=300s）

| 指标 | 结果 |
|---|---|
| 提交接受 | 50/50 HTTP 200，submit P50 0.226s / P95 2.329s |
| 完成 | **50/50 done，0 error，0 timeout，成功率 100%** |
| queue wait P50 / P95 | 43.211s / 86.389s |
| 端到端 e2e P50 / P95 / max | **47.318s / 88.880s / 93.077s** |
| 总耗时 | 95.243s |
| 对比旧 Ollama 基线 | 旧基线 300s 内仅 5/50 done（未通过）；**本轮 50 并发端到端通过** |

证据：`load_50_vllm.json` / `load_50_vllm.log`。

### 并发结论与边界

- 真实 vLLM Qwen3-4B-AWQ 使 50 并发从“未通过”变为“50/50 完成”；
- 但本轮是 SQLite 单 worker 串行排队，所以 queue_wait 较大（P50 约 23.8s/43.2s），**尚未验证“MySQL 队列 + 多 worker + vLLM continuous batching”组合**；这是下一轮提升吞吐/降低排队的重点；
- 未测试 `CHATBI_MULTI_AGENT=1` 的 20/50 并发（会触发 DeepSeek 外呼/费用），本轮只做单条真实冒烟。

## 5. 多 Agent 真实冒烟（vLLM 执行/复核 + DeepSeek Flash 规划/终审）

- 问题：`2026年二季度服务类收款合同税额合计多少？`（SQL 意图）
- 配置：`CHATBI_MULTI_AGENT=1`、`MULTI_AGENT_EXECUTORS=vllm/chatbi-qwen3-4b-awq,vllm/chatbi-qwen3-4b-awq`、`MULTI_AGENT_PLANNER_MODEL=openai/deepseek-flash`、`MULTI_AGENT_REVIEWER_MODEL=openai/deepseek-flash`
- 结果：job done，耗时 **22.386s**；答案 `2402.49`（与 SQL `SUM(tax_amount)` 一致）；
  - Planner：DeepSeek Flash 生成规划；
  - 两个执行/复核模型：`vllm/chatbi-qwen3-4b-awq` 均 verdict=`pass`，数字一致；
  - 确定性检查：pass；
  - 最终 Supervisor：`openai/deepseek-flash` verdict=`pass`；
  - consensus=`pass`、verdict=`pass`、**requires_human=true、review_id=1**，自动进入人工确认队列。
- 证据：`multi_agent_vllm_smoke.json` / `vllm_serve_triton.log`。

边界：两个执行/复核角色共用同一个 Qwen3-4B-AWQ 端点（单卡容量限制），不是 8B+4B 双模型；因此只能证明 `vllm/*` provider/多 Agent 链路真实可用，不能声称“双独立模型已验收”。

## 6. 过程中发现并修复的问题

1. **WSL 无 CUDA 运行库**：原 venv 为 `torch 2.14.0+cpu`、`vllm` 报 `libcudart.so.13`。安装匹配驱动的 `torch 2.14.0+cu130` 后解决。
2. **驱动 CUDA 13.1 与 cu132 PTX 不匹配**：首次安装 `torch 2.14.0+cu132` 后，FlashAttention/Marlin 报 `CUDA error: the provided PTX was compiled with an unsupported toolchain`。先降级为 `cu130` 仍因 Blackwell 默认内核触发；最终通过 `TRITON_ATTN` + 禁用 Marlin 等自定义内核，改用 TritonW4A16 解决。**这是 WSL/Blackwell 环境约束，不代表生产标准镜像必须这样配；生产环境需用匹配的驱动 + 官方 vLLM 镜像复验默认内核。**
3. **Qwen3 thinking 污染回答**：vLLM 下 Qwen3-4B-AWQ RAG 回答出现 `<think>` 推理文本。在 `graph.py` 与 `multi_agent.py` 的 vllm 客户端加入 `extra_body={"chat_template_kwargs": {"enable_thinking": False}}`，同步更新 `tests/test_vllm_provider.py`；复测 RAG 回答干净。
4. **vLLM 与 Ollama bge-m3 显存争抢**：`gpu_memory_utilization=0.85` 时仅剩约 335MB，Ollama 加载 bge-m3 后 vLLM 在公开 ADS 请求时报 500/EngineCore CUDA unknown error 并退出。将 vLLM 降至 `0.70`（空闲约 2.1GB）后，Ollama bge-m3 与 vLLM 共存正常，quick 冒烟 6/6 通过。正式生产建议把 Embedding 放到 Xinference 独立服务并做显存预算（见 `docs/部署架构与运维手册.md`）。
5. **检索评测复跑记录**：本轮未改动 embedding/索引；复跑 `eval_retrieval.py` 得到 Hit@1 18/20、Hit@3/5 20/20、MRR 0.950、Recall@5 98.3%（此前基线 19/20、0.975、100%）。该差异与 LLM 切换无关，需后续排查（本轮不改基线报告，只留证据日志 `eval_retrieval_under_vllm.log`）。

## 7. 未完成 / 不声称

- 未在真实 **Qwen3-8B** 上验证（4B AWQ 已在 12GB 卡验证）；
- 未完成 **Xinference bge-m3** 真实服务与按 Xinference 重建 131 块索引（第二步；本轮索引仍为既有的 131 块）；
- 未验证 **MySQL 队列 + 多 worker + vLLM** 的联合并发（本轮 SQLite 单 worker）；
- 未验证 **`CHATBI_MULTI_AGENT=1` 的 20/50 并发**、未做 DeepSeek 限流/熔断/自动回退 Ollama；
- 未实跑整栈 `docker-compose.prod.yml`（vLLM/Xinference/MySQL/Qdrant/Nginx 全容器）与 NVIDIA Container Toolkit；
- 本轮 vLLM 服务已停止并释放显存；Ollama 本地模型未删除、未修改。
