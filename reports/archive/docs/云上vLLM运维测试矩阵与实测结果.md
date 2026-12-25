# 云上 vLLM 运维测试矩阵与实测结果

> 日期：2026-12-23
> 环境：阿里云 ECS `ecs.gn7i-c8g1.2xlarge`（8 vCPU / 30 GiB / **NVIDIA A10 24GB 单卡**，Ubuntu 22.04，按量付费）
> 模型服务：vLLM 0.31.0 双端点常驻 —— `Qwen3-8B-AWQ`（8001，`gpu_memory_utilization=0.50`，`max-model-len=8192`）+ `Qwen3-4B-AWQ`（8002，`0.30`，`4096`）；压测期间显存 **17684 / 23028 MiB**，无 OOM
> 被测应用：CHATBI 隔离实例（MySQL 状态/检查点后端），`LLM_PROVIDER=vllm`、`CHATBI_MULTI_AGENT=1`（executors 指向云端 8B/4B，Planner/Supervisor 仍为 DeepSeek Flash），embedding 仍为本地 Ollama bge-m3
> 证据目录：`eval_reports/deploy_acceptance/cloud_vllm_ops_20261223/`

---

## 1. 三组同口径对比（20 并发，默认 3 题：SQL / RAG / 公开 ADS）

| 组 | 推理后端与配置 | 成功 | 总时长 | e2e p50 | e2e p95 | queue_wait p50 / p95 |
|---|---|---|---:|---:|---:|---:|
| A 本地 Ollama（历史） | MySQL + Ollama | 20/20 | — | 87.35s | 163.40s | 55.66s / 124.07s |
| B 本地 WSL vLLM 单 4B（历史） | 单端点 4B | 20/20 | — | 27.02s | 44.65s | 23.78s / 39.47s |
| **C1 云 vLLM 双模型** | **WORKERS=1、调用池=1** | 20/20 | **384.1s** | 191.17s | 370.03s | 166.01s / 353.48s |
| **C2 云 vLLM 双模型** | **WORKERS=4、调用池=4** | 20/20 | **108.0s** | **60.47s** | **102.58s** | 42.12s / 71.73s |

> A/B 为历史记录（配置未逐项对齐），仅作趋势参考；C 组全程开启多 Agent 双模型复核（`multi_agent present=20/20`）。
> **结论：调优后 20 并发 e2e p50 / p95 相对 Ollama 基线降低约 31% / 37%；瓶颈不在 vLLM，而在应用侧并发度**——WORKERS 1→4、调用池 1→4 后总时长 384s→108s（约 3.6 倍），GPU 利用率从接近 0 升到 100%。

---

## 2. 运维测试矩阵（T1–T16）

| 编号 | 场景 | 结果 | 关键数据 |
|---|---|---|---|
| S02 | 单用户（3 题串行） | ✅ | 3/3 done，e2e p50 22.32s / p95 32.06s，`multi_agent present=3/3` |
| T1 | 任务结果留存 `JOB_TTL=600` | ⚠️→已修 | 修复前 +619s 仍 200 done；修复后过期返回 **404**「job 不存在或已过期」，`purge_expired_jobs` 删除过期记录 |
| T2 | 会话上限 `MAX_SESSIONS=200` 淘汰 | ✅（逻辑单测） | 201 个会话 → 淘汰最旧 `s0` 后剩 200；注：仅 MemorySaver 回退模式生效，MySQL 检查点后端不淘汰 |
| T3 | 60 分钟浸泡 | ✅ | **116/116 done**、0 error；e2e **p50 14.2s / p95 23.5s / max 27.3s**；四窗 p95 22.5→23.5→23.2→25.4s（+13%，<30%）；显存 58 次采样恒 **18820 MiB** |
| T4 | 队列上限 `MAX_QUEUE=30`（40 并发提交） | ✅ | 34 接受（4 运行 + 30 排队）/ **6 个 503 受控拒绝**；34/34 done、0 error，158.2s，e2e p50 83.87s / p95 150.52s |
| T5 | 同会话并发 2 条 | ✅ | 第 1 条 200，第 2 条 **429**「这个会话还有问题在排队，等它答完再问」 |
| T7 | 并发阶梯 20 | ✅ | 见第 1 节 C1 / C2 |
| T8 | 显存 / GPU | ✅ | 压测中显存 17684 MiB 稳定、无 OOM；调优后 GPU util 100% |
| T10 | job 结果重复查询 | ✅ | 同一 job 两次 GET 结果一致（8545 bytes） |
| T11 | 缓存 × RBAC | 不适用 | 本次 RBAC 未启用 |
| T12 | vLLM 前缀缓存 | ✅ | 开启（默认）：同一 2579-token 长前缀两次 **0.99s → 0.40s**（约 2.5 倍），`prefix_cache_hits_total=349056`；`--no-enable-prefix-caching`：1.09s → 0.99s，hits=0 |
| T13 | 关页后结果可查 + 重启持久化 | ✅ | 提交后 55s 不轮询再查 → 200 done（result 5923 bytes）；重启 server 后旧 job 仍 200 done |
| T14 | 同 session 多轮指代承接 | ❌→已修 | 修复前「那它的质保金是多少？」要求澄清、未承接；修复后第 1 轮「合同 HT-2026-001 的付款合计是多少？」→`800000.00`，第 2 轮「那它的合同金额是多少？」→`2000000.00`，SQL 带 `WHERE contract_no='HT-2026-001'` |
| T15 | 重启中断 / 恢复 | ✅ | 重启后之前 done 的任务仍可查（MySQL 持久化）；`mark_interrupted` 处理 queued/running |
| T16 | 故障降级（停 4B 端点） | ✅ | 4B 复核 `verdict=error`「复核失败: Connection error.」，8B flag，Supervisor pass，顶层 `consensus=flag`、`requires_human=true`、`human_confirmation=pending`（`review_id=141`）；原回答 `2402.49` 仍返回但挂人工确认，未把连接失败当通过 |

---

## 3. 本轮发现并修复的问题

| 问题 | 修复 | 验证 |
|---|---|---|
| `JOB_TTL` 对 MySQL 后端不生效（结果永不过期、表会增长） | `server.py`：`job_status` 对 done/error 且 `finished` 超过 `JOB_TTL_SECONDS` 返回 404（MySQL 分支、持久化回退、内存快照三处）；`state_store.py` 新增 `purge_expired_jobs(ttl)` 物理清理（MySQL `DELETE` + SQLite），`_cleanup_jobs` 每 60s 触发 | 构造 700s 前完成的 done 任务 → 404；刚完成任务仍 200；purge 删除 9 条过期记录 |
| 同 session 指代追问未承接上一轮合同号 | `graph.py`：新增 `contract_no` 槽位（识别 `HT-yyyy-nnn`），写入 `_SLOT_LABEL`、`_needs_clarify` 与 `_slots_block` 过滤提示 | 见 T14：两轮问答与 SQL 均正确 |

回归：全量 `pytest tests` 通过（1 skipped，0 failed）。

---

## 4. 复现方式（摘录）

```bash
# 云端：两个 vLLM 端点（先 4B 就绪再起 8B，避免并发启动显存测量互相干扰）
vllm serve /root/models/Qwen3-4B-AWQ --served-model-name chatbi-qwen3-4b-awq \
  --host 127.0.0.1 --port 8002 --max-model-len 4096 --gpu-memory-utilization 0.30
vllm serve /root/models/Qwen3-8B-AWQ --served-model-name chatbi-qwen3-8b-awq \
  --host 127.0.0.1 --port 8001 --max-model-len 8192 --gpu-memory-utilization 0.50

# 本机：隔离 CHATBI 实例（MySQL 状态后端）+ 并发压测
PORT=8010 CHATBI_STATE_BACKEND=mysql CHATBI_CHECKPOINT_BACKEND=mysql \
  LLM_PROVIDER=vllm LLM_MODEL=chatbi-qwen3-8b-awq \
  VLLM_BASE_URL_8B=http://127.0.0.1:8001/v1 VLLM_BASE_URL_4B=http://127.0.0.1:8002/v1 \
  MULTI_AGENT_EXECUTORS=vllm/chatbi-qwen3-8b-awq,vllm/chatbi-qwen3-4b-awq \
  CHATBI_MULTI_AGENT=1 CHATBI_WORKERS=4 CHATBI_OLLAMA_POOL=4 python server.py

python scripts/load_test.py --base-url http://127.0.0.1:8010 \
  --concurrency 20 --total 20 --timeout 600 \
  --output eval_reports/deploy_acceptance/cloud_vllm_ops_20261223/load-20-cloud-vllm-w4p4.json
```

## 5. 边界（不夸大）

- 20 并发 p95 约 103s、多 Agent 全链路偏慢，交互演示应保持 `CHATBI_MULTI_AGENT=0`（单轮 8.7s / 6.0s）；
- 未做 SSE 流式、未做真实用户/生产流量验证；
- 真实企业财务数据只在本地私有试点，不上云、不入库、不进本仓库；本文所有测试均基于公开合同域合成数据与公开数据集。
