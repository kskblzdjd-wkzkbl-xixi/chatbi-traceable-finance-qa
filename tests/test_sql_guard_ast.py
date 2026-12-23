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
