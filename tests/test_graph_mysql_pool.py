# -*- coding: utf-8 -*-
"""graph.py MySQL 线程本地连接复用单测（fake pymysql，不依赖真实 MySQL）。"""
import threading

import pymysql
import pytest

import graph


class _FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self.closed = False
        self.executed = []
        self._rows = conn.rows
        self.description = [(c,) for c in conn.cols]

    def execute(self, sql):
        if self.closed:
            raise pymysql.err.InterfaceError('cursor closed')
        self.executed.append(sql)
        if self.conn.fail_execute and 'SELECT' in sql.upper():
            raise self.conn.fail_execute
        self._rows = self.conn.rows
        self.description = [(c,) for c in self.conn.cols]

    def fetchall(self):
        return list(self._rows)

    def close(self):
        self.closed = True


class _FakeConn:
    def __init__(self, state):
        self.state = state
        self.closed = False
        self.ping_calls = []
        self.fail_ping = None
        self.fail_execute = None
        self.rollbacks = 0
        self.cursors = []
        self.rows = [(100.0,)]
        self.cols = ['total']

    def cursor(self):
        if self.closed:
            raise pymysql.err.InterfaceError('connection closed')
        cur = _FakeCursor(self)
        self.cursors.append(cur)
        return cur

    def ping(self, reconnect=False):
        self.ping_calls.append(reconnect)
        if self.fail_ping:
            raise self.fail_ping

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True


class _FakeMySQL:
    def __init__(self):
        self.conns = []
        self._lock = threading.Lock()

    def connect(self, **kwargs):
        conn = _FakeConn(self)
        with self._lock:
            self.conns.append(conn)
        return conn


@pytest.fixture()
def fake_mysql(monkeypatch):
    state = _FakeMySQL()
    monkeypatch.setattr(graph.pymysql, 'connect', state.connect)
    graph._drop_db_conn()
    graph._SQL_CACHE.clear()
    yield state
    graph._drop_db_conn()
    graph._SQL_CACHE.clear()


_SQL = 'SELECT SUM(paid_amount) FROM payment_tb'
_QUESTION = '临港智慧停车项目目前付了多少钱？'


def test_same_thread_reuses_connection_and_only_closes_cursors(fake_mysql):
    assert graph.validate_sql({'question': _QUESTION, 'sql': _SQL})['validation'] == 'ok'
    graph._SQL_CACHE.clear()
    out = graph.run_sql({'question': _QUESTION, 'sql': _SQL})
    assert out['answer'] == '100.0'

    assert len(fake_mysql.conns) == 1
    conn = fake_mysql.conns[0]
    assert conn.ping_calls == [True]        # 首次新建不 ping，第二次复用前 ping(reconnect=True)
    assert conn.closed is False             # 正常用完不关闭共享连接
    assert conn.cursors and all(c.closed for c in conn.cursors)


def test_connection_rebuilt_when_ping_fails(fake_mysql):
    assert graph.validate_sql({'question': _QUESTION, 'sql': _SQL})['validation'] == 'ok'
    first = fake_mysql.conns[0]
    first.fail_ping = pymysql.err.OperationalError(2006, 'MySQL server has gone away')

    assert graph.validate_sql({'question': _QUESTION, 'sql': _SQL})['validation'] == 'ok'
    assert len(fake_mysql.conns) == 2
    assert first.closed is True
    assert fake_mysql.conns[1].closed is False


def test_connections_are_isolated_per_thread(fake_mysql):
    assert graph.validate_sql({'question': _QUESTION, 'sql': _SQL})['validation'] == 'ok'
    main_conn = fake_mysql.conns[0]

    result = {}

    def worker():
        try:
            result['validation'] = graph.validate_sql({'question': _QUESTION, 'sql': _SQL})['validation']
        finally:
            graph._drop_db_conn()

    t = threading.Thread(target=worker)
    t.start()
    t.join()

    assert result['validation'] == 'ok'
    assert len(fake_mysql.conns) == 2
    assert fake_mysql.conns[0] is main_conn and fake_mysql.conns[1] is not main_conn
    assert fake_mysql.conns[1].closed is True   # 工作线程退出前丢弃自己的连接

    # 主线程继续复用原连接，不受工作线程影响
    assert graph.validate_sql({'question': _QUESTION, 'sql': _SQL})['validation'] == 'ok'
    assert len(fake_mysql.conns) == 2
    assert main_conn.closed is False
    assert main_conn.ping_calls == [True]


def test_exception_invalidates_connection_and_next_query_reconnects(fake_mysql):
    assert graph.validate_sql({'question': _QUESTION, 'sql': _SQL})['validation'] == 'ok'
    first = fake_mysql.conns[0]
    first.fail_execute = pymysql.err.OperationalError(2006, 'lost connection')

    r = graph.validate_sql({'question': _QUESTION, 'sql': _SQL})
    assert r['validation'].startswith('SQL执行失败')
    assert first.closed is True
    assert first.rollbacks == 1
    assert all(c.closed for c in first.cursors)

    r2 = graph.validate_sql({'question': _QUESTION, 'sql': _SQL})
    assert r2['validation'] == 'ok'
    assert len(fake_mysql.conns) == 2
    assert fake_mysql.conns[1].closed is False


def test_run_sql_exception_drops_connection_for_next_query(fake_mysql):
    first = graph._get_db_conn()
    first.fail_execute = pymysql.err.InterfaceError('boom')
    with pytest.raises(pymysql.err.InterfaceError):
        graph.run_sql({'question': 'q', 'sql': _SQL})
    assert first.closed is True
    assert first.rollbacks == 1

    first.fail_execute = None
    out = graph.run_sql({'question': 'q', 'sql': _SQL})
    assert out['answer'] == '100.0'
    assert len(fake_mysql.conns) == 2
    assert fake_mysql.conns[1].closed is False
