#!/usr/bin/env bash
set -u
export PATH="$HOME/.local/bin:$PATH"
LOG=/mnt/c/Users/26647/Desktop/CHATBI-github/eval_reports/deploy_acceptance/real_vllm_env_20261222_163553/install_torch_cu130.log
{
  echo "[start] $(date -Is)"
  uv pip install --python /home/wsl/chatbi-vllm/bin/python \
    --index-url https://download.pytorch.org/whl/cu130 \
    --extra-index-url https://mirrors.aliyun.com/pypi/simple/ \
    --index-strategy unsafe-best-match \
    --reinstall-package torch --reinstall-package torchvision --reinstall-package torchaudio \
    "torch==2.14.0+cu130" "torchvision==0.29.1+cu130" "torchaudio==2.11.0+cu130"
  rc=$?
  echo "[install done] $(date -Is) rc=$rc"
  /home/wsl/chatbi-vllm/bin/python -c "import torch; print('torch', torch.__version__, 'cuda_avail', torch.cuda.is_available()); print(torch.zeros(1, device='cuda'))" 2>&1
  echo "[torch check done] $(date -Is)"
  /home/wsl/chatbi-vllm/bin/python -c "import vllm; print('vllm', vllm.__version__)" 2>&1 | tail -5
  echo "[vllm check done] $(date -Is)"
} > "$LOG" 2>&1
