# -*- coding: utf-8 -*-
"""用当前 RAG 链路生成语义忠实度评测样本（公开/合成语料，本地 qwen3:8b 生成，不调外部模型）。"""
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import graph  # noqa: E402

QUESTIONS = [
    '对甲签证为什么要三方确认？',
    '过程结算和最终结算有什么区别？',
    '收款合同和付款合同的结算规则是什么？',
    '合同税金是怎么计算的？',
    '为什么付款要先票后付？',
    '签证结算的流程规范是什么？',
    '发票管理有什么规范要求？',
    '合同变更了钱怎么算？',
    '甲方拖着不确认工程量怎么办？',
    '哪些付款必须领导签字才能走？',
    '怎么防止对方虚开发票？',
    '为什么总价对不上不含税的数？',
]

out_dir = os.path.dirname(os.path.abspath(__file__))
samples = []
for i, q in enumerate(QUESTIONS, 1):
    t0 = time.time()
    r = graph.rag_answer({'question': q})
    samples.append({
        'id': f'rag12-{i:02d}',
        'question': q,
        'answer': r.get('answer', ''),
        'sources': [
            {'text': s.get('text', ''), 'topic': s.get('topic', ''), 'source': s.get('source', '')}
            for s in (r.get('sources') or [])
        ],
        'generation_source': r.get('source', ''),
        'generation_elapsed_s': round(time.time() - t0, 2),
    })
    print(f"[{i}/{len(QUESTIONS)}] {q} -> {r.get('source')} sources={len(r.get('sources') or [])} "
          f"elapsed={samples[-1]['generation_elapsed_s']}s", flush=True)

path = os.path.join(out_dir, 'samples.json')
with open(path, 'w', encoding='utf-8') as f:
    json.dump(samples, f, ensure_ascii=False, indent=2)
print(f'written -> {path} ({len(samples)} samples)')
