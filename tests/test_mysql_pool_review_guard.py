# -*- coding: utf-8 -*-
# MySQL 线程本地连接复用 / 断线重连 / 回滚，以及人工确认仅 pending 可决定的回归测试
import threading
import uuid

import pymysql
import pytest
from fastapi.testclient import TestClient

import server
import state_store


class _FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self.closed = False
        self.lastrowid = 1
        self.rowcount = 0

    def execute(self, sql, params=None):
        self.conn.executed.append((sql, params))
        if self.conn.fail_execute is not None:
            exc = self.conn.fail_execute
            self.conn.fail_execute = None
            raise exc
        return self.rowcount

    def fetchone(self):
        return None

    def fetchall(self):
        return []

    def close(self):
        self.closed = True


class _FakeRawConn:
    def __init__(self, index):
        self.index = index
        self.executed = []
        self.cursors = []
        self.commits = 0
        self.rollbacks = 0
        self.closed = False
        self.ping_calls = []
        self.ping_error = None
        self.fail_execute = None

    def cursor(self):
        cur = _FakeCursor(self)
        self.cursors.append(cur)
        return cur

    def ping(self, reconnect=False):
        self.ping_calls.append(reconnect)
        if self.ping_error is not None:
            raise self.ping_error
        return True

    def commit(self):
        if self.closed:
            raise pymysql.err.InterfaceError('closed')
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True


@pytest.fixture()
def fake_mysql(monkeypatch):
    created = []
    lock = threading.Lock()

    def _connect(**kwargs):
        with lock:
            conn = _FakeRawConn(len(created))
            created.append(conn)
        return conn

    old = getattr(state_store._mysql_tls, 'conn', None)
    if old is not None:
        try:
            old.close()
        except Exception:
            pass
    state_store._mysql_tls.conn = None
    monkeypatch.setattr(state_store, 'STATE_BACKEND', 'mysql')
    monkeypatch.setattr(
        state_store, '_get_conn',
        lambda: (_ for _ in ()).throw(AssertionError('不应调用 SQLite')))
    monkeypatch.setattr(pymysql, 'connect', _connect)
    try:
        yield created
    finally:
        raw = getattr(state_store._mysql_tls, 'conn', None)
        if raw is not None:
            try:
                raw.close()
            except Exception:
                pass
        state_store._mysql_tls.conn = None
        for c in created:
            try:
                c.close()
            except Exception:
                pass


@pytest.fixture()
def temp_sqlite(tmp_path, monkeypatch):
    monkeypatch.setattr(state_store, 'STATE_BACKEND', 'sqlite')
    monkeypatch.setattr(state_store, 'STATE_DB', str(tmp_path / 'state.sqlite'))
    monkeypatch.setattr(state_store, '_conn', None)
    yield
    conn = state_store._conn
    if conn is not None:
        conn.close()


# ---------------- MySQL 连接池：同线程复用 / 跨线程隔离 / 重连 / 回滚 ----------------

def test_mysql_pool_reuses_connection_within_thread(fake_mysql):
    for i in range(5):
        assert state_store.log_query(f'j{i}', 's1', f'q{i}') == 1
    assert len(fake_mysql) == 1
    raw = fake_mysql[0]
    assert raw.commits == 5
    assert raw.ping_calls == [True] * 4      # 首次新建不 ping，之后每次复用先 ping(reconnect=True)
    assert all(cur.closed for cur in raw.cursors)
    # 其他 state_store 函数继续复用同一连接
    state_store.save_job('j1', 's1', 'q1', 'done', result={'answer': 'ok'})
    assert state_store.get_job('j1') is None
    assert len(fake_mysql) == 1
    assert raw.commits == 7


def test_mysql_pool_separates_connections_per_thread(fake_mysql):
    errors = []
    barrier = threading.Barrier(2)

    def worker(name):
        try:
            barrier.wait(timeout=5)
            for _ in range(2):
                state_store.log_query(name, f's-{name}', 'q')
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(f't{i}',)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert not errors
    assert len(fake_mysql) == 2
    assert sorted(c.commits for c in fake_mysql) == [2, 2]
    # 主线程仍使用自己的独立连接
    state_store.log_query('main', 's-main', 'q')
    assert len(fake_mysql) == 3
    assert sorted(c.commits for c in fake_mysql) == [1, 2, 2]
    assert all(cur.closed for c in fake_mysql for cur in c.cursors)


def test_mysql_pool_pings_and_reconnects_when_ping_fails(fake_mysql):
    state_store.log_query('j1', 's1', 'q')
    assert len(fake_mysql) == 1
    first = fake_mysql[0]
    first.ping_error = pymysql.err.OperationalError(2006, 'MySQL server has gone away')
    state_store.log_query('j2', 's1', 'q')
    assert len(fake_mysql) == 2
    assert first.closed
    second = fake_mysql[1]
    assert second.ping_calls == [] and second.commits == 1
    state_store.log_query('j3', 's1', 'q')
    assert len(fake_mysql) == 2
    assert second.ping_calls == [True] and second.commits == 2


def test_mysql_tx_retries_once_on_connection_error(fake_mysql, monkeypatch):
    real_new = state_store._new_mysql_conn

    def new_conn():
        raw = real_new()
        if len(fake_mysql) == 1:
            raw.fail_execute = pymysql.err.OperationalError(2006, 'gone away')
        return raw

    monkeypatch.setattr(state_store, '_new_mysql_conn', new_conn)
    assert state_store.log_query('j1', 's1', 'q') == 1
    assert len(fake_mysql) == 2
    assert fake_mysql[0].closed and fake_mysql[0].commits == 0
    assert fake_mysql[0].rollbacks == 1
    assert fake_mysql[1].commits == 1
    assert 'INSERT INTO query_log' in fake_mysql[1].executed[-1][0]


def test_mysql_tx_retry_is_bounded(fake_mysql, monkeypatch):
    real_new = state_store._new_mysql_conn

    def new_conn():
        raw = real_new()
        raw.fail_execute = pymysql.err.OperationalError(2006, 'gone away')
        return raw

    monkeypatch.setattr(state_store, '_new_mysql_conn', new_conn)
    with pytest.raises(pymysql.err.OperationalError):
        state_store.log_query('j1', 's1', 'q')
    assert len(fake_mysql) == 2
    assert all(c.closed for c in fake_mysql)


def test_mysql_tx_commit_lost_does_not_replay_non_idempotent_write(fake_mysql, monkeypatch):
    # 提交阶段断连（2013）：结果未知（可能已落盘），非幂等写严禁重放，避免重复入库
    real_new = state_store._new_mysql_conn

    def new_conn():
        raw = real_new()

        def _commit_lost():
            raise pymysql.err.OperationalError(2013, 'Lost connection during query')

        raw.commit = _commit_lost
        return raw

    monkeypatch.setattr(state_store, '_new_mysql_conn', new_conn)
    with pytest.raises(pymysql.err.OperationalError):
        state_store.log_query('j1', 's1', 'q')
    assert len(fake_mysql) == 1          # 不重放、不新建连接
    assert fake_mysql[0].closed is True  # 断连连接被销毁
    assert fake_mysql[0].rollbacks == 1


def test_mysql_non_connection_operational_error_not_retried(fake_mysql, monkeypatch):
    # 1205 锁等待属于服务端资源错误，不是断连：不重试、不销毁健康连接
    real_new = state_store._new_mysql_conn

    def new_conn():
        raw = real_new()
        raw.fail_execute = pymysql.err.OperationalError(1205, 'Lock wait timeout exceeded')
        return raw

    monkeypatch.setattr(state_store, '_new_mysql_conn', new_conn)
    with pytest.raises(pymysql.err.OperationalError):
        state_store.log_query('j1', 's1', 'q')
    assert len(fake_mysql) == 1
    assert fake_mysql[0].rollbacks == 1
    assert fake_mysql[0].closed is False


def test_mysql_base_exception_rolls_back_before_returning_conn(fake_mysql, monkeypatch):
    # BaseException（线程取消/KeyboardInterrupt）也要先回滚，不能把脏事务随连接归还复用
    real_new = state_store._new_mysql_conn

    def new_conn():
        raw = real_new()
        raw.fail_execute = KeyboardInterrupt()
        return raw

    monkeypatch.setattr(state_store, '_new_mysql_conn', new_conn)
    with pytest.raises(KeyboardInterrupt):
        state_store.log_query('j1', 's1', 'q')
    assert len(fake_mysql) == 1
    assert fake_mysql[0].rollbacks == 1


def test_mysql_tx_rolls_back_and_reuses_conn_on_generic_error(fake_mysql, monkeypatch):
    real_new = state_store._new_mysql_conn

    def new_conn():
        raw = real_new()
        raw.fail_execute = RuntimeError('boom')
        return raw

    monkeypatch.setattr(state_store, '_new_mysql_conn', new_conn)
    with pytest.raises(RuntimeError):
        state_store.log_query('j1', 's1', 'q')
    assert len(fake_mysql) == 1
    raw = fake_mysql[0]
    assert raw.rollbacks == 1 and raw.commits == 0 and raw.closed is False
    assert all(cur.closed for cur in raw.cursors)
    # 普通异常不销毁连接，下次操作继续复用
    assert state_store.log_query('j2', 's1', 'q') == 1
    assert len(fake_mysql) == 1
    assert raw.commits == 1


def test_mysql_review_decision_guard_sql(fake_mysql):
    # 假连接 rowcount=0：已处理/不存在的记录返回 None，且不写 review_events
    assert state_store.decide_review_item(7, 'rejected', 'bob', 'repeat') is None
    raw = fake_mysql[0]
    assert len(raw.executed) == 1
    sql, params = raw.executed[0]
    assert "UPDATE review_queue SET status=%s" in sql
    assert "status='pending'" in sql
    assert params[4] == 7
    assert raw.commits == 1
    assert state_store.get_review_item(7) is None
    assert 'FROM review_queue WHERE id=%s' in raw.executed[-1][0]


# ---------------- SQLite 默认后端与人工确认状态保护 ----------------

def test_sqlite_default_backend_still_works(temp_sqlite):
    assert state_store._use_mysql() is False
    state_store.init_db()
    state_store.save_job('j-sql', 's-sql', 'q', 'queued', created=1.0)
    assert state_store.get_job('j-sql')['status'] == 'queued'


def test_review_decision_only_pending_no_duplicate_event(temp_sqlite):
    state_store.init_db()
    rid = state_store.add_review_item(
        'job-' + uuid.uuid4().hex[:8], 's1', '合同金额多少',
        {'intent': 'sql', 'answer': '1', 'sql': 'SELECT 1'},
        {'verdict': 'flag', 'requires_human': True})
    first = state_store.decide_review_item(rid, 'approved', 'alice', 'ok', role='finance')
    assert first['status'] == 'approved' and first['reviewer'] == 'alice'
    events_before = [e for e in state_store.list_review_events(200) if e['review_id'] == rid]
    assert [e['action'] for e in events_before] == ['approved', 'enqueued']
    # 已处理记录不可再次决定（改状态/同向重复都不行），不写新事件
    assert state_store.decide_review_item(rid, 'rejected', 'bob', '改主意') is None
    assert state_store.decide_review_item(rid, 'approved', 'bob') is None
    row = state_store.get_review_item(rid)
    assert row['status'] == 'approved' and row['reviewer'] == 'alice'
    assert row['decision_note'] == 'ok'
    events_after = [e for e in state_store.list_review_events(200) if e['review_id'] == rid]
    assert [e['action'] for e in events_after] == ['approved', 'enqueued']
    # 不存在记录 -> None
    assert state_store.decide_review_item(rid + 99999, 'approved') is None
    assert state_store.get_review_item(rid + 99999) is None


def test_review_decision_endpoint_404_and_409_guard(temp_sqlite):
    state_store.init_db()
    rid = state_store.add_review_item(
        'job-' + uuid.uuid4().hex[:8], 's1', '合同金额多少',
        {'intent': 'sql', 'answer': '1', 'sql': 'SELECT 1'},
        {'verdict': 'flag', 'requires_human': True})
    with TestClient(server.app) as client:
        first = client.post(f'/api/review/{rid}/decision',
                            json={'decision': 'approved', 'reviewer': 'finance', 'note': 'ok'})
        assert first.status_code == 200
        assert first.json()['item']['status'] == 'approved'
        again = client.post(f'/api/review/{rid}/decision',
                            json={'decision': 'rejected', 'reviewer': 'finance', 'note': 'x'})
        assert again.status_code == 409
        detail = again.json()['detail']
        assert '已处理' in detail and '不能重复决定' in detail
        # 状态不被覆盖、审计事件不新增
        row = state_store.get_review_item(rid)
        assert row['status'] == 'approved' and row['reviewer'] == 'finance'
        events = [e for e in state_store.list_review_events(200) if e['review_id'] == rid]
        assert [e['action'] for e in events] == ['approved', 'enqueued']
        missing = client.post('/api/review/99999999/decision',
                              json={'decision': 'approved'})
        assert missing.status_code == 404
        assert missing.json()['detail'] == '人工确认记录不存在'
