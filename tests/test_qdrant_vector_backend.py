# -*- coding: utf-8 -*-
"""Qdrant 向量库后端（08）：全量/增量/noop/回退、迁移不重算 embedding、适配层 auto 回退。"""
import hashlib
import json
import os

import numpy as np
import pytest
from langchain_core.embeddings import Embeddings

import incremental_index
import qdrant_index
import vector_store
from rag_corpus import domain_of

BASE_CORPUS = [
    {'text': '对甲签证采用三方确认：甲方、乙方、监理方共同确认合同外工程量增减。', 'source': '57号口径', 'topic': '签证'},
    {'text': '付款核心原则是先票后付；借款、水电费可预付。', 'source': '50号调研', 'topic': '付款'},
    {'text': '发票管理须合规，业务应与票据一致。', 'source': '57号口径', 'topic': '发票'},
    {'text': '项目云手册：立项申请须提交完整信息和收支平衡表。', 'source': '外部素材·项目云手册', 'topic': '立项'},
]


class CountingEmbeddings(Embeddings):
    def __init__(self, dim=8, seed=0):
        self.dim = dim
        self.seed = seed
        self.doc_calls = 0
        self.query_calls = 0
        self.doc_texts = []

    def reset(self):
        self.doc_calls = 0
        self.query_calls = 0
        self.doc_texts = []

    def _vec(self, text):
        vals = []
        for i in range(self.dim):
            d = hashlib.sha256(f'{self.seed}:{i}:{text}'.encode('utf-8')).digest()
            vals.append(int.from_bytes(d[:4], 'big') / float(2 ** 32))
        return vals

    def embed_documents(self, texts):
        texts = list(texts)
        self.doc_calls += 1
        self.doc_texts.extend(texts)
        return [self._vec(t) for t in texts]

    def embed_query(self, text):
        self.query_calls += 1
        return self._vec(text)


def _update(qdir, corpus, emb, model='fake-model', provider='fake', full=False):
    return qdrant_index.update_qdrant_index(
        str(qdir), corpus, emb, embed_model=model, embed_provider=provider,
        domain_fn=domain_of, full=full)


def _manifest(qdir):
    with open(os.path.join(str(qdir), 'index_manifest.json'), encoding='utf-8') as f:
        return json.load(f)


def _search(qdir, emb, q, k=3):
    store = vector_store.QdrantVectorStore(str(qdir), emb)
    try:
        return store.similarity_search_with_score(q, k=k)
    finally:
        store.close()


def test_qdrant_full_build_search_and_manifest(tmp_path):
    qdir = tmp_path / 'rag_qdrant'
    emb = CountingEmbeddings()
    stats = _update(qdir, BASE_CORPUS, emb, full=True)
    assert stats['backend'] == 'qdrant' and stats['mode'] == 'full'
    assert emb.doc_calls == 1 and stats['embedded'] == len(BASE_CORPUS)
    assert stats['embedding_calls'] == 1 and stats['embed_dim'] == 8

    m = _manifest(qdir)
    assert m['backend'] == 'qdrant' and m['count'] == len(BASE_CORPUS)
    assert m['embed_model'] == 'fake-model' and m['embed_provider'] == 'fake'
    assert all(c['point_id'] for c in m['chunks'])
    assert os.path.isdir(qdir / 'qdrant_data')
    assert (qdir / 'index_meta.json').exists()

    hits = _search(qdir, emb, '三方确认 签证', k=2)
    assert len(hits) == 2
    doc0, score0 = hits[0]
    assert doc0.page_content in {c['text'] for c in BASE_CORPUS}
    assert set(doc0.metadata) == {'source', 'topic', 'domain'}
    assert doc0.metadata['source'] and doc0.metadata['topic'] and doc0.metadata['domain']
    assert isinstance(score0, float)
    assert emb.query_calls == 1


def test_qdrant_incremental_noop_append_modify_delete(tmp_path):
    qdir = tmp_path / 'q'
    emb = CountingEmbeddings()
    _update(qdir, BASE_CORPUS, emb, full=True)
    before = (qdir / 'index_manifest.json').read_bytes()
    emb.reset()

    # noop：0 嵌入、不重写 manifest
    s0 = _update(qdir, BASE_CORPUS, emb)
    assert s0['mode'] == 'noop' and s0['embedding_calls'] == 0 and emb.doc_calls == 0
    assert (qdir / 'index_manifest.json').read_bytes() == before

    # 追加：只嵌入新增块
    new_chunk = {'text': '新增语料：项目周报须按里程碑汇报健康度。', 'source': '项目云手册', 'topic': '周报'}
    emb.reset()
    s1 = _update(qdir, BASE_CORPUS + [new_chunk], emb)
    assert s1['mode'] == 'incremental' and s1['added'] == 1 and s1['embedded'] == 1
    assert emb.doc_calls == 1 and emb.doc_texts == [new_chunk['text']]
    texts = [d.page_content for d, _ in _search(qdir, emb, '周报 里程碑 健康度', k=4)]
    assert new_chunk['text'] in texts
    assert s1['total'] == len(BASE_CORPUS) + 1

    # 修改：只嵌入被改块
    corpus_mod = [dict(c) for c in BASE_CORPUS] + [new_chunk]
    old_text = corpus_mod[1]['text']
    new_text = '付款核心原则调整为：先票后付，且付款前须取得合规发票。'
    corpus_mod[1] = dict(corpus_mod[1], text=new_text)
    emb.reset()
    s2 = _update(qdir, corpus_mod, emb)
    assert s2['mode'] == 'incremental' and s2['modified'] == 1 and s2['embedded'] == 1
    assert emb.doc_texts == [new_text]
    texts = [d.page_content for d, _ in _search(qdir, emb, '先票后付 合规发票', k=5)]
    assert new_text in texts and old_text not in texts

    # 删除：0 嵌入
    corpus_del = [c for c in corpus_mod if c is not new_chunk]
    emb.reset()
    s3 = _update(qdir, corpus_del, emb)
    assert s3['mode'] == 'incremental' and s3['deleted'] == 1
    assert emb.doc_calls == 0 and s3['embedding_calls'] == 0
    assert s3['total'] == len(BASE_CORPUS)


def test_qdrant_model_dim_or_manifest_change_falls_back_full(tmp_path):
    qdir = tmp_path / 'q'
    emb = CountingEmbeddings()
    _update(qdir, BASE_CORPUS, emb, full=True)
    emb.reset()

    # embed_model 变化 → 全量重建
    s1 = _update(qdir, BASE_CORPUS, emb, model='other-model')
    assert s1['mode'] == 'full' and emb.doc_calls == 1 and s1['embedded'] == len(BASE_CORPUS)

    # 维度变化（同名模型，同时有新增触发 embedding）→ 检测到维度不符，全量重建
    emb16 = CountingEmbeddings(dim=16)
    corpus2 = BASE_CORPUS + [{'text': '新增一条触发 embedding 的语料。', 'source': '50号调研', 'topic': '背景'}]
    s2 = _update(qdir, corpus2, emb16, model='other-model')
    assert s2['mode'] == 'full' and s2['embed_dim'] == 16
    assert '维度' in (s2['fallback_reason'] or '')

    # manifest 缺失 → 全量并补 manifest
    os.remove(qdir / 'index_manifest.json')
    emb16.reset()
    s3 = _update(qdir, corpus2, emb16, model='other-model', provider='fake')
    assert s3['mode'] == 'full' and 'manifest' in (s3['fallback_reason'] or '')
    assert (qdir / 'index_manifest.json').exists()

    # 维度被篡改 → 全量
    m = _manifest(qdir)
    m['embed_dim'] = 8
    (qdir / 'index_manifest.json').write_text(json.dumps(m, ensure_ascii=False), encoding='utf-8')
    emb16.reset()
    s4 = _update(qdir, corpus2, emb16, model='other-model')
    assert s4['mode'] == 'full' and '维度' in (s4['fallback_reason'] or '')


def test_migrate_faiss_to_qdrant_reuses_vectors_without_embedding(tmp_path):
    faiss_dir = tmp_path / 'rag_index'
    qdir = tmp_path / 'rag_qdrant'
    emb = CountingEmbeddings()
    incremental_index.update_index(
        str(faiss_dir), BASE_CORPUS, emb, embed_model='fake-model',
        embed_provider='fake', domain_fn=domain_of, full=True)
    emb.reset()

    stats = qdrant_index.migrate_faiss_to_qdrant(str(faiss_dir), str(qdir))
    assert stats['mode'] == 'migrated' and stats['total'] == len(BASE_CORPUS)
    assert stats['embedded'] == 0 and stats['embedding_calls'] == 0
    assert stats['reused_vectors'] == len(BASE_CORPUS)
    # 迁移全程未调用 embedding（doc/query 都为 0）
    assert emb.doc_calls == 0 and emb.query_calls == 0

    verify = qdrant_index.verify_qdrant_migration(str(faiss_dir), str(qdir))
    assert verify['ok'] is True
    assert verify['faiss_docs'] == verify['qdrant_points'] == verify['manifest_chunks'] == len(BASE_CORPUS)
    assert verify['identical_payloads'] is True

    # 向量原样搬运：取第一个 chunk 的 Qdrant 向量与 FAISS 向量比较
    from langchain_community.vectorstores import FAISS
    fstore = FAISS.load_local(str(faiss_dir), emb, allow_dangerous_deserialization=True)
    pos = 0
    fvec = np.asarray(fstore.index.reconstruct(pos), dtype=float)
    m = _manifest(qdir)
    first_chunk = m['chunks'][0]
    client = qdrant_index.open_client(str(qdir))
    try:
        pts = client.retrieve(m['collection'], ids=[first_chunk['point_id']],
                              with_vectors=True, with_payload=True)
        assert len(pts) == 1
        qvec = np.asarray(pts[0].vector, dtype=float)
        # 在 FAISS 里按同样文本找对应向量
        target_text = pts[0].payload['text']
        fpos = None
        for p, cid in fstore.index_to_docstore_id.items():
            if (fstore.docstore.search(cid).page_content or '') == target_text:
                fpos = p
                break
        assert fpos is not None
        assert np.allclose(qvec, np.asarray(fstore.index.reconstruct(fpos), dtype=float), atol=1e-6)
    finally:
        client.close()

    # 检索等价：同一假 embedding 查询，top-3 文本集合一致
    q = '三方确认 签证'
    fdocs = [d.page_content for d, _ in fstore.similarity_search_with_score(q, k=3)]
    qdocs = [d.page_content for d, _ in _search(qdir, emb, q, k=3)]
    assert set(qdocs) == set(fdocs)
    assert qdocs[0] == fdocs[0]


def test_vector_store_resolve_backend_and_auto_fallback(tmp_path):
    fdir = tmp_path / 'rag_index'
    qdir = tmp_path / 'rag_qdrant'
    emb = CountingEmbeddings()
    incremental_index.update_index(
        str(fdir), BASE_CORPUS, emb, embed_model='fake-model',
        embed_provider='fake', domain_fn=domain_of, full=True)

    # 只有 FAISS → auto 走 FAISS
    assert vector_store.resolve_backend(str(fdir), str(qdir), backend='auto') == 'faiss'
    store = vector_store.load_store(str(fdir), emb, qdrant_dir=str(qdir), backend='auto')
    assert store.similarity_search('签证', k=1)

    # Qdrant 不可用却显式指定 qdrant → 抛错
    with pytest.raises(FileNotFoundError):
        vector_store.load_store(str(fdir), emb, qdrant_dir=str(qdir), backend='qdrant')

    # 迁移后 auto 优先 Qdrant，显式 faiss 仍可回退
    qdrant_index.migrate_faiss_to_qdrant(str(fdir), str(qdir))
    assert vector_store.resolve_backend(str(fdir), str(qdir), backend='auto') == 'qdrant'
    assert vector_store.resolve_backend(str(fdir), str(qdir), backend='faiss') == 'faiss'
    store_q = vector_store.load_store(str(fdir), emb, qdrant_dir=str(qdir), backend='auto')
    assert isinstance(store_q, vector_store.QdrantVectorStore)
    assert store_q.similarity_search('发票管理 合规', k=2)
    store_q.close()
