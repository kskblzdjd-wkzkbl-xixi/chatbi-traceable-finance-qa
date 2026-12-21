# -*- coding: utf-8 -*-
import time
import uuid

from fastapi.testclient import TestClient

import server
import state_store


def _wait_job(client, job_id, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        j = client.get(f'/api/job/{job_id}').json()
        if j['status'] in ('done', 'error'):
            return j
        time.sleep(0.03)
    raise AssertionError(f'job {job_id} timeout')


def test_state_store_review_queue_roundtrip():
    job_id = 'test-review-' + uuid.uuid4().hex[:10]
    rid = state_store.add_review_item(
        job_id, 's1', '合同金额多少', {'intent': 'sql', 'answer': '123', 'sql': 'SELECT 1'},
        {'verdict': 'flag', 'requires_human': True, 'reason': '分歧'})
    # 同一 job 幂等
    assert state_store.add_review_item(job_id, 's1', 'x', {}, {}) == rid
    row = next(x for x in state_store.list_review_items('pending', 200) if x['id'] == rid)
    assert row['job_id'] == job_id and row['meta']['verdict'] == 'flag'
    done = state_store.decide_review_item(rid, 'approved', 'tester', '人工核对通过')
    assert done['status'] == 'approved' and done['reviewer'] == 'tester'
    assert state_store.decide_review_item(99999999, 'approved') is None


def test_review_events_audit_log_roundtrip():
    job_id = 'test-review-events-' + uuid.uuid4().hex[:10]
    rid = state_store.add_review_item(
        job_id, 's-e', '合同金额多少', {'intent': 'sql', 'answer': '123'},
        {'verdict': 'flag', 'requires_human': True})
    done = state_store.decide_review_item(rid, 'rejected', 'auditor_a', '备注-y', role='auditor')
    assert done['status'] == 'rejected'
    evs = [e for e in state_store.list_review_events(200) if e['review_id'] == rid]
    assert [e['action'] for e in evs] == ['rejected', 'enqueued']
    assert evs[0]['reviewer'] == 'auditor_a' and evs[0]['role'] == 'auditor'
    assert evs[0]['note'] == '备注-y' and evs[0]['job_id'] == job_id
    assert evs[1]['action'] == 'enqueued' and evs[1]['reviewer'] == 'system'


def test_review_decision_role_gate_when_rbac_enabled(monkeypatch):
    monkeypatch.setattr(server, 'RBAC_ENABLED', True)
    rid = state_store.add_review_item(
        'test-rbac-rev-' + uuid.uuid4().hex[:10], 's-r', 'q',
        {'intent': 'sql', 'answer': '1'}, {'verdict': 'flag', 'requires_human': True})
    with TestClient(server.app) as client:
        # 未带 role / auditor 只读角色都不能审批
        assert client.post(f'/api/review/{rid}/decision',
                           json={'decision': 'approved', 'reviewer': 'x'}).status_code == 403
        assert client.post(f'/api/review/{rid}/decision',
                           json={'decision': 'approved', 'reviewer': 'x', 'role': 'auditor'}).status_code == 403
        ok = client.post(f'/api/review/{rid}/decision',
                         json={'decision': 'approved', 'reviewer': 'x', 'role': 'finance'})
        assert ok.status_code == 200 and ok.json()['item']['status'] == 'approved'
        listing = client.get('/api/review?status=all&limit=200').json()
        assert any(e['review_id'] == rid and e['action'] == 'approved' and e['role'] == 'finance'
                   for e in listing['events'])
    # RBAC 关闭时保持旧行为：不传 role 也可审批
    monkeypatch.setattr(server, 'RBAC_ENABLED', False)
    rid2 = state_store.add_review_item(
        'test-rbac-rev-' + uuid.uuid4().hex[:10], 's-r', 'q',
        {'intent': 'sql', 'answer': '1'}, {'verdict': 'flag', 'requires_human': True})
    with TestClient(server.app) as client:
        ok2 = client.post(f'/api/review/{rid2}/decision',
                          json={'decision': 'rejected', 'reviewer': 'human'})
        assert ok2.status_code == 200 and ok2.json()['item']['status'] == 'rejected'


def test_multi_agent_flagged_result_enters_review_api(monkeypatch):
    monkeypatch.setattr(server.settings, 'MULTI_AGENT_ENABLED', True)
    monkeypatch.setattr(server, '_multi_agent_review', lambda q, r: {
        'enabled': True, 'verdict': 'flag', 'requires_human': True,
        'human_confirmation': 'pending', 'reason': '模型分歧'})
    monkeypatch.setattr(server.app_graph, 'invoke', lambda state, config: {
        'intent': 'sql', 'answer': '123.45', 'source': 'SQL查询 1 行',
        'sql': 'SELECT SUM(pay_amount) FROM contract_pay_stage_tb'})
    with TestClient(server.app) as client:
        r = client.post('/api/chat', json={'question': '合同付款合计多少', 'session_id': 't-rev-' + uuid.uuid4().hex[:8]})
        assert r.status_code == 200
        job_id = r.json()['job_id']
        j = _wait_job(client, job_id)
        assert j['status'] == 'done'
        rid = j['result']['multi_agent']['review_id']
        pending = client.get('/api/review?status=pending&limit=200').json()
        assert any(x['id'] == rid for x in pending['items'])
        d = client.post(f'/api/review/{rid}/decision',
                        json={'decision': 'approved', 'reviewer': 'finance', 'note': 'ok'})
        assert d.status_code == 200 and d.json()['item']['status'] == 'approved'
        approved = client.get('/api/review?status=approved&limit=200').json()
        assert any(x['id'] == rid for x in approved['items'])
        assert client.post(f'/api/review/{rid}/decision',
                           json={'decision': 'bad'}).status_code == 400
        assert client.get('/api/review?status=bad').status_code == 400
        assert client.post('/api/review/99999999/decision',
                           json={'decision': 'rejected'}).status_code == 404
