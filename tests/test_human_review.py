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
