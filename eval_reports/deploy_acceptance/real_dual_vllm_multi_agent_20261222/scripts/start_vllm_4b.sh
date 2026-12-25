#!/bin/bash
set -e
LOG=/mnt/c/Users/26647/Desktop/CHATBI-github/eval_reports/deploy_acceptance/real_dual_vllm_multi_agent_20261222/vllm_4b_8002.log
cd /home/wsl
export VLLM_DISABLED_KERNELS=MarlinLinearKernel,ExllamaLinearKernel,ConchLinearKernel,MacheteLinearKernel,CutlassW4A8LinearKernel
nohup /home/wsl/chatbi-vllm/bin/vllm serve /home/wsl/models/Qwen3-4B-AWQ \
  --served-model-name chatbi-qwen3-4b-awq \
  --host 127.0.0.1 \
  --port 8002 \
  --max-model-len 1536 \
  --gpu-memory-utilization 0.28 \
  --attention-backend TRITON_ATTN \
  --enforce-eager \
  > "$LOG" 2>&1 < /dev/null &
echo $! > /tmp/vllm_4b.pid
echo "started vllm 4b pid=$(cat /tmp/vllm_4b.pid)"
