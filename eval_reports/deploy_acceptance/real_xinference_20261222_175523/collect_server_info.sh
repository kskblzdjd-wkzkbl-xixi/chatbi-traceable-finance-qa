#!/usr/bin/env bash
EVID=/mnt/c/Users/26647/Desktop/CHATBI-github/eval_reports/deploy_acceptance/real_xinference_20261222_175523
OUT="$EVID/server_info.txt"
{
  echo "timestamp=$(date '+%Y-%m-%d %H:%M:%S %Z')"
  echo "--- versions ---"
  /home/wsl/xinference-venv/bin/python - <<'PY'
import torch, xinference, transformers, sentence_transformers
print('python', __import__('sys').version.split()[0])
print('torch', torch.__version__, 'cuda_available', torch.cuda.is_available())
print('xinference', xinference.__version__)
print('transformers', transformers.__version__)
print('sentence_transformers', sentence_transformers.__version__)
PY
  echo "--- listening ---"
  ss -ltnp 2>/dev/null | grep -E ':9997|Model'
  echo "--- processes ---"
  ps -eo pid,pcpu,rss,etime,args | grep -E 'xinference-local|start_local|Model: bge-m3' | grep -v grep
  echo "--- model path files ---"
  ls -l /home/wsl/models/bge-m3 /home/wsl/models/bge-m3/1_Pooling
  echo "--- v1/models ---"
  cat "$EVID/v1_models.json"; echo
} > "$OUT" 2>&1

echo '--- filtered server log (current run >= 10:12Z) ---'
awk '$0 >= "2026-12-22T10:12"' /home/wsl/.xinference/logs/xinference.log | grep -v 'setup token' > "$EVID/xinference_server_run.log"
tail -5 "$EVID/xinference_server_run.log"

# install log from Windows C:\tmp copy path via /mnt/c/tmp if present
if [ -f /mnt/c/tmp/xinference_install_pw.log ]; then
  cp /mnt/c/tmp/xinference_install_pw.log "$EVID/install_xinference.log"
  echo "copied install_xinference.log"
fi
ls -la "$EVID"
