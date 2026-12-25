# -*- coding: utf-8 -*-
# PDF 扩展语料抽查评估：验证项目云手册 81 段摘要在混合检索 + 领域加权下可被正确召回作答
# 用法：python eval_pdf.py（需先 python build_index.py 重建索引）

import os as _os, sys as _sys
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _ROOT not in _sys.path:
    _sys.path.insert(0, _ROOT)

import sys
sys.stdout.reconfigure(encoding='utf-8')
from graph import rag_answer, VECTOR_OK

CASES = [
    ('智能项目周报能自动做什么？', ['概述', '报告']),
    ('项目收尾时服务类项目怎么验收？', ['合同', '验收']),
    ('全面预算和项目预算有什么区别？', ['整体运营', '特定项目']),
    ('项目风险监控是怎么识别风险的？', ['风险指标', '风险方案']),
    ('项目资源管理提供哪些资源？', ['人工资源', '部门资源']),
    ('项目工时填报有什么校验？', ['计划时长', '工时']),
]

print('VECTOR_OK =', VECTOR_OK)
ok = 0
for q, anchors in CASES:
    r = rag_answer({'question': q})
    ans = r['answer']
    hit = any(a in ans for a in anchors)
    ok += int(hit)
    print(f"[{'Y' if hit else 'N'}] {r['source']} | {q} -> {ans[:110]!r} ... 锚点={anchors}")
print(f'PDF 语料抽查: {ok}/{len(CASES)}')
sys.exit(0 if ok == len(CASES) else 1)   # 未全过 → 退出码 1，供 eval_harness 判 PASS/FAIL
