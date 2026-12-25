# CHATBI 可追溯财务问答系统 — 独立第三方代码审计报告

- **审计日期**：2026-12-24
- **审计身份**：独立第三方代码审计员（零历史参与、未参考任何既有审计报告，完全基于源码逐行独立核查）
- **目标仓库**：`C:\Users\123\.gemini\antigravity\scratch\chatbi-traceable-finance-qa`（严格只读审计）
- **审计范围（8 个核心模块，共 6,080 行源码）**：
  - `graph.py`（1,526 行）：LangGraph 状态图、意图路由、前置校验、只读 SQL AST 白名单、SQL 生成/校验/回退执行、混合检索 RAG 与数字落地校验
  - `server.py`（1,263 行）：FastAPI 网关、身份/口令校验、内存/MySQL 双后端任务队列、RBAC 后置行级收窄、多 Agent 复核接入、表样本与命中行追溯接口
  - `state_store.py`（1,229 行）：SQLite / MySQL 双后端状态持久化、连接复用池、原子入队锁、租约领取与心跳续租、审计/反馈/人工复核队列
  - `multi_agent.py`（850 行）：多 Agent 协同复核（规划 → 并发执行模型交叉复核 → Supervisor 最终审查 → 确定性硬检查）
  - `contract_agent.py`（513 行）：合同台账审查有界工具编排 Agent（定位合同 → 拉取全景事实 → 规则体检 → 制度取证 → 报告合成）
  - `security.py`（258 行）：PII 正则脱敏、输出敏感词过滤、基于 `sqlglot` AST 的表级访问控制与部门级行过滤改写
  - `finance_rules.py`（255 行）：公开财务/合同数据清洗与规则预标注单一规则源（币种/单位分类、日期区间与数值校验、金标元数据判定）
  - `rag_policy.py`（184 行）：RAG 知识入库边界白名单、明细特征阻断、检索上下文预算校验与语料快照增量 Diff

---

## 执行摘要（Executive Summary）

本次独立代码审计共识别并核实 **23 项缺陷**，按风险与业务影响分级如下：

| 严重级别 | 数量 | 核心风险概览 |
| :--- | :---: | :--- |
| **P0（高危 / 阻断级）** | **6** | SQL 注入（AST 校验与正则切片解析器差异 + MySQL 反斜杠转义逃逸）、RBAC 先无隔离执行写入检查点致跨轮越权泄密与模糊回退越界、合同审查 Agent 及空 `role/dept` 失败开放绕过 RBAC、复核/任务接口越权读取全量问答与明文 PII、SQL 列白名单被同名 `AS` 列别名全局污染自绕过、MySQL 队列租约超时无 Fencing Token 脑裂覆盖及 `GET_LOCK` 会话锁池化泄漏死锁 |
| **P1（重要 / 架构与逻辑缺陷）** | **9** | 多 Agent 标记 `flag` 与人工审核 `rejected` 不阻断/不撤回错误答案、前置硬编码正则抢夺语义判断误杀合法查数、多轮槽位永久累积 + 单字追问匹配污染口径并击穿澄清护栏、实体/指标校验仅覆盖 3 张旧表且吞异常缓存残缺词表 10 分钟、`run_sql` 零结果自动 `LIKE` 反转枚举语义并静默跨表换口径、向量库懒加载吞异常永久锁死降级、多线程共享缓存/字典无锁并发与 `_SQL_CACHE` 内存泄漏、`rag_policy` 未接入运行时且 RRF 40 字前缀碰撞吞并制度块、`finance_rules` 日期暴力截断与畸形货币串清洗失真 |
| **P2（一般 / 纵深防御与健壮性）** | **8** | `contract_agent` 全表扫描与 $1+7N+1$ 短连接风暴、变更后金额与负向变更率口径偏差、`feedback`/`review_queue` 并发写入竞态与 MySQL 队列容量统计漏计 `running`、RBAC `LEFT JOIN` 注入外层 `WHERE` 改变外连接语义及对公账号/格式化 PII 漏脱敏、`LIMIT 50` 截断谎报总行数、独立复核提示词硬编码豁免削弱独立性、语料快照哈希未归一化与非制表符明细绕过入库检查、多处运维清理与日志异常被静默吞没 |

---

## 一、完整调用链分析（用户请求 → 路由/护栏 → SQL 生成 → 执行 → 回答）

### 1.1 端到端主链路与旁路追溯架构图（Mermaid Flowchart）

```mermaid
flowchart TD
    Client["客户端请求 (HTTP REST)"] --> MW["request_context 中间件 (server.py:185)"]
    MW --> EP_Chat["POST /api/chat (server.py:744)"]
    MW --> EP_Agent["POST /api/agent/review (server.py:751)"]
    MW --> EP_Poll["GET /api/job/{job_id} (server.py:759)"]
    MW --> EP_Rows["GET /api/query_rows (server.py:1143) & /api/table_sample (server.py:1056)"]
    MW --> EP_Rev["GET /api/review (server.py:841) & POST /decision (server.py:853)"]

    EP_Chat --> Auth["_check_token & _identity_role_dept (server.py:273, 296)"]
    EP_Agent --> Auth
    Auth --> Enq["_enqueue 入队限流与持久化占位 (server.py:615)"]

    Enq -->|"STATE_BACKEND=sqlite"| MemQ["内存队列 _job_q + state_store.save_job (server.py:698-736)"]
    Enq -->|"STATE_BACKEND=mysql"| MysqlQ["enqueue_job_atomic GET_LOCK 事务入队 (state_store.py:697)"]

    MemQ --> W_Sqlite["单线程 _worker (server.py:529)"]
    MysqlQ --> W_Mysql["多线程 _mysql_worker_loop + claim_next_job + 心跳续租 (server.py:549, state_store.py:608)"]

    W_Sqlite --> Exec["_execute_job + _run_pooled 信号量池 (server.py:412, 138)"]
    W_Mysql --> Exec

    Exec -->|"kind == 'agent'"| CA["contract_agent.run_review (contract_agent.py:394) [未走 RBAC!]"]
    CA --> CA_Steps["resolve_targets(53) -> get_contract_facts(72) -> check_rules(98) -> _policy_lookup(237) -> _build_report(315)"]

    Exec -->|"kind == 'chat'"| LG["app_graph.invoke [带 Checkpointer 会话记忆] (server.py:446, graph.py:1445)"]
    LG --> Classify["classify 节点: 槽位抽取 + 硬编码前置路由 (graph.py:901)"]

    Classify --> RouteAfter["route_after_classify 条件路由 (graph.py:979)"]
    RouteAfter -->|"审批规则命中"| NodeRule["approval_node 确定性审批链 (graph.py:992)"]
    RouteAfter -->|"intent == 'blocked'"| NodeFail["sql_fail 阻断/失败回复 (graph.py:1426)"]
    RouteAfter -->|"实体/指标缺失或泛问"| NodeClarify["clarify_node 澄清追问 (graph.py:963)"]
    RouteAfter -->|"intent == 'chat'"| NodeChat["chat_reply 闲聊模型回复 (graph.py:1438)"]
    RouteAfter -->|"intent == 'rag'"| NodeRag["rag_answer: retrieve 混合检索 RRF+重排 -> 生成 -> 数字落地校验 (graph.py:1186, 1122, 1169)"]
    RouteAfter -->|"intent == 'sql'"| NodeGenSQL["gen_sql: schema_index 选表 + 槽位注入 + LLM 生成 + 季度修正 (graph.py:1252)"]

    NodeGenSQL --> NodeVal["validate_sql: SELECT前缀 + 危险词 + check_sql_whitelist(AST) + 聚合/选表/季度校验 + MySQL 5s 预执行 (graph.py:1283, 123)"]
    NodeVal --> RouteVal["route_validate 校验分支 (graph.py:1321)"]
    RouteVal -->|"校验失败且 retry_count < 3"| NodeGenSQL
    RouteVal -->|"校验失败且 retry_count >= 3"| NodeFail
    RouteVal -->|"validation == 'ok'"| NodeRunSQL["run_sql: 附加 LIMIT 50 + _SQL_CACHE + MySQL 执行 + 0行模糊/换表回退 (graph.py:1368, 1327, 1333)"]

    NodeRule --> Checkpoint["写入 Checkpointer 会话 history (_turn_record, graph.py:897)"]
    NodeFail --> Checkpoint
    NodeClarify --> Checkpoint
    NodeChat --> Checkpoint
    NodeRag --> Checkpoint
    NodeRunSQL --> Checkpoint
    Checkpoint --> PostRBAC["_with_row_scope: 后置调用 security.apply_row_scope 并二次调用 graph_run_sql (server.py:159, security.py:234)"]

    CA_Steps --> Sanitize["security.sanitize_output 输出敏感词过滤与 PII 脱敏 (server.py:432, 457, security.py:45)"]
    PostRBAC --> Sanitize
    Sanitize --> MA["可选: _multi_agent_review -> evaluate_result 并发复核与 Supervisor 裁定 (server.py:357, multi_agent.py:683)"]
    MA --> Persist["state_store.save_job('done') + finish_query + save_audit + add_review_item (server.py:473-500)"]
    Persist --> EP_Poll

    EP_Rows --> DirectSQL["check_sql_whitelist -> apply_row_scope -> _rows_sql_from 正则切片拼接执行 (server.py:1159-1197)"]
```

### 1.2 关键阶段、核心函数与精确源码定位表

| 链路阶段 | 核心函数 / 节点 | 精确 `文件:行号` | 核心职责与安全护栏 |
| :--- | :--- | :--- | :--- |
| **1. 网关接入与认证** | `request_context`<br>`_check_token`<br>`_identity_role_dept`<br>`submit_chat` / `submit_agent_review` | `server.py:185-203`<br>`server.py:273-293`<br>`server.py:296-301`<br>`server.py:743-755` | 注入 `X-Request-Id` 与安全响应头；校验 `auth.resolve_identity` 或 `ACCESS_TOKEN`；提取 `role` 与 `dept`（认证关闭时信任请求体/参数）。 |
| **2. 入队限流与持久化** | `_enqueue`<br>`_mysql_enqueue_job_atomic`<br>`log_query` / `save_job` | `server.py:615-740`<br>`state_store.py:697-765`<br>`state_store.py:768-780, 806-833` | 校验空问题与 2,000 字长度上限；清理过期任务；检查同 `session_id` 唯一活跃任务与 `MAX_QUEUE` 上限；落库 `query_log` 与 `jobs`。 |
| **3. 异步消费与并发池** | `_worker` / `_mysql_worker_loop`<br>`claim_next_job` / `heartbeat_job`<br>`_run_pooled` / `_execute_job` | `server.py:529-595`<br>`state_store.py:1120-1159`<br>`server.py:138-141, 412-526` | SQLite 单线程串行消费或 MySQL `FOR UPDATE SKIP LOCKED` 租约领取 + 后台心跳线程续租；通过 `asyncio.Semaphore(OLLAMA_POOL_SIZE)` 控制模型并发度。 |
| **4. 意图路由与前置护栏** | `classify`<br>`_is_write_request` / `_rule_route`<br>`_classify_intent`<br>`_intent_result` / `_missing_entity` / `_missing_metric`<br>`route_after_classify` / `_needs_clarify` | `graph.py:901-937`<br>`graph.py:620-625, 679-690`<br>`graph.py:808-828`<br>`graph.py:725-750, 786-805`<br>`graph.py:979-989, 950-960` | 抽取历史与本轮槽位；依次过审批规则匹配、写操作/敏感表正则阻断、元数据/流程/单属性硬编码分流、信号路由、LLM `Intent` 分类及省略句纠偏；对 `sql` 意图做未知实体/未知指标/泛问澄清拦截。 |
| **5. SQL 生成与反思重试** | `gen_sql`<br>`_slots_block` / `_normalize_quarter_sql`<br>`validate_sql`<br>`find_block_keyword`<br>`check_sql_whitelist`<br>`route_validate` | `graph.py:1252-1280`<br>`graph.py:861-896`<br>`graph.py:1283-1320`<br>`graph.py:89-92`<br>`graph.py:123-227`<br>`graph.py:1321-1326` | `schema_index.select_tables` 缩减候选表后调用 LLM 生成 SQL；剥离 `<think>`、代码块与注释并强制归一化季度；通过 `sqlglot` AST 校验单条 `SELECT`、禁用函数、表/列白名单、聚合语义、选表范围，并在 MySQL 上带 5s 超时预执行验证；失败最多重试 3 次。 |
| **6. SQL 执行与非对称分支** | `run_sql`<br>`_relax_eq_filters` / `_swap_paid_table`<br>`rag_answer` / `retrieve` / `_ungrounded_numbers`<br>`approval_node` / `clarify_node` / `chat_reply` / `sql_fail`<br>`contract_agent.run_review` | `graph.py:1368-1424`<br>`graph.py:1327-1347`<br>`graph.py:1186-1245, 1122-1134, 1169-1183`<br>`graph.py:992, 963, 1438, 1426`<br>`contract_agent.py:394-513` | `run_sql` 自动补 `LIMIT 50`、查 300s 内存缓存、执行 SQL 并在 0 行/全 `NULL` 时自动做 `=` 转 `LIKE` 及 `payment_tb ↔ contract_main_tb` 换表重查；`rag_answer` 执行向量+BM25 RRF 混合检索重排与数字落地校验；终点统一通过 `_turn_record` 写入会话检查点。 |
| **7. 后置 RBAC、脱敏、复核与响应** | `_with_row_scope` / `security.apply_row_scope`<br>`security.sanitize_output`<br>`_multi_agent_review` / `evaluate_result`<br>`job_status`<br>`table_sample` / `query_rows` | `server.py:159-181`, `security.py:234-257`<br>`security.py:45-46`<br>`server.py:357-397`, `multi_agent.py:683-850`<br>`server.py:758-819`<br>`server.py:1055-1208` | 图执行结束后再按 `role/dept` 改写 SQL 并重跑 `graph_run_sql`；输出做敏感词替换与 PII 脱敏；开启多 Agent 时执行「规划 → 多模型并发复核 → Supervisor 终审」并落入 `review_queue`；前端轮询 `/api/job/{job_id}` 获取答案，并可调用 `/api/table_sample` 与 `/api/query_rows` 查看底层明细行。 |

---

## 二、分层缺陷清单（P0 / P1 / P2）

> [!IMPORTANT]
> 本章节所有源码位置均已逐行核对实际文件与行号；所有触发条件均采用**概念性防御描述**，不包含任何攻击载荷或可利用脚本。

### 2.1 P0 级缺陷（高危：注入、权限隔离失效、跨用户泄密、并发状态损坏）— 共 6 项

#### [P0-01] `/api/query_rows` 存在 AST 校验与正则切片解析器差异（Parser Differential）及反斜杠未转义拼接导致的 SQL 注入与白名单/RBAC 双重绕过
- **精确位置**：`server.py:1115-1140`（`_rows_sql_from`）、`server.py:1142-1208`（`query_rows`，核心缺陷行 `1159-1174`、`1185-1197`）
- **触发条件（概念性防御描述）**：
  1. **AST 校验器与正则改写器语义不一致**：`query_rows` 先调用基于 `sqlglot` AST 的 `check_sql_whitelist(sql)`（`server.py:1159`）和 `security.apply_row_scope`（`server.py:1168`），随后却将字符串交给纯正则函数 `_rows_sql_from(sql)`（`server.py:1171`）。`_rows_sql_from` 未剥离 SQL 字符串字面量且未分析 AST 作用域，直接用 `\bfrom\s+([a-zA-Z_][a-zA-Z0-9_]*)`、`\bwhere\b` 及 `\b(order\s+by|limit|group\s+by|having)\b` 在原始字符串中匹配首个位置并做切片（`server.py:1126-1138`），最后直接拼入 `f'SELECT COUNT(*) FROM {table}{scope}'` 与 `f'SELECT * FROM {table}{scope} LIMIT %s'`（`server.py:1195-1197`）交给 `pymysql` 执行，且不再对拼接后的最终 SQL 做二次 AST 白名单校验。当客户端传入的合法 `SELECT` 语句在投影字符串字面量或嵌套表达式中包含上述关键字形态时，AST 阶段将其视为静态字符串常量放行，而正则阶段从字面量内部截断了左引号，造成引号上下文翻转（字符串内容跃迁为顶层可执行 SQL 语法）。
  2. **手工拼接 `dept` 未转义反斜杠**：在 `RBAC_ENABLED=True` 时，`server.py:1186-1187` 使用 `safe_dept = str(dept).replace("'", "''")` 手工构造 `forced_dept = f"{dept_col} = '{safe_dept}'"`。当 `CHATBI_AUTH_ENABLED=0`（`dept` 直接取自 HTTP 查询参数，`server.py:296-301, 1150`）或上游身份属性含反斜杠时，由于 MySQL 默认词法规则（未开启 `NO_BACKSLASH_ESCAPES`）将 `\` 视为转义符，尾部反斜杠会转义紧随其后的单引号，导致字符串闭合边界被破坏。
- **后果**：调用者可彻底绕过 `check_sql_whitelist` 的只读表/列白名单、禁用函数（如延时或环境探测函数）、`UNION` 禁令以及 RBAC 部门级行隔离，在数据库账号权限范围内读取任意库表数据或造成数据库资源耗尽。
- **修复建议**：
  1. 彻底删除 `_rows_sql_from` 的正则切片实现，改用 `sqlglot.parse_one(sql, read='mysql')` 在 AST 层验证单表查询（拒绝子查询/CTE/JOIN）、构造 `exp.select('*').from_(table_exp).where(where_exp)` 并序列化。
  2. 废除 `server.py:1186-1187` 的手工字符串拼接，对 `dept` 过滤一律采用 `pymysql` 参数化占位符 `%s` 传参，或统一经 `security.apply_row_scope` 在最终 AST 上注入后再调用 `check_sql_whitelist` 对最终待执行 SQL 做二次强校验。

#### [P0-02] RBAC 采用“先无隔离全量执行并落盘会话检查点、后置重跑覆盖”架构，导致跨轮对话越权泄密且重跑触发 `LIKE` 模糊回退破坏部门边界
- **精确位置**：`server.py:446-449`（`_execute_job`）、`server.py:159-181`（`_with_row_scope`）、`graph.py:897-900`（`_turn_record`）、`graph.py:1000-1005`（`_history_block`）、`graph.py:1327-1330`（`_relax_eq_filters`）、`graph.py:1368-1424`（`run_sql`）
- **触发条件（概念性防御描述）**：
  1. **先执行落盘、后鉴权覆盖**：在 `RBAC_ENABLED=True` 时，`server.py:446-449` 先完整运行 `app_graph.invoke`（内部无任何 `role/dept` 概念）。`graph.run_sql` 在 MySQL 上对未收窄的原始 SQL 完成全表/跨部门或禁查表（如 `auditor` 禁查的 `fin_report_tb`）查询，并将得出的真实数值答案通过 `_turn_record`（`graph.py:897-900`）持久化写入 LangGraph Checkpointer 的 `FinanceState.history`。随后 `_with_row_scope`（`server.py:170-178`）才调用 `security.apply_row_scope` 抛 `PermissionError` 或追加 `dept` 重跑；但已落入 Checkpointer 的未隔离历史记录不会被回滚或擦除。当同一 `session_id` 在下一轮发送普通闲聊（`intent='chat'`）或制度提问（`intent='rag'`）要求复述或总结上一轮助手回答时，`_history_block`（`graph.py:1000-1005`）会将 Checkpointer 中的越权数值拼入提示词，而 `_with_row_scope` 因 `out.get('intent') != 'sql'`（`server.py:165`）直接原样放行。
  2. **重跑触发模糊回退篡改 RBAC 谓词**：`_with_row_scope`（`server.py:173`）直接调用 `graph_run_sql` 执行已注入 `AND (dept = '当前部门')` 的 SQL。当用户查询其他部门的项目导致带权限 SQL 正常返回 0 行或 `SUM=NULL` 时，`graph.run_sql`（`graph.py:1385-1396`）会自动调用 `_relax_eq_filters`，将安全层注入的精确等值过滤 `dept = '...'` 一并改写为 `dept LIKE '%...%'`。若不同部门名称存在子串包含关系（如简称与全称、如“工程”与“工程部/工程管理部”），行级隔离边界即被击穿。
- **后果**：表级访问禁止（如审计角色越权读取财务月报）与部门级行隔离均可通过两轮多轮对话绕过泄密；同时每次受限查询均在数据库上执行两次（一次全表无权限、一次带权限），且模糊回退会污染权限谓词。
- **修复建议**：
  1. 将 `role` 与 `dept` 注入 `FinanceState`（由 `server.py` 调用 `app_graph.invoke` 时传入），把 `security.apply_row_scope` 前置到 `validate_sql` 与 `run_sql` **访问数据库及写入 Checkpointer 之前**执行，彻底移除 `server.py` 的后置 `_with_row_scope` 二次重跑逻辑。
  2. 在 `run_sql` 中将业务过滤谓词与安全隔离谓词严格解耦：先对业务谓词生成可选回退 SQL，每次回退候选 SQL 执行前必须重新通过 `security.apply_row_scope` 注入不可变精确等值 `dept` 条件。

#### [P0-03] 合同审查 Agent（`POST /api/agent/review`）、空 `role`/`dept` 缺省分支及主子表关联存在 RBAC 失败开放（Fail-Open）与完全绕过
- **精确位置**：`server.py:427-445, 750-755`（`submit_agent_review` 与 `_execute_job` 的 `agent` 分支）、`server.py:165`（`_with_row_scope`）、`security.py:69`（`TABLE_DEPT_COLUMNS`）、`security.py:253-254`（`apply_row_scope`）、`contract_agent.py:53-95`（`resolve_targets`、`get_contract_facts`）
- **触发条件（概念性防御描述）**：
  1. **合同审查 Agent 完全脱离 RBAC**：`POST /api/agent/review`（`server.py:750-755`）提取了 `role` 与 `dept` 存入 `job`，但 `_execute_job` 在 `job.get('kind') == 'agent'` 分支（`server.py:427-444`）调用 `contract_agent.run_review(job['question'])` 时完全未传递 `role/dept`，也无任何鉴权拦截；`contract_agent.py:56, 74-83, 444` 直接查询 `contract_main_tb` 全表及全部阶段子表、Spark 汇总表。
  2. **`/api/chat` 对空 `role` 失败开放**：`RBAC_ENABLED=True` 时，`/api/table_sample`（`server.py:1042`）与 `/api/query_rows`（`server.py:1163`）遇到空 `role` 均拒绝并返回 `403`，但 `_with_row_scope`（`server.py:165`）却判断 `if not RBAC_ENABLED or not job.get('role') ...: return out`——当未开启强认证或令牌未配置角色（`role=""`）时，调用 `/api/chat` 直接获得无限制全表全部门访问权限。
  3. **`apply_row_scope` 对 `finance` 角色缺失 `dept` 失败开放**：`security.py:253-254` 写为 `if role_def['dept_scope'] != 'dept' or not dept: return sql`。当 `role='finance'`（定义为“只看本部门数据”）但 `dept` 为空串或 `None` 时，函数未抛 `PermissionError` 拒绝，反而原样返回未加过滤的 SQL，使无部门绑定的 `finance` 请求自动提权为全部门可见。
  4. **合同子表与 v2 交易表无部门级联收窄**：`security.py:69` 仅登记 `contract_main_tb` 与 `payment_tb` 含 `dept` 列。当 `finance` 用户不关联主表、直接按 `contract_no` 单表查询 `contract_change_tb`、`contract_party_tb`、`contract_acceptance_tb`、`contract_pay_stage_tb`、`contract_receive_stage_tb` 或 Schema v2 的 `contract_txn_tb` / `contract_payment_tb` / `contract_receipt_tb` 时，`apply_row_scope` 因表无 `dept` 列而原样放行。
- **后果**：任何受部门隔离约束的财务经办人员或低权限访问者均可通过 `/api/agent/review`、不传 `role/dept` 或直查合同子表读取全公司所有部门的合同金额、结算额、收付款明细及相对方信息。
- **修复建议**：
  1. 在 `RBAC_ENABLED=True` 时统一实行 **Fail-Closed**：`job.get('role')` 为空或不在 `ROLE_DEFS` 中一律拒绝；`role_def['dept_scope'] == 'dept'` 且 `not dept` 时在 `security.apply_row_scope` 中直接抛出 `PermissionError`。
  2. 为 `contract_agent.run_review` 增加 `role` 与 `dept` 参数，在执行查询前校验角色对 `contract_main_tb` 等表的访问权，并在 `resolve_targets` 与 `get_contract_facts` 中强制附加 `dept = %s` 过滤。
  3. 在 `security.py` 中维护子表到 `contract_main_tb.contract_no` 的归属映射，对单表查询子表的 AST 自动注入 `contract_no IN (SELECT contract_no FROM contract_main_tb WHERE dept = ...)` 级联部门约束。

#### [P0-04] 人工复核列表、任务结果轮询及多轮会话缺少归属权/租户隔离，且多处状态表落盘未脱敏明文 PII
- **精确位置**：`server.py:840-850`（`list_reviews`）、`server.py:758-819`（`job_status`）、`server.py:604, 743-755`（`session_id` 未绑定身份）、`server.py:402-409`（`_persist_job`）、`server.py:473-474`（`add_review_item` 调用）、`server.py:633-636` 与 `state_store.py:734-744`（`_mysql_enqueue_job_atomic`）
- **触发条件（概念性防御描述）**：
  1. **`GET /api/review` 无角色与租户鉴权**：`decide_review`（`server.py:864`）限制了 `REVIEW_DECISION_ROLES = {'admin', 'finance'}`，但读取队列接口 `GET /api/review`（`server.py:840-850`）仅做基础 `_check_token`，无任何角色或部门过滤。当 `MULTI_AGENT_ENABLED=True` 时，所有 `sql`、`rule`、`agent` 及含数字的 `rag` 问答都会自动写入 `review_queue`（`multi_agent.py:409-412`）。任意通过基础口令/登录校验的只读或单部门用户请求 `GET /api/review?status=all`，即可拉取全系统所有部门用户的提问原文、执行 SQL、完整答案、`job_id` 与 `session_id`。
  2. **`GET /api/job/{job_id}` 无任务归属权校验**：`job_status`（`server.py:758-819`）不核对调用者身份/部门与 `jobs` 记录的创建者是否一致，利用从 `/api/review` 泄露（或枚举）的 `job_id` 即可读取任意任务的 `db_rows`（最多 20 行底层数据库记录预览，`server.py:465`）。
  3. **`session_id` 客户端任意指定导致会话劫持**：`ChatRequest.session_id`（`server.py:604`）默认值为 `'demo'` 且直接作为 LangGraph `thread_id`（`server.py:448`），未绑定认证用户名或角色部门，不同用户使用相同或他人 `session_id` 会直接串读他人多轮历史记忆。
  4. **多处状态表遗漏 PII 脱敏**：虽然 `audit` 表（`server.py:496`）和 SQLite 入队路径的 `query_log`（`server.py:718`）调用了 `security.redact_pii(q)`，但 `jobs.question`（`server.py:403`）、`review_queue.question`（`server.py:474`）以及 **MySQL 生产原子入队路径 `_mysql_enqueue_job_atomic` 写入的 `query_log.question`**（`server.py:634` → `state_store.py:735-736`，直接违背 `state_store.py:296`“问题先脱敏再入库”的承诺）全部写入了未脱敏的原始明文。
- **后果**：跨角色/跨部门全量财务查询结果与原始行明细越权泄露、跨用户多轮会话串号劫持，且用户提问中的身份证、手机号、银行卡号以明文落盘并通过 `/api/review` 暴露。
- **修复建议**：
  1. `GET /api/review` 增加角色鉴权（如仅限 `admin` 或按审核人所属 `dept` 过滤待审项）。
  2. `jobs` 表增加 `owner_user` 字段，`GET /api/job/{job_id}` 与 `POST /api/feedback` 校验请求者与任务归属人（或管理员角色）一致。
  3. 服务端在调用 `app_graph.invoke` 与同会话排队判重时，将内部会话键隔离为 `f"{user}:{role}:{dept}:{session_id}"`。
  4. 在 `state_store` 持久层入口（包括 `_mysql_enqueue_job_atomic`、`save_job`、`add_review_item`）统一强制对落盘文本执行 `security.redact_pii`。

#### [P0-05] SQL AST 白名单护栏存在列别名全局污染自绕过、`SELECT *` 无条件放行、嵌套 `UNION`/加锁子句漏检及函数黑名单缺失
- **精确位置**：`graph.py:97-104`（`_BLOCKED_SQL_FUNCS`）、`graph.py:123-227`（`check_sql_whitelist`，核心缺陷行 `140-148`、`152-161`、`181-188`、`207-225`）
- **触发条件（概念性防御描述）**：
  1. **同名 `AS` 列别名全局污染导致 `SAFE_COLUMNS` 100% 自绕过**：`check_sql_whitelist` 在 `graph.py:181-188` 遍历整棵语法树收集所有 `exp.Alias` 的别名写入全局集合 `column_aliases`，紧接着在 `graph.py:207` 构造 `allowed_idents = SAFE_COLUMNS | SQL_KEYWORDS | SAFE_TABLES | table_aliases | column_aliases`，并在 `graph.py:209-224` 对所有 `exp.Column` 仅判断 `if cname not in allowed_idents`。只要查询将任意不在 `SAFE_COLUMNS` 内的底层物理列加上 `AS` 同名别名（或在同一查询任意子句定义同名常量别名），该标识符便先进入 `column_aliases`，随后对真实物理列的白名单检查即恒为通过。
  2. **`SELECT *` 无条件跳过列级白名单**：`graph.py:215-218` 遇到 `isinstance(col.this, exp.Star) or cname == '*'` 直接 `continue`，使得任意 `SAFE_TABLES` 内的未授权列均可通过通配符整行读取。
  3. **`UNION`、`FOR UPDATE` 与 `SELECT INTO` 仅校验顶层 AST 根节点**：`graph.py:140-148` 仅检查顶层 `stmt = parsed[0]` 是否为 `exp.Union` 以及顶层 `stmt.args` 是否含 `locks`/`into`。当 `UNION`（或 `INTERSECT`/`EXCEPT`）被包裹在派生表 `FROM (...) AS t`、`IN (...)` 子查询或 `WITH` CTE 内部时，顶层 `stmt` 仍为 `exp.Select`，直接绕过第 141 行的“禁止 UNION 查询注入”检查。
  4. **函数采用黑名单且未对齐 `sqlglot` 归一化名称**：`graph.py:152-161` 仅按 `_BLOCKED_SQL_FUNCS` 黑名单拦截函数，既遗漏了 `sqlglot` 标准 AST 节点归一化后的函数名（如 `CURRENT_DATABASE` 不在 `_BLOCKED_SQL_FUNCS` 中），也未阻断 `UPDATEXML`、`EXTRACTVALUE`、`REGEXP_LIKE`（正则回溯 CPU 放大）、`REPEAT`/`SPACE`/`EXPORT_SET`（内存放大）等高风险数据库函数。
- **后果**：`SAFE_COLUMNS` 列级访问控制与 `UNION` 防护可被轻易绕过（尤其在直接接收外部 `sql` 参数的 `/api/query_rows` 接口，或模型受提示诱导生成复杂 SQL 时），导致未授权列暴露或单次 5s 窗口内的数据库 CPU/内存拒绝服务。
- **修复建议**：
  1. 将 `SAFE_COLUMNS` 重构为按表绑定的字典 `SAFE_TABLE_COLUMNS: dict[str, set[str]]`；校验 `exp.Column` 时按当前作用域解析其归属的是真实表还是派生表/CTE，真实表列严禁与 `column_aliases` 或 `SQL_KEYWORDS` 混用校验，并禁止在对外接口与生成 SQL 中使用未展开的 `SELECT *`（或由白名单自动展开为该表允许列）。
  2. 使用 `stmt.find_all((exp.Union, exp.Intersect, exp.Except))` 全局禁止集合并操作，并遍历全部 `stmt.find_all(exp.Select)` 检查 `locks` 与 `into`。
  3. 将 SQL 函数检查改为显式**白名单制**（仅放行聚合、窗口、基础数值/空值处理函数）。

#### [P0-06] MySQL 队列租约超时回收后缺乏 Fencing Token（`worker_id` 归属校验）引发脑裂覆盖，且异常路径下 `GET_LOCK` 连接池泄漏可致全局入队死锁
- **精确位置**：`state_store.py:421-444`（`_mysql_save_job`）、`state_store.py:806-833`（`save_job`）、`state_store.py:607-631`（`_mysql_claim_next_job`）、`state_store.py:696-765`（`_mysql_enqueue_job_atomic`）、`state_store.py:173-187`（`_PooledConn.close`）、`server.py:551, 578-595`（`_mysql_worker_loop` 对比 `graph.py:326`）
- **触发条件（概念性防御描述）**：
  1. **租约时长小于正常执行耗时 + 无 Fencing 写回覆盖**：`JOB_LEASE_SECONDS` 默认 120s（`server.py:551`），而单次 LLM 调用超时为 180s（`graph.py:326`），叠加 3 次 SQL 重试与多轮多 Agent 复审，单任务耗时可超 200~400s。当数据库发生短暂网络抖动导致后台心跳线程续租失败时（`server.py:582-585` 仅记录日志，不会中断正在执行的任务），租约到期后第二个 worker 通过 `_mysql_claim_next_job`（`state_store.py:617`）认领同一 `job_id` 并更新 `worker_id = W2`。此时新旧两个 worker 在同一 `session_id` 上并发执行 `app_graph.invoke` 破坏同一会话检查点；当旧 worker W1 结束并调用 `_persist_job` → `_mysql_save_job`（`state_store.py:427-441`）时，`INSERT INTO jobs ... ON DUPLICATE KEY UPDATE` 完全不检查当前行 `worker_id` 是否仍为 W1，直接覆盖 W2 的状态并将 `worker_id` 与 `lease_until` 清空为 `NULL`（甚至触发第三个 worker 再次认领）。
  2. **线程本地连接池归还仍持有 MySQL `GET_LOCK` 的会话连接**：`_mysql_enqueue_job_atomic`（`state_store.py:707-765`）在线程本地复用的 `_PooledConn` 上获取 MySQL 会话级命名锁 `GET_LOCK('chatbi_enqueue_queue', 5)`。若 `GET_LOCK` 已在服务端成功获锁但随后赋值前发生非连接异常/任务取消，或 `finally` 中 `SELECT RELEASE_LOCK` 失败并被 `except Exception: pass`（`state_store.py:759-760`）静默吞掉，由于 `invalidated` 为 `False`，`conn.close()` 会将底层连接放回 `_mysql_tls.conn` 继续存活。MySQL 命名锁绑定会话且同会话重入会递增引用计数，导致该连接永久独占 `'chatbi_enqueue_queue'`，所有其他线程与实例入队均等待超时返回 `busy`（HTTP 503）。
- **后果**：多 worker / 多副本生产部署下出现同一任务并发重入、会话记忆写坏、旧任务异常/脏结果覆盖新任务，或因命名锁泄漏导致全集群入队瘫痪（持续 503）。
- **修复建议**：
  1. 在 `jobs` 表引入 `attempt`（Fencing Token）并在 `save_job` / 完成状态更新时改用带归属条件的状态机更新 `UPDATE jobs SET status=%s, ... WHERE job_id=%s AND worker_id=%s AND status='running'`；若受影响行数为 `0`，说明租约已被剥夺，当前 worker 必须立即丢弃结果、跳过审计落库。心跳连续失败超过剩余租约时间时应主动触发取消信号。
  2. 在 `_mysql_enqueue_job_atomic` 的 `finally` 块中，只要曾发起过 `GET_LOCK`，就必须执行 `SELECT RELEASE_LOCK(%s)` 并校验返回值等于 `1`；一旦 `RELEASE_LOCK` 抛异常或返回值不为 `1`，必须调用 `_mysql_invalidate(conn)` 物理关闭并销毁底层连接，严禁归还连接池。

---

### 2.2 P1 级缺陷（重要：复核闸门失效、脆弱硬编码分支、核心异常吞没、并发安全）— 共 9 项

#### [P1-01] 多 Agent 复核判定异常（`flag`）与人工审核驳回（`rejected`）未与任务结果联动，幻觉或已驳回答案仍直接对外展示
- **精确位置**：`server.py:469-492`（`_execute_job`）、`server.py:774-775, 800-801, 815-816`（`job_status`）、`server.py:852-880`（`decide_review`）、`state_store.py:578-592, 1058-1083`（`decide_review_item`）
- **触发条件（概念性防御描述）**：开启 `MULTI_AGENT_ENABLED=True` 后，当多 Agent 确定性硬检查失败或复核模型/Supervisor 明确裁定 `verdict='flag'`（检出数字篡改、口径错误或无依据编造），甚至当 `state_store.add_review_item` 入队失败抛错被 `server.py:475-476` 吞掉时，`_execute_job` 依然把任务标记为 `status='done'` 并将原始 `answer` 直接暴露给 `GET /api/job/{job_id}`。此外，当财务/管理员调用 `POST /api/review/{review_id}/decision` 作出 `decision='rejected'` 驳回决定后，`decide_review_item` 仅修改 `review_queue.status`，从未同步更新 `jobs.result_json` 与内存 `_jobs[job_id]`（其 `multi_agent.human_confirmation` 永久保持 `'pending'`），也未清理 LangGraph Checkpointer 中已记录的错误答案。
- **后果**：多 Agent 协同复核与人工确认机制仅起到“旁路记账”作用，无法真正拦截已被证实错误的财务数字，即使人工明确驳回后，前端轮询与同一会话后续问答仍继续读取和使用错误答案。
- **修复建议**：
  1. 当 `ma['verdict'] in ('flag', 'uncertain', 'degraded')` 时，禁止直接作为无警告的 `done` 正常答案输出（应置为 `pending_review` 暂缓展示原始数字，或替换为待人工复核占位提示），且 `add_review_item` 落库失败时按任务失败或阻断处理。
  2. 在 `decide_review` 事务内联动更新对应 `job_id` 在 `jobs` 表及内存 `_jobs` 中的 `human_confirmation` 状态；若为 `rejected`，同步撤回 `jobs.result_json` 中的错误答案并标记/清理对应会话检查点历史。

#### [P1-02] `classify` 与 `_rule_route` 前置硬编码正则抢夺模型语义判断，误将大量合法财务查数强制导向 `rag` 或误杀为 `blocked`
- **精确位置**：`graph.py:612-625`（`_WRITE_VERB_RE`、`_WRITE_UPDATE_RE`、`_SENSITIVE_DB_RE`、`_is_write_request`）、`graph.py:665-690`（`_POLICY_SIGNAL_RE`、`_rule_route`）、`graph.py:908-928`（`classify`）
- **触发条件（概念性防御描述）**：
  1. `_rule_route`（`graph.py:684-685`）在评估 `schema_index.routing_evidence(q)` 数据表/字段证据之前，无条件执行 `if _POLICY_SIGNAL_RE.search(q): return 'rag'` 且未排除数据聚合/数值信号。由于 `_POLICY_SIGNAL_RE` 包含 `'差旅'`、`'报销'`、`'招待'`、`'补助'`、`'补贴'`、`'住宿'`、`'标准'`、`'费用'`、`'包含哪些'`、`'哪些类型'` 等常见财务报表科目或统计词，用户询问真实表内数据（如“8月差旅费/业务招待费本年累计是多少”、“收款合同包含哪些类型及各自合同额合计”、“高标准厂房项目已付金额多少”）均在到达 LLM 前被硬编码劫持到 `rag` 制度检索。
  2. `_WRITE_UPDATE_RE = re.compile(r'(把|将|帮我|请)[^。？?]{0,30}(更新|修改)')`（`graph.py:613, 623-625`）由于排除了含“请/帮我”句式的豁免，任何带礼貌前缀且询问业务变更/更新记录的只读查询（如“请查询最近修改过的合同变更记录”、“帮我查一下本年更新的交易流水”）均被硬编码误判为 `intent='blocked'` 写操作。
  3. `_SENSITIVE_DB_RE`（`graph.py:616`）中的 `(查看|列出|查询).{0,10}所有表` 会误拦截“查询8月财务月报所有表项”等正常业务表达。
- **后果**：大量自然语言查数请求被粗糙的前置硬编码正则错判或直接拒答，既剥夺了 LLM 结合上下文做语义消歧的能力，也造成极高的业务误报率。
- **修复建议**：
  1. 取消 `_POLICY_SIGNAL_RE` 对数据证据的无条件优先压制：当 `_POLICY_SIGNAL_RE` 与 `schema_index.routing_evidence`（或 `_DATA_QUERY_SHAPE_RE`）同时命中产生歧义时，返回 `None` 交由结构化意图分类 LLM 结合上下文裁定。
  2. 收紧前置写操作与系统表正则，仅在明确出现“改为/改成/删掉/清空表/mysql.user/information_schema”等无歧义指令时前置快速拒绝；对含“修改记录/变更修改/最近更新”等业务词的问句交由下游 `check_sql_whitelist`（AST 级只读保障）兜底。

#### [P1-03] 多轮槽位在 `FinanceState` 中永久跨轮累积，配合单字追问硬编码（`那/呢/还有/换成`），导致新问题口径被旧槽位静默篡改且澄清护栏永久失效
- **精确位置**：`graph.py:831-896`（`_extract_slots`、`_is_followup`、`_effective_slots`、`_slots_block`、`_normalize_quarter_sql`）、`graph.py:903, 932-936`（`classify`）、`graph.py:950-960`（`_needs_clarify`）、`graph.py:1305-1310`（`validate_sql`）
- **触发条件（概念性防御描述）**：
  1. **槽位只增不清，击穿澄清护栏**：`classify`（`graph.py:903`）在每一轮无条件执行 `slots = _extract_slots(q, state.get('slots'))` 并写回状态；而 `_needs_clarify`（`graph.py:951-954`）直接检查 `state.get('slots')` 而非 `_effective_slots(state)`。只要用户在第一轮提过任意年份季度、月份、合同类型、“天晟”或合同号，此后整个会话中任何既无时间又无对象的模糊提问（如“一共付了多少钱？”）都会因残留槽位非空而跳过 `clarify_node`。
  2. **单字硬编码误判追问导致跨季度/跨合同口径篡改**：`_is_followup`（`graph.py:851-853`）仅靠 `'那' in q`、句末 `'呢'`、`'还有' in q` 或 `'换成' in q` 判定追问。用户提出全新的完整问题（如“天晟全部收款合同还有多少份？”、“所有类型的收款合同税额合计是多少呢？”）只要包含“还有”或句尾带“呢”，就会被硬编码强行继承数轮前残留的 `quarter='2026Q2'`、`contract_type='服务'` 或 `contract_no='HT-2026-001'`；更严重的是，`_normalize_quarter_sql`（`graph.py:885-896`）和 `validate_sql`（`graph.py:1305-1310`）会依据继承来的 `quarter` 强行改写 SQL 并拒绝任何不带 `source_month = '2026Q2'` 的全量查询，同时 `classify`（`graph.py:932-936`）还会把上一轮为 `sql` 后紧跟的带“呢”闲聊强行改成 `sql`。
- **后果**：多轮对话中出现隐蔽的财务口径污染（用户问全量/全年，系统却强制按历史某季度或某份合同过滤计算），且澄清追问护栏在首轮查询后即告失效。
- **修复建议**：
  1. `_needs_clarify` 必须基于当前轮实际生效的槽位与指代消解结果判定，而非历史累积字典。
  2. 废弃以 `'那/呢/还有/换成'` 单字子串判定槽位继承的硬编码逻辑，改为结合句子完整性（是否已显式包含新的主语/表域/全量范围词如“全部/所有/全年”）或轻量指代改写模型判定；当用户开启完整新问题时清理过期槽位。
  3. `_normalize_quarter_sql` 与 `validate_sql` 的季度值强制锁定仅在**本轮问题原文**显式提取出季度（或明确追问该季度）时启用。

#### [P1-04] 实体与指标前置硬编码校验仅覆盖 3 张旧表，且数据库异常被静默吞没后将残缺词表缓存 10 分钟，误杀大量合法查询
- **精确位置**：`graph.py:696-750`（`_ENTITY_SUFFIX_RE`、`_known_entities`、`_missing_entity`、`_intent_result`）、`graph.py:754-805`（`_METRIC_SUFFIX_RE`、`_known_metrics`、`_missing_metric`）
- **触发条件（概念性防御描述）**：
  1. **表覆盖严重不全与泛指词误杀**：`SAFE_TABLES` 共包含 20 张业务与公开表，但 `_known_entities()`（`graph.py:711-713`）仅从 `payment_tb`、`contract_main_tb`、`contract_party_tb` 三张表加载实体词表，遗漏了 `contract_tb`（`contract_name`）、`contract_acceptance_tb`（`acceptance_unit`）、Schema v2 核心表 `party_tb`（`party_name`）及 5 张公开 ADS 表。任何查询 `party_tb` 中相对方公司/科技/集团名称、验收单位（如“XX设计院”），乃至查询 SEC 公开表时出现的泛指词（如“2024财年披露营收的**上市公司**有多少家”命中 `_ENTITY_SUFFIX_RE` 的 `公司` 后缀，或“合同**总金额** / 未核销**差额金额**”命中 `_METRIC_SUFFIX_RE` 的 `金额` 后缀）均会被判定为缺失实体/缺失指标，直接路由至 `clarify_node` 拒答。
  2. **吞没异常并写入 600 秒负缓存**：当 `_known_entities()`（`graph.py:717-722`）或 `_known_metrics()`（`graph.py:780-783`）遇瞬时数据库连接波动抛错时，`except Exception:` 静默吞掉异常不记任何日志，并立即执行 `_ENTITY_CACHE.update(ts=now, values=vals)` / `_METRIC_CACHE.update(ts=now, values=vals)` 将缺失 `contract_party_tb.party_name`、`contract_name` 和 `fin_report_tb.item` 的残缺集合缓存整整 10 分钟。
- **后果**：Schema v2、公开数据 ADS 与收款合同表上的合法查询被前置硬编码校验误拦截；一旦发生瞬时数据库闪断，随后 10 分钟内所有涉及相对方公司名或财务月报具体科目的正常提问均会被系统错误拒答。
- **修复建议**：
  1. 补全 `party_tb`、`contract_tb`、`contract_acceptance_tb` 等表的实体来源，扩充泛指停用词（如“上市公司/子公司/母公司/总公司/总金额/差额”），并仅在 `schema_index.select_tables(q)` 锁定封闭域内部台账表时才启用封闭实体强校验。
  2. 数据库加载抛异常时必须记录 `WARNING/ERROR` 日志，且**严禁更新缓存时间戳 `ts`**（不缓存降级残缺结果），同时为 `_ENTITY_CACHE` 和 `_METRIC_CACHE` 加锁保护。

#### [P1-05] `run_sql` 零结果时的硬编码回退（`_relax_eq_filters` 与 `_swap_paid_table`）会反转状态枚举语义或静默跨表换口径
- **精确位置**：`graph.py:1327-1347`（`_relax_eq_filters`、`_swap_paid_table`）、`graph.py:1385-1396, 1410-1415`（`run_sql`）
- **触发条件（概念性防御描述）**：当某条合法 SQL 因业务事实确无匹配记录而返回 0 行或聚合全 `NULL` 时，`run_sql`（`graph.py:1385-1396`）不区分列类型自动执行：
  1. `_relax_eq_filters`：将 SQL 中全部 `= 'xxx'` 正则替换为 `LIKE '%xxx%'`。当查询包含状态枚举列或编号列时，会直接引发语义反转——例如查询 `party_tb` 中 `status = 'active'` 恰无记录时，被自动改为 `status LIKE '%active%'`，从而**错误命中 `status = 'inactive'`（已停用主体）**；`status = 'paid'` 放宽后会命中 `'unpaid'`；短合同编号会串号匹配前缀相同的其他合同。
  2. `_swap_paid_table`：自动在 `payment_tb`（物业板块付款台账）与 `contract_main_tb`（合同台账主表）之间静默换表重查。对于 `SUM(paid_amount)` 等单行单列聚合查询（`graph.py:1410-1415`），`answer` 只输出一个裸数字字符串，未在回答正文中提示系统已擅自切换至另一张业务口径不同的台账表。
- **后果**：在原本应诚实返回“未查询到记录（0）”的财务场景下，系统自动篡改枚举过滤条件或跨账套取数并返回错误数字，直接破坏财务数据准确性与可信度。
- **修复建议**：
  1. 改基于 `sqlglot` AST 实施受控模糊回退：仅允许对明确登记的中文实体名称列（`project_name`、`contract_name`、`party_name`）将 `EQ` 放宽为 `LIKE`，严禁触碰 `status`、`contract_type`、`uom`、`contract_no`、`source_month`、`report_month`、`dept` 等枚举、编码、时间与权限列。
  2. 发生任何模糊回退或同构表切换且命中数据时，必须在 `answer` 文本中显式附注实际命中的表名、字段与实体值（或改为澄清确认），不得只返回裸数字。

#### [P1-06] 向量库懒加载异常被静默吞没且永久锁死 `_VECTOR_READY = True`，导致 RAG 语义检索与检查点持久化静默永久降级
- **精确位置**：`graph.py:551-571`（`_ensure_vector_store`）、`graph.py:1024, 1068`（`_RAG_CORPUS` 与 `_bm25`）、`graph.py:1086-1092`（`_hybrid_search`）、`graph.py:1483-1490`（`_make_checkpointer`）
- **触发条件（概念性防御描述）**：
  1. 首次触发 `_ensure_vector_store`（`graph.py:561-570`）时，若 Embedding 服务或 Qdrant/FAISS 索引因启动时序或瞬时网络超时抛错，`except Exception:` 静默吞没异常（零日志），将 `VECTOR_OK` 设为 `False`，同时**无条件执行 `_VECTOR_READY = True`**。此后在进程整个生命周期内，`_ensure_vector_store` 首行 `if _VECTOR_READY: return` 永远短路返回，即使下游向量服务 1 秒后恢复也无法自愈。
  2. 降级后仅剩的内存 `_bm25`（`graph.py:1024, 1068`）只构建于静态基础语料 `rag_corpus.CORPUS`，完全不包含扩展语料、PDF 语料及增量入库到向量库的知识资产；且运行期 `vec_store.similarity_search` 抛错同样被 `graph.py:1091-1092` 静默吞没。
  3. 默认 SQLite 检查点初始化 `_make_checkpointer`（`graph.py:1483-1490`）失败时同样通过 `except Exception: return MemorySaver()` 无日志静默退回内存模式，导致重启即丢全部多轮记忆而运维毫不知情。
- **后果**：启动抖动或瞬时故障被放大为进程级永久功能退化，增量/PDF 制度库静默失联，且 `/api/health`（仅探测外部端口连通性，不检查 `graph.VECTOR_OK`）仍报告健康。
- **修复建议**：
  1. `_ensure_vector_store` 初始化失败时记录结构化 `ERROR` 日志，不将 `_VECTOR_READY` 置为永久 `True`，改为记录 `_VECTOR_NEXT_RETRY_TS = time.time() + 30` 实现定期自愈重连，并将 `vector_store_loaded` 状态纳入 `/api/health`。
  2. `_hybrid_search` 向量检索异常与 `_make_checkpointer` 降级 `MemorySaver` 时必须输出明确告警日志并计入降级监控指标。

#### [P1-07] 多线程共享可变状态无锁并发读写，且全局 `_SQL_CACHE` 无容量上限与主动淘汰导致内存泄漏
- **精确位置**：`graph.py:1348, 1373-1397`（`_SQL_CACHE`）、`server.py:63-69`、`server.py:144-150`（`_record_duration`）、`server.py:198`、`server.py:304-323`（`_cleanup_jobs`）、`server.py:335-355, 524-526, 546`（`_evict_sessions` 与 `_last_seen`）
- **触发条件（概念性防御描述）**：
  1. 在 FastAPI 多工作线程处理 HTTP 请求、`asyncio.to_thread` 并发执行图节点（`OLLAMA_POOL_SIZE > 1`）以及 MySQL 多消费线程（`WORKER_CONCURRENCY > 1`，`server.py:238-244`）并发运行环境下：`server.py` 的全局字典 `_last_seen` 在 `_execute_job` 尾部与 `_evict_sessions` 中无锁读写与排序（且 SQLite 模式下 `_execute_job` 的 `finally` 第 526 行与 `_worker` 的 `finally` 第 546 行对同一任务重复调用两次 `_evict_sessions()`）；`_counters`、`_durations`、`_max_request_s`、`_last_purge_ts` 同样在无锁条件下跨线程并发读写递增。
  2. `graph.py:1348` 的 `_SQL_CACHE` 为全局普通 `dict`，在限流池线程与 `_with_row_scope` 线程间无锁读写，且只增不删（仅在再次命中完全相同的 SQL 字符串时才检查 300s TTL，从不清理已过期或一次性动态 SQL 键）。
- **后果**：并发访问下可引发字典遍历期变更异常（`RuntimeError`）、Prometheus 指标与慢请求峰值统计竞态失真；长期运行后不同用户提问产生海量不同 SQL 字符串与结果集常驻 `_SQL_CACHE`，导致服务内存持续增长泄漏。
- **修复建议**：
  1. 为 `_SQL_CACHE` 引入 `threading.Lock` 与最大条目上限（如 `OrderedDict` LRU，`maxsize=512`），每次写入时顺带淘汰已超 TTL 或最久未使用的缓存项。
  2. 使用专用锁保护 `_last_seen`、指标计数器字典及 `_last_purge_ts` 的检查更新临界区，并删去 `_worker`（`server.py:546`）中的冗余 `_evict_sessions()` 调用。

#### [P1-08] `rag_policy.py` 的上下文预算护栏未接入 `graph.py` 运行时（且存在元组类型不兼容），混合检索 RRF 以 `text[:40]` 前缀去重静默吞并同抬头制度块
- **精确位置**：`rag_policy.py:123-139`（`context_budget`、`validate_context_budget`）、`graph.py:1080-1109`（`_hybrid_search`，第 `1104, 1107` 行）、`graph.py:1205`（`rag_answer`）
- **触发条件（概念性防御描述）**：
  1. **预算策略悬空且签名不兼容**：`rag_policy.py` 设计了 `validate_context_budget(chunks, top_k)` 以保证“库变大也不会让提示词线性膨胀”，但 `graph.py` 全程未导入或调用 `rag_policy`；`rag_answer`（`graph.py:1205`）直接将检索返回的所有 `page_content` 原样拼接进提示词，无任何单块字符上限或总预算裁剪。且 `validate_context_budget`（`rag_policy.py:135`）假定元素为 `str` 或 `dict`（调用 `c.get("text", "")`），而 `graph.retrieve()` 实际返回 `(text, meta, score)` 三元组，若直接传入会立即抛出 `AttributeError`。
  2. **RRF 前 40 字符去重键冲突**：`_hybrid_search`（`graph.py:1104, 1107`）使用 `fused.setdefault(text[:40], [text, meta, 0.0])` 合并检索结果。企业制度汇编、PDF 切片或操作手册常带有超过 40 字的统一文档头/路径前缀（如“【天晟集团财务管理制度汇编（2026年修订版）·第三章 费用与报销管理规范】…”），所有共享前 40 字的不同细分条款在 RRF 阶段会被当成同一段文本合并，后续条款正文被静默丢弃。
- **后果**：超长向量块在运行时不受预算约束导致提示词膨胀；而带有标准长标题前缀的多条核心制度条款在检索融合阶段发生哈希前缀碰撞，导致关键规定永远无法被召回。
- **修复建议**：
  1. 将 `_hybrid_search` 的 `fused` 字典键由 `text[:40]` 改为全文归一化哈希（`hashlib.sha256(normalize_text(text).encode('utf-8')).hexdigest()`）。
  2. 在 `rag_policy.validate_context_budget` 中支持 `(text, meta, score)` 元组结构，并在 `graph.rag_answer` 构造 `context` 前接入 `rag_policy` 预算校验与安全裁剪。

#### [P1-09] `finance_rules.py` 日期与数值清洗规则过度宽松，暴力截断掩盖尾部损坏数据并将畸形货币串误判为合法数值或“缺失”
- **精确位置**：`finance_rules.py:43-46, 77`（`UNIT_PER_SHARE_RE`、`classify_unit`）、`finance_rules.py:170-193`（`check_date`）、`finance_rules.py:225-245`（`validate_number`）
- **触发条件（概念性防御描述）**：
  1. **日期前 10 位盲截断与上界格式比较缺陷**：`check_date`（`finance_rules.py:180`）只要见 `len(raw) >= 10 and raw[4] == "-" and raw[7] == "-"` 就无条件截取 `raw[:10]`，完全不校验第 10 位之后的内容，导致 `"2026-08-15CORRUPTED"`、`"2026-08-15999"` 等字段拼接错位脏数据被静默截断并标记为 `DATE_STATUS_OK`；同时第 191 行 `ymd > max_yyyymmdd` 对归一化后的 8 位 `ymd` 与未归一化的 `max_yyyymmdd` 直接做字符串比较，若调用方传入 `"2026-12-21"` 格式上界，因 `'0' > '-'` 会导致所有 2026 年合法日期被误判为 `out_of_range`。
  2. **数值全局字符替换违背“缺失 vs 非法”契约并引入量级失真**：`validate_number`（`finance_rules.py:236-241`）在 `Decimal(s)` 解析失败后，直接用 `.replace(",", "").replace("$", "").replace(" ", "")` 删除任意位置的逗号、美元符和空格。这导致：① 非空脏字符串如 `"$$$"`、`", ,"` 清洗后变为空串，在第 237-238 行返回 `NUMBER_STATUS_MISSING` 而非 `NUMBER_STATUS_INVALID`（直接违反模块头部第 12 行“缺失与非法严格区分”的规范）；② 乱序损坏串（如 `"1$2,3 4"`）或欧洲小数格式（如 `"1.234,56"`）被静默清洗为放大百倍的错误 `Decimal` 并判定为 `NUMBER_STATUS_OK`。
  3. **每股单位正则未校验 ISO 币种**：`UNIT_PER_SHARE_RE`（`finance_rules.py:43, 77`）仅匹配 `^[A-Z]{3}/(SHARES?|SHARE)$`，未核对斜杠前 3 位代码是否在 `ISO_CURRENCIES` 中，导致 `"XYZ/SHARE"` 等未知单位被误归类为 `"other_known"`。
- **后果**：离线财务审计与数据清洗管线放行损坏日期、错位金额和未知单位，造成入仓 ADS 数据与质量报告失真。
- **修复建议**：
  1. `check_date` 改用完整锚定正则匹配合法日期或合法 ISO-8601 时间戳后缀，入口处先对 `max_yyyymmdd` 执行同样的 8 位数字归一化校验。
  2. `validate_number` 先用严格数值语法正则（限定前导可选正负号/`$` 及合法的每三位千分位逗号分组）验证格式，不匹配的非空字符串一律返回 `NUMBER_STATUS_INVALID`。
  3. `classify_unit` 对 `CCC/SHARE(S)` 形态额外校验 `u.split("/", 1)[0] in ISO_CURRENCIES`。

---

### 2.3 P2 级缺陷（一般：性能瓶颈、次级竞态、口径偏差、脱敏盲区、可观测性缺失）— 共 8 项

#### [P2-01] `contract_agent.py` 每次请求全表拉取 `contract_main_tb` 且按合同逐表新建短连接（$1+7N+1$ 次连接风暴），无超时护栏
- **精确位置**：`contract_agent.py:27-36`（`_q`）、`contract_agent.py:53-69`（`resolve_targets`）、`contract_agent.py:72-95`（`get_contract_facts`）、`contract_agent.py:413-445`（`run_review`）
- **触发条件（概念性防御描述）**：`resolve_targets`（第 56 行）即使在问题已包含精确合同号 `HT-YYYY-NNN` 时，仍先执行 `SELECT * FROM contract_main_tb` 全表扫描拉入内存；随后对匹配到的 $N$ 份合同在循环中串行调用 `get_contract_facts`，内部每次调用 `_q` 都执行一次独立的 `pymysql.connect(**DB)` 建立与关闭 TCP 连接，既无连接复用、无命中合同数上限，也未像 `graph.py` 那样设置连接超时与 `SET SESSION max_execution_time=5000`。
- **后果**：合同主表规模增长或一次命中多份合同时，单次请求即可产生上百次 MySQL 连接建立开销，易触发数据库连接池耗尽或慢查询堆积。
- **修复建议**：将 `resolve_targets` 改为数据库侧参数化过滤（`WHERE contract_no = %s` 或带 `LIMIT` 的项目名/合同名匹配）；单次 `run_review` 共享同一只读游标并通过 `WHERE contract_no IN (...)` 批量查询 6 张子表，同时配置 `connect_timeout`、`read_timeout` 与会话级 `max_execution_time`。

#### [P2-02] `contract_agent.py` 变更后金额与高变更率体检口径同主库 Schema 不一致，漏检大额负向核减与正负抵消变更
- **精确位置**：`contract_agent.py:93, 138-144, 171-177, 208-220`（对比 `graph.py:387-390` `NL2SQL_SYS`）
- **触发条件（概念性防御描述）**：`contract_agent.py` 在 `check_rules`（第 171 行）与 `build_approval_flow`（第 209 行）中固定用 `contract_amt + sum(change_amount)` 推导变更后金额，忽略了 `contract_change_tb` 最新一条变更记录的 `new_amount` 权威累计列；同时第 138 行 `CHANGE_RATIO_HIGH` 仅在净变更额 `change_sum > 0` 时判断 `change_sum / contract_amt >= 0.10`，若发生 $\ge 10\%$ 的大额合同核减（负值变更）或多笔大额增减正负相抵（`change_sum` 接近 0），均不会触发比例预警。
- **后果**：合同审查 Agent 报告的“变更后金额”可能与 ChatBI SQL 问答链路结果矛盾，且大额负向变更或反复大额增减对冲的审计风险被漏报。
- **修复建议**：优先采用按 `change_date, change_no` 排序后最新一条记录的 `new_amount`（并增加 `contract_amt + change_sum != latest_new_amount` 的台账勾稽校验规则）；变更比例预警同时覆盖 `abs(change_sum) / contract_amt >= 0.10` 与 `sum(abs(change_amount)) / contract_amt >= 0.10`。

#### [P2-03] `state_store.py` 中 `feedback` 缺少唯一约束致并发重复记账、`_mysql_add_review_item` 存在唯一键冲突竞态，且 MySQL 队列上限统计漏计 `running` 任务
- **精确位置**：`state_store.py:72-82, 297-308`（`feedback` DDL）、`state_store.py:499-513, 940-960`（`add_feedback`）、`state_store.py:533-553`（`_mysql_add_review_item`）、`state_store.py:728-733`（`_mysql_enqueue_job_atomic` 对比 `server.py:705-706`）
- **触发条件（概念性防御描述）**：
  1. `feedback` 表未对 `job_id` 建立唯一约束，`add_feedback` 执行非加锁“先 `SELECT` 后 `INSERT`”（TOCTOU），并发针对同一 `job_id` 点赞/点踩会插入多条记录，导致 `feedback_stats()` 统计失真。
  2. `_mysql_add_review_item` 在 `review_queue(job_id)` 存在唯一键的前提下使用“先 `SELECT` 后裸 `INSERT`”，并发重入时后执行者会抛出 `IntegrityError`。
  3. SQLite 后端入队上限 `MAX_QUEUE` 统计 `status IN ('queued', 'running')`（`server.py:705`），而 MySQL 后端 `_mysql_enqueue_job_atomic`（`state_store.py:728`）仅统计 `status='queued'`，在多 worker 并发领取任务时实际系统在途负载超出 `MAX_QUEUE`。
- **后果**：并发条件下反馈率指标漂移、复核队列偶发唯一键报错、双后端过载保护阈值表现不一致。
- **修复建议**：为 `feedback` 与 `review_queue` 统一改用幂等 `INSERT ... ON DUPLICATE KEY UPDATE` / `ON CONFLICT DO UPDATE`；统一双后端的 `MAX_QUEUE` 统计口径为 `status IN ('queued', 'running')`。

#### [P2-04] `security.py` 对 `LEFT JOIN` 表将部门条件注入外层 `WHERE` 导致外连接退化为内连接，且 `redact_pii` 漏脱敏对公银行账号与带分隔符敏感号段
- **精确位置**：`security.py:11-18, 24-31`（`_PII_PATTERNS`、`redact_pii`）、`security.py:195-232`（`_apply_dept_scope`）
- **触发条件（概念性防御描述）**：
  1. 当查询包含 `LEFT JOIN payment_tb` 或 `LEFT JOIN contract_main_tb` 时，`_apply_dept_scope`（`security.py:204-230`）将被连接表的 `dept = '...'` 条件直接 `AND` 到外层 `SELECT` 的 `WHERE` 子句而非该 `JOIN` 的 `ON` 子句中，导致右表无匹配（`NULL`）的左表行被全部滤除。
  2. `_PII_PATTERNS` 仅匹配连续无空格/无短横线的 18 位身份证、11 位手机号和 16~19 位个人卡号；对于带空格/连字符分隔的号码（如 `138-xxxx-xxxx`、`6222 0210 ...`）以及 Schema v2 `party_tb.bank_account` 中常见的 12~15 位或 20 位以上企业对公银行账号完全无法识别脱敏。
- **后果**：开启 RBAC 后含外连接的统计查询静默丢行；企业对公银行账号或带格式个人敏感信息明文返回并写入日志。
- **修复建议**：`_apply_dept_scope` 区分 `FROM` 主表与 `LEFT/RIGHT/FULL JOIN` 表，对外连接被保留侧以外的受限表将 `dept` 条件拼入对应 `exp.Join` 的 `on` 条件；扩展 `redact_pii` 支持常见分隔符并对 `bank_account`、`tax_no` 等敏感列做字段级脱敏。

#### [P2-05] `graph.run_sql` 自动追加 `LIMIT 50` 并截取前 20 行展示，却将截断后的行数作为 `sql_row_count` 总行数返回
- **精确位置**：`graph.py:1370-1371, 1406-1421`（`run_sql`）、`server.py:467`（`db_row_count`）、`multi_agent.py:435-451`（`_format_db_rows`）
- **触发条件（概念性防御描述）**：当明细查询未显式带 `LIMIT` 且数据库真实命中超过 50 行（或 20 行）时，`run_sql` 自动追加 `LIMIT 50`，却将 `source` 写为 `'SQL查询 50 行'`、将 `sql_row_count` 写为 `50`，且 `answer` 仅输出前 20 行文本而不带任何截断声明；`multi_agent.py` 也将 `总行数=50` 作为真值传给复核模型。
- **后果**：用户与复核模型均无法区分“真实只有 20/50 条记录”与“被系统静默截断”，基于明细列表做二次核对或追问时易得出错误笔数结论。
- **修复建议**：多取 1 行探测截断（`LIMIT 51`），若实际超过 50 行或展示超过 20 行，在 `answer` 尾部与 `source` 中明确标注“已截断（仅展示前 20 行 / 最多提取 50 行）”，并在结构化字段中增加 `truncated: true`。

#### [P2-06] `multi_agent.py` 在独立复核提示词中硬编码“天晟免主体过滤”豁免说明产生共模盲区，且 `finance_rules.make_label_fields` 未校验标签状态自洽性
- **精确位置**：`multi_agent.py:494-504`（`_evidence_block`）、`finance_rules.py:137-155`（`make_label_fields`、`is_human_gold`）
- **触发条件（概念性防御描述）**：
  1. `multi_agent.py:495-504` 对所有 `intent=='sql'` 复核请求不论用户实际问的是哪家公司，一律向复核模型注入“`contract_tb` 全表同属天晟……未出现公司过滤不是缺失主体过滤”，导致当生成模型错误丢弃其他主体条件查了 `contract_tb` 全表时，独立复核模型受该提示词引导误判 `pass`。
  2. `finance_rules.make_label_fields` 允许同时传入 `label_status="human_confirmed"` 与默认的 `human_reviewed=False`（或 `rule_preselected` + `human_reviewed=True`），产出违反自身状态定义的矛盾元数据。
- **后果**：削弱多 Agent 独立交叉复核对“主体条件漏筛”这一典型 NL2SQL 错误的拦截能力；数据清洗脚本易因默认参数组合失误生成无效金标状态。
- **修复建议**：`multi_agent.py` 移除无条件豁免话术或改为提醒复核模型“若问题指向非天晟主体却查询了无主体列的 `contract_tb` 必须判 `flag`”；`make_label_fields` 在函数内强制校验 `label_status` 与 `human_reviewed` 的合法对应关系，矛盾时抛出 `ValueError`。

#### [P2-07] `rag_policy.py` 快照哈希未做文本归一化导致跨平台换行差异误触发评测，且 `validate_chunk` 仅靠 `\t` 检测无法拦截 CSV/竖线表格/JSONL 明细入库
- **精确位置**：`rag_policy.py:55-60, 74-90, 142-148`（`normalize_text`、`content_hash`、`validate_chunk`、`snapshot_corpus`）
- **触发条件（概念性防御描述）**：`snapshot_corpus`（第 145 行）未调用 `normalize_text` 即对原始 `text` 计算 SHA-256，Windows/Linux 换行符（`\r\n` vs `\n`）或尾随空格变化会导致整库哈希全变；同时 `validate_chunk`（第 79 行）仅拦截包含制表符 `\t` 的文本，当知识构建脚本复用 `ALLOWED_SOURCES` 内的合法来源名时，竖线分隔表格行（`col1|col2|col3`）、CSV 明细行或 JSONL 记录均不会触发拦截。
- **后果**：跨环境同步时频繁误触发全量检索回归评测；非制表符格式的原始明细行仍可绕过策略灌入向量库。
- **修复建议**：`snapshot_corpus` 改为对 `normalize_text(c.get("text", ""))` 计算哈希；`validate_chunk` 增加对连续多行竖线表格、CSV 密集数值列及 JSON 对象行格式的明细特征检测。

#### [P2-08] `server.py`、`graph.py` 与 `contract_agent.py` 多处后台清理、提问日志及模型/数据库异常被无日志静默吞没
- **精确位置**：`server.py:320-323`（`_cleanup_jobs`）、`server.py:655-656, 679-680, 692-693, 720-721`（`queue_position` / `log_query`）、`graph.py:826-827`（`_classify_intent`）、`graph.py:1132-1133`（`retrieve` 重排）、`graph.py:1231-1233, 1442-1443`（`rag_answer` / `chat_reply`，其中 `chat_reply` 故障时对任意提问均返回“你好！我是财务智能助手…”）、`contract_agent.py:39-44, 198-199, 242-243, 255-256, 292-293, 311-312`
- **触发条件（概念性防御描述）**：当 `purge_expired_jobs` 清理过期任务失败、`log_query` 写提问日志失败、`intent_llm` / `reranker` / `chat_chain` 调用报错、或 `contract_agent._q_optional` 遇到数据库连接断开/权限错误（而非单纯表不存在）时，上述 `except Exception:` 块均不输出任何日志、不计入错误指标，直接静默吞掉。其中 `_classify_intent` 吞掉异常后退回 `_rule_fallback_intent`（`graph.py:596-605`），在制度词与数据词命中数相等时还会固定偏向 `sql`。
- **后果**：`jobs` 表清理失效持续膨胀、`query_log` 审计记录无声丢失、模型/重排器故障难以在生产监控中及时暴露。
- **修复建议**：所有异常兜底分支统一调用结构化日志输出异常类型与上下文，并递增 Prometheus 降级计数器；`contract_agent._q_optional` 仅对 MySQL `1146`（表不存在）静默返回 `[]`，其余数据库异常正常记录错误日志。

---

## 三、六大重点审计维度专项索引矩阵

为便于架构师与研发团队按专项治理推进修复，以下将本次重点核查的六大维度与上述缺陷及源码行号做完整交叉映射：

| 重点核查维度 | 关联缺陷编号 | 核心涉及 `文件:行号` | 审计结论摘要 |
| :--- | :--- | :--- | :--- |
| **1. 让模型做判断的硬编码分支** | `P1-02`, `P1-03`, `P1-04`, `P1-05`, `P2-06` | `graph.py:612-625`, `665-690`, `696-805`, `851-896`, `901-960`, `1305-1310`, `1327-1347`, `1385-1396`<br>`multi_agent.py:494-504` | 前置宽泛正则（`_POLICY_SIGNAL_RE`、`_WRITE_UPDATE_RE`）在模型介入前劫持合法查数；单字 `'那/呢/还有'` 硬编码追问叠加永久累积槽位篡改跨季度查询并废掉澄清护栏；仅覆盖 3 张旧表的实体/指标硬编码误杀 v2 与公开表；0 行硬编码 `LIKE` 回退反转 `active/inactive` 状态语义。 |
| **2. 异常被吞** | `P0-06`, `P1-01`, `P1-04`, `P1-06`, `P2-08` | `graph.py:565-570`, `717-721`, `773-774`, `780-782`, `826-827`, `1091-1092`, `1132-1133`, `1231-1233`, `1442-1443`, `1489-1490`<br>`state_store.py:759-760`<br>`server.py:322-323`, `475-476`, `679-680`, `720-721`<br>`contract_agent.py:43-44`, `198-199`, `255-256`, `311-312` | 向量库初始化吞异常并置 `_VECTOR_READY=True` 致永久失联；实体/指标查库吞异常将残缺词表缓存 10 分钟；`SqliteSaver` 吞异常静默退回内存模式；`RELEASE_LOCK` 吞异常归还带锁连接致全局入队死锁；复核入队吞异常仍向用户返回 `done`。 |
| **3. SQL 注入面** | `P0-01` | `server.py:1115-1140`, `1171-1197` | `/api/query_rows` 存在 `sqlglot` AST 校验与 `_rows_sql_from` 正则切片之间的解析器差异（引号上下文翻转），且 `forced_dept` 使用 `replace("'", "''")` 手工拼接未转义反斜杠 `\`、未用参数化绑定 `%s`，最终拼接 SQL 未二次过白名单直接执行。 |
| **4. 白名单与权限隔离绕过** | `P0-01`, `P0-02`, `P0-03`, `P0-04`, `P0-05`, `P2-04`, `P2-07` | `graph.py:140-161`, `181-188`, `207-225`<br>`server.py:165-181`, `427-449`, `758-819`, `840-850`<br>`security.py:69`, `195-232`, `253-254`<br>`contract_agent.py:53-95`<br>`rag_policy.py:79-90` | `check_sql_whitelist` 将 `column_aliases` 全局并入 `allowed_idents` 致同名 `AS` 别名 100% 绕过 `SAFE_COLUMNS`，且放行 `SELECT *` 与子查询内 `UNION`；RBAC 先无隔离执行落盘 Checkpointer 致跨轮泄密、重跑触发 `LIKE` 放宽 `dept`、`/api/agent/review` 与空 `role/dept` 及合同子表完全绕过隔离；`/api/review` 与 `/api/job/{id}` 越权暴露全量问答。 |
| **5. 状态持久化竞态** | `P0-06`, `P1-01`, `P2-03` | `state_store.py:421-444`, `499-513`, `533-553`, `607-631`, `806-833`<br>`server.py:219`, `469-492`, `551`, `852-880` | 120s 租约短于 180s+ 任务耗时，租约过期重领后 `save_job` 无 `worker_id` Fencing 校验导致旧 worker 脑裂覆盖新 worker 状态并并发踩踏同一会话检查点；人工驳回 `decide_review` 不更新 `jobs.result_json`；`feedback` 与 `_mysql_add_review_item` 存在“先查后插”TOCTOU 竞态。 |
| **6. 并发问题** | `P0-06`, `P1-07`, `P2-01`, `P2-03` | `state_store.py:173-187`, `696-765`<br>`server.py:63-69`, `144-150`, `304-355`, `524-526`, `546`<br>`graph.py:700`, `757`, `1348`, `1373-1397`<br>`contract_agent.py:27-36`, `413-433` | 线程本地连接池归还仍持有 `GET_LOCK` 的连接引发集群级入队死锁；`_SQL_CACHE`、`_last_seen`、`_counters`、`_durations`、`_max_request_s`、`_last_purge_ts` 跨多线程无锁读写且 `_SQL_CACHE` 无界泄漏内存；`contract_agent` 单请求串行风暴创建 $1+7N+1$ 条短连接。 |

---

## 四、优先整改路线图建议

1. **第一阶段（立即止血，修复全部 P0）**：
   - 重写 `server.py:query_rows`，移除 `_rows_sql_from` 正则切片与 `forced_dept` 字符串拼接，全面改用 AST 构造 + `%s` 参数化查询 + 最终 SQL 二次白名单校验（**P0-01**）。
   - 将 RBAC 鉴权与 `apply_row_scope` 前置到 `graph.py` 执行 SQL 和写入 Checkpointer 之前，补齐 `contract_agent.run_review`、空 `role/dept` Fail-Closed 与主子表级联 `dept` 过滤，禁止 `_relax_eq_filters` 触碰 `dept` 列（**P0-02, P0-03**）。
   - 为 `/api/review`、`/api/job/{job_id}` 增加角色与任务归属权校验，将 `thread_id` 与认证用户身份绑定，并在 `state_store` 入口统一强制 PII 脱敏（**P0-04**）。
   - 修复 `check_sql_whitelist` 中 `column_aliases` 污染 `SAFE_COLUMNS` 的漏洞，递归拦截嵌套 `UNION`/`locks`/`into` 并改用 SQL 函数白名单（**P0-05**）。
   - 为 `state_store.save_job` 增加 `WHERE worker_id = %s` Fencing 保护并调大租约/联动取消，在 `_mysql_enqueue_job_atomic` 解锁异常时强制 `destroy()` 底层连接（**P0-06**）。
2. **第二阶段（核心质量与稳定性加固，修复 P1）**：
   - 打通 `multi_agent` 复核阻断与 `decide_review` 状态回写闭环（**P1-01**）；收敛 `graph.py` 中的前置硬编码路由、槽位累积、3 表封闭实体校验与 0 行枚举 `LIKE` 回退（**P1-02 ~ P1-05**）；修复 `_ensure_vector_store` 永久锁死、全局无锁有界缓存、RRF `text[:40]` 碰撞及 `finance_rules` 日期数值严格校验（**P1-06 ~ P1-09**）。
3. **第三阶段（纵深防御与可观测性完善，修复 P2）**：
   - 治理 `contract_agent` 连接复用与变更口径、幂等化 `feedback`/`review_queue` 写入、修正 RBAC `LEFT JOIN` `ON` 条件注入、完善 `LIMIT` 截断提示及全链路异常结构化日志与监控指标（**P2-01 ~ P2-08**）。
