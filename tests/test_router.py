# -*- coding: utf-8 -*-
# 路由/槽位/记忆规则单测（不调 LLM，纯确定性逻辑）
import graph


def test_obvious_chat_rule():
    assert graph._is_obvious_chat('你好？') is True
    assert graph._is_obvious_chat('你是谁') is True
    assert graph._is_obvious_chat('2026年8月资产总额是多少？') is False


def test_followup_and_slots_inheritance():
    assert graph._is_followup('那施工类的呢？') is True
    assert graph._is_followup('2026年8月资产总额是多少？') is False
    prev = {'quarter': '2026Q2', 'contract_type': '服务', 'company': '天晟'}
    slots = graph._extract_slots('那施工类的呢？', prev)
    assert slots.get('contract_type') == '施工'
    assert slots.get('quarter') == '2026Q2'   # 追问句继承上一轮槽位


def test_classify_overrides_llm_drift_on_followup(monkeypatch):
    # LLM 把省略句误判成 rag 时：追问 + 上轮 sql + 本轮带合同类型 → 强制 sql
    monkeypatch.setattr(graph, '_classify_intent', lambda q: 'rag')
    state = {
        'question': '那施工类的呢？',
        'slots': {'quarter': '2026Q2', 'contract_type': '服务'},
        'history': [{'q': '天晟2026年二季度服务类收款合同税额合计多少？', 'intent': 'sql', 'a': '2402.49'}],
    }
    out = graph.classify(state)
    assert out['intent'] == 'sql'
    assert out['slots'].get('contract_type') == '施工'


def test_classify_keeps_rag_when_prev_not_sql(monkeypatch):
    monkeypatch.setattr(graph, '_classify_intent', lambda q: 'rag')
    state = {
        'question': '那施工类的呢？',
        'slots': {'quarter': '2026Q2'},
        'history': [{'q': '过程结算和最终结算有什么区别？', 'intent': 'rag', 'a': '...'}],
    }
    assert graph.classify(state)['intent'] == 'rag'
