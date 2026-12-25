# -*- coding: utf-8 -*-
# state_store 双后端（SQLite 默认 / MySQL）单测：离线不依赖真实 MySQL，真实库冒烟用 CHATBI_TEST_MYSQL=1 显式开启
import os
import re
import sqlite3
import time
from pathlib import Path

import pytest

import settings
import state_store

ROOT = Path(__file__).resolve().parents[1]


class _FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self.lastrowid = 0
        self.rowcount = 0
        self._one = None
        self._all = None

    def execute(self, sql, params=None):
        self.conn.executed.append((sql, params))
        self.lastrowid = 0
        self.rowcount = 0
        self._one = None
        self._all = None
        resp = self.conn._next_response(sql)
        if resp:
            self.rowcount = resp.get('rowcount', 0)
            self.lastrowid = resp.get('lastrowid', 0)
            self._one = resp.get('row')
            self._all = resp.get('rows')
        return self.rowcount

    def fetchone(self):
        return self._one

    def fetchall(self):
        return self._all if self._all is not None else []


class _FakeConn:
    """按 SQL 片段匹配预置响应，记录全部 SQL 与事务动作；只模拟 state_store 用到的调用面。"""

    def __init__(self, responses=None, executed=None):
        self.responses = list(responses or [])
        self.executed = executed if executed is not None else []
        self.commits = 0
        self.rollbacks = 0
        self.closed = False
        self.fail_sql = []

    def _next_response(self, sql):
        for i, (needle, resp) in enumerate(self.responses):
            if needle in sql:
                self.responses.pop(i)
                return resp
        return None

    def cursor(self):
        return _FakeCursor(self)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True


def _use_fake_mysql(monkeypatch, responses=None):
    conn = _FakeConn(responses)
    monkeypatch.setattr(state_store, 'STATE_BACKEND', 'mysql')
    monkeypatch.setattr(state_store, '_mysql_connect', lambda: conn)
    # 确保 MySQL 后端不会悄悄走 SQLite
    monkeypatch.setattr(state_store, '_get_conn',
                        lambda: (_ for _ in ()).throw(AssertionError('不应调用 SQLite')))
    return conn


# ---------------- 默认后端与 DDL 文件 ----------------

def test_settings_state_backend_defaults_to_sqlite():
    if os.getenv('CHATBI_STATE_BACKEND'):
        pytest.skip('环境显式设置了 CHATBI_STATE_BACKEND')
    assert settings.STATE_BACKEND == 'sqlite'
    assert state_store.STATE_BACKEND == 'sqlite'
    assert state_store.STATE_DB == settings.STATE_DB
    assert settings.WORKER_CONCURRENCY >= 1
    assert settings.JOB_LEASE_SECONDS >= 10


def test_sql_file_contains_required_tables_and_indexes():
    text = (ROOT / 'sql' / 'state_tables_mysql.sql').read_text(encoding='utf-8')
    tables = set(re.findall(r'CREATE TABLE IF NOT EXISTS\s+(\w+)', text, re.I))
    assert tables == {'jobs', 'audit', 'feedback', 'query_log', 'review_queue', 'review_events', 'resource_owners'}
    assert 'utf8mb4' in text and 'ENGINE=InnoDB' in text
    # 租约列
    assert 'worker_id' in text and 'lease_until' in text
    # 索引（统一去空白后断言列组合）
    flat = re.sub(r'\s+', ' ', text)
    assert re.search(r'KEY\s+\w+\s*\(\s*status\s*,\s*created\s*\)', flat)
    assert re.search(r'KEY\s+\w+\s*\(\s*session_id\s*,\s*status\s*\)', flat)
    assert re.search(r'KEY\s+\w+\s*\(\s*status\s*,\s*ts\s*\)', flat)
    assert re.search(r'KEY\s+\w+\s*\(\s*ts\s*\)', flat)
    # Python 内嵌 DDL 与 SQL 文件保持同一套表/索引
    py_ddl = '\n'.join(state_store._MYSQL_DDL)
    assert set(re.findall(r'CREATE TABLE IF NOT EXISTS\s+(\w+)', py_ddl, re.I)) == tables
    py_flat = re.sub(r'\s+', ' ', py_ddl)
    for pat in (r'\(status, created\)', r'\(session_id, status\)', r'\(status, ts\)', r'\(ts\)'):
        assert re.search(pat, py_flat)


# ---------------- MySQL 后端（fake 连接） ----------------

def test_mysql_init_db_executes_idempotent_ddl(monkeypatch):
    conn = _use_fake_mysql(monkeypatch)
    state_store.init_db()
    assert len(conn.executed) == len(state_store._MYSQL_DDL) == 7
    sqls = '\n'.join(s for s, _ in conn.executed)
    for table in ('jobs', 'audit', 'feedback', 'query_log', 'review_queue', 'review_events', 'resource_owners'):
        assert f'CREATE TABLE IF NOT EXISTS {table}' in sqls
    assert sqls.count('utf8mb4') >= 6
    assert conn.commits == 1 and conn.closed


def test_mysql_query_and_job_functions(monkeypatch):
    conn = _use_fake_mysql(monkeypatch, responses=[
        ('INSERT INTO query_log', {'lastrowid': 11}),
        ('SELECT job_id,session_id', {'row': (
            'j1', 's1', 'q', 'done', 1.0, 2.0, 3.0, '{"answer": "123"}', None)}),
    ])
    assert state_store.log_query('j1', 's1', '问题', ua='UA' * 300) == 11
    # log_id 为空时不建连
    state_store.finish_query(0, 'sql', 'src', 'done', 10)
    assert len(conn.executed) == 1
    state_store.finish_query(11, 'sql', 'SQL查询 1 行', 'done', 25)
    sql, params = conn.executed[-1]
    assert 'UPDATE query_log SET intent=%s' in sql and params[0] == 'sql'
    state_store.save_job('j1', 's1', 'q', 'done', created=1.0, started=2.0,
                         finished=3.0, result={'answer': '123'})
    sql, params = conn.executed[-1]
    assert 'ON DUPLICATE KEY UPDATE' in sql
    assert params[0] == 'j1' and '"answer": "123"' in params[7]
    assert state_store.get_job('j1') == {
        'job_id': 'j1', 'session_id': 's1', 'question': 'q', 'status': 'done',
        'created': 1.0, 'started': 2.0, 'finished': 3.0,
        'result': {'answer': '123'}, 'error': None}
    assert state_store.get_job('missing') is None
    # 所有操作都应正常提交并关闭连接
    assert conn.commits >= 5 and conn.closed


def test_mysql_interrupt_audit_feedback(monkeypatch):
    conn = _use_fake_mysql(monkeypatch, responses=[
        ('UPDATE jobs SET status=', {'rowcount': 2}),
        ('SELECT COUNT(*) FROM audit', {'row': (7,)}),
        ('SELECT id FROM feedback WHERE job_id', {'row': (5,)}),
        ('SELECT id FROM feedback WHERE job_id', {'row': None}),
        ('SELECT rating, COUNT(*) FROM feedback', {'rows': [(1, 3), (-1, 1), (0, 9)]}),
    ])
    assert state_store.mark_interrupted() == 2
    assert '服务重启中断' in conn.executed[-1][1][0]
    state_store.save_audit({'request_id': 'r1', 'job_id': 'j1', 'question': 'q' * 2000,
                            'intent': 'sql', 'sql': 'SELECT 1', 'answer_len': 3,
                            'latency_ms': 12.5})
    assert 'INSERT INTO audit' in conn.executed[-1][0]
    assert state_store.count_audit() == 7
    state_store.add_feedback('j1', 's1', 1, '好', question='q')
    assert 'UPDATE feedback SET ts=%s' in conn.executed[-1][0]
    state_store.add_feedback('j2', 's1', -1, '差', question='q')
    assert 'INSERT INTO feedback' in conn.executed[-1][0]
    assert state_store.feedback_stats() == {
        'feedback_total': 4, 'feedback_up': 3, 'feedback_down': 1}


def test_mysql_review_functions(monkeypatch):
    row = (9, 100.0, 'job-r', 's1', 'q', 'sql', 'ans', 'SELECT 1', '{"verdict": "flag"}',
           'pending', None, None, None)
    decided = (9, 100.0, 'job-r', 's1', 'q', 'sql', 'ans', 'SELECT 1', '{"verdict": "flag"}',
               'approved', 'alice', 'ok', 200.0)
    conn = _use_fake_mysql(monkeypatch, responses=[
        ('SELECT id FROM review_queue', {'row': None}),
        ('INSERT INTO review_queue', {'lastrowid': 9}),
        ('SELECT id FROM review_queue', {'row': (9,)}),
        ('SELECT r.id,r.ts', {'rows': [row]}),
        ('UPDATE review_queue SET status', {'rowcount': 1}),
        ('SELECT id,ts,job_id', {'row': decided}),
        ('UPDATE review_queue SET status', {'rowcount': 0}),
        ('SELECT id,ts,review_id', {'rows': [(3, 300.0, 9, 'job-r', 'approved', 'alice', 'finance', 'ok')]}),
        ('SELECT status, COUNT(*)', {'rows': [('pending', 2), ('approved', 1)]}),
    ])
    rid = state_store.add_review_item('job-r', 's1', 'q',
                                      {'intent': 'sql', 'answer': 'ans', 'sql': 'SELECT 1'},
                                      {'verdict': 'flag', 'requires_human': True, 'ignored': 1})
    assert rid == 9
    insert_sql, insert_params = conn.executed[1]
    assert 'INSERT INTO review_queue' in insert_sql
    assert '"verdict": "flag"' in insert_params[7] and 'ignored' not in insert_params[7]
    # review_events 入队审计
    assert 'INSERT INTO review_events' in conn.executed[2][0]
    # 同一 job 幂等：直接返回已有 id，不再插入
    assert state_store.add_review_item('job-r', 's1', 'q', {}, {}) == 9
    items = state_store.list_review_items('pending', limit=999)
    assert items[0]['id'] == 9 and items[0]['status'] == 'pending'
    assert items[0]['meta'] == {'verdict': 'flag'}
    assert 'LIMIT %s' in conn.executed[-1][0]
    done = state_store.decide_review_item(9, 'approved', 'alice', 'ok', role='finance')
    assert done['status'] == 'approved' and done['reviewer'] == 'alice'
    assert 'INSERT INTO review_events' in conn.executed[-1][0]
    assert state_store.decide_review_item(999, 'rejected') is None
    with pytest.raises(ValueError):
        state_store.decide_review_item(9, 'auto')
    events = state_store.list_review_events(20)
    assert events[0]['action'] == 'approved' and events[0]['review_id'] == 9
    assert state_store.review_stats() == {
        'review_pending': 2, 'review_approved': 1, 'review_rejected': 0, 'review_total': 3}
    assert conn.closed


def test_mysql_queue_claim_heartbeat_reclaim(monkeypatch):
    now = time.time()
    claimed_row = ('j1', 's1', 'q', 'running', 1.0, now, None, None, None, 'w1', now + 60)
    conn = _use_fake_mysql(monkeypatch, responses=[
        ('FOR UPDATE SKIP LOCKED', {'row': ('j1',)}),
        ('UPDATE jobs SET status=\'running\'', {'rowcount': 1}),
        ('SELECT job_id,session_id', {'row': claimed_row}),
        ('FOR UPDATE SKIP LOCKED', {'row': None}),
        ("UPDATE jobs SET lease_until", {'rowcount': 1}),
        ("UPDATE jobs SET lease_until", {'rowcount': 0}),
        ("UPDATE jobs SET status='queued'", {'rowcount': 3}),
    ])
    job = state_store.claim_next_job('w1', lease_seconds=60)
    select_sql, select_params = conn.executed[0]
    assert 'FOR UPDATE SKIP LOCKED' in select_sql and 'status=\'queued\'' in select_sql
    assert 'lease_until IS NOT NULL AND lease_until < %s' in select_sql
    assert isinstance(select_params[0], float)
    update_sql, update_params = conn.executed[1]
    assert 'status=\'running\'' in update_sql and update_params[0] == 'w1'
    assert update_params[2] == pytest.approx(select_params[0] + 60, abs=1.0)
    assert job['job_id'] == 'j1' and job['status'] == 'running'
    assert job['worker_id'] == 'w1' and job['lease_until'] == now + 60
    assert job['result'] is None
    # 队列空：返回 None 且不执行 UPDATE
    executed_before = len(conn.executed)
    assert state_store.claim_next_job('w2') is None
    assert len(conn.executed) == executed_before + 1
    # 心跳续租：拥有者成功 / 非拥有者失败
    assert state_store.heartbeat_job('j1', 'w1', 30) is True
    hb_sql, hb_params = conn.executed[-1]
    assert "status='running'" in hb_sql and hb_params[1] == 'j1' and hb_params[2] == 'w1'
    assert state_store.heartbeat_job('j1', 'w2', 30) is False
    # 回收过期租约：返回受影响行数，参数为指定 now
    assert state_store.reclaim_expired_jobs(now=1234.5) == 3
    rec_sql, rec_params = conn.executed[-1]
    assert "status='queued'" in rec_sql and 'lease_until < %s' in rec_sql
    assert rec_params == (1234.5,)
    assert conn.closed


def test_mysql_tx_rolls_back_on_error(monkeypatch):
    conn = _use_fake_mysql(monkeypatch)
    monkeypatch.setattr(conn, '_next_response', lambda sql: (_ for _ in ()).throw(RuntimeError('db down')))
    with pytest.raises(RuntimeError):
        state_store.log_query('j1', 's1', 'q')
    assert conn.rollbacks == 1 and conn.commits == 0 and conn.closed


# ---------------- A4 审计整改：Fencing Token + 释放锁异常不静默 ----------------

def test_mysql_save_job_fencing_rejects_stale_worker(monkeypatch):
    # 租约过期被回收/被新 worker 领取后，旧 worker 迟到回写：条件更新命中 0 行 → 丢弃并返回 False
    conn = _use_fake_mysql(monkeypatch, responses=[('UPDATE jobs SET status=%s', {'rowcount': 0})])
    ok = state_store.save_job('j1', 's1', 'q', 'done', finished=3.0, result={'answer': 'old'},
                              worker_id='w-old', lease_token='tok-old')
    assert ok is False
    sql, params = conn.executed[-1]
    assert "worker_id=%s AND lease_token=%s AND status='running'" in sql
    assert params[-3:] == ('j1', 'w-old', 'tok-old')


def test_mysql_save_job_fencing_accepts_current_worker(monkeypatch):
    conn = _use_fake_mysql(monkeypatch, responses=[('UPDATE jobs SET status=%s', {'rowcount': 1})])
    ok = state_store.save_job('j1', 's1', 'q', 'done', finished=3.0,
                              worker_id='w-new', lease_token='tok-new')
    assert ok is True


def test_enqueue_atomic_release_lock_failure_invalidates_connection(monkeypatch):
    class _Conn(_FakeConn):
        def __init__(self):
            super().__init__(responses=[
                ('GET_LOCK', {'row': (1,)}),
                ('SELECT job_id FROM jobs WHERE session_id', {'row': None}),
                ("SELECT COUNT(*) FROM jobs WHERE status='queued'", {'row': (0,)}),
                ('INSERT INTO query_log', {'lastrowid': 1}),
                ('INSERT INTO jobs', {'rowcount': 1}),
            ])
            self.destroyed = False

        def cursor(self):
            cur = super().cursor()
            orig = cur.execute

            def execute(sql, params=None):
                if 'RELEASE_LOCK' in sql:
                    raise RuntimeError('lock release failed')
                return orig(sql, params)

            cur.execute = execute
            return cur

        def destroy(self):
            self.destroyed = True

    conn = _Conn()
    monkeypatch.setattr(state_store, 'STATE_BACKEND', 'mysql')
    monkeypatch.setattr(state_store, '_mysql_connect', lambda: conn)
    monkeypatch.setattr(state_store, '_get_conn',
                        lambda: (_ for _ in ()).throw(AssertionError('不应调用 SQLite')))
    res = state_store.enqueue_job_atomic('j1', 's1', 'q', 1)
    assert res['status'] == 'ok'
    # 释放锁失败不能静默吞：销毁连接（不把可能持锁的坏连接归还线程本地缓存）
    assert conn.destroyed is True


# ---------------- SQLite 默认后端：租约队列真实往返 ----------------

@pytest.fixture()
def temp_sqlite(tmp_path, monkeypatch):
    monkeypatch.setattr(state_store, 'STATE_BACKEND', 'sqlite')
    monkeypatch.setattr(state_store, 'STATE_DB', str(tmp_path / 'state.sqlite'))
    monkeypatch.setattr(state_store, '_conn', None)
    yield
    conn = state_store._conn
    if conn is not None:
        conn.close()


def test_sqlite_queue_lease_claim_heartbeat_reclaim(temp_sqlite):
    state_store.init_db()
    state_store.save_job('j1', 's1', 'q1', 'queued', created=1.0)
    state_store.save_job('j2', 's2', 'q2', 'queued', created=2.0)
    job = state_store.claim_next_job('w1', lease_seconds=60)
    assert job['job_id'] == 'j1' and job['status'] == 'running'
    assert job['worker_id'] == 'w1' and job['lease_until'] > time.time()
    job2 = state_store.claim_next_job('w2', lease_seconds=60)
    assert job2['job_id'] == 'j2' and job2['worker_id'] == 'w2'
    assert state_store.claim_next_job('w3') is None
    # 心跳：只有持有者可续租
    assert state_store.heartbeat_job('j1', 'w2', 60) is False
    assert state_store.heartbeat_job('j1', 'w1', 120) is True
    old_lease = state_store.get_job('j1')
    assert old_lease['status'] == 'running'
    # 模拟租约过期：running 任务可被直接认领
    conn = state_store._conn
    conn.execute("UPDATE jobs SET lease_until=? WHERE job_id='j1'", (time.time() - 10,))
    conn.commit()
    claimed = state_store.claim_next_job('w2', lease_seconds=60)
    assert claimed['job_id'] == 'j1' and claimed['worker_id'] == 'w2'
    # reclaim：过期 running 回 queued 并清空持有者
    conn.execute("UPDATE jobs SET lease_until=? WHERE job_id='j2'", (time.time() - 10,))
    conn.commit()
    assert state_store.reclaim_expired_jobs() == 1
    j2 = state_store.get_job('j2')
    assert j2['status'] == 'queued'
    assert state_store.get_job('j2')['status'] == 'queued'
    assert conn.execute("SELECT worker_id, lease_until FROM jobs WHERE job_id='j2'").fetchone() == (None, None)
    # 未过期的 running 不回收
    assert state_store.reclaim_expired_jobs(now=time.time() - 1000) == 0


def test_sqlite_legacy_jobs_table_gets_lease_columns(tmp_path, monkeypatch):
    db_path = tmp_path / 'legacy.sqlite'
    raw = sqlite3.connect(db_path)
    raw.execute('''CREATE TABLE jobs (
        job_id TEXT PRIMARY KEY, session_id TEXT, question TEXT, status TEXT,
        created REAL, started REAL, finished REAL, result_json TEXT, error TEXT)''')
    raw.execute("INSERT INTO jobs(job_id, session_id, question, status, created) "
                "VALUES('old1', 's', 'q', 'queued', 1.0)")
    raw.commit()
    raw.close()
    monkeypatch.setattr(state_store, 'STATE_BACKEND', 'sqlite')
    monkeypatch.setattr(state_store, 'STATE_DB', str(db_path))
    monkeypatch.setattr(state_store, '_conn', None)
    try:
        state_store.init_db()
        cols = {r[1] for r in state_store._conn.execute('PRAGMA table_info(jobs)').fetchall()}
        assert {'worker_id', 'lease_until'} <= cols
        claimed = state_store.claim_next_job('w1', lease_seconds=30)
        assert claimed['job_id'] == 'old1' and claimed['status'] == 'running'
    finally:
        if state_store._conn is not None:
            state_store._conn.close()


# ---------------- 可选：真实 MySQL 冒烟（默认跳过） ----------------

@pytest.mark.skipif(os.getenv('CHATBI_TEST_MYSQL') != '1',
                    reason='需要 CHATBI_TEST_MYSQL=1 且配置可访问的 MySQL')
def test_mysql_real_smoke(monkeypatch):
    import pymysql

    try:
        probe = pymysql.connect(**dict(settings.DB), connect_timeout=2)
        probe.close()
    except Exception as exc:
        pytest.skip(f'MySQL 不可达: {exc}')

    monkeypatch.setattr(state_store, 'STATE_BACKEND', 'mysql')
    state_store.init_db()
    suffix = f'smoke-{int(time.time() * 1000)}'
    state_store.save_job(suffix, 's-smoke', 'q', 'queued', created=time.time())
    try:
        state_store.log_query(suffix, 's-smoke', 'q')
        state_store.save_audit({'job_id': suffix, 'question': 'q'})
        rid = state_store.add_review_item(suffix, 's-smoke', 'q',
                                          {'intent': 'sql', 'answer': '1'}, {'verdict': 'flag'})
        assert state_store.decide_review_item(rid, 'approved', 'smoke')['status'] == 'approved'
        claimed = state_store.claim_next_job('smoke-worker', lease_seconds=30)
        assert claimed is not None and claimed['status'] == 'running'
        assert state_store.heartbeat_job(claimed['job_id'], 'smoke-worker', 30) is True
        assert state_store.reclaim_expired_jobs(now=time.time() + 10 ** 9) >= 1
    finally:
        conn = pymysql.connect(**dict(settings.DB))
        try:
            with conn.cursor() as cur:
                cur.execute('DELETE FROM jobs WHERE job_id=%s', (suffix,))
                cur.execute('DELETE FROM review_queue WHERE job_id=%s', (suffix,))
                cur.execute('DELETE FROM review_events WHERE job_id=%s', (suffix,))
                cur.execute('DELETE FROM audit WHERE job_id=%s', (suffix,))
                cur.execute('DELETE FROM query_log WHERE job_id=%s', (suffix,))
            conn.commit()
        finally:
            conn.close()
