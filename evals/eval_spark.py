# -*- coding: utf-8 -*-
# Spark SQL 离线分析结果 + Agent 集成验证（不启动 Spark，只校验结果表与 Agent 读取）
# 前置：python spark_analytics.py 已跑过

import os as _os, sys as _sys
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _ROOT not in _sys.path:
    _sys.path.insert(0, _ROOT)

import sys

sys.stdout.reconfigure(encoding='utf-8')

import contract_agent as ca

CASES = []


def add(name, cond, detail=''):
    CASES.append((name, bool(cond), detail))


def main():
    metrics = ca._q('SELECT * FROM spark_contract_metrics ORDER BY contract_no')
    projects = ca._q('SELECT * FROM spark_project_summary ORDER BY project_name')
    by_no = {r['contract_no']: r for r in metrics}
    by_proj = {r['project_name']: r for r in projects}

    add('结果表行数', len(metrics) == 8 and len(projects) == 5,
        f'contract_metrics={len(metrics)} project_summary={len(projects)}')
    if 'HT-2026-007' in by_no:
        r = by_no['HT-2026-007']
        add('HT-2026-007 未验收已付标记', r['flag_acceptance_missing'] == 1 and float(r['pay_stage_sum']) == 90000,
            f"flag={r['flag_acceptance_missing']} pay_stage_sum={r['pay_stage_sum']}")
    else:
        add('HT-2026-007 未验收已付标记', False, '缺少 HT-2026-007')
    if 'HT-2026-003' in by_no:
        r = by_no['HT-2026-003']
        add('HT-2026-003 付款超限标记',
            r['flag_payment_over_limit'] == 1 and r['payment_over_limit_count'] == 2
            and float(r['payment_max_single']) == 650000,
            f"count={r['payment_over_limit_count']} max={r['payment_max_single']}")
    else:
        add('HT-2026-003 付款超限标记', False, '缺少 HT-2026-003')
    if 'HT-2026-001' in by_no:
        r = by_no['HT-2026-001']
        add('HT-2026-001 变更占比标记',
            r['flag_change_frequent'] == 1 and r['flag_change_ratio_high'] == 1
            and abs(float(r['change_ratio']) - 0.1) < 0.001,
            f"change_count={r['change_count']} change_ratio={r['change_ratio']}")
    else:
        add('HT-2026-001 变更占比标记', False, '缺少 HT-2026-001')
    p = by_proj.get('滨海应急指挥平台', {})
    add('项目汇总·滨海', p.get('contract_count') == 2 and float(p.get('contract_sum') or 0) == 2300000
        and float(p.get('paid_sum') or 0) == 950000,
        f"count={p.get('contract_count')} sum={p.get('contract_sum')} paid={p.get('paid_sum')}")

    # Agent 是否真正读到了 Spark 离线结果
    r = ca.run_review('审查 HT-2026-007 合同')
    tools = [t['tool'] for t in r['trace']]
    rep = r['report']
    add('Agent 读取 Spark 离线层',
        'spark_offline_metrics' in tools
        and (rep.get('spark') or {}).get('contract_metrics_hits') == 1
        and 'Spark SQL 离线预计算' in r['answer'],
        f"trace含spark_offline_metrics={'spark_offline_metrics' in tools} hits={(rep.get('spark') or {}).get('contract_metrics_hits')}")

    passed = sum(1 for _, ok, _ in CASES if ok)
    for name, ok, detail in CASES:
        print(f'[{"PASS" if ok else "FAIL"}] {name} :: {detail}')
    print('-' * 60)
    print(f'Spark SQL 离线分析验证: {passed}/{len(CASES)}')
    return 0 if passed == len(CASES) else 1


if __name__ == '__main__':
    sys.exit(main())
