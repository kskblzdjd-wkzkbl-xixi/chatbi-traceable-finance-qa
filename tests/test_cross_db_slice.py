# -*- coding: utf-8 -*-
"""跨库最小竖切片（xdb_retail_slice_v1）离线校验：数据集结构、题面唯一、SQL 护栏与答案清洗。"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVALS = ROOT / 'evals'
if str(EVALS) not in sys.path:
    sys.path.insert(0, str(EVALS))

import eval_cross_db_slice as xdb  # noqa: E402

DATA = xdb.load_dataset()


def test_dataset_structure_and_unique_questions():
    assert DATA['dataset_version'] == 'xdb_retail_slice_v1'
    assert DATA['database'] == 'chatbi_xdb_retail'
    assert len(DATA['tables']) == 3
    assert {t['name'] for t in DATA['tables']} == {
        'store_sales_tb', 'store_cost_tb', 'supplier_contract_tb'}
    assert len(DATA['questions']) == 20
    qs = [it['question'] for it in DATA['questions']]
    assert len(set(qs)) == 20
    for it in DATA['questions']:
        assert it['id'].startswith('xdb-')
        assert it['ref_sql'].upper().startswith('SELECT')
        assert it['anchors'] and all(str(a).strip() for a in it['anchors'])
        assert it.get('ref_answer', '') != ''


def test_ref_sql_all_pass_cross_db_guard():
    for it in DATA['questions']:
        assert xdb.validate_xdb_sql(it['ref_sql'], DATA) == 'ok', it['id']


def test_guard_rejects_write_cross_db_and_unknown_columns():
    bad = [
        "DELETE FROM store_sales_tb WHERE city='上海'",
        "SELECT * FROM finance_chatbi.contract_tb",
        "SELECT password FROM store_sales_tb",
        "SELECT SLEEP(1) FROM store_sales_tb",
        "SELECT SUM(revenue_amount) FROM store_sales_tb; DROP TABLE store_sales_tb",
        "SELECT SUM(no_such_col) FROM store_sales_tb",
        "SELECT * FROM store_sales_tb WHERE city='上海' AND 1=1 UNION SELECT * FROM mysql.user",
    ]
    for sql in bad:
        assert xdb.validate_xdb_sql(sql, DATA) != 'ok', sql


def test_strip_sql_removes_thinking_fence_and_trailing_semicolon():
    raw = '<think>先想一想</think>```sql\nSELECT SUM(revenue_amount) FROM store_sales_tb;\n```'
    assert xdb._strip_sql(raw) == 'SELECT SUM(revenue_amount) FROM store_sales_tb'
    assert xdb._strip_sql('解释一下\nSELECT COUNT(*) FROM store_cost_tb') == \
        'SELECT COUNT(*) FROM store_cost_tb'
