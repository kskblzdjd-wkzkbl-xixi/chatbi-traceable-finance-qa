# -*- coding: utf-8 -*-
"""Compare retrieval_server.json vs retrieval_local.json."""
import json
import os
import sys

base = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(base, 'retrieval_server.json'), encoding='utf-8') as f:
    s = json.load(f)
with open(os.path.join(base, 'retrieval_local.json'), encoding='utf-8') as f:
    l = json.load(f)
rows = []
for rs, rl in zip(s['rows'], l['rows']):
    st = [h['topic'] for h in rs['hits']]
    lt = [h['topic'] for h in rl['hits']]
    sx = [h['text'] for h in rs['hits']]
    lx = [h['text'] for h in rl['hits']]
    ss = [h['score'] for h in rs['hits']]
    ls = [h['score'] for h in rl['hits']]
    rows.append({
        'question': rs['question'],
        'topics_server': st,
        'topics_local': lt,
        'order_same': sx == lx,
        'topics_same': st == lt,
        'scores_exact_same': ss == ls,
        'latency_ms_server': rs['latency_ms'],
        'latency_ms_local': rl['latency_ms'],
    })
n = len(rows)
out = {
    'questions': n,
    'order_same': sum(1 for r in rows if r['order_same']),
    'topics_same': sum(1 for r in rows if r['topics_same']),
    'scores_exact_same': sum(1 for r in rows if r['scores_exact_same']),
    'latency_ms_server_avg': round(sum(r['latency_ms_server'] for r in rows) / n, 2),
    'latency_ms_local_avg': round(sum(r['latency_ms_local'] for r in rows) / n, 2),
    'note': 'latency measure includes embed_query per question; server first query includes client warmup',
    'rows': rows,
}
with open(os.path.join(base, 'retrieval_compare.json'), 'w', encoding='utf-8') as f:
    json.dump(out, f, ensure_ascii=False, indent=2)
print(json.dumps(out, ensure_ascii=False, indent=2))
sys.exit(0 if out['order_same'] == n and out['scores_exact_same'] == n else 1)
