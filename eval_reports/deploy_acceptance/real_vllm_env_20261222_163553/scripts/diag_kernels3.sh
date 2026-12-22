#!/usr/bin/env bash
set -u
SP=/home/wsl/chatbi-vllm/lib/python3.12/site-packages
echo "=== mixed precision _POSSIBLE_KERNELS CUDA list (lines 640-720)"
sed -n '640,720p' "$SP/vllm/model_executor/kernels/linear/__init__.py"
echo "=== AutoAWQLinearMethod"
sed -n '880,960p' "$SP/vllm/model_executor/layers/quantization/auto_awq.py"
echo "=== test awq ops"
cat > /tmp/test_awq_ops.py <<'PY'
import torch
import vllm._custom_ops as ops
torch.cuda.init()
# awq_gemm signature: input [M, K], qweight [K, N//8], scales [K//G, N], qzeros [K//G, N//8]
K, N, G = 256, 128, 128
qweight = torch.zeros(K, N // 8, device="cuda", dtype=torch.int32)
scales = torch.ones(K // G, N, device="cuda", dtype=torch.float16)
qzeros = torch.zeros(K // G, N // 8, device="cuda", dtype=torch.int32)
x = torch.ones(4, K, device="cuda", dtype=torch.float16) * 0.01
for fn_name, fn in [("awq_gemm", lambda: ops.awq_gemm(x, qweight, scales, qzeros, 8))]:
    try:
        y = fn(); torch.cuda.synchronize()
        print(fn_name, "OK", tuple(y.shape), flush=True)
    except Exception as e:
        print(fn_name, "FAIL", repr(e), flush=True)
PY
/home/wsl/chatbi-vllm/bin/python /tmp/test_awq_ops.py 2>&1 | tail -8
