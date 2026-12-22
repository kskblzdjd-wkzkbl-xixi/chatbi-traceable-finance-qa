#!/usr/bin/env bash
echo '--- cgroup cpu ---'
cat /sys/fs/cgroup/cpu.max 2>/dev/null || cat /sys/fs/cgroup/cpu/cpu.cfs_quota_us 2>/dev/null || true
lscpu | grep -E '^CPU\(s\)|Model name|Thread|Core' | head -8
echo '--- embedding implementation files ---'
ls /home/wsl/xinference-venv/lib/python3.12/site-packages/xinference/model/embedding/
echo '--- sentence transformer core ---'
sed -n '1,160p' /home/wsl/xinference-venv/lib/python3.12/site-packages/xinference/model/embedding/sentence_transformers/core.py 2>/dev/null
echo '--- server log tail ---'
tail -30 /home/wsl/.xinference/logs/xinference.log
