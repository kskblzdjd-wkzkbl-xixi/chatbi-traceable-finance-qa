# -*- coding: utf-8 -*-
# D1 升级：MySQL 状态队列 + worker 池 + 身份绑定单测（全程离线，不依赖真实 MySQL / 网络）
import json
import sqlite3
import time
import uuid

import pytest
from fastapi.testclient import TestClient

import server
import state_store

_AUTH_ENV_KEYS = (
    'CHATBI_AUTH_ENABLED', 'CHATBI_AUTH_SECRET', 'CHATBI_ROLE_TOKENS',
    'CHATBI_TRUST_PROXY_AUTH', 'CHATBI_ACCESS_TOKEN', 'CHATBI_ACCESS_TOKEN_ROLE',
)


def _clear_auth_env(monkeypatch):
    for k in _AUTH_ENV_KEYS:
        monkeypatch.delenv(k, raising=False)


def _wait_job(client, job_id, headers=None, timeout=5.0):
    headers = headers or {}
    deadline = time.time() + timeout
    while time.time() < deadline:
        resp = client.get(f'/api/job/{job_id}', headers=headers)
        assert resp.status_code == 200, resp.text
        j = resp.json()
        if j.get('status') in ('done', 'error'):
            return j
        time.sleep(0.03)
    raise AssertionError(f'job {job_id} timeout')


# ---------------- 内存假 MySQL 状态库（server 层路径，不发真实 SQL） ----------------

class _MemStore:
    def __init__(self):
        self.jobs = {}
        self.logs = []
        self.finishes = []
        self.audits = []
        self.heartbeats = []
        self.reclaimed = []
        self.claim_calls = []
        self.claim_queue = []
        self.forced_queue_size = None
        self.init_calls = 0
        self.mark_interrupted_calls = 0

    def init_db(self):
        self.init_calls += 1

    def ensure_job_columns(self):
        return True

    def reclaim_expired_jobs(self, now=None):
        self.reclaimed.append(now)
        return 1

    def mark_interrupted(self):
        self.mark_interrupted_calls += 1
        return 99

    def log_query(self, job_id, session_id, question, ua=''):
        lid = len(self.logs) + 1
        self.logs.append({'id': lid, 'job_id': job_id, 'session_id': session_id,
                          'question': question, 'ua': ua})
        return lid

    def finish_query(self, log_id, intent='', source='', status='', elapsed_ms=None):
        self.finishes.append({'log_id': log_id, 'intent': intent, 'source': source,
                              'status': status, 'elapsed_ms': elapsed_ms})

    def save_job(self, job_id, session_id, question, status, created=None, started=None,
                 finished=None, result=None, error=None, role=None, dept=None,
                 kind=None, request_id=None, log_id=None, worker_id=None, lease_token=None):
        row = dict(self.jobs.get(job_id) or {})
        row.update({'job_id': job_id, 'session_id': session_id, 'question': question,
                    'status': status,
                    'created': created if created is not None else row.get('created'),
                    'started': started if started is not None else row.get('started'),
                    'finished': finished,
                    'result': result if result is not None else row.get('result'),
                    'error': error})
        for k, v in (('role', role), ('dept', dept), ('kind', kind),
                     ('request_id', request_id), ('log_id', log_id)):
            if v is not None:
                row[k] = v
        if status in ('done', 'error'):
            row.pop('worker_id', None)
            row.pop('lease_until', None)
            row.pop('lease_token', None)
        self.jobs[job_id] = row

    def get_job(self, job_id):
        row = self.jobs.get(job_id)
        return dict(row) if row else None

    def queue_size(self):
        if self.forced_queue_size is not None:
            return self.forced_queue_size
        return sum(1 for j in self.jobs.values() if j.get('status') == 'queued')

    def _queued_sorted(self):
        rows = [j for j in self.jobs.values() if j.get('status') == 'queued']
        return sorted(rows, key=lambda j: (j.get('created') or 0, j.get('job_id') or ''))

    def queue_position(self, job_id):
        row = self.jobs.get(job_id)
        if not row or row.get('status') != 'queued':
            return None
        ids = [j['job_id'] for j in self._queued_sorted()]
        return ids.index(job_id) if job_id in ids else None

    def session_has_active_job(self, session_id):
        return any(j.get('session_id') == session_id and j.get('status') in ('queued', 'running')
                   for j in self.jobs.values())

    def claim_next_job(self, worker_id, lease_seconds=120):
        self.claim_calls.append({'worker_id': worker_id, 'lease_seconds': lease_seconds})
        if not self.claim_queue:
            return None
        job = self.claim_queue.pop(0)
        if job is None:
            return None
        job = dict(job)
        job['status'] = 'running'
        job['worker_id'] = worker_id
        job['lease_token'] = f'tok-{worker_id}-{job["job_id"]}'
        self.jobs[job['job_id']] = {**self.jobs.get(job['job_id'], {}), **job}
        return job

    def heartbeat_job(self, job_id, worker_id, lease_seconds=120, lease_token=None):
        self.heartbeats.append((job_id, worker_id, lease_seconds, lease_token))
        return True

    def save_audit(self, record):
        self.audits.append(record)

    def feedback_stats(self):
        return {'feedback_total': 0, 'feedback_up': 0, 'feedback_down': 0}

    def review_stats(self):
        return {'review_pending': 0, 'review_approved': 0,
                'review_rejected': 0, 'review_total': 0}

    def count_audit(self):
        return len(self.audits)


def _patch_mem_store(monkeypatch, store):
    monkeypatch.setattr(state_store, 'STATE_BACKEND', 'mysql')
    for name in ('init_db', 'ensure_job_columns', 'reclaim_expired_jobs', 'mark_interrupted',
                 'log_query', 'finish_query', 'save_job', 'get_job', 'queue_size',
                 'queue_position', 'session_has_active_job', 'claim_next_job',
                 'heartbeat_job', 'save_audit', 'feedback_stats', 'review_stats',
                 'count_audit'):
        monkeypatch.setattr(state_store, name, getattr(store, name))


# ---------------- MySQL 后端：API 队列/状态/健康检查 ----------------

def test_mysql_endpoint_db_queue_metadata_status_and_limits(monkeypatch):
    _clear_auth_env(monkeypatch)
    monkeypatch.setattr(server, 'ACCESS_TOKEN', '')
    store = _MemStore()
    _patch_mem_store(monkeypatch, store)
    monkeypatch.setattr(server, '_start_mysql_workers', lambda: 0)
    monkeypatch.setattr(server, '_start_scheduler', lambda: None)
    monkeypatch.setattr(server, '_ping_mysql', lambda: True)
    monkeypatch.setattr(server, '_ping_llm', lambda: True)
    monkeypatch.setattr(server, '_ping_embedding', lambda: True)
    with TestClient(server.app) as client:
        q_before = server._job_q.qsize()
        r = client.post('/api/chat', json={'question': '你好', 'session_id': 'm-s1',
                                           'role': 'finance', 'dept': '工程部'},
                        headers={'X-Request-Id': 'req-abc'})
        assert r.status_code == 200, r.text
        data = r.json()
        assert data['status'] == 'queued' and data['queue_position'] == 0
        jid = data['job_id']
        # MySQL 后端不把任务放进进程内队列（DB 为唯一事实源）
        assert server._job_q.qsize() == q_before
        row = store.jobs[jid]
        assert row['status'] == 'queued' and row['kind'] == 'chat'
        assert row['role'] == 'finance' and row['dept'] == '工程部'
        assert row['request_id'] == 'req-abc' and row['log_id'] == 1

        # 同会话活跃检查走 DB 助手 → 429
        assert client.post('/api/chat', json={'question': '再来', 'session_id': 'm-s1'}).status_code == 429
        # 队列上限走 DB 助手 → 503
        store.forced_queue_size = server.MAX_QUEUE
        assert client.post('/api/chat', json={'question': '新会话', 'session_id': 'm-s2'}).status_code == 503
        store.forced_queue_size = None

        # /api/health 保留旧 keys，并上报 state_backend + DB 队列深度
        store.forced_queue_size = 3
        h = client.get('/api/health').json()
        assert h['state_backend'] == 'mysql' and h['queue_len'] == 3
        assert h['checks'] == {'mysql': 'ok', 'ollama': 'ok'}
        store.forced_queue_size = None

        # /api/job 从 DB 读取：queued 位次来自 DB
        store.jobs['m-old'] = {'job_id': 'm-old', 'session_id': 'm-old', 'question': 'q',
                               'status': 'queued', 'created': 1.0, 'result': None, 'error': None}
        store.jobs[jid]['created'] = 2.0
        s = client.get(f'/api/job/{jid}').json()
        assert s['status'] == 'queued' and s['queue_position'] == 1 and 'eta_s' in s

        # running / done / error 均以 DB 为准；stale running 不得误报“服务重启中断”
        store.jobs[jid]['status'] = 'running'
        assert client.get(f'/api/job/{jid}').json() == {'status': 'running'}
        store.jobs[jid].update({'status': 'done',
                                'result': {'answer': '42', 'intent': 'chat', 'source': '闲聊'}})
        s = client.get(f'/api/job/{jid}').json()
        assert s['status'] == 'done' and s['result']['answer'] == '42'
        store.jobs[jid].update({'status': 'error', 'error': 'boom'})
        assert client.get(f'/api/job/{jid}').json() == {'status': 'error', 'error': 'boom'}
        assert client.get('/api/job/missing').status_code == 404


def test_mysql_startup_reclaims_not_mark_interrupted(monkeypatch):
    store = _MemStore()
    _patch_mem_store(monkeypatch, store)
    started = []
    monkeypatch.setattr(server, '_start_mysql_workers', lambda: (started.append(1) or 2))
    monkeypatch.setattr(server, '_start_scheduler', lambda: None)
    server._on_startup()
    assert store.init_calls == 1
    assert len(store.reclaimed) == 1
    assert store.mark_interrupted_calls == 0
    assert started == [1]


def test_sqlite_startup_still_marks_interrupted(monkeypatch):
    store = _MemStore()
    _patch_mem_store(monkeypatch, store)
    monkeypatch.setattr(state_store, 'STATE_BACKEND', 'sqlite')
    monkeypatch.setattr(server, '_start_scheduler', lambda: None)
    server._on_startup()
    assert store.mark_interrupted_calls == 1
    assert not store.reclaimed


# ---------------- MySQL worker 池：claim / heartbeat / done & error 落库 ----------------

def test_mysql_worker_threads_execute_persist_and_heartbeat(monkeypatch):
    store = _MemStore()
    _patch_mem_store(monkeypatch, store)
    monkeypatch.setattr(server.settings, 'WORKER_CONCURRENCY', 1)
    monkeypatch.setattr(server.settings, 'JOB_LEASE_SECONDS', 1)

    def invoke(state, config):
        if state.get('question') == 'boom':
            raise RuntimeError('worker boom')
        time.sleep(0.8)
        return {'intent': 'chat', 'answer': 'done-answer', 'source': '闲聊', 'sql': ''}

    monkeypatch.setattr(server.app_graph, 'invoke', invoke)
    done_job = {'job_id': 'mw-done', 'session_id': 's1', 'question': '你好', 'status': 'running',
                'created': 1.0, 'started': 1.0, 'role': 'finance', 'dept': '工程部',
                'kind': 'chat', 'request_id': 'req-1', 'log_id': 11}
    err_job = {'job_id': 'mw-err', 'session_id': 's2', 'question': 'boom', 'status': 'running',
               'created': 2.0, 'started': 2.0, 'role': 'admin', 'dept': '审计部',
               'kind': 'chat', 'request_id': 'req-2', 'log_id': 12}
    store.claim_queue = [done_job, err_job]
    try:
        assert server._start_mysql_workers() == 1
        deadline = time.time() + 6
        while time.time() < deadline:
            if (store.jobs.get('mw-done', {}).get('status') == 'done'
                    and store.jobs.get('mw-err', {}).get('status') == 'error'):
                break
            time.sleep(0.05)
        assert store.jobs['mw-done']['status'] == 'done'
        assert store.jobs['mw-done']['result']['answer'] == 'done-answer'
        assert (store.jobs['mw-done']['role'], store.jobs['mw-done']['dept'],
                store.jobs['mw-done']['kind'], store.jobs['mw-done']['request_id'],
                store.jobs['mw-done']['log_id']) == ('finance', '工程部', 'chat', 'req-1', 11)
        assert store.jobs['mw-err']['status'] == 'error'
        assert 'worker boom' in store.jobs['mw-err']['error']
        assert store.jobs['mw-err']['role'] == 'admin'
        assert store.claim_calls and store.claim_calls[0]['lease_seconds'] == 1
        assert any(h[0] == 'mw-done' for h in store.heartbeats)
        statuses = {f['log_id']: f['status'] for f in store.finishes}
        assert statuses.get(11) == 'done' and statuses.get(12) == 'error'
    finally:
        server._stop_mysql_workers(timeout=3)


# ---------------- state_store: MySQL/SQLite 元数据与队列助手 ----------------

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
    def __init__(self, responses=None):
        self.responses = list(responses or [])
        self.executed = []
        self.commits = 0
        self.closed = False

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
        pass

    def close(self):
        self.closed = True


def _use_fake_mysql(monkeypatch, responses=None):
    conn = _FakeConn(responses)
    monkeypatch.setattr(state_store, 'STATE_BACKEND', 'mysql')
    monkeypatch.setattr(state_store, '_mysql_connect', lambda: conn)
    monkeypatch.setattr(state_store, '_get_conn',
                        lambda: (_ for _ in ()).throw(AssertionError('不应调用 SQLite')))
    return conn


def test_mysql_job_metadata_save_get_claim(monkeypatch):
    now = time.time()
    meta_row = ('j1', 's1', 'q', 'done', 1.0, 2.0, 3.0, '{"answer": "ok"}', None,
                'finance', '工程部', 'chat', 'req-1', 7)
    claimed_row = ('j2', 's2', 'q2', 'running', 1.0, now, None, None, None, 'w1', now + 60,
                   'tok-w1', 'admin', '采购部', 'agent', 'req-2', 8)
    conn = _use_fake_mysql(monkeypatch, responses=[
        ('INSERT INTO jobs', {'rowcount': 1}),
        ('SELECT job_id,session_id', {'row': meta_row}),
        ('FOR UPDATE SKIP LOCKED', {'row': ('j2',)}),
        ("UPDATE jobs SET status='running'", {'rowcount': 1}),
        ('SELECT job_id,session_id', {'row': claimed_row}),
    ])
    state_store.save_job('j1', 's1', 'q', 'done', created=1.0, started=2.0, finished=3.0,
                         result={'answer': 'ok'}, role='finance', dept='工程部',
                         kind='chat', request_id='req-1', log_id=7)
    sql, params = conn.executed[-1]
    for col in ('role', 'dept', 'kind', 'request_id', 'log_id'):
        assert col in sql
    assert params[0] == 'j1'
    assert params[7] == json.dumps({'answer': 'ok'}, ensure_ascii=False)
    assert params[-5:] == ('finance', '工程部', 'chat', 'req-1', 7)
    # 终态保存清理租约持有者（worker_id / lease_until）
    assert 'worker_id=IF' in sql and 'lease_until=IF' in sql

    job = state_store.get_job('j1')
    assert job['result'] == {'answer': 'ok'}
    assert (job['role'], job['dept'], job['kind'], job['request_id'], job['log_id']) == (
        'finance', '工程部', 'chat', 'req-1', 7)

    claimed = state_store.claim_next_job('w1', lease_seconds=60)
    assert 'FOR UPDATE SKIP LOCKED' in conn.executed[2][0]
    assert claimed['job_id'] == 'j2' and claimed['status'] == 'running'
    assert claimed['worker_id'] == 'w1' and claimed['lease_until'] == now + 60
    assert claimed['lease_token'] == 'tok-w1'
    assert (claimed['role'], claimed['dept'], claimed['kind'],
            claimed['request_id'], claimed['log_id']) == ('admin', '采购部', 'agent', 'req-2', 8)
    assert conn.closed


def test_mysql_queue_helpers(monkeypatch):
    _use_fake_mysql(monkeypatch, responses=[
        ('SELECT COUNT(*) FROM jobs', {'row': (4,)}),
        ('SELECT status, created', {'row': ('queued', 2.0)}),
        ('SELECT COUNT(*) FROM jobs', {'row': (1,)}),
        ('SELECT status, created', {'row': ('running', 2.0)}),
        ('SELECT job_id FROM jobs WHERE session_id', {'row': ('jx',)}),
        ('SELECT job_id FROM jobs WHERE session_id', {'row': None}),
    ])
    assert state_store.queue_size() == 4
    assert state_store.queue_position('j2') == 1
    assert state_store.queue_position('j3') is None
    assert state_store.session_active_job('s1') == 'jx'
    assert state_store.session_has_active_job('s2') is False


@pytest.fixture()
def temp_sqlite(tmp_path, monkeypatch):
    monkeypatch.setattr(state_store, 'STATE_BACKEND', 'sqlite')
    monkeypatch.setattr(state_store, 'STATE_DB', str(tmp_path / 'state.sqlite'))
    monkeypatch.setattr(state_store, '_conn', None)
    yield
    conn = state_store._conn
    if conn is not None:
        conn.close()


def test_sqlite_job_metadata_roundtrip_and_queue_helpers(temp_sqlite):
    state_store.init_db()
    state_store.save_job('js1', 's1', 'q1', 'queued', created=1.0, role='admin',
                         dept='审计部', kind='agent', request_id='r1', log_id=9)
    row = state_store.get_job('js1')
    assert (row['role'], row['dept'], row['kind'], row['request_id'], row['log_id']) == (
        'admin', '审计部', 'agent', 'r1', 9)
    claimed = state_store.claim_next_job('w1', lease_seconds=60)
    assert claimed['job_id'] == 'js1' and claimed['worker_id'] == 'w1'
    assert (claimed['role'], claimed['dept'], claimed['kind'],
            claimed['request_id'], claimed['log_id']) == ('admin', '审计部', 'agent', 'r1', 9)
    # 旧签名调用（不传元数据）保持兼容，且 COALESCE 保留已有元数据；终态保存清空租约
    state_store.save_job('js1', 's1', 'q1', 'done', created=1.0, started=claimed['started'],
                         finished=3.0, result={'answer': 'ok'})
    row_done = state_store.get_job('js1')
    assert row_done['status'] == 'done'
    assert (row_done['role'], row_done['dept'], row_done['kind'],
            row_done['request_id'], row_done['log_id']) == ('admin', '审计部', 'agent', 'r1', 9)
    conn = state_store._conn
    assert conn.execute("SELECT worker_id, lease_until FROM jobs WHERE job_id='js1'").fetchone() == (None, None)

    state_store.save_job('js2', 's1', 'q2', 'queued', created=5.0)
    state_store.save_job('js3', 's2', 'q3', 'queued', created=6.0)
    assert state_store.queue_size() == 2
    assert state_store.queue_position('js3') == 1
    assert state_store.queue_position('js1') is None
    assert state_store.session_has_active_job('s1') is True
    assert state_store.session_has_active_job('s2') is True
    assert state_store.session_has_active_job('nope') is False


def test_sqlite_legacy_jobs_table_gets_metadata_columns(tmp_path, monkeypatch):
    db_path = tmp_path / 'legacy_meta.sqlite'
    raw = sqlite3.connect(db_path)
    raw.execute('''CREATE TABLE jobs (
        job_id TEXT PRIMARY KEY, session_id TEXT, question TEXT, status TEXT,
        created REAL, started REAL, finished REAL, result_json TEXT, error TEXT)''')
    raw.commit()
    raw.close()
    monkeypatch.setattr(state_store, 'STATE_BACKEND', 'sqlite')
    monkeypatch.setattr(state_store, 'STATE_DB', str(db_path))
    monkeypatch.setattr(state_store, '_conn', None)
    try:
        state_store.init_db()
        cols = {r[1] for r in state_store._conn.execute('PRAGMA table_info(jobs)').fetchall()}
        assert {'worker_id', 'lease_until', 'role', 'dept', 'kind',
                'request_id', 'log_id'} <= cols
        state_store.save_job('oldm', 's', 'q', 'queued', created=1.0, role='finance',
                             dept='工程部', kind='chat')
        claimed = state_store.claim_next_job('w1', lease_seconds=30)
        assert claimed['job_id'] == 'oldm'
        assert claimed['role'] == 'finance' and claimed['dept'] == '工程部'
    finally:
        if state_store._conn is not None:
            state_store._conn.close()


# ---------------- 身份绑定：认证关闭回归 / 开启后 401 与角色覆盖 / 审批门禁 ----------------

def test_auth_disabled_preserves_token_gate(monkeypatch):
    _clear_auth_env(monkeypatch)
    monkeypatch.setattr(server, 'ACCESS_TOKEN', 'secret123')
    with TestClient(server.app) as client:
        assert client.get('/api/stats').status_code == 401
        assert client.get('/api/stats', headers={'X-Access-Token': 'secret123'}).status_code == 200
        assert client.get('/api/stats?token=secret123').status_code == 200


def test_auth_enabled_missing_or_invalid_identity_401(monkeypatch):
    _clear_auth_env(monkeypatch)
    monkeypatch.setenv('CHATBI_AUTH_ENABLED', '1')
    monkeypatch.setenv('CHATBI_ROLE_TOKENS', 'admin=tokenA,finance=tokenB,auditor=tokenC')
    with TestClient(server.app) as client:
        assert client.post('/api/chat', json={'question': '你好', 'session_id': 'auth-unauth'}).status_code == 401
        assert client.post('/api/chat', json={'question': '你好', 'session_id': 'auth-unauth'},
                           headers={'Authorization': 'Bearer wrong'}).status_code == 401
        # 只伪造请求体 role=admin 不放行
        assert client.post('/api/chat', json={'question': '你好', 'session_id': 'auth-unauth',
                                              'role': 'admin'}).status_code == 401
        assert client.get('/api/stats').status_code == 401
        assert client.get('/api/stats', headers={'Authorization': 'Bearer tokenA'}).status_code == 200


def test_auth_role_token_overrides_body_role_dept(monkeypatch):
    _clear_auth_env(monkeypatch)
    monkeypatch.setenv('CHATBI_AUTH_ENABLED', '1')
    monkeypatch.setenv('CHATBI_ROLE_TOKENS', 'admin=tokenA,finance=tokenB,auditor=tokenC')
    monkeypatch.setattr(server.app_graph, 'invoke',
                        lambda state, config: {'intent': 'chat', 'answer': 'ok',
                                               'source': '闲聊', 'sql': ''})
    headers = {'Authorization': 'Bearer tokenB'}
    sid = 't-auth-token-' + uuid.uuid4().hex[:8]
    with TestClient(server.app) as client:
        r = client.post('/api/chat', json={'question': '你好', 'session_id': sid,
                                           'role': 'admin', 'dept': '伪造部'},
                        headers=headers)
        assert r.status_code == 200, r.text
        jid = r.json()['job_id']
        assert _wait_job(client, jid, headers=headers)['status'] == 'done'
    row = state_store.get_job(jid)
    assert row['role'] == 'finance'          # 令牌角色覆盖请求体 admin
    assert row.get('dept') is None           # 角色令牌无部门，忽略请求体 dept
    assert row['kind'] == 'chat'


def test_auth_proxy_identity_overrides_body_role_dept(monkeypatch):
    _clear_auth_env(monkeypatch)
    monkeypatch.setenv('CHATBI_AUTH_ENABLED', '1')
    monkeypatch.setenv('CHATBI_TRUST_PROXY_AUTH', '1')
    monkeypatch.setattr(server.app_graph, 'invoke',
                        lambda state, config: {'intent': 'chat', 'answer': 'ok',
                                               'source': '闲聊', 'sql': ''})
    headers = {'X-Auth-User': 'alice', 'X-Auth-Role': 'finance',
               'X-Auth-Dept': 'Engineering', 'X-Request-Id': 'req-auth-proxy'}
    sid = 't-auth-proxy-' + uuid.uuid4().hex[:8]
    with TestClient(server.app) as client:
        r = client.post('/api/chat', json={'question': '你好', 'session_id': sid,
                                           'role': 'admin', 'dept': '伪造部'},
                        headers=headers)
        assert r.status_code == 200, r.text
        jid = r.json()['job_id']
        assert _wait_job(client, jid, headers=headers)['status'] == 'done'
    row = state_store.get_job(jid)
    assert row['role'] == 'finance' and row['dept'] == 'Engineering'
    assert row['request_id'] == 'req-auth-proxy'


def test_auth_review_decision_binding_and_auditor_403(monkeypatch):
    _clear_auth_env(monkeypatch)
    monkeypatch.setenv('CHATBI_AUTH_ENABLED', '1')
    monkeypatch.setenv('CHATBI_ROLE_TOKENS', 'admin=tokenA,finance=tokenB,auditor=tokenC')
    monkeypatch.setattr(server, 'RBAC_ENABLED', False)   # 认证开启时也必须强制 admin/finance 门禁
    rid = state_store.add_review_item(
        'auth-rev-' + uuid.uuid4().hex[:10], 's-auth', 'q',
        {'intent': 'sql', 'answer': '1'}, {'verdict': 'flag', 'requires_human': True})
    with TestClient(server.app) as client:
        # 无身份 → 401
        assert client.post(f'/api/review/{rid}/decision',
                           json={'decision': 'approved', 'role': 'admin'}).status_code == 401
        # auditor 令牌 + 请求体伪造 role=admin → 403，不能靠 body 提权
        forbidden = client.post(f'/api/review/{rid}/decision',
                                headers={'Authorization': 'Bearer tokenC'},
                                json={'decision': 'approved', 'role': 'admin',
                                      'reviewer': 'spoof'})
        assert forbidden.status_code == 403
        # finance 令牌 + 请求体 role=auditor → 200，角色/审批人来自令牌
        ok = client.post(f'/api/review/{rid}/decision',
                         headers={'Authorization': 'Bearer tokenB'},
                         json={'decision': 'approved', 'role': 'auditor',
                               'reviewer': 'spoof'})
        assert ok.status_code == 200, ok.text
        item = ok.json()['item']
        assert item['status'] == 'approved' and item['reviewer'] == 'token:finance'
    ev = next(e for e in state_store.list_review_events(200)
              if e['review_id'] == rid and e['action'] == 'approved')
    assert ev['role'] == 'finance' and ev['reviewer'] == 'token:finance'

    rid2 = state_store.add_review_item(
        'auth-rev-' + uuid.uuid4().hex[:10], 's-auth', 'q',
        {'intent': 'sql', 'answer': '1'}, {'verdict': 'flag', 'requires_human': True})
    with TestClient(server.app) as client:
        admin_ok = client.post(f'/api/review/{rid2}/decision',
                               headers={'Authorization': 'Bearer tokenA'},
                               json={'decision': 'rejected', 'role': 'auditor'})
        assert admin_ok.status_code == 200
        assert admin_ok.json()['item']['status'] == 'rejected'
        assert admin_ok.json()['item']['reviewer'] == 'token:admin'
