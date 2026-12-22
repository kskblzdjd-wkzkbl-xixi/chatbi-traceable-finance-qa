#!/usr/bin/env bash
set -u
SP=/home/wsl/chatbi-vllm/lib/python3.12/site-packages
echo "=== auto_awq.py lines 260-360"
sed -n '260,360p' "$SP/vllm/model_executor/layers/quantization/auto_awq.py"
echo "=== auto_awq.py lines 440-470"
sed -n '440,470p' "$SP/vllm/model_executor/layers/quantization/auto_awq.py"
echo "=== env AWQ vars"
grep -rn "AWQ\|awq" "$SP/vllm/envs.py" | head -20
echo "=== test custom ops"
cat > /tmp/test_ops.py <<'PY'
import traceback
import torch, vllm
import vllm._custom_ops as ops
print("cuda avail", torch.cuda.is_available(), flush=True)
x = torch.randn(4, 16, device="cuda", dtype=torch.float16)
for name, fn in [
    ("silu_and_mul", lambda: torch.ops._C.silu_and_mul(x)),
    ("rms_norm", lambda: ops.rms_norm(x, torch.ones(16, device="cuda", dtype=torch.float16), 1e-6)),
    ("marlin_repack", lambda: ops.gptq_marlin_repack(torch.zeros(8, 64, device="cuda", dtype=torch.int32), size_k=16, size_n=64, num_bits=4)),
]:
    try:
        y = fn()
        torch.cuda.synchronize()
        print(name, "OK", tuple(y.shape), flush=True)
    except Exception as e:
        print(name, "FAIL", repr(e), flush=True)
PY
/home/wsl/chatbi-vllm/bin/python /tmp/test_ops.py 2>&1 | tail -25
