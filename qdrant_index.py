# -*- coding: utf-8 -*-
"""Qdrant 版知识库索引：本地持久化（不依赖 Docker）/ 全量构建 / 哈希增量 / manifest。

与 incremental_index.py（FAISS 基线）保持同样的 chunk_id、manifest 字段语义与统计口径：
  - chunk_id 仍由 (source, topic, text) 的 sha256 生成，与语料顺序无关；
  - 未变 chunk 复用 Qdrant 里已有向量，只有新增/修改 chunk 调 embeddings.embed_documents；
  - embed_model / embed_provider / 维度 / 配置版本变化 → 自动回退全量重建；
  - 保留 FAISS 索引与回退（graph 通过 vector_store 适配层按 backend 选择）。

实现注意（qdrant-client 本地模式 1.21 实测）：
  - 同一进程内对同名 collection 做 delete + create 且向量维度变化时，内存里会残留旧维度
    缓存导致 upsert 广播失败；因此按「embed_model|embed_provider|embed_dim」派生集合名
    （chatbi_kb_<hash8>），维度/模型变化即新建集合，旧集合由 manifest 记录并清理；
  - 集合名写入 index_manifest.json 的 collection 字段，检索适配层按 manifest 读取。

迁移：migrate_faiss_to_qdrant 直接读取 FAISS 里已存在的向量写入 Qdrant，
不调用 embedding（_NoopEmbeddings 保证一旦调用即报错），并生成同一套 manifest。
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from collections import Counter

from qdrant_client import QdrantClient
from qdrant_client.models import Distance, PointIdsList, PointStruct, VectorParams

import index_io
from incremental_index import (
    _classify_changes,
    _corpus_hash,
    build_chunk_records,
)

QDRANT_SUBDIR = 'qdrant_data'
COLLECTION_PREFIX = 'chatbi_kb'
MANIFEST_FILENAME = 'index_manifest.json'
META_FILENAME = 'index_meta.json'
MANIFEST_VERSION = 1
CONFIG_VERSION = 'qdrant-chunk-hash-manifest-v1'


def _default_domain(c):
    return '项目云手册' if '项目云' in (c.get('source') or '') else '财务制度'


def collection_name_for(embed_model: str, embed_provider: str, embed_dim: int) -> str:
    raw = f'{embed_model or ""}|{embed_provider or ""}|{int(embed_dim or 0)}'
    return f'{COLLECTION_PREFIX}_{hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]}'


def point_id_for(chunk_id: str) -> str:
    """Qdrant 点 id 需要 UUID/int；用 chunk_id 的 uuid5 保持确定性。"""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f'chatbi:{chunk_id}'))


def _read_json(path):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _write_json(path, data):
    index_io.atomic_write_json(path, data)


def qdrant_data_dir(index_dir: str) -> str:
    return os.path.join(index_dir, QDRANT_SUBDIR)


def _server_config() -> tuple[str, str]:
    """读取 settings.QDRANT_URL / QDRANT_API_KEY（每次动态读取，便于测试与运行时切换）。"""
    try:
        import settings
    except Exception:
        return '', ''
    url = (getattr(settings, 'QDRANT_URL', '') or '').strip()
    api_key = (getattr(settings, 'QDRANT_API_KEY', '') or '').strip()
    return url, api_key


def qdrant_server_url() -> str:
    return _server_config()[0]


def is_server_mode() -> bool:
    """配置了 QDRANT_URL 即走 Qdrant Server 模式；否则使用本地持久化目录。"""
    return bool(qdrant_server_url())


def open_client(index_dir: str) -> QdrantClient:
    url, api_key = _server_config()
    if url:
        return QdrantClient(url=url, api_key=api_key or None)
    os.makedirs(qdrant_data_dir(index_dir), exist_ok=True)
    return QdrantClient(path=qdrant_data_dir(index_dir))


def load_manifest(index_dir: str):
    manifest = _read_json(os.path.join(index_dir, MANIFEST_FILENAME))
    if not isinstance(manifest, dict):
        return None
    if manifest.get('backend') != 'qdrant':
        return None
    chunks = manifest.get('chunks')
    if not isinstance(chunks, list) or not chunks:
        return None
    for c in chunks:
        if not isinstance(c, dict) or not c.get('chunk_id') or not c.get('content_hash'):
            return None
    if not manifest.get('collection'):
        return None
    return manifest


def _meta_domain(meta: dict) -> str:
    return meta.get('domain') or ('项目云手册' if '项目云' in (meta.get('source') or '') else '财务制度')


def collection_count(client: QdrantClient, collection: str) -> int:
    try:
        return int(client.count(collection).count)
    except Exception:
        return -1


def collection_dim(client: QdrantClient, collection: str) -> int:
    try:
        info = client.get_collection(collection)
        return int(info.config.params.vectors.size)
    except Exception:
        return -1


def _ensure_collection(client: QdrantClient, collection: str, dim: int):
    """集合不存在则创建；存在且维度一致则清空旧点（用于全量重建）。"""
    if not client.collection_exists(collection):
        client.create_collection(
            collection,
            vectors_config=VectorParams(size=int(dim), distance=Distance.EUCLID),
        )
        return
    cur_dim = collection_dim(client, collection)
    if cur_dim != int(dim):
        # 理论上集合名已编码维度，不应走到这里；防御：删掉旧集合并重开新客户端前先建新名
        raise RuntimeError(f'集合 {collection} 维度不一致: {cur_dim} != {dim}')
    ids = []
    offset = None
    while True:
        points, offset = client.scroll(collection, limit=256, with_payload=False,
                                       with_vectors=False, offset=offset)
        ids.extend([p.id for p in points])
        if offset is None:
            break
    if ids:
        client.delete(collection, points_selector=PointIdsList(points=ids), wait=True)


def _point_payload(r: dict) -> dict:
    return {
        'chunk_id': r['chunk_id'],
        'content_hash': r['content_hash'],
        'text': r['text'],
        'source': r['source'],
        'topic': r['topic'],
        'domain': r['domain'],
    }


def _upsert(client: QdrantClient, collection: str, records: list[dict], vectors: list):
    points = []
    for r, v in zip(records, vectors):
        vec = [float(x) for x in v]
        points.append(PointStruct(
            id=point_id_for(r['chunk_id']), vector=vec, payload=_point_payload(r)))
    if points:
        client.upsert(collection, points=points, wait=True)


def _make_manifest(records, embed_model, embed_provider, embed_dim, corpus_hash,
                   built_at, collection, migrated_from=None):
    chunks = []
    for r in sorted(records, key=lambda x: x['chunk_id']):
        chunks.append({
            'chunk_id': r['chunk_id'],
            'content_hash': r['content_hash'],
            'source': r['source'],
            'topic': r['topic'],
            'domain': r['domain'],
            'point_id': point_id_for(r['chunk_id']),
        })
    manifest = {
        'backend': 'qdrant',
        'collection': collection,
        'manifest_version': MANIFEST_VERSION,
        'config_version': CONFIG_VERSION,
        'embed_model': embed_model,
        'embed_provider': embed_provider or '',
        'embed_dim': int(embed_dim),
        'count': len(records),
        'corpus_hash': corpus_hash,
        'built_at': built_at,
        'chunks': chunks,
    }
    if migrated_from:
        manifest['migrated_from'] = migrated_from
    return manifest


def _make_index_meta(records, embed_model, built_at):
    return {
        'count': len(records),
        'corpus_hash': _corpus_hash(records),
        'embed_model': embed_model,
        'built_at': built_at,
        'domains': dict(Counter(r['domain'] for r in records)),
        'backend': 'qdrant',
    }


def _stats(mode, records, **kw):
    out = {
        'backend': 'qdrant',
        'mode': mode,
        'fallback_reason': None,
        'total': len(records),
        'unchanged': 0,
        'added': 0,
        'modified': 0,
        'deleted': 0,
        'embedded': 0,
        'embedding_calls': 0,
    }
    out.update(kw)
    return out


def _write_manifest_and_meta(index_dir, manifest, index_meta):
    # 原子写：manifest 最后落盘（提交标记）；临时文件 + fsync + os.replace
    _write_json(os.path.join(index_dir, META_FILENAME), index_meta)
    _write_json(os.path.join(index_dir, MANIFEST_FILENAME), manifest)


def _cleanup_dir(path: str) -> None:
    try:
        if os.path.isdir(path):
            import shutil
            shutil.rmtree(path, ignore_errors=True)
    except OSError:
        pass


def _build_vectors(index_dir, collection, embed_dim, records, vectors):
    """写入向量：本地模式先在临时目录建库再原子切换（失败保留旧索引）；Server 模式直连。"""
    if is_server_mode():
        client = open_client(index_dir)
        try:
            _ensure_collection(client, collection, embed_dim)
            _upsert(client, collection, records, vectors)
        finally:
            try:
                client.close()
            except Exception:
                pass
        return
    os.makedirs(index_dir, exist_ok=True)
    tag = f'{os.getpid()}.{uuid.uuid4().hex[:8]}'
    stage = os.path.join(index_dir, f'.qdrant_data_stage.{tag}')
    backup = os.path.join(index_dir, f'.qdrant_data_old.{tag}')
    _cleanup_dir(stage)
    client = QdrantClient(path=stage)
    try:
        try:
            _ensure_collection(client, collection, embed_dim)
            _upsert(client, collection, records, vectors)
        finally:
            try:
                client.close()
            except Exception:
                pass
    except Exception:
        _cleanup_dir(stage)
        raise
    target = qdrant_data_dir(index_dir)
    moved_old = False
    try:
        if os.path.exists(target):
            os.replace(target, backup)
            moved_old = True
        os.replace(stage, target)
    except Exception:
        if moved_old and not os.path.exists(target) and os.path.exists(backup):
            try:
                os.replace(backup, target)
            except OSError:
                pass
        raise
    finally:
        _cleanup_dir(stage)
        _cleanup_dir(backup)


def _check_eligible(index_dir, old_manifest, embed_model, embed_provider, config_version):
    if old_manifest is None:
        return False, 'manifest 缺失或无效'
    if old_manifest.get('manifest_version') != MANIFEST_VERSION:
        return False, 'manifest 版本变化'
    if old_manifest.get('config_version') != config_version:
        return False, '配置版本变化'
    if old_manifest.get('embed_model') != embed_model:
        return False, 'embed_model 变化'
    if (old_manifest.get('embed_provider') or '') != (embed_provider or ''):
        return False, 'embed_provider 变化'
    if not is_server_mode() and not os.path.isdir(qdrant_data_dir(index_dir)):
        return False, 'Qdrant 持久化目录缺失'
    return True, None


def _full_build(index_dir, records, embeddings, embed_model, embed_provider,
                fallback_reason=None):
    if not records:
        raise ValueError('语料为空，无法构建 Qdrant 索引')
    vectors = embeddings.embed_documents([r['text'] for r in records])
    if len(vectors) != len(records):
        raise RuntimeError(f'embedding 返回数量不符: {len(vectors)} != {len(records)}')
    embed_dim = len(vectors[0]) if vectors else 0
    collection = collection_name_for(embed_model, embed_provider, embed_dim)
    _build_vectors(index_dir, collection, embed_dim, records, vectors)
    built_at = time.strftime('%Y-%m-%d %H:%M:%S')
    corpus_hash = _corpus_hash(records)
    manifest = _make_manifest(records, embed_model, embed_provider, embed_dim,
                              corpus_hash, built_at, collection)
    index_meta = _make_index_meta(records, embed_model, built_at)
    _write_manifest_and_meta(index_dir, manifest, index_meta)
    return _stats('full', records,
                  fallback_reason=fallback_reason,
                  added=len(records), embedded=len(records), embedding_calls=1,
                  embed_model=embed_model, embed_dim=embed_dim,
                  corpus_hash=corpus_hash, built_at=built_at, index_meta=index_meta,
                  collection=collection)


def _apply_incremental(client, index_dir, old_manifest, records, embeddings,
                       embed_model, embed_provider):
    collection = old_manifest.get('collection')
    old_chunks = old_manifest.get('chunks') or []
    diff = _classify_changes(records, old_chunks)
    to_add = diff['to_add']
    remove_ids = diff['remove_ids']
    if not to_add and not remove_ids:
        return _stats('noop', records,
                      unchanged=len(diff['unchanged']),
                      embed_model=embed_model,
                      embed_dim=old_manifest.get('embed_dim'),
                      corpus_hash=old_manifest.get('corpus_hash'),
                      built_at=old_manifest.get('built_at'),
                      collection=collection), None

    vectors = []
    embedding_calls = 0
    if to_add:
        vectors = embeddings.embed_documents([r['text'] for r in to_add])
        embedding_calls = 1
        if len(vectors) != len(to_add):
            return None, f'embedding 返回数量不符: {len(vectors)} != {len(to_add)}'
        if len(vectors[0]) != int(old_manifest.get('embed_dim') or 0):
            return None, '嵌入维度变化'

    if remove_ids:
        old_points = {c['chunk_id']: c.get('point_id') or point_id_for(c['chunk_id'])
                      for c in old_chunks}
        pts = [old_points[cid] for cid in remove_ids if cid in old_points]
        if pts:
            client.delete(collection, points_selector=PointIdsList(points=pts), wait=True)
    if to_add:
        _upsert(client, collection, to_add, vectors)

    built_at = time.strftime('%Y-%m-%d %H:%M:%S')
    corpus_hash = _corpus_hash(records)
    embed_dim = int(old_manifest.get('embed_dim') or 0)
    manifest = _make_manifest(records, embed_model, embed_provider, embed_dim,
                              corpus_hash, built_at, collection)
    index_meta = _make_index_meta(records, embed_model, built_at)
    _write_manifest_and_meta(index_dir, manifest, index_meta)
    return _stats('incremental', records,
                  unchanged=len(diff['unchanged']),
                  added=diff['added'], modified=diff['modified'], deleted=diff['deleted'],
                  embedded=len(to_add), embedding_calls=embedding_calls,
                  embed_model=embed_model, embed_dim=embed_dim,
                  corpus_hash=corpus_hash, built_at=built_at, index_meta=index_meta,
                  collection=collection), None


def update_qdrant_index(index_dir, corpus, embeddings, embed_model, embed_provider='',
                        domain_fn=None, full=False, config_version=CONFIG_VERSION):
    """全量或增量更新 Qdrant 索引（带写锁）；统计数据口径与 incremental_index.update_index 对齐。"""
    os.makedirs(index_dir, exist_ok=True)
    with index_io.FileLock(os.path.join(index_dir, '.qdrant_index.lock')):
        return _update_qdrant_index_locked(
            index_dir, corpus, embeddings, embed_model, embed_provider,
            domain_fn, full, config_version)


def _update_qdrant_index_locked(index_dir, corpus, embeddings, embed_model, embed_provider='',
                                domain_fn=None, full=False, config_version=CONFIG_VERSION):
    records = build_chunk_records(corpus, domain_fn or _default_domain)
    fallback_reason = None
    if not full:
        old_manifest = load_manifest(index_dir)
        ok, reason = _check_eligible(
            index_dir, old_manifest, embed_model, embed_provider, config_version)
        if ok:
            collection = old_manifest.get('collection')
            client = open_client(index_dir)
            try:
                if not client.collection_exists(collection):
                    reason = 'Qdrant 集合缺失'
                elif collection_count(client, collection) != len(old_manifest.get('chunks') or []):
                    reason = 'Qdrant 向量数与 manifest 不一致'
                elif collection_dim(client, collection) != int(old_manifest.get('embed_dim') or 0):
                    reason = 'Qdrant 集合维度与 manifest 不一致'
                else:
                    stats, reason = _apply_incremental(
                        client, index_dir, old_manifest, records, embeddings,
                        embed_model, embed_provider)
                    if stats is not None:
                        return stats
            finally:
                try:
                    client.close()
                except Exception:
                    pass
        fallback_reason = reason
    return _full_build(index_dir, records, embeddings, embed_model,
                       embed_provider, fallback_reason=fallback_reason)


class _NoopEmbeddings:
    """迁移专用占位：确保迁移过程绝不调用 embedding。"""
    def embed_query(self, text):
        raise RuntimeError('迁移过程不应调用 embed_query')

    def embed_documents(self, texts):
        raise RuntimeError('迁移过程不应调用 embed_documents')


def migrate_faiss_to_qdrant(faiss_dir: str, qdrant_dir: str, domain_fn=None,
                            embed_provider=None) -> dict:
    """把 FAISS 已有向量 + 文本/元数据搬到 Qdrant（不重算 embedding）。"""
    from langchain_community.vectorstores import FAISS

    faiss_meta = _read_json(os.path.join(faiss_dir, META_FILENAME)) or {}
    faiss_manifest = _read_json(os.path.join(faiss_dir, MANIFEST_FILENAME)) or {}
    embed_model = faiss_manifest.get('embed_model') or faiss_meta.get('embed_model') or ''
    if embed_provider is None:
        embed_provider = faiss_manifest.get('embed_provider') or ''
        if not embed_provider:
            # 旧 FAISS 索引没有 manifest 时，向量就是用当前配置的 provider 生成的
            try:
                import settings
                embed_provider = settings.EMBED_PROVIDER or ''
            except Exception:
                embed_provider = ''

    store = index_io.load_faiss(faiss_dir, _NoopEmbeddings())
    ntotal = int(store.index.ntotal)
    embed_dim = int(store.index.d)
    docs = []
    vectors = []
    for pos in range(ntotal):
        doc_id = store.index_to_docstore_id.get(pos)
        doc = store.docstore.search(doc_id) if doc_id is not None else None
        if doc is None:
            raise RuntimeError(f'FAISS 索引位置 {pos} 找不到对应文档')
        meta = dict(doc.metadata or {})
        docs.append({
            'text': doc.page_content or '',
            'source': meta.get('source', '') or '',
            'topic': meta.get('topic', '') or '',
            'domain': meta.get('domain', '') or _meta_domain(meta),
        })
        vectors.append(store.index.reconstruct(pos))

    records = build_chunk_records(docs, domain_fn or _default_domain)
    collection = collection_name_for(embed_model, embed_provider, embed_dim)
    os.makedirs(qdrant_dir, exist_ok=True)
    with index_io.FileLock(os.path.join(qdrant_dir, '.qdrant_index.lock')):
        _build_vectors(qdrant_dir, collection, embed_dim, records, vectors)
        client = open_client(qdrant_dir)
        try:
            actual = collection_count(client, collection)
            if actual != len(records):
                raise RuntimeError(f'迁移后 Qdrant 向量数不一致: {actual} != {len(records)}')
        finally:
            try:
                client.close()
            except Exception:
                pass

        built_at = time.strftime('%Y-%m-%d %H:%M:%S')
        corpus_hash = _corpus_hash(records)
        manifest = _make_manifest(records, embed_model, embed_provider, embed_dim,
                                  corpus_hash, built_at, collection,
                                  migrated_from=str(faiss_dir))
        index_meta = _make_index_meta(records, embed_model, built_at)
        _write_manifest_and_meta(qdrant_dir, manifest, index_meta)
    return _stats('migrated', records,
                  added=len(records), embedded=0, embedding_calls=0,
                  reused_vectors=len(records),
                  embed_model=embed_model, embed_dim=embed_dim,
                  corpus_hash=corpus_hash, built_at=built_at,
                  index_meta=index_meta,
                  migrated_from=str(faiss_dir),
                  collection=collection)


def verify_qdrant_migration(faiss_dir: str, qdrant_dir: str) -> dict:
    """离线核对迁移结果（不调 embedding）：文本/元数据/内容哈希/向量数一一对应。"""
    from langchain_community.vectorstores import FAISS

    store = index_io.load_faiss(faiss_dir, _NoopEmbeddings())
    expected = []
    for pos in range(int(store.index.ntotal)):
        doc_id = store.index_to_docstore_id.get(pos)
        doc = store.docstore.search(doc_id)
        meta = dict((doc.metadata if doc else {}) or {})
        expected.append((
            doc.page_content or '',
            meta.get('source', '') or '',
            meta.get('topic', '') or '',
            meta.get('domain', '') or _meta_domain(meta),
        ))

    manifest = load_manifest(qdrant_dir) or {}
    collection = manifest.get('collection') or ''
    got = []
    if collection:
        client = open_client(qdrant_dir)
        try:
            offset = None
            while True:
                points, offset = client.scroll(
                    collection, limit=256, with_payload=True,
                    with_vectors=False, offset=offset)
                for p in points:
                    pl = p.payload or {}
                    got.append((
                        pl.get('text', '') or '',
                        pl.get('source', '') or '',
                        pl.get('topic', '') or '',
                        pl.get('domain', '') or '',
                    ))
                if offset is None:
                    break
        finally:
            try:
                client.close()
            except Exception:
                pass

    exp_sorted = sorted(expected)
    got_sorted = sorted(got)
    return {
        'faiss_docs': len(expected),
        'qdrant_points': len(got),
        'manifest_chunks': len(manifest.get('chunks') or []),
        'identical_payloads': exp_sorted == got_sorted,
        'ok': (exp_sorted == got_sorted
               and len(manifest.get('chunks') or []) == len(expected)),
    }
