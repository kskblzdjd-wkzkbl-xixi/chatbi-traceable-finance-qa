# -*- coding: utf-8 -*-
# 合同审查 Agent 单测：规则体检（纯函数，离线可跑）+ /api/agent/review 接口（monkeypatch 工具层）
import time

from fastapi.testclient import TestClient

import contract_agent
import server


def _facts(**kw):
    base = {
        'contract': {'contract_no': 'HT-TEST-001', 'contract_amount': 1000000, 'settlement_amount': 900000,
                     'paid_amount': 0, 'payable_unpaid': 0, 'received_amount': 0,
                     'receivable_unpaid': 0, 'change_count': 0},
        'changes': [], 'acceptances': [{'acceptance_date': '2026-06-01'}],
        'pay_stages': [], 'receive_stages': [],
        'pay_sum': 0, 'rec_sum': 0, 'change_sum': 0,
    }
    for k, v in kw.items():
        base[k] = v
    return base


def test_rule_payment_without_acceptance_high():
    f = _facts()
    f['contract']['paid_amount'] = 90000
    f['acceptances'] = []
    f['pay_sum'] = 90000
    rules = {x['rule'] for x in contract_agent.check_rules(f)}
    assert 'PAY_WITHOUT_ACCEPTANCE' in rules
    assert contract_agent.risk_level_of(contract_agent.check_rules(f)) == '高'


def test_rule_change_frequent_and_ratio():
    f = _facts()
    f['contract']['change_count'] = 2
    f['changes'] = [{'reason': '工程量增加', 'change_amount': 80000}, {'reason': '设计变更', 'change_amount': 40000}]
    f['change_sum'] = 120000
    fs = contract_agent.check_rules(f)
    rules = {x['rule'] for x in fs}
    assert {'CHANGE_FREQUENT', 'CHANGE_RATIO_HIGH'} <= rules
    assert contract_agent.risk_level_of(fs) == '中'


def test_rule_mismatch_and_receivable():
    f = _facts()
    f['contract']['paid_amount'] = 50000
    f['pay_sum'] = 30000
    f['contract']['receivable_unpaid'] = 120000
    rules = {x['rule'] for x in contract_agent.check_rules(f)}
    assert {'MAIN_SUB_PAYMENT_MISMATCH', 'RECEIVABLE_OUTSTANDING'} <= rules


def test_approval_chain_hint():
    # 复用审批规则引擎：>50 万加签董事长，≤50 万到总经理
    assert '董事长' in contract_agent.approval_chain_for_amount(2000000)
    assert '董事长' not in contract_agent.approval_chain_for_amount(100000)


def test_approval_flow_rules_and_flow():
    # 变更后跨过 50 万阈值 + 单笔付款超 50 万阈值
    f = _facts()
    f['contract']['contract_amount'] = 400000
    f['contract']['change_count'] = 1
    f['changes'] = [{'reason': '范围增加', 'change_amount': 200000}]
    f['change_sum'] = 200000
    f['pay_stages'] = [{'pay_amount': 600000}]
    f['contract']['paid_amount'] = 600000
    f['pay_sum'] = 600000
    rules = {x['rule'] for x in contract_agent.check_rules(f)}
    assert {'APPROVAL_ESCALATION_ON_CHANGE', 'PAYMENT_EXCEEDS_APPROVAL_LIMIT'} <= rules
    af = contract_agent.build_approval_flow(f)
    assert af['change']['escalated'] is True
    assert '董事长' in af['change']['chain']
    assert '董事长' not in af['sign']['chain']
    assert af['payment']['over_limit_amounts'] == [600000.0]
    assert '董事长' in af['payment']['chain']


def test_optional_table_missing_returns_empty():
    # Spark 离线结果表不存在/未生成时，读取工具必须静默返回空，不影响主流程
    assert contract_agent._q_optional('SELECT * FROM no_such_table_zzz') == []


def test_rule_clean_contract_no_risk():
    f = _facts()
    f['contract']['paid_amount'] = 900000
    f['contract']['payable_unpaid'] = 0
    f['pay_sum'] = 900000
    fs = contract_agent.check_rules(f)
    assert fs == []
    assert contract_agent.risk_level_of(fs) == '无风险'


def test_agent_review_endpoint(monkeypatch):
    fake = {
        'answer': '【合同台账审查报告】测试', 'source': '合同审查Agent', 'intent': 'agent', 'sql': '',
        'report': {'risk_level': '中', 'contracts': [], 'findings': [], 'sources': []},
        'trace': [{'step': 1, 'tool': 'resolve_contract', 'input': 'x', 'output': 'HT-2026-001'}],
    }
    monkeypatch.setattr(server.contract_agent, 'run_review', lambda q, **kw: fake)
    with TestClient(server.app) as c:
        r = c.post('/api/agent/review', json={'question': '审查 HT-2026-001 合同', 'session_id': 't-agent'})
        assert r.status_code == 200
        job_id = r.json()['job_id']
        deadline = time.time() + 5
        job = None
        while time.time() < deadline:
            job = c.get(f'/api/job/{job_id}').json()
            if job['status'] in ('done', 'error'):
                break
            time.sleep(0.03)
        assert job['status'] == 'done'
        res = job['result']
        assert res['intent'] == 'agent' and res['source'] == '合同审查Agent'
        assert res['report']['risk_level'] == '中'
        assert res['trace'][0]['tool'] == 'resolve_contract'
