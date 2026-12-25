# -*- coding: utf-8 -*-
"""索引层加固单测：原子写、失败保留旧索引、写锁、FAISS 受限反序列化与哈希校验、Qdrant 本地原子切换。"""
import hashlib
import json
import os
import pickle
import time

import pytest
from langchain_core.embeddings import Embeddings

import incremental_index
import index_io
import qdrant_index
from rag_corpus import domain_of

CORPUS_V1 = [
    {'text': '对甲签证采用三方确认：甲方、乙方、监理方共同确认合同外工程量增减。', 'source': '57号口径', 'topic': '签证'},
    {'text': '付款核心原则是先票后付；借款、水电费可预付。', 'source': '50号调研', 'topic': '付款'},
]
CORPUS_V2 = CORPUS_V1 + [
    {'text': '新增语料：项目收尾须完成终验记录并触发业务关闭。', 'source': '50号调研', 'topic': '收尾'},
]


class FakeEmbeddings(Embeddings):
    def __init__(self, dim=8):
        self.dim = dim

    def _vec(self, text):
        return [int.from_bytes(hashlib.sha256(f'{i}:{text}'.encode()).digest()[:4], 'big') / 2**32
                for i in range(self.dim)]

    def embed_documents(self, texts):
        return [self._vec(t) for t in texts]

    def embed_query(self, text):
        return self._vec(text)


def _update(idx, corpus, emb, full=True):
    return incremental_index.update_index(
        str(idx), corpus, emb, embed_model='fake', embed_provider='fake',
        domain_fn=domain_of, full=full)


def _snapshot(idx):
    return {name: (idx / name).read_bytes() for name in index_io.INDEX_FILES if (idx / name).exists()}


def test_faiss_manifest_records_checksums_and_load_verifies(tmp_path):
    idx = tmp_path / 'rag_index'
    emb = FakeEmbeddings()
    _update(idx, CORPUS_V1, emb)
    manifest = json.loads((idx / 'index_manifest.json').read_text(encoding='utf-8'))
    assert manifest['files']['index.faiss'] == index_io.sha256_file(str(idx / 'index.faiss'))
    assert manifest['files']['index.pkl'] == index_io.sha256_file(str(idx / 'index.pkl'))
    store = index_io.load_faiss(str(idx), emb, manifest=manifest)
    assert store.index.ntotal == len(CORPUS_V1)

    # 篡改 index.pkl：哈希校验失败，加载被拒绝
    with open(idx / 'index.pkl', 'ab') as f:
        f.write(b'tampered')
    with pytest.raises(index_io.IndexIntegrityError) as exc:
        index_io.load_faiss(str(idx), emb, manifest=manifest)
    assert 'sha256' in str(exc.value)
    # 增量更新检测到损坏后自动回退全量重建
    stats = _update(idx, CORPUS_V1, emb, full=False)
    assert stats['mode'] == 'full' and '索引加载失败' in (stats['fallback_reason'] or '')
    assert index_io.load_faiss(str(idx), emb) is not None


def test_atomic_save_failure_keeps_old_index_intact(tmp_path, monkeypatch):
    idx = tmp_path / 'rag_index'
    emb = FakeEmbeddings()
    _update(idx, CORPUS_V1, emb)
    before = _snapshot(idx)

    real_write = index_io.atomic_write_json

    def _boom(path, data, *a, **kw):
        if str(path).endswith('index_manifest.json'):
            raise OSError('disk full (simulated)')
        return real_write(path, data, *a, **kw)

    monkeypatch.setattr(index_io, 'atomic_write_json', _boom)
    with pytest.raises(OSError):
        _update(idx, CORPUS_V2, emb, full=True)

    after = _snapshot(idx)
    assert after == before
    assert index_io.load_faiss(str(idx), emb).index.ntotal == len(CORPUS_V1)
    # 没有遗留 stage/old 临时目录
    leftovers = [p.name for p in tmp_path.iterdir() if '.stage.' in p.name or '.old.' in p.name]
    assert leftovers == []


def test_restricted_unpickler_rejects_malicious_pickle(tmp_path):
    idx = tmp_path / 'rag_index'
    emb = FakeEmbeddings()
    _update(idx, CORPUS_V1, emb)
    # 去掉 manifest.files 以绕过哈希校验，只验证反序列化白名单
    manifest_path = idx / 'index_manifest.json'
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    manifest.pop('files', None)
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding='utf-8')

    class Evil:
        def __reduce__(self):
            return (os.system, ('echo pwned',))

    (idx / 'index.pkl').write_bytes(pickle.dumps(Evil()))
    with pytest.raises(index_io.IndexIntegrityError) as exc:
        index_io.load_faiss(str(idx), emb)
    assert '不允许的类型' in str(exc.value)


def test_file_lock_timeout_and_stale_recovery(tmp_path):
    lock_path = tmp_path / '.index.lock'
    lock = index_io.FileLock(str(lock_path), timeout=0.15, poll=0.02)
    lock.acquire()
    try:
        with pytest.raises(index_io.IndexLockError) as exc:
            index_io.FileLock(str(lock_path), timeout=0.1, poll=0.02).acquire()
        assert '索引写锁被占用' in str(exc.value)
    finally:
        lock.release()
    assert not lock_path.exists()

    # 过期锁（持有者疑似崩溃）可被回收
    lock_path.write_text(json.dumps({'pid': 999999, 'token': 'old', 'owner': 'x',
                                     'acquired_at': time.time() - 7200}), encoding='utf-8')
    with index_io.FileLock(str(lock_path), timeout=0.5, poll=0.02, stale_after=60):
        pass
    assert not lock_path.exists()


def test_qdrant_full_build_failure_keeps_old_local_index(tmp_path, monkeypatch):
    qdir = tmp_path / 'qdrant_idx'
    emb = FakeEmbeddings()
    qdrant_index.update_qdrant_index(
        str(qdir), CORPUS_V1, emb, embed_model='fake', embed_provider='fake',
        domain_fn=domain_of, full=True)
    manifest_before = (qdir / 'index_manifest.json').read_bytes()

    def _boom(*a, **kw):
        raise RuntimeError('upsert failed (simulated)')

    monkeypatch.setattr(qdrant_index, '_upsert', _boom)
    with pytest.raises(RuntimeError):
        qdrant_index.update_qdrant_index(
            str(qdir), CORPUS_V2, emb, embed_model='fake', embed_provider='fake',
            domain_fn=domain_of, full=True)
    monkeypatch.undo()

    # 旧 manifest 与旧向量目录都保持可用
    assert (qdir / 'index_manifest.json').read_bytes() == manifest_before
    client = qdrant_index.open_client(str(qdir))
    try:
        manifest = json.loads(manifest_before.decode('utf-8'))
        assert qdrant_index.collection_count(client, manifest['collection']) == len(CORPUS_V1)
    finally:
        client.close()
    leftovers = [p.name for p in qdir.iterdir() if p.name.startswith('.qdrant_data_')]
    assert leftovers == []
