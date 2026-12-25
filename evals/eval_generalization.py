# -*- coding: utf-8 -*-
"""CHATBI 泛化评测 · 同库新问法 20 题（T2-B1，单独口径，不混入 200 主口径/118 回归集）

口径：
  - 20 道题均不在 graph.sql_examples、eval_bench 200 题、eval_set 118 题中（题面文本零重复）；
  - 锚点全部用只读 SQL 打真实 MySQL 校准（ref_sql 即校准 SQL），禁止用模型答案当锚点；
  - 默认配置（few-shot 开启）跑 1 轮，判分沿用 200 题开卷口径（意图 + 来源 + 锚点 + forbid）；
  - 报告单独归档：reports/archive/YYYY-MM-DD/eval_generalization_paraphrase.txt。

用法：
  python eval_generalization.py --list      # 只打印题目与校准 SQL
  python eval_generalization.py --verify    # 校验题面不重复 + ref_sql 可执行 + 锚点命中
  python eval_generalization.py             # 跑模型并写单独报告
"""
from __future__ import annotations


import os as _os, sys as _sys
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _ROOT not in _sys.path:
    _sys.path.insert(0, _ROOT)

import argparse
import os
import sys
import time
import uuid

sys.stdout.reconfigure(encoding='utf-8')

import eval_bench
from eval_bench import judge_open

LAYER = '泛化新问法'


def _item(i, q, anchor, ref_sql):
    return {
        'id': f'gen-{i:02d}',
        'layer': LAYER,
        'question': q,
        'expect_intent': 'sql',
        'expect_source': 'SQL查询',
        'anchors': [anchor],
        'anchor_mode': 'all',
        'forbid': [],
        'expect_tables': [],
        'ref_sql': ref_sql,
        'verified_by': 'db:ref_sql',
        'difficulty': 'medium',
    }


def build_items() -> list[dict]:
    raw = [
        ('付款台账里采购部经办的合同有几份？',
         '1', "SELECT COUNT(*) FROM payment_tb WHERE dept='采购部'"),
        ('付款台账里技术研发部的合同有几份？',
         '2', "SELECT COUNT(*) FROM payment_tb WHERE dept='技术研发部'"),
        ('付款台账里运营部经办的合同金额是多少？',
         '360000', "SELECT SUM(contract_amount) FROM payment_tb WHERE dept='运营部'"),
        ('付款台账里未付款金额超过20万元的合同有几份？',
         '5', 'SELECT COUNT(*) FROM payment_tb WHERE unpaid_amount > 200000'),
        ('2026年8月交易性金融资产的本年累计数是多少？',
         '258176.81', "SELECT ytd_amount FROM fin_report_tb WHERE item='交易性金融资产' AND report_month='202608'"),
        ('合同台账主表里李工经办的合同金额是多少？',
         '300000', "SELECT contract_amount FROM contract_main_tb WHERE handler='李工'"),
        ('合同台账里设计部负责的合同有几份？',
         '1', "SELECT COUNT(*) FROM contract_main_tb WHERE dept='设计部'"),
        ('合同台账里服务类合同共有几份？',
         '3', "SELECT COUNT(*) FROM contract_main_tb WHERE contract_type='服务'"),
        ('滨海应急指挥平台项目下有几份合同？',
         '2', "SELECT COUNT(*) FROM contract_main_tb WHERE project_name='滨海应急指挥平台'"),
        ('HT-2026-007 合同的经办人是谁？',
         '孙工', "SELECT handler FROM contract_main_tb WHERE contract_no='HT-2026-007'"),
        ('HT-2026-005 合同的验收日期是哪一天？',
         '2026-09-10', "SELECT acceptance_date FROM contract_acceptance_tb WHERE contract_no='HT-2026-005'"),
        ('合同台账里验收人是赵工的合同编号是什么？',
         'HT-2026-005', "SELECT contract_no FROM contract_acceptance_tb WHERE acceptor='赵工'"),
        ('付款阶段在2026年6月之后支付的款项合计是多少？',
         '290000', "SELECT SUM(pay_amount) FROM contract_pay_stage_tb WHERE pay_date > '2026-06-01'"),
        ('合同台账里所有变更单的变更金额合计是多少？',
         '280000', 'SELECT SUM(change_amount) FROM contract_change_tb'),
        ('合同台账里变更次数为0的合同有几份？',
         '3', 'SELECT COUNT(*) FROM contract_main_tb WHERE change_count=0'),
        ('变更阶段子表中设计变更对应的变更金额是多少？',
         '50000', "SELECT SUM(change_amount) FROM contract_change_tb WHERE reason='设计变更'"),
        ('付款台账中合同金额超过100万元的合同有几份？',
         '2', 'SELECT COUNT(*) FROM payment_tb WHERE contract_amount > 1000000'),
        ('合同台账主表里已付金额的平均值是多少？',
         '368750', 'SELECT AVG(paid_amount) FROM contract_main_tb'),
        ('合同台账里租赁类合同的合同金额合计是多少？',
         '240000', "SELECT SUM(contract_amount) FROM contract_main_tb WHERE contract_type='租赁'"),
        ('HT-2026-003 合同的乙方单位是哪家公司？',
         '智泊设备科技有限公司',
         "SELECT party_name FROM contract_party_tb WHERE contract_no='HT-2026-003' AND party_role='乙方'"),
    ]
    return [_item(i, q, a, s) for i, (q, a, s) in enumerate(raw, 1)]


def _existing_questions() -> set[str]:
    import eval_set
    import graph
    qs = {it['question'] for it in eval_bench.build_items()}
    qs |= {e['q'] for e in graph.sql_examples}
    for row in eval_set.QAS_ALL:
        qs.add(row[0])
    return qs


def verify_items(items: list[dict]) -> list[str]:
    """校验：题面零重复、ref_sql 通过白名单、ref_sql 可执行且结果命中锚点"""
    import pymysql
    import settings
    from graph import check_sql_whitelist

    errors = []
    existing = _existing_questions()
    seen_q = set()
    conn = pymysql.connect(host=settings.DB.get('host'), port=int(settings.DB.get('port', 3306)),
                           user=settings.DB.get('user'), password=settings.DB.get('password', ''),
                           database=settings.DB.get('database'), charset='utf8mb4')
    cur = conn.cursor()
    for it in items:
        q = it['question']
        if q in existing:
            errors.append(f'{it["id"]} 题面与现有题重复: {q}')
        if q in seen_q:
            errors.append(f'{it["id"]} 题面在本集内重复: {q}')
        seen_q.add(q)
        sql = it['ref_sql']
        if check_sql_whitelist(sql) != 'ok':
            errors.append(f'{it["id"]} ref_sql 白名单不通过: {sql}')
        cur.execute(sql)
        rows = cur.fetchall()
        answer = ' '.join(str(v) for row in rows for v in row)
        if not rows or not eval_bench.anchors_hit(answer, it['anchors']):
            errors.append(f'{it["id"]} 锚点未命中: anchor={it["anchors"]} rows={rows}')
    conn.close()
    return errors


def run(out_path=None):
    from graph import build_graph, few_shot_enabled
    from eval_set import _invoke_with_timeout

    items = build_items()
    errors = verify_items(items)
    if errors:
        print('校验失败：')
        for e in errors:
            print(' -', e)
        return 1
    app = build_graph()
    run_id = uuid.uuid4().hex[:6]
    few = 'ON' if few_shot_enabled() else 'OFF'
    lines = [
        f'=== CHATBI 泛化评测 · 同库新问法（{len(items)} 题，单独口径） {time.strftime("%Y-%m-%d %H:%M:%S")} ===\n',
        f'口径: 同库（finance_chatbi）新问法；few-shot={few}；判分=200 题开卷口径（意图+来源+锚点）；'
        '锚点由只读 SQL 校准；不混入 200 主口径与 118 回归集',
    ]
    ok_all = 0
    fails = []
    for i, it in enumerate(items, 1):
        out = _invoke_with_timeout(app, it['question'], f'gen{i}-{run_id}')
        ok, why = judge_open(it, out)
        ok_all += int(ok)
        if not ok:
            fails.append(it['id'])
        flag = 'OK ' if ok else 'XX '
        print(f'[{i:>2}/{len(items)}] {flag} {it["id"]} {it["question"][:32]} -> {why}', flush=True)
        lines.append(f'\n{flag}[{it["id"]}] {it["question"]}')
        lines.append(f'       期望: intent={it["expect_intent"]} source={it["expect_source"]} anchors={it["anchors"]}')
        lines.append(f'       实得: intent={out.get("intent")} source={out.get("source")}')
        lines.append(f'       判定: {why}')
        lines.append(f'       ref_sql: {it["ref_sql"]}')
        lines.append(f'       A: {str(out.get("answer", ""))[:240]}')
    total = len(items)
    summary = f'总通过: {ok_all}/{total} = {ok_all / total * 100:.1f}%'
    fail_line = '失败题: ' + ('、'.join(fails) if fails else '无')
    print('\n' + '=' * 50)
    print(summary)
    print(fail_line)
    lines.append('\n' + '=' * 50)
    lines.append(summary)
    lines.append(fail_line)
    out_path = out_path or os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        'reports', 'archive', time.strftime('%Y-%m-%d'), 'eval_generalization_paraphrase.txt')
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines) + '\n')
    print('报告:', out_path)
    return 0 if ok_all == total else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--list', action='store_true', help='只打印题目与校准 SQL')
    ap.add_argument('--verify', action='store_true', help='校验题面不重复与锚点 SQL')
    ap.add_argument('--report', default=None)
    args = ap.parse_args()
    items = build_items()
    if args.list:
        for it in items:
            print(it['id'], '|', it['question'], '| anchor=', it['anchors'], '|', it['ref_sql'])
        return 0
    if args.verify:
        errors = verify_items(items)
        if errors:
            print('校验失败：')
            for e in errors:
                print(' -', e)
            return 1
        print(f'校验通过：{len(items)} 题，题面零重复，ref_sql 全部可执行且锚点命中')
        return 0
    return run(args.report)


if __name__ == '__main__':
    sys.exit(main())
