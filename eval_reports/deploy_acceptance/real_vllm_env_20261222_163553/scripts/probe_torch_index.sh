#!/usr/bin/env bash
set -u
for idx in cu130 cu131 cu129; do
  echo "=== index $idx"
  for pkg in torch torchvision torchaudio; do
    curl -s --max-time 20 "https://download.pytorch.org/whl/$idx/$pkg/" | grep -oE "$pkg-[0-9.]+(%2B|\\+)?cu[0-9]+-cp312-cp312-manylinux[^#\"]+" | grep -E 'torch-2\.14|torchvision-0\.29\.2|torchaudio-2\.11\.1' | sort -u | head -4
  done
done
echo "=== torch 2.14.0+cu130 cp312 x86_64 deps (from METADATA via pypi? show link)"
curl -s --max-time 20 "https://download.pytorch.org/whl/cu130/torch/" | grep -oE 'torch-2\.14\.0%2Bcu130-cp312-cp312-manylinux_2_28_x86_64\.whl' | head -2
echo "=== check torchvision 0.29.2 any index"
curl -s --max-time 20 "https://download.pytorch.org/whl/torchvision/" | grep -oE 'torchvision-0\.29\.2[^#\"]+' | sort -u | head -5
