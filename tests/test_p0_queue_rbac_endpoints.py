# -*- coding: utf-8 -*-
# P0 整改回归：SQLite 内存队列并发占位 / MySQL 事务原子入队 / 侧门 API RBAC / 健康检查外部模型探活
import threading
import time

import pytest
from fastapi.testclient import TestClient

import security
import server
import settings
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
        j = client.get(f'/api/job/{job_id}', headers=headers).json()
        if j.get('status') in ('done', 'error'):
            return j
        time.sleep(0.03)
    raise AssertionError(f'job {job_id} timeout')


# ---------------- 1. SQLite 内存队列：并发 MAX_QUEUE 原子占位 ----------------

def test_sqlite_queue_concurrent_max_queue_atomic(monkeypatch):
    monkeypatch.setattr(server, 'MAX_QUEUE', 1)
    gate = threading.Event()
    entered = threading.Event()

    def blocking_invoke(state, config):
        entered.set()
        gate.wait(5)
        return {'intent': 'chat', 'answer': 'ok', 'source': '闲聊', 'sql': ''}

    monkeypatch.setattr(server.app_graph, 'invoke', blocking_invoke)
    barrier = threading.Barrier(4)
    results = []
    lock = threading.Lock()

    with TestClient(server.app) as client:
        def submit(i):
            barrier.wait(timeout=5)
            r = client.post('/api/chat', json={'question': f'并发问题{i}', 'session_id': f'conc-{i}'})
            with lock:
                results.append((r.status_code, r.json()))

        threads = [threading.Thread(target=submit, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        try:
            codes = sorted(c for c, _ in results)
            assert codes.count(200) == 1, results
            assert all(c in (429, 503) for c in codes if c != 200), results
            accepted = next(body for c, body in results if c == 200)
            assert entered.wait(3)          # 被接受的任务进入执行（占住唯一槽位）
            job_id = accepted['job_id']
            # 槽位占满期间新会话也进不来
            r_extra = client.post('/api/chat', json={'question': '插队', 'session_id': 'conc-extra'})
            assert r_extra.status_code == 503
            gate.set()
            j = _wait_job(client, job_id)
            assert j['status'] == 'done' and j['result']['answer'] == 'ok'
            # 任务完成后槽位释放，后续请求可继续入队并完成
            r_next = client.post('/api/chat', json={'question': '下一问', 'session_id': 'conc-next'})
            assert r_next.status_code == 200, r_next.text
            j2 = _wait_job(client, r_next.json()['job_id'])
            assert j2['status'] == 'done'
        finally:
            gate.set()


def test_sqlite_enqueue_failure_releases_reservation(monkeypatch):
    monkeypatch.setattr(server, 'MAX_QUEUE', 1)
    monkeypatch.setattr(server.app_graph, 'invoke',
                        lambda state, config: {'intent': 'chat', 'answer': 'ok',
                                               'source': '闲聊', 'sql': ''})
    orig_save_job = state_store.save_job

    def boom(*args, **kwargs):
        raise RuntimeError('db down')

    monkeypatch.setattr(state_store, 'save_job', boom)
    with TestClient(server.app) as client:
        r = client.post('/api/chat', json={'question': '你好', 'session_id': 'fail-s1'})
        assert r.status_code == 503
        # 失败后占位必须释放：无内存 job 泄漏、无队列泄漏
        active = [j for j in server._jobs.values() if j['status'] in ('queued', 'running')]
        assert active == []
        assert server._job_q.qsize() == 0
        # 恢复后同一会话/新会话可正常入队（槽位未泄漏）
        monkeypatch.setattr(state_store, 'save_job', orig_save_job)
        r2 = client.post('/api/chat', json={'question': '你好', 'session_id': 'fail-s1'})
        assert r2.status_code == 200, r2.text
        assert _wait_job(client, r2.json()['job_id'])['status'] == 'done'


# ---------------- 2. MySQL 原子入队（state_store + server 分支） ----------------

class _MySQLFakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self.lastrowid = 0
        self.rowcount = 0
        self._one = None

    def execute(self, sql, params=None):
        self.conn.executed.append((sql, params))
        self.lastrowid = 0
        self.rowcount = 0
        self._one = None
        resp = self.conn._next_response(sql)
        if resp:
            self.lastrowid = resp.get('lastrowid', 0)
            self.rowcount = resp.get('rowcount', 0)
            self._one = resp.get('row')
        return self.rowcount

    def fetchone(self):
        return self._one

    def fetchall(self):
        return []

    def close(self):
        pass


class _MySQLFakeConn:
    def __init__(self, responses=None):
        self.responses = list(responses or [])
        self.executed = []
        self.commits = 0
        self.rollbacks = 0
        self.closed = False

    def _next_response(self, sql):
        for i, (needle, resp) in enumerate(self.responses):
            if needle in sql:
                self.responses.pop(i)
                return resp
        return None

    def cursor(self):
        return _MySQLFakeCursor(self)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True


def _use_fake_mysql_store(monkeypatch, responses=None):
    conn = _MySQLFakeConn(responses)
    monkeypatch.setattr(state_store, 'STATE_BACKEND', 'mysql')
    monkeypatch.setattr(state_store, '_mysql_connect', lambda: conn)
    monkeypatch.setattr(state_store, '_get_conn',
                        lambda: (_ for _ in ()).throw(AssertionError('不应调用 SQLite')))
    return conn


def test_mysql_enqueue_atomic_ok_inserts_job_and_log_in_one_tx(monkeypatch):
    conn = _use_fake_mysql_store(monkeypatch, responses=[
        ('GET_LOCK', {'row': (1,)}),
        ('SELECT job_id FROM jobs WHERE session_id', {'row': None}),
        ("SELECT COUNT(*) FROM jobs WHERE status='queued'", {'row': (0,)}),
        ('INSERT INTO query_log', {'lastrowid': 7}),
        ('INSERT INTO jobs', {'rowcount': 1}),
        ('RELEASE_LOCK', {'row': (1,)}),
    ])
    res = state_store.enqueue_job_atomic(
        'j1', 's1', 'q', 1, created=1.0, role='finance', dept='工程部',
        kind='chat', request_id='req-1', ua='UA')
    assert res == {'status': 'ok', 'job_id': 'j1', 'log_id': 7}
    sqls = [s for s, _ in conn.executed]
    assert any('INSERT INTO query_log' in s for s in sqls)
    assert any('INSERT INTO jobs' in s for s in sqls)
    assert any('RELEASE_LOCK' in s for s in sqls)
    insert_params = next(p for s, p in conn.executed if 'INSERT INTO jobs' in s)
    assert insert_params[0] == 'j1' and insert_params[3] == 'queued'
    assert ('finance', '工程部', 'chat', 'req-1', 7) == insert_params[5:10]
    # 业务提交 1 次 + RELEASE_LOCK 后显式提交 1 次（避免空事务随连接归还）
    assert conn.commits == 2 and conn.rollbacks == 0 and conn.closed


def test_mysql_enqueue_atomic_session_active_rejects_without_writes(monkeypatch):
    conn = _use_fake_mysql_store(monkeypatch, responses=[
        ('GET_LOCK', {'row': (1,)}),
        ('SELECT job_id FROM jobs WHERE session_id', {'row': ('j-old',)}),
        ('RELEASE_LOCK', {'row': (1,)}),
    ])
    res = state_store.enqueue_job_atomic('j2', 's1', 'q', 10)
    assert res == {'status': 'session_active'}
    sqls = [s for s, _ in conn.executed]
    assert not any('INSERT INTO' in s for s in sqls)
    assert any('RELEASE_LOCK' in s for s in sqls)
    assert conn.rollbacks == 1 and conn.commits == 1 and conn.closed


def test_mysql_enqueue_atomic_queue_full_rejects_without_writes(monkeypatch):
    conn = _use_fake_mysql_store(monkeypatch, responses=[
        ('GET_LOCK', {'row': (1,)}),
        ('SELECT job_id FROM jobs WHERE session_id', {'row': None}),
        ("SELECT COUNT(*) FROM jobs WHERE status='queued'", {'row': (1,)}),
        ('RELEASE_LOCK', {'row': (1,)}),
    ])
    res = state_store.enqueue_job_atomic('j3', 's2', 'q', 1)
    assert res == {'status': 'queue_full', 'waiting': 1}
    sqls = [s for s, _ in conn.executed]
    assert not any('INSERT INTO' in s for s in sqls)
    assert any('RELEASE_LOCK' in s for s in sqls)
    assert conn.rollbacks == 1 and conn.commits == 1 and conn.closed


def test_mysql_enqueue_atomic_lock_busy(monkeypatch):
    conn = _use_fake_mysql_store(monkeypatch, responses=[
        ('GET_LOCK', {'row': (0,)}),
    ])
    res = state_store.enqueue_job_atomic('j4', 's3', 'q', 10)
    assert res == {'status': 'busy'}
    sqls = [s for s, _ in conn.executed]
    assert not any('INSERT INTO' in s for s in sqls)
    assert not any('RELEASE_LOCK' in s for s in sqls)   # 没拿到锁不应释放别人的锁
    assert conn.rollbacks == 1 and conn.closed


def test_enqueue_job_atomic_requires_mysql_backend(monkeypatch):
    monkeypatch.setattr(state_store, 'STATE_BACKEND', 'sqlite')
    with pytest.raises(RuntimeError):
        state_store.enqueue_job_atomic('j5', 's1', 'q', 10)


def test_server_mysql_branch_uses_atomic_enqueue(monkeypatch):
    _clear_auth_env(monkeypatch)
    monkeypatch.setattr(server, 'ACCESS_TOKEN', '')
    monkeypatch.setattr(state_store, 'STATE_BACKEND', 'mysql')
    calls = []
    result_box = {'value': {'status': 'ok', 'job_id': 'j-atomic', 'log_id': 1}}

    def fake_enqueue(job_id, session_id, question, max_queue, created=None, role=None,
                     dept=None, kind=None, request_id=None, ua=''):
        calls.append({'job_id': job_id, 'session_id': session_id, 'max_queue': max_queue,
                      'role': role, 'dept': dept})
        out = dict(result_box['value'])
        if out.get('status') == 'ok':
            out['job_id'] = job_id
        return out

    monkeypatch.setattr(state_store, 'init_db', lambda: None)
    monkeypatch.setattr(state_store, 'ensure_job_columns', lambda: True)
    monkeypatch.setattr(state_store, 'reclaim_expired_jobs', lambda now=None: 0)
    monkeypatch.setattr(state_store, 'enqueue_job_atomic', fake_enqueue)
    monkeypatch.setattr(state_store, 'queue_position', lambda job_id: 0)
    monkeypatch.setattr(server, '_start_mysql_workers', lambda: 0)
    monkeypatch.setattr(server, '_start_scheduler', lambda: None)

    with TestClient(server.app) as client:
        r = client.post('/api/chat', json={'question': '你好', 'session_id': 'ms-ok',
                                           'role': 'finance', 'dept': '工程部'})
        assert r.status_code == 200, r.text
        assert r.json()['status'] == 'queued' and r.json()['queue_position'] == 0
        assert calls[-1]['max_queue'] == server.MAX_QUEUE
        assert calls[-1]['role'] == 'finance' and calls[-1]['dept'] == '工程部'

        result_box['value'] = {'status': 'session_active'}
        assert client.post('/api/chat', json={'question': '你好', 'session_id': 'ms-ok'}).status_code == 429

        result_box['value'] = {'status': 'queue_full', 'waiting': 1}
        assert client.post('/api/chat', json={'question': '你好', 'session_id': 'ms-full'}).status_code == 503

        result_box['value'] = {'status': 'busy'}
        assert client.post('/api/chat', json={'question': '你好', 'session_id': 'ms-busy'}).status_code == 503


# ---------------- 3. 侧门 API RBAC（/api/table_sample、/api/query_rows） ----------------

class _EndpointCursor:
    def __init__(self, conn):
        self.conn = conn
        self.description = None
        self._one = None
        self._all = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, args=None):
        self.conn.executed.append((sql, args))
        # 模拟数据库参数绑定：把 %s 占位符替换成实参，供 rows_for 判断部门过滤是否生效
        bound = sql or ''
        for a in (args or ()):
            bound = bound.replace('%s', str(a), 1)
        low = (bound or '').lower()
        self.description = None
        self._one = None
        self._all = None
        if 'information_schema' in low:
            self._all = [('paid_amount',), ('unpaid_amount',)]
            return
        if 'count(*)' in low:
            self._one = (len(self.conn.rows_for(bound)),)
            return
        self.description = [(c,) for c in ('contract_no', 'dept', 'paid_amount')]
        self._all = self.conn.rows_for(bound)

    def fetchone(self):
        return self._one

    def fetchall(self):
        return self._all or []

    def close(self):
        pass


class _EndpointConn:
    def __init__(self):
        self.executed = []
        self.closed = False

    def cursor(self):
        return _EndpointCursor(self)

    def close(self):
        self.closed = True

    def rows_for(self, sql):
        # 模拟数据库行级隔离：显式查“其他部门”无行；带“工程部”只返回本部门行；无条件返回全部
        if '其他部门' in sql:
            return []
        if '工程部' in sql:
            return [('HT-OWN', '工程部', 100)]
        return [('HT-OWN', '工程部', 100), ('HT-OTHER', '采购部', 200)]


def _install_fake_endpoint_db(monkeypatch):
    conn = _EndpointConn()
    monkeypatch.setattr(server.pymysql, 'connect', lambda **kw: conn)
    return conn


def test_table_sample_rbac_disabled_keeps_legacy_behavior(monkeypatch):
    _clear_auth_env(monkeypatch)
    monkeypatch.setattr(server, 'RBAC_ENABLED', False)
    conn = _install_fake_endpoint_db(monkeypatch)
    with TestClient(server.app) as client:
        # RBAC 关闭：auditor 也能拉 fin_report_tb（旧行为），且不注入 dept 条件
        r = client.get('/api/table_sample',
                       params={'table': 'fin_report_tb', 'role': 'auditor'})
        assert r.status_code == 200
        assert not any('dept' in s.lower() for s, _ in conn.executed)


def test_table_sample_rbac_blocks_auditor_fin_report(monkeypatch):
    _clear_auth_env(monkeypatch)
    monkeypatch.setattr(server, 'RBAC_ENABLED', True)
    _install_fake_endpoint_db(monkeypatch)
    with TestClient(server.app) as client:
        assert client.get('/api/table_sample',
                          params={'table': 'fin_report_tb', 'role': 'auditor'}).status_code == 403
        # RBAC 开启但缺角色 / 未知角色：fail-closed
        assert client.get('/api/table_sample', params={'table': 'payment_tb'}).status_code == 403
        assert client.get('/api/table_sample',
                          params={'table': 'payment_tb', 'role': 'guest'}).status_code == 403


def test_table_sample_rbac_finance_dept_scope_and_negative_filter(monkeypatch):
    _clear_auth_env(monkeypatch)
    monkeypatch.setattr(server, 'RBAC_ENABLED', True)
    conn = _install_fake_endpoint_db(monkeypatch)
    with TestClient(server.app) as client:
        r = client.get('/api/table_sample', params={
            'table': 'payment_tb', 'role': 'finance', 'dept': '工程部',
            'limit': 5, 'offset': 2, 'negative': 1})
        assert r.status_code == 200, r.text
        data = r.json()
        assert data['rows'] == [['HT-OWN', '工程部', 100]]
        sqls = [s for s, _ in conn.executed]
        count_sqls = [s for s in sqls if 'COUNT(*)' in s]
        select_sqls = [s for s in sqls if s.startswith('SELECT *')]
        assert count_sqls and all('工程部' in s for s in count_sqls)
        assert select_sqls and all('工程部' in s for s in select_sqls)
        # negative 过滤 + 部门范围 + LIMIT/OFFSET 同时保留
        neg_sqls = [s for s in sqls if 'paid_amount' in s and 'COUNT(*)' in s]
        assert any('工程部' in s and '< 0' in s for s in neg_sqls)
        sel_sql, sel_args = next((s, a) for s, a in conn.executed if s.startswith('SELECT *'))
        assert '工程部' in sel_sql and '< 0' in sel_sql
        assert 'LIMIT %s OFFSET %s' in sel_sql and tuple(sel_args) == (5, 2)


def test_table_sample_rbac_admin_sees_all_and_no_dept_table_unchanged(monkeypatch):
    _clear_auth_env(monkeypatch)
    monkeypatch.setattr(server, 'RBAC_ENABLED', True)
    conn = _install_fake_endpoint_db(monkeypatch)
    with TestClient(server.app) as client:
        r = client.get('/api/table_sample', params={'table': 'payment_tb', 'role': 'admin'})
        assert r.status_code == 200
        assert len(r.json()['rows']) == 2
        assert not any('工程部' in s for s, _ in conn.executed)
        r2 = client.get('/api/table_sample', params={
            'table': 'contract_tb', 'role': 'finance', 'dept': '工程部'})
        assert r2.status_code == 200
        sqls = [s for s, _ in conn.executed if 'contract_tb' in s]
        assert sqls and all('dept' not in s.lower() for s in sqls)


def test_table_sample_auth_identity_overrides_query_params(monkeypatch):
    _clear_auth_env(monkeypatch)
    monkeypatch.setenv('CHATBI_AUTH_ENABLED', '1')
    monkeypatch.setenv('CHATBI_TRUST_PROXY_AUTH', '1')
    monkeypatch.setattr(server, 'RBAC_ENABLED', True)
    conn = _install_fake_endpoint_db(monkeypatch)
    headers = {'X-Auth-User': 'alice', 'X-Auth-Role': 'finance', 'X-Auth-Dept': 'Engineering'}
    with TestClient(server.app) as client:
        r = client.get('/api/table_sample', params={
            'table': 'payment_tb', 'role': 'admin', 'dept': '其他部门'}, headers=headers)
        assert r.status_code == 200, r.text
        sqls = [s for s, _ in conn.executed]
        assert any('Engineering' in s for s in sqls)
        assert not any('其他部门' in s for s in sqls)
        # 角色令牌 auditor 伪造 role=admin 拉 fin_report_tb → 403
        monkeypatch.setenv('CHATBI_TRUST_PROXY_AUTH', '0')
        monkeypatch.setenv('CHATBI_ROLE_TOKENS', 'auditor=tokenC')
        r2 = client.get('/api/table_sample',
                        params={'table': 'fin_report_tb', 'role': 'admin'},
                        headers={'Authorization': 'Bearer tokenC'})
        assert r2.status_code == 403


def test_query_rows_rbac_disabled_keeps_legacy_behavior(monkeypatch):
    _clear_auth_env(monkeypatch)
    monkeypatch.setattr(server, 'RBAC_ENABLED', False)
    conn = _install_fake_endpoint_db(monkeypatch)
    with TestClient(server.app) as client:
        r = client.get('/api/query_rows', params={
            'sql': "SELECT ytd_amount FROM fin_report_tb WHERE report_month='202608'",
            'role': 'auditor'})
        assert r.status_code == 200, r.text
        assert not any('dept' in s.lower() for s, _ in conn.executed)


def test_query_rows_rbac_blocks_unauthorized_table(monkeypatch):
    _clear_auth_env(monkeypatch)
    monkeypatch.setattr(server, 'RBAC_ENABLED', True)
    _install_fake_endpoint_db(monkeypatch)
    with TestClient(server.app) as client:
        r = client.get('/api/query_rows', params={
            'sql': "SELECT ytd_amount FROM fin_report_tb WHERE report_month='202608'",
            'role': 'auditor'})
        assert r.status_code == 403
        # 缺角色 / 未知角色 fail-closed
        assert client.get('/api/query_rows', params={
            'sql': 'SELECT SUM(paid_amount) FROM payment_tb'}).status_code == 403
        assert client.get('/api/query_rows', params={
            'sql': 'SELECT SUM(paid_amount) FROM payment_tb', 'role': 'guest'}).status_code == 403


def test_query_rows_rbac_finance_forced_dept_scope(monkeypatch):
    _clear_auth_env(monkeypatch)
    monkeypatch.setattr(server, 'RBAC_ENABLED', True)
    conn = _install_fake_endpoint_db(monkeypatch)
    with TestClient(server.app) as client:
        # 普通查询：自动注入本部门条件
        r = client.get('/api/query_rows', params={
            'sql': 'SELECT SUM(paid_amount) FROM payment_tb',
            'role': 'finance', 'dept': '工程部'})
        assert r.status_code == 200, r.text
        assert r.json()['rows'] == [['HT-OWN', '工程部', 100]]
        # 部门值走参数化绑定（%s），不拼进 SQL 文本
        bound_args = [a for _, args in conn.executed for a in (args or ())]
        assert any('工程部' in str(a) for a in bound_args)
        sqls = [s for s, _ in conn.executed]
        assert all('工程部' not in s for s in sqls)

        # 显式写其他部门条件：必须叠加本部门范围，不能拿到其他部门行
        conn.executed.clear()
        r2 = client.get('/api/query_rows', params={
            'sql': "SELECT SUM(paid_amount) FROM payment_tb WHERE dept='其他部门'",
            'role': 'finance', 'dept': '工程部'})
        assert r2.status_code == 200, r2.text
        body = r2.json()
        assert body['rows'] == [] and body['matched'] == 0
        bound_args2 = [a for _, args in conn.executed for a in (args or ())]
        assert any('工程部' in str(a) for a in bound_args2)


def test_query_rows_rbac_admin_full_access(monkeypatch):
    _clear_auth_env(monkeypatch)
    monkeypatch.setattr(server, 'RBAC_ENABLED', True)
    conn = _install_fake_endpoint_db(monkeypatch)
    with TestClient(server.app) as client:
        r = client.get('/api/query_rows', params={
            'sql': 'SELECT SUM(paid_amount) FROM payment_tb', 'role': 'admin', 'dept': '工程部'})
        assert r.status_code == 200, r.text
        assert len(r.json()['rows']) == 2
        assert not any('工程部' in s for s, _ in conn.executed)


def test_query_rows_auth_identity_overrides_query_params(monkeypatch):
    _clear_auth_env(monkeypatch)
    monkeypatch.setenv('CHATBI_AUTH_ENABLED', '1')
    monkeypatch.setenv('CHATBI_ROLE_TOKENS', 'auditor=tokenC,finance=tokenB')
    monkeypatch.setattr(server, 'RBAC_ENABLED', True)
    _install_fake_endpoint_db(monkeypatch)
    with TestClient(server.app) as client:
        r = client.get('/api/query_rows', params={
            'sql': "SELECT ytd_amount FROM fin_report_tb WHERE report_month='202608'",
            'role': 'admin'}, headers={'Authorization': 'Bearer tokenC'})
        assert r.status_code == 403


# ---------------- 4. /api/health 外部审查模型探活 ----------------

def test_health_probes_external_llm_when_multi_agent_enabled(monkeypatch):
    monkeypatch.setattr(server, '_ping_mysql', lambda: True)
    monkeypatch.setattr(server, '_ping_ollama', lambda: True)
    monkeypatch.setattr(server, '_ping_embedding', lambda: True)
    monkeypatch.setattr(settings, 'MULTI_AGENT_ENABLED', True)
    monkeypatch.setattr(server, 'OPENAI_BASE_URL', 'https://api.deepseek.com')
    monkeypatch.setattr(server, 'OPENAI_API_KEY', 'sk-test')
    probed = []
    monkeypatch.setattr(server, '_ping_openai_compatible',
                        lambda base, key='': (probed.append((base, key)) or True))
    with TestClient(server.app) as client:
        h = client.get('/api/health').json()
    assert probed == [('https://api.deepseek.com', 'sk-test')]
    assert h['checks']['external_llm'] == 'ok'
    assert h['status'] == 'ok'
    # 外部模型不可达 → 健康降级
    monkeypatch.setattr(server, '_ping_openai_compatible', lambda base, key='': False)
    with TestClient(server.app) as client:
        h2 = client.get('/api/health').json()
    assert h2['checks']['external_llm'] == 'down'
    assert h2['status'] == 'degraded'


def test_health_skips_external_llm_by_default_or_without_key(monkeypatch):
    monkeypatch.setattr(server, '_ping_mysql', lambda: True)
    monkeypatch.setattr(server, '_ping_ollama', lambda: True)
    monkeypatch.setattr(server, '_ping_embedding', lambda: True)
    probed = []
    monkeypatch.setattr(server, '_ping_openai_compatible',
                        lambda base, key='': (probed.append((base, key)) or True))
    # 默认（多 Agent 关闭）不探活、checks 结构保持旧样
    monkeypatch.setattr(settings, 'MULTI_AGENT_ENABLED', False)
    monkeypatch.setattr(server, 'OPENAI_BASE_URL', 'https://api.deepseek.com')
    monkeypatch.setattr(server, 'OPENAI_API_KEY', 'sk-test')
    with TestClient(server.app) as client:
        h = client.get('/api/health').json()
    assert h['checks'] == {'mysql': 'ok', 'ollama': 'ok'}
    assert probed == []
    # 开启多 Agent 但未配置 Key 也不探活
    monkeypatch.setattr(settings, 'MULTI_AGENT_ENABLED', True)
    monkeypatch.setattr(server, 'OPENAI_API_KEY', '')
    with TestClient(server.app) as client:
        h2 = client.get('/api/health').json()
    assert h2['checks'] == {'mysql': 'ok', 'ollama': 'ok'}
    assert probed == []


# ---------------- A3 审计整改：query_rows AST 改写 + dept 参数化绑定 ----------------

def test_query_rows_dept_special_chars_are_parameterized(monkeypatch):
    _clear_auth_env(monkeypatch)
    monkeypatch.setattr(server, 'RBAC_ENABLED', True)
    conn = _install_fake_endpoint_db(monkeypatch)
    with TestClient(server.app) as client:
        for dept in ["工程\\部", "工程'部", "工程%部", "工程部' OR '1'='1", "工程部--"]:
            conn.executed.clear()
            r = client.get('/api/query_rows', params={
                'sql': 'SELECT SUM(paid_amount) FROM payment_tb',
                'role': 'finance', 'dept': dept})
            assert r.status_code == 200, (dept, r.text)
            sqls = [s for s, _ in conn.executed]
            args = [a for _, a in conn.executed for a in (a or ()) if isinstance(a, str)]
            assert sqls and all('%s' in s for s in sqls)      # 部门条件走占位符
            assert all(dept not in s for s in sqls)           # 特殊字符不拼进 SQL 文本
            assert dept in args                               # 值只出现在绑定参数里


def test_query_rows_rejects_union_and_comment_injection(monkeypatch):
    _clear_auth_env(monkeypatch)
    monkeypatch.setattr(server, 'RBAC_ENABLED', True)
    _install_fake_endpoint_db(monkeypatch)
    with TestClient(server.app) as client:
        bad = ('SELECT SUM(paid_amount) FROM payment_tb '
               'UNION SELECT SUM(paid_amount) FROM payment_tb')
        assert client.get('/api/query_rows', params={'sql': bad, 'role': 'admin'}).status_code == 400
        bad2 = "SELECT * FROM payment_tb WHERE dept='a' OR 1=1 -- "
        assert client.get('/api/query_rows', params={'sql': bad2, 'role': 'admin'}).status_code == 400
