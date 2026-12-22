#!/usr/bin/env bash
set -u
SP=/home/wsl/chatbi-vllm/lib/python3.12/site-packages
CUOBJ="$SP/triton/backends/nvidia/bin/cuobjdump"
SO="$SP/vllm/_C_stable_libtorch.abi3.so"
cd /tmp && rm -f x_*.ptx
"$CUOBJ" -xptx all "$SO" >/dev/null 2>&1 || true
ls x_*.ptx 2>/dev/null | head -5
for f in $(ls x_*.ptx 2>/dev/null | head -3); do
  echo "== $f"
  head -8 "$f"
done
# check which ops are in vllm _custom_ops related to marlin repack
grep -n "gptq_marlin_repack" "$SP/vllm/_custom_ops.py" | head -5
sed -n "$(grep -n 'def gptq_marlin_repack' "$SP/vllm/_custom_ops.py" | head -1 | cut -d: -f1),+18p" "$SP/vllm/_custom_ops.py"
