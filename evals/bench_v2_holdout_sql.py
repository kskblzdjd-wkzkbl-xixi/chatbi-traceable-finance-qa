# -*- coding: utf-8 -*-
"""bench-v2.3 复杂 SQL 新留出集（14 题，封存；不用于开发调参）

补齐评审缺口：bench_v2_holdout_v2（30 题）全部是从手册原文抽取的 RAG 题，
缺少正式留出的复杂 SQL 查询（JOIN / 窗口函数 / 同比环比 / 子查询 / HAVING / 日期字段计算）。

设计：
  - 题目与参考 SQL 全部基于 synthetic/*.csv 合成财务库（9 张表），不碰真实库口径；
  - expected 先由 synthetic/*.csv 纯 Python 计算核对，再在本地 MySQL 用只读 SELECT
    实测一致（verification_status='db_verified'）；未连库环境可运行 --verify-db 复验，
    连库失败时只提示未完成 live DB 验证，不伪造通过率；
  - 参考 SQL 全部通过现有 graph.check_sql_whitelist（导入失败降级为 sqlglot 解析）
    以及 sqlglot 单条只读校验；CTE（WITH）目前会被现有白名单拒绝，因此“CTE/子查询”
    覆盖使用子查询/相关子查询/派生表写法；
  - 仅做结构、护栏、覆盖、去重与 expected 校验；不跑模型，冻结后不据此调参。

用法：
  python bench_v2_holdout_sql.py --check
  python bench_v2_holdout_sql.py --verify-db
  python bench_v2_holdout_sql.py --list
"""
from __future__ import annotations


import os as _os, sys as _sys
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _ROOT not in _sys.path:
    _sys.path.insert(0, _ROOT)

import argparse
import sys

sys.stdout.reconfigure(encoding='utf-8')

HOLDOUT_VERSION = 'bench-v2.3-sql-holdout-14'

KIND_LABELS = {
    'join': '多表JOIN',
    'window_topn': '窗口函数/分组TopN',
    'yoy_mom': '同比/月度环比',
    'subquery': 'CTE/子查询',
    'having': '聚合+HAVING',
    'date_field_calc': '日期/字段计算',
}

_REQUIRED_TAGS = {
    'join', 'window', 'topn', 'yoy', 'mom', 'subquery', 'having',
    'date_filter', 'field_calc',
}

_BASIS = 'synthetic_csv_python + live_mysql_readonly_select'
_NOTE = 'expected 由 synthetic/*.csv 纯 Python 计算，并与本地 MySQL 只读 SELECT 结果核对一致（2026-12-23）'


def _item(**kw) -> dict:
    item = {
        'split': 'holdout',
        'expected_basis': _BASIS,
        'verification_status': 'db_verified',
        'verification_note': _NOTE,
    }
    item.update(kw)
    return item


HOLDOUT_ITEMS = [
    _item(
        id='sql-ho-01',
        question='合同台账主表中，各项目已验收合同的合同数量和合同金额合计分别是多少？',
        sql="""SELECT m.project_name, COUNT(*) AS contract_cnt, SUM(m.contract_amount) AS total_amount
FROM contract_main_tb AS m JOIN contract_acceptance_tb AS a ON m.contract_no = a.contract_no
GROUP BY m.project_name
ORDER BY total_amount DESC""",
        kind='join',
        tags=['join', 'aggregate', 'group_by'],
        source_tables=['contract_main_tb', 'contract_acceptance_tb'],
        answer_format='rows',
        columns=['project_name', 'contract_cnt', 'total_amount'],
        expected=[
            ['滨海应急指挥平台', 2, 2300000],
            ['临港智慧停车项目', 2, 1930000],
            ['国资大厦弱电改造项目', 1, 450000],
        ],
    ),
    _item(
        id='sql-ho-02',
        question='合同台账主表中，相对方乙方为滨海建工有限公司的合同，累计已付金额合计是多少？',
        sql="""SELECT SUM(m.paid_amount) AS total_paid
FROM contract_main_tb AS m JOIN contract_party_tb AS p ON m.contract_no = p.contract_no
WHERE p.party_role = '乙方' AND p.party_name = '滨海建工有限公司'""",
        kind='join',
        tags=['join', 'aggregate'],
        source_tables=['contract_main_tb', 'contract_party_tb'],
        answer_format='scalar',
        columns=['total_paid'],
        expected=1200000,
    ),
    _item(
        id='sql-ho-03',
        question='合同台账主表中，每个合同类型下合同金额最高的合同编号和合同金额分别是多少？',
        sql="""SELECT t.contract_type, t.contract_no, t.contract_amount
FROM (
  SELECT contract_type, contract_no, contract_amount,
         ROW_NUMBER() OVER (PARTITION BY contract_type ORDER BY contract_amount DESC, contract_no ASC) AS rn
  FROM contract_main_tb
) AS t
WHERE t.rn = 1
ORDER BY t.contract_amount DESC""",
        kind='window_topn',
        tags=['window', 'topn', 'partition'],
        source_tables=['contract_main_tb'],
        answer_format='rows',
        columns=['contract_type', 'contract_no', 'contract_amount'],
        expected=[
            ['施工', 'HT-2026-001', 2000000],
            ['购销', 'HT-2026-003', 1250000],
            ['服务', 'HT-2026-007', 360000],
            ['租赁', 'HT-2026-008', 240000],
        ],
    ),
    _item(
        id='sql-ho-04',
        question='付款台账中，每个项目下合同金额排名前二的合同名称和合同金额分别是多少？',
        sql="""SELECT t.project_name, t.contract_name, t.contract_amount
FROM (
  SELECT project_name, contract_name, contract_amount,
         ROW_NUMBER() OVER (PARTITION BY project_name ORDER BY contract_amount DESC, contract_no ASC) AS rn
  FROM payment_tb
) AS t
WHERE t.rn <= 2
ORDER BY t.contract_amount DESC""",
        kind='window_topn',
        tags=['window', 'topn', 'partition'],
        source_tables=['payment_tb'],
        answer_format='rows',
        columns=['project_name', 'contract_name', 'contract_amount'],
        expected=[
            ['滨海应急指挥平台', '应急指挥中心改造', 2000000],
            ['临港智慧停车项目', '智慧停车系统开发', 1200000],
            ['滨海智慧园区视频监控项目', '园区光纤铺设工程', 880000],
            ['临港智慧停车项目', '停车设备采购', 650000],
            ['滨海智慧园区视频监控项目', '视频监控运维服务合同', 520000],
            ['社区宽带接入项目', '智慧物业管理系统', 450000],
            ['社区宽带接入项目', '小区宽带接入服务', 360000],
        ],
    ),
    _item(
        id='sql-ho-05',
        question='2026年8月财务报表中，本年累计同比增幅最高的三个指标及其同比增幅（%）分别是多少？',
        sql="""SELECT item, ROUND((ytd_amount - prev_ytd_amount) / prev_ytd_amount * 100, 2) AS yoy_pct
FROM fin_report_tb
WHERE report_month = '202608'
  AND ytd_amount IS NOT NULL
  AND prev_ytd_amount IS NOT NULL
  AND prev_ytd_amount <> 0
ORDER BY yoy_pct DESC
LIMIT 3""",
        kind='yoy_mom',
        tags=['yoy', 'ratio', 'fin_report'],
        source_tables=['fin_report_tb'],
        answer_format='rows',
        columns=['item', 'yoy_pct'],
        expected=[
            ['投资活动现金流量净额', 1616.56],
            ['应付债券', 1161.70],
            ['长期股权投资', 1036.54],
        ],
    ),
    _item(
        id='sql-ho-06',
        question='2026年8月资产总额本年累计较上年同期增加了多少？',
        sql="""SELECT ROUND(ytd_amount - prev_ytd_amount, 2) AS increase_amount
FROM fin_report_tb
WHERE item = '资产总额' AND report_month = '202608'""",
        kind='yoy_mom',
        tags=['yoy', 'field_calc'],
        source_tables=['fin_report_tb'],
        answer_format='scalar',
        columns=['increase_amount'],
        expected=117999.39,
    ),
    _item(
        id='sql-ho-07',
        question='付款台账中，未付金额高于全部合同平均未付金额的合同名称及未付金额有哪些？',
        sql="""SELECT contract_name, unpaid_amount
FROM payment_tb
WHERE unpaid_amount > (SELECT AVG(unpaid_amount) FROM payment_tb)
ORDER BY unpaid_amount DESC""",
        kind='subquery',
        tags=['subquery', 'aggregate', 'compare_avg'],
        source_tables=['payment_tb'],
        answer_format='rows',
        columns=['contract_name', 'unpaid_amount'],
        expected=[
            ['应急指挥中心改造', 1200000],
            ['智慧停车系统开发', 600000],
            ['智慧物业管理系统', 450000],
        ],
    ),
    _item(
        id='sql-ho-08',
        question='合同台账主表中，已付金额高于同合同类型平均已付金额的合同编号有哪些？',
        sql="""SELECT m.contract_no
FROM contract_main_tb AS m
WHERE m.paid_amount > (
  SELECT AVG(c.paid_amount)
  FROM contract_main_tb AS c
  WHERE c.contract_type = m.contract_type
)
ORDER BY m.contract_no ASC""",
        kind='subquery',
        tags=['subquery', 'correlated', 'compare_avg'],
        source_tables=['contract_main_tb'],
        answer_format='rows',
        columns=['contract_no'],
        expected=[['HT-2026-001'], ['HT-2026-002']],
    ),
    _item(
        id='sql-ho-09',
        question='合同台账主表中，哪些经办部门的合同金额合计超过300万元？',
        sql="""SELECT dept, SUM(contract_amount) AS total_amount
FROM contract_main_tb
GROUP BY dept
HAVING SUM(contract_amount) > 3000000
ORDER BY total_amount DESC""",
        kind='having',
        tags=['having', 'aggregate'],
        source_tables=['contract_main_tb'],
        answer_format='rows',
        columns=['dept', 'total_amount'],
        expected=[['工程部', 3430000]],
    ),
    _item(
        id='sql-ho-10',
        question='收款合同台账中，同一合同名称出现3次及以上的合同名称及合同数量分别是多少？',
        sql="""SELECT contract_name, COUNT(*) AS cnt
FROM contract_tb
GROUP BY contract_name
HAVING COUNT(*) >= 3
ORDER BY cnt DESC, MIN(contract_no) ASC""",
        kind='having',
        tags=['having', 'aggregate', 'count'],
        source_tables=['contract_tb'],
        answer_format='rows',
        columns=['contract_name', 'cnt'],
        expected=[
            ['宁河软件购销合同', 5],
            ['武清呼叫中心服务服务合同', 3],
            ['静海设备采购合同', 3],
            ['静海软件购销合同', 3],
            ['东疆短期借款合同', 3],
        ],
    ),
    _item(
        id='sql-ho-11',
        question='合同台账主表中，2026年3月1日及以后签订且已付金额占合同金额比例低于50%的合同编号及已付比例（%）有哪些？',
        sql="""SELECT contract_no, ROUND(paid_amount / contract_amount * 100, 2) AS paid_ratio
FROM contract_main_tb
WHERE sign_date >= '2026-03-01'
  AND paid_amount / contract_amount < 0.5
ORDER BY contract_no ASC""",
        kind='date_field_calc',
        tags=['date_filter', 'field_calc', 'ratio'],
        source_tables=['contract_main_tb'],
        answer_format='rows',
        columns=['contract_no', 'paid_ratio'],
        expected=[
            ['HT-2026-005', 44.44],
            ['HT-2026-007', 25.0],
            ['HT-2026-008', 0.0],
        ],
    ),
    _item(
        id='sql-ho-12',
        question='合同验收阶段子表中，2026年7月1日及以后验收的合同，其相对方乙方分别是谁？',
        sql="""SELECT a.contract_no, p.party_name, a.acceptance_date
FROM contract_acceptance_tb AS a JOIN contract_party_tb AS p ON a.contract_no = p.contract_no
WHERE a.acceptance_date >= '2026-07-01' AND p.party_role = '乙方'
ORDER BY a.contract_no ASC""",
        kind='date_field_calc',
        tags=['date_filter', 'join'],
        source_tables=['contract_acceptance_tb', 'contract_party_tb'],
        answer_format='rows',
        columns=['contract_no', 'party_name', 'acceptance_date'],
        expected=[
            ['HT-2026-002', '诚信工程监理有限公司', '2026-07-05'],
            ['HT-2026-004', '滨海建工有限公司', '2026-08-20'],
            ['HT-2026-005', '恒通机电安装有限公司', '2026-09-10'],
        ],
    ),
    _item(
        id='sql-ho-13',
        question='合同付款阶段子表中，按支付月份（YYYY-MM）统计各月付款金额合计及环比增幅（%），结果是什么？',
        sql="""SELECT m.pay_month, m.total_paid,
       ROUND((m.total_paid - p.total_paid) / p.total_paid * 100, 2) AS mom_pct
FROM (
  SELECT LEFT(pay_date, 7) AS pay_month, SUM(pay_amount) AS total_paid
  FROM contract_pay_stage_tb
  GROUP BY LEFT(pay_date, 7)
) AS m
LEFT JOIN (
  SELECT LEFT(pay_date, 7) AS pay_month, SUM(pay_amount) AS total_paid
  FROM contract_pay_stage_tb
  GROUP BY LEFT(pay_date, 7)
) AS p ON p.pay_month = (
  SELECT MAX(x.pay_month)
  FROM (
    SELECT LEFT(pay_date, 7) AS pay_month
    FROM contract_pay_stage_tb
    GROUP BY LEFT(pay_date, 7)
  ) AS x
  WHERE x.pay_month < m.pay_month
)
ORDER BY m.pay_month ASC""",
        kind='yoy_mom',
        tags=['mom', 'monthly_agg', 'subquery', 'field_calc'],
        source_tables=['contract_pay_stage_tb'],
        answer_format='rows',
        columns=['pay_month', 'total_paid', 'mom_pct'],
        expected=[
            ['2026-02', 300000, None],
            ['2026-03', 750000, 150.0],
            ['2026-04', 700000, -6.67],
            ['2026-05', 850000, 21.43],
            ['2026-06', 260000, -69.41],
            ['2026-07', 90000, -65.38],
        ],
    ),
    _item(
        id='sql-ho-14',
        question='合同变更阶段子表中，按每份合同最新一次变更后的金额汇总，各项目的变更后合同金额合计分别是多少？',
        sql="""SELECT m.project_name, SUM(t.new_amount) AS total_new_amount
FROM (
  SELECT contract_no, new_amount,
         ROW_NUMBER() OVER (PARTITION BY contract_no ORDER BY change_date DESC, change_no DESC) AS rn
  FROM contract_change_tb
) AS t
JOIN contract_main_tb AS m ON t.contract_no = m.contract_no
WHERE t.rn = 1
GROUP BY m.project_name
ORDER BY total_new_amount DESC""",
        kind='window_topn',
        tags=['window', 'latest_per_group', 'join', 'aggregate'],
        source_tables=['contract_change_tb', 'contract_main_tb'],
        answer_format='rows',
        columns=['project_name', 'total_new_amount'],
        expected=[
            ['滨海应急指挥平台', 2520000],
            ['临港智慧停车项目', 710000],
            ['天晟大楼租赁', 260000],
            ['国资大厦弱电改造项目', 130000],
        ],
    ),
]


# ---------------------------------------------------------------------------
# 只读 / 护栏校验
# ---------------------------------------------------------------------------
_WRITE_NODE_NAMES = (
    'Insert', 'Update', 'Delete', 'Drop', 'Create', 'Alter', 'Merge',
    'Command', 'TruncateTable', 'Grant', 'Revoke', 'LoadData', 'Copy', 'Into',
)


def _parse_readonly_ast(sql: str):
    """sqlglot 解析为单条只读查询 AST；失败一律抛 ValueError（fail-closed）"""
    import sqlglot
    from sqlglot import exp

    if not (sql or '').strip():
        raise ValueError('SQL 为空')
    try:
        statements = [s for s in sqlglot.parse(sql, read='mysql') if s is not None]
    except Exception as e:
        raise ValueError(f'SQL 解析失败: {e}') from e
    if len(statements) != 1:
        raise ValueError('仅允许单条 SQL 语句')
    ast = statements[0]
    if not isinstance(ast, exp.Query):
        raise ValueError(f'非只读查询: {type(ast).__name__}')
    write_types = tuple(
        t for t in (getattr(exp, n, None) for n in _WRITE_NODE_NAMES) if isinstance(t, type)
    )
    for node in ast.walk():
        if isinstance(node, write_types):
            raise ValueError(f'非只读节点: {type(node).__name__}')
    return ast


def referenced_tables(sql: str) -> list[str]:
    """抽取 SQL 引用的真实表名（跳过 CTE 名称，去重保序）"""
    from sqlglot import exp

    ast = _parse_readonly_ast(sql)
    cte_names = {(c.alias_or_name or '').lower() for c in ast.find_all(exp.CTE)}
    out: list[str] = []
    for tbl in ast.find_all(exp.Table):
        name = (tbl.name or '').lower()
        if not name or name in cte_names or name in out:
            continue
        out.append(name)
    return out


def check_sql_guard(sql: str) -> tuple[bool, str, str]:
    """返回 (ok, detail, guard)。先用 sqlglot 保证单条只读；再尝试现有 graph 白名单，
    graph 导入/接口异常时降级为 sqlglot 解析结果（不因导入副作用误杀）。"""
    try:
        _parse_readonly_ast(sql)
    except Exception as e:
        return False, str(e), 'sqlglot'
    try:
        import graph
        blocker = graph.find_block_keyword(sql) if hasattr(graph, 'find_block_keyword') else ''
        if blocker:
            return False, f'包含危险关键字: {blocker}', 'graph'
        wl = graph.check_sql_whitelist(sql)
        if wl != 'ok':
            return False, f'白名单未通过: {wl}', 'graph'
        return True, 'ok', 'graph+sqlglot'
    except Exception as e:  # graph 导入副作用或正被修改时降级
        return True, f'graph 护栏不可用（{type(e).__name__}），已降级为 sqlglot 只读解析', 'sqlglot'


# ---------------------------------------------------------------------------
# expected 比对（供离线/DB 复验复用）
# ---------------------------------------------------------------------------
def _cell_equal(actual, expected, tol: float = 0.01) -> bool:
    if expected is None:
        return actual is None
    if actual is None:
        return False
    if isinstance(expected, str):
        return str(actual).strip() == expected.strip()
    try:
        fa, fb = float(actual), float(expected)
    except (TypeError, ValueError):
        return str(actual).strip() == str(expected).strip()
    return abs(fa - fb) <= max(tol, abs(fb) * 1e-9)


def matches_expected(item: dict, actual_rows, tol: float = 0.01) -> tuple[bool, str]:
    """把 SQL 实际结果行与 item['expected'] 比对，返回 (ok, detail)"""
    rows = [list(r) for r in (actual_rows or [])]
    if item.get('answer_format') == 'scalar':
        if len(rows) != 1 or len(rows[0]) != 1:
            return False, f'期望单行单列，实际 {len(rows)} 行'
        if _cell_equal(rows[0][0], item['expected'], tol):
            return True, 'ok'
        return False, f'期望 {item["expected"]!r}，实际 {rows[0][0]!r}'
    exp_rows = item.get('expected') or []
    if len(rows) != len(exp_rows):
        return False, f'期望 {len(exp_rows)} 行，实际 {len(rows)} 行'
    for i, (ar, er) in enumerate(zip(rows, exp_rows), 1):
        if len(ar) != len(er):
            return False, f'第{i}行列数不一致：期望 {len(er)}，实际 {len(ar)}'
        for j, (av, ev) in enumerate(zip(ar, er), 1):
            if not _cell_equal(av, ev, tol):
                return False, f'第{i}行第{j}列期望 {ev!r}，实际 {av!r}'
    return True, 'ok'


def _avoid_questions(avoid_modules: tuple = ()) -> set:
    qs: set = set()
    try:
        from eval_bench import split_items
        qs |= {it['question'] for it in split_items()}
    except Exception:
        pass
    for name in avoid_modules:
        try:
            mod = __import__(name, fromlist=['HOLDOUT_ITEMS'])
            qs |= {it['question'] for it in getattr(mod, 'HOLDOUT_ITEMS', [])}
        except Exception:
            pass
    return qs


def check_holdout_sql(expected_n: int = len(HOLDOUT_ITEMS),
                      avoid_modules: tuple = ('bench_v2_holdout', 'bench_v2_holdout_v2')) -> int:
    """结构与护栏校验（不跑模型、不连 DB；可被 bench_v2.py --holdout-sql-check 调用）"""
    from collections import Counter

    items = HOLDOUT_ITEMS
    avoid_qs = _avoid_questions(avoid_modules)
    passed = failed = 0

    def check(cond: bool, name: str, detail: str = ''):
        nonlocal passed, failed
        if cond:
            passed += 1
            print(f'[PASS] {name}')
        else:
            failed += 1
            print(f'[FAIL] {name}' + (f' :: {detail}' if detail else ''))

    print(f'{HOLDOUT_VERSION} 复杂 SQL 留出集结构校验：{len(items)} 题')
    check(len(items) == expected_n, f'题目数 = {expected_n}', f'实际 {len(items)}')
    check(len(items) >= 10, '题目数 ≥ 10')
    ids = [it.get('id') for it in items]
    questions = [it.get('question') for it in items]
    sqls = [it.get('sql') for it in items]
    check(len(set(ids)) == len(items), 'ID 唯一')
    check(len(set(questions)) == len(items), '问题去重（无重复问题）')
    check(len(set(sqls)) == len(items), 'SQL 去重（无重复 SQL）')
    reused = [it['id'] for it in items if it.get('question') in avoid_qs]
    check(not reused, '问题不复用 v1 题库/已有留出集', f'复用: {reused}')

    kind_stats = Counter(it.get('kind') for it in items)
    bad_kinds = [it.get('id') for it in items if it.get('kind') not in KIND_LABELS]
    check(not bad_kinds, 'kind 均在覆盖类型内', f'未知: {bad_kinds}')
    for kind, label in KIND_LABELS.items():
        check(kind_stats.get(kind, 0) >= 2, f'覆盖类型「{label}」题数 ≥ 2',
              f'实际 {kind_stats.get(kind, 0)}')
    all_tags = {t for it in items for t in (it.get('tags') or [])}
    missing_tags = sorted(_REQUIRED_TAGS - all_tags)
    check(not missing_tags, '关键标签覆盖齐全（JOIN/窗口/TopN/同比/环比/子查询/HAVING/日期/字段计算）',
          f'缺少: {missing_tags}')

    for it in items:
        iid = it.get('id', '?')
        exp = it.get('expected')
        has_exp = exp is not None and (not isinstance(exp, (list, dict, str)) or bool(exp))
        check(has_exp, f'{iid} expected 非空')
        check(bool(it.get('expected_basis')) and bool(it.get('verification_note')),
              f'{iid} expected 有明确计算/验证依据')
        if it.get('answer_format') == 'rows':
            cols = it.get('columns') or []
            shape_ok = (
                isinstance(exp, list) and bool(exp)
                and all(isinstance(r, list) and len(r) == len(cols) for r in exp)
            )
            check(shape_ok, f'{iid} expected 行结构与 columns 一致')
        elif it.get('answer_format') == 'scalar':
            check(exp is not None and not isinstance(exp, (list, dict)),
                  f'{iid} scalar expected 为单值')
        else:
            check(False, f'{iid} answer_format 合法', f'实际 {it.get("answer_format")!r}')
        check(it.get('verification_status') in ('db_verified', 'csv_verified', 'sql_syntax_only'),
              f'{iid} verification_status 合法', f'实际 {it.get("verification_status")!r}')
        check(bool(it.get('source_tables')), f'{iid} source_tables 非空')
        try:
            actual_tables = referenced_tables(it['sql'])
            tables_ok = set(actual_tables) == set(it.get('source_tables') or [])
            detail = f'实际 {actual_tables} vs 声明 {it.get("source_tables")}'
        except Exception as e:
            tables_ok, detail = False, str(e)
        check(tables_ok, f'{iid} SQL 引用表与 source_tables 一致', detail)
        ok, detail, guard = check_sql_guard(it['sql'])
        check(ok, f'{iid} SQL 通过护栏与只读校验', f'{guard}: {detail}')
        check(bool(it.get('question')) and bool(it.get('sql')), f'{iid} question/sql 非空')

    status_stats = Counter(it.get('verification_status') for it in items)
    print('\n覆盖类型统计：')
    for kind, label in KIND_LABELS.items():
        print(f'  {label:<16} {kind_stats.get(kind, 0)} 题')
    print('验证状态统计：' + '，'.join(f'{k}={v}' for k, v in sorted(status_stats.items())))
    if status_stats.get('sql_syntax_only'):
        print('注意：存在 verification_status=sql_syntax_only 题目，表示尚未完成 live DB/CSV 核对，不伪造通过率')
    print('\n' + '=' * 56)
    print(f'复杂 SQL 留出集结构校验：PASS {passed}  FAIL {failed}')
    return 0 if failed == 0 else 1


def verify_live_db(timeout: int = 5, items=None) -> list[dict]:
    """用本地 MySQL 只读 SELECT 逐题复验 expected；连接失败会抛异常由调用方处理"""
    import pymysql
    import settings

    items = items or HOLDOUT_ITEMS
    conn = pymysql.connect(connect_timeout=timeout, **settings.DB)
    results = []
    try:
        cur = conn.cursor()
        try:
            cur.execute('SET SESSION max_execution_time=5000')
        except Exception:
            pass
        for it in items:
            ok_guard, detail, _ = check_sql_guard(it['sql'])
            if not ok_guard:
                results.append({'id': it['id'], 'ok': False, 'detail': f'guard: {detail}'})
                continue
            try:
                cur.execute(it['sql'])
                rows = cur.fetchall()
            except Exception as e:
                results.append({'id': it['id'], 'ok': False, 'detail': f'执行失败: {str(e)[:120]}'})
                continue
            ok, why = matches_expected(it, rows)
            results.append({'id': it['id'], 'ok': ok, 'detail': why, 'row_count': len(rows)})
        cur.close()
    finally:
        conn.close()
    return results


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--check', action='store_true', help='结构/护栏/覆盖校验（不连 DB、不跑模型）')
    ap.add_argument('--verify-db', action='store_true', help='用本地 MySQL 只读 SELECT 复验 expected')
    ap.add_argument('--list', action='store_true', help='列出题目/类型/验证状态')
    args = ap.parse_args(argv)
    if args.list:
        print(f'{HOLDOUT_VERSION}：{len(HOLDOUT_ITEMS)} 题')
        for it in HOLDOUT_ITEMS:
            print(f'{it["id"]:<11} {it["kind"]:<15} {it["verification_status"]:<12} '
                  f'{it["question"][:34]}')
        return 0
    if args.verify_db:
        try:
            results = verify_live_db()
        except Exception as e:
            print(f'本地 MySQL 不可用，未执行 live DB 验证（不伪造通过率）：{type(e).__name__}: {str(e)[:120]}')
            print('expected 仍以 synthetic/*.csv 纯 Python 计算为准；可稍后重跑 --verify-db。')
            return 1
        ok_n = 0
        for r in results:
            flag = 'PASS' if r['ok'] else 'FAIL'
            ok_n += int(r['ok'])
            print(f'[{flag}] {r["id"]} rows={r.get("row_count", "-")} {"" if r["ok"] else r["detail"]}')
        print('\n' + '=' * 56)
        print(f'live DB 只读复验：PASS {ok_n}/{len(results)}')
        return 0 if ok_n == len(results) else 1
    return check_holdout_sql()


if __name__ == '__main__':
    sys.exit(main())
