#!/usr/bin/env bash
export HOME=/home/wsl
export PATH=/home/wsl/.local/bin:$PATH
echo "--- pytorch cpu index ---"
curl -s -o /dev/null -w 'pytorch_cpu:%{http_code} time:%{time_total}\n' --max-time 10 https://download.pytorch.org/whl/cpu/torch/
curl -s -o /dev/null -w 'aliyun_pytorch:%{http_code}\n' --max-time 10 https://mirrors.aliyun.com/pytorch-wheels/cpu/
echo "--- pypi xinference meta ---"
curl -s --max-time 20 https://pypi.org/pypi/xinference/json -o /tmp/xinference_meta.json
/home/wsl/chatbi-vllm/bin/python - <<'PY'
import json
d=json.load(open('/tmp/xinference_meta.json'))
i=d['info']
print('version', i['version'], 'requires_python', i['requires_python'])
for r in (i['requires_dist'] or []):
    if any(k in r.lower() for k in ('torch','transformers','sentence','hugging','modelscope','uvicorn','fastapi')):
        print(' ', r)
PY
echo "--- hf-mirror redirect ---"
curl -sIL --max-time 15 https://hf-mirror.com/BAAI/bge-m3/resolve/main/config.json | grep -Ei '^HTTP/|content-length' | tail -6
echo "--- modelscope file check ---"
curl -s --max-time 15 'https://modelscope.cn/api/v1/models/BAAI/bge-m3/repo?Revision=master&FilePath=config.json' -o /dev/null -w 'modelscope_config:%{http_code}\n'
