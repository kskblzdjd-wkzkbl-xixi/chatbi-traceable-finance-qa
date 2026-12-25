# -*- coding: utf-8 -*-
# 多轮追问评估集：验证会话记忆 + 追问槽位继承 + 检索改写（query rewrite）在真实多轮对话里生效
# 用法：python eval_multiturn.py（调 LLM，较慢；需 MySQL + Ollama 在跑）

import os as _os, sys as _sys
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _ROOT not in _sys.path:
    _sys.path.insert(0, _ROOT)

import sys
import uuid

sys.stdout.reconfigure(encoding='utf-8')
from graph import build_graph   # 同目录导入；检查点持久化，同一 thread_id 串成多轮

# (第1轮问题, 第1轮锚点, 第2轮追问, 第2轮期望意图, 第2轮锚点, 说明)
DIALOGUES = [
    ('天晟2026年二季度服务类收款合同税额合计多少？', ['2402.49'],
     '那租赁类的呢？', 'sql', ['9275.88'], '槽位继承：季度/公司继承，合同类型替换为租赁'),
    ('滨海应急指挥平台项目累计付了多少款？', ['800000'],
     '那临港智慧停车项目呢？', 'sql', ['1250000'], '追问换项目名：靠历史上下文补全指代'),
    ('对甲签证为什么要三方确认？', ['三方'],
     '那过程结算和最终结算呢？', 'rag', ['过程结算', '最终结算'], '检索改写：上一轮问题+本轮追问拼接召回'),
    ('项目立项分哪几类？', ['收入', '支出'],
     '项目风险呢？', 'rag', ['风险'], '检索改写：省略句追问命中项目风险语料'),
]


def run():
    app = build_graph()
    run_id = uuid.uuid4().hex[:6]
    ok_t1 = ok_t2 = 0
    for i, (q1, a1, q2, exp_intent2, a2, note) in enumerate(DIALOGUES, 1):
        tid = f'mt{i}-{run_id}'
        out1 = app.invoke({'question': q1}, {'configurable': {'thread_id': tid}})
        ans1 = str(out1['answer'])
        hit1 = any(x in ans1 for x in a1)
        ok_t1 += int(hit1)

        out2 = app.invoke({'question': q2}, {'configurable': {'thread_id': tid}})
        ans2 = str(out2['answer'])
        src2 = str(out2.get('source', ''))
        intent_ok = out2['intent'] == exp_intent2
        src_ok = not src2.startswith('SQL查询0行') and not src2.startswith('SQL-FAIL')
        anchor_ok = any(x in ans2 for x in a2)
        hist_ok = len(out2.get('history') or []) >= 2   # 第1轮记录已带入本轮
        hit2 = hit1 and intent_ok and src_ok and anchor_ok and hist_ok
        ok_t2 += int(hit2)
        print(f'\n[{i}] {note}')
        print(f"  第1轮 [{'Y' if hit1 else 'N'}] {q1} -> 意图={out1['intent']} 来源={out1['source']} | {ans1[:100]!r}")
        print(f"  第2轮 [{'Y' if hit2 else 'N'}] {q2} -> 意图={out2['intent']} 来源={src2} "
              f"记忆轮数={len(out2.get('history') or [])} 锚点={a2} 命中={anchor_ok}")
        print(f'      A: {ans2[:120]!r}')
    n = len(DIALOGUES)
    print(f'\n多轮追问评估: 第1轮 {ok_t1}/{n} · 双轮完整通过 {ok_t2}/{n} = {ok_t2 / n * 100:.1f}%')
    return ok_t2 == n   # 未全过 → 退出码 1，供 eval_harness 判 PASS/FAIL


if __name__ == '__main__':
    sys.exit(0 if run() else 1)
