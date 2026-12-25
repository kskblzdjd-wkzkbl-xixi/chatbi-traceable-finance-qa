# -*- coding: utf-8 -*-
"""SQL 白名单 AST 护栏单测：合法复杂查询放行，写操作/注入/未知表列/系统库一律拒绝。"""
from graph import check_sql_whitelist, find_block_keyword


def test_ast_allows_join_window_cte_subquery_functions_aliases():
    sqls = [
        # 多表 JOIN + 完整表名.列名 + DISTINCT + 聚合
        ("SELECT COUNT(DISTINCT contract_acceptance_tb.contract_no) "
         "FROM contract_acceptance_tb "
         "JOIN contract_main_tb ON contract_acceptance_tb.contract_no = contract_main_tb.contract_no "
         "WHERE contract_main_tb.project_name='滨海应急指挥平台'"),
        # 窗口函数 + 子查询 + 派生表 AS 别名
        ("SELECT SUM(t.new_amount) FROM ("
         "SELECT contract_change_tb.new_amount, contract_change_tb.contract_no, "
         "ROW_NUMBER() OVER (PARTITION BY contract_change_tb.contract_no "
         "ORDER BY contract_change_tb.change_date DESC, contract_change_tb.change_no DESC) AS rn "
         "FROM contract_change_tb WHERE contract_change_tb.contract_no IN ("
         "SELECT contract_main_tb.contract_no FROM contract_main_tb "
         "WHERE contract_main_tb.project_name='滨海应急指挥平台')) AS t WHERE t.rn=1"),
        # CTE：CTE 名称不算真实表，CTE 定义内的真实表仍被校验
        ("WITH contract_stats AS ("
         "SELECT dept, SUM(paid_amount) AS total_paid FROM payment_tb GROUP BY dept) "
         "SELECT dept, total_paid FROM contract_stats ORDER BY total_paid DESC LIMIT 3"),
        # 函数 + AS 别名 + 反引号 + GROUP BY/ORDER BY 引用别名
        ("SELECT `dept`, IFNULL(COALESCE(paid_amount, 0), 0) AS safe_paid, "
         "ROUND(tax_amount, 2) AS tax, DATE_FORMAT(sign_date, '%Y-%m') AS ym "
         "FROM `payment_tb` WHERE `dept`='工程管理部' ORDER BY safe_paid DESC"),
        # 显式 AS 表别名 + JOIN
        ("SELECT c.contract_no, m.project_name FROM contract_tb AS c "
         "JOIN contract_main_tb AS m ON c.contract_no = m.contract_no"),
        # SELECT * / COUNT(*) / DISTINCT
        "SELECT * FROM pub_contract_agency_year_tb WHERE fiscal_year=2024 LIMIT 5",
        "SELECT COUNT(*) FROM contract_txn_tb WHERE is_deleted=0 AND txn_type='award'",
        # 字符串字面量里的 -- 不算注释
        "SELECT * FROM contract_tb WHERE remark='--not-comment'",
    ]
    for sql in sqls:
        assert check_sql_whitelist(sql) == 'ok', (sql, check_sql_whitelist(sql))
        assert find_block_keyword(sql) == '', sql
    # 字符串字面量里的关键字不触发 AST 白名单误报
    assert check_sql_whitelist("SELECT * FROM contract_tb WHERE item='set'") == 'ok'
    # T5：字面量/反引号/注释里的关键字不误伤（词法 token 判断，不用关键字正则）
    assert find_block_keyword("SELECT remark FROM contract_tb WHERE remark='call'") == ''
    assert find_block_keyword("SELECT remark FROM contract_tb WHERE remark='set'") == ''
    assert find_block_keyword('SELECT `delete` FROM contract_tb') == ''
    assert find_block_keyword('SELECT 1 /* delete */') == ''
    assert find_block_keyword('SELECT 1 -- update') == ''
    assert find_block_keyword('DELETE FROM contract_tb') == 'delete'
    assert find_block_keyword('SET autocommit=0') == 'set'
    assert find_block_keyword('CALL proc()') == 'call'


def test_ast_requires_explicit_as_for_aliases():
    assert check_sql_whitelist('SELECT c.tax_amount FROM contract_tb c') != 'ok'
    assert check_sql_whitelist('SELECT c.tax_amount FROM contract_tb AS c') == 'ok'
    assert check_sql_whitelist('SELECT dept total FROM payment_tb') != 'ok'
    assert check_sql_whitelist('SELECT dept AS total FROM payment_tb') == 'ok'


def test_ast_rejects_write_operations_multi_statement_and_union():
    bad = [
        'UPDATE contract_tb SET tax_amount=0',
        'DELETE FROM contract_tb',
        "INSERT INTO contract_tb (contract_no) VALUES ('HT-1')",
        'DROP TABLE contract_tb',
        'ALTER TABLE contract_tb ADD COLUMN x INT',
        'CREATE TABLE x AS SELECT * FROM contract_tb',
        'TRUNCATE TABLE contract_tb',
        'SELECT * FROM contract_tb; DROP TABLE contract_tb',
        'SELECT * FROM contract_tb; SELECT * FROM payment_tb',
        'SELECT COUNT(*) FROM contract_tb UNION SELECT * FROM contract_tb',
        'SELECT * FROM contract_tb UNION ALL SELECT * FROM payment_tb',
    ]
    for sql in bad:
        assert check_sql_whitelist(sql) != 'ok', sql


def test_ast_rejects_unknown_tables_and_columns():
    bad = [
        'SELECT * FROM secret_tb',
        'SELECT * FROM contracts',
        'SELECT revenue FROM contract_tb',
        'SELECT password FROM payment_tb',
        'SELECT SUM(revenue) AS total_paid FROM contract_tb',
        'SELECT c.password FROM contract_tb AS c',
        'SELECT x.tax_amount FROM contract_tb',
        'SELECT SUM(revenue) OVER () FROM contract_change_tb',
        'SELECT tax_amount FROM contract_tb GROUP BY unknown_group',
        'SELECT tax_amount FROM contract_tb ORDER BY unknown_order',
        'SELECT * FROM (SELECT password FROM contract_tb) AS t',
        'SELECT * FROM contract_tb WHERE contract_no IN (SELECT password FROM payment_tb)',
        'WITH x AS (SELECT * FROM secret_tb) SELECT * FROM x',
        'WITH x AS (SELECT password FROM contract_tb) SELECT * FROM x',
    ]
    for sql in bad:
        assert check_sql_whitelist(sql) != 'ok', sql


def test_ast_rejects_system_schema_cross_db_and_comment_injection():
    bad = [
        'SELECT * FROM mysql.user',
        'SELECT * FROM information_schema.tables',
        'SELECT * FROM performance_schema.threads',
        'SELECT * FROM sys.version',
        'SELECT * FROM mysql.contract_tb',
        'SELECT * FROM otherdb.contract_tb',
        'SELECT (SELECT password FROM mysql.user LIMIT 1) FROM contract_tb',
        'SELECT * FROM contract_tb WHERE contract_no IN (SELECT user FROM mysql.user)',
        'SELECT `mysql`.`user` FROM `contract_tb`',
        'SELECT * FROM contract_tb -- ; DROP TABLE contract_tb',
        'SELECT * FROM contract_tb # comment',
        'SELECT /*! 50000 */ * FROM contract_tb',
        'SELECT * FROM contract_tb /* hidden */',
        'SELECT * FROM contract_tb FOR UPDATE',
        'SELECT * FROM contract_tb LOCK IN SHARE MODE',
        'SELECT * INTO @x FROM contract_tb',
        'SELECT @@version FROM contract_tb',
        'SELECT SLEEP(5) FROM contract_tb',
        "SELECT LOAD_FILE('/etc/passwd') FROM contract_tb",
    ]
    for sql in bad:
        assert check_sql_whitelist(sql) != 'ok', sql


def test_ast_allows_existing_fewshot_examples():
    import graph
    for ex in graph.sql_examples:
        assert check_sql_whitelist(ex['a']) == 'ok', ex['a']


# ---------------- A5 审计整改：作用域隔离 / 全 AST 递归 / 单遍词法 / 列别名不污染 ----------------

def test_ast_scoped_cte_and_nested_bypasses_blocked():
    bad = [
        # 自引用非递归 CTE：CTE 名不得豁免同名真实表
        'WITH secret_tb AS (SELECT * FROM secret_tb) SELECT * FROM secret_tb',
        # 子查询内声明的 CTE 不得豁免外层同名真实表
        ('SELECT * FROM (WITH secret_tb AS (SELECT 1 AS x FROM contract_tb) '
         'SELECT * FROM secret_tb) AS t JOIN secret_tb ON 1=1'),
        # 嵌套子查询里的 UNION / SELECT INTO / 锁子句
        ('SELECT * FROM contract_tb WHERE contract_no IN '
         '(SELECT contract_no FROM payment_tb UNION SELECT contract_no FROM contract_tb)'),
        'SELECT * FROM (SELECT * INTO @x FROM contract_tb) AS t',
        'SELECT * FROM (SELECT * FROM contract_tb FOR UPDATE) AS t',
        # 混合引号 + 注释：单遍词法扫描下注释仍被识别（两趟正则会把注释藏进「字面量」）
        'SELECT "a\'b" FROM contract_tb /* hidden */',
        'SELECT "a\'b" FROM contract_tb -- tail',
        # 列别名不得污染物理列白名单（WHERE 里引用 password 不能借 AS password 豁免）
        "SELECT tax_amount AS password FROM contract_tb WHERE password='x'",
    ]
    for sql in bad:
        assert check_sql_whitelist(sql) != 'ok', sql


def test_relax_eq_filters_ast_only_entity_columns_and_escapes_wildcards():
    import graph
    sql = ("SELECT * FROM payment_tb WHERE project_name='a%b_c' "
           "AND dept='采购部' AND contract_no!='HT-1'")
    out = graph._relax_eq_filters(sql)
    assert 'project_name LIKE' in out                 # 实体名称列：放宽为 LIKE
    assert '\\%' in out and '\\_' in out               # 通配符已转义
    assert "dept = '采购部'" in out                    # 非实体名称列不放宽
    assert "contract_no <> 'HT-1'" in out              # 复合比较符不被误改
    # 解析失败的 SQL 原样返回，不抛异常
    assert graph._relax_eq_filters('SELECT ???') == 'SELECT ???'


# ---------------- A6 审计整改：表名/列白名单漂移 ----------------

def test_used_tables_ast_word_boundary_and_subset_check():
    import graph
    import schema_index
    # AST 取表名：contract_party_tb 不能命中 party_tb
    used = schema_index.used_tables('SELECT * FROM contract_party_tb')
    assert used == {'contract_party_tb'} and 'party_tb' not in used
    # contract_payment_tb 不能被当成 payment_tb 触发同构表换表
    sql = 'SELECT SUM(amount) FROM contract_payment_tb'
    assert graph._swap_paid_table(sql) == sql
    # payment_allocation_tb.invoice_no 与 schema 保持一致：补进列白名单
    assert 'invoice_no' in graph.SAFE_COLUMNS
    assert check_sql_whitelist('SELECT invoice_no FROM payment_allocation_tb') == 'ok'
    # 选表校验是子集而不是交集：公开问题里混入旧合成表要拒绝
    r = graph.validate_sql({
        'question': '2024 财年合同金额最高的授予机构是谁？',
        'sql': ('SELECT a.awarding_agency_name FROM pub_contract_agency_year_tb AS a '
                'JOIN contract_main_tb AS m ON 1=1')})
    assert '选表超出检索层候选范围' in r['validation']


# ---------------- Carbon P0-05 收尾：SELECT * 不再无条件放行 ----------------

def test_select_star_rejected_when_table_has_column_outside_whitelist(monkeypatch):
    import graph
    import schema_index
    fake_docs = dict(schema_index.TABLE_DOCS)
    fake_docs['leak_tb'] = {'title': '含未授权列的表', 'columns': ['contract_no', 'secret_col']}
    monkeypatch.setattr(schema_index, 'TABLE_DOCS', fake_docs)
    monkeypatch.setattr(graph, 'SAFE_TABLES', graph.SAFE_TABLES | {'leak_tb'})
    msg = check_sql_whitelist('SELECT * FROM leak_tb')
    assert '禁止 SELECT *' in msg and 'secret_col' in msg
    # 显式列出白名单列仍放行
    assert check_sql_whitelist('SELECT contract_no FROM leak_tb') == 'ok'
    # 现有业务表文档列全部在白名单内：SELECT * 行为不变
    assert check_sql_whitelist('SELECT * FROM contract_tb') == 'ok'
