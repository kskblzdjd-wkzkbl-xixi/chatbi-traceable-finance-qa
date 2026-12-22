# -*- coding: utf-8 -*-
"""公开数据 ADS + schema v2 主链路接入单测（纯离线，不调 LLM / 不依赖 MySQL）。"""
import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import graph
import metrics
import schema_index
import security
import server

ROOT = Path(__file__).resolve().parents[1]
PUB = [
    'pub_contract_agency_year_tb',
    'pub_contract_naics_year_tb',
    'pub_contract_state_year_tb',
    'pub_fsds_tag_year_tb',
    'pub_assistance_agency_year_tb',
]
V2 = [
    'party_tb', 'contract_txn_tb', 'contract_payment_plan_tb',
    'contract_payment_tb', 'contract_receipt_tb', 'payment_allocation_tb',
]


def test_public_questions_route_to_pub_tables_and_old_not_stolen():
    cases = {
        '2024 财年合同金额最高的授予机构是谁？': 'pub_contract_agency_year_tb',
        '2024 财年国防部合同交易数和合同额是多少？': 'pub_contract_agency_year_tb',
        '2024 财年 NAICS 336411 的合同额是多少？': 'pub_contract_naics_year_tb',
        '2024 财年美国各州合同额排名': 'pub_contract_state_year_tb',
        '2024 财年 SEC tag Revenues 的数值合计是多少？': 'pub_fsds_tag_year_tb',
        '2024 财年援助机构中援助金额最高的是哪家？': 'pub_assistance_agency_year_tb',
        '2023 财年援助机构金额最高的是哪家？': 'pub_assistance_agency_year_tb',
    }
    for q, expected in cases.items():
        got = schema_index.select_tables(q)
        assert got and got[0] == expected, (q, got)
        assert graph._rule_route(q) == 'sql', q
        assert graph._missing_entity(q) == '' and graph._missing_metric(q) == '', q
        assert graph._needs_clarify({'question': q}) is False, q

    old_cases = {
        '临港智慧停车项目合同金额合计是多少？': 'contract_main_tb',
        '2026年二季度服务类收款合同税额合计': 'contract_tb',
        '2026年8月资产总额是多少？': 'fin_report_tb',
        'HT-2026-001 合同在付款阶段一共付了多少钱？': 'contract_pay_stage_tb',
        '天晟2026年二季度有哪些服务类收款合同？税额合计多少？': 'contract_tb',
    }
    for q, expected in old_cases.items():
        got = schema_index.select_tables(q)
        assert got and expected in got, (q, got)
        # 原合成问法不能被公开 ADS 表抢走
        assert not (set(got) & set(PUB)), (q, got)


def test_schema_v2_tables_enter_selection_and_guard():
    cases = {
        '合同交易流水里冲销记录有多少笔？': 'contract_txn_tb',
        '付款单已确认的付款金额合计是多少？': 'contract_payment_tb',
        '付款计划金额合计是多少？': 'contract_payment_plan_tb',
        '核销分配金额合计是多少？': 'payment_allocation_tb',
        '收款单金额合计是多少？': 'contract_receipt_tb',
        '相对方主数据里有多少个供应商？': 'party_tb',
    }
    for q, expected in cases.items():
        got = schema_index.select_tables(q)
        assert got and got[0] == expected, (q, got)

    sqls = [
        "SELECT COUNT(DISTINCT award_key) FROM contract_txn_tb WHERE is_deleted=0 AND txn_type='award'",
        "SELECT SUM(planned_amount) FROM contract_payment_plan_tb WHERE status='pending'",
        "SELECT SUM(amount) FROM contract_payment_tb WHERE status='confirmed' AND reversal_of_payment_no IS NULL",
        "SELECT SUM(amount) FROM contract_receipt_tb WHERE status='confirmed'",
        "SELECT SUM(allocated_amount) FROM payment_allocation_tb WHERE status='posted'",
        "SELECT party_type, COUNT(*) FROM party_tb WHERE status='active' GROUP BY party_type",
    ]
    for sql in sqls:
        assert graph.check_sql_whitelist(sql) == 'ok', sql
        assert graph.find_block_keyword(sql) == ''


def test_safe_tables_and_columns_guard_public_and_reject_unauthorized():
    for t in PUB + V2:
        assert t in graph.SAFE_TABLES
    # 公开 ADS 列
    for c in ('awarding_agency_name', 'fiscal_year', 'transaction_count', 'obligation_sum',
              'naics_code', 'recipient_state_code', 'tag', 'uom', 'value_sum'):
        assert c in graph.SAFE_COLUMNS, c
    # schema v2 核心列
    for c in ('party_id', 'human_verified', 'txn_type', 'award_key', 'is_deleted',
              'planned_amount', 'payment_no', 'receipt_no', 'allocated_amount'):
        assert c in graph.SAFE_COLUMNS, c

    assert graph.check_sql_whitelist(
        'SELECT awarding_agency_name, obligation_sum FROM pub_contract_agency_year_tb '
        'WHERE fiscal_year=2024 ORDER BY obligation_sum DESC LIMIT 1') == 'ok'
    assert graph.check_sql_whitelist(
        "SELECT SUM(value_sum) FROM pub_fsds_tag_year_tb "
        "WHERE fiscal_year=2024 AND tag='Revenues' AND uom='USD'") == 'ok'
    # 未授权表/列/系统库一律拒绝
    for bad in (
        'SELECT * FROM mysql.user',
        'SELECT * FROM information_schema.tables',
        'SELECT * FROM mysql.contract_tb',
        'SELECT * FROM secret_tb',
        'SELECT password FROM payment_tb',
        'SELECT revenue FROM pub_contract_agency_year_tb',
    ):
        assert graph.check_sql_whitelist(bad) != 'ok', bad

    # 写操作仍被拒绝：非 SELECT + 危险关键字
    r1 = graph.validate_sql({'sql': 'UPDATE pub_contract_agency_year_tb SET obligation_sum=0',
                             'question': '2024 财年国防部合同额是多少？'})
    assert '非 SELECT' in r1['validation']
    assert graph.find_block_keyword('DELETE FROM pub_contract_agency_year_tb') == 'delete'
    assert graph.find_block_keyword('INSERT INTO pub_contract_agency_year_tb VALUES (1)') == 'insert'
    assert graph._is_write_request('删除 pub_contract_agency_year_tb 的数据') is True


class _FakeCursor:
    def __init__(self):
        self.executed = []
        self._rows, self.description = [], []

    def execute(self, sql):
        self.executed.append(sql)
        self._rows, self.description = [], []

    def fetchall(self):
        return self._rows

    def close(self):
        pass


class _FakeConn:
    def __init__(self, cur):
        self._cur = cur

    def cursor(self):
        return self._cur

    def close(self):
        pass


def test_validate_sql_allows_public_and_v2_queries(monkeypatch):
    cur = _FakeCursor()
    monkeypatch.setattr(graph.pymysql, 'connect', lambda **kw: _FakeConn(cur))
    cases = [
        ('2024 财年合同金额最高的授予机构是谁？',
         'SELECT awarding_agency_name, obligation_sum FROM pub_contract_agency_year_tb '
         'WHERE fiscal_year=2024 ORDER BY obligation_sum DESC LIMIT 1'),
        ('2024 财年 SEC tag Revenues 的数值合计是多少？',
         "SELECT SUM(value_sum) FROM pub_fsds_tag_year_tb "
         "WHERE fiscal_year=2024 AND tag='Revenues' AND uom='USD'"),
        ('付款计划金额合计是多少？',
         "SELECT SUM(planned_amount) FROM contract_payment_plan_tb WHERE status='pending'"),
    ]
    for q, sql in cases:
        r = graph.validate_sql({'question': q, 'sql': sql})
        assert r['validation'] == 'ok', (q, r)
    # 选表范围校验：公开问题生成旧合成表 SQL 也会被拦截
    r_bad = graph.validate_sql({
        'question': '2024 财年合同金额最高的授予机构是谁？',
        'sql': 'SELECT SUM(contract_amount) FROM contract_main_tb LIMIT 1'})
    assert '选表超出检索层候选范围' in r_bad['validation']


def test_rbac_three_roles_readonly_public_tables_without_dept_filter():
    assert security.can_access_table('fin_report_tb', 'auditor') is False
    for role in ('admin', 'finance', 'auditor'):
        for t in PUB + V2:
            assert security.can_access_table(t, role) is True, (role, t)
    # 未知角色/非业务表仍拒绝
    assert security.can_access_table('pub_contract_agency_year_tb', 'guest') is False
    assert security.can_access_table('mysql_user', 'admin') is False
    assert security.can_access_table('audit_log_tb', 'admin') is False

    sql = ('SELECT awarding_agency_name, obligation_sum FROM pub_contract_agency_year_tb '
           'WHERE fiscal_year=2024 ORDER BY obligation_sum DESC LIMIT 1')
    for role in ('admin', 'finance', 'auditor'):
        assert security.apply_row_scope(sql, role, '工程部') == sql
    # 旧表部门收窄逻辑不受影响
    out = security.apply_row_scope("SELECT SUM(paid_amount) FROM payment_tb", 'finance', '工程部')
    assert "payment_tb.dept = '工程部'" in out
    with pytest.raises(PermissionError):
        security.apply_row_scope(sql, 'guest')


def test_public_provenance_carries_manifest_scope_batch_and_source():
    manifest = json.loads((ROOT / 'knowledge_assets' / 'public_ads' / 'ads_manifest.json')
                          .read_text(encoding='utf-8'))
    p = metrics.trace_for(
        '2024 财年合同金额最高的授予机构是谁？',
        'SELECT awarding_agency_name, obligation_sum FROM pub_contract_agency_year_tb '
        'WHERE fiscal_year=2024 ORDER BY obligation_sum DESC LIMIT 1')
    assert p['source_table'] == 'pub_contract_agency_year_tb'
    assert p['public_data'] is True
    assert p['scope'] == 'full'
    assert p['batch_id'] == manifest['batch_id'] == p['data_batch']
    assert p['dataset_version'] == manifest['dataset_version']
    assert p['rule_version'] == manifest['rule_version']
    assert 'USAspending' in p['dataset_source']
    assert 'USD' in p['amount_unit']
    assert 'USD' in p['definition']
    assert p['synthetic_data_batch'] == metrics.DATA_BATCH

    fsds = metrics.trace_for(
        '2024 财年 SEC tag Revenues 的数值合计是多少？',
        "SELECT SUM(value_sum) FROM pub_fsds_tag_year_tb "
        "WHERE fiscal_year=2024 AND tag='Revenues' AND uom='USD'")
    assert fsds['scope'] == 'sample_8zips'
    assert fsds['truncated'] is True
    assert 'uom' in fsds['amount_unit']
    assert 'SEC' in fsds['dataset_source']

    # 合成库查询保留原批次展示，不被公开元数据污染
    syn = metrics.trace_for('已付金额合计是多少？', 'SELECT SUM(paid_amount) FROM payment_tb')
    assert syn['data_batch'] == metrics.DATA_BATCH
    assert syn.get('public_data') is not True
    assert 'scope' not in syn


def test_api_returns_public_provenance(monkeypatch):
    monkeypatch.setattr(server.app_graph, 'invoke', lambda state, config: {
        'intent': 'sql', 'answer': 'Department of Defense|193428602003.20',
        'source': 'SQL查询 1 行',
        'sql': ('SELECT awarding_agency_name, obligation_sum FROM pub_contract_agency_year_tb '
                'WHERE fiscal_year=2024 ORDER BY obligation_sum DESC LIMIT 1')})
    with TestClient(server.app) as c:
        r = c.post('/api/chat', json={'question': '2024 财年合同金额最高的授予机构是谁？',
                                      'session_id': 't-pub-prov'})
        jid = r.json()['job_id']
        for _ in range(200):
            j = c.get('/api/job/' + jid).json()
            if j['status'] in ('done', 'error'):
                break
            time.sleep(0.03)
        assert j['status'] == 'done'
        p = j['result']['provenance']
        assert p['source_table'] == 'pub_contract_agency_year_tb'
        assert p['scope'] == 'full'
        assert p['batch_id'].startswith('pubads-v1-')
        assert p['dataset_version'] == 'public_ads_v1'
        assert 'USAspending' in p['dataset_source']


def test_public_templates_canonical_and_alias_not_human_gold():
    assert {sc['table'] for sc in schema_index.PUBLIC_SCENARIOS} == set(PUB)
    for sc in schema_index.PUBLIC_SCENARIOS:
        assert sc['table'] in schema_index.TABLE_DOCS
        assert sc['human_confirmed'] is False and sc['is_human_gold'] is False
        assert graph.check_sql_whitelist(sc['sql_template']) == 'ok', sc['sql_template']
        got = schema_index.select_tables(sc['question'])
        assert got and got[0] == sc['table'], (sc['id'], got)
        assert schema_index.public_scenario_for(sc['question'])['id'] == sc['id']
        assert sc['canonical']['amount_field'] in graph.SAFE_COLUMNS
        assert sc['canonical']['amount_unit']

    # 别名种子只取 mapped_seed；不得声称人工确认/人工金标；候选不进入正式映射
    alias_file = json.loads((ROOT / 'knowledge_assets' / 'dim_metric_alias.json')
                            .read_text(encoding='utf-8'))
    seed_tags = {x['tag'] for x in alias_file['items'] if x['mapping_status'] == 'mapped_seed'}
    cand_tags = {x['tag'] for x in alias_file['items']
                 if x['mapping_status'] == 'candidate_manual_review'}
    assert schema_index.PUBLIC_ALIAS_SEED
    for item in schema_index.PUBLIC_ALIAS_SEED:
        assert item['tag'] in seed_tags
        assert item['tag'] not in cand_tags
        assert item['mapping_status'] == 'mapped_seed'
        assert item['source'] == 'rule_preselected_from_full_audit'
        assert item['human_reviewed'] is False
        assert item['human_confirmed'] is False
        assert item['is_human_gold'] is False
    assert schema_index.SEC_TAG_SEED_ALIASES.get('Revenues') == '营业收入'
    assert 'InvestmentOwnedAtFairValue' not in schema_index.SEC_TAG_SEED_ALIASES
    block = schema_index.tables_block(['pub_fsds_tag_year_tb'])
    assert '未人工确认' in block or '非人工金标' in block

    # 公开指标口径同样不得声称人工确认
    assert metrics.PUBLIC_METRICS
    for m in metrics.PUBLIC_METRICS:
        assert m.get('human_confirmed') is False
        assert m.get('definition') and m.get('tables')
    assert all(m['tables'] and set(m['tables']) <= set(PUB) for m in metrics.PUBLIC_METRICS)
