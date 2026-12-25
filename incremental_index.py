# -*- coding: utf-8 -*-
"""基于 per-chunk 哈希 + manifest 的增量 FAISS 索引更新。

设计要点：
- chunk_id 由 (source, topic, text) 的 sha256 生成，与语料在列表中的位置/下标无关；
  完全相同的三元组重复出现时按出现次序追加 _2/_3 后缀保证唯一。
- manifest（index_manifest.json）保存每个 chunk 的 chunk_id / content_hash / source /
  topic / domain / faiss_id，以及 embed_model / embed_provider / embed_dim /
  config_version；检索加载仍只依赖 index.faiss + index.pkl + index_meta.json。
- 增量更新只对新增/修改的 chunk 调用 embeddings.embed_documents；未变 chunk 复用
  FAISS 中已有向量；被删除的 chunk 通过 store.delete 移除。
- embed_model / embed_provider / 维度 / 配置版本变化、manifest 缺失或与索引不一致时
  自动回退全量重建。
"""
import hashlib
import json
import os
import time
from collections import Counter, defaultdict

from langchain_community.vectorstores import FAISS

import index_io

MANIFEST_FILENAME = 'index_manifest.json'
META_FILENAME = 'index_meta.json'
MANIFEST_VERSION = 1
CONFIG_VERSION = 'chunk-hash-manifest-v1'


def sha256_hex(text):
    return hashlib.sha256((text or '').encode('utf-8')).hexdigest()


def chunk_id_for(text, source, topic, occurrence=0):
    """由 (source, topic, text) 生成确定性 chunk_id；同三元组重复时按出现次序编号。"""
    raw = f"{source or ''}\x1f{topic or ''}\x1f{text or ''}"
    base = 'chk_' + sha256_hex(raw)[:16]
    return base if occurrence == 0 else f'{base}_{occurrence + 1}'


def _default_domain(c):
    return '项目云手册' if '项目云' in (c.get('source') or '') else '财务制度'


def build_chunk_records(corpus, domain_fn=None):
    """把语料规范化为带稳定 chunk_id / 内容哈希的 chunk 记录列表（保持语料原顺序）。"""
    if domain_fn is None:
        domain_fn = _default_domain
    seen = {}
    records = []
    for c in corpus:
        text = c.get('text') or ''
        source = c.get('source') or ''
        topic = c.get('topic') or ''
        key = (source, topic, text)
        occurrence = seen.get(key, 0)
        seen[key] = occurrence + 1
        records.append({
            'chunk_id': chunk_id_for(text, source, topic, occurrence),
            'content_hash': sha256_hex(text),
            'text': text,
            'source': source,
            'topic': topic,
            'domain': domain_fn(c),
        })
    return records


def _read_json(path):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _write_json(path, data):
    index_io.atomic_write_json(path, data)


def load_manifest(index_dir):
    manifest = _read_json(os.path.join(index_dir, MANIFEST_FILENAME))
    if not isinstance(manifest, dict):
        return None
    chunks = manifest.get('chunks')
    if not isinstance(chunks, list):
        return None
    for c in chunks:
        if not isinstance(c, dict) or not c.get('chunk_id') or not c.get('content_hash'):
            return None
    return manifest


def _corpus_hash(records):
    # 与历史 build_index.py / preflight.py 口径保持一致：按语料顺序拼接 text 后取 sha256 前 16 位
    return hashlib.sha256(''.join(r['text'] for r in records).encode('utf-8')).hexdigest()[:16]


def _make_index_meta(records, embed_model, built_at):
    return {
        'count': len(records),
        'corpus_hash': _corpus_hash(records),
        'embed_model': embed_model,
        'built_at': built_at,
        'domains': dict(Counter(r['domain'] for r in records)),
    }


def _make_manifest(store, records, embed_model, embed_provider, embed_dim, corpus_hash, built_at):
    id_to_pos = {cid: pos for pos, cid in store.index_to_docstore_id.items()}
    chunks = []
    for r in sorted(records, key=lambda x: x['chunk_id']):
        pos = id_to_pos.get(r['chunk_id'])
        if pos is None:
            raise RuntimeError(f"chunk 未写入索引: {r['chunk_id']}")
        chunks.append({
            'chunk_id': r['chunk_id'],
            'content_hash': r['content_hash'],
            'source': r['source'],
            'topic': r['topic'],
            'domain': r['domain'],
            'faiss_id': int(pos),
        })
    return {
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


def _check_incremental_eligible(index_dir, old_manifest, embed_model, embed_provider, config_version):
    """判断旧索引是否可增量更新；返回 (ok, reason)。"""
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
    if not (os.path.exists(os.path.join(index_dir, 'index.faiss'))
            and os.path.exists(os.path.join(index_dir, 'index.pkl'))):
        return False, '索引文件缺失'
    return True, None


def _load_and_verify_store(index_dir, embeddings, old_manifest):
    """加载旧 FAISS 并校验其与 manifest 一致；不一致返回 (None, reason)。"""
    try:
        # 完整性校验（manifest.files sha256）+ 受限 Unpickler（禁止任意 pickle 类型）
        store = index_io.load_faiss(index_dir, embeddings, manifest=old_manifest)
    except Exception as e:
        return None, f'索引加载失败: {e}'
    chunks = old_manifest.get('chunks') or []
    dim = getattr(store.index, 'd', None)
    if dim != old_manifest.get('embed_dim'):
        return None, '索引维度与 manifest 不一致'
    if int(getattr(store.index, 'ntotal', -1)) != len(chunks):
        return None, '索引向量数与 manifest 不一致'
    mapping = store.index_to_docstore_id
    if set(mapping.keys()) != set(range(len(mapping))):
        return None, '索引位置映射不连续'
    doc_ids = set(mapping.values())
    if doc_ids != {c['chunk_id'] for c in chunks}:
        return None, '索引 docstore id 与 manifest 不一致'
    for c in chunks:
        doc = store.docstore.search(c['chunk_id'])
        if doc is None or sha256_hex(getattr(doc, 'page_content', '')) != c['content_hash']:
            return None, f"索引内容与 manifest 不一致: {c['chunk_id']}"
    return store, None


def _classify_changes(records, old_chunks):
    """对比新旧 chunk，区分 unchanged / added / modified / deleted。

    chunk_id 含内容哈希，文本修改会表现为「旧 id 删除 + 新 id 新增」；这里把
    同一 (source, topic) 下成对出现的删除+新增统计为 modified，便于观测。
    """
    old_by_id = {c['chunk_id']: c for c in old_chunks}
    rec_by_id = {r['chunk_id']: r for r in records}

    to_add = []
    unchanged = []
    for r in records:
        old = old_by_id.get(r['chunk_id'])
        if old is not None and old.get('content_hash') == r['content_hash']:
            unchanged.append(r)
        else:
            to_add.append(r)

    same_id_replaced = [r for r in to_add if r['chunk_id'] in old_by_id]
    new_only = [r for r in to_add if r['chunk_id'] not in old_by_id]
    old_only_ids = [cid for cid in old_by_id if cid not in rec_by_id]

    removed_by_slot = defaultdict(list)
    for cid in old_only_ids:
        c = old_by_id[cid]
        removed_by_slot[(c.get('source'), c.get('topic'))].append(cid)

    modified = len(same_id_replaced)
    added = 0
    for r in new_only:
        slot = (r['source'], r['topic'])
        if removed_by_slot.get(slot):
            removed_by_slot[slot].pop()
            modified += 1
        else:
            added += 1
    deleted = sum(len(v) for v in removed_by_slot.values())

    # 需要从索引移除的 id：纯删除 + 同 id 但内容变化（先删后加）
    remove_ids = list(old_only_ids) + [r['chunk_id'] for r in same_id_replaced]
    return {
        'unchanged': unchanged,
        'to_add': to_add,
        'remove_ids': remove_ids,
        'added': added,
        'modified': modified,
        'deleted': deleted,
    }


def _stats(mode, records, **kw):
    out = {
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


def _full_build(index_dir, records, embeddings, embed_model, embed_provider, config_version, fallback_reason=None):
    if not records:
        raise ValueError('语料为空，无法构建 FAISS 索引')
    texts = [r['text'] for r in records]
    ids = [r['chunk_id'] for r in records]
    metas = [{'source': r['source'], 'topic': r['topic'], 'domain': r['domain']} for r in records]
    vectors = embeddings.embed_documents(texts)
    if len(vectors) != len(texts):
        raise RuntimeError(f'embedding 返回数量不符: {len(vectors)} != {len(texts)}')
    embed_dim = len(vectors[0]) if vectors else 0
    store = FAISS.from_embeddings(list(zip(texts, vectors)), embeddings,
                                  metadatas=metas, ids=ids)
    built_at = time.strftime('%Y-%m-%d %H:%M:%S')
    corpus_hash = _corpus_hash(records)
    manifest = _make_manifest(store, records, embed_model, embed_provider,
                              embed_dim, corpus_hash, built_at)
    index_meta = _make_index_meta(records, embed_model, built_at)
    # 原子保存：临时目录写全 -> 记录文件哈希 -> 替换；失败保留旧索引
    manifest = index_io.save_faiss_atomic(store, index_dir, manifest, index_meta)
    return _stats('full', records,
                  fallback_reason=fallback_reason,
                  added=len(records),
                  embedded=len(records),
                  embedding_calls=1,
                  embed_model=embed_model,
                  embed_dim=embed_dim,
                  corpus_hash=corpus_hash,
                  built_at=built_at,
                  index_meta=index_meta)


def _apply_incremental(index_dir, store, old_manifest, records, embeddings,
                       embed_model, embed_provider, config_version):
    """在已加载的 store 上执行增量更新；返回 (stats, fallback_reason)。"""
    old_chunks = old_manifest.get('chunks') or []
    diff = _classify_changes(records, old_chunks)
    to_add = diff['to_add']
    remove_ids = diff['remove_ids']

    if not to_add and not remove_ids:
        return _stats('noop', records,
                      fallback_reason=None,
                      unchanged=len(diff['unchanged']),
                      embed_model=embed_model,
                      embed_dim=old_manifest.get('embed_dim'),
                      corpus_hash=old_manifest.get('corpus_hash'),
                      built_at=old_manifest.get('built_at')), None

    vectors = []
    embedding_calls = 0
    if to_add:
        vectors = embeddings.embed_documents([r['text'] for r in to_add])
        embedding_calls = 1
        if len(vectors) != len(to_add):
            return None, f'embedding 返回数量不符: {len(vectors)} != {len(to_add)}'
        if len(vectors[0]) != store.index.d:
            # 未改动索引文件，可直接放弃内存 store 回退全量
            return None, '嵌入维度变化'

    if remove_ids:
        store.delete(ids=remove_ids)
    if to_add:
        metas = [{'source': r['source'], 'topic': r['topic'], 'domain': r['domain']} for r in to_add]
        store.add_embeddings(
            list(zip([r['text'] for r in to_add], vectors)),
            metadatas=metas,
            ids=[r['chunk_id'] for r in to_add],
        )

    built_at = time.strftime('%Y-%m-%d %H:%M:%S')
    corpus_hash = _corpus_hash(records)
    embed_dim = getattr(store.index, 'd', 0)
    manifest = _make_manifest(store, records, embed_model, embed_provider,
                              embed_dim, corpus_hash, built_at)
    index_meta = _make_index_meta(records, embed_model, built_at)
    manifest = index_io.save_faiss_atomic(store, index_dir, manifest, index_meta)
    return _stats('incremental', records,
                  fallback_reason=None,
                  unchanged=len(diff['unchanged']),
                  added=diff['added'],
                  modified=diff['modified'],
                  deleted=diff['deleted'],
                  embedded=len(to_add),
                  embedding_calls=embedding_calls,
                  embed_model=embed_model,
                  embed_dim=embed_dim,
                  corpus_hash=corpus_hash,
                  built_at=built_at,
                  index_meta=index_meta), None


def update_index(index_dir, corpus, embeddings, embed_model,
                 embed_provider='', domain_fn=None, full=False,
                 config_version=CONFIG_VERSION):
    """全量或增量构建索引（带写锁）；返回统计字典。

    mode: 'full'（全量/回退全量）/ 'incremental'（增量写入）/ 'noop'（无变化未写盘）
    """
    os.makedirs(index_dir, exist_ok=True)
    lock_path = os.path.join(index_dir, '.index.lock')
    with index_io.FileLock(lock_path):
        return _update_index_locked(index_dir, corpus, embeddings, embed_model,
                                    embed_provider, domain_fn, full, config_version)


def _update_index_locked(index_dir, corpus, embeddings, embed_model,
                         embed_provider='', domain_fn=None, full=False,
                         config_version=CONFIG_VERSION):
    records = build_chunk_records(corpus, domain_fn)
    fallback_reason = None

    if not full:
        old_manifest = load_manifest(index_dir)
        ok, reason = _check_incremental_eligible(
            index_dir, old_manifest, embed_model, embed_provider, config_version)
        if ok:
            store, reason = _load_and_verify_store(index_dir, embeddings, old_manifest)
            if store is not None:
                stats, reason = _apply_incremental(
                    index_dir, store, old_manifest, records, embeddings,
                    embed_model, embed_provider, config_version)
                if stats is not None:
                    return stats
        fallback_reason = reason

    return _full_build(index_dir, records, embeddings, embed_model,
                       embed_provider, config_version, fallback_reason=fallback_reason)
