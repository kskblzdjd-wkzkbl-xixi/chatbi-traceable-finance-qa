# -*- coding: utf-8 -*-
"""Acceptance probe: verify Qdrant server points against manifest metadata."""
import json
import sys

REPO = r'C:\Users\26647\Desktop\CHATBI-github'
if REPO not in sys.path:
    sys.path.insert(0, REPO)

import qdrant_index  # noqa: E402

index_dir, out_path = sys.argv[1], sys.argv[2]
manifest = qdrant_index.load_manifest(index_dir)
if not manifest:
    raise SystemExit(f'manifest invalid: {index_dir}')
collection = manifest['collection']
client = qdrant_index.open_client(index_dir)
try:
    info = client.get_collection(collection)
    count = qdrant_index.collection_count(client, collection)
    dim = qdrant_index.collection_dim(client, collection)
    points = []
    offset = None
    while True:
        pts, offset = client.scroll(collection, limit=256, with_payload=True,
                                    with_vectors=False, offset=offset)
        points.extend(pts)
        if offset is None:
            break
    by_id = {str(p.id): p for p in points}
    missing = []
    mismatch = []
    for c in manifest['chunks']:
        p = by_id.get(c['point_id'])
        if p is None:
            missing.append(c['chunk_id'])
            continue
        pl = p.payload or {}
        if (pl.get('chunk_id') != c['chunk_id']
                or pl.get('content_hash') != c['content_hash']
                or pl.get('source') != c['source']
                or pl.get('topic') != c['topic']
                or pl.get('domain') != c['domain']):
            mismatch.append(c['chunk_id'])
    sample_payload = None
    sample_vector_dim = None
    if points:
        with_vec = client.retrieve(collection, ids=[points[0].id], with_vectors=True)
        if with_vec:
            vec = with_vec[0].vector
            sample_vector_dim = len(vec) if vec is not None else None
        pl = points[0].payload or {}
        sample_payload = {k: (v[:80] + '...' if k == 'text' and isinstance(v, str) and len(v) > 80 else v)
                          for k, v in pl.items()}
    result = {
        'server_mode': qdrant_index.is_server_mode(),
        'qdrant_url': qdrant_index.qdrant_server_url(),
        'collection': collection,
        'backend': manifest.get('backend'),
        'manifest_count': manifest.get('count'),
        'manifest_chunks': len(manifest.get('chunks') or []),
        'collection_count': count,
        'collection_dim': dim,
        'collection_status': getattr(info, 'status', None),
        'scrolled_points': len(points),
        'missing_point_ids': len(missing),
        'payload_mismatch_chunks': len(mismatch),
        'sample_point_id': str(points[0].id) if points else None,
        'sample_payload': sample_payload,
        'sample_vector_dim': sample_vector_dim,
        'ok': (count == len(manifest['chunks']) == len(points)
               and dim == int(manifest.get('embed_dim') or 0)
               and not missing and not mismatch
               and sample_vector_dim == dim),
    }
    with open(out_path, 'w', encoding='utf-8') as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(json.dumps(result, ensure_ascii=False, indent=2))
finally:
    client.close()
