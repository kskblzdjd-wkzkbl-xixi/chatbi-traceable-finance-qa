#!/usr/bin/env bash
set -u
SP=/home/wsl/chatbi-vllm/lib/python3.12/site-packages
echo "=== _POSSIBLE_KERNELS CUDA entry"
grep -n "_POSSIBLE_KERNELS" "$SP/vllm/model_executor/kernels/linear/__init__.py" | head
grep -n "CUDA\b" "$SP/vllm/model_executor/kernels/linear/__init__.py" | head -10
sed -n "$(grep -n 'def _resolve_backend_kernels' "$SP/vllm/model_executor/kernels/linear/__init__.py" | head -1 | cut -d: -f1),+60p" "$SP/vllm/model_executor/kernels/linear/__init__.py" | head -70
echo "=== TritonW4A16 can_implement"
sed -n '323,400p' "$SP/vllm/model_executor/kernels/linear/mixed_precision/triton_w4a16.py"
echo "=== linear-backend cli arg"
grep -rn "linear.backend\|linear_backend" "$SP/vllm/config/"*.py "$SP/vllm/engine/arg_utils.py" 2>/dev/null | head -20
echo "=== VLLM_DISABLED_KERNELS def"
grep -rn "VLLM_DISABLED_KERNELS" "$SP/vllm/envs.py" "$SP/vllm/model_executor/kernels/linear/__init__.py" | head -10
