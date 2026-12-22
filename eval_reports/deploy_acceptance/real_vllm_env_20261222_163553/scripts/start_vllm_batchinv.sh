#!/usr/bin/env bash
# Attempt A: force non-Marlin AWQ path (awq_gemm) via VLLM_BATCH_INVARIANT=1
set -u
export PATH="/home/wsl/chatbi-vllm/bin:$PATH"
export PYTHONUNBUFFERED=1
export VLLM_NO_USAGE_STATS=1
export DO_NOT_TRACK=1
export HF_HUB_OFFLINE=1
export TRANSFORMERS_OFFLINE=1
export VLLM_BATCH_INVARIANT=1
exec vllm serve /home/wsl/models/Qwen3-4B-AWQ \
  --served-model-name chatbi-qwen3-4b-awq \
  --host 127.0.0.1 \
  --port 8001 \
  --max-model-len 8192 \
  --gpu-memory-utilization 0.85
