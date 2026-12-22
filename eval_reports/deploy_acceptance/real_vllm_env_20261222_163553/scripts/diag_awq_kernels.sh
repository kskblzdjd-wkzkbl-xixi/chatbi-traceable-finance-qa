#!/usr/bin/env bash
set -u
SP=/home/wsl/chatbi-vllm/lib/python3.12/site-packages
echo "=== choose_mp_linear_kernel (kernels/linear/__init__.py lines 990-1080)"
sed -n '990,1085p' "$SP/vllm/model_executor/kernels/linear/__init__.py"
echo "=== AutoAWQLinearMethod in auto_awq.py"
grep -n "class AutoAWQLinearMethod\|class AutoAWQMarlinLinearMethod\|def apply\|def process_weights\|awq_gemm\|awq_dequant\|TritonW4A16\|Triton" "$SP/vllm/model_executor/layers/quantization/auto_awq.py" | head -30
echo "=== env vars for kernel backend"
grep -rn "LINEAR_BACKEND\|linear_backend\|FORCE_.*KERNEL\|VLLM_TEST_FORCE\|VLLM_KERNEL" "$SP/vllm/envs.py" | head -20
echo "=== triton_w4a16 kernel"
grep -n "class\|can_implement\|def " "$SP/vllm/model_executor/kernels/linear/mixed_precision/triton_w4a16.py" | head -20
