# -*- coding: utf-8 -*-
# 审批规则引擎评估集（确定性规则，不调 LLM）：验证槽位解析 / 分档阈值 / 加签董事长 / 非审批问题不误入 rule 路
# 用法：python eval_approval.py（秒出，不依赖 Ollama / MySQL）

import os as _os, sys as _sys
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _ROOT not in _sys.path:
    _sys.path.insert(0, _ROOT)

import sys
sys.stdout.reconfigure(encoding='utf-8')
from approval_rules import parse_approval_question, resolve_approval
from graph import route_after_classify

# (问题, 答案必须包含的关键词, 答案不能出现的关键词)
CASES = [
    ('经营性支出30万元需要谁审批？', ['分管领导', '总经理'], ['董事长']),
    ('经营性支出50万元需要谁审批？', ['总经理'], ['董事长']),
    ('经营性支出超过50万元需要谁审批？', ['董事长'], []),
    ('经营性支出60万元需要谁审批？', ['董事长'], []),
    ('投资性支出审批链是什么？', ['分管领导', '总经理', '董事长'], []),
    ('融资性支出谁签批？', ['董事长'], []),
    ('还本付息支出审批到谁？', ['总经理'], ['董事长']),
    ('差旅费报销单70万元谁审批？', ['申请部门负责人', '财务部门负责人', '董事长'], []),
    ('费用报销单30万元审批链是什么？', ['申请部门负责人', '财务部门负责人', '总经理'], ['董事长']),
    ('单位A经营性支出45万元需要谁审批？', ['董事长'], []),
    ('单位A经营性支出35万元需要谁审批？', ['总经理'], ['董事长']),
]

# 非审批类问题：不得误入 rule 路（应留在 rag）
NOT_APPROVAL = [
    '对甲签证为什么要三方确认？',
    '经营性支出包括哪些？',
    '合同台账有哪些子表？',
]


def run():
    total = len(CASES) + len(NOT_APPROVAL)
    ok = 0
    for q, must, forbid in CASES:
        info = parse_approval_question(q)
        ans = resolve_approval(info or {})
        miss = [w for w in must if w not in ans]
        bad = [w for w in forbid if w in ans]
        route = route_after_classify({'question': q, 'intent': 'rag'})
        hit = (info is not None) and (not miss) and (not bad) and route == 'rule'
        ok += int(hit)
        print(f"[{'Y' if hit else 'N'}] rule路={route == 'rule'} 缺={miss} 禁现={bad} | {q}")
    for q in NOT_APPROVAL:
        info = parse_approval_question(q)
        route = route_after_classify({'question': q, 'intent': 'rag'})
        hit = (info is None) and (route != 'rule')
        ok += int(hit)
        print(f"[{'Y' if hit else 'N'}] 非审批不误入 rule 路 | {q} -> info={info} route={route}")
    print(f'\n审批规则引擎评估: {ok}/{total} = {ok / total * 100:.1f}%')
    return ok == total   # 未全过 → 退出码 1，供 eval_harness / CI 判 PASS/FAIL


if __name__ == '__main__':
    sys.exit(0 if run() else 1)
