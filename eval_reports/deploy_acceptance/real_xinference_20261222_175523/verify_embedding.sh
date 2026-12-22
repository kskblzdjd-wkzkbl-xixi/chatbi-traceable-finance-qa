#!/usr/bin/env bash
set -u
EVID=/mnt/c/Users/26647/Desktop/CHATBI-github/eval_reports/deploy_acceptance/real_xinference_20261222_175523
BASE=http://127.0.0.1:9997

echo "=== GET /v1/models ==="
curl -s -m 10 -H "Authorization: Bearer local" "$BASE/v1/models" -o "$EVID/v1_models.json" -w 'http=%{http_code} time_total=%{time_total}\n'
cat "$EVID/v1_models.json"; echo

echo "=== POST /v1/embeddings ==="
curl -s -m 60 -X POST "$BASE/v1/embeddings" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer local" \
  -d '{"model":"bge-m3","input":"财务数字为什么要可追溯"}' \
  -o "$EVID/embeddings_response.json" \
  -w 'http=%{http_code} time_total=%{time_total} size=%{size_download}\n'

/home/wsl/chatbi-vllm/bin/python - "$EVID/embeddings_response.json" <<'PY'
import json, sys, math
p = sys.argv[1]
d = json.load(open(p, encoding='utf-8'))
if 'error' in d:
    print('ERROR:', d['error']); sys.exit(1)
emb = d['data'][0]['embedding']
print('object=', d.get('object'), 'model=', d.get('model'))
print('usage=', d.get('usage'))
print('dim=', len(emb), 'non_empty=', any(float(x) != 0.0 for x in emb), 'all_finite=', all(math.isfinite(float(x)) for x in emb))
print('norm=', math.sqrt(sum(float(x)*float(x) for x in emb)))
print('first5=', emb[:5])
PY
