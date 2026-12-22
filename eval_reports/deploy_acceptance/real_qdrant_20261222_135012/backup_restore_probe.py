# -*- coding: utf-8 -*-
"""Acceptance probe: update_kb.create_backup / restore_backup guard in real Qdrant Server mode."""
import importlib.util
import json
import os
import pathlib
import sys
import urllib.request

REPO = r'C:\Users\26647\Desktop\CHATBI-github'
if REPO not in sys.path:
    sys.path.insert(0, REPO)
os.environ['QDRANT_URL'] = 'http://127.0.0.1:6333'

import settings  # noqa: E402
import qdrant_index  # noqa: E402

settings.QDRANT_URL = 'http://127.0.0.1:6333'
spec = importlib.util.spec_from_file_location(
    'ukb_acceptance', pathlib.Path(REPO) / 'scripts' / 'update_kb.py')
ukb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ukb)

index_dir, out_path = sys.argv[1], sys.argv[2]
manifest_before = pathlib.Path(index_dir, 'index_manifest.json').read_bytes()
bdir = ukb.create_backup(index_dir, 'qdrant', reason='acceptance_direct_helper')
meta = json.loads(pathlib.Path(bdir, 'backup_meta.json').read_text(encoding='utf-8'))
backup_files = sorted(str(p.relative_to(bdir)) for p in pathlib.Path(bdir).rglob('*') if p.is_file())
restore_refused = False
restore_error = None
try:
    ukb.restore_backup(index_dir, bdir)
except Exception as e:
    restore_refused = True
    restore_error = f'{type(e).__name__}: {e}'
manifest_after = pathlib.Path(index_dir, 'index_manifest.json').read_bytes()
collection = (qdrant_index.load_manifest(index_dir) or {}).get('collection') or ''
with urllib.request.urlopen(
        f'http://127.0.0.1:6333/collections/{collection}/snapshots', timeout=10) as r:
    snapshots = json.loads(r.read().decode('utf-8'))
client = qdrant_index.open_client(index_dir)
try:
    count_after = qdrant_index.collection_count(client, collection)
finally:
    client.close()
result = {
    'index_dir': index_dir,
    'backup_dir': bdir,
    'backup_files': backup_files,
    'backup_meta': meta,
    'has_local_qdrant_data_dir': pathlib.Path(bdir, 'qdrant_data').exists(),
    'server_mode': meta.get('server_mode'),
    'local_data_backed_up': meta.get('local_data_backed_up'),
    'restore_refused': restore_refused,
    'restore_error': restore_error,
    'manifest_unchanged': manifest_before == manifest_after,
    'collection_points_after_refusal': count_after,
    'server_snapshots': snapshots.get('result') if isinstance(snapshots, dict) else snapshots,
    'snapshot_listed_on_server': any(
        (s.get('name') == (meta.get('qdrant_snapshot') or {}).get('name'))
        for s in (snapshots.get('result') or [])),
}
with open(out_path, 'w', encoding='utf-8') as f:
    json.dump(result, f, ensure_ascii=False, indent=2)
print(json.dumps(result, ensure_ascii=False, indent=2))
