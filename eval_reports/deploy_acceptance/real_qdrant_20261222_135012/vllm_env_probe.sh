#!/usr/bin/env bash
echo "=== whoami / uname ==="
whoami; uname -a
echo "=== WSL GPU / CUDA device ==="
command -v nvidia-smi || echo "nvidia-smi: not found in WSL"
ls -l /dev/dxg 2>&1 || true
ls -l /usr/lib/wsl/lib 2>&1 | head -20 || true
echo "=== venv python ==="
ls -l /home/wsl/chatbi-vllm/bin/python* 2>&1 || true
/home/wsl/chatbi-vllm/bin/python -V 2>&1 || true
/home/wsl/chatbi-vllm/bin/python -c "import torch; print('torch', torch.__version__); print('cuda_available', torch.cuda.is_available()); print('cuda_version', torch.version.cuda)" 2>&1 || true
echo "=== pip packages (vllm/torch/xinference/transformers) ==="
/home/wsl/chatbi-vllm/bin/python -m pip list 2>/dev/null | grep -iE '^(vllm|torch|xinference|transformers|sentence|huggingface|modelscope|accelerate)' || true
echo "=== vllm CLI ==="
ls -l /home/wsl/chatbi-vllm/bin/vllm 2>&1 || true
/home/wsl/chatbi-vllm/bin/vllm --version 2>&1 | head -20 || true
echo "=== xinference CLI ==="
ls -l /home/wsl/chatbi-vllm/bin/xinference* 2>&1 || true
command -v xinference || echo "xinference: not found on PATH"
echo "=== model/cache candidate dirs ==="
for d in /home/wsl/.cache/huggingface /home/wsl/.cache/huggingface/hub /home/wsl/.cache/modelscope /home/wsl/.cache/modelscope/hub /home/wsl/models /home/wsl/model /root/.cache/huggingface /root/.cache/modelscope /home/wsl/chatbi-vllm/models; do
  if [ -e "$d" ]; then echo "EXISTS $d"; ls -la "$d" 2>&1 | head -30; else echo "MISSING $d"; fi
done
echo "=== search likely weight/config names (depth-limited) ==="
find /home/wsl -maxdepth 5 \( -iname '*qwen*' -o -iname '*bge-m3*' -o -iname '*bge_m3*' -o -iname 'config.json' -o -iname '*.gguf' -o -iname '*.safetensors' \) 2>/dev/null | head -80
echo "=== listening ports in WSL ==="
(command -v ss >/dev/null && ss -ltnp 2>/dev/null | grep -E ':(8001|8002|9997|6333|6334|11434)\b') || echo "ss not found or no matching listeners"
for port in 8001 8002 9997; do
  if command -v curl >/dev/null; then
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 "http://127.0.0.1:${port}/v1/models" 2>/dev/null)
    echo "WSL curl 127.0.0.1:${port}/v1/models -> HTTP ${code:-000}"
  fi
done
echo "=== done ==="
