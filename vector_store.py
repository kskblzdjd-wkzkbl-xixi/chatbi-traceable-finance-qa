# -*- coding: utf-8 -*-
"""向量存储适配层：FAISS（基线/回退）与 Qdrant（本地持久化，不依赖 Docker）统一接口。

约定：
- FAISS 目录：rag_index/（index.faiss + index.pkl + index_manifest.json + index_meta.json），保持原样；
- Qdrant 目录：rag_index_qdrant/（qdrant_data/ 本地持久化 + index_manifest.json + index_meta.json）；
- 后端由 CHATBI_VECTOR_BACKEND=auto|faiss|qdrant 控制，默认 auto：
  存在可用 Qdrant 索引时用 Qdrant，否则回退 FAISS；两者都不可用时抛异常（调用方 VECTOR_OK=False → BM25 保底）。
"""
from __future__ import annotations

import os

from langchain_core.documents import Document

BACKEND_FAISS = 'faiss'
BACKEND_QDRANT = 'qdrant'
BACKEND_AUTO = 'auto'
QDRANT_SUBDIR = 'qdrant_data'
QDRANT_COLLECTION = 'chatbi_kb'


def configured_backend(default: str = BACKEND_AUTO) -> str:
    return (os.getenv('CHATBI_VECTOR_BACKEND', default) or default).strip().lower()


def _qdrant_server_mode() -> bool:
    try:
        import settings
    except Exception:
        return False
    return bool((getattr(settings, 'QDRANT_URL', '') or '').strip())


def qdrant_index_ready(qdrant_dir: str) -> bool:
    """Qdrant 索引是否可用于检索。

    本地模式：manifest 存在 + qdrant_data 持久化目录存在；
    Server 模式（settings.QDRANT_URL 已配置）：只要求 manifest 存在（集合在远端，不依赖本地 qdrant_data）。
    """
    if not qdrant_dir:
        return False
    manifest = os.path.join(qdrant_dir, 'index_manifest.json')
    if not os.path.exists(manifest):
        return False
    if not _qdrant_server_mode() and not os.path.isdir(os.path.join(qdrant_dir, QDRANT_SUBDIR)):
        return False
    try:
        import json
        with open(manifest, encoding='utf-8') as f:
            m = json.load(f)
        return bool(m.get('chunks')) and bool(m.get('embed_dim'))
    except Exception:
        return False


def faiss_index_ready(index_dir: str) -> bool:
    return bool(index_dir) and os.path.exists(os.path.join(index_dir, 'index.faiss')) \
        and os.path.exists(os.path.join(index_dir, 'index.pkl'))


def resolve_backend(index_dir: str, qdrant_dir: str = None, backend: str = None) -> str:
    """决定本次加载/更新使用哪个后端；返回 'faiss' 或 'qdrant'。"""
    if qdrant_dir is None:
        import settings
        qdrant_dir = getattr(settings, 'QDRANT_DIR', 'rag_index_qdrant')
    want = (backend or configured_backend()).lower()
    if want == BACKEND_FAISS:
        return BACKEND_FAISS
    if want == BACKEND_QDRANT:
        return BACKEND_QDRANT
    # auto：Qdrant 可用优先；否则 FAISS
    if qdrant_index_ready(qdrant_dir):
        return BACKEND_QDRANT
    if faiss_index_ready(index_dir):
        return BACKEND_FAISS
    # 都没有：auto 默认走 Qdrant（首次构建即建新库）；调用方如需 FAISS 显式指定 backend='faiss'
    return BACKEND_QDRANT


def manifest_collection(qdrant_dir: str) -> str:
    """从 Qdrant manifest 读取当前集合名（按 embedding 空间派生）；读不到用默认名。"""
    try:
        import json
        with open(os.path.join(qdrant_dir, 'index_manifest.json'), encoding='utf-8') as f:
            return json.load(f).get('collection') or QDRANT_COLLECTION
    except Exception:
        return QDRANT_COLLECTION


class QdrantVectorStore:
    """与 LangChain FAISS store 对齐的最小检索接口（similarity_search / with_score）。"""

    def __init__(self, qdrant_dir: str, embeddings, collection: str = None):
        import qdrant_index
        self.qdrant_dir = qdrant_dir
        self.embeddings = embeddings
        self.collection = collection or manifest_collection(qdrant_dir)
        # 统一走 qdrant_index.open_client：QDRANT_URL 配置时连 Server，否则使用本地持久化目录
        self.client = qdrant_index.open_client(qdrant_dir)

    @staticmethod
    def _to_doc(payload: dict) -> Document:
        p = payload or {}
        return Document(
            page_content=p.get('text', '') or '',
            metadata={
                'source': p.get('source', '') or '',
                'topic': p.get('topic', '') or '',
                'domain': p.get('domain', '') or '',
            },
        )

    def similarity_search_with_score(self, query: str, k: int = 4):
        vec = self.embeddings.embed_query(query)
        resp = self.client.query_points(
            self.collection, query=vec, limit=int(k), with_payload=True)
        return [(self._to_doc(p.payload), float(p.score)) for p in resp.points]

    def similarity_search(self, query: str, k: int = 4):
        return [d for d, _ in self.similarity_search_with_score(query, k=k)]

    def close(self):
        try:
            self.client.close()
        except Exception:
            pass


def load_store(index_dir: str, embeddings, qdrant_dir: str = None, backend: str = None):
    """按后端加载向量库；返回 FAISS store 或 QdrantVectorStore。"""
    if qdrant_dir is None:
        import settings
        qdrant_dir = getattr(settings, 'QDRANT_DIR', 'rag_index_qdrant')
    chosen = resolve_backend(index_dir, qdrant_dir, backend)
    if chosen == BACKEND_QDRANT:
        if not qdrant_index_ready(qdrant_dir):
            raise FileNotFoundError(f'Qdrant 索引不存在或不可用: {qdrant_dir}')
        return QdrantVectorStore(qdrant_dir, embeddings)
    from langchain_community.vectorstores import FAISS
    return FAISS.load_local(index_dir, embeddings, allow_dangerous_deserialization=True)
