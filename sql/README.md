# sql 增量迁移说明

本目录只做 **增量 schema 改造**：先加新表/视图，不动老 9 表数据与结构。

## 文件

- `schema_v2_additive.sql`：MySQL 8.0.16+ 增量 DDL，只包含 `CREATE TABLE IF NOT EXISTS` 和 `CREATE OR REPLACE VIEW`，不包含对旧表的任何结构变更或数据删除语句。

## 执行顺序（重要）

1. **先备份数据库**：对 `finance_chatbi` 做完整备份/快照，并确认可回滚。
2. **先校验 SQL**：不连接数据库，运行 `python scripts/check_schema_additive.py`，确认表/列/约束/视图与“不改老 9 表”检查全部通过。
3. **再执行增量 SQL**：在 MySQL 8.0.16+ 的 `finance_chatbi` 库执行 `schema_v2_additive.sql`。它只新增新表/索引/视图；旧 9 表（`contract_tb`、`payment_tb`、`fin_report_tb`、`contract_main_tb`、`contract_change_tb`、`contract_party_tb`、`contract_acceptance_tb`、`contract_pay_stage_tb`、`contract_receive_stage_tb`）保持原样，继续提供兼容查询。
4. **校验新表与视图**：检查新表外键/唯一约束、`v_contract_payment_summary` / `v_contract_balance` / `v_contract_txn_summary` 可查询；新表初始为空属正常。
5. **小规模导入新 schema 数据并对账**：汇总金额必须由付款/收款/核销/流水聚合，对账差异需可解释。
6. **旧评测需重跑**：新表/新口径接入后，现有 118/200 等评测成绩不能直接沿用，需重新跑固定评测并另行记录结果；在线问答主表切换另行决定。

## 实库执行记录（2026-12-22）

- 环境：MySQL 8.4.9，库 `finance_chatbi`。
- 备份：执行前用 `mysqldump --databases finance_chatbi` 备份到 `data/backups/finance_chatbi_before_schema_v2_20261222.sql`（44,725 B，本地运行时产物，不入库）。
- 首次执行暴露 MySQL 8.0.16+ 限制：`payment_allocation_tb.chk_allocation_source` 引用 `payment_no` / `receipt_no`，而这两个列同时是 `ON UPDATE CASCADE` 外键列 → `ERROR 3823`。已改为外键不写 `ON UPDATE CASCADE`（采用默认 NO ACTION/RESTRICT，业务单号不可变），并在 `scripts/check_schema_additive.py` 增加静态校验规则拦截同类问题，`tests/test_schema_additive.py` 补对应用例。
- 二次执行成功：`finance_chatbi` 现有 24 张表（旧 11 张 + 新 13 张）+ 3 个视图；新表约束与静态校验一致（唯一 27、外键 23、CHECK 47）。
- 旧表保护验证：旧 9 表及 Spark 2 张结果表行数前后完全一致（`data/backups/pre_schema_v2_counts.json`）；3 个新视图均可查询（初始 0 行）。
- 小规模导入与对账（2026-12-22）：`python scripts/import_schema_v2_slice.py --apply` 把仓库内 `synthetic/*.csv` 演示切片导入新表（party 8 / txn 15 / plan 10 / payment 10 / receipt 2 / allocation 12），按 `idempotency_key` 幂等（二次运行 0 插入、全部跳过）；`v_contract_payment_summary` / `v_contract_balance` 对 8 个合同逐项对账：精确差异 0、余额未解释差异 0；manifest 落 `knowledge_assets/sql_slice/demo_slice_v1.json`，历史落 `knowledge_assets/pipeline/sql_slice_history.jsonl`。
- 尚未做：生成器/护栏 `schema_index` 接入、旧评测重跑（仍为待办）；在线问答主表仍走旧表，未切换。

## 口径边界

- 新表带 `currency` / `exchange_rate` / `base_amount`、`amount_type`、`period_type` / `fiscal_year` / `fiscal_period`、状态机、冲销/版本字段、`source_*` / `source_batch` / `rule_version` 追溯字段以及 `idempotency_key` 幂等键。
- `contract_no` 等业务编号暂不设指向旧表的外键：旧表缺少唯一约束，且本迁移不改老表。
- 别名人工确认不写入基础资产 `knowledge_assets/dim_metric_alias.json`，而写入独立覆盖文件 `knowledge_assets/dim_metric_alias_confirmed.json`；确认动作必须由人工显式执行（见 `scripts/confirm_metric_alias.py --confirm`），不会自动把任何 `human_reviewed` 置为 `true`。
