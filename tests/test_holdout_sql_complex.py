# -*- coding: utf-8 -*-
"""复杂 SQL 留出集测试：覆盖类型、去重、护栏/只读、expected 由 synthetic CSV 纯 Python 复算。"""
import collections
import csv
import sys
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import bench_v2_holdout_sql as bhs  # noqa: E402

SYNTHETIC = ROOT / 'synthetic'
REQUIRED_KINDS = {'join', 'window_topn', 'yoy_mom', 'subquery', 'having', 'date_field_calc'}


def _rows(name):
    with open(SYNTHETIC / name, encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))


def _d(x):
    return Decimal(x) if x not in (None, '') else None


def _q2(value):
    return float(Decimal(value).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))


def _csv_expected():
    """独立于 HOLDOUT_ITEMS 常量，用 pure Python 从 synthetic/*.csv 复算全部 expected。"""
    cm = _rows('contract_main.csv')
    acc = _rows('contract_acceptance.csv')
    party = _rows('contract_party.csv')
    chg = _rows('contract_change.csv')
    pay = _rows('payment.csv')
    fin = _rows('fin_report.csv')
    ct = _rows('contract.csv')
    stage = _rows('contract_pay_stage.csv')
    exp = {}

    # sql-ho-01 各项目已验收合同数 + 合同金额合计
    acc_nos = {r['contract_no'] for r in acc}
    g = collections.defaultdict(lambda: [0, Decimal('0')])
    for r in cm:
        if r['contract_no'] in acc_nos:
            g[r['project_name']][0] += 1
            g[r['project_name']][1] += _d(r['contract_amount'])
    exp['sql-ho-01'] = sorted(
        [[k, v[0], float(v[1])] for k, v in g.items()], key=lambda x: -x[2])

    # sql-ho-02 乙方为滨海建工有限公司的合同累计已付
    nos = {r['contract_no'] for r in party
           if r['party_role'] == '乙方' and r['party_name'] == '滨海建工有限公司'}
    exp['sql-ho-02'] = float(sum(_d(r['paid_amount']) for r in cm if r['contract_no'] in nos))

    # sql-ho-03 每个合同类型下合同金额最高的合同
    best = {}
    for r in cm:
        t = r['contract_type']
        cur = best.get(t)
        if cur is None:
            best[t] = r
            continue
        ra, ca = _d(r['contract_amount']), _d(cur['contract_amount'])
        if ra > ca or (ra == ca and r['contract_no'] < cur['contract_no']):
            best[t] = r
    exp['sql-ho-03'] = sorted(
        [[r['contract_type'], r['contract_no'], float(_d(r['contract_amount']))]
         for r in best.values()], key=lambda x: -x[2])

    # sql-ho-04 每个项目下合同金额前二
    by_proj = collections.defaultdict(list)
    for r in pay:
        by_proj[r['project_name']].append(r)
    out4 = []
    for proj, rs in by_proj.items():
        top = sorted(rs, key=lambda r: (-_d(r['contract_amount']), r['contract_no']))[:2]
        out4 += [[proj, r['contract_name'], float(_d(r['contract_amount']))] for r in top]
    exp['sql-ho-04'] = sorted(out4, key=lambda x: -x[2])

    # sql-ho-05 同比增幅 top3
    vals = []
    for r in fin:
        y, p = _d(r['ytd_amount']), _d(r['prev_ytd_amount'])
        if y is not None and p not in (None, Decimal('0')):
            pct = (y - p) / p * Decimal('100')
            vals.append([r['item'], _q2(pct)])
    exp['sql-ho-05'] = sorted(vals, key=lambda x: -x[1])[:3]

    # sql-ho-06 资产总额同比增减额
    row = next(r for r in fin if r['item'] == '资产总额')
    exp['sql-ho-06'] = float(_d(row['ytd_amount']) - _d(row['prev_ytd_amount']))

    # sql-ho-07 未付金额高于全表平均未付
    avg_unpaid = sum(_d(r['unpaid_amount']) for r in pay) / Decimal(len(pay))
    exp['sql-ho-07'] = sorted(
        [[r['contract_name'], float(_d(r['unpaid_amount']))] for r in pay
         if _d(r['unpaid_amount']) > avg_unpaid], key=lambda x: -x[1])

    # sql-ho-08 已付金额高于同类型平均
    by_type = collections.defaultdict(list)
    for r in cm:
        by_type[r['contract_type']].append(r)
    out8 = []
    for rs in by_type.values():
        av = sum(_d(r['paid_amount']) for r in rs) / Decimal(len(rs))
        out8 += [[r['contract_no']] for r in rs if _d(r['paid_amount']) > av]
    exp['sql-ho-08'] = sorted(out8)

    # sql-ho-09 部门合同金额合计超过 300 万
    by_dept = collections.defaultdict(Decimal)
    for r in cm:
        by_dept[r['dept']] += _d(r['contract_amount'])
    exp['sql-ho-09'] = sorted(
        [[k, float(v)] for k, v in by_dept.items() if v > Decimal('3000000')],
        key=lambda x: -x[1])

    # sql-ho-10 同名合同出现 >= 3 次（排序按 cnt DESC, MIN(contract_no) ASC）
    cnt = collections.Counter(r['contract_name'] for r in ct)
    first_no = {}
    for r in ct:
        first_no.setdefault(r['contract_name'], r['contract_no'])
    rows10 = [(n, v, first_no[n]) for n, v in cnt.items() if v >= 3]
    exp['sql-ho-10'] = [[n, v] for n, v, _ in sorted(rows10, key=lambda x: (-x[1], x[2]))]

    # sql-ho-11 3月1日后签订且已付比例 < 50%
    rows11 = []
    for r in cm:
        ratio = _d(r['paid_amount']) / _d(r['contract_amount'])
        if r['sign_date'] >= '2026-03-01' and ratio < Decimal('0.5'):
            rows11.append([r['contract_no'], _q2(ratio * Decimal('100'))])
    exp['sql-ho-11'] = sorted(rows11, key=lambda x: x[0])

    # sql-ho-12 7月1日后验收合同的乙方
    party_map = {(r['contract_no'], r['party_role']): r['party_name'] for r in party}
    exp['sql-ho-12'] = sorted(
        [[r['contract_no'], party_map[(r['contract_no'], '乙方')], r['acceptance_date']]
         for r in acc if r['acceptance_date'] >= '2026-07-01'], key=lambda x: x[0])

    # sql-ho-13 按月付款合计及环比
    by_month = collections.defaultdict(Decimal)
    for r in stage:
        by_month[r['pay_date'][:7]] += _d(r['pay_amount'])
    prev, rows13 = None, []
    for month in sorted(by_month):
        total = by_month[month]
        mom = None if prev is None else _q2((total - prev) / prev * Decimal('100'))
        rows13.append([month, float(total), mom])
        prev = total
    exp['sql-ho-13'] = rows13

    # sql-ho-14 每份合同最新变更后金额按项目汇总
    latest = {}
    for r in chg:
        key = (r['change_date'], r['change_no'])
        if r['contract_no'] not in latest or key > latest[r['contract_no']][0]:
            latest[r['contract_no']] = (key, r)
    proj_map = {r['contract_no']: r['project_name'] for r in cm}
    by_proj14 = collections.defaultdict(Decimal)
    for no, (_, r) in latest.items():
        by_proj14[proj_map[no]] += _d(r['new_amount'])
    exp['sql-ho-14'] = sorted(
        [[k, float(v)] for k, v in by_proj14.items()], key=lambda x: -x[1])
    return exp


def test_holdout_count_ids_questions_sql_unique():
    items = bhs.HOLDOUT_ITEMS
    n = len(items)
    assert 10 <= n <= 15
    assert all(it['split'] == 'holdout' for it in items)
    assert len({it['id'] for it in items}) == n
    assert len({it['question'] for it in items}) == n
    assert len({it['sql'] for it in items}) == n
    # 不复用主题库 / 已有留出集问题
    from eval_bench import split_items
    used = {it['question'] for it in split_items()}
    for mod_name in ('bench_v2_holdout', 'bench_v2_holdout_v2'):
        try:
            mod = __import__(mod_name, fromlist=['HOLDOUT_ITEMS'])
            used |= {it['question'] for it in mod.HOLDOUT_ITEMS}
        except Exception:
            pass
    assert not ({it['question'] for it in items} & used)


def test_holdout_kind_and_construct_coverage():
    items = bhs.HOLDOUT_ITEMS
    kinds = {it['kind'] for it in items}
    assert kinds == REQUIRED_KINDS == set(bhs.KIND_LABELS)
    for kind in REQUIRED_KINDS:
        assert sum(1 for it in items if it['kind'] == kind) >= 2, kind
    tags = {t for it in items for t in it.get('tags') or []}
    assert bhs._REQUIRED_TAGS <= tags
    sqls = [it['sql'].upper() for it in items]
    assert sum('JOIN' in s for s in sqls) >= 3                 # 多表 JOIN
    assert sum('OVER (' in s and 'PARTITION BY' in s for s in sqls) >= 2  # 窗口 TopN
    assert sum('HAVING' in s for s in sqls) >= 2               # 聚合 + HAVING
    assert sum('(SELECT' in s or 'FROM (' in s for s in sqls) >= 3  # 子查询/派生表
    assert sum('* 100' in s for s in sqls) >= 2                # 同比/环比/比例计算
    assert sum(it['kind'] == 'yoy_mom' for it in items) >= 2
    assert any('mom' in (it.get('tags') or []) for it in items)


def test_holdout_required_fields_guard_readonly_and_source_tables():
    for it in bhs.HOLDOUT_ITEMS:
        iid = it['id']
        assert it['expected'] is not None, iid
        assert it.get('expected_basis'), iid
        assert it.get('verification_note'), iid
        assert it['verification_status'] in ('db_verified', 'csv_verified', 'sql_syntax_only'), iid
        assert it['verification_status'] != 'sql_syntax_only', iid
        assert it.get('source_tables'), iid
        # sqlglot 单条只读 AST + 现有/降级护栏
        assert bhs._parse_readonly_ast(it['sql']) is not None, iid
        ok, detail, _guard = bhs.check_sql_guard(it['sql'])
        assert ok, f'{iid}: {detail}'
        assert set(bhs.referenced_tables(it['sql'])) == set(it['source_tables']), iid
        if it['answer_format'] == 'rows':
            cols = it.get('columns') or []
            assert it['expected'] and all(len(r) == len(cols) for r in it['expected']), iid
        else:
            assert it['answer_format'] == 'scalar', iid
            assert not isinstance(it['expected'], (list, dict)), iid


def test_guard_rejects_write_and_multi_statement():
    assert bhs.check_sql_guard('UPDATE contract_tb SET tax_amount=0')[0] is False
    assert bhs.check_sql_guard('DELETE FROM contract_tb')[0] is False
    assert bhs.check_sql_guard('SELECT 1; DROP TABLE contract_tb')[0] is False
    assert bhs.check_sql_guard('')[0] is False
    # 白名单若可用，系统库同样被拦截
    ok, detail, guard = bhs.check_sql_guard('SELECT * FROM mysql.user')
    if guard == 'graph+sqlglot':
        assert ok is False and detail


def test_expected_values_match_pure_python_csv_computation():
    items = {it['id']: it for it in bhs.HOLDOUT_ITEMS}
    computed = _csv_expected()
    assert set(computed) == set(items)
    for iid, exp in computed.items():
        assert items[iid]['expected'] == exp, f'{iid} expected 常量与 CSV 复算不一致'
        # 同时走 matches_expected 校验路径（模拟 DB 返回行）
        actual = [[exp]] if items[iid]['answer_format'] == 'scalar' else exp
        ok, why = bhs.matches_expected(items[iid], actual)
        assert ok, f'{iid}: {why}'


def test_matches_expected_tolerance_null_and_mismatch():
    scalar = {'answer_format': 'scalar', 'expected': 117999.39}
    assert bhs.matches_expected(scalar, [(Decimal('117999.39'),)])[0] is True
    assert bhs.matches_expected(scalar, [(Decimal('117999.389'),)])[0] is True
    assert bhs.matches_expected(scalar, [(Decimal('117999.50'),)])[0] is False
    assert bhs.matches_expected(scalar, [])[0] is False
    row_item = {'answer_format': 'rows', 'expected': [['2026-02', 300000, None], ['2026-03', 750000, 150.0]]}
    assert bhs.matches_expected(row_item, [('2026-02', Decimal('300000.00'), None),
                                           ('2026-03', Decimal('750000.00'), Decimal('150.00'))])[0] is True
    assert bhs.matches_expected(row_item, [('2026-02', Decimal('300000.00'), 0),
                                           ('2026-03', Decimal('750000.00'), Decimal('150.00'))])[0] is False
    assert bhs.matches_expected(row_item, [('2026-02', Decimal('300000.00'), None)])[0] is False


def test_check_holdout_sql_and_bench_v2_entry(capsys):
    assert bhs.check_holdout_sql() == 0
    out = capsys.readouterr().out
    assert 'FAIL 0' in out and 'db_verified=14' in out
    import bench_v2
    assert bench_v2.check_holdout_sql() == 0
    out2 = capsys.readouterr().out
    assert '复杂 SQL 留出集结构校验' in out2
