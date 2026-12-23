# -*- coding: utf-8 -*-
# RAG 拒答不挂参考来源：模型明确说制度库无依据时，不拼【参考来源】、不展示语料卡片
from types import SimpleNamespace

import graph


HITS = [
    ('出差伙食补助标准为 120 元/人/天，住宿费标准 1100 元/天。',
     {'topic': '差旅费管理办法', 'source': '制度汇编'}, 0.92),
    ('合同付款须先票后付。',
     {'topic': '合同结算规则', 'source': '制度汇编'}, 0.71),
]


def _stub(monkeypatch, reply):
    monkeypatch.setattr(graph, 'retrieve', lambda q, k=None: HITS)
    fake_chain = SimpleNamespace(invoke=lambda payload: reply)
    monkeypatch.setattr(graph, 'rag_chain', fake_chain)


def test_refusal_has_no_source_line(monkeypatch):
    _stub(monkeypatch, '制度库中没有找到与该问题相关的依据，我不做猜测。')
    out = graph.rag_answer({'question': '公司班车补贴标准是多少？'})
    assert '【参考来源】' not in out['answer']
    assert '制度库中没有找到' in out['answer']
    assert out['sources'] == []
    assert out['source'] != 'RAG混合检索(向量+BM25)'


def test_refusal_variants_detected(monkeypatch):
    for reply in ('未找到相关制度依据。', '制度库里没有相关规定。',
                  '没有检索到相关条款，无法回答。', '无相关制度，无法确认。'):
        _stub(monkeypatch, reply)
        out = graph.rag_answer({'question': '某制度怎么规定？'})
        assert '【参考来源】' not in out['answer']
        assert reply in out['answer']
        assert out['sources'] == []


def test_grounded_answer_keeps_sources(monkeypatch):
    _stub(monkeypatch, '按制度，出差伙食补助标准为 120 元/人/天，住宿费标准 1100 元/天。')
    out = graph.rag_answer({'question': '出差伙食补助标准是多少？'})
    assert '【参考来源】差旅费管理办法' in out['answer']
    assert out['source'] == 'RAG混合检索(向量+BM25)'
    assert len(out['sources']) == 2


def test_boundary_normal_answer_not_treated_as_refusal(monkeypatch):
    # 正常回答里出现「没有找到」但并非制度库无依据的拒答
    _stub(monkeypatch, '若票据没有找到对应合同，按制度不得付款（先票后付）。')
    out = graph.rag_answer({'question': '没找到合同能付款吗？'})
    assert '【参考来源】' in out['answer']
    assert out['source'] == 'RAG混合检索(向量+BM25)'
    assert out['sources']


def test_number_fallback_not_misclassified(monkeypatch):
    _stub(monkeypatch, '伙食补助标准为 999 元/人/天。')
    out = graph.rag_answer({'question': '出差伙食补助标准是多少？'})
    assert out['source'] == 'RAG语料摘录(数字校验回退)'
    assert '【语料摘录】' in out['answer']
    assert '未在制度原文中出现' in out['answer']
    assert '【参考来源】' not in out['answer']
