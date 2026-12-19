# -*- coding: utf-8 -*-
# 监控与告警单测：/metrics Prometheus 文本端点 + alerting 三条阈值规则（不依赖 MySQL / Ollama）
import time

import pytest
from fastapi.testclient import TestClient

import alerting
import server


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


def _metric(text: str, name: str) -> float:
    """从 Prometheus 文本里取一条样本值（name 精确匹配，避免 _sum/_count 前缀误伤）"""
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] == name:
            return float(parts[1])
    raise AssertionError(f'未找到指标 {name}')


def test_prometheus_text_exposes_required_families(client):
    r = client.get('/metrics')
    assert r.status_code == 200
    assert r.headers['content-type'].startswith('text/plain')
    body = r.text
    for name, mtype in (('chatbi_jobs_total', 'counter'),
                        ('chatbi_jobs_failed_total', 'counter'),
                        ('chatbi_queue_depth', 'gauge'),
                        ('chatbi_request_duration_seconds', 'summary'),
                        ('chatbi_llm_calls_total', 'counter'),
                        ('chatbi_sql_rejected_total', 'counter')):
        assert f'# TYPE {name} {mtype}' in body
        assert f'# HELP {name}' in body
    # summary 必须有 _count / _sum 两条
    assert 'chatbi_request_duration_seconds_count' in body
    assert 'chatbi_request_duration_seconds_sum' in body


def test_job_and_llm_counters_increase(client, monkeypatch):
    monkeypatch.setattr(server.app_graph, 'invoke',
                        lambda state, config: {'intent': 'chat', 'answer': '你好呀',
                                               'source': '闲聊', 'sql': ''})
    before = _metric(client.get('/metrics').text, 'chatbi_jobs_total')
    before_llm = _metric(client.get('/metrics').text, 'chatbi_llm_calls_total')
    job_id = client.post('/api/chat', json={'question': '你好', 'session_id': 't-metric'}).json()['job_id']
    assert _wait_job(client, job_id)['status'] == 'done'
    body = client.get('/metrics').text
    assert _metric(body, 'chatbi_jobs_total') == before + 1
    assert _metric(body, 'chatbi_llm_calls_total') == before_llm + 1   # chat 路走 LLM
    assert _metric(body, 'chatbi_request_duration_seconds_count') >= 1


def test_sql_rejected_counter_increases(client, monkeypatch):
    monkeypatch.setattr(server.app_graph, 'invoke',
                        lambda state, config: {'intent': 'sql', 'sql': 'SELECT 1',
                                               'answer': '无法生成有效查询',
                                               'source': 'SQL-FAIL',
                                               'validation': 'SQL执行失败: Unknown column'})
    before = _metric(client.get('/metrics').text, 'chatbi_sql_rejected_total')
    job_id = client.post('/api/chat', json={'question': '查一下不存在的列',
                                            'session_id': 't-reject'}).json()['job_id']
    assert _wait_job(client, job_id)['status'] == 'done'
    assert _metric(client.get('/metrics').text, 'chatbi_sql_rejected_total') == before + 1


def test_no_alert_when_all_healthy():
    state = {'queue_depth': 3, 'max_request_seconds': 12.5,
             'jobs_total': 20, 'jobs_failed': 2}
    assert alerting.check_alerts(state) == []


def test_queue_depth_alert():
    alerts = alerting.check_alerts({'queue_depth': 21})
    assert len(alerts) == 1
    assert alerts[0]['rule'] == 'queue_depth'
    assert alerts[0]['value'] == 21
    assert alerts[0]['threshold'] == alerting.THRESHOLDS['queue_depth']
    # 边界：等于阈值不告警
    assert alerting.check_alerts({'queue_depth': 20}) == []


def test_slow_request_alert():
    alerts = alerting.check_alerts({'request_durations': [3.0, 60.0]})
    assert alerts == []                                   # 恰好 60s 不告警
    alerts = alerting.check_alerts({'max_request_seconds': 61.2})
    assert [a['rule'] for a in alerts] == ['slow_request']
    assert alerts[0]['severity'] == 'warning'


def test_failure_rate_alert_and_min_sample():
    # 3/10 = 30% > 20% → critical
    alerts = alerting.check_alerts({'jobs_total': 10, 'jobs_failed': 3})
    assert [a['rule'] for a in alerts] == ['failure_rate']
    assert alerts[0]['severity'] == 'critical'
    assert 0.29 < alerts[0]['value'] < 0.31
    # 样本不足（< 5 个任务）不判失败率，避免冷启动误报
    assert alerting.check_alerts({'jobs_total': 2, 'jobs_failed': 2}) == []
    # 恰好 20% 不告警
    assert alerting.check_alerts({'jobs_total': 10, 'jobs_failed': 2}) == []


def test_api_metrics_carries_alerts_and_pool(client):
    m = client.get('/api/metrics').json()
    assert isinstance(m['alerts'], list)
    assert m['ollama_pool_size'] >= 1
    assert 'rbac_enabled' in m and 'max_latency_s' in m
