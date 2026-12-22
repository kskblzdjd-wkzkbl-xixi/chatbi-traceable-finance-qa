#!/usr/bin/env bash
echo "=== WSL nvidia-smi -L ==="
nvidia-smi -L 2>&1 || true
echo "=== package metadata ==="
/home/wsl/chatbi-vllm/bin/python - <<'PY'
import importlib.metadata as m
for p in ['vllm', 'torch', 'xinference', 'transformers', 'sentence-transformers', 'huggingface-hub', 'modelscope']:
    try:
        print(p, m.version(p))
    except Exception as e:
        print(p, 'NOT_INSTALLED', type(e).__name__)
PY
echo "=== import checks ==="
/home/wsl/chatbi-vllm/bin/python - <<'PY'
import importlib.util
for p in ['vllm', 'xinference', 'transformers', 'sentence_transformers']:
    print(p, 'spec=', bool(importlib.util.find_spec(p)))
PY
echo "=== vllm --version (tail 25) ==="
/home/wsl/chatbi-vllm/bin/vllm --version 2>&1 | tail -25 || true
echo "=== Windows HF cache models (via /mnt/c) ==="
ls -1 /mnt/c/Users/26647/.cache/huggingface/hub 2>&1 || true
echo "=== Windows modelscope cache (via /mnt/c) ==="
find /mnt/c/Users/26647/.cache/modelscope -maxdepth 3 2>/dev/null | head -30 || true
echo "=== done ==="
