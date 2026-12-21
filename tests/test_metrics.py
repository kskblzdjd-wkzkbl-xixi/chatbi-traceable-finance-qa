# -*- coding: utf-8 -*-
# 指标口径字典 + 可追溯四件套单测（不依赖 LLM / MySQL）
import metrics


def test_match_metric_longest_keyword():
    # 「变更后合同金额」应优先于「合同金额」
    m = metrics.match_metric('HT-2026-001 合同变更后金额是多少？')
    assert m is not None and m['name'] == '变更后合同金额'


def test_match_metric_common():
    assert metrics.match_metric('合同台账主表里合同金额合计是多少？')['name'] == '合同金额'
    assert metrics.match_metric('2026年8月营业总收入本年累计是多少？')['name'] == '营业总收入'
    assert metrics.match_metric('你好') is None


def test_trace_for_prefers_sql_table():
    t = metrics.trace_for('已付金额合计是多少？',
                          'SELECT SUM(paid_amount) FROM payment_tb WHERE 1=1')
    assert t['source_table'] == 'payment_tb'
    assert t['definition']
    assert t['data_as_of']


def test_trace_for_unknown_question_still_has_data_as_of():
    t = metrics.trace_for('你好', '')
    assert t['definition'] == ''
    assert t['source_table'] == ''
    assert t['data_as_of']


def test_trace_includes_data_batch():
    t = metrics.trace_for('已付金额合计是多少？', 'SELECT SUM(paid_amount) FROM payment_tb')
    assert 'data_batch' in t
    assert t['data_batch'] == metrics.DATA_BATCH
    assert isinstance(t['data_batch'], str)


def test_api_returns_provenance(monkeypatch):
    """接口层：SQL 路的结果必须带回「可信四件套」里的口径/来源表/数据截止"""
    import time
    import server
    from fastapi.testclient import TestClient

    monkeypatch.setattr(server.app_graph, 'invoke',
                        lambda state, config: {
                            'intent': 'sql', 'answer': '5400000.00', 'source': 'SQL查询 1 行',
                            'sql': 'SELECT SUM(contract_amount) FROM contract_main_tb'})
    with TestClient(server.app) as c:
        r = c.post('/api/chat', json={'question': '合同金额合计是多少？', 'session_id': 't-prov'})
        jid = r.json()['job_id']
        for _ in range(200):
            j = c.get('/api/job/' + jid).json()
            if j['status'] in ('done', 'error'):
                break
            time.sleep(0.03)
        assert j['status'] == 'done'
        p = j['result']['provenance']
        assert p['definition']
        assert p['source_table'] == 'contract_main_tb'
        assert p['data_as_of']
        assert 'data_batch' in p
