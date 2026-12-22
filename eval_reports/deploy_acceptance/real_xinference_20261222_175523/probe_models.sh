#!/usr/bin/env bash
curl -s --max-time 25 'https://hf-mirror.com/api/models/BAAI/bge-m3' -o /tmp/bge_m3_api.json
/home/wsl/chatbi-vllm/bin/python - <<'PY'
import json
d=json.load(open('/tmp/bge_m3_api.json'))
for s in d.get('siblings', []):
    print(s.get('rfilename'), s.get('size'))
PY
echo '--- modelscope api ---'
curl -s --max-time 25 'https://modelscope.cn/api/v1/models/BAAI/bge-m3/repo/files?Revision=master&Root=' -o /tmp/bge_m3_ms.json
head -c 1200 /tmp/bge_m3_ms.json
echo
