# 单元测试补充报告（2026-12-24）

## 1. 概述与约束核查

- **目标仓库**：`C:\Users\123\.gemini\antigravity\scratch\chatbi-traceable-finance-qa`
- **测试解释器**：`t5_clean\venv\Scripts\python.exe`（Python 3.13.3 / pytest 9.2.0）
- **改动合规性**：未读取 `.env`，未修改任何业务代码或评测集（`graph.py`、`server.py`、`security.py`、`approval_rules.py`、`state_store.py`、`settings.py`、`eval_set.py` 均保持原样），仅新增 4 个独立单元测试文件与本报告。

## 2. 新增测试文件清单与用例统计

| 模块块 | 新增文件路径 | 新增用例数（含参数化展开） | 运行结果 |
| --- | --- | ---: | --- |
| 块 1：路由分支 | `tests/test_t2_routing_branches.py` | 94 | 94 passed (100%) |
| 块 2：护栏 / 白名单 | `tests/test_t2_security_guardrails.py` | 58 | 58 passed (100%) |
| 块 3：审批规则 | `tests/test_t2_approval_rules.py` | 35 | 35 passed (100%) |
| 块 4：状态持久化与并发 | `tests/test_t2_state_store_concurrency.py` | 7 | 7 passed (100%) |
| **合计** | **4 个新增测试文件** | **194** | **194 passed (100%)** |

## 3. 全量 pytest 运行结果

| 阶段 | 结果明细 | 通过率（不含显式 skipped） | 耗时 |
| --- | --- | ---: | ---: |
| 补充前（基线） | 493 passed, 5 skipped, 0 failed | 100% (493 / 493) | 49.59s |
| 补充后（全量） | **687 passed, 5 skipped, 0 failed** | **100% (687 / 687)** | 42.39s |

> 说明：5 个 `skipped` 为仓库原有依赖显式外部环境标记（如 `CHATBI_TEST_MYSQL=1`）的集成用例，全部执行用例 0 failed。

## 4. 覆盖分支清单

### 块 1：路由分支（`tests/test_t2_routing_branches.py`）
- `graph._is_obvious_chat`：短问候/身份询问（含中英文标点与大小写裁剪）返回 `True`；长度 > 12、非问候词、空串返回 `False`。
- `graph._is_write_request`：写操作动词（改/删/清空/插入/新增/设为）及 `把/将/帮我/请 + 更新/修改` 均返回 `True`；含制度问法词且无指派动词返回 `False`；同时含制度词与 `请/把 + 写动词` 仍返回 `True`。
- `graph._is_metadata_question`：表结构/字段/列/主键/外键问法返回 `True`；普通查询及空值返回 `False`。
- `graph._is_process_question`：命中流程词 + 询问词且不含数据信号词返回 `True`；缺少询问词、含数据信号词（金额/税率/多少等）、空值均返回 `False`。
- `graph._is_attr_lookup`：字段中文名 + 属性询问词且不含排除词返回 `True`；含制度/格式/规范/口径/要求等排除词、缺少询问词、空值返回 `False`。
- `graph._rule_route`：元数据问法 → `'rag'`；制度信号 → `'rag'`；`strong_tables` / `field_hits` / `event_tables` 任一命中且满足数据问法形状 → `'sql'`；仅有数据证据无问法形状或无数据证据 → `None`。
- `graph.classify`（离线 monkeypatch LLM/DB）：覆盖审批规则 (`'rule'`)、写操作拦截 (`'blocked'`)、敏感数据库查询拦截 (`'blocked'`)、元数据 (`'rag'`)、流程问法 (`'rag'`)、属性查询 (`'sql'` 含 `entity_missing`)、`_rule_route` 直出 `'sql'`（含 `metric_missing`）与 `'rag'`、LLM 兜底 (`'chat'`/`'sql'`)、省略式追问继承槽位并从 `'rag'` 覆写为 `'sql'`、追问含制度词或上轮非 `'sql'` 时保持 `'rag'`。
- `graph._needs_clarify`：含任一关键槽位（`quarter`/`report_month`/`company`/`contract_type`/`contract_no`）、时间词、实体词、或「表名 + 聚合词」返回 `False`；泛问/仅表名无聚合/仅聚合无表名返回 `True`。
- `graph.clarify_node`：覆盖 `entity_missing`、`metric_missing`、以及通用泛问反问 3 条分支与历史记录写入。
- `graph.route_after_classify`：覆盖审批优先 (`'rule'`)、`blocked` (`'fail'`)、`sql` + `entity_missing`/`metric_missing`/`_needs_clarify` (`'clarify'`)、信息完整 `'sql'`、以及 `'rag'`/`'chat'` 透传。
- `graph.route_validate`：覆盖 `validation == 'ok'` (`'ok'`)、失败且 `retry_count < 3` / 缺失 (`'retry'`)、失败且 `retry_count >= 3` (`'fail'`)。

### 块 2：护栏 / 白名单（`tests/test_t2_security_guardrails.py`）
- `graph.find_block_keyword`：遍历 `SQL_BLOCK_KEYWORDS` 全量关键字大小写检测；验证词边界不误伤 `OFFSET`/`created_at`/`updated_at`/`is_deleted`/`source_dataset`/`settings_ok` 等合法标识符；空串/`None` 返回 `''`。
- `graph.check_sql_whitelist`：合法查询（聚合、CTE、显式 `AS` JOIN、公开 ADS 表、schema v2 表、字面量内含注释符/系统库名）放行；拒绝空 SQL、三种注释符（`--`/`#`/`/* */`）、四大系统库（`mysql`/`information_schema`/`performance_schema`/`sys`）、跨库表与跨库列、语法解析失败、多语句、`UNION`、非 `SELECT`、加锁查询 (`FOR UPDATE`)、`SELECT INTO`、会话变量 (`@@version`)、危险函数 (`SLEEP`/`DATABASE`/`MD5`)、隐式表/列别名、幻觉表/列、未知限定符。
- `graph.validate_sql`（离线 mock `_db_cursor`）：覆盖空 SQL、非 SELECT、危险关键字、白名单拦截、聚合语义校验、选表超出检索层候选范围、季度过滤校验、自动追加 `LIMIT 50` 与 `max_execution_time=5000`、已有 `LIMIT` 不重复追加、以及 DB 执行异常兜底。
- `security.redact_pii` / `filter_output` / `sanitize_output`：覆盖身份证（含末位 X）、手机号、16/19 位银行卡脱敏，保留正常合同号/金额/日期；覆盖全部 `_SENSITIVE_TERMS` 打码；组合 `sanitize_output` 同时生效。
- `security.can_access_table` / `referenced_tables`：覆盖 `admin`/`finance`/`auditor` 三角色表权限矩阵（含大小写空白处理、`auditor` 拒访 `fin_report_tb`、未知角色/表拒绝）；覆盖 CTE 跳过与多表去重提取、非只读/多语句/空 SQL 抛 `PermissionError`。
- `security.apply_row_scope`：覆盖空 SQL 合法角色放行与未知角色拒绝、无权表/系统库/跨库表拒绝、隐式逗号 JOIN 多 `dept` 表全注入、以及混合有/无 `dept` 列 JOIN 仅对 `dept` 表注入且 AST 合法。

### 块 3：审批规则（`tests/test_t2_approval_rules.py`）
- `approval_rules._parse_amount`：覆盖整数/小数「万/万元」、带空格、「元/块」、无金额返回 `None`、以及同时出现万和元时的优先匹配。
- `approval_rules._fmt_limit` & `_above_limit`：覆盖整数/小数万元格式化，以及 `>`、`==` 且 `over=True/False`、`<` 且 `over=True/False` 全部边界。
- `approval_rules.parse_approval_question`：覆盖 7 个审批触发词、非审批/信息不足返回 `None`、经营性/投资性/融资性/还本付息/差旅费报销单/费用报销单、`over` 标记与 `单位A` 槽位抽取。
- `approval_rules.resolve_approval`：
  - 经营性支出：默认 50 万分档（无金额 / `<50万` / `=50万` 不带超过 / `=50万` 带超过 / `>50万`）与 `单位A` 40 万分档（无金额 / `=40万` / `=40万` 带超过 / `45万`）。
  - 投资性支出与融资性普通支出（审批至董事长），以及融资性还本付息（审批至总经理，不含董事长）。
  - 差旅费报销单、费用报销单、以及缺失 `doc_type` 兜底为「报销单据」的无金额 / `≤50万` / `=50万` 带超过 / `>50万` 全分支。

### 块 4：状态持久化与并发（`tests/test_t2_state_store_concurrency.py`）
- **建表与迁移**：`init_db` 幂等建表 + `ensure_job_columns` 对旧 `jobs` 表自动补齐租约与元数据列。
- **jobs 生命周期**：`save_job` / `get_job`（含 JSON 序列化与元数据 `COALESCE` 保留）、`queue_size` / `queue_position`（含同 `created` 按 `job_id` tie-break）、`session_active_job` / `session_has_active_job`、`claim_next_job`、`heartbeat_job`（持有者/非持有者/已完成任务）、`reclaim_expired_jobs`、`mark_interrupted`、`purge_expired_jobs`（`ttl <= 0` 与按 `finished` 清理）、以及 SQLite 后端调用 `enqueue_job_atomic` 抛 `RuntimeError`。
- **audit / feedback / query_log**：`save_audit`（含超长截断）与 `count_audit`；`add_feedback` 新增/同 `job_id` 覆写/空 `job_id` 独立写入与 `feedback_stats`；`log_query`（UA 截断 300 字符）与 `finish_query`（含 `None`/`0` 静默返回）。
- **review_queue & review_events**：`add_review_item` 幂等入队与白名单 `meta` 过滤、`get_review_item`、`list_review_items`（全量与按状态过滤）、`decide_review_item`（`approved`/`rejected`/重复审批返回 `None`/不存在返回 `None`/非法决策抛 `ValueError`）、`list_review_events` 与 `review_stats`。
- **多线程并发压测**：
  - 8 线程并发抢领 40 个 queued 任务：无死锁、无重复领取、无丢失。
  - 8 线程并发混合读写 `jobs`/`audit`/`feedback`/`query_log`（120 组操作）：无锁报错、计数精确一致。
  - 10 线程并发对同一 `job_id` 幂等入队 + 10 线程并发审批同一 `pending` 记录：仅入队 1 条、恰好 1 个线程审批成功、审计事件严格为 2 条。
