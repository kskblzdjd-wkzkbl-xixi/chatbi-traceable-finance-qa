# -*- coding: utf-8 -*-
"""构建 / 增量更新 CHATBI 知识库 FAISS 索引。

用法：
    python build_index.py                  # 全量重建（并写入 manifest）
    python build_index.py --incremental    # 仅对新增/修改 chunk 调 embedding，复用未变 chunk 向量
"""
import argparse

from rag_corpus import CORPUS, domain_of
import settings
from incremental_index import update_index

PROBES = [
    ("合同变更了钱怎么算？", "签证/变更"),
    ("甲方拖着不确认工程量怎么办？", "三方确认"),
    ("哪些付款必须领导签字才能走？", "签证/审批"),
    ("怎么防止对方虚开发票？", "发票管理"),
    ("为什么总价对不上不含税的数？", "税金计算"),
]


def _run_probes(embeddings, index_dir, backend='faiss', qdrant_dir=None):
    """全量构建后的检索冒烟探针（会调用 embed_query；增量模式默认跳过）。"""
    import vector_store
    store = vector_store.load_store(index_dir, embeddings, qdrant_dir=qdrant_dir, backend=backend)
    for q, expect in PROBES:
        hits = store.similarity_search_with_score(q, k=3)
        print(f'\n[刁钻题] {q} (应命中：{expect})')
        for i, (doc, score) in enumerate(hits, 1):
            print(f"  top{i}: {doc.metadata['topic']} | 得分{score:.3f} | {doc.page_content[:40]}...")
    if hasattr(store, 'close'):
        store.close()


def main(argv=None, embeddings=None, corpus=None, index_dir=None, run_probes=None):
    parser = argparse.ArgumentParser(description='构建/增量更新 CHATBI 知识库索引（FAISS 基线 / Qdrant 本地持久化）')
    parser.add_argument('--incremental', action='store_true',
                        help='增量更新：仅对新增/修改 chunk 调 embedding，复用未变 chunk 向量')
    parser.add_argument('--index-dir', default=None, help='FAISS 索引目录（默认 rag_index）')
    parser.add_argument('--backend', default='faiss', choices=['faiss', 'qdrant'],
                        help='向量库后端：faiss（默认基线）/ qdrant（本地持久化）')
    parser.add_argument('--qdrant-dir', default=None, help='Qdrant 索引目录（默认 settings.QDRANT_DIR）')
    parser.add_argument('--strict-policy', action='store_true',
                        help='语料不符合 rag_policy（来源白名单/长度/原始明细特征）时直接拒绝构建')
    args = parser.parse_args(argv)

    corpus = CORPUS if corpus is None else corpus
    index_dir = index_dir or args.index_dir or settings.RAG_INDEX_DIR
    qdrant_dir = args.qdrant_dir or settings.QDRANT_DIR
    # 在线入库门禁：复用 rag_policy 单一规则源校验待构建语料
    import rag_policy
    policy = rag_policy.validate_corpus(corpus)
    if not policy['ok']:
        msg = f"rag_policy 校验未通过: {len(policy['violations'])} 处违规，首条={policy['violations'][0]}"
        if args.strict_policy:
            raise SystemExit(msg)
        print(f'[WARN] {msg}')
    if embeddings is None:
        embeddings = settings.make_embeddings()
    print(f'Embedding 后端: provider={settings.EMBED_PROVIDER} model={settings.EMBED_MODEL} backend={args.backend}')

    if args.backend == 'qdrant':
        import qdrant_index
        stats = qdrant_index.update_qdrant_index(
            qdrant_dir,
            corpus=corpus,
            embeddings=embeddings,
            embed_model=settings.EMBED_MODEL,
            embed_provider=settings.EMBED_PROVIDER,
            domain_fn=domain_of,
            full=not args.incremental,
        )
        target_dir = qdrant_dir
    else:
        stats = update_index(
            index_dir=index_dir,
            corpus=corpus,
            embeddings=embeddings,
            embed_model=settings.EMBED_MODEL,
            embed_provider=settings.EMBED_PROVIDER,
            domain_fn=domain_of,
            full=not args.incremental,
        )
        target_dir = index_dir
    msg = (f"索引更新完成: backend={args.backend} mode={stats['mode']} total={stats['total']} "
           f"unchanged={stats['unchanged']} added={stats['added']} "
           f"modified={stats['modified']} deleted={stats['deleted']} "
           f"embedded={stats['embedded']} embedding_calls={stats['embedding_calls']}")
    if stats.get('fallback_reason'):
        msg += f" fallback={stats['fallback_reason']}"
    print(msg)
    if stats.get('index_meta'):
        print(f'已保存 {target_dir} 索引；清单:', stats['index_meta'])

    if run_probes is None:
        run_probes = not args.incremental
    if run_probes:
        _run_probes(embeddings, index_dir, backend=args.backend, qdrant_dir=qdrant_dir)
    return stats


if __name__ == '__main__':
    main()
