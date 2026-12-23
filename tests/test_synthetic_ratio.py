# -*- coding: utf-8 -*-
# 合成财务月报：比率类指标必须是合理量级，锚点与列表顺序保持不变
import csv
import random
from decimal import Decimal
from pathlib import Path

import generate_synthetic_data as g

ROOT = Path(__file__).resolve().parents[1]
CSV_PATH = ROOT / 'synthetic' / 'fin_report.csv'


def _read_rows():
    with open(CSV_PATH, encoding='utf-8', newline='') as f:
        return list(csv.reader(f))


def test_ratio_items_are_plausible():
    rows = _read_rows()[1:]
    by_item = {r[1]: r for r in rows}
    assert len(rows) == 78
    for item, (lo, hi) in g.RATIO_RANGES.items():
        row = by_item[item]
        for idx in (3, 4, 5):  # month_amount, ytd_amount, prev_ytd_amount
            if row[idx] == '':
                continue
            val = Decimal(row[idx])
            assert Decimal(lo) <= val <= Decimal(hi), f'{item} 列 {idx} 超出合理范围: {val}'
    # 具体脏值已修正
    assert Decimal(by_item['资产负债率'][4]) <= Decimal('75')
    assert Decimal(by_item['流动比率'][4]) <= Decimal('3')


def test_anchors_and_row_order_unchanged():
    rows = _read_rows()[1:]
    by_item = {r[1]: r for r in rows}
    for item, val in g.ANCHOR_FIN.items():
        assert Decimal(by_item[item][4]) == val
    # report_month 与 row_no 顺序保持 1..78
    assert [int(r[2]) for r in rows] == list(range(1, 79))
    assert all(r[6] == '202608' and r[0] == '天津企业财务月报' for r in rows)


def test_generator_reproduces_csv_and_anchors():
    r = random.Random(g.SEED)
    c_rows = g.build_contract_rows(r)
    p_rows = g.build_payment_rows()
    f_rows = g.build_fin_report_rows(r)
    g.verify_anchors(c_rows, p_rows, f_rows)  # 锚点自检不抛错
    expected = [[str(x) for x in row] for row in f_rows]
    assert _read_rows()[1:] == expected
