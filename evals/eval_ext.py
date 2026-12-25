# -*- coding: utf-8 -*-
# 扩展知识域抽查评估（P2）：验证脱敏外部素材入库后，RAG 混合检索能答对新口径问题
# 用法：python eval_ext.py（需先 python build_index.py 重建索引）

import os as _os, sys as _sys
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _ROOT not in _sys.path:
    _sys.path.insert(0, _ROOT)

import sys
sys.stdout.reconfigure(encoding='utf-8')
from graph import rag_answer, VECTOR_OK

CASES = [
    # (问题, 期望答案里必须出现的锚点之一)
    ('部级干部住宿标准是多少？', ['600', '1100']),
    ('去西藏出差伙食补助是多少？', ['120']),
    ('经营性支出超过50万元需要谁审批？', ['董事长']),
    ('对公预付走什么单据？', ['资金拨付', '预付']),
    ('合同台账有哪些子表？', ['变更', '验收']),
    ('项目健康度报告看哪些指标？', ['进度', '成本', '质量']),
    ('项目立项分哪几类？', ['收入', '支出']),
    ('项目风险管理包括哪些环节？', ['登记', '应对']),
]

print('VECTOR_OK =', VECTOR_OK)
ok = 0
for q, anchors in CASES:
    r = rag_answer({'question': q})
    ans = r['answer']
    hit = any(a in ans for a in anchors)
    ok += int(hit)
    print(f"[{'Y' if hit else 'N'}] {r['source']} | {q} -> {ans[:90]!r} ... 锚点={anchors}")
print(f'扩展知识域抽查: {ok}/{len(CASES)}')
sys.exit(0 if ok == len(CASES) else 1)   # 未全过 → 退出码 1，供 eval_harness 判 PASS/FAIL