# -*- coding: utf-8 -*-
"""SQL 缓存 LRU/失效与同构表回退护栏单测（不依赖真实 MySQL，用假游标）。"""
import graph


class _Cursor:
    def __init__(self, rows=None, cols=None):
        self.executed = []
        self.rows = rows if rows is not None else []
        self.cols = cols if cols is not None else []
        self.description = [(c,) for c in self.cols]

    def execute(self, sql):
        self.executed.append(sql)
        if sql.upper().startswith('SELECT') and 'contract_main_tb' in sql:
            self.rows = [(260000.00,)]
            self.description = [('SUM(paid_amount)',)]
        elif sql.upper().startswith('SELECT'):
            pass

    def fetchall(self):
        return self.rows

    def close(self):
        pass


class _Conn:
    def __init__(self, cur):
        self._cur = cur

    def cursor(self):
        return self._cur

    def close(self):
        pass


def _patch(monkeypatch, cur):
    monkeypatch.setattr(graph.pymysql, 'connect', lambda **kw: _Conn(cur))
    graph._SQL_CACHE.clear()
    graph._drop_db_conn()


def test_validate_then_run_sql_reuses_cached_rows(monkeypatch):
    cur = _Cursor(rows=[(100.0,)], cols=['SUM(paid_amount)'])
    _patch(monkeypatch, cur)
    sql = 'SELECT SUM(paid_amount) FROM payment_tb'
    assert graph.validate_sql({'question': '付了多少钱', 'sql': sql})['validation'] == 'ok'
    out = graph.run_sql({'question': '付了多少钱', 'sql': sql})
    assert out['answer'] == '100.0'
    # 校验阶段执行过一次 SELECT；run_sql 命中缓存不再执行同一条 SQL
    selects = [s for s in cur.executed if s.upper().startswith('SELECT')]
    assert len(selects) == 1


def test_sql_cache_lru_capacity_and_clear(monkeypatch):
    monkeypatch.setattr(graph, '_SQL_CACHE_MAX', 2)
    graph.clear_sql_cache()
    graph._sql_cache_put('a', [(1,)], ['x'])
    graph._sql_cache_put('b', [(2,)], ['x'])
    assert graph._sql_cache_get('a') is not None  # a 变为最近使用
    graph._sql_cache_put('c', [(3,)], ['x'])
    assert list(graph._SQL_CACHE.keys()) == ['a', 'c']
    assert graph._sql_cache_get('b') is None
    graph.clear_sql_cache()
    assert graph._SQL_CACHE == {}


def test_allow_table_swap_only_for_paid_context():
    assert graph._allow_table_swap('国资大厦弱电改造项目已付金额合计是多少？') is True
    assert graph._allow_table_swap('某项目付款金额合计多少') is True
    assert graph._allow_table_swap('某项目合同金额合计是多少？') is False


def test_non_paid_amount_question_does_not_auto_swap_table(monkeypatch):
    cur = _Cursor(rows=[], cols=[])
    _patch(monkeypatch, cur)
    out = graph.run_sql({
        'question': '国资大厦弱电改造项目合同金额合计是多少？',
        'sql': "SELECT SUM(paid_amount) FROM payment_tb WHERE project_name='国资大厦弱电改造项目'",
    })
    assert not any('contract_main_tb' in s for s in cur.executed)
    assert out['source'] == 'SQL查询0行'
    assert 'fallback' not in out


def test_paid_question_swap_is_marked_for_confirmation(monkeypatch):
    cur = _Cursor(rows=[], cols=[])
    _patch(monkeypatch, cur)
    out = graph.run_sql({
        'question': '国资大厦弱电改造项目已付金额合计是多少？',
        'sql': "SELECT SUM(paid_amount) FROM payment_tb WHERE project_name='国资大厦弱电改造项目'",
    })
    assert any('contract_main_tb' in s for s in cur.executed)
    assert out['answer'] == '260000.0'
    assert '同构表回退' in out['source'] and '口径需确认' in out['source']
    assert out['fallback']['type'] == 'table_swap'
    assert out['fallback']['requires_confirmation'] is True
