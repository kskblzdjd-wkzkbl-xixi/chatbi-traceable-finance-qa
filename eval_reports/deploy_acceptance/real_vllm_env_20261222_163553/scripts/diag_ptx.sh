#!/usr/bin/env bash
set -u
SP=/home/wsl/chatbi-vllm/lib/python3.12/site-packages
echo "=== triton bundled ptxas"
ls "$SP/triton/backends/nvidia/bin" 2>/dev/null | head
"$SP/triton/backends/nvidia/bin/ptxas" --version 2>&1 | tail -4
ls "$SP/nvidia/cuda_nvrtc/bin" 2>/dev/null | head -5
"$SP/nvidia/cuda_nvrtc/bin/ptxas" --version 2>&1 | tail -3
echo "=== marlin.py around transform"
sed -n '130,175p' "$SP/vllm/model_executor/kernels/linear/mixed_precision/marlin.py"
echo "=== transform_w_q definition"
grep -n "def transform_w_q" -A 25 "$SP/vllm/model_executor/kernels/linear/mixed_precision/marlin.py" | head -40
echo "=== vllm so files"
ls -la "$SP"/vllm/*.so 2>/dev/null | head -10
echo "=== vllm WHEEL metadata"
cat "$SP"/vllm-0.35.0.dist-info/WHEEL 2>/dev/null
echo "=== direct_url / installer"
ls "$SP"/vllm-0.35.0.dist-info/
