#!/bin/bash
set -e
LOG=/mnt/c/Users/26647/Desktop/CHATBI-github/eval_reports/deploy_acceptance/real_dual_vllm_multi_agent_20261222/vllm_8b_8001.log
cd /home/wsl
export VLLM_DISABLED_KERNELS=MarlinLinearKernel,ExllamaLinearKernel,ConchLinearKernel,MacheteLinearKernel,CutlassW4A8LinearKernel
nohup /home/wsl/chatbi-vllm/bin/vllm serve /home/wsl/models/Qwen3-8B-AWQ \
  --served-model-name chatbi-qwen3-8b-awq \
  --host 127.0.0.1 \
  --port 8001 \
  --max-model-len 1536 \
  --gpu-memory-utilization 0.55 \
  --attention-backend TRITON_ATTN \
  --enforce-eager \
  > "$LOG" 2>&1 < /dev/null &
echo $! > /tmp/vllm_8b.pid
echo "started vllm 8b pid=$(cat /tmp/vllm_8b.pid)"
