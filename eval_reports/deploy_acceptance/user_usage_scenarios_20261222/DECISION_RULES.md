# CHATBI 上线决策规则清单（容量 / 等待 / 降级 / 安全 / 回滚）

> 日期：2026-12-22
> 核心原则：**所有阈值先参数化，待目标环境实测基线后由团队冻结；本文不编造未实测数值，不把代码默认值或历史验收值当作上线 SLO。**
> 本文引用的数字只分三类：① 代码/模板现有默认值（说明“现状”）；② 历史验收实测值（必须带场景/架构口径，说明“参考”）；③ 待定占位（用 `<...>` 表示）。
> 本地 8015 与目标架构不得混写；本轮未执行压测/故障注入/重启/回滚。

## 0. 决策总表（上线前必须拍板）

| 编号 | 类别 | 决策问题 | 当前事实（含口径） | 参数化占位 | 冻结依据 |
|---|---|---|---|---|---|
| C1 | 容量 | 首版部署拓扑与 worker/队列/并发配额 | SQLite 必须单 worker；MySQL 后端可多 worker；历史 MySQL+4 worker+vLLM 20/50 通过；多 API 副本未验证 | `CHATBI_WORKERS`、`CHATBI_MAX_QUEUE`、`CHATBI_OLLAMA_POOL`、`EMBED_TIMEOUT_SECONDS` | S03/S04/S06 目标环境 3 轮基线 |
| C2 | 容量 | 多 Agent 是否全量开启、审核台容量 | 历史多 Agent 20 并发 e2e P50 60.877s、50 并发 P50 122.663s/P95 214.091s；50 并发样本 requires_human 46/70 | `CHATBI_MULTI_AGENT`、`CHATBI_MULTI_AGENT_MAX_ROUNDS`、灰度比例 | S03/S06/S12 实测 + 成本/试点审核量 |
| W1 | 等待 | 问题长度、任务等待、网关超时、轮询超时的配套 | 应用限制 2000 字→400；Nginx 模板 `proxy_read_timeout 60s`；多 Agent 历史 P95 214.091s 已超 60s；默认 `job TTL=600s` | `<max_question_chars>`、`<proxy_read_timeout>`、`<client_poll_timeout>`、`<max_task_wait>` | S02/S03/S07 实测后统一定稿 |
| W2 | 等待 | 队列满/同会话拒绝语义与 Retry-After | 队列满 503、同会话 429、`Retry-After: 5`；Nginx limit_req 默认 503，限流小规模实测 40→11×200+29×503 | `<max_queue>`、`<retry_after_s>`、`<reject_rate_limit>` | S05 突发实测 + S03 容量基线 |
| D1 | 降级 | 模型/Embedding/Qdrant/DeepSeek 故障时怎么降级、用户看到什么 | RAG 有摘录/静态话术回退；向量异常静默走 BM25；SQL 明确失败；多 Agent 异常→degraded+requires_human；**无 vLLM↔Ollama 自动切换、无 DeepSeek 熔断/自动回退** | `<degrade_mode>`、`<allow_bm25_only>`、`<health_gate_on_degraded>` | S08/S09/S10 故障注入结果 + 业务对“降级是否可接受”拍板 |
| S1 | 安全 | 生产鉴权、审核台/指标暴露面、滥用限流 | 8015 认证关闭、role 取自请求体；生产模板有 auth/RBAC/网关 Basic Auth 字段但默认未启用；Nginx `/metrics` 已 allow 内网；`/review.html`、`/api/review` Basic Auth 注释 | `CHATBI_AUTH_ENABLED=1`、`CHATBI_RBAC_ENABLED=1`、`<rate_limit>`、`<body_size_limit>` | S13 隔离安全验证 + 上线安全评审 |
| R1 | 回滚 | 触发条件、回滚顺序、版本/配置/索引/数据配套 | 回滚 Runbook 已写未演练；备份恢复到临时目标已实测；生产原地回滚/镜像 tag 回滚/联合恢复未做；无 binlog/PITR | `<rollback_trigger>`、`<rto_target>`、`<rpo_target>`、保留版本数 `<keep_n>` | S15 预发/生产演练；手册建议 RPO≤24h、RTO≤2h 仅为待确认占位 |

---

## 1. 容量类（Capacity）

> 目标：回答“能同时接多少人、排多少队、开多少 worker、GPU/显存怎么分、审核台接得住多少”，而不是先拍一个数。

### 1.1 必须决策项

- [ ] **C1-1 部署拓扑**：首版采用“单 API 进程 + 进程内多 worker 线程 + MySQL”（已验收形态）还是“多 API 副本 + 独立 worker 容器”（未验收）。当前 `server.py` 的 `_jobs` 内存索引与进程内指标不适合直接多副本；`docs/deploy-readiness-checklist.md` 明确“未完成迁移前不直接扩多副本”。
- [ ] **C1-2 队列上限**：`CHATBI_MAX_QUEUE` 代码默认 `30`、`.env.prod.example` 生产模板 `100`、历史多 Agent 并发验收用 `100`。这些是**现状值不是上线阈值**，需结合 S03/S05 实测与内存/数据库承受力决定。
- [ ] **C1-3 worker / 并发池**：`CHATBI_WORKERS` 代码默认 `1`（SQLite 必须 1）；`.env.prod.example` 给 `4`；`CHATBI_OLLAMA_POOL` 本地 Ollama 默认 `1`，vLLM 验收用 `4`。目标 vLLM 是 continuous batching，不能照搬 Ollama 串行直觉，需在目标 GPU 实测。
- [ ] **C1-4 GPU/显存预算**：本机 12GB 显存 / WSL 7.3GB / 主机 15GB 放不下“双 vLLM + Xinference 同时常驻”；目标服务器需明确 GPU 数量/显存分配（vLLM 8B、4B、Xinference bge-m3 是 CPU 还是 GPU、Qdrant 资源、是否同卡共存）。历史有 vLLM `gpu_memory_utilization=0.70` 才与 Ollama bge-m3 共存的教训，但那不是生产标准参数。
- [ ] **C1-5 多 Agent 开关与灰度**：`CHATBI_MULTI_AGENT` 默认 `0`；开启后每任务增加 Planner + 执行模型 + Supervisor 多次调用，历史 50 并发 P95 214.091s、`requires_human=46/70`。需决策首版是否全量/灰度/仅内部试用，并约定审核台与成本容量。
- [ ] **C1-6 审核台容量**：`/api/review` 默认 `limit=50`、无分页参数；`review_pending` 未导出到 Prometheus `/metrics`；多 Agent 高并发会产生大量 pending。需明确审核员数量、并发、待审上限与清理策略。

### 1.2 参数与冻结条件

| 参数/占位 | 现状事实（非上线阈值） | 建议决策 | 冻结所需实测 |
|---|---|---|---|
| `<max_queue_target>` | 默认 30 / 模板 100 / 历史压测 100 | 按拒绝对用户体验与恢复时间定档 | S03 阶梯 + S05 突发恢复 |
| `<workers_target>` | 默认 1；MySQL 历史验收 4 | 按 GPU/DB 承受力定，SQLite 固定 1 | S03 目标形态 3 轮 + S06 浸泡 |
| `<vllm_gpu_mem_budget>` | 历史 0.70 仅为本机共存经验 | 目标 GPU 上按模型/并发压测重定 | S01 冷启动显存峰值 + S03/S06 |
| `<multi_agent_rollout_ratio>` | 默认关闭；历史 20/50 全开通过但延迟高 | 灰度/内部先行，保留紧急关闭开关 | S03/S06 延迟成本 + S12 审核积压 |
| `<review_pending_max>` | 单条审核已验证；无上限 | 需与业务审核 SLA 绑定 | S12 批量 + 试点审核量 |
| `<embed_timeout_s>` | 默认 30s；CPU 131 块约 86s 曾超时，本地重建曾设 300s | 按 CPU/GPU 与并发实测重定 | S09 超时 + 重建演练 |

---

## 2. 等待时长类（Wait / Timeout）

> 目标：统一“用户最多等多久、网关何时断、任务何时算超时、前端何时提示重试”，避免前端/网关/后端各用一套时间。

### 2.1 必须决策项

- [ ] **W1-1 网关与业务超时对齐**：`deploy/nginx.conf` 模板 `proxy_read_timeout 60s`；历史多 Agent 20 并发 P95 97.143s、50 并发 P50 122.663s/P95 214.091s 均超 60s。必须拍板：提高网关超时、改成异步轮询（提交即返回、前端轮询）还是限制多 Agent 仅异步。**不能直接把 60s 网关配置和 200s 级任务一起上线。**
- [ ] **W1-2 提交接口超时与任务总等待分离**：`scripts/load_test.py` 对 POST 提交 HTTP 超时为 `min(30, timeout)`；历史 MySQL 50 并发提交 p95 32.5s 导致客户端先超时但服务端仍落库产生孤儿任务。需明确提交超时、轮询总超时、服务端最大执行/等待时长的独立参数。
- [ ] **W1-3 问题长度与请求体限制**：`server.py` 对 `len(q) > 2000` 返回 400；Nginx 模板有 `client_max_body_size`；前端是否有同一上限未验证。需统一三处并定义超长提示。
- [ ] **W1-4 等待体验与队列满语义**：503 队列满、429 同会话、Nginx limit_req 默认也返 503。需明确拒绝码、`Retry-After` 与前端退避/提示，禁止无限自动重试。
- [ ] **W1-5 任务结果保留与租约**：`CHATBI_JOB_TTL` 默认 `600s`；`CHATBI_JOB_LEASE` 默认 `120s`；MySQL 强杀后 running 最长等租约约 120s 才回收。需决定是否调整，并把这部分时间计入用户等待/恢复 RTO。

### 2.2 参数与冻结条件

| 参数/占位 | 现状事实（非上线阈值） | 建议决策 | 冻结所需实测 |
|---|---|---|---|
| `<proxy_read_timeout>` | 模板 60s | 与任务链路分档，或改异步轮询避免网关截断 | S02 单用户 + S03 并发 + S07 慢请求 |
| `<max_task_exec_s>` | 多 Agent 历史 max 224.901s | 超过需取消/降级/告警还是允许后台继续 | S07 + S06 |
| `<max_queue_wait_s>` | 历史 50 并发 queue_wait P95 193.202s（多 Agent） | 按用户体验与容量定，超时给明确提示 | S03 各档 + S05 |
| `<retry_after_s>` | 代码现状 5s | 突发下避免重试风暴，可退避 | S05 突发 |
| `<client_poll_timeout>` | 压测脚本 300s；Nginx 60s | 与网关/任务时长统一口径 | S05/S07 |
| `<max_question_chars>` | 应用现状 2000 字 | 与前端/网关一致；超限明确 400 | S07 边界 |
| `<job_ttl_s>` / `<job_lease_s>` | 默认 600s / 120s | 按查询窗口与故障恢复 RTO 定 | S11 重启 + S15 回滚 |

---

## 3. 降级类（Degradation）

> 目标：明确“哪个依赖挂了还能答、怎么答、怎么告诉用户、什么时候必须拒答/转人工”，不能把降级包装成正常。

### 3.1 必须决策项

- [ ] **D1-1 模型服务挂（S08）**：现状 `/api/health` 会 `degraded`；worker 执行异常把 job 标 error；RAG 在模型不可用时回退“命中语料摘录/静态话术”；SQL 明确失败；多 Agent 异常→`degraded` + `requires_human=true`。**没有实现运行时 vLLM→Ollama 自动切换**。需决定：是否熔断/摘流、是否人工切换、降级答案是否允许对外。
- [ ] **D1-2 Embedding / Qdrant 故障（S09）**：`vector_store` auto 优先 Qdrant→回退 FAISS→两者不可用则 BM25；`_hybrid_search` 中向量检索异常会静默置空继续走 BM25；`rag_answer` 命中不变时 source 仍显示“RAG混合检索(向量+BM25)”。需决定：BM25-only 是否允许、是否必须显式标识降级/拒答、是否修正 source 标签口径。
- [ ] **D1-3 DeepSeek 故障（S10）**：`_multi_agent_review` 捕获异常返回 `degraded` + `requires_human=true`；未实现配额熔断/限流/自动回退/成本统计；未配 Key 时 planner 退回本地模型。需决定：多 Agent 故障时主链路保持可用是否可接受、degraded 如何展示与审核、是否补熔断/预算控制，或首版关闭多 Agent 上线。
- [ ] **D1-4 健康检查与入口联动**：当前 `/api/health` degraded 不会自动阻止 Nginx 转发；需决定入口是否按健康门控（人工/自动）、告警阈值与恢复条件。
- [ ] **D1-5 降级可观测**：现有 `alerting.py` 有 `queue_depth=20`、`request_seconds=60`、`failure_rate=0.20`、`min_jobs_for_rate=5` 三条阈值（代码现值，非业务冻结值）；Prometheus 6 条规则，但无 P95、5xx、`review_pending`、DeepSeek 429/超时、模型/Embedding/Qdrant 探活告警，且无通知渠道/未做触发演练。需补齐或明确接受人工巡检。

### 3.2 参数与冻结条件

| 参数/占位 | 现状事实 | 建议决策 | 冻结所需实测 |
|---|---|---|---|
| `<degrade_mode_per_dependency>` | 模型/向量/外部 API 各有不同兜底 | 逐依赖定义：正常/降级/拒答/转人工 | S08/S09/S10 故障注入 |
| `<allow_bm25_only>` | 代码现状会静默走 BM25 | 是否允许 + 用户提示 + source 口径 | S09 + 检索质量抽样 |
| `<degraded_to_human>` | 多 Agent 异常会 requires_human=true | 保留强制转人工，禁止 degraded 当 pass | S10 |
| `<health_gate>` | health degraded 不自动摘流 | 是否入口摘流/告警/降级页 | S01/S08/S09 |
| `<alert_thresholds>` | queue 20 / request 60s / failure 20%；无通知 | 先参数化，接通知渠道并演练后冻结 | S05/S06 + 告警演练 |

---

## 4. 安全类（Security）

> 目标：防止“演示即上线”。本地 8015 的认证关闭配置不能被当作生产可接受状态。

### 4.1 必须决策项

- [ ] **S1-1 生产强制认证**：`CHATBI_AUTH_ENABLED` 默认 `0`（本地兼容），生产必须 `1`；`CHATBI_RBAC_ENABLED` 生产必须 `1`；配置强随机 `CHATBI_ACCESS_TOKEN` / `CHATBI_ROLE_TOKENS` / `CHATBI_AUTH_SECRET` 并定期轮换。8015 现状：无凭据可调 `/api/review/1/decision`、`role` 取自请求体，仅可演示。
- [ ] **S1-2 审核台与指标暴露面**：`deploy/nginx.conf` 的 `/review.html`、`/api/review` Basic Auth 与 IP 白名单默认注释未启用；`/metrics`、`/api/metrics` 仅内网 allow；`/api/health` 无需鉴权。需决定生产启用 Basic Auth/SSO + 内网 allowlist，禁止公网裸奔。
- [ ] **S1-3 防越权与防提权**：已实测（MySQL 验收）无令牌 401、auditor 审批 403、请求体伪造 role 无效、admin/finance 审批留痕、重复决定 409（修复后）；仍需在目标环境 + 认证开启下复验，并覆盖跨部门/多副本。
- [ ] **S1-4 滥用与限流**：Nginx 模板有 `limit_req_zone`（api 20r/s、chat 5r/s、review 2r/s 等配置现值）与 `limit_conn`，实测仅单来源 40/25 并发小规模；需按真实流量定阈值，并验证慢连接、超长请求体、刷接口、重试风暴。
- [ ] **S1-5 内容与模型安全**：`eval_safety.py` 覆盖 PII 脱敏、输出敏感词过滤、SQL 写操作/危险关键字/非白名单表列/UNION 拦截（脚本定义 13 项）；SQL 护栏仍在主链路。**未覆盖提示注入/越狱/系统提示泄露/其他部门诱导查询**，需补用例并定义拒答策略。
- [ ] **S1-6 密钥与合规**：禁止真实密钥/口令/证书入 Git；`.env.prod` 权限与注入、Secret Manager/轮换、DeepSeek 数据出网合规评审需在上线前确认；当前本地证据不含真实密钥，但仍需检查日志脱敏与访问控制。
- [ ] **S1-7 安全事件响应**：异常访问审核台/指标暴露/口令泄露/大规模滥用时的封禁、告警、留痕与回滚流程需拍板并演练。

### 4.2 参数与冻结条件

| 参数/占位 | 现状事实 | 建议决策 | 冻结所需实测 |
|---|---|---|---|
| `<auth_required>` | 8015 认证关闭；生产模板可开 | 生产强制开启，禁止关闭上线 | S13 隔离验证 + 上线检查 |
| `<rate_limit_api/chat/review>` | Nginx 模板现值 20/5/2 r/s、burst 10/10/10 | 按正常与突发流量调参，明确 429/503 语义 | S05/S13 压测 |
| `<body_size_limit>` | Nginx client_max_body_size 模板存在 | 与 2000 字上限匹配，验证 413 | S07 |
| `<authz_matrix>` | 角色 admin/finance/auditor/user；审核仅 admin/finance | 固化矩阵并回归 | S13 + RBAC 用例 |
| `<prompt_injection_reject_policy>` | 当前未纳入评估 | 定义拒答与审计规则 | S13 新增用例 |
| `<security_alert_channel>` | 无通知渠道/未验收送达 | 上线前接通并演练 | S13/S15 |

---

## 5. 回滚类（Rollback）

> 目标：出问题时能快速止损并说清“回滚什么、丢什么、谁批准、怎么验证”。当前只有 Runbook 与局部备份恢复演练，**未做生产原地回滚演练**。

### 5.1 必须决策项

- [ ] **R1-1 触发条件与决策人**：沿用/确认手册第 10.1 节触发条件：health 持续 degraded、preflight/核心 smoke 失败、SQL 结果与发布前不一致、错误率/积压/慢请求告警持续、大面积 5xx/503、安全事件、索引/模型切换后检索质量下降或 manifest 不一致。需明确谁有权宣布回滚与审批链。
- [ ] **R1-2 回滚顺序**：保留现场→摘入口/停写→应用/镜像回滚→配置回滚→索引回滚→模型服务回滚→数据回滚（最后且需业务确认）→回滚后 smoke→复盘。需确认数据回滚不与其他步骤并行、不擅自 `DROP`/覆盖。
- [ ] **R1-3 版本/配置/索引/数据成套匹配**：代码回滚后若索引/embedding provider 已变，旧代码可能不兼容新向量空间；本地 Qdrant 回滚需停 app 后再 `update_kb.py --rollback latest`，Server 模式拒绝本地目录伪回滚，需 Qdrant 服务端快照恢复；SQLite 恢复需停服替换并清 `-wal`/`-shm`；MySQL 生产原地恢复需 `--allow-same-db --recreate` 且会 `DROP DATABASE`，必须维护窗口与审批。
- [ ] **R1-4 备份与目标**：已有 `backup_restore.py` 与 `auto_backup.py` 本机验证；未接目标主机定时调度、异地/加密、失败告警、binlog/PITR。需拍板备份频率、保留份数、存放位置、恢复校验与演练节奏（`<backup_interval>`、`<keep_n>`）。
- [ ] **R1-5 RPO/RTO 目标**：手册第 775 行建议 `RPO≤24h`、`RTO≤2h` 明确是“需团队确认、不是实测”；现有本机小数据量恢复耗时（MySQL 2.764s、SQLite 0.310s、Qdrant 0.485s）**不含**应用重启、外部依赖就绪与业务 smoke，不能当生产 RTO。需先定目标，再通过 S15 演练校准。
- [ ] **R1-6 回滚演练与审批**：生产原地回滚、镜像 tag 回滚、应用+DB+索引联合恢复未演练；属于 `destructive_requires_approval`。需在上线前安排隔离/预发演练，生产演练单列审批窗口。

### 5.2 参数与冻结条件

| 参数/占位 | 现状事实 | 建议决策 | 冻结所需实测 |
|---|---|---|---|
| `<rollback_trigger>` | 手册有文字条件，无量化阈值 | 与告警/健康/smoke 对齐 | S15 + 告警演练 |
| `<rpo_target>` / `<rto_target>` | 仅建议占位 RPO≤24h / RTO≤2h；本机局部恢复耗时不完整 | 团队确认后写入发布规范 | S15 预发/生产演练（含应用重启+smoke） |
| `<backup_interval>` / `<keep_n>` | `auto_backup.py` 可 `--once/--keep`，未接调度 | 按变更频率/数据量定 | S15 演练 |
| `<index_rollback_mode>` | 本地备份回滚；Server 需快照；无自动恢复 | 固定操作手册与演练 | S14/S15 |
| `<rollback_drill_owner>` | 未演练 | 指定负责人、窗口、验收清单 | S15 |

---

## 6. 冻结流程（怎么把占位变成正式阈值）

1. **先参数化**：把本文所有 `<...>` 落到配置/发布清单，不以口头约定代替。
2. **再实测**：按 `BASELINE_STATUS.md` 的最小 P0 清单在隔离/目标环境采集基线；每项至少记录环境（本地闭环 vs 目标架构）、并发、样本量、版本、时间。
3. **后评审冻结**：容量/等待/降级/安全/回滚五类分别评审，冻结值与冻结日期写入发布记录；变更阈值走变更审批。
4. **不满足则不宣称**：没有目标环境证据时，对外只用“本地已验证/历史验证/未实测”三分法表述，不把历史 vLLM/MySQL 并发数据写成当前 8015 或生产 SLO。
