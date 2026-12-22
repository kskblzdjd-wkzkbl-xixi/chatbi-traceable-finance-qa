#!/usr/bin/env bash
set -u
for pkg in torch torchvision torchaudio; do
  echo "== $pkg cu132"
  curl -s --max-time 25 "https://download.pytorch.org/whl/cu132/$pkg/" | grep -oE "$pkg-[0-9.]+(%2B|\\+)?cu132-(cp312-cp312|py3-none)-manylinux[^#\"]+" | grep -E 'torch-2\.14\.0|torchvision-0\.29\.2|torchaudio-2\.11\.1' | sort -u | head -4
done
echo "== torch cu130 2.14.0 deps"
curl -s --max-time 25 "https://download.pytorch.org/whl/cu130/torch-2.14.0%2Bcu130-cp312-cp312-manylinux_2_28_x86_64.whl.metadata" | head -30
