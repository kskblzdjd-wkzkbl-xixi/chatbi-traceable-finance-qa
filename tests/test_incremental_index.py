# -*- coding: utf-8 -*-
"""增量知识库更新测试：稳定 chunk_id / manifest / 追加 / 修改 / 删除 / 无变化 /
与全量结果等价 / 模型与维度变化回退 / build_index CLI --incremental。

全部使用确定性 FakeEmbeddings + 临时目录，不触碰生产 rag_index。
"""
import hashlib
import json
import os

import numpy as np
from langchain_community.vectorstores import FAISS
from langchain_core.embeddings import Embeddings

import build_index
import incremental_index
from incremental_index import update_index
from rag_corpus import domain_of


class CountingEmbeddings(Embeddings):
    """确定性伪向量：同 text + 同 seed/dim 始终得到相同向量；可统计调用次数。"""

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


BASE_CORPUS = [
    {'text': '对甲签证采用三方确认：甲方、乙方、监理方共同确认合同外工程量增减。', 'source': '57号口径', 'topic': '签证'},
    {'text': '付款核心原则是先票后付；借款、水电费可预付。', 'source': '50号调研', 'topic': '付款'},
    {'text': '发票管理须合规，业务应与票据一致。', 'source': '57号口径', 'topic': '发票'},
    {'text': '项目云手册：立项申请须提交完整信息和收支平衡表。', 'source': '项目云手册', 'topic': '立项'},
]


def _update(idx_dir, corpus, emb, model='fake-model', provider='fake', full=False):
    return update_index(str(idx_dir), corpus, emb, embed_model=model,
                        embed_provider=provider, domain_fn=domain_of, full=full)


def _load(idx_dir, emb):
    return FAISS.load_local(str(idx_dir), emb, allow_dangerous_deserialization=True)


def _manifest(idx_dir):
    with open(os.path.join(str(idx_dir), 'index_manifest.json'), encoding='utf-8') as f:
        return json.load(f)


def _meta(idx_dir):
    with open(os.path.join(str(idx_dir), 'index_meta.json'), encoding='utf-8') as f:
        return json.load(f)


def _vector_by_chunk(store):
    return {cid: store.index.reconstruct(int(pos))
            for pos, cid in store.index_to_docstore_id.items()}


def _search_snapshot(store, emb, queries, k=3):
    snap = []
    for q in queries:
        hits = store.similarity_search_with_score(q, k=k)
        snap.append([(d.page_content, dict(d.metadata), round(float(s), 5)) for d, s in hits])
    return snap


# ---------------- chunk_id / content_hash ----------------

def test_chunk_ids_stable_across_order_and_duplicate_safe():
    r1 = incremental_index.build_chunk_records(BASE_CORPUS, domain_of)
    r2 = incremental_index.build_chunk_records(list(reversed(BASE_CORPUS)), domain_of)
    assert {r['chunk_id'] for r in r1} == {r['chunk_id'] for r in r2}
    for r in r1:
        assert r['chunk_id'].startswith('chk_')
        assert r['content_hash'] == hashlib.sha256(r['text'].encode('utf-8')).hexdigest()
        assert len(r['content_hash']) == 64
        assert r['chunk_id'] != str(r1.index(r))

    # 列表头部插入新块，旧块 id 不变（不依赖下标）
    shifted = [{'text': '全新插入的语料块。', 'source': '50号调研', 'topic': '背景'}] + BASE_CORPUS
    r3 = incremental_index.build_chunk_records(shifted, domain_of)
    assert {r['chunk_id'] for r in r1}.issubset({r['chunk_id'] for r in r3})

    # 重复三元组自动编号且互不相同
    dup = [BASE_CORPUS[0], dict(BASE_CORPUS[0])]
    rd = incremental_index.build_chunk_records(dup, domain_of)
    ids = [r['chunk_id'] for r in rd]
    assert len(set(ids)) == 2
    assert ids[0] != ids[1]
    assert ids[1].startswith(ids[0])


def test_full_build_manifest_and_graph_compat(tmp_path):
    idx = tmp_path / 'rag_index'
    emb = CountingEmbeddings()
    stats = _update(idx, BASE_CORPUS, emb, full=True)
    assert stats['mode'] == 'full'
    assert emb.doc_calls == 1 and len(emb.doc_texts) == len(BASE_CORPUS)

    for name in ('index.faiss', 'index.pkl', 'index_meta.json', 'index_manifest.json'):
        assert (idx / name).exists()

    meta = _meta(idx)
    expect_hash = hashlib.sha256(''.join(c['text'] for c in BASE_CORPUS).encode('utf-8')).hexdigest()[:16]
    assert meta['count'] == len(BASE_CORPUS)
    assert meta['corpus_hash'] == expect_hash
    assert meta['embed_model'] == 'fake-model'
    assert meta['domains'] == {'财务制度': 3, '项目云手册': 1}
    assert meta['built_at']

    manifest = _manifest(idx)
    assert manifest['embed_model'] == 'fake-model'
    assert manifest['embed_provider'] == 'fake'
    assert manifest['embed_dim'] == emb.dim
    assert manifest['config_version'] == incremental_index.CONFIG_VERSION
    assert manifest['count'] == len(BASE_CORPUS)
    assert manifest['corpus_hash'] == expect_hash
    assert len(manifest['chunks']) == len(BASE_CORPUS)

    # graph.py 风格的加载与检索兼容
    store = _load(idx, emb)
    assert store.index.ntotal == len(BASE_CORPUS)
    docs = store.similarity_search('三方确认 签证', k=2)
    assert len(docs) == 2
    for d in docs:
        assert set(d.metadata) == {'source', 'topic', 'domain'}
        assert d.metadata['source'] and d.metadata['topic'] and d.metadata['domain']

    # manifest 每个 chunk 的 chunk_id / faiss_id 与索引一致
    by_id = {c['chunk_id']: c for c in manifest['chunks']}
    assert set(by_id) == set(store.index_to_docstore_id.values())
    for pos, cid in store.index_to_docstore_id.items():
        assert by_id[cid]['faiss_id'] == pos
        doc = store.docstore.search(cid)
        assert hashlib.sha256(doc.page_content.encode('utf-8')).hexdigest() == by_id[cid]['content_hash']
        assert by_id[cid]['source'] == doc.metadata['source']
        assert by_id[cid]['topic'] == doc.metadata['topic']
        assert by_id[cid]['domain'] == doc.metadata['domain']


# ---------------- 增量：无变化 / 追加 / 修改 / 删除 ----------------

def test_incremental_noop_makes_zero_embedding_calls_and_no_rewrite(tmp_path):
    idx = tmp_path / 'rag_index'
    emb = CountingEmbeddings()
    _update(idx, BASE_CORPUS, emb, full=True)
    before = {n: (idx / n).read_bytes() for n in
              ('index.faiss', 'index.pkl', 'index_meta.json', 'index_manifest.json')}
    emb.reset()

    stats = _update(idx, BASE_CORPUS, emb)
    assert stats['mode'] == 'noop'
    assert stats['embedding_calls'] == 0
    assert stats['embedded'] == 0
    assert emb.doc_calls == 0
    assert emb.doc_texts == []
    assert stats['unchanged'] == len(BASE_CORPUS)
    assert stats['added'] == stats['modified'] == stats['deleted'] == 0

    after = {n: (idx / n).read_bytes() for n in before}
    assert before == after


def test_incremental_append_embeds_only_new_chunk(tmp_path):
    idx = tmp_path / 'rag_index'
    emb = CountingEmbeddings()
    _update(idx, BASE_CORPUS, emb, full=True)
    emb.reset()

    new_chunk = {'text': '新增语料：项目周报须按里程碑汇报健康度。', 'source': '项目云手册', 'topic': '周报'}
    corpus2 = BASE_CORPUS + [new_chunk]
    stats = _update(idx, corpus2, emb)

    assert stats['mode'] == 'incremental'
    assert emb.doc_calls == 1
    assert emb.doc_texts == [new_chunk['text']]
    assert stats['added'] == 1 and stats['modified'] == 0 and stats['deleted'] == 0
    assert stats['unchanged'] == len(BASE_CORPUS)
    assert stats['embedded'] == 1
    assert stats['total'] == len(corpus2)

    store = _load(idx, emb)
    assert store.index.ntotal == len(corpus2)
    texts = [store.docstore.search(cid).page_content for cid in store.index_to_docstore_id.values()]
    assert new_chunk['text'] in texts
    for c in BASE_CORPUS:
        assert c['text'] in texts
    meta = _meta(idx)
    assert meta['count'] == len(corpus2)
    assert meta['corpus_hash'] == hashlib.sha256(
        ''.join(c['text'] for c in corpus2).encode('utf-8')).hexdigest()[:16]
    assert len(_manifest(idx)['chunks']) == len(corpus2)


def test_incremental_modify_reembeds_only_changed_chunk(tmp_path):
    idx = tmp_path / 'rag_index'
    emb = CountingEmbeddings()
    _update(idx, BASE_CORPUS, emb, full=True)
    emb.reset()

    old_text = BASE_CORPUS[1]['text']
    new_text = '付款核心原则调整为：先票后付，且付款前须取得合规发票。'
    corpus2 = [dict(c) for c in BASE_CORPUS]
    corpus2[1] = dict(corpus2[1], text=new_text)
    stats = _update(idx, corpus2, emb)

    assert stats['mode'] == 'incremental'
    assert emb.doc_calls == 1
    assert emb.doc_texts == [new_text]
    assert stats['modified'] == 1 and stats['added'] == 0 and stats['deleted'] == 0
    assert stats['unchanged'] == len(BASE_CORPUS) - 1
    assert stats['embedded'] == 1

    store = _load(idx, emb)
    assert store.index.ntotal == len(corpus2)
    texts = [store.docstore.search(cid).page_content for cid in store.index_to_docstore_id.values()]
    assert new_text in texts and old_text not in texts
    for c in corpus2:
        if c['text'] != new_text:
            assert c['text'] in texts


def test_incremental_delete_removes_chunk_with_zero_embedding(tmp_path):
    idx = tmp_path / 'rag_index'
    emb = CountingEmbeddings()
    _update(idx, BASE_CORPUS, emb, full=True)
    emb.reset()

    removed = BASE_CORPUS[2]
    corpus2 = [c for c in BASE_CORPUS if c is not removed]
    stats = _update(idx, corpus2, emb)

    assert stats['mode'] == 'incremental'
    assert emb.doc_calls == 0 and stats['embedding_calls'] == 0
    assert stats['deleted'] == 1 and stats['added'] == 0 and stats['modified'] == 0
    assert stats['embedded'] == 0
    assert stats['total'] == len(corpus2)

    store = _load(idx, emb)
    assert store.index.ntotal == len(corpus2)
    texts = [store.docstore.search(cid).page_content for cid in store.index_to_docstore_id.values()]
    assert removed['text'] not in texts
    for c in corpus2:
        assert c['text'] in texts
    # 与 graph 检索兼容（删除后索引位置映射连续）
    assert set(store.index_to_docstore_id.keys()) == set(range(len(corpus2)))
    assert len(store.similarity_search('付款先票后付', k=2)) == 2

    meta = _meta(idx)
    assert meta['count'] == len(corpus2)
    assert meta['corpus_hash'] == hashlib.sha256(
        ''.join(c['text'] for c in corpus2).encode('utf-8')).hexdigest()[:16]
    manifest = _manifest(idx)
    assert manifest['count'] == len(corpus2)
    assert len(manifest['chunks']) == len(corpus2)


# ---------------- 与全量重建结果等价 ----------------

def test_incremental_result_equivalent_to_full_rebuild(tmp_path):
    emb = CountingEmbeddings()
    inc_dir = tmp_path / 'inc'
    full_dir = tmp_path / 'full'

    stats1 = _update(inc_dir, BASE_CORPUS, emb, full=True)
    assert stats1['mode'] == 'full'

    # 混合变更：修改 1、删除 1、追加 1，并调整顺序
    corpus2 = [
        {'text': '对甲签证采用三方确认：甲方、乙方、监理方共同确认合同外工程量增减。', 'source': '57号口径', 'topic': '签证'},
        {'text': '修改后的付款规则：先票后付，付款前须取得合规发票。', 'source': '50号调研', 'topic': '付款'},
        {'text': '项目云手册：立项申请须提交完整信息和收支平衡表。', 'source': '项目云手册', 'topic': '立项'},
        {'text': '新增语料：项目收尾须完成终验记录并触发业务关闭。', 'source': '项目云手册', 'topic': '收尾'},
    ]
    emb.reset()
    stats2 = _update(inc_dir, corpus2, emb)
    assert stats2['mode'] == 'incremental'
    assert emb.doc_calls == 1
    assert sorted(emb.doc_texts) == sorted([
        '修改后的付款规则：先票后付，付款前须取得合规发票。',
        '新增语料：项目收尾须完成终验记录并触发业务关闭。',
    ])
    assert stats2['modified'] == 1 and stats2['added'] == 1 and stats2['deleted'] == 1
    assert stats2['embedded'] == 2

    emb_full = CountingEmbeddings()
    stats_full = _update(full_dir, corpus2, emb_full, full=True)
    assert stats_full['mode'] == 'full'
    assert len(emb_full.doc_texts) == len(corpus2)

    inc_store = _load(inc_dir, emb)
    full_store = _load(full_dir, emb)

    # 1) 文档集合与 metadata 一致
    inc_ids = set(inc_store.index_to_docstore_id.values())
    full_ids = set(full_store.index_to_docstore_id.values())
    assert inc_ids == full_ids
    for cid in full_ids:
        a = inc_store.docstore.search(cid)
        b = full_store.docstore.search(cid)
        assert a.page_content == b.page_content
        assert dict(a.metadata) == dict(b.metadata)

    # 2) 每个 chunk 的向量一致（未变 chunk 复用旧向量，变化 chunk 重算）
    inc_vecs = _vector_by_chunk(inc_store)
    full_vecs = _vector_by_chunk(full_store)
    assert set(inc_vecs) == set(full_vecs)
    for cid in full_vecs:
        assert np.allclose(inc_vecs[cid], full_vecs[cid], atol=1e-6)

    # 3) 检索结果（顺序 + 文档 + 分数）一致
    queries = ['三方确认', '付款先票后付', '项目收尾终验', '发票管理']
    assert _search_snapshot(inc_store, emb, queries) == _search_snapshot(full_store, emb, queries)

    # 4) index_meta 口径一致（built_at 除外）
    inc_meta, full_meta = _meta(inc_dir), _meta(full_dir)
    for key in ('count', 'corpus_hash', 'embed_model', 'domains'):
        assert inc_meta[key] == full_meta[key]

    # 5) manifest 的逻辑内容一致（faiss_id 位置编号可不同，但映射须指向同一 chunk）
    inc_chunks = sorted(({k: v for k, v in c.items() if k != 'faiss_id'}
                         for c in _manifest(inc_dir)['chunks']), key=lambda x: x['chunk_id'])
    full_chunks = sorted(({k: v for k, v in c.items() if k != 'faiss_id'}
                          for c in _manifest(full_dir)['chunks']), key=lambda x: x['chunk_id'])
    assert inc_chunks == full_chunks
    for c in _manifest(inc_dir)['chunks']:
        assert inc_store.index_to_docstore_id[c['faiss_id']] == c['chunk_id']


# ---------------- 模型 / 维度 / manifest 异常回退全量 ----------------

def test_model_change_falls_back_to_full_rebuild(tmp_path):
    idx = tmp_path / 'rag_index'
    emb = CountingEmbeddings()
    _update(idx, BASE_CORPUS, emb, model='fake-model-a', full=True)
    emb.reset()

    stats = _update(idx, BASE_CORPUS, emb, model='fake-model-b')
    assert stats['mode'] == 'full'
    assert 'embed_model' in (stats['fallback_reason'] or '')
    assert emb.doc_calls == 1
    assert len(emb.doc_texts) == len(BASE_CORPUS)
    assert stats['embedded'] == len(BASE_CORPUS)
    assert _meta(idx)['embed_model'] == 'fake-model-b'
    assert _manifest(idx)['embed_model'] == 'fake-model-b'


def test_provider_change_falls_back_to_full_rebuild(tmp_path):
    idx = tmp_path / 'rag_index'
    emb = CountingEmbeddings()
    _update(idx, BASE_CORPUS, emb, provider='ollama', full=True)
    emb.reset()

    stats = _update(idx, BASE_CORPUS, emb, provider='openai')
    assert stats['mode'] == 'full'
    assert 'embed_provider' in (stats['fallback_reason'] or '')
    assert emb.doc_calls == 1
    assert _manifest(idx)['embed_provider'] == 'openai'


def test_dimension_change_falls_back_to_full_rebuild(tmp_path):
    idx = tmp_path / 'rag_index'
    emb8 = CountingEmbeddings(dim=8)
    _update(idx, BASE_CORPUS, emb8, full=True)
    assert _manifest(idx)['embed_dim'] == 8

    # 同名模型但实际维度变为 16，且语料有新增 -> 检测到维度变化并全量重建
    emb16 = CountingEmbeddings(dim=16)
    corpus2 = BASE_CORPUS + [{'text': '新增一条触发 embedding 的语料。', 'source': '50号调研', 'topic': '背景'}]
    stats = _update(idx, corpus2, emb16)

    assert stats['mode'] == 'full'
    assert '维度' in (stats['fallback_reason'] or '')
    # 第一次调用发现新向量维度与旧索引不符，随后全量重建再 embed 全部语料
    assert emb16.doc_calls == 2
    assert len(emb16.doc_texts) == 1 + len(corpus2)
    assert emb16.doc_texts[-len(corpus2):] == [c['text'] for c in corpus2]
    assert stats['embedded'] == len(corpus2)
    assert stats['embed_dim'] == 16
    assert _manifest(idx)['embed_dim'] == 16
    store = _load(idx, emb16)
    assert store.index.d == 16 and store.index.ntotal == len(corpus2)

    # manifest 维度与索引不一致（如被篡改）也回退全量
    manifest = _manifest(idx)
    manifest['embed_dim'] = 8
    with open(idx / 'index_manifest.json', 'w', encoding='utf-8') as f:
        json.dump(manifest, f, ensure_ascii=False)
    emb16.reset()
    stats2 = _update(idx, corpus2, emb16)
    assert stats2['mode'] == 'full'
    assert '维度' in (stats2['fallback_reason'] or '')
    assert emb16.doc_calls == 1


def test_missing_or_inconsistent_manifest_falls_back_to_full_rebuild(tmp_path):
    idx = tmp_path / 'rag_index'
    emb = CountingEmbeddings()
    _update(idx, BASE_CORPUS, emb, full=True)
    emb.reset()

    # manifest 缺失（例如生产索引由旧版 build_index 生成）-> 全量重建并补齐 manifest
    os.remove(idx / 'index_manifest.json')
    stats = _update(idx, BASE_CORPUS, emb)
    assert stats['mode'] == 'full'
    assert 'manifest' in (stats['fallback_reason'] or '')
    assert emb.doc_calls == 1 and len(emb.doc_texts) == len(BASE_CORPUS)
    assert (idx / 'index_manifest.json').exists()

    # manifest 与索引内容不一致 -> 全量重建
    manifest = _manifest(idx)
    manifest['chunks'][0]['content_hash'] = '0' * 64
    with open(idx / 'index_manifest.json', 'w', encoding='utf-8') as f:
        json.dump(manifest, f, ensure_ascii=False)
    emb.reset()
    stats2 = _update(idx, BASE_CORPUS, emb)
    assert stats2['mode'] == 'full'
    assert emb.doc_calls == 1
    assert manifest['chunks'][0]['content_hash'] not in [
        c['content_hash'] for c in _manifest(idx)['chunks']]


# ---------------- 全量/增量兼容 build_index CLI ----------------

def test_build_index_main_incremental_flag(tmp_path):
    idx = tmp_path / 'cli_rag_index'
    emb = CountingEmbeddings()
    emb.reset()

    # 首次 --incremental：无 manifest -> 回退全量
    s1 = build_index.main(['--incremental', '--index-dir', str(idx)],
                          embeddings=emb, corpus=BASE_CORPUS, run_probes=False)
    assert s1['mode'] == 'full'
    assert emb.doc_calls == 1 and len(emb.doc_texts) == len(BASE_CORPUS)

    # 无变化再次 --incremental：0 次 embedding 调用
    emb.reset()
    s2 = build_index.main(['--incremental', '--index-dir', str(idx)],
                          embeddings=emb, corpus=BASE_CORPUS, run_probes=False)
    assert s2['mode'] == 'noop'
    assert emb.doc_calls == 0 and s2['embedding_calls'] == 0

    # 追加一段后 --incremental：仅新增 chunk 调 embedding
    emb.reset()
    new_chunk = {'text': 'CLI 追加的语料：项目决算统计全部建设费用。', 'source': '项目云手册', 'topic': '决算'}
    s3 = build_index.main(['--incremental', '--index-dir', str(idx)],
                          embeddings=emb, corpus=BASE_CORPUS + [new_chunk], run_probes=False)
    assert s3['mode'] == 'incremental'
    assert emb.doc_calls == 1 and emb.doc_texts == [new_chunk['text']]
    assert s3['added'] == 1 and s3['embedded'] == 1

    # 不带 --incremental：全量重建
    emb.reset()
    s4 = build_index.main(['--index-dir', str(idx)],
                          embeddings=emb, corpus=BASE_CORPUS, run_probes=False)
    assert s4['mode'] == 'full'
    assert emb.doc_calls == 1 and len(emb.doc_texts) == len(BASE_CORPUS)


def test_duplicate_chunks_full_and_incremental(tmp_path):
    idx = tmp_path / 'rag_index'
    emb = CountingEmbeddings()
    corpus = [dict(BASE_CORPUS[0]), dict(BASE_CORPUS[0]), dict(BASE_CORPUS[1])]
    stats = _update(idx, corpus, emb, full=True)
    assert stats['mode'] == 'full'
    manifest = _manifest(idx)
    ids = [c['chunk_id'] for c in manifest['chunks']]
    assert len(ids) == 3 and len(set(ids)) == 3

    emb.reset()
    stats2 = _update(idx, corpus, emb)
    assert stats2['mode'] == 'noop' and emb.doc_calls == 0
    store = _load(idx, emb)
    assert store.index.ntotal == 3

    # 删除其中一条重复项：只删对应 id，不调 embedding
    emb.reset()
    stats3 = _update(idx, corpus[:1] + corpus[2:], emb)
    assert stats3['mode'] == 'incremental'
    assert emb.doc_calls == 0
    assert stats3['deleted'] == 1
    assert _load(idx, emb).index.ntotal == 2
