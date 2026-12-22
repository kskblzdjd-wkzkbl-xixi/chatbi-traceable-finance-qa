#!/usr/bin/env bash
set -u
echo "=== torch cu130 cp312 x86_64 availability"
for pkg in torch torchvision torchaudio; do
  curl -s --max-time 25 "https://download.pytorch.org/whl/cu130/$pkg/" | grep -oE "$pkg-[0-9.]+%2Bcu130-cp312-cp312-manylinux[^#\"]+" | sort -u | tail -8
done
echo "=== modelscope speed test (10s, AWQ model.safetensors)"
curl -s --max-time 12 -o /dev/null -w 'awq: code=%{http_code} speed=%{speed_download} B/s size=%{size_download}\n' -r 0-104857599 -L "https://www.modelscope.cn/models/Qwen/Qwen3-4B-AWQ/resolve/master/model.safetensors"
echo "=== modelscope speed test (10s, instruct shard1)"
curl -s --max-time 12 -o /dev/null -w 'instruct: code=%{http_code} speed=%{speed_download} B/s size=%{size_download}\n' -r 0-104857599 -L "https://www.modelscope.cn/models/Qwen/Qwen3-4B-Instruct-2507/resolve/master/model-00001-of-00003.safetensors"
echo "=== venv has modelscope?"
ls /home/wsl/chatbi-vllm/lib/python3.12/site-packages | grep -i -E '^modelscope|^hf' | head
