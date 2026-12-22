#!/usr/bin/env bash
CORPUS=/mnt/c/Users/26647/Desktop/CHATBI-github/knowledge_assets/rag_blocks/corpus_knowledge_blocks_v1.json
/home/wsl/chatbi-vllm/bin/python - "$CORPUS" <<'PY'
import json, sys
d = json.load(open(sys.argv[1], encoding='utf-8'))
c = d['corpus'] if isinstance(d, dict) else d
texts = [x.get('text','') for x in c]
print('n_texts', len(texts), 'total_chars', sum(len(t) for t in texts))
json.dump({'model': 'bge-m3', 'input': texts}, open('/tmp/emb131_payload.json','w',encoding='utf-8'), ensure_ascii=False)
PY
echo '--- POST 131 texts with long timeout ---'
curl -s -m 420 -X POST http://127.0.0.1:9997/v1/embeddings \
  -H 'Content-Type: application/json' -H 'Authorization: Bearer local' \
  --data-binary @/tmp/emb131_payload.json \
  -o /tmp/emb131_resp.json -w 'http=%{http_code} time_total=%{time_total} size=%{size_download}\n'
/home/wsl/chatbi-vllm/bin/python - <<'PY'
import json
d=json.load(open('/tmp/emb131_resp.json',encoding='utf-8'))
if 'error' in d:
    print('ERROR', d['error'])
else:
    print('n=', len(d['data']), 'dim=', len(d['data'][0]['embedding']), 'usage=', d.get('usage'))
PY
