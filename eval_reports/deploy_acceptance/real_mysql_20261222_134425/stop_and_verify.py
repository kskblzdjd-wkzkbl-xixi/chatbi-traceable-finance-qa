# -*- coding: utf-8 -*-
"""Stop the restarted 8010 server python process (PID passed via argv), verify 8010 closed and 8000 untouched."""
import json
import os
import socket
import subprocess
import sys
import time

OUT_DIR = os.path.dirname(os.path.abspath(__file__))
pid = sys.argv[1] if len(sys.argv) > 1 else '5612'
out = {'pid': pid}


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


out['port_8010_before'] = probe(8010)
out['port_8000_before'] = probe(8000)
r = subprocess.run(['taskkill', '/PID', pid, '/T', '/F'], capture_output=True, text=True)
out['taskkill_rc'] = r.returncode
out['taskkill_stdout'] = r.stdout.strip()
out['taskkill_stderr'] = r.stderr.strip()
time.sleep(2)
out['port_8010_after'] = probe(8010)
out['port_8000_after'] = probe(8000)
r2 = subprocess.run(['tasklist', '/FI', 'PID eq 54808', '/FO', 'CSV', '/NH'], capture_output=True, text=True)
out['pid_54808_line'] = r2.stdout.strip()
r3 = subprocess.run(['tasklist', '/FI', 'IMAGENAME eq python.exe', '/FO', 'CSV', '/NH'], capture_output=True, text=True)
out['python_processes_after'] = [ln for ln in r3.stdout.splitlines() if ln.strip()]
with open(os.path.join(OUT_DIR, 'stop_verify.json'), 'w', encoding='utf-8') as f:
    json.dump(out, f, ensure_ascii=False, indent=2)
print(json.dumps(out, ensure_ascii=False, indent=2))
