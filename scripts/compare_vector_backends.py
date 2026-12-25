# -*- coding: utf-8 -*-
"""FAISS 与 Qdrant 检索一致性/延迟对比（08 迁移验收补充；不调 LLM，只嵌入查询）。

用法：python scripts/compare_vector_backends.py [--k 5] [--json eval_reports/schema_v2/qdrant_faiss_compare.json]
输出：top-k 顺序一致率、top-k 集合一致率、两后端 Hit@3、纯检索平均/最大延迟（毫秒）。
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import sys
import time

sys.stdout.reconfigure(encoding='utf-8')
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import settings            # noqa: E402
import vector_store        # noqa: E402


def load_cases():
    path = os.path.join(HERE, 'evals', 'eval_retrieval.py')
    with open(path, encoding='utf-8') as f:
        tree = ast.parse(f.read(), filename=path)
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == 'CASES' for t in node.targets):
            return ast.literal_eval(node.value)
    raise RuntimeError('eval_retrieval.py 中找不到 CASES')


def _hit3(topics, wants):
    for i, tp in enumerate(topics[:3], 1):
        if tp in wants:
            return True
    return False


def _search_qdrant(client, collection, vec, k):
    resp = client.query_points(collection, query=vec, limit=k, with_payload=True)
    return [{'text': (p.payload or {}).get('text', ''), 'topic': (p.payload or {}).get('topic', '')}
            for p in resp.points]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--k', type=int, default=5)
    ap.add_argument('--json', default='eval_reports/schema_v2/qdrant_faiss_compare.json')
    args = ap.parse_args()

    embeddings = settings.make_embeddings()
    faiss_store = vector_store.load_store(settings.RAG_INDEX_DIR, embeddings, backend='faiss')
    qdrant_store = vector_store.load_store(settings.RAG_INDEX_DIR, embeddings, backend='qdrant')
    cases = load_cases()
    k = args.k

    rows = []
    order_same = set_same = 0
    hit3_faiss = hit3_qdrant = 0
    lat_faiss, lat_qdrant = [], []
    try:
        for q, wants in cases:
            vec = embeddings.embed_query(q)
            t0 = time.perf_counter()
            f_docs = faiss_store.similarity_search_by_vector(vec, k=k)
            lat_faiss.append((time.perf_counter() - t0) * 1000)
            t0 = time.perf_counter()
            q_docs = _search_qdrant(qdrant_store.client, qdrant_store.collection, vec, k)
            lat_qdrant.append((time.perf_counter() - t0) * 1000)
            f_texts = [d.page_content for d in f_docs]
            q_texts = [d['text'] for d in q_docs]
            f_topics = [(d.metadata or {}).get('topic', '') for d in f_docs]
            q_topics = [d['topic'] for d in q_docs]
            same_order = f_texts == q_texts
            same_set = set(f_texts) == set(q_texts)
            order_same += int(same_order)
            set_same += int(same_set)
            hf = _hit3(f_topics, wants)
            hq = _hit3(q_topics, wants)
            hit3_faiss += int(hf)
            hit3_qdrant += int(hq)
            rows.append({'question': q, 'wants': wants, 'order_same': same_order,
                         'set_same': same_set, 'faiss_topics': f_topics,
                         'qdrant_topics': q_topics, 'hit3_faiss': hf, 'hit3_qdrant': hq})
    finally:
        try:
            qdrant_store.close()
        except Exception:
            pass

    n = len(cases)
    result = {
        'k': k,
        'faiss_dir': settings.RAG_INDEX_DIR,
        'qdrant_dir': settings.QDRANT_DIR,
        'qdrant_collection': qdrant_store.collection,
        'queries': n,
        'topk_order_same': order_same,
        'topk_set_same': set_same,
        'hit3_faiss': f'{hit3_faiss}/{n}',
        'hit3_qdrant': f'{hit3_qdrant}/{n}',
        'latency_ms_faiss_avg': round(sum(lat_faiss) / n, 3),
        'latency_ms_faiss_max': round(max(lat_faiss), 3),
        'latency_ms_qdrant_avg': round(sum(lat_qdrant) / n, 3),
        'latency_ms_qdrant_max': round(max(lat_qdrant), 3),
        'note': '仅比较纯检索延迟（向量已预计算，不含 embedding 与 BM25/rerank）；本地单机小规模 118 块，不代表大规模性能',
        'rows': rows,
    }
    os.makedirs(os.path.dirname(args.json) or '.', exist_ok=True)
    with open(args.json, 'w', encoding='utf-8') as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(f"queries={n} topk_order_same={order_same}/{n} topk_set_same={set_same}/{n}")
    print(f"hit3_faiss={hit3_faiss}/{n} hit3_qdrant={hit3_qdrant}/{n}")
    print(f"latency_ms: faiss avg={result['latency_ms_faiss_avg']} max={result['latency_ms_faiss_max']} | "
          f"qdrant avg={result['latency_ms_qdrant_avg']} max={result['latency_ms_qdrant_max']}")
    print(f"JSON: {args.json}")
    return 0 if (order_same == n and hit3_qdrant == hit3_faiss) else 1


if __name__ == '__main__':
    sys.exit(main())
