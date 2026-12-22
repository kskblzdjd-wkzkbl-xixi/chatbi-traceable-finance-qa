# -*- coding: utf-8 -*-
"""Stop rerun 8010 server by PID, verify port 8010 closed and 8000/PID 54808 untouched."""
import json
import os
import socket
import subprocess
import sys
import time

OUT_DIR = os.path.dirname(os.path.abspath(__file__))
pid = sys.argv[1] if len(sys.argv) > 1 else '61988'
out = {'pid': pid, 'stopped_at': time.time()}


def probe(p):
    s = socket.socket()
    s.settimeout(1.5)
    try:
        s.connect(('127.0.0.1', p))
        return 'OPEN'
    except Exception as e:
        return 'CLOSED:' + type(e).__name__
    finally:
        s.close()


def pids_on(port):
    try:
        r = subprocess.run(
            ['powershell', '-NoProfile', '-Command',
             f"(Get-NetTCPConnection -LocalPort {port} -State Listen -ErrorAction SilentlyContinue | "
             f"Select-Object -ExpandProperty OwningProcess) -join ','"],
            capture_output=True, text=True, timeout=30)
        return r.stdout.strip()
    except Exception as e:
        return f'ERR:{e}'


out['port_8010_before'] = probe(8010)
out['port_8000_before'] = probe(8000)
out['pid_8000_before'] = pids_on(8000)
r = subprocess.run(['taskkill', '/PID', pid, '/T', '/F'], capture_output=True, text=True)
out['taskkill_rc'] = r.returncode
out['taskkill_stdout'] = r.stdout.strip()
out['taskkill_stderr'] = r.stderr.strip()
time.sleep(2.5)
out['port_8010_after'] = probe(8010)
out['port_8000_after'] = probe(8000)
out['pid_8010_after'] = pids_on(8010)
out['pid_8000_after'] = pids_on(8000)
r2 = subprocess.run(['tasklist', '/FI', 'PID eq 54808', '/FO', 'CSV', '/NH'], capture_output=True, text=True)
out['pid_54808_line'] = r2.stdout.strip()
with open(os.path.join(OUT_DIR, 'stop_verify.json'), 'w', encoding='utf-8') as f:
    json.dump(out, f, ensure_ascii=False, indent=2)
print(json.dumps(out, ensure_ascii=False, indent=2))
