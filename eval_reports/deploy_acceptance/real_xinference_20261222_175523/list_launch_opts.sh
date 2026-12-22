#!/usr/bin/env bash
/home/wsl/xinference-venv/bin/xinference launch --help 2>&1 | grep -E '^\s+-' | sed 's/  */ /g'
echo '--- current actor cpu ---'
top -b -n 2 -d 1 -p 25271 2>/dev/null | grep -E '25271|PID' | tail -3
echo '--- base.py load section ---'
sed -n '60,165p' /home/wsl/xinference-venv/lib/python3.12/site-packages/xinference/model/embedding/sentence_transformers/adapters/base.py
echo '--- kwargs handling in core/model ---'
grep -RIn 'torch_dtype\|model_config\|engine_kwargs\|kwargs.get' /home/wsl/xinference-venv/lib/python3.12/site-packages/xinference/core/model.py /home/wsl/xinference-venv/lib/python3.12/site-packages/xinference/model/embedding/core.py 2>/dev/null | head -40
