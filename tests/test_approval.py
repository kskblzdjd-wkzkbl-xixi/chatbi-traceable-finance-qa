# -*- coding: utf-8 -*-
# 审批流规则引擎 + 多表 schema 护栏 单元测试（不依赖 LLM/MySQL）
from approval_rules import parse_approval_question, resolve_approval
import graph


def test_operating_over_50w():
    info = parse_approval_question('经营性支出超过50万元需要谁审批？')
    assert info and info['expense_type'] == '经营性' and info['amount'] == 500000 and info['over']
    text = resolve_approval(info)
    assert '董事长' in text and '分管领导' in text


def test_operating_under_50w_no_chairman():
    info = parse_approval_question('30万元的经营性支出需要谁审批？')
    text = resolve_approval(info)
    assert '总经理' in text and '董事长' not in text


def test_investment_chain():
    info = parse_approval_question('投资性支出100万元审批链是什么？')
    text = resolve_approval(info)
    assert '分管领导' in text and '总经理' in text and '董事长' in text


def test_repayment_chain_to_gm():
    info = parse_approval_question('还本付息支出需要谁审批？')
    assert info['expense_type'] == '融资性(还本付息)'
    text = resolve_approval(info)
    assert '总经理' in text and '董事长' not in text


def test_expense_reimbursement_chain():
    info = parse_approval_question('差旅费报销怎么审批？')
    text = resolve_approval(info)
    assert '申请部门负责人' in text and '财务部门负责人' in text


def test_non_approval_question_returns_none():
    assert parse_approval_question('对甲签证为什么要三方确认？') is None
    assert parse_approval_question('2026年8月资产总额是多少？') is None


def test_route_approval_goes_rule_node():
    st = {'question': '经营性支出超过50万元需要谁审批？', 'intent': 'rag', 'slots': {}}
    assert graph.route_after_classify(st) == 'rule'


def test_ledger_tables_in_guard():
    assert 'contract_main_tb' in graph.SAFE_TABLES
    assert 'contract_pay_stage_tb' in graph.SAFE_TABLES
    assert 'new_amount' in graph.SAFE_COLUMNS and 'pay_doc_no' in graph.SAFE_COLUMNS
    sql = ("SELECT COUNT(DISTINCT contract_acceptance_tb.contract_no) "
           "FROM contract_acceptance_tb "
           "JOIN contract_main_tb ON contract_acceptance_tb.contract_no = contract_main_tb.contract_no "
           "WHERE contract_main_tb.project_name='滨海应急指挥平台'")
    assert graph.check_sql_whitelist(sql) == 'ok'
    # 表别名不在白名单，应被拒（提示 LLM 用完整表名.列名）
    bad = ("SELECT a.contract_no FROM contract_main_tb a "
           "WHERE a.project_name='滨海应急指挥平台'")
    assert graph.check_sql_whitelist(bad) != 'ok'
