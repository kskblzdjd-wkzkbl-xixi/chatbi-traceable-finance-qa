# -*- coding: utf-8 -*-
# 合同变更场景单测：评估题分层/锚点完整性 + few-shot 追加 + SQL 护栏不漂移（不依赖 MySQL/Ollama）
import re

import approval_rules
import eval_set
import graph


def _layer(name: str) -> list:
    return eval_set.LAYERS[name]


def test_change_layer_has_at_least_eight_questions_with_anchors():
    items = _layer('变更')
    assert len(items) >= 8
    for q, intent, src, anchors in items:
        assert q and intent in ('sql', 'rag', 'rule') and src
        assert anchors, f'变更题缺少可验证锚点: {q}'
    # 覆盖四类变更场景：金额重算 / 前后对比 / 次数 / 是否重审
    text = ' '.join(it[0] for it in items)
    assert '变更后金额' in text and '差了多少' in text and '变更了几次' in text and '重新审批' in text


def test_layered_eval_set_scale_and_baseline_untouched():
    stats = eval_set.layer_stats()
    assert stats['基线'] == 20                       # 对外公布的 20 条基线一条不动
    assert stats['单表查询'] == 25 and stats['多表JOIN'] == 20 and stats['聚合'] == 15
    assert stats['RAG制度'] == 15 and stats['审批规则'] == 10 and stats['安全'] == 5
    assert stats['变更'] == 8
    assert stats['多轮(组)'] == 10
    assert stats['单轮合计'] >= 100                  # 扩充到 100+
    # 基线前 3 条仍是原题（防止被顺手改写）
    assert eval_set.QAS[0][0].startswith('天晟2026年二季度服务类收款合同有多少个')
    assert eval_set.QAS[0][3] == ['34']


def test_change_fewshot_appended_and_whitelisted():
    # 追加的 2 条变更示例必须进 few-shot，且能通过表/列白名单护栏（不会教坏模型写臆造列）
    examples = [e for e in graph.sql_examples if '合同变更' in e['q']]
    assert len(examples) >= 2
    for e in examples:
        assert graph.check_sql_whitelist(e['a']) == 'ok', e['a']
    assert any('new_amount' in e['a'] for e in examples)
    assert any('change_amount' in e['a'] for e in examples)


def test_change_questions_do_not_trip_clarify():
    # 变更类问题带合同编号/项目名，不该被判成「既无时间又无对象」的泛问
    for q, intent, _src, _anchors in _layer('变更'):
        if intent != 'sql':
            continue
        st = {'question': q, 'intent': 'sql', 'slots': graph._extract_slots(q, {})}
        assert graph._needs_clarify(st) is False, q


def test_change_sql_generation_not_drifted(monkeypatch):
    # 固定模型输出为 few-shot 里的标准写法：gen_sql 的清洗逻辑 + 白名单校验都不应改变它
    canonical = ("SELECT MAX(contract_change_tb.new_amount) FROM contract_change_tb "
                 "WHERE contract_change_tb.contract_no='HT-2026-001'")

    class _Chain:
        def invoke(self, _payload):
            return f'```sql\n{canonical};\n```'

    monkeypatch.setattr(graph, 'gen_sql_chain', _Chain())
    out = graph.gen_sql({'question': 'HT-2026-001 合同变更后金额是多少？', 'retry_count': 0})
    assert out['sql'] == canonical                 # 代码块/分号被清洗，SQL 本体不漂移
    assert graph.check_sql_whitelist(out['sql']) == 'ok'
    # 护栏层（语法/白名单/语义）必须放行；是否 'ok' 取决于有没有可用 MySQL，故两者都接受
    validation = graph.validate_sql({'sql': out['sql'], 'question': 'HT-2026-001 合同变更后金额是多少？',
                                     'retry_count': 1})['validation']
    assert validation == 'ok' or validation.startswith('SQL执行失败'), validation


def test_change_escalates_approval_chain():
    # 变更把合同额从 45 万推到 220 万 → 跨过 50 万阈值，审批链必须加签董事长
    before = approval_rules.resolve_approval(
        approval_rules.parse_approval_question('经营性支出45万元需要谁审批？'))
    assert '董事长' not in before
    after = approval_rules.resolve_approval(
        approval_rules.parse_approval_question('经营性支出220万元需要谁审批？'))
    assert '董事长' in after


def test_change_question_routes_to_sql_when_llm_says_sql(monkeypatch):
    # 路由不漂移：LLM 判 sql → route_after_classify 走 gen_sql（不会被审批/澄清节点截走）
    monkeypatch.setattr(graph, '_classify_intent', lambda q: 'sql')
    st = graph.classify({'question': 'HT-2026-001 合同变更后金额是多少？'})
    st['question'] = 'HT-2026-001 合同变更后金额是多少？'
    assert st['intent'] == 'sql'
    assert graph.route_after_classify(st) == 'sql'
    # 变更类问句不含金额阈值实体，不该被审批规则引擎抢走
    assert re.search(r'审批|谁批', 'HT-2026-001 合同变更后金额是多少？') is None
