#!/usr/bin/env bash
echo '--- batch.py ---'
sed -n '1,160p' /home/wsl/xinference-venv/lib/python3.12/site-packages/xinference/model/batch.py 2>/dev/null
echo '--- adapters files ---'
ls /home/wsl/xinference-venv/lib/python3.12/site-packages/xinference/model/embedding/sentence_transformers/adapters/
echo '--- encode snippets ---'
grep -RIn 'batch_size\|max_batch_size\|encode(' /home/wsl/xinference-venv/lib/python3.12/site-packages/xinference/model/embedding/sentence_transformers/adapters/*.py | head -60
echo '--- recent log after 10:17 ---'
awk '$0 ~ /2026-12-22T10:1[7-9]/ || $0 ~ /2026-12-22T10:2/' /home/wsl/.xinference/logs/xinference.log | grep -Ei 'embedding|request|elapsed|error|warn' | tail -30
