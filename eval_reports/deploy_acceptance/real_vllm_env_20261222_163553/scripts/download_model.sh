#!/usr/bin/env bash
# usage: download_model.sh <org/model> <dest_dir>
set -u
REPO="$1"
DST="$2"
mkdir -p "$DST"
echo "[download] repo=$REPO dst=$DST start $(date -Is)"
LIST=$(curl -s --max-time 30 "https://www.modelscope.cn/api/v1/models/$REPO/repo/files?Revision=master&Recursive=true" | python3 -c '
import sys, json
d = json.load(sys.stdin)
for f in (d.get("Data") or {}).get("Files", []):
    print(f.get("Path") + "\t" + str(f.get("Size")))
')
if [ -z "$LIST" ]; then
  echo "[error] empty file list for $REPO"
  exit 1
fi
echo "$LIST" | while IFS=$'\t' read -r path size; do
  out="$DST/$path"
  mkdir -p "$(dirname "$out")"
  if [ -f "$out" ] && [ "$(stat -c%s "$out")" = "$size" ]; then
    echo "[skip] $path ($size bytes already ok)"
    continue
  fi
  echo "[get] $path ($size bytes)"
  curl -L --retry 5 --retry-delay 3 -C - -o "$out" "https://www.modelscope.cn/models/$REPO/resolve/master/$path"
  rc=$?
  got=$(stat -c%s "$out" 2>/dev/null || echo 0)
  echo "[done] $path rc=$rc got=$got/$size $(date -Is)"
done
echo "[download complete] $(date -Is)"
ls -la "$DST"
