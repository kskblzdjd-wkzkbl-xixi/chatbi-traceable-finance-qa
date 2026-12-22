# -*- coding: utf-8 -*-
"""Sample MySQL jobs table while load test runs: worker_id / lease_until / status counts."""
import json
import os
import sys
import time

REPO = r'C:\Users\26647\Desktop\CHATBI-github'
sys.path.insert(0, REPO)
import pymysql
import settings

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'db_sampler.jsonl')
DURATION = float(sys.argv[1]) if len(sys.argv) > 1 else 600.0
deadline = time.time() + DURATION
max_running = 0
workers_seen = set()
lease_seen = 0
running_with_worker = 0
running_samples = []

with open(OUT, 'w', encoding='utf-8') as f:
    while time.time() < deadline:
        try:
            conn = pymysql.connect(**settings.DB)
            try:
                with conn.cursor(pymysql.cursors.DictCursor) as cur:
                    cur.execute("SELECT status, COUNT(*) c FROM jobs GROUP BY status")
                    counts = {r['status']: int(r['c']) for r in cur.fetchall()}
                    cur.execute(
                        "SELECT job_id, worker_id, started, lease_until FROM jobs WHERE status='running'")
                    running = cur.fetchall()
            finally:
                conn.close()
        except Exception as e:
            f.write(json.dumps({'ts': time.time(), 'error': f'{type(e).__name__}: {e}'}) + '\n')
            f.flush()
            time.sleep(0.5)
            continue
        rec = {'ts': round(time.time(), 3), 'counts': counts,
               'running': [{'job_id': r['job_id'], 'worker_id': r['worker_id'],
                            'lease_until': round(r['lease_until'], 2) if r['lease_until'] else None}
                           for r in running]}
        f.write(json.dumps(rec, ensure_ascii=False) + '\n')
        f.flush()
        if len(running) > max_running:
            max_running = len(running)
        for r in running:
            if r['worker_id']:
                workers_seen.add(r['worker_id'])
                running_with_worker += 1
            if r['lease_until']:
                lease_seen += 1
        if running:
            running_samples.append(rec)
        time.sleep(0.4)

summary = {
    'duration_s': DURATION,
    'max_running_observed': max_running,
    'worker_ids_seen': sorted(workers_seen),
    'worker_id_observed_on_running_rows': running_with_worker,
    'lease_until_nonnull_on_running_rows': lease_seen,
    'samples_with_running': len(running_samples),
    'first_running_sample': running_samples[0] if running_samples else None,
    'last_running_sample': running_samples[-1] if running_samples else None,
}
with open(os.path.join(os.path.dirname(OUT), 'db_sampler_summary.json'), 'w', encoding='utf-8') as f:
    json.dump(summary, f, ensure_ascii=False, indent=2)
print(json.dumps(summary, ensure_ascii=False, indent=2))
