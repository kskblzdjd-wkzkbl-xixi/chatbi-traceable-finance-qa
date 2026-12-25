# CHATBI MySQL 状态后端 + 多 worker + 鉴权 + 并发真实验收记录

- 验收日期：2026-12-22（Asia/Shanghai）
- 验收范围：真实 MySQL 3306 状态表、真实 MySQL 任务队列 + 2 worker、鉴权/RBAC/审核决定、`deploy_smoke.py` quick 冒烟、真实 Ollama 下的 20/50 并发压测、重启恢复与端口收尾
- 仓库：`C:\Users\26647\Desktop\CHATBI-github`
- 结论速览：
  - DDL / 建表 / 鉴权 / 冒烟 / 20 并发 / 重启恢复：**通过**
  - 50 并发（`--concurrency 50 --total 50 --timeout 300`）：**未通过（客户端口径）**，详见第 5、7 节；未重试，如实记录
  - 未修改任何应用代码；未触碰 8000 端口 SQLite 旧进程（PID 54808，验收结束时仍监听 8000）
  - 证据目录：`eval_reports/deploy_acceptance/real_mysql_20261222_134425/`

> 说明：本记录不包含任何真实密钥。环境中的测试令牌（`tok-*`）均为验收临时口令；仓库 `.env` 中的真实 DeepSeek Key 未被使用或写入本文件（进程环境覆盖 `CHATBI_MULTI_AGENT=0`，全程只调用本地 Ollama `qwen3:8b` + `bge-m3`）。

---

## 1. 环境与隔离

| 项 | 值 |
|---|---|
| MySQL | `127.0.0.1:3306`，`root`/空密码，库 `finance_chatbi`（`settings.DB`） |
| Ollama | `http://127.0.0.1:11434`（`qwen3:8b` / `bge-m3`），与宿主其它进程共享 |
| 隔离服务端口 | `127.0.0.1:8010`（验收完成已关闭） |
| 旧服务 | `127.0.0.1:8000`（SQLite 旧进程，PID 54808）——未停止、未重启、未修改 |
| 认证/队列参数 | `CHATBI_AUTH_ENABLED=1`、`CHATBI_RBAC_ENABLED=1`、`CHATBI_WORKERS=2`、`CHATBI_MAX_QUEUE=100`、`CHATBI_MULTI_AGENT=0`、`CHATBI_OLLAMA_POOL` 默认 1 |

> 注意：仓库 `.env` 中写有 `CHATBI_MULTI_AGENT=1`；`settings.py` 读取 `.env` 用 `os.environ.setdefault`，因此启动子进程时显式传入 `CHATBI_MULTI_AGENT=0` 覆盖生效（启动日志中 `multi_agent` 未启用，结果中 `multi_agent=none`）。

---

## 2. 步骤 1：MySQL 状态表 DDL

执行脚本：`eval_reports/deploy_acceptance/real_mysql_20261222_134425/apply_ddl.py`（按 `;` 拆分 `sql/state_tables_mysql.sql`，使用 `settings.DB` 通过 pymysql 逐条执行，然后 `SHOW CREATE TABLE` + `information_schema` 汇总）。

执行结果（`ddl_apply_summary.json`）：
- 执行语句数：6；错误：0
- 6 张状态表全部存在，初始行数均为 0：

| 表 | 存在 | 列数 | 索引 | 初始行数 |
|---|---|---|---|---|
| `jobs` | 是 | 16 | `PRIMARY(job_id)`、`idx_jobs_status_created(status,created)`、`idx_jobs_session_status(session_id,status)` | 0 |
| `audit` | 是 | 11 | `PRIMARY(id)` | 0 |
| `feedback` | 是 | 9 | `PRIMARY(id)` | 0 |
| `query_log` | 是 | 10 | `PRIMARY(id)` | 0 |
| `review_queue` | 是 | 13 | `PRIMARY(id)`、`uq_review_queue_job(job_id)`、`idx_review_queue_status_ts(status,ts)` | 0 |
| `review_events` | 是 | 8 | `PRIMARY(id)`、`idx_review_events_ts(ts)` | 0 |

关键列核对：`jobs` 含 `worker_id`、`lease_until`、`role`、`dept`、`kind`、`request_id`、`log_id`；`review_queue` 含 `status` 默认 `pending`、`reviewer`、`decision_note`、`decided_ts`、`meta_json`。业务库原有表（`contract_tb`、`pub_*`、`audit_log_tb` 等）未被修改。

---

## 3. 步骤 2：隔离启动 8010（MySQL 后端 + 鉴权）

启动方式：在仓库目录后台运行 `python -u server.py`，环境变量覆盖如下（测试令牌）：

```
PORT=8010
CHATBI_HOST=127.0.0.1
CHATBI_STATE_BACKEND=mysql
CHATBI_WORKERS=2
CHATBI_MAX_QUEUE=100
CHATBI_MULTI_AGENT=0
CHATBI_AUTH_ENABLED=1
CHATBI_RBAC_ENABLED=1
CHATBI_AUTH_SECRET=test-secret
CHATBI_ROLE_TOKENS=admin=tok-admin-123,finance=tok-fin-123,auditor=tok-aud-123
CHATBI_ACCESS_TOKEN=tok-access-123
PYTHONUNBUFFERED=1
```

启动日志（`server_8010_run.log` 第 2 条）：

```json
{"msg": "startup", "version": "2.0.0", "state_backend": "mysql", "interrupted_jobs": 0,
 "reclaimed_jobs": 0, "workers": 2, "max_queue": 100, "rbac": true, "ollama_pool": 1, "scheduler": false}
```

`GET http://127.0.0.1:8010/api/health`（无需鉴权）：

```json
{"status":"ok","version":"2.0.0","uptime_s":1.6,"checks":{"mysql":"ok","ollama":"ok"},"queue_len":0,"state_backend":"mysql"}
```

> 生命周期踩坑记录：第一次用 `subprocess.Popen(..., DETACHED_PROCESS)` 启动的 PID 66512 在父 Shell 命令结束时被环境回收（仅日志 `server_8010.log`/`server_8010.err.log` 留存）；随后改用持久后台 Shell 运行，服务正常存活。另：结束时仅停止后台 Shell 并不会杀掉 Python 子进程，最终用 `taskkill /PID <pid> /T /F` 显式终止并验证端口关闭（`stop_verify.json`）。

---

## 4. 步骤 3：鉴权 / RBAC / 人工审核 HTTP 检查

脚本：`auth_checks.py`，结果：`auth_checks.json`（17/17 通过，含 1 条“观察项”）。

| 检查项 | 结果 | 证据摘要 |
|---|---|---|
| `/api/chat` 无令牌 | PASS | HTTP 401 `缺少身份凭证（Authorization: Bearer 或 X-Access-Token）` |
| `/api/chat` 无效令牌 | PASS | HTTP 401 `身份令牌无效` |
| `/api/review` 无令牌 | PASS | HTTP 401 |
| auditor 令牌提问（请求体伪造 `role=admin, dept=总部`） | PASS | HTTP 200 `job_id=daaaa822b781`；任务 done，`intent=sql`、`source=SQL查询 1 行`、`sql_present=True`；MySQL `jobs` 行 `role='auditor'`、`dept=NULL` → 请求体角色未提权 |
| `GET /api/review?status=all`（auditor 令牌） | PASS | HTTP 200，可读取队列 |
| auditor 令牌对审核项做决定（请求体再伪造 `role=admin, reviewer=hacker`） | PASS | HTTP 403 `认证开启时只有 admin/finance 可执行人工确认决定（auditor/user 只读）`；DB 记录仍为 `pending`、`reviewer=NULL` |
| 通用访问令牌（默认角色 `user`）提问（请求体 `role=admin`） | PASS | HTTP 200 已入队 |
| `user` 角色做审核决定 | PASS | HTTP 403 |
| admin 令牌批准审核项 id=3（请求体伪造 `role=auditor, reviewer=forged`） | PASS | HTTP 200；`status=approved`、`reviewer='token:admin'`；`review_events` 落库 `action=approved, reviewer=token:admin, role=admin, note='acceptance approve'` |
| finance 令牌驳回审核项 id=4 | PASS | HTTP 200；`status=rejected`、`reviewer='token:finance'`；`review_events` 落库 `action=rejected, reviewer=token:finance, role=finance` |
| 不存在的审核项 id=999999（admin） | PASS | HTTP 404 `人工确认记录不存在` |
| 观察项：对已批准项 id=3 再次执行 decision | 观察 | HTTP 200，状态被改为 `rejected`（`re-decision` 无 pending 状态保护，见第 7 节发现 3） |

审核测试数据说明：`CHATBI_MULTI_AGENT=0` 时正常问答不会产生 `review_queue` 项，因此验收直接向 MySQL `review_queue` 写入了 4 条明显标记 `[ACCEPTANCE-SEED-*]` 的测试待审项（id 1~4，其中 id 1/2 来自首次服务被回收前的一次播种尝试，id 3/4 来自正式测试），对应 `review_events` 7 条。验收结束时：id 1/2 `pending`，id 3 被 admin 批准后再被重复决定改为 `rejected`（`approved` 与 `rejected` 两条事件都在），id 4 `rejected`。

---

## 5. 步骤 4：`deploy_smoke.py` quick 冒烟

命令：

```powershell
python scripts/deploy_smoke.py --base-url http://127.0.0.1:8010 --token tok-admin-123 --mode quick --json --timeout 180
```

结果（`smoke-quick.json`）：`overall=PASS`，`passed=6, failed=0, skipped=1, required_failed=0`，退出码 0。

| 检查 | 结果 | 关键证据 |
|---|---|---|
| health | PASS | HTTP 200，`status=ok`，`checks={'mysql':'ok','ollama':'ok'}`，`version=2.0.0` |
| readiness | SKIP | `/api/ready` 404（脚本约定跳过） |
| chat_sql（天晟2026Q2服务类收款合同税额合计） | PASS | 8.044s，`intent=sql`，`source=SQL查询 1 行`，`sql=yes`，`provenance=yes` |
| chat_rag（对甲签证为什么要三方确认？） | PASS | 8.197s，`intent=rag`，`source=RAG混合检索(向量+BM25)`，`sources=4`，`provenance=yes` |
| chat_public_ads（2024财年联邦合同金额最高的授予机构） | PASS | 8.688s，`intent=sql`，`source=SQL查询 1 行`，`sql=yes`，`provenance=yes` |
| review_pending | PASS | HTTP 200（pending 2，total 4；quick 模式允许 pending 存在） |
| metrics | PASS | HTTP 200，keys=24，queue_len=0，jobs_submitted=5，alerts=0 |

说明：admin 角色令牌能通过冒烟（脚本同时发送 `Authorization: Bearer` 与 `X-Access-Token`）；`jobs_submitted=5` 为本进程累计（此前 2 条鉴权测试问答 + 3 条冒烟问答）。

---

## 6. 步骤 5：真实 Ollama 并发压测

问题文件 `questions.json`（3 条，SQL / 公开 ADS / RAG 各 1 条，轮询分配）：

```json
[
  {"question": "2026年二季度服务类收款合同税额合计多少？", "category": "sql"},
  {"question": "2024财年联邦合同金额最高的授予机构是谁？", "category": "public_ads"},
  {"question": "对甲签证为什么要三方确认？", "category": "rag"}
]
```

### 6.1 20 并发 / 20 总任务

命令：

```powershell
python scripts/load_test.py --base-url http://127.0.0.1:8010 --token tok-admin-123 `
  --questions eval_reports\deploy_acceptance\real_mysql_20261222_134425\questions.json `
  --concurrency 20 --total 20 --timeout 300 `
  --output eval_reports\deploy_acceptance\real_mysql_20261222_134425\load-20-ma0.json --label real-20-ma0
```

结果（`load-20-ma0.json`）：**20 提交全部 HTTP 200 接受，20/20 done，0 rejected/0 error/0 timeout，无 503/429**，总耗时 170.278s。

| 指标 | min | p50 | p95 | p99 | max | mean |
|---|---|---|---|---|---|---|
| submit（POST /api/chat 响应）s | 5.492 | 10.417 | 11.017 | 11.157 | 11.192 | 9.782 |
| queue_wait（提交→首次观测 running/终态）s | 3.804 | 67.261 | 133.012 | 141.092 | 143.112 | 67.089 |
| e2e（提交→轮询到 done）s | 18.060 | 92.081 | 159.571 | 167.648 | 169.668 | 91.514 |

- 完成 intent 分布：`sql=14`、`rag=6`
- 分问题：sql 7/7 done，public_ads 7/7 done，rag 6/6 done
- 单任务实际执行约 8~10s/个（受 `OLLAMA_POOL_SIZE=1` 串行约束），20 个串行约 170s，与总耗时一致。
- **注意**：POST /api/chat 自身 p50 已到 10.4s、max 11.2s，显著高于正常值（见第 7 节发现 1：每次提交新建 5~6 个 MySQL 连接）。

### 6.2 50 并发 / 50 总任务（未通过，如实记录）

命令：

```powershell
python scripts/load_test.py --base-url http://127.0.0.1:8010 --token tok-admin-123 `
  --questions eval_reports\deploy_acceptance\real_mysql_20261222_134425\questions.json `
  --concurrency 50 --total 50 --timeout 300 `
  --output eval_reports\deploy_acceptance\real_mysql_20261222_134425\load-50-ma0.json --label real-50-ma0
```

结果（`load-50-ma0.json`，未重试）：

```text
counts: total=50, submit_accepted=31, submit_rejected=0, submit_error=19,
        done=8, job_error=0, timeout=23, poll_error=0, internal_error=0, success=8, failed=42
submit_http_status_counts: {"200": 31, "0": 19}
job_status_counts: {"timeout": 23, "done": 8}
duration_s: 331.872
```

| 指标 | min | p50 | p95 | p99 | max | mean |
|---|---|---|---|---|---|---|
| submit s（50 次，含 19 次超时） | 8.866 | 25.568 | 32.548 | 32.554 | 32.556 | 24.102 |
| queue_wait s（10 个被观测到 running 的任务） | 25.693 | 34.317 | 175.604 | 237.145 | 252.530 | 64.759 |
| e2e s（仅 8 个 done） | 37.316 | 60.170 | 212.694 | 263.041 | 275.628 | 88.720 |

- 分问题（attempted / accepted / done / timeout）：sql 17/9/3/6；public_ads 17/12/1/11；rag 16/10/4/6。
- 错误构成：
  - 19 条 `submit_error`：客户端 `TimeoutError: timed out`（HTTP 状态码 0），原因是压测脚本对 POST /api/chat 的 HTTP 超时为 `min(30, timeout)`=30s，而 50 并发提交时服务端响应 p50=25.6s、p95=32.5s，19 个客户端的 POST 在 30s 先超时；
  - 23 条 `timeout`：已拿到 job_id，但 300s 内任务仍未完成，最后观测状态均为 `queued`；
  - 0 条 503/429 队列拒绝（`CHATBI_MAX_QUEUE=100` 未被触发）。
- **重要事实（不丢任务但产生“孤儿任务”）**：压测结束后核对 MySQL，`jobs` 表总行数 = 75 = 冒烟 3 + 鉴权问答 2 + 20 并发 20 + 50 并发 50，即 19 个提交超时的请求最终仍在服务端落库成 job（客户端未拿到 job_id）；`query_log` 同样 75 行。没有 503 拒绝，也没有 job 丢失。
- 时间线补充：50 并发测试结束后（客户端全部退出），服务端仍有 33 个 queued + 2 个 running 在消化；继续等待 471s 仅从 done=40 推进到 done=40（期间 2 个 running 长时间不结束，见日志 `job_done ms=557744.6` 等），属于明显异常的长尾执行耗时；随后执行重启恢复（第 7 节），重启后队列继续消费至 done=68，仍余 5 queued + 2 running 未在验收窗口内完成。
- **结论：50 并发项按客户端观测（31/50 被 HTTP 接受、8/50 在 300s 内 done、19/50 提交超时）不通过，不能宣称“50 并发通过”。**

> 未测试项：按要求跳过 `CHATBI_MULTI_AGENT=1` 的真实多 Agent 链路（避免触发 DeepSeek 外部调用/费用），因此本轮不覆盖多 Agent 人工审核自动入队链路。

---

## 7. MySQL 行校验、worker/租约、重启恢复与收尾

### 7.1 worker_id / lease 字段采样

`db_sampler.py` 在压测期间每 ~0.4s 采样 `jobs`，共 1035 条样本（`db_sampler.jsonl`、`db_sampler_summary.json`）：
- 观测到 2 个 worker：`61808-6f623351-w0`、`61808-d791382f-w1`（与 `CHATBI_WORKERS=2` 一致，worker_id 格式 `{pid}-{uuid}-w{i}`）
- running 行的 `worker_id` 非空、`lease_until` 非空（默认 `CHATBI_JOB_LEASE=120s`，日志中心跳线程按 1/3 租约即约 40s 续租）
- 观察：任务进入 `done/error` 时 `state_store.save_job` 会把 `worker_id`、`lease_until` 置 NULL，因此完成后的 jobs 行不再保留执行 worker 归属（仅活跃任务可见），见发现 4。

### 7.2 重启前快照（`snapshot_before_restart.json`）

- `jobs=75`：done=41，queued=32，running=2
- `audit=41`（sql 26 / rag 15），`query_log=75`（done=41，其余 34 为尚无终态）
- 完整性校验：`done_jobs_without_result=0`、`jobs_without_query_log=0`、`query_log_without_job=0`、`audit_without_job=0`、同一会话无重复活跃任务
- `review_queue=4`、`review_events=7`

### 7.3 重启恢复验证（`server_8010_restart.log`、`post_restart_checks.json`）

- 停止 8010 后重新以相同环境变量启动，启动日志：

```json
{"msg": "startup", "state_backend": "mysql", "interrupted_jobs": 0, "reclaimed_jobs": 2, "workers": 2, ...}
{"msg": "job_claimed", "job": "2c14a579d0b1", "worker": "5612-b5306adb-w0"}
{"msg": "job_claimed", "job": "9a971dfcb344", "worker": "5612-71f859e4-w1"}
```

  - 强制停止前处于 `running` 的 2 个任务，其租约在重启时已过期（脚本 `expire_one_lease.py` 还额外将其中一个 `lease_until` 改为过去时间）：启动时 `reclaim_expired_jobs()` 回收 `reclaimed_jobs=2`，新进程的 2 个 worker 立即重新认领执行；
  - `GET /api/health`：HTTP 200，`status=ok`、`state_backend=mysql`、`queue_len=31`（重启后仍能看到队列中待处理任务，说明队列在 DB 持久化）；
  - 重启后通过 HTTP 读取历史完成任务 `7b6af9608437`：HTTP 200，`status=done`，`intent=sql`，`sql_present=true` → 结果持久化可查；
  - 重启后 `GET /api/review?status=all`：HTTP 200，4 条审核记录（id 1/2 pending、id 3/4 rejected）、7 条 events、`review_pending=2, review_rejected=2` → 审核队列与事件持久化；
  - 重启后 `9a971dfcb344` 在被重新认领后 25s 内已完成（`status=done`）；
  - 继续等待队列消化：done 从 41 → 68（`wait_drain.py` 两轮输出），随后 2 个 running 任务再次长时间停滞（>2 分钟无推进），5 个 queued 保留。

### 7.4 最终快照（`snapshot_final.json`，8010 已停止后采集）

- `jobs=75`：`done=68`，`queued=5`，`running=2`
- `audit=68`（sql 46 / rag 22）；`query_log=75`（done=68，7 条无终态）
- 完整性：`done_jobs_without_result=0`、`jobs_without_query_log=0`、`query_log_without_job=0`、`audit_without_job=0`
- `review_queue=4`、`review_events=7`、`feedback=0`
- 残余 7 个未完成任务（5 queued + 2 running）均为 50 并发压测产生的历史任务，仍完整保存在 MySQL；状态行保留的是已终止进程的 worker_id（`5612-b5306adb-w0` / `5612-71f859e4-w1`），下次启动/租约过期后可被重新认领。
- 收尾（`stop_verify.json`）：`taskkill /PID 5612 /T /F` 成功；8010 `CLOSED:TimeoutError`；8000 仍 `OPEN`，PID 54808 存活且未被触碰。

---

## 8. 发现的问题 / 风险（未擅自修改代码）

1. **【高｜性能/可靠性】MySQL 状态层“每次操作新建连接、无连接池”放大提交延迟，50 并发下引发客户端提交超时**
   - `state_store.py` 的每个 `_mysql_*` 函数都 `pymysql.connect()` 新建连接再关闭；一次 `POST /api/chat`（MySQL 后端）至少触发 5 次连接/操作：`session_has_active_job`、`queue_size`、`log_query`、`save_job`、`queue_position`；`GET /api/job/{id}` 轮询同样每次新建连接。
   - 在本机实测：10 次独立 `connect` 耗时 3.224s（约 0.32s/次），同一连接 20 次查询仅 0.046s → 瓶颈在连接建立（疑似 MySQL 建连开销/反向解析）。
   - 后果：20 并发提交 p50 10.4s；50 并发提交 p50 25.6s、max 32.6s，压测脚本 30s 提交超时导致 19/50 `submit_error`，同时服务端仍把任务落库造成 19 个“客户端不知道 job_id 的孤儿任务”；并发轮询时 `GET /api/job` 服务端日志出现 2.5~5.3s/次。
   - 建议：为 MySQL 后端引入连接池或线程本地长连接，并对 `/api/job` 查询、入队查询合并连接；压测脚本对提交超时与总 timeout 解耦。
2. **【中｜可运维性】硬杀后 running 任务需等租约过期才能回收**
   - 重启时 `reclaim_expired_jobs()` 只回收 `lease_until < now` 的 running 行；若进程被强杀时租约尚有最多 120s（默认 `CHATBI_JOB_LEASE`），重启后这些任务会在最长 120s 内保持 running 无人认领；本轮重启验证时租约已过期，`reclaimed_jobs=2` 正常。另外 MySQL 后端启动不会像 SQLite 那样把遗留任务标记为中断，queued 任务会继续被消费（本轮实测重启后继续消费 41→68）。
3. **【低｜业务语义】人工审核决定未校验当前状态必须为 pending**
   - 对已 `approved` 的评审项再次 `POST /api/review/{id}/decision` 返回 200 并改成 `rejected`（同时写两条事件）；缺少“仅 pending 可决定/幂等保护”，可能被误操作覆盖。
4. **【低｜可观测性】完成任务不保留 worker_id/lease_until**
   - `save_job` 在 `done/error` 时把 `worker_id`、`lease_until` 置 NULL，事后无法从 jobs 表追溯某任务由哪个 worker 执行，只能靠日志 `job_done`（无 worker 字段）或采样。
5. **【环境/容量】共享 Ollama 下单任务长尾极不稳定，50 并发吞吐不达标**
   - 压测期间服务端 `job_done` 日志多次出现 15.9s~557.7s 的执行耗时（如 `e482b9fec54e ms=557744.6`、`3d813a2aa80d ms=269690.3`、`0abab40d0e9f ms=202468.1`），且 2 个任务曾连续 >6 分钟停在 running；宿主上同时存在其它 Python 进程（如 `build_index.py` 等）共享同一 Ollama 11434 与 MySQL 3306，且 `OLLAMA_POOL_SIZE=1` 串行执行，无法排除外部算力争用。该项不归因为代码缺陷，但结论是：**当前环境配置下，50 并发（总任务 50）无法在 300s 客户端等待内完成**；需要更强 LLM 吞吐（GPU/vLLM/提高并发池）并重测 50 并发。
6. 说明：`/api/health` 无需鉴权即可访问（只返回状态/队列长度/后端名），若对外暴露需评估是否加网关限制。

---

## 9. 残余状态与注意事项

- 端口：8010 已停止并验证关闭；8000（PID 54808）全程未动且仍监听。
- MySQL `finance_chatbi` 残留本次验收数据（未清理，作为证据保留）：
  - 状态表 `jobs/audit/feedback/query_log/review_queue/review_events` 由本次验收新建；
  - `jobs` 75 行（68 done、5 queued、2 running 为 50 并发遗留）、`query_log` 75 行、`audit` 68 行；
  - `review_queue` 4 条验收种子数据（`[ACCEPTANCE-SEED-*]`，id 1/2 pending、id 3/4 rejected）与 `review_events` 7 条。
  - 若其它验收/后续环境复用同一库，Counts 会包含上述数据。
- 复测建议：
  - 50 并发复测前先解决 MySQL 连接开销（连接池/长连接）并给 Ollama 留出独占窗口或提高吞吐；
  - 压测脚本将 submit HTTP 超时与 job 总 timeout 分开配置（当前 `min(30, timeout)` 固定为 30s）；
  - 增加“仅 pending 可决定”的状态校验；
  - 重测时可在完成后清理/隔离测试库状态表，避免污染后续计数。

---

## 10. 证据清单

目录：`eval_reports/deploy_acceptance/real_mysql_20261222_134425/`

| 文件 | 内容 |
|---|---|
| `ddl_apply_summary.json` | DDL 执行结果与 `SHOW CREATE TABLE`/列/索引/行数汇总 |
| `apply_ddl.py` | 应用 `sql/state_tables_mysql.sql` 并导出 schema 的脚本 |
| `server_8010_run.log` | 主服务（PID 61808，8010）运行日志（结构化 JSON + uvicorn） |
| `server_8010_restart.log` | 重启验证服务（PID 5612，8010）日志（含 `reclaimed_jobs=2` 与新 worker 认领） |
| `server_8010.log` / `server_8010.err.log` / `server_8010_launch.json` | 首次 detached 启动尝试日志（进程随 Shell 结束被回收） |
| `auth_checks.py` / `auth_checks.json` | 鉴权/RBAC/审核 17 项 HTTP+DB 检查结果 |
| `smoke-quick.json` | `deploy_smoke.py --mode quick --json` 完整输出 |
| `questions.json` | 压测 3 条问题 |
| `load-20-ma0.json` | 20 并发压测完整 JSON |
| `load-50-ma0.json` | 50 并发压测完整 JSON（含超时样本） |
| `db_sampler.py` / `db_sampler.jsonl` / `db_sampler_summary.json` | 压测期间 `jobs` worker_id/lease/状态采样 |
| `snapshot_before_restart.json` | 重启前 DB 快照 |
| `db_snapshot.py` / `snapshot_final.json` | 最终 DB 快照（8010 停止后） |
| `post_restart_checks.json` / `post_restart_checks.py` | 重启后健康、历史任务/审核持久化、租约回收验证 |
| `restart_lease_probe.json` / `expire_one_lease.py` | 重启前对 running 任务租约的处理记录 |
| `wait_drain.py` / `wait_health.py` / `port_probe.py` / `stop_and_verify.py` / `stop_verify.json` / `proc_check.py` | 队列消化观察、健康等待、端口/进程与收尾验证 |

---

## Rerun after MySQL pooling fix (2026-12-22 14:50–15:10, Asia/Shanghai)

> 本轮仅新增证据目录 `eval_reports/deploy_acceptance/real_mysql_rerun_20261222_144924/` 并追加本节，未改写上面任何历史结果；未修改应用代码、其它文档或测试。隔离服务端口 `127.0.0.1:8010`（PID 61988）已停止并验证关闭；`127.0.0.1:8000`（PID 54808）全程未触碰且健康检查正常。

### A. 本轮目的与配置

- 目的：验证 Agent-G 的 MySQL 状态层连接池修复（`state_store.py` 线程本地复用连接 + ping/重连）、审核重复决定 409 保护，以及其在 20/50 并发提交延迟、提交超时和“孤儿任务”上的实际效果。
- 隔离服务环境变量（后台启动 `python -u server.py`，全部按要求传入）：

```
PORT=8010
CHATBI_HOST=127.0.0.1
CHATBI_STATE_BACKEND=mysql
CHATBI_WORKERS=4
CHATBI_OLLAMA_POOL=4
CHATBI_MAX_QUEUE=100
CHATBI_MULTI_AGENT=0
CHATBI_AUTH_ENABLED=1
CHATBI_RBAC_ENABLED=1
CHATBI_AUTH_SECRET=test-secret
CHATBI_ROLE_TOKENS=admin=tok-admin-123,finance=tok-fin-123,auditor=tok-aud-123
CHATBI_ACCESS_TOKEN=tok-access-123
PYTHONUNBUFFERED=1
```

- 启动日志确认 `CHATBI_OLLAMA_POOL=4` 已被 `settings.py` 正确读取、未被忽略（`server_8010.log` 第 2 条）：

```json
{"msg": "boot", "host": "127.0.0.1", "port": 8010, "model": "qwen3:8b"}
{"msg": "startup", "version": "2.0.0", "state_backend": "mysql", "interrupted_jobs": 0,
 "reclaimed_jobs": 0, "workers": 4, "max_queue": 100, "rbac": true, "ollama_pool": 4, "scheduler": false}
```

- 初始健康检查（`health_initial.json`）：

```json
{"status":"ok","version":"2.0.0","uptime_s":2.3,"checks":{"mysql":"ok","ollama":"ok"},"queue_len":0,"state_backend":"mysql"}
```

### B. 步骤 1：验收状态表备份与重置（`prepare_state.py` / `reset_summary.json` / `prior_state_backup.json`）

- 上一轮验收残留（重置前）：`jobs=75`（done 68 / queued 5 / running 2）、`audit=68`、`feedback=0`、`query_log=75`、`review_queue=4`、`review_events=7`。
- 处理方式：先用 `prepare_state.py` 将上述 6 张表全部行备份到 `prior_state_backup.json`，再对 6 张状态表执行 `TRUNCATE TABLE jobs, audit, feedback, query_log, review_queue, review_events`（一致重置，未删除任何业务表；重置后 6 张表行数均为 0；抽样业务表仍完整：`contract_tb=100`、`pub_contract_agency_year_tb=951`、`audit_log_tb=0`）。
- DDL 核对（`information_schema`）：6 张表期望列均存在（`missing_expected` 全为空），列数 `jobs=16 / audit=11 / feedback=9 / query_log=10 / review_queue=13 / review_events=8`，索引保持原样。

### C. 步骤 2–3：quick 冒烟（`smoke-quick.json`）

命令：

```powershell
python scripts/deploy_smoke.py --base-url http://127.0.0.1:8010 --token tok-admin-123 --mode quick --json --timeout 120
```

结果：`overall=PASS`，`passed=6, failed=0, skipped=1`，退出码 0。

| 检查 | 结果 | 耗时/证据 |
|---|---|---|
| health | PASS | HTTP 200，`checks={'mysql':'ok','ollama':'ok'}` |
| readiness | SKIP | `/api/ready` 404（脚本约定） |
| chat_sql | PASS | 19.279s（冷启动首问），`intent=sql`、`source=SQL查询 1 行`、`sql=yes` |
| chat_rag | PASS | 6.201s，`intent=rag`、`sources=4`、`provenance=yes` |
| chat_public_ads | PASS | 5.745s，`intent=sql`、`source=SQL查询 1 行`、`sql=yes` |
| review_pending | PASS | HTTP 200，`review_pending=0, review_total=0`（重置后干净库） |
| metrics | PASS | HTTP 200，keys=24，`queue_len=0`，`jobs_submitted=3`，alerts=0 |

### D. 步骤 4：20 并发 / 20 总任务（`load-20.json`）

问题文件 `fast_questions.json`（按任务要求换为 2 条快速 SQL/ADS 问题，轮询分配，各 10 次）：

```json
[
  {"question": "2026年二季度服务类收款合同税额合计多少？", "category": "sql"},
  {"question": "2024财年联邦合同金额最高的授予机构是谁？", "category": "public_ads"}
]
```

命令：

```powershell
python scripts/load_test.py --base-url http://127.0.0.1:8010 --token tok-admin-123 `
  --questions eval_reports\deploy_acceptance\real_mysql_rerun_20261222_144924\fast_questions.json `
  --concurrency 20 --total 20 --timeout 300 `
  --output eval_reports\deploy_acceptance\real_mysql_rerun_20261222_144924\load-20.json --label rerun-20
```

结果：`submit_accepted=20/20, done=20/20, rejected=0, submit_error=0, timeout=0, poll_error=0, job_error=0`，`submit_http_status_counts={"200":20}`，总耗时 172.435s；分问题 sql 10/10 done、public_ads 10/10 done；完成 intent 均为 `sql`（公开 ADS 也走 SQL 查询）。

| 指标 | min | p50 | p95 | p99 | max | mean |
|---|---|---|---|---|---|---|
| submit（POST /api/chat 响应）s | 0.807 | **2.208** | **2.270** | 2.295 | 2.301 | 1.855 |
| queue_wait（提交→首次观测 running/终态）s | 0.088 | 55.658 | 124.065 | 131.144 | 132.913 | 55.877 |
| e2e（提交→轮询到 done）s | 7.700 | 87.350 | 163.395 | 170.601 | 172.403 | 88.756 |

- 结论：提交延迟较上一轮 20 并发（p50 10.417s / p95 11.017s / max 11.192s）下降约 **79%**（p50 10.417s → 2.208s），20/20 全部完成。
- 环境备注：`ollama_pool=4` 并未提升总吞吐（20 个任务总耗时 172.435s，与上一轮 `ollama_pool=1` 的 170.278s 基本一致）；从服务端日志看，4 并发下单个任务执行耗时约 30~38s（串行单任务约 8~10s），说明共享 Ollama 实例实际以串行/受限吞吐方式执行，4 并发只是把单任务耗时拉长、总吞吐不变。且本轮问题换为 2 条快速 SQL/ADS（不含 RAG），e2e/queue_wait 与上一轮不可直接横向对比。

### E. 步骤 5：50 并发 / 50 总任务（`load-50.json`）

命令：

```powershell
python scripts/load_test.py --base-url http://127.0.0.1:8010 --token tok-admin-123 `
  --questions eval_reports\deploy_acceptance\real_mysql_rerun_20261222_144924\fast_questions.json `
  --concurrency 50 --total 50 --timeout 300 `
  --output eval_reports\deploy_acceptance\real_mysql_rerun_20261222_144924\load-50.json --label rerun-50
```

结果（未重试，如实记录）：

```text
counts: total=50, submit_accepted=50, submit_rejected=0, submit_error=0,
        done=5, job_error=0, timeout=45, poll_error=0, internal_error=0, success=5, failed=45
submit_http_status_counts: {"200": 50}
job_status_counts: {"timeout": 45, "done": 5}
duration_s: 314.687
```

| 指标 | min | p50 | p95 | p99 | max | mean |
|---|---|---|---|---|---|---|
| submit s（50 次，全部 200） | 3.974 | **14.092** | **14.297** | 14.336 | 14.350 | 11.722 |
| queue_wait s（9 个被观测到 running/终态的任务） | 1.664 | 11.448 | 63.771 | 67.818 | 68.830 | 23.288 |
| e2e s（仅 5 个 done） | 23.903 | 54.481 | 73.530 | 76.069 | 76.703 | 49.068 |

- 提交与孤儿任务：**50/50 全部 HTTP 200 并被接受（无 submit_error、无 429/503 拒绝）**；客户端提交 p50 14.092s、max 14.350s，均低于压测脚本固定的 30s submit HTTP 超时；本轮 50 并发新产生 `jobs=50`（`created>=start_epoch`），客户端拿到的 job_id 数 = 50 → **孤儿任务 = 0**（上一轮为 19）。
- 任务完成情况仍不达标：客户端 300s 等待窗口内仅 **5/50 done**，45 条 timeout（最后观测状态均为 `queued`），0 job_error/poll_error。
- 服务端日志（`server_log_summary.json`，窗口为 50 并发开始后至停止）：
  - `POST /api/chat` 50 次全部 200，服务端处理 `ms`：min 96.9 / p50 **1491.8** / p95 4103.9 / max 5377.2；
  - `GET /api/job/*` 7898 次全部 200，服务端处理 `ms`：min 1.4 / p50 **160.4** / p95 2868.9 / max 17967.6 / mean 630.8；
  - 0 条 ERROR/WARNING；`job_claimed=20`、`job_done=16`（截至停止），`job_done ms`：min 11.4s / p50 144.0s / p95 546.5s / max **548.0s**。
  - 说明：客户端观测的 submit p50 14.09s 明显高于服务端 handler 记录 p50 1.49s，差值主要来自 50 路同时建连/排队与客户端侧/入口队列，而非此前“每次操作新建 MySQL 连接”导致的服务端处理放大（服务端 handler 已从上一轮 25s 级回落到 1.5s 级）；轮询 `GET /api/job` 也从上一轮并发时 2.5~5.3s/次降至 p50 0.16s，证明连接复用生效。
- 任务积压/长尾（Ollama 推理侧，非 MySQL 提交路径）：
  - 50 并发客户端结束后（15:02:24 快照）`rerun-50` 的 50 个任务：done=5、queued=41、running=4；15:04:05 仍为 done=5 / queued=41 / running=4（4 个 running 任务停滞约 7.8 分钟无 `job_done`）；
  - 之后服务端自行恢复推进：15:08:51 前快照 done=12 / queued=34 / running=4；停止前/最终快照（`snapshot_db_before_stop.json` / `snapshot_final.json`）done=16 / queued=30 / running=4；日志中 `job_done` 最大耗时 548.0s（约 9.1 分钟），p50 144.0s；全程无 ERROR/WARNING，健康检查 `mysql=ok`、`ollama=ok`；
  - 结论：50 并发下的瓶颈已明确不在 MySQL 提交开销/孤儿任务，而在共享 Ollama `qwen3:8b` 的吞吐与长尾（4 个 worker 并发时单任务 30~40s 且会周期性卡住数分钟，`OLLAMA_POOL=4` 没有带来吞吐提升）；300s 内只完成 5/50，**50 并发端到端验收仍不通过**，不能宣称通过。

### F. 修复前 vs 修复后对比（关键指标）

| 指标 | 修复前 `real_mysql_20261222_134425` | 修复后 `real_mysql_rerun_20261222_144924` | 说明 |
|---|---|---|---|
| 配置 | workers=2, ollama_pool=1, max_queue=100 | workers=4, ollama_pool=4, max_queue=100 | 均 multi_agent=0、auth/rbac=on |
| 20 并发 submit p50 / p95 / max | 10.417 / 11.017 / 11.192 s | **2.208 / 2.270 / 2.301 s** | 下降约 79% |
| 20 并发 accepted / done | 20/20 / 20/20 | 20/20 / 20/20 | 均通过；本轮问题换为 2 条快速 SQL/ADS |
| 20 并发总耗时 | 170.278 s | 172.435 s | Ollama 吞吐未变 |
| 50 并发 submit accepted / error / rejected | 31 / 19 / 0 | **50 / 0 / 0** | 提交超时消失 |
| 50 并发孤儿任务（DB 新增 jobs - 返回 job_id 数） | 19 | **0** | 提交路径修复生效 |
| 50 并发 submit p50 / p95 / max | 25.568 / 32.548 / 32.556 s | **14.092 / 14.297 / 14.350 s** | 不再触发 30s 客户端超时 |
| 50 并发 300s 内 done / timeout | 8 / 23（另 19 submit_error） | 5 / 45（0 submit_error） | 均受 Ollama 吞吐限制；本轮题目不含 RAG |
| GET /api/job 服务端耗时 | 并发时采样 2.5~5.3 s/次 | p50 160.4 ms / p95 2.87 s / max 17.97 s（7898 次） | 连接复用明显降低单次查询开销 |
| 重复审核决定（已处理项再次 decision） | HTTP 200 被改写为 rejected | **HTTP 409**，事件数不变 | 见下节 |

### G. 步骤 6：MySQL 行校验与 409 重复决策（`snapshot_final.json` / `review_409.json`）

最终快照（8010 已停止后采集，`created_since`=50 并发开始时刻）：

- `jobs=73`：done=39、queued=30、running=4（4 条 running 为强停时遗留，持有已停止进程 61988 的 worker_id：`61988-2ee8109c-w3 / 61988-8096d544-w1 / 61988-e0d809c2-w2 / 61988-c483e441-w0`，重启后租约过期可回收）；
  - 其中本轮 50 并发新建 50 条：done=16、queued=30、running=4；前 3 条冒烟 + 20 条 20 并发 = 23 条全部 done。
- `audit=39`（sql 38 / rag 1）；`query_log=73`（done 39，其余 34 条尚无终态）；`feedback=0`；
- 完整性：`done_jobs_without_result=0`、`done_jobs_without_audit=0`、`jobs_without_query_log=0`、`query_log_without_job=0`、`audit_without_job=0`、`jobs_with_multiple_audit=0`、`sessions_with_multiple_active_jobs=[]`；
- `review_queue=1`（id=2，approved，reviewer=`token:admin`）、`review_events=1`（id=2，action=`approved`，role=`admin`）。

重复决策 409 校验（`review_409_check.py` → `review_409.json`，全部 8 项断言通过）：

1. 通过 MySQL 写入一条 pending 种子（`review_queue.id=2`，`job_id=[RERUN-ACCEPTANCE-SEED-409-1797923363]`；`CHATBI_MULTI_AGENT=0` 下正常问答不会自动生成 review 项），此时 `review_events=0`；
2. admin 令牌 `POST /api/review/2/decision` 请求体 `{"decision":"approved","note":"rerun approve"}` → HTTP **200**，`status=approved`、`reviewer=token:admin`，`review_events` 0 → 1（`action=approved, reviewer=token:admin, role=admin`）；
3. 再次以 admin 令牌 `POST /api/review/2/decision` 请求体 `{"decision":"rejected","note":"rerun duplicate reject"}` → HTTP **409** `{"detail":"该审核项已处理，不能重复决定"}`；`review_events` 仍为 **1**（未新增事件），该行仍为 `approved` / `reviewer=token:admin` / 原 `decision_note` 与 `decided_ts`；
4. 不存在的 id=999999 → HTTP **404** `{"detail":"人工确认记录不存在"}`（与 409 分支正确区分）。

> 备注：校验脚本首次运行时因独立 pymysql 连接未开启 autocommit（REPEATABLE READ 快照）读到了审批前的旧值，已修正脚本（`autocommit=True`）并清理脚本自建的种子后重跑；上表为修正后 `review_409.json` 的最终结果（种子 id=1 为首次脚本自建并已清理，最终保留 id=2）。

### H. 收尾与残余状态

- `stop_verify.json`：`taskkill /PID 61988 /T /F` 成功；8010 停止后 `CLOSED:TimeoutError`（无监听 PID）；8000 仍 `OPEN`、监听 PID 仍为 54808，且 `GET http://127.0.0.1:8000/api/health` 返回 `{"status":"ok",...,"queue_len":0}`（旧服务未受影响）。
- 本轮未再次启动 8010 做重启恢复；`jobs` 中 30 queued + 4 running 仍完整保存在 MySQL，留待后续清理或重启回收（runnning 行租约最长 120s 过期后可由新进程 reclaim）。若后续验收复用 `finance_chatbi`，请注意这些计数；上一轮历史数据已备份在 `prior_state_backup.json` 并已在重置时从状态表清除。
- 应用代码、测试、8000 服务均未改动/未触碰。

### I. 本轮证据清单

目录：`eval_reports/deploy_acceptance/real_mysql_rerun_20261222_144924/`

| 文件 | 内容 |
|---|---|
| `prepare_state.py` / `reset_summary.json` / `prior_state_backup.json` | 上一轮残留备份、6 张状态表 TRUNCATE 重置、DDL 列/索引核对 |
| `fast_questions.json` | 本轮 2 条快速 SQL/ADS 压测问题 |
| `server_8010.log` / `server_8010.err.log` | 8010 服务完整结构化日志/启动告警日志（`ollama_pool=4` 生效） |
| `health_initial.json` | 启动后健康检查 |
| `smoke-quick.json` | `deploy_smoke.py --mode quick --json` 完整输出（PASS） |
| `load-20.json` / `load-20.stdout.json` | 20 并发压测结果 |
| `load-50.json` / `load-50.stdout.json` / `load50_start_epoch.txt` | 50 并发压测结果与起始时间戳 |
| `snapshot_db.py` / `snapshot_after_20.json` | 20 并发后 DB 快照（23 done） |
| `snapshot_after_50_end.json` / `snapshot_after_50_plus_wait.json` / `snapshot_db_before_stop.json` / `snapshot_final.json` | 50 并发结束、等待后、停止前、停止后 DB 快照与行完整性校验 |
| `parse_server_log.py` / `server_log_summary.json` | 服务端日志统计（POST /api/chat、GET /api/job、job_done/claimed、错误数） |
| `review_409_check.py` / `review_409.json` | 409 重复决策校验脚本与结果（8/8 断言通过） |
| `stop_verify.py` / `stop_verify.json` | 8010 停止与端口/8000 完整性验证 |
