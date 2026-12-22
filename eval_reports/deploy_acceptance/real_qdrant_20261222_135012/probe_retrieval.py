# -*- coding: utf-8 -*-
"""Acceptance probe: fixed top-k retrieval snapshot for one Qdrant backend (local copy or server)."""
import json
import sys
import time

REPO = r'C:\Users\26647\Desktop\CHATBI-github'
if REPO not in sys.path:
    sys.path.insert(0, REPO)

import settings  # noqa: E402
import vector_store  # noqa: E402

out_path = sys.argv[1]
QUESTIONS = [
    '合同变更了钱怎么算？',
    '甲方拖着不确认工程量怎么办？',
    '哪些付款必须领导签字才能走？',
    '怎么防止对方虚开发票？',
    '为什么总价对不上不含税的数？',
    '项目健康度报告看哪些指标？',
]
K = 5
embeddings = settings.make_embeddings()
store = vector_store.load_store(settings.RAG_INDEX_DIR, embeddings,
                                qdrant_dir=settings.QDRANT_DIR, backend='qdrant')
rows = []
try:
    for q in QUESTIONS:
        t0 = time.perf_counter()
        hits = store.similarity_search_with_score(q, k=K)
        ms = (time.perf_counter() - t0) * 1000
        rows.append({
            'question': q,
            'latency_ms': round(ms, 2),
            'hits': [{
                'rank': i,
                'topic': (d.metadata or {}).get('topic', ''),
                'source': (d.metadata or {}).get('source', ''),
                'score': round(float(s), 6),
                'text': d.page_content,
            } for i, (d, s) in enumerate(hits, 1)],
        })
finally:
    if hasattr(store, 'close'):
        store.close()

result = {
    'vector_backend_config': settings.VECTOR_BACKEND,
    'collection': getattr(store, 'collection', ''),
    'qdrant_dir': settings.QDRANT_DIR,
    'qdrant_url_env': settings.QDRANT_URL,
    'server_mode': bool((settings.QDRANT_URL or '').strip()),
    'k': K,
    'questions': len(QUESTIONS),
    'rows': rows,
}
with open(out_path, 'w', encoding='utf-8') as f:
    json.dump(result, f, ensure_ascii=False, indent=2)
print(json.dumps({k: v for k, v in result.items() if k != 'rows'}, ensure_ascii=False, indent=2))
for r in rows:
    print(f"[{r['question']}] {r['latency_ms']}ms")
    for h in r['hits']:
        print(f"  #{h['rank']} {h['topic']} | {h['source']} | score={h['score']} | {h['text'][:36]}")
