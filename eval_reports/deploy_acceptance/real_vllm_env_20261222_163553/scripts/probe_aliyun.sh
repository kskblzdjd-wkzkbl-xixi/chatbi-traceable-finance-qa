#!/usr/bin/env bash
set -u
echo "uv procs: $(ps aux | grep 'uv pip' | grep -v grep | wc -l)"
curl -s --max-time 20 -o /dev/null -w 'aliyun simple: %{http_code} %{speed_download}B/s\n' "https://mirrors.aliyun.com/pypi/simple/nvidia-cudnn-cu13/"
curl -s --max-time 20 "https://mirrors.aliyun.com/pypi/simple/nvidia-cudnn-cu13/" | grep -oE 'nvidia_cudnn_cu13-[^#"]+manylinux[^#"]+whl' | sort -u | tail -3
curl -s --max-time 20 "https://mirrors.aliyun.com/pypi/simple/triton/" | grep -oE 'triton-[0-9.]+-cp312-cp312-manylinux[^#"]+whl' | sort -u | tail -3
curl -s --max-time 20 "https://mirrors.aliyun.com/pypi/simple/nvidia-cublas/" | grep -oE 'nvidia_cublas_cu13-[^#"]+manylinux[^#"]+whl' | sort -u | tail -2
