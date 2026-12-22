#!/usr/bin/env bash
set -euo pipefail
export HOME=/home/wsl
export PATH=/home/wsl/.local/bin:$PATH
export UV_CACHE_DIR=/home/wsl/.cache/uv
PY312=/home/wsl/.local/share/uv/python/cpython-3.12-linux-x86_64-gnu/bin/python3.12
echo "[step] create venv"
uv venv /home/wsl/xinference-venv --python "$PY312"
VPY=/home/wsl/xinference-venv/bin/python
echo "[step] install CPU torch"
uv pip install --python "$VPY" --index-url https://download.pytorch.org/whl/cpu torch
echo "[step] install xinference[embedding]"
uv pip install --python "$VPY" -i https://mirrors.aliyun.com/pypi/simple/ "xinference[embedding]"
echo "[step] versions"
"$VPY" - <<'PY'
import torch, xinference, transformers, sentence_transformers
print('torch', torch.__version__, 'cuda_available', torch.cuda.is_available())
print('xinference', xinference.__version__)
print('transformers', transformers.__version__)
print('sentence_transformers', sentence_transformers.__version__)
PY
echo "[done]"
