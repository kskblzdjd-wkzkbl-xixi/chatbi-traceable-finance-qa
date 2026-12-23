# 用户使用 / 上线场景集基线状态（封盘必交）

> 日期：2026-12-22
> 配套文件：`ops_scenarios.json`、`OPS_SCENARIO_MATRIX.md`、`DECISION_RULES.md`
> 口径：本文件只做“已有证据 / 未实测边界 / 后续安全执行清单”的映射；**未执行**任何压测、故障注入、重启、回滚或服务操作，未触碰 8015 状态库。历史 vLLM/MySQL 数据只可作参考，不混写成本地闭环成绩。

## 1. 当前可确认的已有证据

| 场景 | 当前证据结论 | 证据来源 |
|---|---|---|
| S01 冷启动 | **部分**：有 8015 就绪快照 `uptime_s=142.4`、checks 全 ok；无冷/热启动首问耗时 | `local_ollama_xinference_20261222/health.json` |
| S02 单用户基线 | **部分**：SQL 2402.49 多 Agent 通过、RAG 4 来源通过、`review_id=1` 批准与审计入队通过；单条 e2e 时延分布未单独统计 | `SUMMARY.md`、`sql_multi_agent_result.json`、`rag_result.json`、`review_action_result.json` |
| S03 并发阶梯 | **未在 8015 实测**；历史仅作口径参考：Ollama MySQL 20 通过、50 未通过；MySQL+4 worker+vLLM 20/50 通过；单 4B 多 Agent 20/50 通过 | `docs/deploy_acceptance_mysql_real.md`、`docs/deploy_acceptance_vllm_mysql_workers.md`、`docs/deploy_acceptance_multi_agent_concurrency.md` |
| S04 混合负载 | **部分**：历史有 SQL/RAG/公开 ADS 混合轮询；本地闭环未混合压测 | 历史 `load_test` 证据 |
| S05 突发/队列满 | **部分**：Nginx 小规模限流 40→11×200+29×503 实测；本地应用队列打满未实测 | `docs/deploy_acceptance_nginx_compose.md` |
| S06 持续压测 | **未实测** | — |
| S07 长输入/慢请求 | **部分**：2000 字上限与 Nginx `proxy_read_timeout 60s` 为代码事实；多 Agent 历史 P95 214.091s 暴露超时口径冲突；长输入边界未实测 | 历史多 Agent 并发报告 |
| S08 模型服务挂 | **未实测**：健康 degraded、任务 error 代码路径已存在；无 vLLM↔Ollama 自动切换 | 代码与 8015 边界 |
| S09 Embedding/Qdrant 故障 | **未实测**：正常检索 118 块 Hit@1 19/20 有证据；Qdrant 快照恢复（131 点）有历史证据；故障降级未注入 | 本地检索评测、历史 Qdrant 验收 |
| S10 DeepSeek 超时/429/额度 | **未实测（故障）**：正常调用 20/50 多 Agent 0 降级有历史记录；配额熔断/自动回退未实现 | 历史并发验收 |
| S11 进程崩溃/重启 | **部分**：MySQL 租约回收/强杀恢复有历史证据；SQLite 崩溃重启与重复执行未系统测 | 历史 MySQL 验收、代码 `mark_interrupted` |
| S12 人工审核积压 | **部分**：单条批准 + 审计 + 重复决定 409 已测；批量积压/SLA 未测 | 本地审核证据、历史 RBAC 验收 |
| S13 安全与滥用 | **部分**：历史鉴权/RBAC/防 body 提权 17 项和 `eval_safety.py` 13 项存在；8015 认证关闭、role 取自请求体，仅本地演示级 | 本地报告边界、历史认证验收 |
| S14 配置/索引不一致 | **部分**：provider 变化触发 full rebuild 118 块、检索评测通过；配置错配组合未故障注入 | 本地验收报告 |
| S15 版本切换/回滚 | **部分**：备份恢复到临时目标有历史证据；生产原地回滚、镜像 tag 回滚、应用+DB+索引联合恢复未演练 | 历史备份恢复报告 |
| S16 多 API 副本/独立 worker | **未实测**：MySQL 共享 checkpoint 跨进程通过；未起 2 个 API 副本做切换 | 历史 checkpoint 验收 |

## 2. 本轮封盘不宣称的内容

- 不宣称 8015 已完成并发阶梯、持续压测、故障注入、安全攻击或生产原地回滚。
- 不把历史 MySQL 4 worker / vLLM 数据写成“本地 Ollama 闭环已复现”。
- 不把 118 块本地索引与旧 131 块临时索引混为同一索引。
- 不把 8015 的 `review_id=1`（`verdict=pass`、仅 `requires_human=true`、已人工批准）与历史双 vLLM 的 `flag` 结果混写。

## 3. 下一步最小 P0 清单（需在隔离实例执行，不得直接压 8015）

1. **S02 补充**：记录 SQL/RAG/多 Agent 单用户 e2e 与阶段耗时，作为本地基线。
2. **S03 安全阶梯**：隔离临时实例 + 临时状态库跑 1/5/20 并发（50 并发留待服务器/审批），记录 P50/P95、超时、排队。
3. **S05/S07 边界**：隔离实例设置小 `MAX_QUEUE`、长输入测试，验证 503/429 与超时返回。
4. **S08–S10 故障注入**：隔离实例指向死端点/mock 超时，验证健康状态、任务 error、RAG 降级与不自动放行。
5. **S11 崩溃恢复**：隔离 SQLite 实例重启，验证状态与不重复执行。
6. **S15 回滚演练**：仅使用备份到临时目标；生产原地回滚需单独审批。

> 任何破坏性场景（停止共享模型服务、生产数据/索引恢复、原地回滚）必须单独获得批准；本文件仅作为封盘场景基线，不代表这些场景已执行。
