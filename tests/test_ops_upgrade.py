# -*- coding: utf-8 -*-
# 能力升级验收单测：安全层(PII/输出过滤) / 反馈闭环 / 检索改写 / 轻量重排 / 索引清单
import json
import os

from fastapi.testclient import TestClient

import graph
import security
import server
import state_store
from reranker import rerank


def test_redact_pii():
    s = '联系我 13812345678 或身份证 11010119900307123X 卡号 6222021234567890123'
    out = security.redact_pii(s)
    assert '13812345678' not in out and '138****5678' in out
    assert '19900307123X' not in out
    assert '6222021234567890123' not in out


def test_filter_output_sensitive_terms():
    assert '***' in security.filter_output('这是一个赌博内容示例')
    assert security.filter_output('正常财务制度回答') == '正常财务制度回答'


def test_rewrite_query_for_followup():
    st = {'question': '那施工类的呢？',
          'history': [{'q': '天晟2026年二季度服务类收款合同税额合计多少？', 'intent': 'sql', 'a': '2402.49'}]}
    r = graph._rewrite_for_retrieval(st)
    assert '天晟' in r and '施工' in r
    assert graph._rewrite_for_retrieval({'question': '对甲签证为什么要三方确认？'}) == '对甲签证为什么要三方确认？'


def test_rerank_prefers_lexical_and_entity_match():
    hits = [('与问题没什么关系的文本', {'topic': 'a'}, 0.05),
            ('对甲签证采用三方确认，监理方参与确认工程量', {'topic': '签证'}, 0.05)]
    out = rerank('对甲签证为什么要三方确认？', hits, top_k=1)
    assert len(out) == 1 and '签证' in out[0][0]


def test_retrieve_two_stage_returns_topk():
    hits = graph.retrieve('对甲签证为什么要三方确认？', k=4)
    assert 1 <= len(hits) <= 4
    assert any('签证' in (t + (m or {}).get('topic', '')) for t, m, _ in hits)


def test_index_manifest_exists():
    meta_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             'rag_index', 'index_meta.json')
    with open(meta_path, encoding='utf-8') as f:
        meta = json.load(f)
    assert meta['count'] >= 118 and meta['corpus_hash']


def test_feedback_endpoint():
    with TestClient(server.app) as client:
        r = client.post('/api/feedback', json={'job_id': 'no-such-job', 'session_id': 't-fb', 'rating': 1})
        assert r.status_code == 200 and r.json()['ok'] is True
        assert r.json()['feedback_up'] >= 1
        bad = client.post('/api/feedback', json={'job_id': 'x', 'session_id': 't-fb', 'rating': 5})
        assert bad.status_code == 400
        m = client.get('/api/metrics').json()
        assert m['feedback_total'] >= 1 and 'feedback_up' in m and 'feedback_down' in m
