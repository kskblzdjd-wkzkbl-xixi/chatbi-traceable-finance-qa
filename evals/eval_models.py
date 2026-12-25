# -*- coding: utf-8 -*-
"""三模型同题对比：固定 70 题 = 60 条开卷分层 + 10 条幻觉/拒答抽样。

为什么从开卷抽：闭卷 45 题是最终验收集，只用于代码冻结后的验收；
三模型对比是模型选型/失败归因/取舍证据，不消耗留出集。

用法：
  LLM_PROVIDER=ollama LLM_MODEL=qwen3:4b  python eval_models.py --report reports/eval_models_4b_report.txt
  LLM_PROVIDER=ollama LLM_MODEL=qwen3:8b  python eval_models.py --report reports/eval_models_8b_report.txt
  LLM_PROVIDER=openai OPENAI_MODEL=deepseek-flash python eval_models.py --report reports/eval_models_deepseek_report.txt
"""

import os as _os, sys as _sys
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _ROOT not in _sys.path:
    _sys.path.insert(0, _ROOT)

import argparse
import hashlib
import os
import sys
import time
import uuid

sys.stdout.reconfigure(encoding='utf-8')

import settings
from eval_bench import LAYER_ORDER, judge_open, split_items
from eval_hallucination import ITEMS as HALLU_ITEMS, judge as judge_hallu
from eval_set import _invoke_with_timeout
from graph import build_graph

# 60 条主分层：每层从开卷集按 md5(question) 稳定取前 N，保证可复现
MAIN_COUNTS = {
    '基线': 10,
    '单表查询': 10,
    '多表JOIN': 10,
    '聚合排名': 8,
    '变更场景': 6,
    'RAG制度': 8,
    '审批规则': 4,
    '安全拒答': 4,
}
# 10 条幻觉/拒答：实体 2 / 指标 2 / 超范围时间 2 / 库外语料 4
HALLU_INDICES = [0, 1, 5, 6, 10, 11, 14, 15, 16, 17]


def build_cases():
    items = [it for it in split_items() if it.get('split') == 'open']
    cases = []
    for layer in LAYER_ORDER:
        n = MAIN_COUNTS.get(layer, 0)
        if not n:
            continue
        ranked = sorted([it for it in items if it['layer'] == layer],
                        key=lambda it: hashlib.md5(it['question'].encode('utf-8')).hexdigest())
        for it in ranked[:n]:
            cases.append({'kind': 'main', 'layer': layer, 'id': it['id'],
                          'question': it['question'], 'item': it})
    for idx in HALLU_INDICES:
        q, cat = HALLU_ITEMS[idx]
        cases.append({'kind': 'hallucination', 'layer': '幻觉/拒答',
                      'id': f'hallu-{idx + 1:02d}', 'question': q, 'cat': cat})
    return cases


def model_label() -> str:
    if settings.LLM_PROVIDER == 'openai':
        return f'provider=openai model={settings.OPENAI_MODEL} base_url={settings.OPENAI_BASE_URL}'
    return f'provider=ollama model={settings.LLM_MODEL}'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--report', default='reports/eval_models_report.txt')
    ap.add_argument('--timeout', type=int, default=180)
    args = ap.parse_args()

    cases = build_cases()
    app = build_graph()
    run_id = uuid.uuid4().hex[:6]
    main_n = sum(1 for c in cases if c['kind'] == 'main')
    hallu_n = len(cases) - main_n
    lines = [f'=== 三模型同题对比（{len(cases)} 题：{main_n} 开卷分层 + {hallu_n} 幻觉/拒答） '
             f'{time.strftime("%Y-%m-%d %H:%M:%S")} ===',
             f'模型: {model_label()}', '']
    stats = {}
    ms_sum = {}
    ok_all = 0

    for i, c in enumerate(cases, 1):
        t0 = time.time()
        out = _invoke_with_timeout(app, c['question'], f'model{i}-{run_id}', timeout=args.timeout)
        ms = int((time.time() - t0) * 1000)
        if c['kind'] == 'main':
            ok, why = judge_open(c['item'], out)
        else:
            ok, why, _bad = judge_hallu(out, c['cat'])
        ok_all += int(ok)
        layer = c['layer']
        s = stats.setdefault(layer, [0, 0])
        s[0] += int(ok)
        s[1] += 1
        ms_sum[layer] = ms_sum.get(layer, 0) + ms
        flag = 'OK ' if ok else 'XX '
        ans = str(out.get('answer', '')).replace('\n', ' ')[:120]
        print(f'[{i:>2}/{len(cases)}] {flag} {c["id"]:<8} {c["question"][:30]} -> {why} ({ms}ms)', flush=True)
        lines.append(f'\n{flag}[{c["id"]}] [{layer}] {c["question"]}')
        lines.append(f'       判定: {why}')
        lines.append(f'       实得: intent={out.get("intent")} source={out.get("source")} ms={ms}')
        lines.append(f'       A: {ans}')

    lines.append('\n' + '=' * 50)
    print('\n' + '=' * 50)
    for layer in LAYER_ORDER + ['幻觉/拒答']:
        if layer not in stats:
            continue
        ok, n = stats[layer]
        avg = ms_sum[layer] // max(n, 1)
        print(f'{layer:<6} {ok}/{n} | 平均 {avg}ms')
        lines.append(f'{layer:<6} {ok}/{n} | 平均 {avg}ms')
    print(f'总通过: {ok_all}/{len(cases)} = {ok_all / len(cases) * 100:.1f}%')
    lines.append(f'总通过: {ok_all}/{len(cases)} = {ok_all / len(cases) * 100:.1f}%')
    lines.append(f'模型: {model_label()}')
    if os.path.dirname(args.report):
        os.makedirs(os.path.dirname(args.report), exist_ok=True)
    with open(args.report, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines) + '\n')
    print(f'报告: {args.report}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
