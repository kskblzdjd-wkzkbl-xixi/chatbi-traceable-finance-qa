# -*- coding: utf-8 -*-
"""Spawn isolated CHATBI server.py subprocess (port 8010, MySQL state backend, auth on) with env overrides."""
import json
import os
import subprocess
import sys

REPO = r'C:\Users\26647\Desktop\CHATBI-github'
OUT_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_PATH = os.path.join(OUT_DIR, 'server_8010.log')
PID_PATH = os.path.join(OUT_DIR, 'server_8010.pid')
ERR_PATH = os.path.join(OUT_DIR, 'server_8010.err.log')

ENV_OVERRIDES = {
    'PORT': '8010',
    'CHATBI_HOST': '127.0.0.1',
    'CHATBI_STATE_BACKEND': 'mysql',
    'CHATBI_WORKERS': '2',
    'CHATBI_MAX_QUEUE': '100',
    'CHATBI_MULTI_AGENT': '0',
    'CHATBI_AUTH_ENABLED': '1',
    'CHATBI_RBAC_ENABLED': '1',
    'CHATBI_AUTH_SECRET': 'test-secret',
    'CHATBI_ROLE_TOKENS': 'admin=tok-admin-123,finance=tok-fin-123,auditor=tok-aud-123',
    'CHATBI_ACCESS_TOKEN': 'tok-access-123',
    'PYTHONUNBUFFERED': '1',
    'PYTHONIOENCODING': 'utf-8',
}

env = os.environ.copy()
env.update(ENV_OVERRIDES)

out = open(LOG_PATH, 'ab')
err = open(ERR_PATH, 'ab')
flags = getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0) | getattr(subprocess, 'DETACHED_PROCESS', 0)
proc = subprocess.Popen(
    [sys.executable, 'server.py'],
    cwd=REPO, env=env, stdout=out, stderr=err, stdin=subprocess.DEVNULL,
    creationflags=flags,
)
with open(PID_PATH, 'w', encoding='ascii') as f:
    f.write(str(proc.pid))
meta = {'pid': proc.pid, 'env_overrides': ENV_OVERRIDES, 'log': LOG_PATH, 'err_log': ERR_PATH}
with open(os.path.join(OUT_DIR, 'server_8010_launch.json'), 'w', encoding='utf-8') as f:
    json.dump(meta, f, ensure_ascii=False, indent=2)
print(json.dumps(meta, ensure_ascii=False))
