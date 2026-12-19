# -*- coding: utf-8 -*-
# SQL 护栏单测：白名单（幻觉表/列/别名）+ 非 SELECT/危险词拦截 + 聚合语义校验 + 模糊回退
from graph import check_sql_whitelist, validate_sql, _relax_eq_filters


def test_whitelist_allows_valid_sql():
    assert check_sql_whitelist("SELECT COUNT(*) FROM contract_tb WHERE source_month='2026Q2'") == 'ok'
    assert check_sql_whitelist(
        "SELECT contract_type, SUM(tax_amount) FROM contract_tb GROUP BY contract_type "
        "ORDER BY tax_amount DESC LIMIT 3") == 'ok'
    assert check_sql_whitelist("SELECT * FROM contract_tb WHERE contract_type='服务'") == 'ok'
    assert check_sql_whitelist('SELECT `tax_amount` FROM `contract_tb`') == 'ok'
    assert check_sql_whitelist('SELECT contract_tb.tax_amount FROM contract_tb') == 'ok'


def test_whitelist_blocks_hallucinated_identifiers():
    # 幻觉列 / 幻觉表 / 别名（策略：prompt 不教模型用别名，出现即拦）
    assert check_sql_whitelist('SELECT revenue FROM contract_tb') != 'ok'
    assert check_sql_whitelist("SELECT * FROM contracts WHERE type='服务'") != 'ok'
    assert check_sql_whitelist('SELECT c.tax_amount FROM contract_tb c') != 'ok'


def test_validate_blocks_non_select_and_dangerous_keywords():
    r1 = validate_sql({'sql': 'UPDATE contract_tb SET tax_amount=0'})
    assert '非 SELECT' in r1['validation']
    r2 = validate_sql({'sql': 'SELECT * FROM contract_tb; DROP TABLE contract_tb'})
    assert '危险关键字' in r2['validation']


def test_aggregate_semantic_validation():
    # 汇总类问法但 SQL 只查明细 → 语义校验失败（触发反思重试）
    r = validate_sql({'sql': 'SELECT paid_amount FROM payment_tb',
                      'question': '临港智慧停车项目目前付了多少钱？'})
    assert '语义校验失败' in r['validation']
    # 非汇总问法（单值 lookup）不误伤：不触发语义校验，继续走执行阶段（无需 DB 的断言到此为止）
    r2 = validate_sql({'sql': 'SELECT ytd_amount FROM fin_report_tb',
                       'question': '2026年8月营业总收入本年累计是多少？'})
    assert '语义校验失败' not in r2['validation']


def test_relax_eq_filters_regression():
    # 回归：替换串必须保留 '=' 前后空格，否则生成 project_nameLIKE 非法 SQL
    sql = "SELECT SUM(paid_amount) FROM payment_tb WHERE project_name='临港智慧停车项目'"
    out = _relax_eq_filters(sql)
    assert "project_name LIKE '%临港智慧停车项目%'" in out
    assert 'project_nameLIKE' not in out
    assert '=' not in out
