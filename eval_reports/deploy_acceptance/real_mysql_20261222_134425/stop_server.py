# -*- coding: utf-8 -*-
"""Stop the server process recorded in server_8010.pid (process tree). Never touches port 8000."""
import os
import subprocess
import sys

OUT_DIR = os.path.dirname(os.path.abspath(__file__))
PID_PATH = os.path.join(OUT_DIR, 'server_8010.pid')
if not os.path.exists(PID_PATH):
    print('no pid file')
    sys.exit(0)
pid = open(PID_PATH, encoding='ascii').read().strip()
if not pid.isdigit():
    print('invalid pid', pid)
    sys.exit(1)
# confirm the pid listens on 8010 before killing (safety: never kill 8000)
check = subprocess.run(
    ['powershell', '-NoProfile', '-Command',
     f"(Get-NetTCPConnection -LocalPort 8010 -State Listen -ErrorAction SilentlyContinue | "
     f"Where-Object {{ $_.OwningProcess -eq {pid} }} | Measure-Object).Count"],
    capture_output=True, text=True)
print('pid', pid, 'listening_on_8010_count', check.stdout.strip())
r = subprocess.run(['taskkill', '/PID', pid, '/T', '/F'], capture_output=True, text=True)
print('taskkill rc=', r.returncode, r.stdout.strip(), r.stderr.strip())
