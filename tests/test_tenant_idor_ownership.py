# -*- coding: utf-8 -*-
"""P0-1 多租户 / IDOR：job 归属、审核队列归属、会话键隔离。"""
import time
import uuid

from fastapi.testclient import TestClient

import server
import state_store

_AUTH_KEYS = (
    'CHATBI_AUTH_ENABLED', 'CHATBI_AUTH_SECRET', 'CHATBI_ROLE_TOKENS',
    'CHATBI_TRUST_PROXY_AUTH', 'CHATBI_ACCESS_TOKEN', 'CHATBI_ACCESS_TOKEN_ROLE',
)


def _clear_auth_env(monkeypatch):
    for k in _AUTH_KEYS:
        monkeypatch.delenv(k, raising=False)


def _wait_job(client, jid, headers):
    deadline = time.time() + 5
    j = {}
    while time.time() < deadline:
        j = client.get(f'/api/job/{jid}', headers=headers).json()
        if j.get('status') in ('done', 'error'):
            break
        time.sleep(0.03)
    return j


def _proxy_headers(user, role='user', tenant='default', dept=''):
    h = {'X-Auth-User': user, 'X-Auth-Role': role, 'X-Auth-Tenant': tenant}
    if dept:
        h['X-Auth-Dept'] = dept
    return h


def test_job_owner_isolation_and_admin_cross_tenant(monkeypatch):
    _clear_auth_env(monkeypatch)
    monkeypatch.setenv('CHATBI_AUTH_ENABLED', '1')
    monkeypatch.setenv('CHATBI_TRUST_PROXY_AUTH', '1')
    monkeypatch.setattr(server.app_graph, 'invoke',
                        lambda state, config: {'intent': 'chat', 'answer': 'ok',
                                               'source': '闲聊', 'sql': ''})
    alice = _proxy_headers('alice', 'user', 'tenantA')
    bob = _proxy_headers('bob', 'user', 'tenantB')
    admin = _proxy_headers('root', 'admin', 'tenantB')
    sid = 'shared-sid-' + uuid.uuid4().hex[:8]
    with TestClient(server.app) as client:
        r = client.post('/api/chat', json={'question': '你好', 'session_id': sid}, headers=alice)
        assert r.status_code == 200, r.text
        jid = r.json()['job_id']
        assert _wait_job(client, jid, alice)['status'] == 'done'
        # 跨用户/跨租户读 job → 404（不泄露存在性）
        assert client.get(f'/api/job/{jid}', headers=bob).status_code == 404
        # admin 可跨租户读（有审计日志）
        assert client.get(f'/api/job/{jid}', headers=admin).status_code == 200
        # bob 用同一 session_id 提交不应被 alice 的会话占用阻塞（会话键已按 tenant:user 隔离）
        r2 = client.post('/api/chat', json={'question': '你好', 'session_id': sid}, headers=bob)
        assert r2.status_code == 200, r2.text
        assert _wait_job(client, r2.json()['job_id'], bob)['status'] == 'done'
    row_a = state_store.get_job(jid)
    assert row_a['session_id'] != sid and 'tenantA:alice:' in row_a['session_id']


def test_review_queue_tenant_isolation(monkeypatch):
    _clear_auth_env(monkeypatch)
    monkeypatch.setenv('CHATBI_AUTH_ENABLED', '1')
    monkeypatch.setenv('CHATBI_TRUST_PROXY_AUTH', '1')
    monkeypatch.setattr(server, 'RBAC_ENABLED', False)
    rid = state_store.add_review_item(
        'idor-rev-' + uuid.uuid4().hex[:8], 's', 'q',
        {'intent': 'sql', 'answer': '1'}, {'verdict': 'flag', 'requires_human': True})
    state_store.set_resource_owner('review', rid, 'tenantA', 'alice')
    fin_a = _proxy_headers('finA', 'finance', 'tenantA')
    fin_b = _proxy_headers('finB', 'finance', 'tenantB')
    with TestClient(server.app) as client:
        items_a = client.get('/api/review', params={'status': 'pending', 'limit': 200}, headers=fin_a).json()['items']
        items_b = client.get('/api/review', params={'status': 'pending', 'limit': 200}, headers=fin_b).json()['items']
        assert any(x['id'] == rid for x in items_a)
        assert all(x['id'] != rid for x in items_b)
        # 跨租户审批 → 404
        assert client.post(f'/api/review/{rid}/decision',
                           json={'decision': 'approved'}, headers=fin_b).status_code == 404
        # 本租户 finance 可审批
        ok = client.post(f'/api/review/{rid}/decision',
                         json={'decision': 'approved'}, headers=fin_a)
        assert ok.status_code == 200, ok.text
        assert ok.json()['item']['status'] == 'approved'
