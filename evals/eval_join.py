# -*- coding: utf-8 -*-
# 多表 JOIN NL2SQL 评估（合同台账主子表）：验证多表 schema + JOIN 规则生效
# 用法：python eval_join.py（需 load_data.py 已灌入 contract_main_tb 等 6 张表）

import os as _os, sys as _sys
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _ROOT not in _sys.path:
    _sys.path.insert(0, _ROOT)

import sys, uuid
sys.stdout.reconfigure(encoding='utf-8')
from graph import build_graph

CASES = [
    # (问题, 期望锚点之一, 说明)
    ('滨海应急指挥平台项目的合同一共变更了几次？', ['3'], '主表 SUM(change_count)=2+1'),
    ('HT-2026-001 合同在付款阶段一共付了多少钱？', ['800000'], '付款阶段子表 3 笔合计=800000'),
    ('滨海应急指挥平台项目已验收的合同有几份？', ['2'], '验收子表 JOIN 主表 → 2 份'),
    ('临港智慧停车项目变更后合同金额最高是多少？', ['710000'], '变更子表 JOIN 主表 MAX(new_amount)=710000'),
    ('天晟大楼租赁合同收款阶段累计收款是多少？', ['120000'], '收款阶段子表 60000+60000'),
]


def run():
    app = build_graph()
    run_id = uuid.uuid4().hex[:6]
    ok = 0
    for i, (q, anchors, note) in enumerate(CASES, 1):
        out = app.invoke({'question': q}, {'configurable': {'thread_id': f'join{i}-{run_id}'}})
        ans = str(out['answer'])
        hit = any(a in ans for a in anchors)
        ok += int(hit)
        print(f"[{'Y' if hit else 'N'}] {q} -> 意图={out['intent']} 来源={out['source']} | {ans[:120]!r} (锚点{anchors}, {note})")
        print(f"    SQL: {str(out.get('sql',''))[:200]}")
    print(f'多表 JOIN 评估: {ok}/{len(CASES)}')
    return ok == len(CASES)   # 未全过 → 退出码 1，供 eval_harness 判 PASS/FAIL


if __name__ == '__main__':
    sys.exit(0 if run() else 1)
