# -*- coding: utf-8 -*-
# 服务层 API 单测（TestClient + monkeypatch app_graph.invoke，不调 LLM / 不依赖 MySQL）
import threading
import time

import pytest
from fastapi.testclient import TestClient

import server
import state_store


@pytest.fixture()
def client():
    with TestClient(server.app) as c:
        yield c


def _wait_job(client, job_id, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        j = client.get(f'/api/job/{job_id}').json()
        if j['status'] in ('done', 'error'):
            return j
        time.sleep(0.03)
    raise AssertionError(f'job {job_id} timeout')


def test_empty_question_rejected(client):
    r = client.post('/api/chat', json={'question': '   ', 'session_id': 't-empty'})
    assert r.status_code == 400


def test_job_not_found(client):
    assert client.get('/api/job/doesnotexist').status_code == 404


def test_job_roundtrip_and_persistence(client, monkeypatch):
    monkeypatch.setattr(server.app_graph, 'invoke',
                        lambda state, config: {'intent': 'chat', 'answer': '你好呀', 'source': '闲聊', 'sql': ''})
    r = client.post('/api/chat', json={'question': '你好', 'session_id': 't-round'})
    assert r.status_code == 200
    job_id = r.json()['job_id']
    j = _wait_job(client, job_id)
    assert j['status'] == 'done'
    assert j['result']['answer'] == '你好呀'
    # 持久化：任务落 SQLite，重启后仍可查
    row = state_store.get_job(job_id)
    assert row['status'] == 'done'
    assert row['result']['answer'] == '你好呀'


def test_same_session_429_while_running(client, monkeypatch):
    gate = threading.Event()

    def slow_invoke(state, config):
        gate.wait(5)
        return {'intent': 'chat', 'answer': 'ok', 'source': '闲聊', 'sql': ''}

    monkeypatch.setattr(server.app_graph, 'invoke', slow_invoke)
    r1 = client.post('/api/chat', json={'question': '你好', 'session_id': 't-lock'})
    assert r1.status_code == 200
    job_id = r1.json()['job_id']
    # 等任务进入 running（被 gate 阻塞）
    deadline = time.time() + 3
    while time.time() < deadline:
        if client.get(f'/api/job/{job_id}').json()['status'] == 'running':
            break
        time.sleep(0.02)
    # 同会话再发 → 429 防连点
    r2 = client.post('/api/chat', json={'question': '再来一次', 'session_id': 't-lock'})
    assert r2.status_code == 429
    gate.set()
    assert _wait_job(client, job_id)['status'] == 'done'


def test_access_token_gate(client, monkeypatch):
    monkeypatch.setattr(server, 'ACCESS_TOKEN', 'secret123')
    assert client.get('/api/stats').status_code == 401
    assert client.get('/api/stats', headers={'X-Access-Token': 'secret123'}).status_code == 200
    assert client.get('/api/stats?token=secret123').status_code == 200


def test_health_checks(client, monkeypatch):
    monkeypatch.setattr(server, '_ping_mysql', lambda: True)
    monkeypatch.setattr(server, '_ping_ollama', lambda: True)
    h = client.get('/api/health').json()
    assert h['status'] == 'ok' and h['checks'] == {'mysql': 'ok', 'ollama': 'ok'}
    monkeypatch.setattr(server, '_ping_ollama', lambda: False)
    h2 = client.get('/api/health').json()
    assert h2['status'] == 'degraded' and h2['checks']['ollama'] == 'down'


def test_metrics_endpoint(client):
    m = client.get('/api/metrics').json()
    for k in ('jobs_submitted', 'jobs_done', 'queue_len', 'audit_rows', 'uptime_s'):
        assert k in m
