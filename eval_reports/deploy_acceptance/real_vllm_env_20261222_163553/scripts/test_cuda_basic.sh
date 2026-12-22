#!/usr/bin/env bash
set -u
export PATH="/home/wsl/chatbi-vllm/bin:$PATH"
echo "=== nvidia-smi"
/usr/lib/wsl/lib/nvidia-smi 2>&1 | head -12
echo "=== installed nvidia/torch versions"
/home/wsl/chatbi-vllm/bin/python - <<'PY'
import importlib.metadata as md
for p in ["torch","torchvision","torchaudio","triton","vllm","nvidia-cuda-runtime","nvidia-cuda-runtime-cu13","nvidia-cublas","nvidia-cublas-cu13","nvidia-cudnn-cu13","nvidia-nccl-cu13","nvidia-cuda-nvrtc","nvidia-cuda-nvrtc-cu13","flashinfer-python","cuda-python","nvidia-cutlass-dsl"]:
    try:
        print(p, md.version(p))
    except Exception:
        pass
import torch
print("torch", torch.__version__, "cuda", torch.version.cuda, "avail", torch.cuda.is_available(), "cap", torch.cuda.get_device_capability())
print("arch list", torch.cuda.get_arch_list())
x = torch.randn(128, 128, device="cuda")
y = x @ x
print("matmul ok", float(y.abs().sum()))
torch.cuda.synchronize()
print("sync ok")
PY
