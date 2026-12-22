# -*- coding: utf-8 -*-
"""Qdrant Server 模式（settings.QDRANT_URL）单测：客户端选择、就绪判断、update_kb 备份/回滚护栏。"""
import importlib.util
import json
from pathlib import Path

import pytest
from langchain_core.embeddings import Embeddings

import qdrant_index
import settings
import vector_store

ROOT = Path(__file__).resolve().parents[1]


def _load_update_kb():
    spec = importlib.util.spec_from_file_location(
        'update_kb_server_mode_test', ROOT / 'scripts' / 'update_kb.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


UKB = _load_update_kb()

CORPUS = [
    {'text': '对甲签证采用三方确认：甲方、乙方、监理方共同确认合同外工程量增减。', 'source': '57号口径', 'topic': '签证'},
    {'text': '付款核心原则是先票后付；借款、水电费可预付。', 'source': '50号调研', 'topic': '付款'},
]


class FakeEmbeddings(Embeddings):
    def __init__(self, dim=4):
        self.dim = dim

    def _vec(self, text):
        return [float((sum(map(ord, text)) + i) % 7 + 1) / 10.0 for i in range(self.dim)]

    def embed_documents(self, texts):
        return [self._vec(t) for t in texts]

    def embed_query(self, text):
        return self._vec(text)


class _FakePoint:
    def __init__(self, id, payload, vector=None):
        self.id = id
        self.payload = payload
        self.vector = vector


class _ScoredPoint:
    def __init__(self, payload, score):
        self.payload = payload
        self.score = score


class FakeQdrantClient:
    """最小 QdrantClient 替身：记录构造参数并模拟集合读写，不触网。"""

    collections = {}
    instances = []

    def __init__(self, *args, **kwargs):
        self.init_args = args
        self.init_kwargs = kwargs
        self.closed = False
        self.snapshot_calls = []
        FakeQdrantClient.instances.append(self)

    @classmethod
    def reset(cls):
        cls.collections = {}
        cls.instances = []

    def close(self):
        self.closed = True

    def collection_exists(self, collection):
        return collection in self.collections

    def create_collection(self, collection, vectors_config=None, **kwargs):
        dim = int(getattr(vectors_config, 'size', 0) or 0)
        self.collections[collection] = {'dim': dim, 'points': {}}

    def get_collection(self, collection):
        dim = self.collections[collection]['dim']

        class _Vectors:
            size = dim

        class _Params:
            vectors = _Vectors()

        class _Config:
            params = _Params()

        class _Info:
            config = _Config()

        return _Info()

    def upsert(self, collection, points=None, wait=True):
        store = self.collections.setdefault(collection, {'dim': 0, 'points': {}})
        for p in points or []:
            store['points'][str(p.id)] = p

    def delete(self, collection, points_selector=None, wait=True):
        ids = getattr(points_selector, 'points', None) or []
        store = self.collections.get(collection)
        if store:
            for pid in ids:
                store['points'].pop(str(pid), None)

    def scroll(self, collection, limit=256, with_payload=False, with_vectors=False, offset=None):
        store = self.collections.get(collection)
        if not store:
            return [], None
        points = list(store['points'].values())
        start = int(offset or 0)
        end = start + int(limit)
        return points[start:end], (end if end < len(points) else None)

    def count(self, collection):
        store = self.collections.get(collection)

        class _Resp:
            count = len(store['points']) if store else 0

        return _Resp()

    def query_points(self, collection, query=None, limit=4, with_payload=True, **kwargs):
        store = self.collections.get(collection) or {'points': {}}
        points = list(store['points'].values())[:int(limit)]
        scored = [_ScoredPoint(getattr(p, 'payload', {}) or {}, float(len(points) - i))
                  for i, p in enumerate(points)]

        class _Resp:
            points = scored

        return _Resp()

    def create_snapshot(self, collection_name, wait=True, **kwargs):
        self.snapshot_calls.append(collection_name)

        class _Snap:
            name = f'{collection_name}-snapshot-test'

        return _Snap()


@pytest.fixture(autouse=True)
def _reset_fake_qdrant():
    FakeQdrantClient.reset()
    yield
    FakeQdrantClient.reset()


def _write_manifest(qdir, collection='chatbi_kb_srv'):
    qdir.mkdir(parents=True, exist_ok=True)
    (qdir / 'index_manifest.json').write_text(json.dumps({
        'backend': 'qdrant',
        'collection': collection,
        'manifest_version': qdrant_index.MANIFEST_VERSION,
        'config_version': qdrant_index.CONFIG_VERSION,
        'embed_model': 'fake-model',
        'embed_provider': 'fake',
        'embed_dim': 4,
        'count': 1,
        'corpus_hash': 'h',
        'built_at': '2026-01-01 00:00:00',
        'chunks': [{
            'chunk_id': 'chk_1', 'content_hash': 'h1', 'source': '57号口径',
            'topic': '签证', 'domain': '财务制度', 'point_id': 'p1',
        }],
    }, ensure_ascii=False), encoding='utf-8')
    (qdir / 'index_meta.json').write_text('{}', encoding='utf-8')


def test_open_client_selects_server_url_or_local_path(monkeypatch, tmp_path):
    created = []

    class Recorder:
        def __init__(self, **kwargs):
            created.append(kwargs)

        def close(self):
            pass

    monkeypatch.setattr(qdrant_index, 'QdrantClient', Recorder)
    idx = tmp_path / 'qdrant_idx'

    monkeypatch.setattr(settings, 'QDRANT_URL', 'http://qdrant:6333')
    monkeypatch.setattr(settings, 'QDRANT_API_KEY', 'secret-key')
    qdrant_index.open_client(str(idx))
    assert created[-1] == {'url': 'http://qdrant:6333', 'api_key': 'secret-key'}
    assert not (idx / 'qdrant_data').exists()  # Server 模式不创建本地持久化目录

    monkeypatch.setattr(settings, 'QDRANT_API_KEY', '')
    qdrant_index.open_client(str(idx))
    assert created[-1] == {'url': 'http://qdrant:6333', 'api_key': None}

    monkeypatch.setattr(settings, 'QDRANT_URL', '')
    qdrant_index.open_client(str(idx))
    assert created[-1] == {'path': str(idx / 'qdrant_data')}
    assert (idx / 'qdrant_data').is_dir()


def test_vector_store_server_mode_readiness_and_client(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, 'QDRANT_URL', 'http://qdrant:6333')
    monkeypatch.setattr(settings, 'QDRANT_API_KEY', 'k')
    monkeypatch.setattr(qdrant_index, 'QdrantClient', FakeQdrantClient)

    idx = tmp_path / 'qdrant_idx'
    fdir = tmp_path / 'faiss'
    _write_manifest(idx)
    assert not (idx / 'qdrant_data').exists()

    # Server 模式：只有 manifest、无本地 qdrant_data 也应就绪，auto 优先 Qdrant
    assert vector_store.qdrant_index_ready(str(idx)) is True
    assert vector_store.resolve_backend(str(fdir), str(idx), backend='auto') == 'qdrant'

    FakeQdrantClient.collections['chatbi_kb_srv'] = {
        'dim': 4,
        'points': {'p1': _FakePoint('p1', {
            'text': '付款核心原则是先票后付。', 'source': '50号调研',
            'topic': '付款', 'domain': '财务制度'}, [0.1, 0.1, 0.1, 0.1])},
    }
    store = vector_store.load_store(
        str(fdir), FakeEmbeddings(), qdrant_dir=str(idx), backend='qdrant')
    assert isinstance(store, vector_store.QdrantVectorStore)
    assert store.client.init_kwargs == {'url': 'http://qdrant:6333', 'api_key': 'k'}
    assert 'path' not in store.client.init_kwargs
    docs = store.similarity_search('先票后付', k=2)
    assert docs and docs[0].metadata['topic'] == '付款'
    store.close()
    assert store.client.closed is True

    # 本地模式：没有 qdrant_data 则不就绪；有则本地 path 连接
    monkeypatch.setattr(settings, 'QDRANT_URL', '')
    assert vector_store.qdrant_index_ready(str(idx)) is False
    (idx / 'qdrant_data').mkdir()
    assert vector_store.qdrant_index_ready(str(idx)) is True
    local_store = vector_store.QdrantVectorStore(str(idx), FakeEmbeddings())
    assert local_store.client.init_kwargs == {'path': str(idx / 'qdrant_data')}
    local_store.close()


def test_update_qdrant_index_server_mode_full_and_incremental(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, 'QDRANT_URL', 'http://qdrant:6333')
    monkeypatch.setattr(settings, 'QDRANT_API_KEY', '')
    monkeypatch.setattr(qdrant_index, 'QdrantClient', FakeQdrantClient)

    qdir = tmp_path / 'q'
    emb = FakeEmbeddings()
    stats = qdrant_index.update_qdrant_index(
        str(qdir), CORPUS, emb, embed_model='fake-model', embed_provider='fake', full=True)
    assert stats['mode'] == 'full' and stats['backend'] == 'qdrant'
    # 只写本地 manifest/meta 元数据，不创建本地 qdrant_data
    assert (qdir / 'index_manifest.json').exists()
    assert (qdir / 'index_meta.json').exists()
    assert not (qdir / 'qdrant_data').exists()
    assert qdrant_index.open_client(str(qdir)).init_kwargs.get('url') == 'http://qdrant:6333'

    # 增量 noop 在 Server 模式下也应命中（不因缺本地 qdrant_data 回退全量）
    stats2 = qdrant_index.update_qdrant_index(
        str(qdir), CORPUS, emb, embed_model='fake-model', embed_provider='fake')
    assert stats2['mode'] == 'noop'
    assert stats2['fallback_reason'] is None

    # 本测试中所有客户端均以 url 连接，绝不使用本地 path
    assert FakeQdrantClient.instances
    for inst in FakeQdrantClient.instances:
        assert inst.init_kwargs.get('url') == 'http://qdrant:6333'
        assert 'path' not in inst.init_kwargs


def test_update_kb_server_mode_backup_and_restore_guard(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(settings, 'QDRANT_URL', 'http://qdrant:6333')
    monkeypatch.setattr(settings, 'QDRANT_API_KEY', 'secret')
    monkeypatch.setattr(qdrant_index, 'QdrantClient', FakeQdrantClient)

    idx = tmp_path / 'qdrant_idx'
    stale = idx / 'qdrant_data' / 'stale'
    stale.mkdir(parents=True)
    (stale / 'old.bin').write_bytes(b'stale')
    _write_manifest(idx)

    bdir = UKB.create_backup(str(idx), 'qdrant', reason='test')
    assert bdir
    bpath = Path(bdir)
    assert (bpath / 'index_manifest.json').exists()
    assert not (bpath / 'qdrant_data').exists()  # 不复制本地过期 qdrant_data
    meta = json.loads((bpath / 'backup_meta.json').read_text(encoding='utf-8'))
    assert meta['server_mode'] is True
    assert meta['local_data_backed_up'] is False
    assert meta['qdrant_snapshot'] == {
        'collection': 'chatbi_kb_srv', 'name': 'chatbi_kb_srv-snapshot-test'}

    # 回滚被显式拒绝，且不会删除/覆盖本地目录或 manifest
    with pytest.raises(RuntimeError) as ei:
        UKB.restore_backup(str(idx), bdir)
    msg = str(ei.value)
    assert '快照' in msg or 'snapshot' in msg.lower()
    assert (stale / 'old.bin').read_bytes() == b'stale'
    assert (idx / 'index_manifest.json').exists()

    rc = UKB.main(['--backend', 'qdrant', '--rollback', 'latest',
                   '--faiss-dir', str(tmp_path / 'faiss'), '--qdrant-dir', str(idx)],
                  embeddings=FakeEmbeddings())
    assert rc == 2
    assert '回滚失败' in capsys.readouterr().err


def test_update_kb_refuses_local_qdrant_backup_restore_in_server_mode(monkeypatch, tmp_path):
    idx = tmp_path / 'qdrant_idx'
    local_data = idx / 'qdrant_data' / 'coll'
    local_data.mkdir(parents=True)
    (local_data / 'data.bin').write_bytes(b'v1')
    _write_manifest(idx)

    # 本地模式下创建的真实目录备份
    monkeypatch.setattr(settings, 'QDRANT_URL', '')
    bdir = UKB.create_backup(str(idx), 'qdrant', reason='local')
    assert bdir and (Path(bdir) / 'qdrant_data').exists()

    # 切到 Server 模式后，旧本地目录备份也不能用于回滚（避免假装恢复服务端）
    monkeypatch.setattr(settings, 'QDRANT_URL', 'http://qdrant:6333')
    with pytest.raises(RuntimeError):
        UKB.restore_backup(str(idx), bdir)
    assert (local_data / 'data.bin').read_bytes() == b'v1'
    assert (idx / 'index_manifest.json').exists()
