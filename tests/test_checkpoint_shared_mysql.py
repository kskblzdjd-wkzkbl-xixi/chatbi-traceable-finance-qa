# -*- coding: utf-8 -*-
# MySQL 共享检查点（checkpoint_store.MySQLCheckpointSaver）离线单测：
# 不依赖真实 MySQL：用 sqlite 内存库模拟共享 MySQL 服务端 + pymysql 兼容连接/游标，
# 验证两个独立 checkpointer 实例共享检查点/写入、serde 往返、删除线程、配置选择与旧行为兼容。
import re
import sqlite3
import threading
from pathlib import Path

import pytest

import checkpoint_store
import settings

ROOT = Path(__file__).resolve().parents[1]


class _FakeSQLiteMySQLServer:
    """模拟一台共享 MySQL：所有连接读写同一个 sqlite 内存库（等价多实例连同一库）。"""

    def __init__(self):
        self._lock = threading.RLock()
        self._db = sqlite3.connect(':memory:', check_same_thread=False)
        self.executed = []
        self.connects = 0
        self.tables_created = []

    def connect(self):
        self.connects += 1
        return _FakeConnection(self)

    def execute_script(self, sql):
        with self._lock:
            self._db.execute(sql)
            self._db.commit()


class _FakeConnection:
    def __init__(self, server):
        self.server = server
        self.closed = False
        self.pings = 0
        self.commits = 0
        self.rollbacks = 0

    def cursor(self):
        return _FakeCursor(self.server)

    def commit(self):
        self.commits += 1
        with self.server._lock:
            self.server._db.commit()

    def rollback(self):
        self.rollbacks += 1
        with self.server._lock:
            self.server._db.rollback()

    def ping(self, reconnect=True):
        self.pings += 1
        return True

    def close(self):
        self.closed = True


def _translate_write(sql):
    """把 MySQL 专有写入语法（%s 占位 / ON DUPLICATE KEY）转成 sqlite 等价语句。"""
    out = sql.replace('%s', '?')
    low = out.lower()
    if 'on duplicate key update' in low:
        if 'checkpoint_writes' in low and 'idx=values(idx)' in low:
            # 普通写入重复主键保留首次写入（等价 MySQL ON DUPLICATE KEY UPDATE idx=VALUES(idx)）
            out = re.sub(r'\bINSERT\s+INTO\b', 'INSERT OR IGNORE INTO', out,
                         count=1, flags=re.I)
        else:
            out = re.sub(r'\bINSERT\s+INTO\b', 'INSERT OR REPLACE INTO', out,
                         count=1, flags=re.I)
        out = re.sub(r'\s+ON\s+DUPLICATE\s+KEY\s+UPDATE\b.*$', '', out,
                     flags=re.I | re.S)
    return out


_SQLITE_DDL = {
    'checkpoints': """CREATE TABLE IF NOT EXISTS checkpoints (
        thread_id TEXT NOT NULL,
        checkpoint_ns TEXT NOT NULL DEFAULT '',
        checkpoint_id TEXT NOT NULL,
        parent_checkpoint_id TEXT,
        `type` TEXT,
        `checkpoint` BLOB,
        `metadata` BLOB,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
    )""",
    'checkpoint_writes': """CREATE TABLE IF NOT EXISTS checkpoint_writes (
        thread_id TEXT NOT NULL,
        checkpoint_ns TEXT NOT NULL DEFAULT '',
        checkpoint_id TEXT NOT NULL,
        task_id TEXT NOT NULL,
        task_path TEXT NOT NULL DEFAULT '',
        idx INTEGER NOT NULL,
        channel TEXT NOT NULL,
        `type` TEXT,
        `value` BLOB,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
    )""",
}


class _FakeCursor:
    def __init__(self, server):
        self.server = server
        self._rows = []
        self.rowcount = 0

    def execute(self, sql, params=None):
        self.server.executed.append((sql, params))
        stripped = sql.strip()
        if stripped.upper().startswith('CREATE TABLE'):
            m = re.search(r'CREATE TABLE IF NOT EXISTS\s+`?(\w+)`?', stripped, re.I)
            table = m.group(1) if m else ''
            if table in _SQLITE_DDL:
                self.server.execute_script(_SQLITE_DDL[table])
                self.server.tables_created.append(table)
            self._rows = []
            return 0
        translated = _translate_write(stripped)
        with self.server._lock:
            cur = self.server._db.cursor()
            try:
                if params is None:
                    cur.execute(translated)
                else:
                    cur.execute(translated, tuple(params))
                if translated.lstrip().upper().startswith('SELECT'):
                    self._rows = cur.fetchall()
                else:
                    self.server._db.commit()
                    self.rowcount = cur.rowcount
            finally:
                cur.close()
        self._rows = list(self._rows)
        return self.rowcount

    def executemany(self, sql, seq):
        params_list = [tuple(p) for p in seq]
        self.server.executed.append((sql, params_list))
        translated = _translate_write(sql.strip())
        with self.server._lock:
            cur = self.server._db.cursor()
            try:
                cur.executemany(translated, params_list)
                self.server._db.commit()
                self.rowcount = cur.rowcount
            finally:
                cur.close()
        return self.rowcount

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)

    def close(self):
        pass


def _new_saver(server):
    return checkpoint_store.MySQLCheckpointSaver(connect=server.connect)


def _checkpoint(cid, values=None):
    return {
        'v': 2,
        'id': cid,
        'ts': '2026-12-22T00:00:00+00:00',
        'channel_values': values if values is not None else {'answer': 'ok'},
        'channel_versions': {'answer': '00000000000000000000000000000001.0000000000000000'},
        'versions_seen': {'node': {'answer': '00000000000000000000000000000001.0000000000000000'}},
        'pending_sends': [],
        'updated_channels': None,
    }


def _cfg(thread_id='thread-1', checkpoint_ns='', checkpoint_id=None):
    conf = {'thread_id': thread_id, 'checkpoint_ns': checkpoint_ns}
    if checkpoint_id is not None:
        conf['checkpoint_id'] = checkpoint_id
    return {'configurable': conf}


# ---------------- 默认配置 / DDL 文件 ----------------

def test_checkpoint_backend_defaults_to_sqlite():
    import os
    if os.getenv('CHATBI_CHECKPOINT_BACKEND'):
        pytest.skip('环境显式设置了 CHATBI_CHECKPOINT_BACKEND')
    assert settings.CHECKPOINT_BACKEND == 'sqlite'


def test_sql_file_and_embedded_ddl_match_required_structure():
    text = (ROOT / 'sql' / 'checkpoint_tables_mysql.sql').read_text(encoding='utf-8')
    tables = set(re.findall(r'CREATE TABLE IF NOT EXISTS\s+(\w+)', text, re.I))
    assert tables == {'checkpoints', 'checkpoint_writes'}
    flat = re.sub(r'\s+', ' ', text)
    assert 'ENGINE=InnoDB' in flat and 'utf8mb4' in text
    assert 'PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)' in flat
    assert 'PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)' in flat
    assert 'LONGBLOB' in flat and 'created_at' in flat
    for col in ('parent_checkpoint_id', '`type`', '`checkpoint`', '`metadata`'):
        assert col in flat
    for col in ('task_id', 'task_path', 'channel', '`value`'):
        assert col in flat

    py_ddl = '\n'.join(checkpoint_store.MYSQL_DDL)
    py_tables = set(re.findall(r'CREATE TABLE IF NOT EXISTS\s+(\w+)', py_ddl, re.I))
    assert py_tables == tables
    py_flat = re.sub(r'\s+', ' ', py_ddl)
    for pat in (
        r'PRIMARY KEY \(thread_id, checkpoint_ns, checkpoint_id\)',
        r'PRIMARY KEY \(thread_id, checkpoint_ns, checkpoint_id, task_id, idx\)',
        r'ENGINE=InnoDB', r'utf8mb4', r'LONGBLOB', r'created_at',
    ):
        assert re.search(pat, py_flat)


# ---------------- 两实例共享：put / get_tuple / list ----------------

def test_two_instances_share_checkpoint_put_get_and_list():
    server = _FakeSQLiteMySQLServer()
    saver_a = _new_saver(server)
    saver_b = _new_saver(server)
    assert set(server.tables_created) == {'checkpoints', 'checkpoint_writes'}
    # 每个实例初始化建表时各自建连一次；后续复用线程本地连接
    assert server.connects == 2

    ckpt1 = _checkpoint('ckpt-1', {'answer': 'first', 'n': 1})
    meta1 = {'source': 'input', 'step': -1, 'tag': 'alpha'}
    saved = saver_a.put(_cfg(), ckpt1, meta1, {'answer': 1})
    assert saved == {'configurable': {
        'thread_id': 'thread-1', 'checkpoint_ns': '', 'checkpoint_id': 'ckpt-1'}}

    # 实例 B（独立 saver/连接）读取实例 A 写入的检查点
    tup_b = saver_b.get_tuple(_cfg())
    assert tup_b is not None
    assert tup_b.checkpoint == ckpt1
    assert tup_b.metadata['source'] == 'input'
    assert tup_b.metadata['step'] == -1
    assert tup_b.metadata['tag'] == 'alpha'
    assert tup_b.parent_config is None
    assert tup_b.pending_writes == []
    assert tup_b.config['configurable']['checkpoint_id'] == 'ckpt-1'

    # 实例 B 写入后继检查点（带 parent checkpoint_id），实例 A 读取并 list
    ckpt2 = _checkpoint('ckpt-2', {'answer': 'second', 'n': 2})
    saver_b.put(_cfg(checkpoint_id='ckpt-1'), ckpt2,
                {'source': 'loop', 'step': 0, 'tag': 'beta'}, {'answer': 2})

    tup_a = saver_a.get_tuple(_cfg())
    assert tup_a.checkpoint['id'] == 'ckpt-2'
    assert tup_a.parent_config == {'configurable': {
        'thread_id': 'thread-1', 'checkpoint_ns': '', 'checkpoint_id': 'ckpt-1'}}

    # 显式 checkpoint_id 取历史
    old = saver_a.get_tuple(_cfg(checkpoint_id='ckpt-1'))
    assert old is not None and old.checkpoint['id'] == 'ckpt-1' and old.parent_config is None

    listed = list(saver_a.list(_cfg()))
    assert [t.checkpoint['id'] for t in listed] == ['ckpt-2', 'ckpt-1']
    assert len(list(saver_b.list(_cfg(), limit=1))) == 1
    before = list(saver_a.list(_cfg(), before=_cfg(checkpoint_id='ckpt-2')))
    assert [t.checkpoint['id'] for t in before] == ['ckpt-1']
    # metadata filter（Python 过滤）与 limit 组合
    only_alpha = list(saver_b.list(_cfg(), filter={'tag': 'alpha'}))
    assert [t.checkpoint['id'] for t in only_alpha] == ['ckpt-1']
    only_beta = list(saver_a.list(_cfg(), filter={'tag': 'beta'}, limit=1))
    assert [t.checkpoint['id'] for t in only_beta] == ['ckpt-2']

    # 后续操作复用线程本地连接，没有反复新建连接
    assert server.connects == 2
    # 多实例隔离：其他 thread 不受影响
    assert saver_a.get_tuple(_cfg(thread_id='other')) is None


# ---------------- put_writes 共享 / 排序 / 覆盖与忽略语义 ----------------

def test_put_writes_shared_ordering_and_conflict_semantics():
    server = _FakeSQLiteMySQLServer()
    saver_a = _new_saver(server)
    saver_b = _new_saver(server)
    ckpt = _checkpoint('ckpt-w', {'answer': 'with writes'})
    saver_a.put(_cfg(thread_id='t-writes'), ckpt, {'source': 'input', 'step': -1}, {})
    config = _cfg(thread_id='t-writes', checkpoint_id='ckpt-w')

    # 同一 checkpoint 两个 task，不同 task_path 影响排序
    saver_a.put_writes(config, [('answer', 'first-write')], task_id='task-a', task_path='path|1')
    saver_a.put_writes(config, [('answer', 'second-task'), ('score', 3)],
                       task_id='task-b', task_path='path|0')
    # 普通写入重复主键：保留首次写入
    saver_a.put_writes(config, [('answer', 'duplicated-ignored')], task_id='task-a', task_path='path|1')
    # 特殊写入（interrupt）重复主键：覆盖
    saver_a.put_writes(config, [('__interrupt__', 'int-1')], task_id='task-i', task_path='path|i')
    saver_a.put_writes(config, [('__interrupt__', 'int-2')], task_id='task-i', task_path='path|i')

    tup = saver_b.get_tuple(_cfg(thread_id='t-writes', checkpoint_id='ckpt-w'))
    assert tup.pending_writes is not None
    # 按 writes_sort_key(task_path, task_id, idx) 排序：path|0 < path|1 < path|i
    assert tup.pending_writes == [
        ('task-b', 'answer', 'second-task'),
        ('task-b', 'score', 3),
        ('task-a', 'answer', 'first-write'),
        ('task-i', '__interrupt__', 'int-2'),
    ]
    # list 也会附带 pending_writes
    listed = list(saver_a.list(_cfg(thread_id='t-writes')))
    assert listed[0].pending_writes == tup.pending_writes


# ---------------- serde 往返 ----------------

def test_serde_roundtrip_between_instances():
    server = _FakeSQLiteMySQLServer()
    saver_a = _new_saver(server)
    saver_b = _new_saver(server)
    complex_values = {
        'answer': '中文答案：收入 123.45 元',
        'nested': {'list': [1, 2.5, True, False, None], 'empty': {}, 'cn': '合同'},
        'source': 'SQL查询 3 行',
    }
    ckpt = _checkpoint('ckpt-serde', complex_values)
    meta = {'source': 'input', 'step': -1, 'label': '标签', 'flag': True, 'num': 7}
    saver_a.put(_cfg(thread_id='t-serde'), ckpt, meta, {})
    config = _cfg(thread_id='t-serde', checkpoint_id='ckpt-serde')
    saver_a.put_writes(config, [('payload', {'k': [1, '二', None]})], task_id='task-serde')

    tup = saver_b.get_tuple(_cfg(thread_id='t-serde'))
    assert tup.checkpoint['channel_values'] == complex_values
    assert tup.metadata['label'] == '标签'
    assert tup.metadata['flag'] is True
    assert tup.metadata['num'] == 7
    assert tup.pending_writes == [
        ('task-serde', 'payload', {'k': [1, '二', None]})
    ]
    # 存储层真正按 blob 持久化（type + checkpoint blob），不是原文 JSON 直存
    assert any('INSERT INTO checkpoints' in sql for sql, _ in server.executed)
    assert any(params[4] and isinstance(params[5], (bytes, bytearray))
               for sql, params in server.executed if 'INSERT INTO checkpoints' in sql)


# ---------------- delete_thread ----------------

def test_delete_thread_shared_across_instances():
    server = _FakeSQLiteMySQLServer()
    saver_a = _new_saver(server)
    saver_b = _new_saver(server)
    for tid in ('t-del', 't-keep'):
        ckpt = _checkpoint(f'ckpt-{tid}', {'answer': tid})
        saver_a.put(_cfg(thread_id=tid), ckpt, {'source': 'input', 'step': -1}, {})
        saver_a.put_writes(_cfg(thread_id=tid, checkpoint_id=f'ckpt-{tid}'),
                           [('answer', tid)], task_id='task-del')

    saver_b.delete_thread('t-del')
    assert saver_a.get_tuple(_cfg(thread_id='t-del')) is None
    assert list(saver_a.list(_cfg(thread_id='t-del'))) == []
    # 另一个 thread 未被误删
    kept = saver_a.get_tuple(_cfg(thread_id='t-keep'))
    assert kept is not None and kept.checkpoint['channel_values'] == {'answer': 't-keep'}
    assert kept.pending_writes == [('task-del', 'answer', 't-keep')]
    deletes = [sql for sql, _ in server.executed if sql.startswith('DELETE FROM')]
    assert any('FROM checkpoint_writes' in sql for sql in deletes)
    assert any('FROM checkpoints' in sql for sql in deletes)


# ---------------- graph._make_checkpointer 选择逻辑（离线，不触发真实连接） ----------------

def test_make_checkpointer_sqlite_default_and_fallback(monkeypatch):
    import sqlite3
    import graph
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.checkpoint.sqlite import SqliteSaver

    monkeypatch.setattr(settings, 'CHECKPOINT_BACKEND', 'sqlite')
    fake_conn = object()
    calls = []

    def fake_connect(*args, **kwargs):
        calls.append((args, kwargs))
        return fake_conn

    monkeypatch.setattr(sqlite3, 'connect', fake_connect)
    cp = graph._make_checkpointer()
    assert isinstance(cp, SqliteSaver)
    assert cp.conn is fake_conn
    assert len(calls) == 1

    # 旧行为：Sqlite 打开失败时回退 MemorySaver
    def boom(*args, **kwargs):
        raise OSError('sqlite unavailable')

    monkeypatch.setattr(sqlite3, 'connect', boom)
    cp_fallback = graph._make_checkpointer()
    assert isinstance(cp_fallback, MemorySaver)


def test_make_checkpointer_mysql_selection_and_fail_fast(monkeypatch):
    import graph

    monkeypatch.setattr(settings, 'CHECKPOINT_BACKEND', 'mysql')

    class _MarkerSaver:
        pass

    monkeypatch.setattr(checkpoint_store, 'MySQLCheckpointSaver', _MarkerSaver)
    cp = graph._make_checkpointer()
    assert isinstance(cp, _MarkerSaver)

    class _BrokenSaver:
        def __init__(self):
            raise RuntimeError('MySQL connect refused')

    monkeypatch.setattr(checkpoint_store, 'MySQLCheckpointSaver', _BrokenSaver)
    with pytest.raises(RuntimeError) as exc_info:
        graph._make_checkpointer()
    msg = str(exc_info.value)
    assert 'mysql' in msg.lower()
    assert 'MySQL connect refused' in msg

    monkeypatch.setattr(settings, 'CHECKPOINT_BACKEND', 'unknown-backend')
    with pytest.raises(ValueError):
        graph._make_checkpointer()
