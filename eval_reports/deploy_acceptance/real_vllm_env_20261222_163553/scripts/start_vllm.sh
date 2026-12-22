#!/usr/bin/env bash
# Start real vLLM OpenAI-compatible server on 127.0.0.1:8001 (WSL Ubuntu)
set -u
export PATH="/home/wsl/chatbi-vllm/bin:$PATH"
export VLLM_NO_USAGE_STATS=1
export DO_NOT_TRACK=1
export HF_HUB_OFFLINE=1
export TRANSFORMERS_OFFLINE=1
MODEL_DIR="${MODEL_DIR:-/home/wsl/models/Qwen3-4B-AWQ}"
SERVED_NAME="${SERVED_NAME:-chatbi-qwen3-4b-awq}"
EXTRA="${VLLM_EXTRA_ARGS:-}"
exec vllm serve "$MODEL_DIR" \
  --served-model-name "$SERVED_NAME" \
  --host 127.0.0.1 \
  --port 8001 \
  --max-model-len 8192 \
  --gpu-memory-utilization 0.85 \
  $EXTRA
