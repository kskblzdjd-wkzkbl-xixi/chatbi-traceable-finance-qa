# -*- coding: utf-8 -*-
"""After stopping 8010 server: force lease_until of ONE running job into the past (simulated dead worker lease expiry),
record before/after, to verify restart reclaim_expired_jobs() picks it up."""
import json
import os
import sys
import time

REPO = r'C:\Users\26647\Desktop\CHATBI-github'
sys.path.insert(0, REPO)
import pymysql
import settings

OUT_DIR = os.path.dirname(os.path.abspath(__file__))
conn = pymysql.connect(**settings.DB)
info = {}
try:
    with conn.cursor(pymysql.cursors.DictCursor) as cur:
        cur.execute("SELECT job_id, session_id, status, started, worker_id, lease_until "
                    "FROM jobs WHERE status='running' ORDER BY created ASC")
        running = cur.fetchall()
        info['running_before'] = [
            {k: (round(v, 1) if isinstance(v, float) else v) for k, v in r.items()} for r in running]
        if running:
            target = running[0]['job_id']
            cur.execute("UPDATE jobs SET lease_until=%s WHERE job_id=%s", (time.time() - 5.0, target))
            conn.commit()
            info['expired_job_id'] = target
            cur.execute("SELECT job_id, status, started, worker_id, lease_until FROM jobs WHERE job_id=%s", (target,))
            r = cur.fetchone()
            info['target_after_expire'] = {k: (round(v, 1) if isinstance(v, float) else v) for k, v in r.items()}
        else:
            info['expired_job_id'] = None
finally:
    conn.close()
with open(os.path.join(OUT_DIR, 'restart_lease_probe.json'), 'w', encoding='utf-8') as f:
    json.dump(info, f, ensure_ascii=False, indent=2)
print(json.dumps(info, ensure_ascii=False, indent=2))
