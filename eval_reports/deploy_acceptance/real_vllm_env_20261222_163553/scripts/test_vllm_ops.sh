#!/usr/bin/env bash
set -u
SP=/home/wsl/chatbi-vllm/lib/python3.12/site-packages
echo "=== grep marlin kernel selection / env"
grep -rn "marlin" "$SP/vllm/model_executor/kernels/linear/mixed_precision/__init__.py" 2>/dev/null | head -20
ls "$SP/vllm/model_executor/kernels/linear/mixed_precision/" 2>/dev/null
grep -rn "choose_mp_linear_kernel\|force_marlin\|disable_marlin\|USE_MARLIN\|marlin" "$SP/vllm/model_executor/kernels/linear/__init__.py" 2>/dev/null | head -20
echo "=== env vars with MARLIN in vllm"
grep -rn "MARLIN" "$SP/vllm/envs.py" | head -20
echo "=== auto_awq choose"
grep -n "MPLinearKernel\|choose_mp_linear\|marlin\|kernel" "$SP/vllm/model_executor/layers/quantization/auto_awq.py" | head -40
echo "=== test vllm custom ops on GPU"
/home/wsl/chatbi-vllm/bin/python - <<'PY'
import torch, vllm
import vllm._custom_ops as ops
torch.cuda.init()
dev = "cuda"
x = torch.randn(4, 16, device=dev, dtype=torch.float16)
try:
    y = torch.ops._C.silu_and_mul(x) if hasattr(torch.ops._C, "silu_and_mul") else None
    print("silu_and_mul ok", None if y is None else y.shape)
except Exception as e:
    print("silu_and_mul err", repr(e))
try:
    y = ops.rms_norm(x, torch.ones(16, device=dev, dtype=torch.float16), 1e-6)
    print("rms_norm ok", y[0].shape)
except Exception as e:
    print("rms_norm err", repr(e))
try:
    w = torch.zeros(128 // 32 * 8, 64, device=dev, dtype=torch.int32)
    y = ops.gptq_marlin_repack(w, size_k=16, size_n=64, num_bits=4)
    print("marlin_repack ok", y.shape)
except Exception as e:
    print("marlin_repack err", repr(e))
PY
