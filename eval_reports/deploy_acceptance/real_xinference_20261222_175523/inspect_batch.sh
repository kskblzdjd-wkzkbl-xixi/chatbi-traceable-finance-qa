#!/usr/bin/env bash
echo '--- log lines around embedding requests ---'
grep -n 'embedding\|embed\|Leave \|elapsed' /home/wsl/.xinference/logs/xinference.log | tail -40
echo '--- BatchMixin ---'
sed -n '1,200p' /home/wsl/xinference-venv/lib/python3.12/site-packages/xinference/model/batch.py 2>/dev/null
echo '--- adapters encode ---'
grep -RIn 'def encode' -A 80 /home/wsl/xinference-venv/lib/python3.12/site-packages/xinference/model/embedding/sentence_transformers/adapters/ 2>/dev/null | head -120
