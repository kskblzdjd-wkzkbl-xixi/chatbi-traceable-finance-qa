import graph


def test_normalize_quarter_month_literal_to_q():
    sql = "SELECT SUM(tax_amount) FROM contract_tb WHERE source_month = '2026-04' AND contract_type = '服务'"
    slots = graph._extract_slots('天晟2026年二季度服务类收款合同税额合计多少？', {})
    out = graph._normalize_quarter_sql(sql, slots)
    assert "source_month = '2026Q2'" in out
    assert "2026-04" not in out
    assert "contract_type = '服务'" in out


def test_normalize_quarter_in_list_to_q():
    sql = "SELECT SUM(tax_amount) FROM contract_tb WHERE source_month IN ('2026-04','2026-05','2026-06')"
    slots = {'quarter': '2026Q2'}
    out = graph._normalize_quarter_sql(sql, slots)
    assert "source_month = '2026Q2'" in out
    assert ' IN (' not in out.upper()


def test_normalize_does_not_touch_other_tables_or_missing_quarter():
    sql = "SELECT SUM(tax_amount) FROM contract_tb WHERE source_month = '2026-04'"
    assert graph._normalize_quarter_sql(sql, {}) == sql
    other = "SELECT SUM(paid_amount) FROM payment_tb WHERE paid_amount > 0"
    assert graph._normalize_quarter_sql(other, {'quarter': '2026Q2'}) == other


def test_slots_block_hints_quarter_for_full_question_only_on_contract_tb():
    st = {'question': '天晟2026年二季度服务类收款合同税额合计多少？'}
    block = graph._slots_block(st, ['contract_tb'])
    assert '2026Q2' in block and '服务' in block
    assert '不要写成 2026-04' in block
    assert graph._slots_block(st, ['payment_tb']) == ''


def test_slots_block_injects_report_month_yyyymm_for_fin_report():
    # C 选项：已算出的 report_month 槽位（202608）必须喂给模型，避免模型写成 2026-08
    st = {'question': '2026年8月净利润本年累计是多少？'}
    block = graph._slots_block(st, ['fin_report_tb'])
    assert '报表月份(report_month)=202608' in block
    assert 'YYYYMM' in block and '不要写成 2026-08' in block
    # 不落到 fin_report_tb 时不注入，避免污染其它表的提示词
    assert graph._slots_block(st, ['payment_tb']) == ''


def test_tables_block_dictionary_notes_clarify_column_semantics():
    import schema_index
    ct = schema_index.tables_block(['contract_tb'])
    assert 'remark' in ct and '收款合同' in ct and 'contract_type' in ct
    cc = schema_index.tables_block(['contract_change_tb'])
    assert 'change_no' in cc and 'BG-2026-007' in cc
    pt = schema_index.tables_block(['payment_tb'])
    assert 'unpaid_amount' in pt and 'payable_unpaid' in pt
    fr = schema_index.tables_block(['fin_report_tb'])
    assert 'YYYYMM' in fr and '202608' in fr and 'month_amount 多数为空' in fr


def test_metric_block_injects_definition_for_matched_metric():
    block = graph._metric_block({'question': '滨海应急指挥平台未付款金额是多少？'})
    assert '未付金额' in block and 'unpaid_amount' in block
    assert graph._metric_block({'question': '你好'}) == ''


def test_multi_agent_evidence_explains_contract_tb_demo_scope():
    import multi_agent
    payload = {
        'intent': 'sql',
        'question': '天晟2026年二季度服务类收款合同税额合计多少？',
        'source': 'SQL查询 1 行',
        'sql': "SELECT SUM(tax_amount) FROM contract_tb WHERE source_month = '2026Q2' AND contract_type='服务'",
        'db_rows': [[2402.49]],
        'db_columns': ['tax'],
    }
    block = multi_agent._evidence_block(payload)
    assert 'contract_tb 是收款合同台账' in block
    assert '2026Q2' in block
    assert '收款合同' in block


def test_validate_sql_rejects_wrong_quarter_literal(monkeypatch):
    # 不连库：只要在季度校验处被拦截即可
    st = {
        'question': '2026年二季度服务类合同税额合计',
        'sql': "SELECT SUM(tax_amount) FROM contract_tb WHERE source_month='2026-04' AND contract_type='服务'",
        'slots': {'quarter': '2026Q2', 'contract_type': '服务'},
    }
    res = graph.validate_sql(st)
    assert '季度过滤校验失败' in res['validation']
