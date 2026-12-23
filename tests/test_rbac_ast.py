# -*- coding: utf-8 -*-
# RBAC 行级隔离 AST 改写测试：覆盖 dept 字符串/别名绕过、JOIN OR 泄露、嵌套子查询、
# CTE、ORDER/GROUP/HAVING/LIMIT、全范围角色、无 dept 表、非法 SQL fail-closed、注入转义
import pytest
import sqlglot
from sqlglot import exp

import security


DEPTS = {'admin', 'finance', 'auditor'}


def _scope(sql, role='finance', dept='工程部'):
    return security.apply_row_scope(sql, role, dept)


def _parse_ok(sql):
    ast = sqlglot.parse_one(sql, read='mysql')
    assert ast is not None
    return ast


def test_dept_string_literal_does_not_bypass_scope():
    sql = "SELECT * FROM payment_tb WHERE project_name = 'dept'"
    out = _scope(sql)
    assert "(payment_tb.dept = '工程部')" in out
    assert "project_name = 'dept'" in out
    _parse_ok(out)


def test_dept_in_comment_does_not_bypass_scope():
    out = _scope('SELECT * FROM payment_tb /* dept */')
    assert "(payment_tb.dept = '工程部')" in out
    _parse_ok(out)


def test_alias_named_dept_does_not_bypass_scope():
    sql = 'SELECT * FROM payment_tb AS dept'
    out = _scope(sql)
    assert "(dept.dept = '工程部')" in out
    ast = _parse_ok(out)
    assert isinstance(ast.args.get('where'), exp.Where)


def test_existing_other_dept_filter_still_forced():
    sql = "SELECT * FROM payment_tb WHERE dept = '其他部门'"
    out = _scope(sql, dept='工程部')
    assert "dept = '其他部门'" in out                  # 原过滤保留
    assert "(payment_tb.dept = '工程部')" in out        # 强制追加本部门
    assert " AND (payment_tb.dept = '工程部')" in out
    _parse_ok(out)


def test_existing_or_where_is_parenthesized_before_and():
    out = _scope('SELECT * FROM payment_tb WHERE a = 1 OR b = 2')
    assert "WHERE (a = 1 OR b = 2) AND (payment_tb.dept = '工程部')" in out
    _parse_ok(out)


def test_join_two_dept_tables_uses_and_with_aliases():
    sql = ("SELECT p.id FROM payment_tb p JOIN contract_main_tb c "
           "ON p.contract_main_id = c.id")
    out = _scope(sql)
    assert "(p.dept = '工程部')" in out
    assert "(c.dept = '工程部')" in out
    assert "(p.dept = '工程部') AND (c.dept = '工程部')" in out
    assert '(p.dept = \'工程部\') OR' not in out
    assert '(c.dept = \'工程部\') OR' not in out
    _parse_ok(out)


def test_join_without_alias_qualifies_by_table_name():
    sql = 'SELECT * FROM payment_tb JOIN contract_main_tb ON payment_tb.id = contract_main_tb.id'
    out = _scope(sql)
    assert "(payment_tb.dept = '工程部')" in out
    assert "(contract_main_tb.dept = '工程部')" in out
    assert "(payment_tb.dept = '工程部') AND (contract_main_tb.dept = '工程部')" in out
    _parse_ok(out)


def test_derived_table_and_subquery_scopes_are_both_narrowed():
    derived = _scope("SELECT * FROM (SELECT * FROM payment_tb WHERE dept='其他部门') AS t")
    assert "WHERE dept = '其他部门' AND (payment_tb.dept = '工程部')" in derived
    _parse_ok(derived)

    nested = _scope("SELECT * FROM payment_tb WHERE contract_id IN "
                    "(SELECT contract_id FROM contract_main_tb WHERE dept='其他部门')")
    assert "(payment_tb.dept = '工程部')" in nested
    assert "WHERE dept = '其他部门' AND (contract_main_tb.dept = '工程部')" in nested
    _parse_ok(nested)

    exists = _scope("SELECT * FROM payment_tb WHERE EXISTS "
                    "(SELECT 1 FROM contract_main_tb WHERE dept = '其他部门')")
    assert "(payment_tb.dept = '工程部')" in exists
    assert "(contract_main_tb.dept = '工程部')" in exists
    _parse_ok(exists)


def test_tail_clauses_stay_after_injected_where():
    sql = ("SELECT p.dept, SUM(p.paid_amount) FROM payment_tb p "
           "WHERE p.project_name = '滨海应急指挥平台' "
           "GROUP BY p.dept HAVING SUM(p.paid_amount) > 0 "
           "ORDER BY SUM(p.paid_amount) DESC LIMIT 5")
    out = _scope(sql)
    assert "(p.dept = '工程部')" in out
    cond_pos = out.index("p.dept = '工程部'")
    assert cond_pos < out.index('GROUP BY')
    assert cond_pos < out.index('HAVING')
    assert cond_pos < out.index('ORDER BY')
    assert cond_pos < out.index('LIMIT 5')
    assert out.rstrip().endswith('LIMIT 5')
    _parse_ok(out)

    no_where = _scope('SELECT COUNT(*) FROM payment_tb GROUP BY dept ORDER BY dept LIMIT 2')
    assert "(payment_tb.dept = '工程部')" in no_where
    assert no_where.index("payment_tb.dept = '工程部'") < no_where.index('GROUP BY')
    assert no_where.rstrip().endswith('LIMIT 2')
    _parse_ok(no_where)


def test_union_branches_are_each_scoped():
    out = _scope('SELECT * FROM payment_tb UNION ALL SELECT * FROM contract_main_tb')
    assert "(payment_tb.dept = '工程部')" in out
    assert "(contract_main_tb.dept = '工程部')" in out
    _parse_ok(out)


@pytest.mark.parametrize('role', ['admin', 'auditor'])
def test_all_scope_roles_unchanged(role):
    sql = 'SELECT SUM(paid_amount) FROM payment_tb'
    assert _scope(sql, role=role, dept='工程部') == sql


def test_no_dept_unchanged():
    sql = 'SELECT SUM(paid_amount) FROM payment_tb'
    assert _scope(sql, role='finance', dept=None) == sql
    assert _scope(sql, role='finance', dept='') == sql


def test_table_without_dept_column_unchanged():
    sql = 'SELECT SUM(pay_amount) FROM contract_pay_stage_tb LIMIT 50'
    assert _scope(sql) == sql
    pub = ('SELECT awarding_agency_name, obligation_sum FROM pub_contract_agency_year_tb '
           'WHERE fiscal_year=2024 ORDER BY obligation_sum DESC LIMIT 1')
    assert _scope(pub) == pub


def test_cte_names_not_misjudged_as_real_tables():
    sql = 'WITH p AS (SELECT * FROM payment_tb) SELECT * FROM p'
    assert security.referenced_tables(sql) == ['payment_tb']
    out = _scope(sql)
    assert "(payment_tb.dept = '工程部')" in out
    assert "(p.dept = '工程部')" not in out
    _parse_ok(out)

    # CTE 名与 dept 表同名：外层引用是 CTE 不应被当作真实表，CTE 体内真实表仍被收窄
    sql2 = 'WITH payment_tb AS (SELECT * FROM contract_main_tb) SELECT * FROM payment_tb'
    out2 = _scope(sql2)
    assert "(contract_main_tb.dept = '工程部')" in out2
    assert "(payment_tb.dept = '工程部')" not in out2
    _parse_ok(out2)

    # CTE 体内藏无权表仍被表级权限拒绝
    with pytest.raises(PermissionError):
        _scope('WITH x AS (SELECT * FROM fin_report_tb) SELECT * FROM x', role='auditor')


def test_cte_self_reference_cannot_bypass_table_permission():
    # 同名 CTE 自引用按真实表处理（fail-closed），不能被当成 CTE 绕开表级拒绝
    with pytest.raises(PermissionError):
        _scope('WITH fin_report_tb AS (SELECT * FROM fin_report_tb) SELECT * FROM fin_report_tb',
               role='auditor')


def test_string_literal_fake_table_ignored_in_reference_check():
    sql = "SELECT 'from mysql.user' AS note, SUM(paid_amount) FROM payment_tb"
    assert security.referenced_tables(sql) == ['payment_tb']
    out = _scope(sql)
    assert "(payment_tb.dept = '工程部')" in out


def test_invalid_and_unsafe_sql_fail_closed():
    with pytest.raises(PermissionError):
        _scope('SELECT FROM')
    with pytest.raises(PermissionError):
        _scope('SELECT * FROM payment_tb; DROP TABLE payment_tb')
    with pytest.raises(PermissionError):
        _scope('SELECT * FROM payment_tb; SELECT * FROM contract_main_tb')
    for dml in ('UPDATE payment_tb SET paid_amount = 0',
                'DELETE FROM payment_tb',
                'INSERT INTO payment_tb(paid_amount) VALUES (1)',
                'DROP TABLE payment_tb'):
        with pytest.raises(PermissionError):
            _scope(dml)
    # 未知角色/无权表/系统库/跨库表一律拒绝
    with pytest.raises(PermissionError):
        _scope('SELECT * FROM payment_tb', role='guest')
    with pytest.raises(PermissionError):
        _scope('SELECT * FROM fin_report_tb', role='auditor')
    for role in DEPTS:
        with pytest.raises(PermissionError):
            _scope('SELECT * FROM mysql.user', role=role)
        with pytest.raises(PermissionError):
            _scope('SELECT * FROM information_schema.tables', role=role)
        with pytest.raises(PermissionError):
            _scope('SELECT * FROM otherdb.payment_tb', role=role)


def test_dept_value_is_escaped_and_roundtrips():
    payloads = ["工程'部", "工程部' OR '1'='1", "a\\' OR 1=1 -- "]
    for payload in payloads:
        out = _scope('SELECT COUNT(*) FROM payment_tb', dept=payload)
        _parse_ok(out)
        assert payload not in out or payload == "工程'部"  # 注入串不原样落进 SQL
        ast = sqlglot.parse_one(out, read='mysql')
        lits = [n for n in ast.find_all(exp.Literal) if n.is_string]
        assert len(lits) == 1
        assert lits[0].this == payload       # 值被安全转义且语义不变
