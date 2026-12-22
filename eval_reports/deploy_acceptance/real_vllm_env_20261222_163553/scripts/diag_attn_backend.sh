#!/usr/bin/env bash
set -u
SP=/home/wsl/chatbi-vllm/lib/python3.12/site-packages
echo "=== attention backend env/override"
grep -rn "VLLM_ATTENTION_BACKEND" "$SP/vllm/config/"*.py "$SP/vllm/platforms/"*.py "$SP/vllm/envs.py" 2>/dev/null | head -15
echo "=== backend enum values"
grep -rn "TRITON_ATTN\|FLASH_ATTN\|FLEX_ATTENTION" "$SP/vllm/v1/attention/backends/__init__.py" 2>/dev/null | head -10
grep -rn "class _Backend\|class AttentionBackendEnum\|TRITON_ATTN" "$SP/vllm/attention/backends/registry.py" 2>/dev/null | head -20
ls "$SP/vllm/v1/attention/backends" 2>/dev/null | head -30
echo "=== triton_attn exists?"
ls "$SP/vllm/v1/attention/backends" 2>/dev/null | grep -i triton
