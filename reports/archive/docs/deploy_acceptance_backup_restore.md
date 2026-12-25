# 备份恢复与回滚真实演练报告（Agent-I）

- 验收日期：2026-12-22（Asia/Shanghai）
- 验收对象：CHATBI 三类持久化数据 —— MySQL（业务表 + 公开 ADS + schema v2 + 状态表）、SQLite（本地默认状态/检查点）、Qdrant（本地持久化 131 块知识库索引）
- 工具产物：`scripts/backup_restore.py`（可直接用于运维的备份/恢复/演练 CLI）
- 离线测试：`tests/test_backup_restore.py`（19 项，全部通过，不依赖真实 MySQL / Docker / 网络）
- 证据目录：`eval_reports/deploy_acceptance/drill_backup_restore_20261222/`（约 3.78 MB，含 MySQL 全量 SQL dump 2.13 MB、Qdrant 快照文件 1.56 MB）
- 边界遵守：未修改任何既有代码/文档/配置；未改动 `.env`；未 `TRUNCATE`/`DELETE` `finance_chatbi` 任何表（仅只读备份与校验查询）；MySQL 恢复只写入临时库 `chatbi_restore_drill_*` 并已全部 `DROP`；未停止/重启/修改 8000 端口旧服务（PID 54808）；未占用 80/443；未 `git commit/push`。

## 1. 结论摘要

| 项目 | 结果 | 关键数据 |
|---|---|---|
| MySQL 真实备份（`mysqldump`，结构+数据+视图） | **通过** | `finance_chatbi` 38 个对象（35 表 + 3 视图）/ 23283 行；SQL 2,134,167 字节；sha256 `2cde926639806e7484839ba13f2f24cf8550f11f0df06cf0479bb3862d0b5856`；耗时 **0.903 s** |
| MySQL 真实恢复（临时库 `chatbi_restore_drill_20261222_152206`） | **通过** | `mysql` 客户端导入 + 逐表行数/内容摘要校验：38/38 对象、23283/23283 行、全部摘要一致、备份 sha256 校验通过；总耗时 **2.764 s**（建库+导入+校验） |
| MySQL 关键表逐表校验 | **通过** | `contract_tb` 100/100、`pub_contract_agency_year_tb` 951/951、`jobs` 73/73、`review_queue` 1/1、`audit` 39/39、`query_log` 73/73、`review_events` 1/1、视图 `v_contract_balance` 8/8，行数与内容摘要全部一致 |
| MySQL `pymysql` 回退路径（无 mysqldump 环境） | **通过** | 备份 2,157,819 字节 / 0.721 s / sha256 `46196006d3efba46eea845b874e2914a9b1133a4181517739c508668e13652eb`；恢复到临时库 3.163 s，38/38、23283/23283、摘要一致 |
| MySQL 安全护栏（真实服务验证） | **通过** | 恢复到同名源库未加 `--allow-same-db` → 退出码 2 拒绝；恢复到已存在目标库未加 `--recreate` → 退出码 2 拒绝；未对生产库产生任何写入 |
| MySQL 临时库清理 | **通过** | 所有 `chatbi_restore_drill_*` 已删除（剩余 0 个）；`finance_chatbi` 仍 38 个对象，关键表行数不变（100/951/73/1/39/73/1） |
| SQLite 在线备份（`data/chatbi.sqlite`，旧服务 WAL 活跃） | **通过** | 备份 34,521,088 字节；sha256 `42dff2298373395d5b57189374e81cce20c7df274c1f6fcda0ab3f65546c2324`；耗时 **0.318 s**；8 表 / 46001 行；`PRAGMA integrity_check=ok` |
| SQLite 恢复临时文件 + 校验 | **通过** | 恢复文件 34,521,088 字节；`integrity_check=ok`；行数 8/8、46001/46001 一致；sha256 校验通过；耗时 **0.310 s**；源库文件大小/mtime 未变 |
| SQLite 生产路径覆盖护栏 | **通过** | 覆盖 `data/chatbi.sqlite` 未加 `--allow-overwrite-prod` → 退出码 2 拒绝 |
| Qdrant 快照导出（源容器 + 命名卷） | **通过** | `chatbi_kb_475fc34f`：131 points / dim 1024 / Euclid / green；快照 1,564,672 字节，sha256 `bf2a4843da21f6baf1248367c903b6b615cc80b875f387fe11eddfd0eb2f70c5`（与服务端 checksum 一致）；耗时 **0.322 s** |
| Qdrant 快照恢复（第二个全新容器/卷） | **通过** | 上传恢复 `ok=true`；points 131/131、dim 1024/1024、Euclid、status green；抽查 5 个 point 的 payload 与向量维度 5/5 一致；耗时 **0.485 s** |
| Qdrant 覆盖护栏 + 清理 | **通过** | 目标 collection 已存在未加 `--overwrite` → 退出码 2；演练容器与命名卷全部删除，16333/16334 已释放，8000 旧服务仍由 PID 54808 监听 |
| 离线测试 | **通过** | `python -m pytest tests/test_backup_restore.py -q -p no:warnings` → `19 passed` |

> 说明：本机 `finance_chatbi.pub_contract_naics_year_tb` / `pub_fsds_tag_year_tb` 精确 `COUNT(*)` 均为 10000；`SHOW TABLE STATUS` 的 `Rows` 对 InnoDB 是近似值，本报告一律以 `COUNT(*)` / 实际扫描结果为准。

## 2. 工具 `scripts/backup_restore.py`

仅依赖 Python 标准库 + 已有 `pymysql`（Qdrant 走标准库 HTTP，不依赖 Docker SDK）。所有子命令输出 JSON，支持 `--json-out` 写 UTF-8 文件；退出码 `0` 成功 / `1` 运行或校验失败 / `2` 参数或安全护栏拒绝。

| 子命令 | 行为 |
|---|---|
| `backup-mysql` | 优先 `mysqldump`（`--single-transaction --quick --hex-blob --triggers --no-tablespaces --skip-column-statistics --set-gtid-purged=OFF`），找不到时回退 `pymysql` 导出结构+数据+视图；默认同时写 sidecar `<backup>.meta.json`（每表行数、行序无关内容摘要、sha256、源库名、字符集/排序规则、耗时）；输出不包含 `CREATE DATABASE`/`USE`，可恢复到任意库 |
| `restore-mysql` | 必填 `--backup/--source-db/--target-db`；恢复前校验备份 sha256 与元数据源库；**默认拒绝 `target-db == source-db`**（或等于元数据内嵌源库），除非 `--allow-same-db`；拒绝系统库；目标库已存在默认拒绝，`--recreate` 才会 `DROP DATABASE` 后重建；优先 `mysql` 客户端导入，否则 `pymysql` 逐语句导入；恢复后逐表校验类型/行数/内容摘要并输出 `table_verification` |
| `backup-sqlite` | 以只读 URI（`mode=ro`）打开源库，用 `sqlite3.Connection.backup()` 在线备份；先写临时文件、`integrity_check` 通过后原子替换；输出大小/sha256/每表行数/耗时 + sidecar meta |
| `restore-sqlite` | 先复制到目标同目录暂存文件 → `PRAGMA integrity_check` → 与 meta 逐表行数对比 → 全部通过才原子替换目标；备份 sha256 不一致/行数不一致时目标不被修改；默认拒绝覆盖生产状态库路径（`data/chatbi.sqlite` 及 `settings.STATE_DB`），除非 `--allow-overwrite-prod`；目标已存在需 `--overwrite` |
| `snapshot-qdrant` | 读取 collection 信息（点数/维度/距离）与抽样 payload，调用 Qdrant `POST /collections/{c}/snapshots?wait=true` 创建快照并下载到本地，写 sidecar meta（含点数、维度、距离、sha256、抽样点） |
| `restore-qdrant` | 校验快照 sha256；目标 collection 已存在默认拒绝（`--overwrite` 先删再恢复）；multipart 上传快照（`snapshots/upload?priority=snapshot&wait=true`）；核对点数/维度/距离/状态并 retrieve 抽样点逐项比对 payload 与向量维度 |

密码处理：不打印密码；`mysql`/`mysqldump` 密码通过环境变量 `MYSQL_PWD` 传入，不出现在命令行参数中（离线测试已断言）。

## 3. 真实演练命令（PowerShell，仓库根目录执行）

```powershell
$ev = 'eval_reports\deploy_acceptance\drill_backup_restore_20261222'
New-Item -ItemType Directory -Force -Path $ev | Out-Null

# --- MySQL：真实备份 -> 临时库恢复 -> 护栏 -> 清理 ---
python scripts/backup_restore.py backup-mysql --source-db finance_chatbi `
  --output "$ev\finance_chatbi_backup_20261222.sql" `
  --json-out "$ev\mysql_backup_summary.json" --timeout 600

python scripts/backup_restore.py restore-mysql `
  --backup "$ev\finance_chatbi_backup_20261222.sql" `
  --source-db finance_chatbi --target-db chatbi_restore_drill_20261222_152206 `
  --json-out "$ev\mysql_restore_summary.json" --timeout 600

# 护栏：同名生产库（预期退出码 2）
python scripts/backup_restore.py restore-mysql --backup "$ev\finance_chatbi_backup_20261222.sql" `
  --source-db finance_chatbi --target-db finance_chatbi
# 护栏：目标库已存在（预期退出码 2）
python scripts/backup_restore.py restore-mysql --backup "$ev\finance_chatbi_backup_20261222.sql" `
  --source-db finance_chatbi --target-db chatbi_restore_drill_20261222_152206

# 临时库清理（只 DROP 本次演练临时库；结果见 mysql_cleanup.json）
# DROP DATABASE `chatbi_restore_drill_20261222_152206`;

# --- MySQL pymysql 回退路径（验证无 mysqldump 时可用；临时文件已删除，仅保留摘要 JSON） ---
python scripts/backup_restore.py backup-mysql --method python --overwrite --source-db finance_chatbi `
  --output "$ev\_fallback_backup.sql" --json-out "$ev\mysql_backup_pymysql_fallback_summary.json"
python scripts/backup_restore.py restore-mysql --method python --backup "$ev\_fallback_backup.sql" `
  --source-db finance_chatbi --target-db chatbi_restore_drill_py_<ts> `
  --json-out "$ev\mysql_restore_pymysql_fallback_summary.json"
# 校验通过后 DROP 临时库并删除 _fallback_backup.sql（均已完成）

# --- SQLite：真实在线备份 -> 恢复临时路径 -> 校验 -> 清理大文件 ---
python scripts/backup_restore.py backup-sqlite --source data\chatbi.sqlite `
  --output "$ev\_work\chatbi_backup.sqlite" --json-out "$ev\sqlite_backup_summary.json"
python scripts/backup_restore.py restore-sqlite --backup "$ev\_work\chatbi_backup.sqlite" `
  --target "$ev\_work\chatbi_restore_check.sqlite" --json-out "$ev\sqlite_restore_summary.json"
# 护栏：覆盖生产状态库（预期退出码 2）
python scripts/backup_restore.py restore-sqlite --backup "$ev\_work\chatbi_backup.sqlite" `
  --target data\chatbi.sqlite --overwrite
# 随后删除 _work 下 34.5MB 备份/恢复文件（记录见 sqlite_cleanup.json）

# --- Qdrant：命名卷源容器 -> 灌入 131 点 -> 导出快照 -> 删除源 -> 新卷新容器恢复 -> 清理 ---
docker volume create chatbi-qdrant-drill-src-vol
docker run -d --name chatbi-qdrant-drill-src `
  --publish 127.0.0.1:16333:6333 --publish 127.0.0.1:16334:6334 `
  --volume chatbi-qdrant-drill-src-vol:/qdrant qdrant/qdrant:latest
# 只读复制 rag_index_qdrant/qdrant_data（忽略被旧服务锁定的 .lock）到 _work/qdrant_prod_copy，
# 用 qdrant-client 读取 131 点（1024 维/Euclid）并 upsert 到 127.0.0.1:16333（见 qdrant_populate_summary.json）
python scripts/backup_restore.py snapshot-qdrant --url http://127.0.0.1:16333 `
  --collection chatbi_kb_475fc34f `
  --output "$ev\qdrant_snapshot_chatbi_kb_475fc34f_20261222.snapshot" `
  --json-out "$ev\qdrant_snapshot_summary.json"
docker rm -f chatbi-qdrant-drill-src
docker volume create chatbi-qdrant-drill-dst-vol
docker run -d --name chatbi-qdrant-drill-dst `
  --publish 127.0.0.1:16333:6333 --publish 127.0.0.1:16334:6334 `
  --volume chatbi-qdrant-drill-dst-vol:/qdrant qdrant/qdrant:latest
python scripts/backup_restore.py restore-qdrant --url http://127.0.0.1:16333 `
  --snapshot "$ev\qdrant_snapshot_chatbi_kb_475fc34f_20261222.snapshot" `
  --json-out "$ev\qdrant_restore_summary.json"
# 护栏：目标 collection 已存在（预期退出码 2）
python scripts/backup_restore.py restore-qdrant --url http://127.0.0.1:16333 `
  --snapshot "$ev\qdrant_snapshot_chatbi_kb_475fc34f_20261222.snapshot"
# 清理：docker rm -f chatbi-qdrant-drill-dst; docker volume rm chatbi-qdrant-drill-src-vol chatbi-qdrant-drill-dst-vol
```

## 4. MySQL 演练详情

### 4.1 备份

- 源：`127.0.0.1:3306` / MySQL 8.4.9 / `finance_chatbi`（`utf8mb4` / `utf8mb4_0900_ai_ci`）
- 方式：`mysqldump Ver 8.4.9`（自动探测到 `C:\Program Files\MySQL\MySQL Server 8.4\bin\mysqldump.exe`）
- 表对象统计：35 张基础表 + 3 个视图 = 38 个对象；合计 23283 行（含 3 个视图行）；备份 SQL 2,134,167 字节
- 耗时 0.903 s（含一致性快照内逐表行数/内容摘要扫描、mysqldump 导出、sha256 计算）
- 备份文件：`finance_chatbi_backup_20261222.sql`，sha256 `2cde926639806e7484839ba13f2f24cf8550f11f0df06cf0479bb3862d0b5856`
- 一致性说明：脚本在 `REPEATABLE READ` + `START TRANSACTION WITH CONSISTENT SNAPSHOT` 内采集元数据；`mysqldump` 自身使用 `--single-transaction` 对 InnoDB 取一致性快照；本轮备份时数据静态，元数据与恢复结果完全一致。

### 4.2 恢复到临时库与逐表校验

- 目标库：`chatbi_restore_drill_20261222_152206`（按备份 meta 的 `utf8mb4` / `utf8mb4_0900_ai_ci` 新建）
- 方式：`mysql` 客户端导入（`--default-character-set=utf8mb4`），导入前校验备份 sha256 通过
- 耗时 2.764 s（建库 + 导入 + 逐表行数/内容摘要校验）；结果 `ok=true`，`tables_expected=38`、`tables_restored=38`、`rows_expected_total=23283`、`rows_restored_total=23283`、`missing_tables=[]`、`extra_tables=[]`、`mismatched_tables=[]`

关键表（完整 38 项见 `mysql_restore_summary.json` 的 `table_verification`）：

| 表/视图 | 类型 | 备份行数 | 恢复行数 | 行数一致 | 内容摘要一致 |
|---|---|---:|---:|---|---|
| `contract_tb` | BASE TABLE | 100 | 100 | 是 | 是（`558fe6c9…`） |
| `pub_contract_agency_year_tb` | BASE TABLE | 951 | 951 | 是 | 是（`f3385abc…`） |
| `pub_contract_naics_year_tb` | BASE TABLE | 10000 | 10000 | 是 | 是 |
| `pub_fsds_tag_year_tb` | BASE TABLE | 10000 | 10000 | 是 | 是 |
| `pub_contract_state_year_tb` | BASE TABLE | 1689 | 1689 | 是 | 是 |
| `jobs` | BASE TABLE | 73 | 73 | 是 | 是（`ebbcc61e…`） |
| `review_queue` | BASE TABLE | 1 | 1 | 是 | 是（`ea195c50…`） |
| `review_events` | BASE TABLE | 1 | 1 | 是 | 是 |
| `audit` | BASE TABLE | 39 | 39 | 是 | 是 |
| `query_log` | BASE TABLE | 73 | 73 | 是 | 是 |
| `v_contract_balance` | VIEW | 8 | 8 | 是 | 是 |
| `v_contract_payment_summary` | VIEW | 8 | 8 | 是 | 是 |
| `v_contract_txn_summary` | VIEW | 15 | 15 | 是 | 是 |

内容摘要口径：对每行按列值类型编码后求 sha256，再对所有行哈希做异或并与行数合成摘要，与物理行序无关；恢复后对目标库重新扫描计算并逐表比对。

### 4.3 `pymysql` 回退路径

- 备份：`--method python`，2,157,819 字节、sha256 `46196006d3efba46eea845b874e2914a9b1133a4181517739c508668e13652eb`、耗时 0.721 s、35 表 / 23283 行
- 恢复：`--method python` 逐语句导入，耗时 3.163 s，38/38、23283/23283、行数与摘要全部一致
- 演练中发现并修复的两个回退路径缺陷（已加入离线单测）：
  1. `pymysql cursor.execute(stmt, ())` 会把 DDL/注释中的 `%` 当格式化占位符 → 改为无参 `execute(stmt)`；
  2. 备份/恢复 `DATETIME(6)` 微秒精度丢失（`strftime` 截断）→ 补 `.ffffff`，6 张带微秒时间列的表摘要恢复一致；
  3. 视图按字母序导出时 `v_contract_balance` 早于其依赖 `v_contract_payment_summary` 导致建视图失败 → 按 `information_schema.VIEWS` 定义做依赖排序（被依赖视图先建）。
- 第一次失败时脚本自动清理了本次新建的半成品临时库（`leftover_dbs=()` 已验证），未留下脏库。

### 4.4 护栏与清理

- 同名源库保护：`restore-mysql --source-db finance_chatbi --target-db finance_chatbi` → 退出码 2，提示追加 `--allow-same-db --recreate`（证据 `mysql_guard_same_db.txt`）
- 已存在目标库保护：对 `chatbi_restore_drill_20261222_152206` 再次恢复未加 `--recreate` → 退出码 2（证据 `mysql_guard_existing_target.txt`）
- 清理：`DROP DATABASE` 临时库后 `information_schema.SCHEMATA` 中 `chatbi_restore_drill_*` 为 0 个；`finance_chatbi` 仍 38 个对象、关键表行数保持 100/951/73/1/39/73/1（证据 `mysql_cleanup.json`）
- 本轮未执行 `--allow-same-db --recreate` 的生产原地回滚；该路径会 `DROP DATABASE`，须停服并在维护窗口人工确认后使用

## 5. SQLite 演练详情

- 源库：`data/chatbi.sqlite`（34,140,160 字节；WAL 模式，`-wal` 4,148,872 字节、`-shm` 32,768 字节；8000 端口旧服务 PID 54808 正在使用）
- 备份方式：`sqlite3.Connection.backup()`，源连接 `file:///...?mode=ro`；演练时旧服务与 WAL 未被停止/修改
- 备份结果：34,521,088 字节；sha256 `42dff2298373395d5b57189374e81cce20c7df274c1f6fcda0ab3f65546c2324`；耗时 0.318 s；`integrity_check=ok`；SQLite 3.50.4
- 恢复结果：恢复到临时路径 `_work/chatbi_restore_check.sqlite`，34,521,088 字节；sha256 校验通过；`integrity_check=ok`；8/8 表行数一致；耗时 0.310 s
- 源文件保护：演练前后 `data/chatbi.sqlite` 大小 34,140,160 / mtime `14:53:36`，`-wal` 4,148,872 / `15:09:39`，`-shm` 32,768 / `12:14:19`，均未变化
- 生产路径护栏：`restore-sqlite --target data/chatbi.sqlite --overwrite` 未加 `--allow-overwrite-prod` → 退出码 2（证据 `sqlite_guard_prod_path.txt`）
- 表行数核对：

| 表 | 备份行数 | 恢复行数 | 结果 |
|---|---:|---:|---|
| `audit` | 172 | 172 | ok |
| `checkpoints` | 13461 | 13461 | ok |
| `feedback` | 1 | 1 | ok |
| `jobs` | 174 | 174 | ok |
| `query_log` | 88 | 88 | ok |
| `review_events` | 9 | 9 | ok |
| `review_queue` | 8 | 8 | ok |
| `writes` | 32088 | 32088 | ok |
| 合计 | 46001 | 46001 | 8/8 一致 |

> 大文件清理：备份与恢复临时文件各约 34.5 MB，属于大二进制，演练完成后已删除（`sqlite_cleanup.json` 记录文件名/大小），证据目录仅保留包含 sha256、大小、逐表行数、完整性结论的 JSON 摘要；按第 3 节命令可随时重新生成。

## 6. Qdrant 快照恢复演练详情

### 6.1 源容器与数据准备

- 镜像：`qdrant/qdrant:latest`（服务端返回版本 `1.21.0`，与已有 Qdrant 验收报告一致；镜像已缓存，无需联网拉取）
- 源容器：`chatbi-qdrant-drill-src`，端口 `127.0.0.1:16333->6333`、`127.0.0.1:16334->6334`，挂载命名卷 `chatbi-qdrant-drill-src-vol:/qdrant`
- 数据准备：只读复制 `rag_index_qdrant/qdrant_data` 到证据目录 `_work/qdrant_prod_copy`（生产本地索引 `.lock` 被旧服务进程锁定，复制时忽略 `.lock`，未打开/修改生产目录）；用 `qdrant-client` 从副本读取 `chatbi_kb_475fc34f` 的 131 个点及其 1024 维向量/Euclid/payload，再 upsert 到源容器
- 灌入核对：生产 manifest `count=131`、`embed_dim=1024`、`embed_model=bge-m3`、`corpus_hash=d06e8c014f55f4a9`；本地 scroll 131 点、dim 1024；源容器 upsert 131 点后 `points_count=131`、dim 1024、Euclid、status green，耗时 1.184 s（证据 `qdrant_populate_summary.json`）
- 说明：本演练验证的是**快照导出/恢复链路**；从语料重新嵌入建索引的链路已由 `docs/deploy_acceptance_qdrant_server.md` 覆盖

### 6.2 快照导出

命令：`snapshot-qdrant --url http://127.0.0.1:16333 --collection chatbi_kb_475fc34f --output ...`

- 快照名：`chatbi_kb_475fc34f-4196750434108981-2026-12-22-07-25-25-0.snapshot`
- 服务端返回 size 1,564,672；下载文件 1,564,672 字节
- 文件 sha256 `bf2a4843da21f6baf1248367c903b6b615cc80b875f387fe11eddfd0eb2f70c5` 与服务端 `checksum` 完全一致
- 导出耗时 0.322 s；meta 记录 points=131、dim=1024、distance=Euclid、抽样 5 个 point 的完整 payload

### 6.3 第二容器/新卷恢复与核对

- 源容器已删除（`chatbi-qdrant-drill-src`），新建命名卷 `chatbi-qdrant-drill-dst-vol` 与容器 `chatbi-qdrant-drill-dst`（同 16333/16334）；初始 `GET /collections` 返回空集合（`qdrant_dst_initial_collections.json`）
- 恢复命令：`restore-qdrant --url http://127.0.0.1:16333 --snapshot ...`；上传接口返回 `upload_result=true`，耗时 0.485 s
- 核对结果（证据 `qdrant_restore_summary.json`、`qdrant_dst_collection_info_after_restore.json`）：
  - `points_count=131`（期望 131）✓
  - `vector_dim=1024`（期望 1024）✓
  - `distance=Euclid`（期望 Euclid）✓
  - `status=green` ✓
  - 快照 sha256 校验通过 ✓
  - 抽查 5 个 point，payload 全等 + 向量维度 1024 全对 ✓：

| point id | chunk_id | topic | payload 一致 | 向量维度 |
|---|---|---|---|---|
| `016c623e-e799-5660-9a11-b77bfca9dd52` | `chk_0f4719a2199ac403` | 项目前期 | 是 | 1024 |
| `03973c1f-7823-5740-b9c7-78f561516a3d` | `chk_9ef2ddabdf433d2f` | 项目智能助理 | 是 | 1024 |
| `03b6a306-43de-59bd-ba53-22ae9eef899d` | `chk_c251d5ae04c174c1` | 收款 | 是 | 1024 |
| `088343f1-9a62-5fca-9eb5-c1f3668d926f` | `chk_6ea7f8744dea2e56` | 项目立项 | 是 | 1024 |
| `089e4772-2063-5c61-bb6a-e6109ce9d55c` | `chk_27dd5c4aa3977f5e` | 项目立项 | 是 | 1024 |

- 覆盖护栏：目标 collection 已存在时再次 `restore-qdrant` 未加 `--overwrite` → 退出码 2（证据 `qdrant_guard_existing_collection.txt`），原 collection 保持 131 点不变
- 清理：`docker rm -f chatbi-qdrant-drill-dst`、`docker volume rm chatbi-qdrant-drill-src-vol chatbi-qdrant-drill-dst-vol`、删除证据目录 `_work`；校验无残留演练容器/卷、16333/16334 未监听、8000 仍由 PID 54808 监听（证据 `qdrant_cleanup.json`）

## 7. RPO / RTO 说明

| 维度 | 本轮实测 / 结论 |
|---|---|
| MySQL RPO | 逻辑全量备份点：`mysqldump --single-transaction` 的 InnoDB 一致性快照时刻；未接 binlog/PITR，RPO = 距最近一次成功备份的时间（本轮备份耗时 0.903 s，数据量 2.13 MB / 23283 行）。未配置自动定时备份前，实际 RPO 取决于人工执行频率 |
| MySQL RTO | 本轮本机实测恢复+逐表校验 2.764 s（备份 2.13 MB SQL，SSD 本机，无网络传输）；**未包含**应用重启、外部依赖就绪与 `deploy_smoke.py` 业务冒烟，生产级 RTO 未测 |
| SQLite RPO/RTO | 备份点 = `backup()` 完成时刻（在线 0.318 s，不阻塞旧服务）；恢复+完整性/行数校验 0.310 s；备份 34.5 MB。恢复后需停止旧服务替换文件并重启应用（未在演练中执行） |
| Qdrant RPO/RTO | 备份点 = 快照创建时刻（0.322 s，快照 1.56 MB / 131 点）；恢复到全新容器/卷 0.485 s；未计容器启动约 3 s 与镜像准备时间。生产规模（更大点数/多 collection）RTO 未测 |
| 联合恢复 | 本轮三类数据分别独立验证；未做“生产停服 → 同时恢复 MySQL/SQLite/Qdrant → 启动服务 → 全链路回归”的总演练 |

## 8. 证据文件清单（`eval_reports/deploy_acceptance/drill_backup_restore_20261222/`）

| 文件 | 内容 |
|---|---|
| `finance_chatbi_backup_20261222.sql` | MySQL 全量备份（结构+数据+视图，2,134,167 字节；不含 `.env`/密钥；仅 CHATBI 库表数据）；**大体积备份原文本地保留、不入 Git**，sha256 见 sidecar，可用 `scripts/backup_restore.py` 重新生成 |
| `finance_chatbi_backup_20261222.sql.meta.json` | 上述备份的 sidecar：38 对象逐表行数/内容摘要、源库名、字符集、sha256、耗时 |
| `mysql_backup_summary.json` | `backup-mysql` 输出摘要 |
| `mysql_restore_summary.json` | `restore-mysql` 结果：38/38、23283/23283、逐表行数与摘要校验明细 |
| `mysql_guard_same_db.txt` | 同名源库恢复护栏真实输出（退出码 2） |
| `mysql_guard_existing_target.txt` | 已存在目标库恢复护栏真实输出（退出码 2） |
| `mysql_cleanup.json` | 临时库 DROP 结果、剩余数据库列表、源库关键表行数 |
| `mysql_backup_pymysql_fallback_summary.json` | `pymysql` 回退备份摘要 |
| `mysql_restore_pymysql_fallback_summary.json` | `pymysql` 回退恢复+逐表校验摘要 |
| `sqlite_backup_summary.json` | SQLite 在线备份摘要（sha256/大小/8 表行数/耗时） |
| `sqlite_restore_summary.json` | SQLite 临时恢复摘要（integrity/行数/sha 校验/逐表明细） |
| `sqlite_guard_prod_path.txt` | SQLite 生产路径覆盖护栏真实输出（退出码 2） |
| `sqlite_cleanup.json` | 大文件清理记录与源库 stat 核对 |
| `qdrant_populate_summary.json` | 源容器灌入 131 点（来自生产本地索引副本）的核对摘要 |
| `qdrant_src_container_status.txt` / `qdrant_src_mounts.json` | 源容器状态与命名卷挂载 |
| `qdrant_src_removed.txt` | 源容器删除输出 |
| `qdrant_snapshot_chatbi_kb_475fc34f_20261222.snapshot` | 真实 Qdrant 快照文件（1,564,672 字节） |
| `qdrant_snapshot_chatbi_kb_475fc34f_20261222.snapshot.meta.json` | 快照 sidecar（点数/维度/距离/sha256/5 个抽样点 payload） |
| `qdrant_snapshot_summary.json` | `snapshot-qdrant` 输出摘要 |
| `qdrant_dst_initial_collections.json` / `qdrant_dst_container_status.txt` / `qdrant_dst_mounts.json` | 恢复目标容器初始状态（空集合、命名卷） |
| `qdrant_restore_summary.json` | `restore-qdrant` 结果（131/131、1024/1024、抽样比对） |
| `qdrant_dst_collection_info_after_restore.json` | 恢复后直接 GET collection 的原始响应 |
| `qdrant_guard_existing_collection.txt` | Qdrant 已存在 collection 覆盖护栏真实输出（退出码 2） |
| `qdrant_cleanup.json` | Qdrant 容器/卷清理、端口释放与 8000 服务存活核对 |

## 9. 风险与未做项

1. **未接自动定时备份/轮转**：工具可手工执行，但未接入 Windows 任务计划/调度，也未做备份保留策略、过期清理与失败告警；实际 RPO 取决于人工频率。
2. **未做异地存储与加密**：MySQL dump、SQLite 备份、Qdrant 快照均为明文本地文件，未上传对象存储/异地，也未做传输加密与静态加密；证据目录中的 SQL dump 与 Qdrant 快照包含业务/知识库数据（已扫描确认不含 `.env` 密钥、`OPENAI_API_KEY`、`DB_PASSWORD` 等），生产环境应限制访问权限并加密。
3. **无增量/PITR**：只有全量逻辑备份；MySQL 未启用 binlog 归档恢复、未做主从/热备；Qdrant 仅单 collection 快照，无增量或集群快照验证。
4. **生产级 RTO 未测**：本轮为本机小数据量（MySQL 2.13 MB / 23k 行；SQLite 34.5 MB；Qdrant 131 点）演练，未测大数据量、跨机网络、冷启动、多 worker 争用、应用重启与 `deploy_smoke.py` 全链路回归；联合恢复顺序未演练。
5. **MySQL 生产原地回滚未真实执行**：`--allow-same-db --recreate` 仅通过离线单测与护栏验证，真实执行会 `DROP DATABASE` 并用备份重建；必须停服、确认备份 sha256 与维护窗口后人工执行。
6. **MySQL 元数据与 dump 快照的并发窗口**：`mysqldump` 自身是一致性快照，但 sidecar 行数/摘要在另一条一致性快照事务中采集；若备份期间存在并发写入，两者可能不一致并导致恢复校验失败。本轮数据静态未触发；有写入时应停写窗口执行或改用 `--method python`（数据与元数据同一事务）；本次也未验证“备份期间并发写入”场景。
7. **视图 DEFINER / 权限**：`mysqldump` 导出的视图带 `DEFINER=root@localhost`，恢复账号需具备相应权限；`pymysql` 回退路径已剥离 DEFINER 并去掉源库限定，但目标账号需有 CREATE VIEW 权限。本轮统一使用 root。
8. **SQLite 原路径回滚未执行**：`--allow-overwrite-prod` 仅验证护栏拒绝；真实覆盖需停 8000 服务后替换并重启（会产生短暂不可用）。
9. **Qdrant 恢复使用 API 上传**：未验证集群/分布式、API Key 鉴权开启场景，也未验证目标已有 collection 时 `--overwrite` 的真实删除恢复路径（本轮只验证默认拒绝护栏）。
10. **备份文件一致性校验范围**：工具校验 sha256、逐表行数/内容摘要、SQLite `integrity_check`、Qdrant 点数/维度/抽样 payload；不替代应用级业务查询回归与权限/接口冒烟。
11. **大文件证据策略**：SQLite 备份/恢复临时文件（各 34.5 MB）已删除、仅留摘要；若审计要求保留原始 SQLite 备份文件，需按第 3 节命令重新生成并另行存放。

## 10. 离线单测覆盖（`tests/test_backup_restore.py`）

命令：`python -m pytest tests/test_backup_restore.py -q -p no:warnings` → `19 passed`

- 通用：sha256/file_info/同路径判断；SQL 字面量（含微秒时间、负 TIME、转义）；SQL 语句切分（引号/注释/`DELIMITER`）；视图依赖排序
- 对比逻辑：逐表行数对比（一致/缺失/多余/不一致/无参照）、MySQL 元数据对比（类型/行数/摘要）
- SQLite：WAL 活跃连接下在线备份、含空格/中文路径、备份/恢复往返、完整性校验、覆盖保护、生产路径保护、sha256 篡改、meta 行数不一致不落盘、损坏备份、CLI 退出码与 `--json-out`
- MySQL 离线：系统库/非法库名拒绝、同名源库保护（含元数据源库二次保护）、备份 sha256 不一致在连库前失败、客户端命令不含密码且使用 `MYSQL_PWD` 环境变量
- Qdrant 离线：manifest collection 读取、向量参数解析、非法 collection/空 URL 护栏、快照元数据 sha256 篡改在联网前失败
