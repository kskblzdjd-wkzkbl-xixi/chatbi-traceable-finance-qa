#!/usr/bin/env bash
echo '--- model actor threads/env ---'
grep -E 'Threads|VmRSS' /proc/25271/status 2>/dev/null
tr '\0' '\n' < /proc/25271/environ 2>/dev/null | grep -Ei 'OMP|MKL|BLAS|TORCH|THREAD' || echo 'no thread env'
echo '--- xinference thread/dtype options ---'
grep -RIn 'set_num_threads\|OMP_NUM_THREADS\|num_threads\|torch_dtype\|bfloat16' /home/wsl/xinference-venv/lib/python3.12/site-packages/xinference/model/embedding/sentence_transformers /home/wsl/xinference-venv/lib/python3.12/site-packages/xinference/model/embedding/core.py 2>/dev/null | head -40
echo '--- launch help dtype/quant ---'
/home/wsl/xinference-venv/bin/xinference launch --help 2>&1 | grep -Ei -A2 'dtype|quantization|batch|thread' | head -60
echo '--- actor cpu now ---'
ps -o pid,pcpu,etime,stat,cmd -p 25271 2>/dev/null
