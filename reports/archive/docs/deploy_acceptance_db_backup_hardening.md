# 数据库最小权限账号 + 自动定时备份加固（2026-12-22）

## 1. 新增脚本与用法

- `scripts/db_least_privilege.py`：`apply` / `verify` 两个子命令，幂等授权（先按对象 `REVOKE ALL` 再重建）；支持 `--dry-run`、`--no-create`、`--with-show-view`、`--app-host`、随机密码文件/`CHATBI_APP_DB_PASSWORD`；管理员连接用 `CHATBI_DB_ADMIN_USER/PASSWORD`（本地才回退 `settings.DB`），不打印、不硬编码密码。
- `scripts/auto_backup.py`：进程内复用 `scripts/backup_restore.py` 的 `backup_mysql()`（mysqldump 优先 + sha256/行数摘要 sidecar）；支持 `--once`、`--interval`、`--output-dir`、`--keep`、`CHATBI_BACKUP_DB_*` 独立凭证、日志、信号优雅退出（SIGINT/SIGTERM/SIGBREAK）；仅清理同库旧自动备份。

## 2. 最小权限验证结果

- 本机 MySQL 8.4.9 `finance_chatbi` 共 38 个对象：6 张状态表 + 29 张业务/ADS/schema 表 + 3 个视图。
- 已创建本地账号 `chatbi_app@localhost`（随机密码保存在仓库外 `%TEMP%\chatbi_db_hardening_20261222\chatbi_app.password`，未进仓库/日志）：
  - 29 张业务/ADS/schema 表 + 3 个视图：逐对象仅 `SELECT`；
  - 6 张状态表：`SELECT, INSERT, UPDATE, DELETE`；
  - `CREATE, SHOW VIEW ON finance_chatbi.*`（`CREATE` 为当前 `server.py` 启动时 `init_db()` 执行 `CREATE TABLE IF NOT EXISTS` 的兼容必需，MySQL 8.4 即使表已存在也检查该权限；`SHOW VIEW` 仅用于让受限制的自动备份账号读取视图定义，可 `--with-show-view` 关闭）；
  - 未授予 `DROP/ALTER/INDEX/TRIGGER/CREATE USER/GRANT OPTION/FILE/SUPER` 等。
- 验证：32/32 只读对象 `SELECT` 成功；6/6 状态表同事务 INSERT/UPDATE/DELETE 后 ROLLBACK 行数一致；8 项越权测试全部被拒（1142/1227/1044）；`chatbi_app` 跑 `state_store.init_db()` / `ensure_job_columns()` 成功。
- 关键限制：当前运行时仍用本地 root 空密码（本次未改 `.env`/`settings.py`）；旧库缺列时的 `ALTER TABLE` 仍需管理员在迁移窗口完成；账号 `@localhost` 仅匹配本机，容器/远程需按来源网段用 `--app-host` 重建；`CREATE` 权限比纯 DML 宽，更严格方案需改代码跳过已存在表 DDL 后用 `--no-create`。

## 3. 自动定时备份验证结果

- `auto_backup.py --once` 以 `chatbi_app`（非 root）成功：mysqldump、35 表 + 3 视图、23,284 行、2,135,645 字节，sha256 记录（输出落仓库外临时目录/证据摘要）。
- `--once --keep 1` 清理验证通过：仅保留最新 1 份旧 `.sql` + `.meta.json`；常驻模式 `--interval 10` 完成备份后收到信号优雅退出，事件序列 `service_start, backup_ok, sleep, signal, service_stop`。
- 恢复演练：该备份恢复到临时库 `chatbi_hardening_drill_20261222` 校验 38/38 对象、23,284/23,284 行、sha256 与内容摘要一致，随后删除临时库，`finance_chatbi` 完整。
- 现有 `tests/test_backup_restore.py` 19/19 通过；未新增 pytest 用例。
- 边界：当前仅自动备份 MySQL；SQLite/Qdrant 仍需另行调度现有备份命令；无异地副本/加密/失败告警，生产需接 cron/systemd/容器 sidecar 与告警。

## 4. 生产接入

- 管理员初始化（幂等）：
  ```bash
  export CHATBI_DB_ADMIN_USER=root CHATBI_DB_ADMIN_PASSWORD='<secret>'
  python scripts/db_least_privilege.py apply --app-user chatbi_app --app-host '<app来源网段>' \
      --password-file /run/secrets/chatbi_app.pass --generate-password --with-show-view
  python scripts/db_least_privilege.py verify --app-user chatbi_app --password-file /run/secrets/chatbi_app.pass
  ```
- 应用/worker 改为 `DB_USER=chatbi_app`、`DB_PASSWORD=<密钥注入>`（`.env.prod.example` 已同步说明；启用 MySQL 检查点前先由管理员执行 `sql/checkpoint_tables_mysql.sql` 并重跑 `apply`）。
- 定时备份：cron / Windows 任务计划调用 `python scripts/auto_backup.py --once --output-dir <仓库外> --keep N`，或容器 sidecar 用 `--interval 86400`；凭证用 `CHATBI_BACKUP_DB_USER=chatbi_app` + 密钥注入。
- 证据目录：`eval_reports/deploy_acceptance/db_backup_hardening_20261222/`（`report.md`、对象清单、授权/验证/备份/演练 JSON）。
