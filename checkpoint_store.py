# -*- coding: utf-8 -*-
# checkpoint_store.py — LangGraph 检查点 MySQL 持久化（CHATBI_CHECKPOINT_BACKEND=mysql）
# 背景：graph.py 默认用 SqliteSaver（本地单文件），API 多进程/多副本时检查点无法共享；
#       本模块按 langgraph 1.x BaseCheckpointSaver 约定实现 MySQL 后端，多实例读写同一 thread 的历史。
# 设计：pymysql + settings.DB；线程本地复用连接（每次取用 ping 保活，失联重建）；
#       setup() 自动执行与 sql/checkpoint_tables_mysql.sql 一致的幂等 DDL，不在 import 时连接。
from __future__ import annotations

import json
import os
import random
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from typing import Any, cast

import pymysql
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    WRITES_IDX_MAP,
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    PendingWrite,
    SerializerProtocol,
    get_checkpoint_id,
    get_checkpoint_metadata,
    writes_sort_key,
)

import settings

# 与 sql/checkpoint_tables_mysql.sql 保持同一套 DDL（测试会断言两处表/列一致）
MYSQL_DDL = (
    """CREATE TABLE IF NOT EXISTS checkpoints (
    thread_id VARCHAR(191) NOT NULL,
    checkpoint_ns VARCHAR(255) NOT NULL DEFAULT '',
    checkpoint_id VARCHAR(128) NOT NULL,
    parent_checkpoint_id VARCHAR(128) NULL,
    `type` VARCHAR(32) NULL,
    `checkpoint` LONGBLOB NULL,
    `metadata` LONGBLOB NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS checkpoint_writes (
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
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
)

_SELECT_CHECKPOINT = (
    "SELECT thread_id, checkpoint_id, parent_checkpoint_id, `type`, `checkpoint`, `metadata` "
    "FROM checkpoints"
)
_SELECT_CHECKPOINT_LIST = (
    "SELECT thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id, "
    "`type`, `checkpoint`, `metadata` FROM checkpoints"
)
_SELECT_WRITES = (
    "SELECT task_id, channel, `type`, `value`, task_path, idx FROM checkpoint_writes "
    "WHERE thread_id = %s AND checkpoint_ns = %s AND checkpoint_id = %s"
)
_UPSERT_CHECKPOINT = (
    "INSERT INTO checkpoints "
    "(thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id, `type`, `checkpoint`, `metadata`) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s) "
    "ON DUPLICATE KEY UPDATE parent_checkpoint_id=VALUES(parent_checkpoint_id), "
    "`type`=VALUES(`type`), `checkpoint`=VALUES(`checkpoint`), `metadata`=VALUES(`metadata`)"
)
_INSERT_WRITES_REPLACE = (
    "INSERT INTO checkpoint_writes "
    "(thread_id, checkpoint_ns, checkpoint_id, task_id, task_path, idx, channel, `type`, `value`) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) "
    "ON DUPLICATE KEY UPDATE task_path=VALUES(task_path), channel=VALUES(channel), "
    "`type`=VALUES(`type`), `value`=VALUES(`value`)"
)
# 普通写入：重复主键只保留首次写入（等价 SqliteSaver 的 INSERT OR IGNORE，但不吞掉其它数据错误）
_INSERT_WRITES_IGNORE = (
    "INSERT INTO checkpoint_writes "
    "(thread_id, checkpoint_ns, checkpoint_id, task_id, task_path, idx, channel, `type`, `value`) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) "
    "ON DUPLICATE KEY UPDATE idx=VALUES(idx)"
)

_CONN_ERRORS = (pymysql.err.OperationalError, pymysql.err.InterfaceError)


def _new_mysql_conn(db: dict | None = None):
    return pymysql.connect(**dict(db or settings.DB))


class MySQLCheckpointSaver(BaseCheckpointSaver[str]):
    """MySQL 持久化 checkpointer：多进程/多副本共享 LangGraph 会话历史。

    参数：
        serde: 可选自定义序列化器；默认与 SqliteSaver 一致的 JsonPlusSerializer。
        connect: 可选连接工厂（返回 pymysql 兼容连接），主要供测试注入或指定临时库；
                 默认每次新建线程连接时调用 pymysql.connect(**settings.DB)。
        db: 可选显式 DB 参数（覆盖 settings.DB），与 connect 二选一即可。

    初始化即建连并执行幂等建表；连接/建表失败直接抛 RuntimeError（不静默降级）。
    连接按线程本地复用；每次读写后 commit，避免 InnoDB REPEATABLE READ 长事务读到旧快照。
    """

    def __init__(
        self,
        *,
        serde: SerializerProtocol | None = None,
        connect: Callable[[], Any] | None = None,
        db: dict | None = None,
    ) -> None:
        super().__init__(serde=serde)
        self._db = dict(db) if db is not None else None
        self._connect = connect or (lambda: _new_mysql_conn(self._db))
        self._local = threading.local()
        self._is_setup = False
        self._setup_lock = threading.Lock()
        self.setup()

    # ---------------- 连接与建表 ----------------

    def _conn_info(self) -> str:
        db = self._db if self._db is not None else settings.DB
        return 'host=%s port=%s db=%s' % (
            db.get('host'), db.get('port'), db.get('database'))

    def _get_conn(self):
        conn = getattr(self._local, 'conn', None)
        if conn is not None:
            try:
                ping = getattr(conn, 'ping', None)
                if callable(ping):
                    ping(reconnect=True)
                return conn
            except Exception:
                self._invalidate(conn)
        conn = self._connect()
        self._local.conn = conn
        return conn

    def _invalidate(self, conn) -> None:
        if getattr(self._local, 'conn', None) is conn:
            self._local.conn = None
        try:
            conn.close()
        except Exception:
            pass

    @contextmanager
    def _cursor(self):
        conn = self._get_conn()
        cur = conn.cursor()
        try:
            yield cur
        except Exception as exc:
            try:
                conn.rollback()
            except Exception:
                pass
            if isinstance(exc, _CONN_ERRORS):
                self._invalidate(conn)
            raise
        else:
            conn.commit()
        finally:
            try:
                cur.close()
            except Exception:
                pass

    def setup(self) -> None:
        """幂等建表（CREATE TABLE IF NOT EXISTS）；失败显式抛 RuntimeError。"""
        if self._is_setup:
            return
        with self._setup_lock:
            if self._is_setup:
                return
            try:
                for ddl in MYSQL_DDL:
                    with self._cursor() as cur:
                        cur.execute(ddl)
            except Exception as exc:
                raise RuntimeError(
                    'MySQL 检查点表初始化失败（%s）: %s' % (self._conn_info(), exc)
                ) from exc
            self._is_setup = True

    def _ensure_setup(self) -> None:
        if not self._is_setup:
            self.setup()

    def close(self) -> None:
        """关闭当前线程持有的连接（进程退出/测试清理用）。"""
        conn = getattr(self._local, 'conn', None)
        if conn is not None:
            self._invalidate(conn)

    # ---------------- BaseCheckpointSaver 接口 ----------------

    def get_next_version(self, current: str | None, channel: None) -> str:
        # 与 SqliteSaver 相同：字符串版本号单调递增，兼容既有检查点语义
        if current is None:
            current_v = 0
        elif isinstance(current, int):
            current_v = current
        else:
            current_v = int(str(current).split('.')[0])
        return '%032d.%016f' % (current_v + 1, random.random())

    def put(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        self._ensure_setup()
        cfg = config['configurable']
        thread_id = str(cfg['thread_id'])
        checkpoint_ns = str(cfg.get('checkpoint_ns') or '')
        type_, serialized_checkpoint = self.serde.dumps_typed(checkpoint)
        serialized_metadata = json.dumps(
            get_checkpoint_metadata(config, metadata), ensure_ascii=False
        ).encode('utf-8', 'ignore')
        with self._cursor() as cur:
            cur.execute(
                _UPSERT_CHECKPOINT,
                (
                    thread_id,
                    checkpoint_ns,
                    str(checkpoint['id']),
                    cfg.get('checkpoint_id'),
                    type_,
                    serialized_checkpoint,
                    serialized_metadata,
                ),
            )
        return {
            'configurable': {
                'thread_id': thread_id,
                'checkpoint_ns': checkpoint_ns,
                'checkpoint_id': checkpoint['id'],
            }
        }

    def _pending_writes(self, cur, thread_id: str, checkpoint_ns: str, checkpoint_id: str) -> list[PendingWrite]:
        cur.execute(_SELECT_WRITES, (thread_id, checkpoint_ns, checkpoint_id))
        rows = cur.fetchall()
        return [
            (task_id, channel, self.serde.loads_typed((type_, value)))
            for task_id, channel, type_, value, _, _ in sorted(
                rows, key=lambda r: writes_sort_key(r[4], r[0], r[5])
            )
        ]

    def get_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        self._ensure_setup()
        cfg = config['configurable']
        thread_id = str(cfg['thread_id'])
        checkpoint_ns = str(cfg.get('checkpoint_ns') or '')
        requested_id = get_checkpoint_id(config)
        with self._cursor() as cur:
            if requested_id:
                cur.execute(
                    _SELECT_CHECKPOINT
                    + ' WHERE thread_id = %s AND checkpoint_ns = %s AND checkpoint_id = %s',
                    (thread_id, checkpoint_ns, requested_id),
                )
            else:
                cur.execute(
                    _SELECT_CHECKPOINT
                    + ' WHERE thread_id = %s AND checkpoint_ns = %s '
                    'ORDER BY checkpoint_id DESC LIMIT 1',
                    (thread_id, checkpoint_ns),
                )
            row = cur.fetchone()
            if not row:
                return None
            (
                row_thread_id,
                row_checkpoint_id,
                parent_checkpoint_id,
                type_,
                checkpoint_blob,
                metadata_blob,
            ) = row
            if not requested_id:
                config = {
                    'configurable': {
                        'thread_id': row_thread_id,
                        'checkpoint_ns': checkpoint_ns,
                        'checkpoint_id': row_checkpoint_id,
                    }
                }
            pending_writes = self._pending_writes(
                cur, str(row_thread_id), checkpoint_ns, str(row_checkpoint_id))
        return CheckpointTuple(
            config,
            self.serde.loads_typed((type_, checkpoint_blob)),
            cast(
                CheckpointMetadata,
                json.loads(metadata_blob) if metadata_blob is not None else {},
            ),
            (
                {
                    'configurable': {
                        'thread_id': row_thread_id,
                        'checkpoint_ns': checkpoint_ns,
                        'checkpoint_id': parent_checkpoint_id,
                    }
                }
                if parent_checkpoint_id
                else None
            ),
            pending_writes,
        )

    @staticmethod
    def _metadata_matches(metadata: dict, metadata_filter: dict[str, Any]) -> bool:
        for key, expected in metadata_filter.items():
            actual = metadata.get(key)
            if expected is None:
                if actual is not None:
                    return False
            elif isinstance(expected, bool):
                # 与 sqlite json_extract 一致：布尔按 1/0 比较
                if actual != (1 if expected else 0) and actual != expected:
                    return False
            elif isinstance(expected, (dict, list)):
                if actual != expected:
                    return False
            elif actual != expected:
                return False
        return True

    def list(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> Iterator[CheckpointTuple]:
        self._ensure_setup()
        wheres: list[str] = []
        params: list[Any] = []
        if config is not None:
            cfg = config['configurable']
            wheres.append('thread_id = %s')
            params.append(str(cfg['thread_id']))
            checkpoint_ns = cfg.get('checkpoint_ns')
            if checkpoint_ns is not None:
                wheres.append('checkpoint_ns = %s')
                params.append(str(checkpoint_ns))
            if checkpoint_id := get_checkpoint_id(config):
                wheres.append('checkpoint_id = %s')
                params.append(checkpoint_id)
        if before is not None:
            wheres.append('checkpoint_id < %s')
            params.append(get_checkpoint_id(before))
        where_sql = (' WHERE ' + ' AND '.join(wheres)) if wheres else ''
        query = _SELECT_CHECKPOINT_LIST + where_sql + ' ORDER BY checkpoint_id DESC'
        if limit is not None and not filter:
            query += ' LIMIT %s'
            params.append(int(limit))

        results: list[CheckpointTuple] = []
        with self._cursor() as cur:
            cur.execute(query, tuple(params))
            rows = cur.fetchall()
            for (
                row_thread_id,
                row_checkpoint_ns,
                row_checkpoint_id,
                parent_checkpoint_id,
                type_,
                checkpoint_blob,
                metadata_blob,
            ) in rows:
                meta = json.loads(metadata_blob) if metadata_blob is not None else {}
                if filter and not self._metadata_matches(meta, filter):
                    continue
                pending_writes = self._pending_writes(
                    cur, str(row_thread_id), str(row_checkpoint_ns), str(row_checkpoint_id))
                results.append(
                    CheckpointTuple(
                        {
                            'configurable': {
                                'thread_id': row_thread_id,
                                'checkpoint_ns': row_checkpoint_ns,
                                'checkpoint_id': row_checkpoint_id,
                            }
                        },
                        self.serde.loads_typed((type_, checkpoint_blob)),
                        cast(CheckpointMetadata, meta),
                        (
                            {
                                'configurable': {
                                    'thread_id': row_thread_id,
                                    'checkpoint_ns': row_checkpoint_ns,
                                    'checkpoint_id': parent_checkpoint_id,
                                }
                            }
                            if parent_checkpoint_id
                            else None
                        ),
                        pending_writes,
                    )
                )
                if limit is not None and len(results) >= limit:
                    break
        yield from results

    def put_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = '',
    ) -> None:
        self._ensure_setup()
        if not writes:
            return
        cfg = config['configurable']
        thread_id = str(cfg['thread_id'])
        checkpoint_ns = str(cfg.get('checkpoint_ns') or '')
        checkpoint_id = str(cfg['checkpoint_id'])
        # 与 SqliteSaver 一致：全是特殊写入（ERROR/INTERRUPT/RESUME/SCHEDULED）时覆盖，否则重复忽略
        use_replace = all(w[0] in WRITES_IDX_MAP for w in writes)
        sql = _INSERT_WRITES_REPLACE if use_replace else _INSERT_WRITES_IGNORE
        params = []
        for idx, (channel, value) in enumerate(writes):
            type_, serialized_value = self.serde.dumps_typed(value)
            params.append(
                (
                    thread_id,
                    checkpoint_ns,
                    checkpoint_id,
                    str(task_id),
                    str(task_path or ''),
                    WRITES_IDX_MAP.get(channel, idx),
                    channel,
                    type_,
                    serialized_value,
                )
            )
        with self._cursor() as cur:
            cur.executemany(sql, params)

    def delete_thread(self, thread_id: str) -> None:
        self._ensure_setup()
        tid = str(thread_id)
        with self._cursor() as cur:
            cur.execute('DELETE FROM checkpoint_writes WHERE thread_id = %s', (tid,))
            cur.execute('DELETE FROM checkpoints WHERE thread_id = %s', (tid,))
