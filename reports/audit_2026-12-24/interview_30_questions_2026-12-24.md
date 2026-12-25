# CHATBI 可追溯财务问答系统 — AI 应用开发岗 30 道深度面试追问

> **目标仓库**：`chatbi-traceable-finance-qa`  
> **出题日期**：2026-12-24  
> **出题原则**：全部基于仓库真实源码（`graph.py`、`multi_agent.py`、`contract_agent.py`、`server.py`）与实测评测报告（`eval_reports/`、`docs/`），拒绝泛泛八股文；每题附精确代码/报告出处（`文件:行号`）与面试官考察关键点（严格 ≤ 3 条）。

## 题目分布概览

| 类别 | 题号范围 | 题数 | 核心考察方向 |
|---|---|---:|---|
| 一、架构 | Q1 – Q8 | 8 | 多 Agent 闭环有效性、RBAC 架构位置、DB 重复执行与连接模型、检索与存储取舍 |
| 二、路由与护栏 | Q9 – Q16 | 8 | Prompt 证据污染、SQL 放宽/归一化副作用、缓存隔离、数字落地与 AST 校验边界 |
| 三、评测与数据 | Q17 – Q23 | 7 | 口径一致性、评测集分布偏差、小样本方差、离线规模与在线压测失真、规则过拟合 |
| 四、成本与部署 | Q24 – Q30 | 7 | Token/延迟账本、并发限流绕过、入队锁竞争、多副本状态分裂、内网合规与外部模型矛盾 |
| **合计** | **Q1 – Q30** | **30** | — |

---

## 一、架构（8 题）

### Q1. 多 Agent 所谓的“多轮复审”其实是 `re_review_only`（不重查、不改答），第 2 轮到底有什么用？
**追问**：`multi_agent.py` 的 `evaluate_result` 设计了最多 2 轮复审，但明确写死 `review_mode="re_review_only"`、`rerun=False`——第 1 轮发现分歧或错误后，第 2 轮不重新检索、不重写 SQL、也不修改原回答，只是把同一份回答加上上一轮 `feedback` 再喂给同一批模型重审一遍。底稿一字未改，重审除了把延迟和 Token 翻倍，工程价值是什么？会不会反而诱导模型“迎合上一轮反馈”而反转结论？

- **面试官想听的关键点**：
  1. 承认当前多轮仅用于“复核纠偏/排除单次推理抖动”，无法修复原回答本身的错误，属于半闭环。
  2. 能分析“把上一轮错误 feedback 注入下一轮 prompt”可能引发的锚定效应或迎合反转风险。
  3. 给出真正闭环的改造方案：区分可自愈错误（如 SQL 漏条件触发带反馈重生成）与不可自愈错误（直接短路转人工，避免无意义空转）。
- **精确出处**：`multi_agent.py:676-799`、`multi_agent.py:846-850`

### Q2. Planner 和 Reviewers 并发执行，那 Planner 的产出到底驱动了谁？
**追问**：为了压低单轮延迟，`multi_agent.py` 把 `build_plan`（Planner）和 `run_reviewers`（8B+4B 并发复核）放进线程池同时跑。这意味着 `run_reviewers` 根本拿不到 Planner 产出的 `steps` 和 `required_checks`。那 Planner 存在的真实意义是什么？它是不是退化成了一段只喂给 Supervisor 的“装饰性 JSON”？

- **面试官想听的关键点**：
  1. 坦诚并发优化是以牺牲“Plan 指导 Executor”为代价的，当前 Planner 仅作为 Supervisor 的上下文参考。
  2. 能说明财务场景下固定链路（SQL/RAG/Rule/Agent）用确定性模板 `default_plan` 即可覆盖，强行调一次外部 LLM 做规划的 ROI 偏低。
  3. 给出取舍方案：要么砍掉在线 LLM Planner 省一次公网 RTT 和 Token，要么让 Planner 真正动态决定需要启用哪些工具/校验器。
- **精确出处**：`multi_agent.py:748-757`、`multi_agent.py:595-611`、`multi_agent.py:648-654`

### Q3. `deterministic_checks` 把几乎所有财务问答都标成 `requires_human=True`，审核台不会爆仓吗？
**追问**：看 `multi_agent.py` 的 `deterministic_checks`：只要 `intent` 是 `sql`/`rule`/`agent`，或者 `rag` 回答里带任何数字，`high_risk` 就强制为 `True`，进而 `requires_human` 永远为 `True`。也就是说，哪怕 Planner、8B、4B、Supervisor 全部一致 `pass`，财务查询依然 100% 进人工确认队列。那你花这么大代价跑多 Agent 监督，连“低风险自动放行、减少人工量”都做不到，上线后人工审核台怎么承接？

- **面试官想听的关键点**：
  1. 意识到当前策略把“高风险兜底”做成了“全量进队列”，多 Agent 失去了分流降噪的业务价值。
  2. 能按风险分级重构闸门：例如只读查询且确定性检查 + 双模型一致 pass 时自动放行，仅对金额超阈值、跨表/模糊回退、模型分歧或规则命中高风险的条目入队。
  3. 说明审核台应具备去重、优先级排序与 SLA 超时策略，而不是把每次查数都变成待审批工单。
- **精确出处**：`multi_agent.py:477-489`、`multi_agent.py:787-791`、`server.py:455-462`

### Q4. RBAC 放在 `app_graph.invoke` 之后重跑 SQL，不会导致“先越权查全库 + 记忆泄漏”吗？
**追问**：`server.py` 的 `_with_row_scope` 是在 `app_graph.invoke` 完整跑完之后，才对 SQL 做 RBAC 部门条件改写并重跑 `graph_run_sql`。这意味着：第一，未加部门过滤的全库 SQL 已经在 `validate_sql` 和 `run_sql` 里执行过并写入了全局 `_SQL_CACHE`；第二，未收窄的全公司汇总数字已经通过 `_turn_record` 落进了 LangGraph checkpointer 的 `history`。下一轮追问时，模型岂不是能直接从对话历史里把越权数字吐出来？

- **面试官想听的关键点**：
  1. 确认这是一个真实的数据隔离漏洞：后置补丁无法撤回已写入 `checkpointer`（`history`）和 `_SQL_CACHE` 的越权中间结果。
  2. 正确架构应将 `role`/`dept` 透传进 `FinanceState`（或 `RunnableConfig`），在 `validate_sql` 执行前就完成 AST 权限改写与越权拒绝。
  3. 强调生产环境还需叠加数据库层只读账号/视图隔离（Defense in Depth），不能只靠应用层后置重写。
- **精确出处**：`server.py:165-184`、`server.py:433-436`、`graph.py:880-883`、`graph.py:1379-1416`

### Q5. 同一条 SQL 在 `validate_sql` 执行一遍、`run_sql` 再执行一遍，为什么不复用结果或改用 `EXPLAIN`？
**追问**：`graph.py` 的 `validate_sql` 为了验证语法与可执行性，直接执行了 `cur.execute(sql)` 和 `cur.fetchall()`，然后把查出来的结果直接丢弃、也不写 `_SQL_CACHE`；紧接着 `run_sql` 又原样执行了一遍；如果开了 RBAC，`_with_row_scope` 还会再执行第三遍。如果遇到一条耗时 4 秒的多表聚合 SQL，这不直接把数据库压力和 P95 延迟翻倍吗？

- **面试官想听的关键点**：
  1. 认可这是明显的重复 I/O 浪费，在大数据量或并发场景下会放大 DB 慢查询雪崩风险。
  2. 给出改造思路：校验阶段用 `EXPLAIN`（或 `LIMIT 1`）做语义与计划验证，或直接把 `validate_sql` 的执行结果暂存进 `FinanceState` 传递给 `run_sql` 消费。
  3. 同时指出 `validate_sql` 中 `fetchall()` 对无聚合大结果集有内存风险，必须确保 `LIMIT` 注入在 `EXPLAIN`/执行前可靠生效（注意 `if 'limit' not in low` 在子查询含 `LIMIT` 时会失效）。
- **精确出处**：`graph.py:1346-1354`、`graph.py:1395-1416`、`server.py:176-180`

### Q6. `contract_agent.py` 全表 `SELECT *` 拉内存 + 每查一表新建连接，切到万级合同库怎么活？
**追问**：`contract_agent.py` 的 `resolve_targets` 直接执行 `SELECT * FROM contract_main_tb` 把整张表拉进 Python 内存做子串循环匹配；而且 `_q()` 每次调用都新建并关闭一次 `pymysql.connect`，没有复用 `graph.py` 的线程本地连接。查一份合同的 `get_contract_facts` 就要连续建 7 次短连接。README 里提到压测规模表有 2.5 万份合同，这套代码切过去不会直接 OOM 和打爆 MySQL 连接数吗？

- **面试官想听的关键点**：
  1. 指出 `resolve_targets` 应改为数据库侧索引查询（精确匹配 `contract_no`、前缀/全文索引匹配 `project_name`/`contract_name` + `LIMIT`），严禁全表扫入内存。
  2. 指出 `_q()` 应统一接入连接池（如 `DBUtils`/`SQLAlchemy QueuePool` 或复用线程本地连接），且同项目多合同应改用 `WHERE contract_no IN (...)` 批量拉取消除 N+1 查询。
  3. 说明演示库 8 条记录掩盖了算法复杂度与连接开销问题，上线前必须用规模数据做 Profile。
- **精确出处**：`contract_agent.py:27-36`、`contract_agent.py:51-68`、`contract_agent.py:71-94`、`README.md:208-211`

### Q7. RRF 融合用 `text[:40]` 去重，且 118 段语料上 Qdrant 比 FAISS 慢 4 倍，技术选型怎么自圆其说？
**追问**：两个架构细节：第一，`graph.py` 的 `_hybrid_search` 用 `text[:40]` 作为 RRF 融合的去重 key，如果两段制度文档共用相同的章节标题前缀（前 40 字一致），会被直接合并吞掉第二段；第二，全库只有 118 段语料，`qdrant_faiss_compare_20261222.json` 实测显示 FAISS 平均 0.268ms、Qdrant 反而要 1.072ms 且 Top-K 100% 相同。为什么还要在主链路引入 Qdrant？

- **面试官想听的关键点**：
  1. 承认 `text[:40]` 去重是脆弱的偷懒写法，应改为稳定文档块 ID（如 `chunk_id` 或全文 `sha256`）作为融合主键。
  2. 理性解释 Qdrant 的选型边界：当前 118 块下 Qdrant 在延迟上没有优势，引入它是为了抽象持久化、元数据过滤（如按部门/生效日期过滤）与增量更新能力，避免未来知识库膨胀到万级块时重写底层。
  3. 明确区分“架构演进预留”与“当前性能收益”，不把慢 4 倍的实测数据包装成性能优化。
- **精确出处**：`graph.py:1166-1174`、`eval_reports/schema_v2/qdrant_faiss_compare_20261222.json:6-15`、`README.md:217-220`

### Q8. 合同审查 Agent 把所有合同硬编码成“经营性支出”且完全跳过 RBAC，业务口径与权限双失守怎么办？
**追问**：`contract_agent.py` 在 `approval_chain_for_amount` 和 `check_rules` 里把所有合同统一硬编码成 `expense_type='经营性'`、按 50 万 `OPERATING_LIMIT` 算审批链和跨阈值告警，并用 `contract_amt + change_sum` 算变更后金额；同时 `server.py` 执行 `kind='agent'` 时完全没有走 RBAC 部门校验。如果审查投资/融资类合同、存在覆盖式或负向变更、或由受限部门员工发起审查，是不是既算错规则又越权泄密？

- **面试官想听的关键点**：
  1. 承认审批类型与单位阈值硬编码的局限：应从合同主表/业务分类字段动态映射 `expense_type` 与 `unit`，变更后金额应优先取最新一条变更的 `new_amount` 并校验 `changed` 状态。
  2. 指出 `contract_agent.py` 是独立于 `graph.py` 的旁路，RBAC 开启时必须同样在 `resolve_targets` 和 `get_contract_facts` 注入 `role`/`dept` 行级过滤，不能成为权限绕过口。
  3. 说明“确定性规则引擎”只有在前置输入维度完备时才可靠，否则会把错误前提包装成确定性结论。
- **精确出处**：`contract_agent.py:161-168`、`contract_agent.py:182-203`、`server.py:415-431`

---

## 二、路由与护栏（8 题）

### Q9. SQL 路复核把 RAG 的 `证据数量：0` 喂给模型，实测已引发 8B 两轮误报，为什么不按 intent 拆 Prompt？
**追问**：看 `t16_fault_4b_down.json` 实测证据：SQL 路明明已经把 `db_rows`（`SUM(tax_amount)=2402.49`）传给了 `vllm/chatbi-qwen3-8b-awq`，而且你们在 Prompt 里反复叮嘱“不要因证据数量为 0 误报”。结果 8B 模型在 Round 1 和 Round 2 依然因为 `REVIEW_PROMPT` 里写着 `证据数量：0`（实际是 RAG 的 `sources_count`）而直接判 `flag`，理由就是“证据数量为 0，无法确认数字与数据库一致”。这种明显的 Prompt 字段污染，为什么不按 `intent` 拆分独立的复核模板？

- **面试官想听的关键点**：
  1. 认识到小参数模型（4B/8B）对“字段矛盾 + 反向否定指令（不要因为 X 误报）”极其敏感，负面提示词反而会强化模型对 `证据数量：0` 的注意力。
  2. 给出结构化根治方案：按 `intent` 拆分为 `SQL_REVIEW_PROMPT`（只展示 `sql` + `db_rows` + `db_row_count`）和 `RAG_REVIEW_PROMPT`（只展示 `sources` + `sources_count`），彻底移除无关字段。
  3. 补充：SQL 答案与单值 `db_rows` 的数值一致性检查完全可以用确定性代码完成，不必交给 8B 模型“肉眼核对”。
- **精确出处**：`multi_agent.py:553-569`、`multi_agent.py:604-612`、`eval_reports/deploy_acceptance/cloud_vllm_ops_20261223/t16_fault_4b_down.json:103-112`

### Q10. `run_sql` 查 0 行时无差别把所有 `= 'xxx'` 改成 `LIKE '%xxx%'` 且绕过校验，不怕串出脏数据吗？
**追问**：`graph.py` 的 `_relax_eq_filters` 用一句正则把 SQL 里所有字符串等值过滤全部改成 `LIKE '%...%'`，并在 `run_sql` 里直接执行、不再过 `validate_sql`。它完全不区分列语义——如果 `contract_no='HT-2026-001'`、`source_month='2026Q2'` 或 `status='confirmed'` 碰巧没查到，放宽成 `LIKE '%HT-2026-001%'` 岂不是会把 `HT-2026-0010` 甚至其他不相关记录算进财务汇总？

- **面试官想听的关键点**：
  1. 承认全局正则替换过于粗暴，编号/枚举/日期/状态列绝对禁止做模糊放宽，否则会破坏财务口径严谨性。
  2. 正确做法是基于 `sqlglot` AST 只对白名单内的名称类列（如 `project_name`、`contract_name`、`party_name`、`item`）做定向放宽，并对生成的备选 SQL 重新过白名单与 RBAC 校验。
  3. 模糊回退命中时，应在答案与可追溯卡片中明确高亮“实际匹配的实体值”，而不是只给一个抽象的 `(模糊回退)` 标签。
- **精确出处**：`graph.py:1360-1363`、`graph.py:1405-1416`

### Q11. `_normalize_quarter_sql` 用正则把所有 `source_month` 覆写成单个季度，跨季度对比问法岂不是直接算错？
**追问**：`graph.py` 的 `_normalize_quarter_sql` 为了防止模型把 `2026Q2` 写成 `2026-04`，直接用正则把 SQL 里所有 `source_month = '...'` 和 `source_month IN (...)` 全替换成 `slots['quarter']`。如果用户问“对比 2026 年一季度和二季度服务类合同税额”，`_extract_slots` 只抽到第一个季度 `2026Q1`，正则会把 SQL 里两个季度条件全部篡改成 `2026Q1`，产出一条语法完全合法但结果彻底错误的“静默错数”！

- **面试官想听的关键点**：
  1. 识别出该正则覆写隐含了“单问题最多只涉及一个季度”的脆弱假设，遇到同比/环比/多季度对比必炸。
  2. 改进方向：槽位抽取改为列表（识别出多个季度时不做单值覆写），正则仅针对明显非法格式（如 `YYYY-MM`）做定向归一化，或交给 `validate_sql` 报错触发反思重试。
  3. 说明“确定性后处理补丁”一旦改写语义条件，比模型报错更危险，因为它会消灭失败信号。
- **精确出处**：`graph.py:820-835`、`graph.py:869-879`、`graph.py:1312`

### Q12. `_SQL_CACHE` 只拿 SQL 字符串当 key，既没隔离 RBAC 也没容量上限，生产怎么防越权和 OOM？
**追问**：`graph.py` 的 `_SQL_CACHE` 是一个永不淘汰大小的全局字典，key 只有 `sql` 字符串（TTL 300s），没有把 `(role, dept)` 纳入缓存键，也没有 LRU 上限；在 `云上vLLM运维测试矩阵与实测结果.md` 中 T11「缓存 × RBAC」甚至直接写了“不适用”。如果开启 RBAC 且高并发查询大量不同参数的 SQL，会不会同时触发跨部门缓存串数与进程内存持续上涨？

- **面试官想听的关键点**：
  1. 确认 `_SQL_CACHE` 必须使用 `(role, dept, normalized_sql)` 复合键（且在 RBAC 改写后再缓存），并换成有界 LRU（如 `cachetools.TTLCache(maxsize=...)`）或外置 Redis。
  2. 指出只读缓存还存在数据更新一致性问题：离线灌数或台账更新后，300s TTL 内仍会返回旧数，需要配合数据批次版本号（`DATA_BATCH`）做缓存失效。
  3. 强调任何涉及安全隔离的测试项（如 T11）在上线前都不能“跳过/不适用”，必须有自动化回归覆盖。
- **精确出处**：`graph.py:1379-1418`、`docs/云上vLLM运维测试矩阵与实测结果.md:40`

### Q13. RAG 数字落地校验把 `1. 2. 3.` 列表序号当未落地数字误杀，遇到单位换算又怎么处理？
**追问**：`graph.py` 的 `_ungrounded_numbers` 只清除了行首列表编号 `(?m)^\s*\d+\s*[.、)]\s*`，但看 `faithfulness_report.txt` 里大量带编号的答案依然报 `未落地数字=['1', '2', '3']`（Markdown 缩进或换行格式变化即失效）。另一方面，如果制度原文写“50 万元”，模型答“500000 元”或“500,000”，纯字面数字比对就会判幻觉并强行降级成原文摘录。这套数字校验的误杀率与漏杀率你怎么权衡？

- **面试官想听的关键点**：
  1. 指出正则剥离编号不够健壮：应结合 Markdown 结构解析（如列表项、标题编号、引用 `[1]`）剥离结构性数字，避免把排版序号当业务数字。
  2. 说明财务数字比对需要做量纲归一化（如 `50万` ↔ `500000`、`0.1%` ↔ `0.001`），但严禁自动放行模型自行做的加减乘除推算。
  3. 明确数字校验只能防“凭空编数字”，防不住“把 A 条款的真实数字张冠李戴到 B 条款”（如把西藏伙食补助套到北京），后者必须靠实体-数值绑定校验或语义忠实度评估兜底。
- **精确出处**：`graph.py:1196-1237`、`graph.py:1256-1262`、`eval_reports/faithfulness/20261223_rag12/faithfulness_report.txt:36-41`

### Q14. RAG 加了数字落地校验，为什么 `contract_agent.py` 的 `_llm_comment` 却只靠 Prompt 裸奔？
**追问**：你们整个项目的核心卖点是“不让模型编数字”，给 RAG 路加了确定性数字落地校验。但在 `contract_agent.py` 的 `_llm_comment` 里，仅在 System Prompt 里写了一句“禁止出现事实之外的新数字”，拿到模型输出后没有任何代码校验就直接拼进了最终审查报告的第五节。开启 `CHATBI_AGENT_LLM=1` 后，小模型在总结评语时把 200 万写成 20 万或顺手算错比例，护栏在哪？

- **面试官想听的关键点**：
  1. 承认这是安全护栏的不一致（RAG 有确定性落地校验，Agent 评语却缺位），Prompt 约束在 8B 小模型上不可靠。
  2. 给出直接修法：复用 `graph._ungrounded_numbers(out, facts)` 对 `_llm_comment` 做强制校验，一旦出现事实之外的新数字直接丢弃评语、回退纯确定性报告。
  3. 进一步延伸：审查报告的 AI 评语甚至可以采用结构化槽位模板或仅允许定性总结、严禁在评语段输出任何阿拉伯数字。
- **精确出处**：`contract_agent.py:272-298`、`contract_agent.py:490-496`、`graph.py:1256-1262`

### Q15. 路由层叠了 6 层正则规则且重复调 `parse_approval_question`，实体词表还缓存 10 分钟，边界冲突怎么治？
**追问**：看 `graph.py` 的 `classify` 和 `route_after_classify`：短短几十行里叠了审批规则、写操作拦截、敏感库拦截、元数据问法、流程问法、单字段属性查询、信号路由、LLM 分类、追问兜底共 9 个分支，而且 `parse_approval_question` 在两个函数里被重复调用了两次；同时 `_ENTITY_CACHE` 缓存 600 秒，意味着业务库刚录完新合同 10 分钟内用户查询都会被 `clarify` 误拒“没有这个项目”。这么多硬编码正则叠在一起，怎么避免“修一个规则、误伤三个场景”？

- **面试官想听的关键点**：
  1. 承认硬编码正则堆叠存在优先级耦合与维护熵增问题（例如“流程/制度”与“数据属性”重叠问法容易误路由），且重复调用审批解析属于冗余逻辑。
  2. 对 `_ENTITY_CACHE` 600s 延迟给出解法：改为基于数据更新事件/版本号刷新，或对疑似未知实体做一次轻量 DB 精确/前缀存在性复查后再拒答，避免误杀新入库数据。
  3. 提出路由治理方案：将确定性前置路由收敛为高置信安全闸门（写操作/系统库/审批规则），业务路由用离线评测集驱动的轻量分类器或语义路由替代不断膨胀的正则表。
- **精确出处**：`graph.py:725-755`、`graph.py:885-922`、`graph.py:961-971`

### Q16. 都引入 `sqlglot` AST 了，为什么列白名单还是所有表拍平的大集合 `SAFE_COLUMNS`？
**追问**：`graph.py` 的 `check_sql_whitelist` 把 20 张表的所有列名全部混在一个扁平集合 `SAFE_COLUMNS` 里校验。如果模型写出 `SELECT tax_rate FROM payment_tb`（`tax_rate` 只属于 `contract_tb`，不属于 `payment_tb`），你的 AST 护栏会直接返回 `'ok'`，只能等到真正打到 MySQL 报 `Unknown column` 再耗一次 LLM 反思重试。既然已经解析了 AST，为什么不做表级 `table -> columns` 映射校验？

- **面试官想听的关键点**：
  1. 承认扁平白名单只能防“凭空臆造不存在的列”，防不住“跨表张冠李戴列”，白白浪费了 `sqlglot` AST 的结构化解析能力。
  2. 给出实现思路：从 `schema_index` 构建 `TABLE_COLUMNS: dict[str, set[str]]`，在 AST 遍历时把每个 `TableAlias`/真实表名映射到对应列集合，精确校验 `qualifier.column`（单表查询直接校验主表列集）。
  3. 顺带指出 `check_sql_whitelist` 还能在 AST 阶段校验聚合语义与 `LIMIT` 强制注入，比外层的字符串正则 `if 'limit' not in low` 可靠得多。
- **精确出处**：`graph.py:33-83`、`graph.py:194-224`、`graph.py:1347`

---

## 三、评测与数据（7 题）

### Q17. README 写忠实度 0.8824，仓库里 12 题实测报告样本级忠实率却只有 33.3%，为什么口径打架？
**追问**：`README.md` 量化评估表里展示的 faithfulness 是“2 条真实 RAG 输出、17 claims，支持率 0.8824”；但打开 12 月 23 日最新的 `eval_reports/faithfulness/20261223_rag12/faithfulness_report.txt`（12 题 RAG 集），claim 支持率掉到了 **0.7143（50/70）**，**样本级忠实率更是只有 0.3333（4/12）**，其中“合同变更了钱怎么算”直接被独立 judge 判为 `unfaithful`（模型编造了主表字段与联动公式）。为什么 README 保留了 2 条冒烟的高分，而没有更新 12 题的真实短板？

- **面试官想听的关键点**：
  1. 诚实承认文档未同步最新评测结果，2 条样本不具备统计代表性，对外口径必须以全量/分层评测为准（如实暴露 0.7143 和 4/12 的短板）。
  2. 深入分析 12 题低分根因：一方面存在真幻觉（如 rag12-08 跨字段脑补公式、rag12-11 脑补制度未提的审核要求），另一方面 judge 对“参考语料”元表述和同义概括判了过多 `uncertain`。
  3. 给出改进方案：收紧 RAG 生成 Prompt 禁止跨段推断、对未覆盖问题强化拒答阈值，同时校准 judge rubric 区分“事实编造”与“合理转述”。
- **精确出处**：`README.md:341`、`eval_reports/faithfulness/20261223_rag12/faithfulness_report.txt:80-140`

### Q18. 51 题公开评测集 96.1% 的成绩里 67% 是简单 lookup，aggregate 只有 60%，算不算分数虚高？
**追问**：`independent_answer_eval_v1.md` 公布 `qwen3:4b` 独立作答正确率 49/51 = 96.1%，但拆开明细：34 题（66.7%）是最简单的单条 `lookup`，真正考验财务汇总的 `aggregate` 只有 5 题且只对了 **3/5（60.0%）**，`zero_negative_obligation` 陷阱也只有 5/7（71.4%）；2 道错题都是模型输出长篇英文分析导致 `candidate_unparseable_decimal`。用这种题型严重倾斜的集子报 96.1%，能证明模型具备财务聚合能力吗？

- **面试官想听的关键点**：
  1. 承认总分被简单 `lookup` 稀释，高价值财务场景应重点看分层指标（尤其是 `aggregate`、负值/零值冲销、多期对比），不能只报加权总分。
  2. 剖析失败模式：`candidate_unparseable_decimal` 暴露出 4B 模型在复杂汇总题上容易丢失输出格式约束，且由 LLM 直接对多行 JSON 做心算聚合本身就违背了“计算交给 SQL/Python”的架构原则。
  3. 提出评测集重构方向：扩充 `aggregate`/`compare`/跨币种/红字冲销题比例，并强制结构化输出（JSON Schema / Tool Call）而非正则抠数字。
- **精确出处**：`eval_reports/public/independent_answer_eval_v1.md:45-95`

### Q19. 留出集只有 24 题且三轮存在 ±2 题随机抖动，你怎么判断一次优化到底是真提升还是噪声？
**追问**：`docs/78-CHATBI-118条分层评估实测成绩单.md` 里很诚实地写了：开发集 96.7%、留出集 91.7%（22/24），存在 5 个点过拟合，而且三轮留出集虽然都恰好是 22/24，但每轮错的题竟然都不一样（±2 题方差）。在 24 题的留出集上，1 道题就是 4.2 个百分点，你如何证明某次 Prompt 或检索迭代是真的有效，而不是撞上了小模型的随机波动？

- **面试官想听的关键点**：
  1. 理解统计显著性问题：24 题的留出集单次波动（±2 题 ≈ ±8.3%）已经超过大多数工程优化的真实增益。
  2. 给出科学的评估协议：扩大留出集规模（至少 100+ 题，按 intent/难度分层）、每版做多轮重复跑（如 N=3~5 次）取均值与标准差，并配合 `temperature=0` + 固定 seed 降低解码方差。
  3. 强调应拆分组件级确定性指标（路由准确率、检索 Recall@K、SQL AST 合法率）与端到端指标，定位抖动究竟出在路由、选表还是生成。
- **精确出处**：`docs/78-CHATBI-118条分层评估实测成绩单.md:13-29`

### Q20. 3.54 亿条公开数据没进在线库，在线合同主表只有 8 行，这套架构真的验证过大数据量吗？
**追问**：README 醒目地写了“全量清洗扫描 3.54 亿条原始记录”，但同时也承认它只在仓库外做离线清洗，MySQL 在线库里的公开 ADS 表都是聚合后的小表（共约 2.27 万行），而在线核心合同台账 `contract_main_tb` 甚至只有 8 行、`contract_tb` 100 行。如果把千万级明细表接进在线链路，你的 NL2SQL 护栏、`_relax_eq_filters` 的 `LIKE '%...%'`（全表扫描不走索引）和 5 秒超时护栏是不是会直接全线崩溃？

- **面试官想听的关键点**：
  1. 诚实界定边界：3.54 亿条是离线数仓 ETL/ODS→DWD→DWS→ADS 链路验证，不等于在线 OLTP 明细查询验证。
  2. 指出在线接入千万级明细表必须做的架构升级：禁止无索引 `LIKE '%...%'` 全表扫（改全文索引/ES/实体归一化字典）、大表强制分区裁剪（如 `fiscal_year`/`report_month` 必填）、汇总查询路由至预聚合 ADS/物化视图或 OLAP 引擎（ClickHouse/Doris）。
  3. 强调面试中不夸大数据规模，能清楚区分“离线清洗规模”与“在线查询规模”。
- **精确出处**：`README.md:17`、`README.md:309-316`、`graph.py:1360-1363`

### Q21. 20 并发压测和 60 分钟浸泡反复发同一组 3 道题，你的延迟数据是不是被缓存“美化”了？
**追问**：打开 `load-20-cloud-vllm-w4p4.json` 和 `t3_soak_60min.json`，整个压测和浸泡过程来回循环发的都是**完全相同的 3 道问题**！这意味着 SQL 路大概率直接命中 `graph.py` 300s TTL 的 `_SQL_CACHE`（跳过 MySQL 真实执行），vLLM 也极高比例命中 Prefix Cache（T12 实测加速 2.5 倍）。如果换成 20 个不同用户问 20 个完全不同的多表 JOIN 问题，P95 延迟和显存 KV Cache 压力会恶化多少？

- **面试官想听的关键点**：
  1. 承认固定 3 题压测存在缓存偏差：主要测出了服务编排与并发队列吞吐，但高估了 `_SQL_CACHE` 与 vLLM Prefix Cache 的命中率。
  2. 区分系统前缀缓存（NL2SQL System Prompt + Few-shot 对不同问题确实共享，vLLM Prefix Cache 仍有效）与结果缓存（`_SQL_CACHE` 在多样化查询下命中率会骤降）。
  3. 给出更贴近生产的压测方案：使用 100+ 多样化查询模板（含参数随机化、多表 JOIN、长输出 RAG）并关闭/冷启动 SQL 缓存重测基线。
- **精确出处**：`eval_reports/deploy_acceptance/cloud_vllm_ops_20261223/load-20-cloud-vllm-w4p4.json:16-29`、`eval_reports/deploy_acceptance/cloud_vllm_ops_20261223/t3_soak_60min.json:1`、`graph.py:1379-1404`

### Q22. 60 分钟浸泡每 31 秒才发 1 个单发请求，GPU 利用率几乎全为 0，这能证明长稳无泄漏吗？
**追问**：你们把 T3「60 分钟浸泡 116/116 done、显存恒定 18820 MiB」当作稳定性核心证据。但看 `t3_soak_60min.json` 原始记录：3629 秒只发了 116 个串行探针（平均 31 秒才来 1 个请求），GPU 采样几乎清一色 `util: 0`（且中间有 2 次采样 `null`），而显存恒定 18820 MiB 只是 vLLM 启动时按 `gpu_memory_utilization` 预先占死的静态显存池！这种“低频巡检”能测出高并发长跑下的 KV Cache 抖动、Python 内存泄漏或连接池耗尽吗？

- **面试官想听的关键点**：
  1. 客观承认 T3 本质是“1 小时低频可用性探活”，而非真正的高负载 Soak Test；vLLM 预分配机制决定了只看 `nvidia-smi` 显存总量看不出 KV Cache 使用率变化。
  2. 指出真正的稳定性浸泡应维持持续并发（如 50%~70% 额定吞吐连续跑数小时），并监控应用进程 RSS 内存、Python GC 对象数、MySQL 活跃连接数以及 vLLM 内部指标（`gpu_cache_usage_perc`、排队请求数）。
  3. 对 `ts=2360/2440` 两次 GPU 采样 `null` 给出排查意识：监控采集自身异常也要记录原因，不能静默忽略。
- **精确出处**：`docs/云上vLLM运维测试矩阵与实测结果.md:32`、`eval_reports/deploy_acceptance/cloud_vllm_ops_20261223/t3_soak_60min.json:1`

### Q23. 从 80.5% 修到 98.2% 靠的是“错一道题加一条正则”，这算不算面向评测集过拟合？
**追问**：看 `docs/78-CHATBI-118条分层评估实测成绩单.md`，为了修第 53 题加了 `_is_attr_lookup`，为了修第 93 题加了 `_is_process_question`，为了修可追溯 2 道题给 `metrics.py` 补了 `'谁审批'`/`'付了多少'` 等关键词。这种“测出一道错题 → 补一条正则/关键词”的打补丁方式，正是开发集 96.7% vs 留出集 91.7% 拉开 5 个点的直接原因。业务口语千变万化，你打算怎么跳出这个死循环？

- **面试官想听的关键点**：
  1. 区分“系统性缺陷修复”（如词边界防误伤 `offset`、窗口函数算变更后合计）与“题面级打补丁”（针对单题关键词硬编码）。
  2. 说明跳出死循环的工程方法：严格执行“只看开发集修根因、留出集只读评测”；用数据字典驱动（Schema 检索）与语义嵌入/微调轻量路由器替代无限膨胀的手写正则。
  3. 强调面对泛化短板时，与其硬补正则追 100%，不如把精力放在拒答边界、澄清交互和人工兜底上。
- **精确出处**：`docs/78-CHATBI-118条分层评估实测成绩单.md:45-55`、`docs/78-CHATBI-118条分层评估实测成绩单.md:133-138`、`graph.py:665-720`

---

## 四、成本与部署（7 题）

### Q24. 开启多 Agent 后单问要调 5~9 次 LLM、20 并发 P95 超 100 秒，商业账怎么算？
**追问**：开 `CHATBI_MULTI_AGENT=1` 后，一条普通查数哪怕一次通过也要 1 次主生成 + 1 次 Planner(DeepSeek) + 2 次 Executor(8B+4B) + 1 次 Supervisor(DeepSeek) = 5 次 LLM；一旦触发第 2 轮复审就是 **9 次 LLM 调用**！实测单用户串行 P95 要 32s，20 并发 P95 高达 102.6s。假设企业 500 人日均 1 万问，单卡 A10 24GB + DeepSeek API 的硬件与 Token 成本怎么算？为什么不对请求做风险分级、按需开启多 Agent？

- **面试官想听的关键点**：
  1. 会算账：能估算单卡 A10 吞吐（按实测 20 并发 108s ≈ 0.185 QPS，全天峰值根本扛不住高并发）以及 5~9 倍 Token 放大带来的 API 账单。
  2. 给出降本提速的分级策略：规则引擎/闲聊/确定性单表 SQL 直接跳过多 Agent，仅对复杂多表 JOIN、模糊回退、高金额合同审查或低置信 RAG 异步触发多 Agent 复核。
  3. 提出架构优化：将多 Agent 改为真正“异步旁路审计”（先返回带四件套的主结果降低用户体感延迟，后台异步复核有异常再推告警/审核台）。
- **精确出处**：`multi_agent.py:746-799`、`docs/云上vLLM运维测试矩阵与实测结果.md:20-31`、`README.md:15`

### Q25. `server.py` 费劲做了 `OLLAMA_POOL_SIZE` 限流池，为什么 `_multi_agent_review` 直接绕过了它？
**追问**：`server.py` 专门起了一条独立事件循环线程 + `asyncio.Semaphore(OLLAMA_POOL_SIZE)` 做 `_run_pooled` 限流池，注释写着“防并发抢算力雪崩”。但看 `_execute_job`：`app_graph.invoke` 走了 `_run_pooled`，紧随其后的 `_multi_agent_review` 却完全没走 `_run_pooled`，直接起线程池并发打 8B、4B 和 DeepSeek！当 `CHATBI_WORKERS=4` 时，4 个 worker 同时进复核会瞬间压出 8 个本地/vLLM 并发请求，你的限流池岂不是形同虚设？

- **面试官想听的关键点**：
  1. 确认这是一个真实并发治理漏洞：主生成受控但复核侧失控，反而更容易把单卡显存或本地 Ollama 打满超时。
  2. 给出改造方案：将限流粒度下沉到模型客户端层（按 `provider/endpoint` 分别设独立 Semaphore 或令牌桶，如 8B 池、4B 池、DeepSeek 池各自限流），而不是只包在 `app_graph.invoke` 外层。
  3. 说明在 `vLLM` continuous batching 场景下，限流阈值应结合显存 KV Cache 并发槽位与目标 P95 延迟联合标定。
- **精确出处**：`server.py:124-147`、`server.py:433-462`、`multi_agent.py:617-621`

### Q26. 号称“立即返回 `job_id`”的入队接口在 20 并发下卡顿近 4 秒，瓶颈出在哪？
**追问**：`server.py` 设计初衷是“提交 `/api/chat` 立即返回 `job_id`，避免 HTTP 长等”，但看 `load-20-cloud-vllm-w4p4.json` 实测：20 并发下 `submit` 的 P50 高达 **3.69s**、max **3.947s**（40 并发下 P50 也要 3.02s）。一个纯入队接口为什么会慢到近 4 秒？是不是因为 `enqueue_job_atomic` 用了 MySQL 全局 `GET_LOCK` 串行临界区，叠加同步 DB 阻塞了请求处理？怎么把入队压回 50ms 以内？

- **面试官想听的关键点**：
  1. 精准定位瓶颈：全局 `GET_LOCK` 把所有并发提交串行化（同时每次 `_enqueue` 还会触发 `_cleanup_jobs` 里的同步 `purge_expired_jobs`），在远程/容器 MySQL 往返延迟下形成队头阻塞。
  2. 给出优化方案：把“同会话防重”改成数据库唯一索引/按 `session_id` 细粒度锁或 Redis `SET NX EX`；用 Redis List/Stream 或专业消息队列（Celery/RQ/RabbitMQ）替代 MySQL 轮询队列；定时清理独立到后台线程，绝不放在同步请求路径里。
  3. 说明 FastAPI 路由应避免在 `async def` 中做同步阻塞 I/O，或合理配置线程池大小。
- **精确出处**：`server.py:7-10`、`server.py:595-601`、`eval_reports/deploy_acceptance/cloud_vllm_ops_20261223/load-20-cloud-vllm-w4p4.json:52-59`、`eval_reports/deploy_acceptance/cloud_vllm_ops_20261223/queue-full-40.json:53-60`

### Q27. `chatbi_llm_calls_total` 每问只机械加 1，漏计了重试和多 Agent 调用，怎么落地真实成本监控？
**追问**：`server.py` 里统计 Prometheus 指标 `_counters['llm_calls']` 的逻辑竟然是 `if intent in ('sql', 'rag', 'chat'): _counters['llm_calls'] += 1`。这意味着意图分类 LLM、SQL 反思重试的 2~3 次 LLM、以及多 Agent 复核的 4~8 次 LLM 调用**全部漏计**，更没有按模型维度记录 `prompt_tokens` 和 `completion_tokens`。拿这种误差高达 5~9 倍的指标做容量规划和成本核算，生产上怎么补齐？

- **面试官想听的关键点**：
  1. 承认当前计数器只是近似占位符，无法反映真实算力消耗与 API 账单。
  2. 给出可观测落地方案：通过 LangChain `BaseCallbackHandler` 或封装统一 LLM Gateway 拦截每次真实调用，按 `(provider, model, stage, status)` 标签上报 `llm_calls_total`、`llm_tokens_total(prompt/completion)` 和 `llm_latency_seconds` 直方图。
  3. 强调 Prometheus 延迟指标应改用 Histogram（分桶计算可聚合的 P50/P95/P99），而非当前单进程内存累加的 `_durations` summary 和单调递增永不归零的 `_max_request_s`。
- **精确出处**：`server.py:66-72`、`server.py:150-156`、`server.py:438-442`

### Q28. 云上 A10 混布 8B+4B 两个 vLLM 进程，Embedding 却悬在本地 Ollama，异构推理怎么统一部署？
**追问**：看 `docs/云上vLLM运维测试矩阵与实测结果.md`：云上单卡 A10 24GB 塞了 `Qwen3-8B-AWQ`（0.50 显存）和 `Qwen3-4B-AWQ`（0.30 显存），但 `bge-m3` Embedding 却还在本地 Ollama 跑，Planner/Supervisor 又打公网 DeepSeek；而且 `multi_agent.py` 选 vLLM 端点竟然靠 `"4b" in (model or "").lower()` 硬编码判断。如果要交付给客户内网一键部署，这套东拼西凑的异构推理拓扑怎么重构？

- **面试官想听的关键点**：
  1. 指出 `"4b" in model.lower()` 属于脆弱路由，应改为显式模型注册表（`model_id -> {provider, base_url, api_key, timeout, concurrency}`）配置驱动。
  2. 给出统一部署拓扑：云端/内网 GPU 节点统一用 vLLM（或 TEI/Xinference）托管生成模型与 `bge-m3` Embedding（`bge-m3` 仅占 ~2GB 显存，或直接跑在 CPU 节点），消除本地 Ollama 跨网依赖。
  3. 评估单卡混布风险：8B + 4B 同卡会互相争抢计算 SM 和显存带宽，生产中可评估是否直接用单模型 + 确定性校验替代同卡双模型，或按需拆分独立实例。
- **精确出处**：`docs/云上vLLM运维测试矩阵与实测结果.md:5-7`、`multi_agent.py:203-209`

### Q29. 状态迁到了 MySQL，但熔断器、缓存、指标和告警全在进程内存里，多副本部署会出什么乱子？
**追问**：虽然你们把任务队列和 LangGraph 检查点迁到了 MySQL，支持多实例部署，但 `multi_agent.py` 的 `_CIRCUIT_STATE` 熔断器、`graph.py` 的 `_SQL_CACHE` / `_ENTITY_CACHE`、`server.py` 的 `_counters` / `_max_request_s` 全在单进程内存里；而且 `_mysql_worker_loop` 用固定 `0.5s` 轮询查库 + 每任务独立起一条 heartbeat 线程。一旦拉起 4 个容器副本，熔断不共享、单副本触发慢请求告警永不恢复、MySQL 轮询和心跳压力暴涨，怎么治？

- **面试官想听的关键点**：
  1. 识别出所有进程内共享状态在多副本下都会分裂：熔断状态和缓存应外置到 Redis（或接受本地熔断但配合集中式健康探针）；告警规则应从应用内存迁移到 Prometheus Alertmanager 基于时间窗口（如 `rate()`/`histogram_quantile()`）计算，解决 `_max_request_s` 一次慢请求终身告警的问题。
  2. 指出 MySQL `0.5s` 轮询 + 每任务起独立心跳线程在多副本高并发下会浪费大量 DB 连接与线程开销，应改为“单 worker 共享心跳定时器”或换用 Redis/MQ 推送消费。
  3. 说明真正的无状态水平扩展要求 API 网关层与 Worker 消费层解耦部署，各自独立扩缩容。
- **精确出处**：`multi_agent.py:113-114`、`server.py:64-72`、`server.py:517-561`、`graph.py:725`、`graph.py:1379`

### Q30. 文档宣称“真实企业应只在内网运行”，多 Agent 却把 `db_rows` 和 SQL 发给公网 DeepSeek，合规矛盾怎么解？
**追问**：`README.md` 在“数据来源与合规边界”里反复强调“真实企业环境应只在企业内网运行、不含敏感数据”，但 `multi_agent.py` 的默认架构却把包含用户提问、执行 SQL、完整回答、最多 20 行真实数据库明细 `db_rows` 以及制度原文的 Payload 发送给公网 `https://api.deepseek.com` 做 Planner 和 Supervisor！如果企业合规严禁财务明细出内网，你们只能退回本地 `qwen3:8b` 自产自审——那“独立强模型审查不自我验证”的核心设计不就崩了吗？

- **面试官想听的关键点**：
  1. 直面合规红线：真实企业财务明细（`db_rows`）和内部制度严禁明文发往公网 API，当前 DeepSeek 配置仅适用于公开/合成数据演示。
  2. 给出内网合规落地方案：私有化部署两个异构开源模型（例如 Qwen3 + DeepSeek-R1-Distill / Llama / GLM 不同家族模型）实现内网“独立模型交叉审查”，既满足数据不出域又保持模型异构性。
  3. 补充数据最小化原则：发往复核模型的证据应先做 PII/敏感主体脱敏（如主体名映射为代号），并用确定性程序完成数值核对，减少向 LLM 暴露原始财务明细。
- **精确出处**：`README.md:247-249`、`README.md:323-325`、`multi_agent.py:92-104`、`multi_agent.py:516-569`、`multi_agent.py:640-666`
