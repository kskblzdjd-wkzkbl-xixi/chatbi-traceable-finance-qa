#!/usr/bin/env bash
set -u
cat > /tmp/test_ops3.py <<'PY'
import torch, vllm
import vllm._custom_ops as ops
print("torch", torch.__version__, "cuda", torch.version.cuda, flush=True)
torch.cuda.init()
# 1) basic torch copy int32
try:
    a = torch.zeros(4, 8, device="cuda", dtype=torch.int32)
    b = torch.ones(4, 8, device="cuda", dtype=torch.int32)
    a.copy_(b); torch.cuda.synchronize()
    print("int32 copy_ OK", flush=True)
except Exception as e:
    print("int32 copy_ FAIL", repr(e), flush=True)
# 2) marlin repack with valid shapes: (size_k // pack_factor, size_n)
for (k, n, bits) in [(128, 64, 4), (256, 128, 4)]:
    try:
        pack = 32 // bits
        w = torch.zeros(k // pack, n, device="cuda", dtype=torch.int32)
        y = torch.ops._C.gptq_marlin_repack(w, k, n, bits)
        torch.cuda.synchronize()
        print(f"marlin_repack k={k} n={n} OK", tuple(y.shape), flush=True)
    except Exception as e:
        print(f"marlin_repack k={k} n={n} FAIL", repr(e), flush=True)
# 3) triton simple kernel
try:
    import triton, triton.language as tl
    @triton.jit
    def add_k(x_ptr, y_ptr, n, BLOCK: tl.constexpr):
        off = tl.program_id(0) * BLOCK + tl.arange(0, BLOCK)
        m = off < n
        tl.store(y_ptr + off, tl.load(x_ptr + off, mask=m) + 1.0, mask=m)
    x = torch.zeros(1024, device="cuda", dtype=torch.float32)
    y = torch.empty_like(x)
    add_k[(1,)](x, y, 1024, BLOCK=1024)
    torch.cuda.synchronize()
    print("triton add OK", float(y[0]), flush=True)
except Exception as e:
    print("triton add FAIL", repr(e), flush=True)
PY
/home/wsl/chatbi-vllm/bin/python /tmp/test_ops3.py 2>&1 | tail -20
