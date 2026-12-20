# -*- coding: utf-8 -*-
# 幻觉防线回归单测：实体校验 / 指标校验 / 数字落地校验（不依赖 MySQL、Ollama）
import time

import graph


def _set_cache(monkeypatch, entities=None, metrics=None):
    if entities is not None:
        monkeypatch.setitem(graph._ENTITY_CACHE, 'ts', time.time())
        monkeypatch.setitem(graph._ENTITY_CACHE, 'values', set(entities))
    if metrics is not None:
        monkeypatch.setitem(graph._METRIC_CACHE, 'ts', time.time())
        monkeypatch.setitem(graph._METRIC_CACHE, 'values', set(metrics))


# ---------- 数字落地校验：答案里的数字必须能在依据里找到 ----------
def test_grounded_numbers_pass():
    allowed = '去西藏出差伙食补助标准为 120 元/人/天，部级干部住宿费 1100 元/天'
    assert graph._ungrounded_numbers('去西藏伙食补助为 120 元/天。', allowed) == []
    # 千分位与小数写法归一化
    assert graph._ungrounded_numbers('住宿费标准 1,100 元/天。', allowed) == []


def test_fabricated_number_flagged():
    allowed = '去西藏出差伙食补助标准为 120 元/人/天'
    bad = graph._ungrounded_numbers('伙食补助为 150 元/人/天。', allowed)
    assert bad == ['150']


def test_list_marker_and_source_line_ignored():
    allowed = '差旅住宿费标准 1100 元/天'
    ans = '1. 住宿费 1100 元/天\n2. 按标准执行\n\n【参考来源】57号口径'
    assert graph._ungrounded_numbers(ans, allowed) == []


# ---------- 实体校验：问题里的公司/项目不存在 → 澄清，不静默忽略 ----------
def test_missing_entity_detected(monkeypatch):
    _set_cache(monkeypatch, entities={'滨海应急指挥平台', '临港智慧停车项目', '工程部', '天晟'})
    assert graph._missing_entity('华夏公司2026年二季度收款合同有多少个？') == '华夏公司'
    assert graph._missing_entity('星河湾项目的合同金额是多少？') == '星河湾项目'
    # 已知实体/部门里的'工程'不应被误判
    assert graph._missing_entity('合同台账里工程部经办的合同有几份？') == ''
    assert graph._missing_entity('临港智慧停车项目合同金额是多少？') == ''


# ---------- 指标校验：问了字典里没有的指标 → 澄清，不让模型套到相近列 ----------
def test_missing_metric_detected(monkeypatch):
    _set_cache(monkeypatch, metrics={'合同金额', '税额', '已付金额', '未付金额', '研发费用'})
    assert graph._missing_metric('合同台账里违约罚息金额合计是多少？') == '违约罚息金额'
    assert graph._missing_metric('2026年8月员工人数是多少？') == '员工人数'
    # 已知指标（含带前缀的问法）不应误报
    assert graph._missing_metric('合同金额合计是多少？') == ''
    assert graph._missing_metric('HT-2026-001 合同变更前后金额差了多少？') == ''


def test_clarify_message_for_missing_entity_and_metric(monkeypatch):
    _set_cache(monkeypatch, entities={'临港智慧停车项目'}, metrics={'合同金额'})
    out1 = graph._intent_result('华夏公司二季度合同有多少个？', {}, 'sql')
    assert out1.get('entity_missing') == '华夏公司'
    ans1 = graph.clarify_node({'question': '华夏公司二季度合同有多少个？', **out1})['answer']
    assert '华夏公司' in ans1 and '没有找到' in ans1

    out2 = graph._intent_result('合同台账里违约罚息金额合计是多少？', {}, 'sql')
    assert out2.get('metric_missing') == '违约罚息金额'
    ans2 = graph.clarify_node({'question': '合同台账里违约罚息金额合计是多少？', **out2})['answer']
    assert '违约罚息金额' in ans2 and '没有' in ans2
