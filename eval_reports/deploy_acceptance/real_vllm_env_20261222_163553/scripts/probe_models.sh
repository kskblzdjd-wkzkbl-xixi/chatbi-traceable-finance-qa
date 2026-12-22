#!/usr/bin/env bash
set -u
for m in Qwen/Qwen3-4B-Instruct-2507-AWQ Qwen/Qwen3-4B-AWQ Qwen/Qwen3-4B-Instruct-2507 Qwen/Qwen3-4B Qwen/Qwen3-4B-Instruct-2507-GGUF; do
  echo "== $m"
  curl -s --max-time 25 "https://hf-mirror.com/api/models/$m" | python3 -c '
import sys, json
try:
    d = json.load(sys.stdin)
except Exception as e:
    print("parse error", e); sys.exit(0)
print("id:", d.get("id"), "error:", d.get("error", ""))
print("files:", [s.get("rfilename") for s in d.get("siblings", [])][:16])
'
done
echo "=== modelscope"
for m in Qwen/Qwen3-4B-Instruct-2507-AWQ Qwen/Qwen3-4B-Instruct-2507 Qwen/Qwen3-4B-AWQ; do
  echo "== $m"
  curl -s --max-time 25 "https://www.modelscope.cn/api/v1/models/$m/repo/files?Revision=master&Recursive=true" | python3 -c '
import sys, json
try:
    d = json.load(sys.stdin)
except Exception as e:
    print("parse error", e); sys.exit(0)
print("code:", d.get("Code"), "msg:", d.get("Message", ""))
for f in (d.get("Data") or {}).get("Files", []):
    print("  ", f.get("Path"), f.get("Size"))
'
done
echo "=== pytorch wheel cp312"
for pkg in torch torchvision torchaudio; do
  curl -s --max-time 25 "https://download.pytorch.org/whl/cu130/$pkg/" | grep -oE "$pkg-[0-9.]+%2Bcu130-cp312-cp312-manylinux[^#\"]+" | sort -u | head -6
done
