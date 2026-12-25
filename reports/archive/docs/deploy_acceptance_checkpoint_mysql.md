# CHATBI API 多实例共享 LangGraph 检查点（MySQL）部署验收记录

- 验收日期：2026-12-22（Asia/Shanghai）
- 仓库：`C:\Users\26647\Desktop\CHATBI-github`
- 目标：解决 API 多进程/多副本下会话检查点无法共享的问题：`graph.py::_make_checkpointer()` 原先固定使用 `langgraph.checkpoint.sqlite.SqliteSaver`（本地 `STATE_DB` 单文件），多 worker/多副本各自读写本地文件，同一 `thread_id` 的多轮会话无法跨实例延续。
- 边界遵守：仅新增 `checkpoint_store.py`、`sql/checkpoint_tables_mysql.sql`、`tests/test_checkpoint_shared_mysql.py`、本验收文档，最小修改 `settings.py` / `graph.py`；未改 `server.py`、`state_store.py`、deploy 文档/模板、其它测试、`.env`；未触碰 8000 端口旧进程（PID 54808）；未在 `finance_chatbi` 创建/修改任何表（真实 MySQL 验证全部使用临时库并在结束时 drop）。

---

## 1. 结论速览

| 项目 | 结果 |
|---|---|
| 离线单测 `tests/test_checkpoint_shared_mysql.py` | **通过**：8 passed |
| 现有相关离线回归 `test_server_api.py` + `test_server_queue_mysql.py` | **通过**：20 passed |
| `test_state_mysql_backend.py`（settings 改动后回归） | **通过**：10 passed, 1 skipped（`CHATBI_TEST_MYSQL` 真实库用例按环境跳过） |
| 新版 checkpointer 接口约定 | langgraph 1.2.11 / langgraph-checkpoint 4.4.1 / langgraph-checkpoint-sqlite 3.2.0；按 `BaseCheckpointSaver` 实现 `put` / `get_tuple` / `list` / `put_writes` / `delete_thread` |
| 真实 MySQL 临时库建表 + Saver 层跨进程读取 | **通过**：两实例/两进程一致，断言 PASS |
| 真实 MySQL 临时库最小 `StateGraph`（`CHATBI_CHECKPOINT_BACKEND=mysql`）跨进程续写 | **通过**：进程 1 写 2 次，进程 2 新实例读到历史并续写，历史 9 条，断言 PASS |
| 临时库清理 | **通过**：`DROP DATABASE IF EXISTS` 后 `SHOW DATABASES LIKE` 为空 |
| 多副本并发压测 / 旧 SQLite 历史迁移 | **未做**，见第 6 节局限 |

---

## 2. 背景与实现

### 2.1 问题

`graph.py` 中 `build_graph()` 通过 `_make_checkpointer()` 取 checkpointer。旧实现：

- 默认 `SqliteSaver` 连接 `STATE_DB`（默认 `data/chatbi.sqlite`）；
- SQLite 初始化失败时回退 `MemorySaver`。

单进程单实例可用，但 API 多 worker / 多副本时：
- 每个进程持有各自的 SQLite 文件或内存 saver，同一 `thread_id` 的检查点无法共享；
- 负载均衡把同一会话请求落到不同副本时，会表现为“多轮记忆丢失/重新开始”。

`state_store.py` 已有 `CHATBI_STATE_BACKEND=mysql` 共享任务/审核/审计状态，但 LangGraph 检查点仍是独立后端。本次补齐检查点的 MySQL 共享实现。

### 2.2 新增文件

| 文件 | 说明 |
|---|---|
| `checkpoint_store.py` | `MySQLCheckpointSaver`：按 langgraph 1.x `BaseCheckpointSaver` 约定实现 MySQL 持久化检查点；内嵌与 SQL 文件一致的幂等 DDL；线程本地连接复用；自动建表 |
| `sql/checkpoint_tables_mysql.sql` | 供 DBA 预置/审计的幂等 DDL（`CREATE TABLE IF NOT EXISTS`，只新增表，不改旧表） |
| `tests/test_checkpoint_shared_mysql.py` | 离线单测（sqlite 内存库模拟共享 MySQL 服务 + pymysql 兼容游标） |
| `docs/deploy_acceptance_checkpoint_mysql.md` | 本验收记录 |

### 2.3 最小修改

- `settings.py`：新增
  ```python
  # 会话检查点后端：sqlite（默认，兼容旧行为）/ mysql（多进程/多副本共享 LangGraph 检查点）
  CHECKPOINT_BACKEND = os.getenv('CHATBI_CHECKPOINT_BACKEND', 'sqlite').strip().lower()
  ```
- `graph.py`：只改 `_make_checkpointer()`：
  - `sqlite`（默认）：保持旧逻辑（`SqliteSaver`，异常时回退 `MemorySaver`）；
  - `mysql`：`from checkpoint_store import MySQLCheckpointSaver` 并实例化；**初始化/建表失败直接抛 `RuntimeError`，不静默回退 MemorySaver**（避免多副本会话不一致、重启丢会话）；
  - 其它值：抛 `ValueError`，尽早暴露配置拼写错误（如 `mysq`）。

未改 `graph.py` 其它行；`graph.py` 通过已导入的 `settings` 模块读取 `settings.CHECKPOINT_BACKEND`，无需改顶层 import 行。

### 2.4 实现要点（对齐 langgraph 1.x / 4.4.1）

- **序列化**：复用基类 `BaseCheckpointSaver.__init__(serde=...)`（默认 `JsonPlusSerializer`，基类通过 `maybe_add_typed_methods` 提供 `dumps_typed` / `loads_typed`）。检查点、metadata、写入 value 均按 `(type, blob)` 存 `LONGBLOB`；metadata 为 UTF-8 JSON 字节，读取时 `json.loads`。
- **版本号**：`get_next_version` 与 `SqliteSaver` 一致返回单调递增字符串版本（`%032d.%016f`），兼容既有检查点语义。
- **方法**：
  - `put`：`INSERT ... ON DUPLICATE KEY UPDATE` 幂等写入检查点；返回 LangGraph 约定的 config；
  - `get_tuple`：按 `checkpoint_id` 精确取或取该 `(thread_id, checkpoint_ns)` 最新一条，并加载 pending writes；`pending_writes` 按 `writes_sort_key(task_path, task_id, idx)` 排序（与 SqliteSaver 一致）；
  - `list`：支持 `config` / `before` / `limit` / metadata `filter`；`filter` 在 Python 侧对 metadata 过滤，带 filter 时先过滤再截断 `limit`（避免 SQL 侧提前截断漏结果）；
  - `put_writes`：普通写入重复主键保留首次写入（`ON DUPLICATE KEY UPDATE idx=VALUES(idx)`，等价 SQLite `INSERT OR IGNORE`，但不使用 `INSERT IGNORE` 以免吞掉其它数据错误）；全为特殊写入（`__error__` / `__interrupt__` / `__resume__` / `__scheduled__`）时覆盖更新（等价 SQLite `INSERT OR REPLACE`）；
  - `delete_thread`：同时删除 `checkpoint_writes` 与 `checkpoints` 中该 `thread_id` 的行。
- **连接**：`pymysql.connect(**settings.DB)`（可用构造参数 `db` / `connect` 覆盖，供临时库或测试注入）；每线程本地缓存一条连接，每次取用前 `ping(reconnect=True)`，失联重建；遇到 `OperationalError` / `InterfaceError` 时丢弃该连接待下次重建；`import checkpoint_store` 不建连。
- **事务/快照**：每次读写结束显式 `commit`（读也 commit），避免 InnoDB 默认 REPEATABLE READ 下线程复用连接停留在旧事务快照，读不到其它实例新写入的检查点。
- **自动建表**：构造时执行 `setup()`（同一套内嵌 DDL，幂等）；失败包装为 `RuntimeError`，错误信息包含 `host/port/db`。

---

## 3. 表结构

```sql
CREATE TABLE IF NOT EXISTS checkpoints (
    thread_id VARCHAR(191) NOT NULL,
    checkpoint_ns VARCHAR(255) NOT NULL DEFAULT '',
    checkpoint_id VARCHAR(128) NOT NULL,
    parent_checkpoint_id VARCHAR(128) NULL,
    `type` VARCHAR(32) NULL,
    `checkpoint` LONGBLOB NULL,
    `metadata` LONGBLOB NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS checkpoint_writes (
    thread_id VARCHAR(191) NOT NULL,
    checkpoint_ns VARCHAR(255) NOT NULL DEFAULT '',
    checkpoint_id VARCHAR(128) NOT NULL,
    task_id VARCHAR(128) NOT NULL,
    task_path VARCHAR(512) NOT NULL DEFAULT '',
    idx INT NOT NULL,
    channel VARCHAR(255) NOT NULL,
    `type` VARCHAR(32) NULL,
    `value` LONGBLOB NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
```

关键点：
- 表名按约定为 `checkpoints` 与 `checkpoint_writes`（SQLite 的 `writes` 表名不沿用，避免和业务/状态库命名混淆）；只新增表，不触碰 `finance_chatbi` 原有业务表/状态表。
- 主键与 langgraph 约定一致：检查点 `(thread_id, checkpoint_ns, checkpoint_id)`；写入 `(thread_id, checkpoint_ns, checkpoint_id, task_id, idx)`。
- 字段长度按 InnoDB 默认 utf8mb4（4 字节/字符，主键索引上限 3072 字节）设计：`checkpoint_writes` 主键 191+255+128+128=702 字符（2808 字节）+ `idx` 4 字节 < 3072。当前 CHATBI 的 `thread_id`（会话 UUID/短 ID）与 `checkpoint_id`（uuid6，36 字符）均远小于上限。
- `checkpoint` / `metadata` / `value` 使用 `LONGBLOB`（检查点整包序列化可能超过 TEXT 64KB 上限）；`created_at` 仅作诊断/时间排序辅助，业务排序用 `checkpoint_id DESC`（uuid6 单调）。

---

## 4. 配置用法

### 4.1 启用 MySQL 共享检查点

环境变量（`.env` 或部署环境注入；**本次验收未改 `.env`**）：

```powershell
$env:CHATBI_CHECKPOINT_BACKEND = 'mysql'
# 典型生产组合：状态库也切 MySQL，多 worker/多副本共享任务/审核/检查点
$env:CHATBI_STATE_BACKEND = 'mysql'
$env:CHATBI_WORKERS = '2'
```

- 不设置或设为 `sqlite`：保持旧行为（`SqliteSaver` + `STATE_DB`，失败回退 `MemorySaver`）。
- 设为 `mysql`：`_make_checkpointer()` 使用 `MySQLCheckpointSaver`，连接 `settings.DB`（`DB_HOST` / `DB_PORT` / `DB_USER` / `DB_PASSWORD` / `DB_NAME`）；该环境变量需在导入 `settings`/启动进程时生效。
- 回滚：把 `CHATBI_CHECKPOINT_BACKEND` 改回 `sqlite`（或移除）并重启即可；MySQL 表可保留，不影响旧路径。

### 4.2 建表

两种方式二选一（DDL 幂等、内容一致）：

1. 自动建表：`MySQLCheckpointSaver()` 初始化时自动执行内嵌 DDL（`CREATE TABLE IF NOT EXISTS`）。要求应用账号在目标库有 `CREATE` 权限；建表/连接失败会抛 `RuntimeError`，`graph._make_checkpointer()` 直接失败（API 启动失败，不会静默回退到 `MemorySaver`）。
2. DBA 预置：在目标库执行 `sql/checkpoint_tables_mysql.sql`；应用账号只需表级 DML 权限即可（`CREATE TABLE IF NOT EXISTS` 仍需可执行，或提前建好表）。

示例：

```powershell
# DBA 预置（示例，按实际 mysql 客户端/库名调整）
mysql -h 127.0.0.1 -P 3306 -u root finance_chatbi < sql\checkpoint_tables_mysql.sql
```

> 说明：真实多副本共享时，**所有副本的 `DB_NAME` 必须指向同一个库**，且 `CHATBI_CHECKPOINT_BACKEND=mysql`；`STATE_BACKEND` 是否同时切 MySQL 不影响检查点共享本身，但生产多实例通常一起切换。

---

## 5. 验收结果

### 5.1 离线单测

命令与结果：

```powershell
python -m pytest tests/test_checkpoint_shared_mysql.py -q -p no:warnings
# ........                                                                [100%]
# 8 passed

python -m pytest tests/test_server_api.py tests/test_server_queue_mysql.py -q -p no:warnings
# ....................                                                    [100%]
# 20 passed

python -m pytest tests/test_state_mysql_backend.py -q -p no:warnings
# ..........s                                                             [100%]
# 10 passed, 1 skipped
```

`tests/test_checkpoint_shared_mysql.py` 共 8 个 `test_` 用例（新增用例会计入 `check_docs.py` 的 AST 统计，README 测试数字由 Supervisor 后续统一更新，本次不改 README）：

1. 默认 `CHECKPOINT_BACKEND == 'sqlite'`（未显式设置 `CHATBI_CHECKPOINT_BACKEND` 时）；
2. `sql/checkpoint_tables_mysql.sql` 与 `checkpoint_store.MYSQL_DDL` 的表/主键/列/引擎/字符集一致；
3. 两个独立 `MySQLCheckpointSaver` 实例共享同一存储：A `put` → B `get_tuple` / 显式历史 / `list`（limit / before / metadata filter）读取一致；连接按实例线程本地复用（仅初始化建连 2 次，后续复用）；
4. `put_writes` 跨实例可读、按 `writes_sort_key(task_path, task_id, idx)` 排序、普通写入重复主键保留首次、特殊写入（`__interrupt__`）覆盖；
5. serde 往返：嵌套 dict/list/中文/布尔/None 与 metadata、写入 value 跨实例一致，且确认按 `(type, BLOB)` 存储；
6. `delete_thread` 跨实例生效且不影响其它 thread；
7. `graph._make_checkpointer()` 在 `sqlite` 下走旧 `SqliteSaver`（monkeypatch `sqlite3.connect`，不触发真实连接），异常时仍回退 `MemorySaver`；
8. `CHATBI_CHECKPOINT_BACKEND=mysql` 时选择 `MySQLCheckpointSaver`；初始化失败抛 `RuntimeError` 而非回退；未知 backend 抛 `ValueError`。

### 5.2 真实 MySQL 验证（临时库）

- 环境：MySQL **8.4.9**，`127.0.0.1:3306`，`root`/空密码；临时库 `chatbi_ckpt_drill_20261222_152016`（utf8mb4）；验证脚本为临时文件，验证后已删除并通过 `DROP DATABASE IF EXISTS` 清理（`SHOW DATABASES LIKE` 结果 `[]`）。
- 未触碰 `finance_chatbi`；未触碰 8000 端口旧进程 PID 54808；未修改 `.env`。

#### 5.2.1 Saver 层跨实例/跨进程读取

父进程用临时库创建 `MySQLCheckpointSaver`（自动建表），写入同一 thread 2 个检查点 + 2 次 `put_writes`（共 3 行写入，其中第二个检查点含 1 条普通写入 + 1 条 `__interrupt__` 特殊写入）；随后另起独立 Python 子进程（`DB_NAME=<临时库>`、`CHATBI_CHECKPOINT_BACKEND=mysql`，默认 `settings.DB` 连接、全新 `MySQLCheckpointSaver` 实例、独立连接）读取。

| 指标 | 实测结果 |
|---|---|
| 自动建表 | 成功，表：`checkpoint_writes`、`checkpoints` |
| 实例初始化（含 DDL 建表） | 196.13 ms（子进程新实例 120.95 ms） |
| 父进程写入（2 检查点 + 2 次 put_writes） | 21.24 ms |
| 父进程直查行数（saver thread） | `checkpoints` 2 行，`checkpoint_writes` 3 行 |
| 存储形态 | `type` 7 字节；检查点 blob 226 / 291 字节；metadata 51 / 49 字节；`created_at` 正常写入 |
| 子进程读取 `get_tuple` + `list` | 4.45 ms（进程整体 wall 949.86 ms，含 Python 启动与 `settings`/`pymysql` 等 import） |
| 读取结果 | 最新 `ckpt-drill-2`，parent=`ckpt-drill-1`；`list_ids=['ckpt-drill-2','ckpt-drill-1']`；pending writes 数 `[2,1]`；中文/嵌套值、metadata(`source/step/drill`)、`__interrupt__` 与普通写入值全部一致 |
| 断言 | **PASS** |

关键返回片段（子进程）：

```json
{
  "checkpoint_id": "ckpt-drill-2",
  "parent_id": "ckpt-drill-1",
  "channel_values": {"answer": "第二条", "nested": {"rows": [1, 2, 3], "ok": false}},
  "metadata": {"source": "loop", "step": 0, "drill": "agent-l"},
  "pending_writes": [["task-2", "__interrupt__", "intr-1"], ["task-2", "answer", "second-write"]],
  "list_ids": ["ckpt-drill-2", "ckpt-drill-1"],
  "list_writes_counts": [2, 1]
}
```

#### 5.2.2 最小 `StateGraph` 走 `CHATBI_CHECKPOINT_BACKEND=mysql` 跨进程续写

最小状态图：`MiniState.items: Annotated[list, add]`，单节点 `append` 每次追加 `"node"`（不调用 LLM/SQL，不依赖业务库）。每个子进程都按 `CHATBI_CHECKPOINT_BACKEND=mysql` + `DB_NAME=<临时库>` 导入 `graph` 并调用 `graph._make_checkpointer()`，确认返回 `MySQLCheckpointSaver` 且 `settings.CHECKPOINT_BACKEND='mysql'`。

| 阶段 | 结果 |
|---|---|
| 进程 1：新实例首次 invoke `{"items":["p1-input"]}` | `['p1-input', 'node']` |
| 进程 1：同 thread 第二次 invoke `{"items":["p1-input-2"]}` | `['p1-input', 'node', 'p1-input-2', 'node']`（读到自身历史并追加） |
| 进程 1 历史 | `get_state_history` 6 条；init 146.12 ms，invoke 总 1288.54 ms（wall 7784.22 ms，含 `graph` 模块 import 约 5s） |
| 进程 2：全新进程 + 全新 `graph._make_checkpointer()` / 新 `MySQLCheckpointSaver` 实例 `get_state` | `before_items=['p1-input', 'node', 'p1-input-2', 'node']`（**跨进程读到了进程 1 的历史**） |
| 进程 2：继续 invoke `{"items":["p2-input"]}` | `after_items=['p1-input', 'node', 'p1-input-2', 'node', 'p2-input', 'node']` |
| 进程 2 历史 | `get_state_history` 9 条（含进程 1 的 6 条 + 进程 2 新增 3 条 checkpoint）；init 114.56 ms，invoke 621.44 ms（wall 6444.15 ms，含 `graph` import） |
| 直查临时库行数 | `drill-graph-thread`：`checkpoints=9`、`checkpoint_writes=9`；`drill-saver-thread`：`checkpoints=2`、`checkpoint_writes=3` |
| 断言 | **PASS**；临时库已 drop，剩余 `[]` |

> 耗时说明：上述 `process_wall_ms` 包含 Windows 子进程启动 + 导入 `graph.py`（约 5s，会构建 ChatOllama 客户端等）；`init_ms`/`invoke_ms` 为 saver 初始化与图调用本身耗时，仅单样本参考，不代表生产压测结论。

---

## 6. 局限与后续事项

1. **未做多副本并发压测**：已验证跨实例/跨进程读写一致，但未做多进程同时写同一 `thread_id` 的并发冲突/死锁/吞吐压测；同一会话并发请求仍应依赖上层队列/锁避免同 thread 并发写（LangGraph 本身也不建议同一 thread 并发跑多个 invoke）。`put`/`put_writes` 为单条/批量 UPSERT，事务粒度为单次调用；高并发下可能出现较晚到达的旧 checkpoint 覆盖/保留策略问题，生产扩容前建议补同 thread 并发压测。
2. **旧 SQLite 检查点不迁移**：切换到 `CHATBI_CHECKPOINT_BACKEND=mysql` 后，MySQL 中从空表开始；既有 `STATE_DB` 里的历史会话检查点不会自动导入（旧数据仍留在原 SQLite 文件，回滚 `sqlite` 仍可读取）。如需迁移历史会话需另行导出/导入脚本。
3. **性能待压测**：本次单样本耗时仅证明功能正确；`list` 的 metadata `filter` 在 Python 侧过滤（未走 SQL JSON 索引），大 thread 历史列表可能较慢；生产大量会话时建议按需只使用 `limit`/`before` 或不带 filter 的常用路径，后续可优化为 SQL JSON 条件。
4. **仅实现同步接口**：未实现 `aget_*` / `aput_*` 等异步方法（基类默认 `NotImplementedError`）；当前 server.py 使用同步 LangGraph 调用，满足现状。`prune` / `copy_thread` / `delete_for_runs` 等管理方法未实现（基类默认抛错），本次只实现任务要求的 `put`/`get_tuple`/`list`/`put_writes`/`delete_thread`。`server.py::_evict_sessions()` 的 `MemorySaver.storage` 淘汰逻辑对 MySQL 无效，生产保留策略需按需要另行清理或调用 `delete_thread`。
5. **字段长度限制**：受 InnoDB 主键索引长度限制，`thread_id` ≤ 191、`checkpoint_ns` ≤ 255、`checkpoint_id` ≤ 128、`task_id` ≤ 128、`task_path` ≤ 512、`channel` ≤ 255（字符数）。当前 CHATBI 不涉及嵌套 subgraph 长 namespace，会话 ID 远小于上限；若未来使用多层嵌套子图导致 `checkpoint_ns` 超长需扩展表结构（改主键方案或缩短命名空间）。
6. **MySQL 版本覆盖**：真实验证仅在 MySQL 8.4.9 完成；SQL 使用 `ON DUPLICATE KEY UPDATE ... VALUES()` 兼容写法（仓库 `state_store.py` 同风格），未在 5.7/8.0 单独实测；8.0.20+ 可能产生 `VALUES()` 弃用 warning（不报错）。生产账号需要建表权限（或 DBA 预先执行 `sql/checkpoint_tables_mysql.sql`）。
7. **连接数**：每个线程持有一条长连接（pymysql 线程本地复用）；API 线程数较多时需确认 MySQL `max_connections` 余量，未做连接池上限压测。
