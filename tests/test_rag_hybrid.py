# -*- coding: utf-8 -*-
# P1 检索/澄清单测
import graph


def test_hybrid_search_fuses_vector_and_bm25():
    hits = graph._hybrid_search('对甲签证为什么要三方确认？', k=3)
    assert 1 <= len(hits) <= 3
    text_meta = ' '.join((t + m.get('topic', '')) for t, m, _ in hits)
    assert '三方' in text_meta or '签证' in text_meta
    # 每条带来源元数据
    assert all('source' in m or 'topic' in m for _, m, _ in hits)


def test_hybrid_search_falls_back_to_bm25_only(monkeypatch):
    # 向量路故障时，BM25 仍能召回（任一路失效不拖垮另一路）
    monkeypatch.setattr(graph, 'VECTOR_OK', False)
    hits = graph._hybrid_search('发票管理有什么规范要求？', k=3)
    assert hits and any('发票' in t for t, _, _ in hits)


def test_clarify_gate():
    assert graph._needs_clarify({'question': '付了多少钱？', 'slots': {}}) is True
    assert graph._needs_clarify({'question': '2026年8月资产总额是多少？', 'slots': {}}) is False
    assert graph._needs_clarify({'question': '临港智慧停车项目目前付了多少钱？', 'slots': {}}) is False
    # 有追问继承槽位 → 不需要澄清
    assert graph._needs_clarify(
        {'question': '那施工类的呢？', 'slots': {'quarter': '2026Q2', 'contract_type': '施工'}}) is False


def test_corpus_includes_ext_knowledge():
    from rag_corpus import CORPUS
    assert len(CORPUS) >= 37
    assert any(c.get('source') == '外部素材·报销标准' for c in CORPUS)
    assert any('各位' not in c['text'] and '审批' in c.get('topic', '') for c in CORPUS)


def test_route_after_classify_clarify():
    state = {'question': '付了多少钱？', 'intent': 'sql', 'slots': {}}
    assert graph.route_after_classify(state) == 'clarify'
    state2 = {'question': '2026年8月资产总额是多少？', 'intent': 'sql', 'slots': {}}
    assert graph.route_after_classify(state2) == 'sql'


def test_domain_weighting_for_pdf_corpus():
    assert graph._query_domain('项目健康度报告看哪些指标？') == '项目云手册'
    assert graph._query_domain('对甲签证为什么要三方确认？') == '财务制度'
    from rag_corpus import domain_of, CORPUS
    assert domain_of({'source': '外部素材·项目云手册'}) == '项目云手册'
    assert domain_of({'source': '57号口径'}) == '财务制度'
    assert len(CORPUS) >= 118
    hits = graph._hybrid_search('项目健康度报告看哪些指标？', k=4)
    assert hits and any(('健康度' in t) or (m.get('topic') in ('项目健康度', '项目智能助理', '项目分析'))
                        for t, m, _ in hits)
