#!/usr/bin/env bash
set -u
SP=/home/wsl/chatbi-vllm/lib/python3.12/site-packages
CUOBJ="$SP/triton/backends/nvidia/bin/cuobjdump"
SO="$SP/vllm/_C_stable_libtorch.abi3.so"
echo "=== cuobjdump -lelf (archs) count"
"$CUOBJ" -lelf "$SO" 2>&1 | head -20
echo "=== cuobjdump -lptx (ptx) count + first entries"
"$CUOBJ" -lptx "$SO" 2>&1 | head -12
echo "=== ptx version strings in so"
strings -a "$SO" | grep -E '^\.version [0-9]+\.[0-9]+' | sort | uniq -c | sort -rn | head -10
echo "=== grep target sm_ in ptx"
strings -a "$SO" | grep -oE '\.(target|version) [a-z0-9_.]+' | sort | uniq -c | sort -rn | head -12
