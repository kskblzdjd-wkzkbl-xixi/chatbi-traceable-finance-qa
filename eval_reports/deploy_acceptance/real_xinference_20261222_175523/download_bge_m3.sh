#!/usr/bin/env bash
set -u
DEST=/home/wsl/models/bge-m3
BASE='https://www.modelscope.cn/models/BAAI/bge-m3/resolve/master'
mkdir -p "$DEST/1_Pooling"
FILES=(
  config.json
  config_sentence_transformers.json
  modules.json
  sentence_bert_config.json
  tokenizer.json
  tokenizer_config.json
  special_tokens_map.json
  sentencepiece.bpe.model
  1_Pooling/config.json
  colbert_linear.pt
  sparse_linear.pt
  pytorch_model.bin
)
echo "[$(date +%T)] start download to $DEST"
for f in "${FILES[@]}"; do
  out="$DEST/$f"
  mkdir -p "$(dirname "$out")"
  code=$(curl -sL --retry 5 --retry-delay 2 -C - --max-time 1800 -o "$out" -w '%{http_code}' "$BASE/$f")
  echo "[$(date +%T)] $f http=$code size=$(stat -c%s "$out" 2>/dev/null || echo 0)"
done
echo "[$(date +%T)] ALL DONE"
ls -lh "$DEST"
du -sh "$DEST"
