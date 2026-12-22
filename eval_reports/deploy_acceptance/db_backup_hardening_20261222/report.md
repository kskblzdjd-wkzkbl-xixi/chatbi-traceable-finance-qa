# CHATBI 数据库最小权限账号 + 自动定时备份收口（2026-12-22）

范围：仅新增 `scripts/db_least_privilege.py`、`scripts/auto_backup.py` 与本证据目录；
未修改 `settings.py` / `server.py` / `graph.py` / `README` / 部署手册 / 知识库 / 测试文件，未新增 pytest 用例，未 git commit。
未占用/停止任何端口或 vLLM/Ollama/Qdrant 进程；未删除或改动 `finance_chatbi` 既有业务/状态表数据。

## 1. 现状只读核查

- MySQL：`127.0.0.1:3306`，版本 `8.4.9`；库 `finance_chatbi`。
- 对象清单（详见 `mysql_objects.json`）：共 **38** 个对象
  - 状态表 **6** 个：`jobs`、`audit`、`feedback`、`query_log`、`review_queue`、`review_events`
  - 业务/ADS/schema 表 **29** 个（`contract_*`、`fin_report_tb`、`payment_*`、`pub_*`、`spark_*`、`approval_*` 等）
  - 视图 **3** 个：`v_contract_balance`、`v_contract_payment_summary`、`v_contract_txn_summary`
- 本机 `settings.py` 默认 `DB_USER=root`、密码为空；`.env` 当前仍是本地开发配置（本次未改动）。
- 现有 `scripts/backup_restore.py` 已具备 `backup-mysql` / `restore-mysql` / `backup-sqlite` / `snapshot-qdrant` 等能力；本次自动备份直接进程内复用 `backup_mysql()`。

## 2. 运行时权限结论

| 对象 | 应用运行时权限 | 说明 |
|---|---|---|
| 29 个业务/ADS/schema 基表 + 3 个视图 | `SELECT` | 逐对象授权，不使用库级 `SELECT` 扩大范围 |
| 6 个状态表 | `SELECT, INSERT, UPDATE, DELETE` | 按 `state_store.py` 实际 SQL 覆盖任务/审计/反馈/查询日志/审核队列/审核事件 |
| 可选 MySQL 检查点表 `checkpoints` / `checkpoint_writes` | 同上 DML | 当前库中不存在；启用 `CHATBI_CHECKPOINT_BACKEND=mysql` 前由管理员执行 `sql/checkpoint_tables_mysql.sql`，重跑脚本会自动识别授权 |
| `CREATE ON finance_chatbi.*` | 启动兼容必需（可用 `--no-create` 关闭） | 见下方实测 |
| `SHOW VIEW ON finance_chatbi.*` | 可选只读元数据（本次本地开启） | 仅为让定时备份用同一受限账号读取视图定义，替代 root 跑备份；应用查询视图本身只需 `SELECT` |
| 未授予 | `DROP / ALTER / INDEX / TRIGGER / EVENT / REFERENCES / CREATE VIEW / CREATE USER / GRANT OPTION / FILE / SUPER / PROCESS` 等 | 不能删除/修改既有业务表、不能改授权、不能建用户 |

### 2.1 `CREATE` 必要性实测（关键发现）

- `server.py` 启动时无条件调用 `state_store.init_db()`；MySQL 后端 `_mysql_init_db()` 会对 6 张状态表执行 `CREATE TABLE IF NOT EXISTS`。
- 实测 MySQL 8.4 **即使表已存在也会检查 CREATE 权限**：仅授予状态表 DML 的探针账号执行 `CREATE TABLE IF NOT EXISTS jobs (...)` 返回 `1142 CREATE command denied`（见 `mysql_8_4_create_privilege_probe.json`）。若不授予 CREATE，MySQL 状态后端启动会在 `init_db()` 失败。
- 因此脚本默认授予 `CREATE ON <db>.*`，但不授予 `DROP`/`ALTER`；仍无法 DROP/ALTER 既有业务表。
- `ensure_job_columns()` 核实：只查询 `information_schema.columns`，列已齐时不执行 `ALTER TABLE`；用 `chatbi_app` 实测 `init_db()` 与 `ensure_job_columns()` 均成功（`runtime_state_init.json`）。旧库缺列时的 `ALTER TABLE` 仍需管理员账号在迁移窗口完成（运行时账号无 ALTER；`server.py` 会捕获并日志 `job_columns_migrate_failed`）。

## 3. 账号初始化与验证结果

- 新增脚本：`scripts/db_least_privilege.py`（`apply` / `verify`，幂等；先 `REVOKE ALL` 再按库内对象重建授权；可 `--dry-run`；密码来自 `CHATBI_APP_DB_PASSWORD` 或 `--password-file`，不硬编码、不打印到输出）。
- 本机已创建账号：`chatbi_app@localhost`，随机密码写入仓库外临时文件
  `%TEMP%\chatbi_db_hardening_20261222\chatbi_app.password`（未写入仓库/日志/本报告；生产请轮换并存入密钥管理）。
- 授权结果（`least_privilege_apply.json`）：40 条 GRANT/REVOKE 语句，最终 `SHOW GRANTS` 为：
  - 6 条状态表 `SELECT, INSERT, UPDATE, DELETE`
  - 32 条只读对象 `SELECT`
  - 1 条 `CREATE, SHOW VIEW ON finance_chatbi.*`
- 验证结果（`least_privilege_verify.json`，`ok=true`）：
  - **可读**：32/32 只读对象（29 表 + 3 视图）`SELECT` 全部成功；
  - **状态表可读写**：6/6 张状态表在同一事务内 `INSERT`/`UPDATE`/`DELETE` 各 1 行后 `ROLLBACK`，回滚前后行数一致、探针行残留 0（可能产生自增 ID 空洞，无数据变更）；
  - **越权被拒绝**（全部返回权限拒绝，未改动数据）：
    - `DROP TABLE`（不存在探针表）→ 1142
    - `ALTER TABLE`（不存在探针表）→ 1142
    - `TRUNCATE TABLE` → 1142
    - `CREATE USER` → 1227
    - `GRANT` → 1044
    - `UPDATE contract_tb ... WHERE 1=0` → 1142
    - `DELETE FROM contract_tb WHERE 1=0` → 1142
    - `INSERT INTO contract_tb SELECT * FROM contract_tb WHERE 1=0` → 1142
  - `CREATE TABLE IF NOT EXISTS jobs (...)` 兼容测试通过（不修改既有表）。
  - `runtime_state_init.json`：以 `chatbi_app` + `CHATBI_STATE_BACKEND=mysql` 导入 `state_store` 执行 `init_db()`、`ensure_job_columns()` 成功，`queue_size=0`。

## 4. 自动定时备份

- 新增脚本：`scripts/auto_backup.py`
  - 复用 `scripts/backup_restore.py` 的 `backup_mysql()`（mysqldump 优先，自动 sidecar meta：行数/摘要/sha256）；
  - 参数：`--once`、`--interval`、`--output-dir`、`--keep`、`--source-db`、`--host/--port/--user/--password`、`--method`、`--no-digest`、`--timeout`、`--log-file`、`--json-out`；
  - 凭证：命令行 > `CHATBI_BACKUP_DB_*` 环境变量 > `settings.DB`，不硬编码、日志/摘要不含密码；
  - 保留策略：仅清理同库旧 `<db>_auto_*.sql` 及其 `.meta.json`，保留最近 `--keep` 份（0=不清理）；
  - 常驻模式：启动即备份一次后按间隔循环；SIGINT/SIGTERM/SIGBREAK 优雅退出；单次失败记日志并继续下一周期；`--once` 失败退出码 1。
- 验证结果（备份落仓库外临时目录 `%TEMP%\chatbi_db_hardening_20261222\auto_backups*`，未入库）：
  - `--once` 使用 `chatbi_app`（非 root）执行成功（`auto_backup_once_summary.json`）：
    - method=`mysqldump`（MySQL 8.4.9），35 表 + 3 视图，23,284 行，文件 2,135,645 字节，sha256 已记录；
    - 账号密码未出现在输出/日志中。
  - 保留清理验证（`auto_backup_retention_summary.json`）：第二次 `--once --keep 1` 生成新备份并清理旧 `.sql` + `.meta.json` 共 2 个文件，目录仅保留最新 1 份。
  - 常驻优雅退出验证（`auto_backup_loop_graceful.json`）：`--interval 10` 启动，完成 1 次备份后收到信号 → 事件序列 `service_start, backup_ok, sleep, signal, service_stop`，退出码 0，日志无密码。
  - 恢复可用性验证（`backup_restore_drill_summary.json` / `backup_restore_drill_cleanup.json`）：
    - 用该自动备份执行 `restore-mysql` 到临时库 `chatbi_hardening_drill_20261222`：`ok=true`，sha256 校验通过，逐表内容摘要 `digest_verified=true`，38/38 对象、23,284/23,284 行一致、0 缺失/0 多余/0 不一致；
    - 恢复演练后已 DROP 临时库，`finance_chatbi` 38 个对象保持完整。
- 现有测试回归：`python -m pytest tests/test_backup_restore.py -q --disable-warnings` → 19/19 通过（exit 0）；未新增测试函数。

## 5. 实际执行命令（不含明文密码）

```powershell
# 1) 生成随机密码到仓库外文件并幂等授权（本机管理员账号来自 settings.DB；生产用 CHATBI_DB_ADMIN_USER/PASSWORD）
$ev = 'eval_reports\deploy_acceptance\db_backup_hardening_20261222'
$pwFile = "$env:TEMP\chatbi_db_hardening_20261222\chatbi_app.password"
python scripts\db_least_privilege.py apply --app-user chatbi_app --password-file $pwFile --generate-password --with-show-view --json-out "$ev\least_privilege_apply.json"

# 2) 用应用账号验证读写与越权拒绝
python scripts\db_least_privilege.py verify --app-user chatbi_app --password-file $pwFile --json-out "$ev\least_privilege_verify.json"

# 3) 以最小权限账号验证 MySQL 状态后端启动初始化路径
$env:DB_USER='chatbi_app'; $env:DB_PASSWORD=(Get-Content $pwFile -Raw).Trim(); $env:CHATBI_STATE_BACKEND='mysql'
python <调用 state_store.init_db() 与 ensure_job_columns() 的脚本>   # 结果见 runtime_state_init.json

# 4) 自动备份 --once（使用受限账号，输出到仓库外）
$outDir = "$env:TEMP\chatbi_db_hardening_20261222\auto_backups_verify"
$env:CHATBI_BACKUP_DB_USER='chatbi_app'; $env:CHATBI_BACKUP_DB_PASSWORD=(Get-Content $pwFile -Raw).Trim()
python scripts\auto_backup.py --once --output-dir $outDir --keep 1 --json-out "$ev\auto_backup_retention_summary.json"

# 5) 用备份恢复到临时库校验后清理
python scripts\backup_restore.py restore-mysql --backup <上述输出目录最新 .sql> ^
    --source-db finance_chatbi --target-db chatbi_hardening_drill_20261222 --json-out "$ev\backup_restore_drill_summary.json"
python <DROP DATABASE chatbi_hardening_drill_20261222>   # 结果见 backup_restore_drill_cleanup.json
```

## 6. 生产使用方式

### 6.1 应用账号

1. 用管理员账号执行初始化（幂等；新增业务表/视图后重跑即可补授权）：
   ```bash
   export CHATBI_DB_ADMIN_USER=root CHATBI_DB_ADMIN_PASSWORD='<管理员密码>'
   python scripts/db_least_privilege.py apply --app-user chatbi_app --app-host '<应用来源host/网段>' \
       --password-file /run/secrets/chatbi_app.pass --generate-password --with-show-view
   python scripts/db_least_privilege.py verify --app-user chatbi_app --password-file /run/secrets/chatbi_app.pass
   ```
2. 应用/worker 环境变量改为 `DB_USER=chatbi_app`、`DB_PASSWORD=<密钥注入>`。
   - 注意账号 host：本机验证创建的是 `chatbi_app@localhost`；容器内访问 MySQL 服务需按实际来源网段用 `--app-host`（如 `172.%` 或具体容器网段，避免过宽的 `%`）。
   - 若应用使用 MySQL 检查点：管理员先执行 `sql/checkpoint_tables_mysql.sql`，再重跑 `apply`。
   - 若暂时只部署 SQLite 状态后端、希望完全去掉 CREATE：可加 `--no-create`；但 `CHATBI_STATE_BACKEND=mysql` 时当前代码启动 `init_db()` 会失败。

### 6.2 自动定时备份

- 推荐凭证：`CHATBI_BACKUP_DB_USER=chatbi_app` + `CHATBI_BACKUP_DB_PASSWORD=<密钥注入>`（本次已验证可行），或单独只读备份账号（需 SELECT + SHOW VIEW）。避免长期用 root。
- Linux cron（一次性模式，便于外部日志轮转与告警）：
  ```
  */30 * * * * cd /opt/CHATBI && /usr/bin/python3 scripts/auto_backup.py --once --output-dir /var/backups/chatbi --keep 48 >> /var/log/chatbi_backup.log 2>&1
  ```
- Windows 任务计划：
  ```
  schtasks /Create /TN "CHATBI Auto Backup" /SC DAILY /ST 02:30 /TR "python C:\CHATBI\scripts\auto_backup.py --once --output-dir D:\backups\chatbi --keep 14"
  ```
- 容器 sidecar（不暴露端口，与 mysql 同一内网）：
  ```yaml
  backup:
    image: chatbi-app
    restart: unless-stopped
    command: ["python", "scripts/auto_backup.py", "--interval", "86400", "--output-dir", "/backups", "--keep", "14"]
    environment:
      DB_HOST: mysql
      DB_NAME: finance_chatbi
      CHATBI_BACKUP_DB_USER: chatbi_app
      CHATBI_BACKUP_DB_PASSWORD: ${CHATBI_APP_DB_PASSWORD}
    volumes: ["chatbi_backups:/backups"]
    depends_on: {mysql: {condition: service_healthy}}
  ```
- 常驻模式也可由 systemd（`Restart=always`）/容器 restart 策略守护；日志默认 `<output-dir>/auto_backup.log`，可用 `--log-file` 覆盖。

## 7. 改动文件清单

- 新增：`scripts/db_least_privilege.py`
- 新增：`scripts/auto_backup.py`
- 新增证据：`eval_reports/deploy_acceptance/db_backup_hardening_20261222/`
  - `report.md`（本文件）、`mysql_objects.json`、`least_privilege_apply.json`、`least_privilege_verify.json`、`runtime_state_init.json`、`mysql_8_4_create_privilege_probe.json`、`auto_backup_once_summary.json`、`auto_backup_retention_summary.json`、`auto_backup_loop_graceful.json`、`backup_restore_drill_summary.json`、`backup_restore_drill_cleanup.json`
- 未修改任何既有文件；未 `git commit`；未把真实密码/大备份文件写入仓库。

## 8. 剩余风险与后续建议

1. **本机运行配置尚未切换**：`.env`/`settings.py` 默认仍为 `root` 空密码（本次按要求未改配置、未重启服务）。上线前必须把应用/worker 的 `DB_USER/DB_PASSWORD` 切换为 `chatbi_app` + 密钥注入。
2. **`.env.prod.example` 模板不一致**：模板目前写 `DB_USER=chatbi_ro`；若启用 `CHATBI_STATE_BACKEND=mysql`，`chatbi_ro` 缺少状态表 DML 与启动所需 CREATE，会启动失败，需要后续更新模板/部署手册（不在本次改动范围）。
3. **CREATE 权限范围**：`CREATE ON finance_chatbi.*` 是当前代码 `init_db()` 的直接依赖；持有者可在该库创建新表（并对自己创建的表拥有权限），但仍不能 DROP/ALTER 既有业务表。更严格方案是代码跳过已存在表的 `CREATE TABLE IF NOT EXISTS` 或预初始化后移除 `init_db()`，再用 `--no-create` 收敛。
4. **旧库缺列迁移**：若 `jobs` 缺 `role/dept/kind/request_id/log_id` 等列，`ensure_job_columns()` 的 `ALTER TABLE` 会被拒绝（服务捕获并记录错误）；须管理员在发布前执行 DDL 迁移。
5. **检查点 MySQL 表**：当前未创建；开启 `CHATBI_CHECKPOINT_BACKEND=mysql` 前须管理员执行 `sql/checkpoint_tables_mysql.sql` 并重跑 `apply`，否则 `checkpoint_store.setup()` 无法建表。
6. **账号 host 与密码保管**：本地 `chatbi_app@localhost` 仅匹配本机 TCP；容器/远程需按实际来源网段重建账号。随机密码目前存于仓库外 `%TEMP%\chatbi_db_hardening_20261222\chatbi_app.password`，正式环境应改用密钥管理并执行 `--rotate-password` 轮换。
7. **备份覆盖范围与运维**：`auto_backup.py` 仅自动备份 MySQL；如生产仍使用 SQLite 状态库或 Qdrant 索引，需另行定时调用 `backup_restore.py backup-sqlite` / `snapshot-qdrant`。当前备份为本机目录落盘，无异地副本/加密/失败告警；需结合现有告警系统与保留策略补充。
8. **恢复演练清理**：演练临时库 `chatbi_hardening_drill_20261222` 已删除；`finance_chatbi` 未受影响。状态表 DML 回滚仅可能产生自增 ID 空洞。
