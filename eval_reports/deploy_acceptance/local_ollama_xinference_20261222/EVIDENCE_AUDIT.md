# 证据目录审计清单（Agent-A）

审计时间：2026-12-22 23:31（Asia/Shanghai）
审计范围：
- `eval_reports/deploy_acceptance/local_ollama_xinference_20261222/`
- `eval_reports/deploy_acceptance/real_dual_vllm_multi_agent_20261222/`

审计原则：只审计、不删除、不改业务代码、不执行 git add/commit/push。所有文件清单基于当前磁盘实际状态（含本次新增的 `review_action_result.json` 与本文件）。

---

## 一、建议纳入封盘提交的文件

### 1. 本地闭环目录 `local_ollama_xinference_20261222/`

| 文件 | 大小 | 编码/可读性 | 建议 | 说明 |
|---|---:|---|---|---|
| `SUMMARY.md` | 3141 B | UTF-8 无 BOM，可读 | 建议提交 | 本地闭环验收摘要；注意内容生成于审核操作前（见“风险与注意”第 3 条） |
| `health.json` | 141 B | UTF-8 无 BOM，可读 | 建议提交 | `/api/health` 快照：mysql/llm/embedding=ok，state_backend=sqlite |
| `sql_multi_agent_result.json` | 5189 B | UTF-8 无 BOM，可读 | 建议提交 | SQL 多 Agent 结果：问题、SQL、答案 2402.49、verdict=pass、requires_human=true、review_id=1 |
| `rag_result.json` | 6348 B | UTF-8 无 BOM，可读 | 建议提交 | RAG 多 Agent 结果：verdict=pass、requires_human=true、review_id=2 |
| `review_action_result.json` | 14016 B | UTF-8 无 BOM，可读（已通过 JSON 解析校验） | 建议提交 | 本次人工审核操作证据：操作前/后状态、接口、审核记录、review_events 审计事件、验证结论（action=approved，success=true） |
| `EVIDENCE_AUDIT.md` | 本文件 | UTF-8，可读 | 建议提交 | 本审计清单 |

### 2. 历史双 vLLM 目录 `real_dual_vllm_multi_agent_20261222/`

| 文件 | 大小 | 编码/可读性 | 建议 | 说明 |
|---|---:|---|---|---|
| `SUMMARY.md` | 3147 B | UTF-8 无 BOM，可读 | 建议提交 | 真实双 vLLM + DeepSeek 多 Agent 验收摘要，verdict=flag 记录与此目录结果一致 |
| `dual_vllm_multi_agent_sql_result.json` | 13550 B | UTF-8 无 BOM，可读 | 建议提交 | 历史双 vLLM 结果：8B flag、4B pass、Supervisor pass，最终 verdict=flag、review_id=1 |
| `scripts/run_vllm_4b.sh` | 595 B | UTF-8 无 BOM，可读 | 可选提交/或不提交 | vLLM 复现启动脚本；含本机 WSL 路径 `/mnt/c/Users/26647/...`（见“风险与注意”第 2 条） |
| `scripts/run_vllm_8b.sh` | 595 B | UTF-8 无 BOM，可读 | 可选提交/或不提交 | 同上 |
| `scripts/start_vllm_4b.sh` | 670 B | UTF-8 无 BOM，可读 | 可选提交/或不提交 | 同上，另含 `/tmp/vllm_4b.pid` |
| `scripts/start_vllm_8b.sh` | 670 B | UTF-8 无 BOM，可读 | 可选提交/或不提交 | 同上 |

> 若封盘以“结果证据最小集”为准，`scripts/*.sh` 可不提交；若提交，需接受本机路径/用户名暴露（非密钥）。

---

## 二、必须排除的临时/运行产物

### 1. 本地闭环目录

| 文件 | 大小 | 类型 | 排除原因 |
|---|---:|---|---|
| `state.sqlite` | 4096 B | SQLite 主库 | 运行时状态库（任务/审核队列/审计/会话检查点），被 8015 实例占用；`git check-ignore` 未命中，**不能 `git add -A` 盲加** |
| `state.sqlite-shm` | 32768 B | SQLite 共享内存 | 运行时产物，进程持有 |
| `state.sqlite-wal` | 440872 B | SQLite WAL | 运行时产物，审核操作后持续变化（23:30 已增长） |

### 2. 历史双 vLLM 目录

| 文件 | 大小 | 类型 | 排除原因 |
|---|---:|---|---|
| `state_dual_vllm.db` | 4096 B | SQLite 主库 | 历史运行时状态库，二进制；`.gitignore` 未覆盖 `*.db` |
| `state_dual_vllm.db-shm` | 32768 B | SQLite 共享内存 | 运行时产物 |
| `state_dual_vllm.db-wal` | 379072 B | SQLite WAL | 运行时产物 |
| `state_dual_vllm_4096.db` | 4096 B | SQLite 主库 | 4096 上下文试跑运行时库 |
| `state_dual_vllm_4096.db-shm` | 32768 B | SQLite 共享内存 | 运行时产物 |
| `state_dual_vllm_4096.db-wal` | 379072 B | SQLite WAL | 运行时产物 |
| `state_dual_vllm_6144.db` | 4096 B | SQLite 主库 | 6144 上下文正式试跑运行时库 |
| `state_dual_vllm_6144.db-shm` | 32768 B | SQLite 共享内存 | 运行时产物 |
| `state_dual_vllm_6144.db-wal` | 267832 B | SQLite WAL | 运行时产物 |
| `vllm_4b_8002.log` | 46028 B | 服务日志 | 运行时日志，已被 `.gitignore` 的 `*.log` 忽略；内容是 vLLM 启动与请求访问日志 |
| `vllm_8b_8001.log` | 59909 B | 服务日志 | 同上，已被 `.gitignore` 忽略 |
| `probe_8b_body.json` | 151 B | 临时探针请求体 | 一次性探测用请求 JSON（UTF-8 BOM），不属于验收证据 |

> 结论：两个目录下共 3 + 9 个状态库文件、2 个日志、1 个探针文件必须排除；本地目录无日志文件。`.gitignore` 只覆盖 `*.log`，**不覆盖 `*.sqlite` / `*.db` / `-wal` / `-shm`**，因此不能用通配添加，必须逐文件 `git add` 建议清单。

---

## 三、编码与可读性检查

- 所有文本文件（`*.md` / `*.json` / `*.sh`）均为 **合法 UTF-8**，无 NUL 字节。
- 唯一带 UTF-8 BOM 的文本是 `real_dual_vllm_multi_agent_20261222/probe_8b_body.json`（建议排除，不影响提交集）。
- SQLite 二进制文件（`state.sqlite*`、`state_dual_vllm*.db*`）本身不是 UTF-8 文本，`local/state.sqlite*` 当前被 8015 进程锁定，无法直接整文件读取；这是正常锁定，不是文件损坏。
- 所有建议提交的 JSON 均可被标准 JSON 解析器解析（已校验 `review_action_result.json`、`sql_multi_agent_result.json`、`rag_result.json`、`dual_vllm_multi_agent_sql_result.json`）。

---

## 四、密钥/敏感信息扫描

对两目录文本文件扫描了 `sk-*`、`ghp_*`、`Bearer <token>`、`api_key=`、`password=`、`secret=`、`OPENAI_API_KEY`、`CHATBI_ACCESS_TOKEN` 等模式：

- **未发现任何真实密钥、口令或访问令牌**（仅出现模型名称 `openai/deepseek-flash` 与配置项名称字样，不是密钥值）。
- 远程/本地地址仅为 `127.0.0.1:8001/8002/8015/9997` 等本机回环地址，无公网密钥或数据库口令。
- **本机路径/用户名暴露**：
  - `real_dual_vllm_multi_agent_20261222/scripts/*.sh` 含 `/mnt/c/Users/26647/Desktop/CHATBI-github/...`、`/home/wsl/...`；
  - 两个 `SUMMARY.md` 含 `/home/wsl/models/...` 及本机显存/环境描述；
  - vLLM 日志（已排除）含 `/home/wsl/models/...`。
  这些属于本机环境信息而非密钥，风险低；如不希望公开用户名/路径，可只提交 JSON + MD，或不提交 `scripts/`。
- 本地 `state.sqlite*`、历史 `state_dual_vllm*.db*` 虽未发现密钥，但包含运行期任务/会话/审核数据（且 WAL 持续变化），一律排除。

---

## 五、审核操作结果摘要（对应 `review_action_result.json`）

- 目标：`review_id=1`（job `25a1a5e4fd10`，问题“2026年二季度服务类收款合同税额合计多少？”，答案 `2402.49`，SQL：`SELECT SUM(tax_amount) FROM contract_tb WHERE source_month = '2026Q2' AND contract_type='服务'`）。
- 接口：`POST /api/review/1/decision`（认证/口令未启用，无需凭据；请求体 `decision=approved`、`role=finance`、`reviewer=agent-a-local-closure`）。
- 操作：**批准（approved）**。
- 结果验证：
  - 决策接口 HTTP 200，返回 `ok=true`；
  - 队列统计由 `pending=2, approved=0` 变为 `pending=1, approved=1`，review_id=1 的 `status=approved`，记录 `reviewer/decision_note/decided_ts`；
  - `review_events` 写入新事件 id=3：`action=approved, reviewer=agent-a-local-closure, role=finance`（API 与 SQLite 只读查询一致）；
  - `/review.html` 仍返回 HTTP 200（15728 B）；
  - 直接只读查询 `state.sqlite`：`review_queue` 中 id=1 为 approved，队列计数 approved=1 / pending=1，与 API 一致。

---

## 六、风险与注意（供 Supervisor 处理）

1. **不可直接整体 `git add` 证据目录**：`.gitignore` 不忽略 `*.sqlite`/`*.db`/`-wal`/`-shm`，整体添加会把运行期状态库提交进仓库。建议按第一节清单逐文件 `git add`，排除第二节文件；不要删除 8015 正在使用的 `state.sqlite*`（如需清理先停实例）。
2. **历史目录 `scripts/*.sh` 含本机路径/用户名**：非密钥，但如仓库对外公开，建议决定是否纳入；不纳入不影响验收结论。
3. **两个目录的 `SUMMARY.md` 尚未同步本次审核动作**：本地 `SUMMARY.md` 当前只写到 `review_id=1` 入库与 `/review.html` 200，未记录人工批准结果；`review_action_result.json` 是新增补充证据。是否回写 SUMMARY 由 Supervisor 决定（本次 Agent-A 未改 SUMMARY）。
4. **任务描述与实测不一致（重要）**：任务描述称 review_id=1 的 `verdict=flag`，但 8015 本地实例中 review_id=1 的 `meta.verdict` 实际为 **pass**（qwen3:8b/4b 与 Supervisor 均 pass，确定性检查通过，仅 `requires_human=true`）。`verdict=flag` 实际对应旧目录 `real_dual_vllm_multi_agent_20261222/dual_vllm_multi_agent_sql_result.json`（8B flag、4B pass、Supervisor pass）。两套证据不要混写为同一次验收。
5. **仍有 1 条 pending**：`review_id=2`（RAG，`对甲签证为什么要三方确认？`，job `fd6138abb84a`）在本次操作后仍为 pending；本任务只要求处理 review_id=1，是否处理 review_id=2 由 Supervisor 决定。
6. **状态一致性提示**：批准后 `review_queue.status=approved`，但 `meta_json.human_confirmation` 仍为 `pending`（`decide_review_item` 未回写 meta），审核结论应以 `status` 字段为准；此为现有实现行为，本次未改代码。
7. **本地实例鉴权边界**：当前 8015 未启用认证/口令，`/api/review/1/decision` 无凭据可调用且 `role` 取自请求体，仅适合本地闭环演示；生产需启用 `CHATBI_AUTH_ENABLED=1` 与 admin/finance 角色令牌（本次未改任何配置或代码）。
