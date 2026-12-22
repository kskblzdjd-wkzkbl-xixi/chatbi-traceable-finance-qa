# -*- coding: utf-8 -*-
"""Probe running jobs + python process list + 8010 listener + log size."""
import os
import subprocess
import sys
import time

REPO = r'C:\Users\26647\Desktop\CHATBI-github'
sys.path.insert(0, REPO)
import pymysql
import settings

OUT_DIR = os.path.dirname(os.path.abspath(__file__))
now = time.time()
print('now', round(now, 1))
conn = pymysql.connect(**settings.DB)
try:
    with conn.cursor(pymysql.cursors.DictCursor) as cur:
        cur.execute("SELECT job_id, status, started, worker_id, lease_until FROM jobs WHERE status='running' ORDER BY created")
        for r in cur.fetchall():
            print('running', r['job_id'], r['worker_id'], 'lease_in_s', round((r['lease_until'] or 0) - now, 1))
        cur.execute("SELECT status, COUNT(*) c FROM jobs GROUP BY status")
        print('counts', {r['status']: r['c'] for r in cur.fetchall()})
finally:
    conn.close()

logp = os.path.join(OUT_DIR, 'server_8010_run.log')
print('log_size', os.path.getsize(logp), 'log_mtime_age_s', round(now - os.path.getmtime(logp), 1))
with open(logp, encoding='utf-8', errors='replace') as f:
    lines = f.read().splitlines()
print('log_lines', len(lines))
for ln in lines[-3:]:
    print('LOGTAIL', ln[:240])

r = subprocess.run([
    'powershell', '-NoProfile', '-Command',
    "Get-CimInstance Win32_Process -Filter \"name='python.exe'\" | "
    "Select-Object ProcessId,ParentProcessId,@{n='CL';e={$_.CommandLine.Substring(0,[Math]::Min(160,$_.CommandLine.Length))}} | Format-Table -AutoSize"
], capture_output=True, text=True)
print(r.stdout.strip()[:2000])
print('ERR', r.stderr.strip()[:500])
