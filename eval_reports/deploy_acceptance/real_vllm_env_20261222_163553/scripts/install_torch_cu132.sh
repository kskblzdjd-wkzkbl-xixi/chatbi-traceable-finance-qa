#!/usr/bin/env bash
set -u
export PATH="$HOME/.local/bin:$PATH"
echo "[start] $(date -Is) installing torch cu132 into /home/wsl/chatbi-vllm"
uv pip install --python /home/wsl/chatbi-vllm/bin/python \
  "torch==2.14.0+cu132" "torchvision==0.29.2+cu132" "torchaudio==2.11.1+cu132" \
  --index-url https://download.pytorch.org/whl/cu132 \
  --extra-index-url https://pypi.org/simple \
  --index-strategy unsafe-best-match
rc=$?
echo "[install done] $(date -Is) rc=$rc"
/home/wsl/chatbi-vllm/bin/python -c "import torch; print('torch', torch.__version__, 'cuda_avail', torch.cuda.is_available(), 'dev', torch.cuda.get_device_name(0) if torch.cuda.is_available() else None)"
echo "[torch check done] $(date -Is)"
/home/wsl/chatbi-vllm/bin/python -c "import vllm; print('vllm', vllm.__version__)" 2>&1 | tail -5
echo "[vllm check done] $(date -Is)"
