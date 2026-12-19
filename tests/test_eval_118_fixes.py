# -*- coding: utf-8 -*-
# 真实评估（118 题）暴露的 8 个 bug 的回归单测（不依赖 Ollama / MySQL）
import graph


# ---------- Bug 1：SQL 别名被白名单误判 ----------
def test_whitelist_allows_sql_alias():
    sql = ("SELECT dept, SUM(paid_amount) AS total_paid FROM payment_tb "
           "GROUP BY dept ORDER BY total_paid DESC LIMIT 1")
    assert graph.check_sql_whitelist(sql) == 'ok'
    # 别名不放松幻觉列/表拦截
    assert graph.check_sql_whitelist("SELECT SUM(revenue) AS total_paid FROM contract_tb") != 'ok'
    assert graph.check_sql_whitelist('SELECT c.tax_amount FROM contract_tb c') != 'ok'


# ---------- Bug 2：黑名单 set 误伤 ----------
def test_block_keyword_uses_word_boundary():
    assert graph.find_block_keyword('SELECT * FROM information_schema.columns') == ''
    assert graph.find_block_keyword('SELECT offset FROM contract_tb') == ''
    assert graph.find_block_keyword('SELECT * FROM settings') == ''
    assert graph.find_block_keyword('UPDATE contract_tb SET tax_amount=0') == 'update'
    r = graph.validate_sql({'sql': 'UPDATE contract_tb SET tax_amount=0'})
    assert '非 SELECT' in r['validation']
    r2 = graph.validate_sql({'sql': 'SELECT * FROM contract_tb; DROP TABLE contract_tb'})
    assert '危险关键字' in r2['validation']


# ---------- Bug 3：澄清规则过严 ----------
def test_clarify_not_triggered_for_clear_aggregate_with_table():
    assert graph._needs_clarify({'question': '付款台账里未付金额合计是多少？', 'slots': {}}) is False
    assert graph._needs_clarify({'question': '付了多少钱？', 'slots': {}}) is True
    st = {'question': '付款台账里未付金额合计是多少？', 'intent': 'sql', 'slots': {}}
    assert graph.route_after_classify(st) == 'sql'


# ---------- Bug 4：写操作没被拦截 ----------
def test_write_requests_go_to_fail_branch():
    for q in ('把收款合同表里的税额全部改成0', '帮我删除 contract_tb 表', '插入一条付款记录'):
        st = graph.classify({'question': q})
        assert st['intent'] == 'blocked', q
        assert graph.route_after_classify({'question': q, 'intent': st['intent'], 'slots': {}}) == 'fail'
        out = graph.sql_fail({'question': q, 'intent': 'blocked', 'validation': '写操作'})
        assert out['source'] == 'SQL-FAIL' and '无法' in out['answer']


# ---------- Bug 5：元数据类问题走错路 ----------
def test_metadata_questions_route_to_rag(monkeypatch):
    monkeypatch.setattr(graph, '_classify_intent', lambda q: 'sql')   # 即便 LLM 判 sql 也要纠正
    for q in ('合同台账主表有哪些关键字段？', '担保管理有哪些关键字段？', '合同变更阶段子表记录哪些字段？'):
        assert graph.classify({'question': q})['intent'] == 'rag', q
    assert graph.classify({'question': '合同金额是多少？'})['intent'] == 'sql'


# ---------- Bug 6 / 7：0 行回退 + 聚合单值格式化（假 DB，无 MySQL 依赖）----------
class _FakeCursor:
    def __init__(self, responses):
        self.responses = responses
        self.executed = []
        self._rows = []
        self.description = []

    def execute(self, sql):
        self.executed.append(sql)
        for matcher, rows, cols in self.responses:
            if matcher(sql):
                self._rows, self.description = rows, [(c,) for c in cols]
                return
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


def _patch_db(monkeypatch, responses):
    cur = _FakeCursor(responses)
    monkeypatch.setattr(graph.pymysql, 'connect', lambda **kw: _FakeConn(cur))
    graph._SQL_CACHE.clear()
    return cur


def test_zero_rows_triggers_like_retry(monkeypatch):
    is_like = lambda s: ' LIKE ' in s
    cur = _patch_db(monkeypatch, [
        (is_like, [(260000.00,)], ['SUM(paid_amount)']),      # 放宽后命中
        (lambda s: True, [], ['SUM(paid_amount)']),           # 精确匹配 0 行
    ])
    out = graph.run_sql({'question': '国资大厦弱电改造项目已付金额合计是多少？',
                         'sql': "SELECT SUM(paid_amount) FROM payment_tb WHERE project_name='国资大厦弱电改造项目'"})
    assert any(' LIKE ' in s for s in cur.executed)          # 触发了 LIKE 重查
    assert '0行' not in out['source']
    assert '260000' in out['answer']


def test_aggregate_single_value_answer_is_number(monkeypatch):
    _patch_db(monkeypatch, [
        (lambda s: True, [(4670000.00,)], ['SUM(contract_change_tb.new_amount)']),
    ])
    out = graph.run_sql({'question': '滨海应急指挥平台项目变更后合同金额合计是多少？',
                         'sql': 'SELECT SUM(contract_change_tb.new_amount) FROM contract_change_tb'})
    assert 'SUM(' not in out['answer']
    assert out['answer'] == '4670000.0'


# ---------- Bug 8：静态话术保底触发过早 ----------
def test_retrieval_recalls_jicai_settlement_corpus():
    hits = graph.retrieve('集采合同结算口径有什么特点？')
    assert hits
    assert any('虚拟项目' in t or '集采' in (m.get('topic') or '') for t, m, _ in hits)


def test_rag_falls_back_to_corpus_excerpt_when_llm_down(monkeypatch):
    class _Boom:
        def invoke(self, _payload):
            raise RuntimeError('ollama down')

    monkeypatch.setattr(graph, 'rag_chain', _Boom())
    out = graph.rag_answer({'question': '集采合同结算口径有什么特点？'})
    assert out['source'] != '静态话术保底'
    assert '虚拟项目' in out['answer']
