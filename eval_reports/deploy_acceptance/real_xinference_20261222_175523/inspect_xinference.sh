#!/usr/bin/env bash
export HOME=/home/wsl
VPY=/home/wsl/xinference-venv/bin/python
echo "--- versions ---"
"$VPY" - <<'PY'
import torch, xinference, transformers, sentence_transformers
print('torch', torch.__version__, 'cuda_available', torch.cuda.is_available())
print('xinference', xinference.__version__)
print('transformers', transformers.__version__)
print('sentence_transformers', sentence_transformers.__version__)
PY
echo "--- model download files ---"
ls -l /home/wsl/models/bge-m3 /home/wsl/models/bge-m3/1_Pooling
echo "--- bge-m3 references in xinference ---"
grep -RIn "bge-m3\|bge_m3" /home/wsl/xinference-venv/lib/python3.12/site-packages/xinference/model/embedding 2>/dev/null | head -30
echo "--- entry points ---"
ls /home/wsl/xinference-venv/bin | grep -i xinference
echo "--- xinference-local help ---"
/home/wsl/xinference-venv/bin/xinference-local --help 2>&1 | head -40
echo "--- xinference launch help ---"
/home/wsl/xinference-venv/bin/xinference launch --help 2>&1 | head -50
