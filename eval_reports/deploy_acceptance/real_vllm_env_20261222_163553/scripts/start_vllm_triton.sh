#!/bin/bash
set -e
LOG=/mnt/c/Users/26647/Desktop/CHATBI-github/eval_reports/deploy_acceptance/real_vllm_env_20261222_163553/vllm_serve_triton.log
PIDFILE=/tmp/vllm_triton.pid
cd /home/wsl
export VLLM_DISABLED_KERNELS=MarlinLinearKernel,ExllamaLinearKernel,ConchLinearKernel,MacheteLinearKernel,CutlassW4A8LinearKernel
nohup /home/wsl/chatbi-vllm/bin/vllm serve /home/wsl/models/Qwen3-4B-AWQ \
  --served-model-name chatbi-qwen3-4b-awq \
  --host 127.0.0.1 \
  --port 8001 \
  --max-model-len 8192 \
  --gpu-memory-utilization 0.70 \
  --attention-backend TRITON_ATTN \
  --enforce-eager \
  > "$LOG" 2>&1 < /dev/null &
echo $! > "$PIDFILE"
echo "started vllm pid=$(cat "$PIDFILE")"
