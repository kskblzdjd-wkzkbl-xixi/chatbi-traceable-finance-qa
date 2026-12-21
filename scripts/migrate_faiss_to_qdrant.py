#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把已有 FAISS 向量索引迁移到 Qdrant（本地持久化，不重算 embedding）。

用法：
  python scripts/migrate_faiss_to_qdrant.py                 # 迁移 + 离线核对
  python scripts/migrate_faiss_to_qdrant.py --json
  python scripts/migrate_faiss_to_qdrant.py --verify-only

要点：
  - 直接读取 rag_index/index.faiss 中已有向量与 index.pkl 文档/元数据写入 Qdrant；
  - 迁移过程用 _NoopEmbeddings 占位，一旦调用 embedding 立即报错（证明未重算）；
  - 生成 Qdrant 版 index_manifest.json / index_meta.json；FAISS 目录保持不动，作为回退基线。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import qdrant_index  # noqa: E402
import settings  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='FAISS → Qdrant 已有向量迁移（不重算 embedding）')
    parser.add_argument('--faiss-dir', default=settings.RAG_INDEX_DIR)
    parser.add_argument('--qdrant-dir', default=settings.QDRANT_DIR)
    parser.add_argument('--verify-only', action='store_true', help='只做离线核对，不重写 Qdrant')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)

    faiss_dir, qdrant_dir = args.faiss_dir, args.qdrant_dir
    if not os.path.exists(os.path.join(faiss_dir, 'index.faiss')):
        print(f'[migrate] FAISS 索引不存在: {faiss_dir}', file=sys.stderr)
        return 2

    stats = None
    if not args.verify_only:
        stats = qdrant_index.migrate_faiss_to_qdrant(faiss_dir, qdrant_dir)
    verify = qdrant_index.verify_qdrant_migration(faiss_dir, qdrant_dir)
    out = {'stats': stats, 'verify': verify}
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        if stats:
            print(f"[migrate] 迁移完成: total={stats['total']} reused_vectors={stats['reused_vectors']} "
                  f"embedded={stats['embedded']} embedding_calls={stats['embedding_calls']} "
                  f"embed_dim={stats['embed_dim']} embed_model={stats['embed_model']}")
            print(f"- Qdrant: {qdrant_dir}")
            print(f"- manifest: {os.path.join(qdrant_dir, 'index_manifest.json')}")
        print(f"- 离线核对: ok={verify['ok']} faiss_docs={verify['faiss_docs']} "
              f"qdrant_points={verify['qdrant_points']} manifest_chunks={verify['manifest_chunks']} "
              f"identical_payloads={verify['identical_payloads']}")
    return 0 if verify['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
