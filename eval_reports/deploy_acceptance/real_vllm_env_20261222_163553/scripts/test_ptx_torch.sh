#!/usr/bin/env bash
set -u
PY=/home/wsl/chatbi-vllm/bin/python
$PY - <<'PY'
import torch
print('torch', torch.__version__, 'cuda', torch.cuda.is_available())
a = torch.zeros(4, dtype=torch.bfloat16, device='cuda')
b = torch.empty(4, dtype=torch.float16, device='cuda')
try:
    b.copy_(a)
    torch.cuda.synchronize()
    print('bf16->fp16 copy OK', b)
except Exception as e:
    print('bf16->fp16 copy FAILED:', type(e).__name__, e)
try:
    c = torch.ones(8, 8, device='cuda', dtype=torch.float16)
    d = c @ c
    torch.cuda.synchronize()
    print('matmul OK', d[0,0].item())
except Exception as e:
    print('matmul FAILED:', type(e).__name__, e)
try:
    import vllm
    print('vllm', vllm.__version__)
except Exception as e:
    print('vllm import FAILED:', type(e).__name__, e)
PY
