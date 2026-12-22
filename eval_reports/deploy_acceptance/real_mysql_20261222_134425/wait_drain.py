# -*- coding: utf-8 -*-
"""Wait until MySQL jobs has no queued/running rows (drain), print progress every 30s."""
import sys
import time

REPO = r'C:\Users\26647\Desktop\CHATBI-github'
sys.path.insert(0, REPO)
import pymysql
import settings

max_wait = float(sys.argv[1]) if len(sys.argv) > 1 else 420.0
t0 = time.time()
last_print = 0.0
while time.time() - t0 < max_wait:
    conn = pymysql.connect(**settings.DB)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT status, COUNT(*) FROM jobs GROUP BY status")
            counts = {r[0]: int(r[1]) for r in cur.fetchall()}
            cur.execute("SELECT COUNT(*) FROM audit")
            audit_n = int(cur.fetchone()[0])
    finally:
        conn.close()
    active = counts.get('queued', 0) + counts.get('running', 0)
    if time.time() - last_print >= 20 or active == 0:
        print(f"t+{round(time.time()-t0,1)}s counts={counts} audit={audit_n} active={active}", flush=True)
        last_print = time.time()
    if active == 0:
        print('DRAINED')
        break
    time.sleep(2.0)
else:
    print('DRAIN_TIMEOUT counts=', counts)
