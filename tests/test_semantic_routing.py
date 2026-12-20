# -*- coding: utf-8 -*-
# 语义/口径类修复的回归单测（不依赖 Ollama；换表回退用假 DB，不依赖 MySQL）
import graph


# ---------- 口径 1：payment_tb 与 contract_main_tb 覆盖项目不重叠 → 0 行时同构换表重查 ----------
def test_swap_paid_table_both_directions():
    pay = "SELECT SUM(paid_amount) FROM payment_tb WHERE project_name='国资大厦弱电改造项目'"
    assert 'contract_main_tb' in graph._swap_paid_table(pay)
    main = "SELECT SUM(paid_amount) FROM contract_main_tb WHERE project_name='滨海智慧园区视频监控项目'"
    assert 'payment_tb' in graph._swap_paid_table(main)


def test_swap_paid_table_keeps_semantics():
    # 引用 payment_tb 独有列（unpaid_amount/party_b）→ 不换表
    assert graph._swap_paid_table(
        "SELECT SUM(unpaid_amount) FROM payment_tb WHERE dept='采购部'"
    ).startswith('SELECT SUM(unpaid_amount) FROM payment_tb')
    # 多表 JOIN → 不换表
    join_sql = ("SELECT SUM(contract_pay_stage_tb.pay_amount) FROM contract_pay_stage_tb "
                "JOIN contract_main_tb ON contract_pay_stage_tb.contract_no = contract_main_tb.contract_no")
    assert graph._swap_paid_table(join_sql) == join_sql
    # 不涉及 paid_amount → 不换表
    cnt = "SELECT COUNT(*) FROM payment_tb"
    assert graph._swap_paid_table(cnt) == cnt


class _FakeCursor:
    def __init__(self):
        self.executed = []
        self._rows, self.description = [], []

    def execute(self, sql):
        self.executed.append(sql)
        if 'contract_main_tb' in sql:      # 换表后的重查命中
            self._rows, self.description = [(260000.00,)], [('SUM(paid_amount)',)]
        else:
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


def test_zero_rows_retries_sibling_table(monkeypatch):
    cur = _FakeCursor()
    monkeypatch.setattr(graph.pymysql, 'connect', lambda **kw: _FakeConn(cur))
    graph._SQL_CACHE.clear()
    out = graph.run_sql({'question': '国资大厦弱电改造项目已付金额合计是多少？',
                         'sql': "SELECT SUM(paid_amount) FROM payment_tb WHERE project_name='国资大厦弱电改造项目'"})
    assert any('contract_main_tb' in s for s in cur.executed)   # 触发了同构表重查
    assert out['answer'] == '260000.0'
    assert '0行' not in out['source']


# ---------- 口径 2：变更后合同金额 = 每份合同最新一条变更的 new_amount 再合计 ----------
_CHANGE_SQL = (
    "SELECT SUM(t.new_amount) FROM (SELECT contract_change_tb.new_amount, contract_change_tb.contract_no, "
    "ROW_NUMBER() OVER (PARTITION BY contract_change_tb.contract_no ORDER BY contract_change_tb.change_date DESC, "
    "contract_change_tb.change_no DESC) AS rn FROM contract_change_tb WHERE contract_change_tb.contract_no IN "
    "(SELECT contract_main_tb.contract_no FROM contract_main_tb WHERE contract_main_tb.project_name='滨海应急指挥平台')) "
    "AS t WHERE t.rn=1")


def test_window_sql_passes_whitelist():
    assert graph.check_sql_whitelist(_CHANGE_SQL) == 'ok'
    assert graph.find_block_keyword(_CHANGE_SQL) == ''
    # 窗口函数放行不放松幻觉列/裸表别名拦截
    assert graph.check_sql_whitelist("SELECT SUM(revenue) OVER () FROM contract_change_tb") != 'ok'
    assert graph.check_sql_whitelist('SELECT c.tax_amount FROM contract_change_tb c') != 'ok'


def test_change_amount_question_requires_sum(monkeypatch):
    # 汇总类问法必须聚合：直接 SUM(new_amount) 也应通过聚合校验（口径由 prompt 保证）
    # 单测不依赖本地 MySQL：用假连接承接 validate_sql 的执行校验
    cur = _FakeCursor()
    monkeypatch.setattr(graph.pymysql, 'connect', lambda **kw: _FakeConn(cur))
    r = graph.validate_sql({'question': '滨海应急指挥平台项目变更后合同金额合计是多少？',
                            'sql': _CHANGE_SQL})
    assert r['validation'] == 'ok'
