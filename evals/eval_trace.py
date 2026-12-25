# -*- coding: utf-8 -*-
"""eval_trace.py — 「可追溯」评估层（10 条）

与 eval_set.py 的区别：
  eval_set 问的是「答案对不对」；
  eval_trace 问的是「答案能不能被追溯」——口径 / 来源表 / 数据截止 / SQL 有没有给出来。

通过标准（每条都要满足）：
  1) data_as_of 非空（数据截止时间）
  2) 数据类问题：definition 非空 且 source_table 非空（SQL 路还要有 sql）
  3) 制度类问题：走 RAG 且答案有来源
"""

import os as _os, sys as _sys
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _ROOT not in _sys.path:
    _sys.path.insert(0, _ROOT)

import os
import sys
import uuid

sys.stdout.reconfigure(encoding='utf-8')

from graph import build_graph
import metrics

CASES = [
    # (问题, 期望类型, 是否需要指标口径)
    ('合同台账主表里合同金额合计是多少？',       'sql', True),
    ('合同台账主表里已付金额合计是多少？',       'sql', True),
    ('2026年8月营业总收入本年累计是多少？',       'sql', True),
    ('HT-2026-001 合同变更后金额是多少？',        'sql', True),
    ('经营性支出60万元需要谁审批？',              'rule', True),
    ('印花税率0.1%的收款合同有哪些？',            'sql', True),
    ('滨海应急指挥平台项目累计付了多少款？',      'sql', True),
    ('2026年8月资产总额是多少？',                 'sql', True),
    ('合同税金是怎么计算的？',                    'rag', False),
    ('对甲签证为什么要三方确认？',                'rag', False),
]


def run():
    app = build_graph()
    run_id = uuid.uuid4().hex[:6]
    lines = [f'=== 可追溯评估层（{len(CASES)} 条）===\n']
    ok = 0
    for i, (q, kind, need_metric) in enumerate(CASES, 1):
        out = app.invoke({'question': q}, {'configurable': {'thread_id': f'tr{i}-{run_id}'}})
        ans = str(out.get('answer', ''))
        sql = out.get('sql') or ''
        prov = metrics.trace_for(q, sql)
        checks = {
            'data_as_of': bool(prov['data_as_of']),
            'definition': bool(prov['definition']) if need_metric else True,
            'source_table': bool(prov['source_table']) if need_metric else True,
            'sql': bool(sql) if kind == 'sql' else True,
            'rag_source': ('RAG' in str(out.get('source', ''))) if kind == 'rag' else True,
        }
        passed = all(checks.values())
        ok += int(passed)
        lines.append(f'[{i:>2}/{len(CASES)}] {"PASS" if passed else "FAIL"}  {q}')
        lines.append(f'       意图={out.get("intent")}  来源={out.get("source")}')
        lines.append(f'       口径={prov["definition"][:60] or "-"}')
        lines.append(f'       来源表={prov["source_table"] or "-"}  截止={prov["data_as_of"]}')
        if not passed:
            lines.append(f'       未过项={[k for k, v in checks.items() if not v]}')
        lines.append(f'       A: {ans[:120]}')
    lines.append('\n' + '=' * 46)
    lines.append(f'可追溯通过率 : {ok}/{len(CASES)} = {ok/len(CASES)*100:.1f}%')
    report = '\n'.join(lines)
    print(report)
    reports_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'reports')
    os.makedirs(reports_dir, exist_ok=True)
    with open(os.path.join(reports_dir, 'eval_trace_report.txt'),
              'w', encoding='utf-8') as f:
        f.write(report)
    print(f'  done: trace={ok}/{len(CASES)}')
    if ok < len(CASES):
        sys.exit(1)   # 交给 eval_harness 判 PASS/FAIL，避免「没全过也显示 PASS」


if __name__ == '__main__':
    run()
