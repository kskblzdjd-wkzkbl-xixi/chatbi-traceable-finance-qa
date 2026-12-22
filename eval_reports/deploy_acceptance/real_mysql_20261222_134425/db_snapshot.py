# -*- coding: utf-8 -*-
"""Dump MySQL state summary to JSON file (argv[1] = output filename)."""
import json
import os
import sys
import time

REPO = r'C:\Users\26647\Desktop\CHATBI-github'
sys.path.insert(0, REPO)
import pymysql
import settings

OUT_DIR = os.path.dirname(os.path.abspath(__file__))
name = sys.argv[1] if len(sys.argv) > 1 else 'db_snapshot.json'

conn = pymysql.connect(**settings.DB)
snap = {'ts': time.time()}
try:
    with conn.cursor(pymysql.cursors.DictCursor) as cur:
        for t in ('jobs', 'audit', 'feedback', 'query_log', 'review_queue', 'review_events'):
            cur.execute(f"SELECT COUNT(*) c FROM `{t}`")
            snap[f'{t}_count'] = int(cur.fetchone()['c'])

        cur.execute("SELECT status, COUNT(*) c FROM jobs GROUP BY status")
        snap['jobs_by_status'] = {r['status']: int(r['c']) for r in cur.fetchall()}

        cur.execute("SELECT COUNT(*) c FROM jobs WHERE status='done' AND (result_json IS NULL OR result_json='')")
        snap['done_jobs_without_result'] = int(cur.fetchone()['c'])

        cur.execute("SELECT COUNT(*) c FROM query_log q LEFT JOIN jobs j ON q.job_id=j.job_id WHERE j.job_id IS NULL")
        snap['query_log_without_job'] = int(cur.fetchone()['c'])

        cur.execute("SELECT status, COUNT(*) c FROM query_log GROUP BY status")
        snap['query_log_by_status'] = {str(r['status']): int(r['c']) for r in cur.fetchall()}

        cur.execute("SELECT intent, COUNT(*) c FROM audit GROUP BY intent")
        snap['audit_by_intent'] = {str(r['intent']): int(r['c']) for r in cur.fetchall()}

        cur.execute("SELECT COUNT(*) c FROM jobs j LEFT JOIN query_log q ON q.job_id=j.job_id WHERE q.job_id IS NULL")
        snap['jobs_without_query_log'] = int(cur.fetchone()['c'])

        cur.execute("SELECT COUNT(*) c FROM audit a LEFT JOIN jobs j ON a.job_id=j.job_id WHERE j.job_id IS NULL")
        snap['audit_without_job'] = int(cur.fetchone()['c'])

        cur.execute(
            "SELECT job_id, session_id, question, status, created, started, worker_id, lease_until "
            "FROM jobs WHERE status IN ('queued','running') ORDER BY created ASC")
        active = []
        for r in cur.fetchall():
            active.append({
                'job_id': r['job_id'], 'session_id': r['session_id'],
                'status': r['status'], 'created': round(r['created'], 1) if r['created'] else None,
                'started': round(r['started'], 1) if r['started'] else None,
                'worker_id': r['worker_id'],
                'lease_until': round(r['lease_until'], 1) if r['lease_until'] else None,
                'question': (r['question'] or '')[:40],
            })
        snap['active_jobs_count'] = len(active)
        snap['active_jobs_sample'] = active[:12]

        cur.execute("SELECT COUNT(*) c FROM jobs WHERE worker_id IS NOT NULL")
        snap['jobs_with_worker_id_ever_nonnull'] = int(cur.fetchone()['c'])

        cur.execute("SELECT DISTINCT worker_id FROM jobs WHERE worker_id IS NOT NULL")
        snap['distinct_worker_ids_nonnull_now'] = [r['worker_id'] for r in cur.fetchall()]

        cur.execute("SELECT session_id, COUNT(*) c FROM jobs WHERE status IN ('queued','running') GROUP BY session_id HAVING c > 1")
        snap['sessions_with_multiple_active_jobs'] = cur.fetchall()

        cur.execute("SELECT id, job_id, status, reviewer, role_note FROM (SELECT id, job_id, status, reviewer, decision_note AS role_note FROM review_queue ORDER BY id) x")
        snap['review_queue_rows'] = cur.fetchall()

        cur.execute("SELECT id, ts, review_id, job_id, action, reviewer, role, note FROM review_events ORDER BY id")
        snap['review_events_rows'] = cur.fetchall()

except Exception as e:
    snap['error'] = f'{type(e).__name__}: {e}'
finally:
    conn.close()

path = os.path.join(OUT_DIR, name)
with open(path, 'w', encoding='utf-8') as f:
    json.dump(snap, f, ensure_ascii=False, indent=2, default=str)
print(json.dumps({k: v for k, v in snap.items() if k not in ('review_queue_rows', 'review_events_rows', 'active_jobs_sample')},
                 ensure_ascii=False, indent=2))
print('review_queue_rows=', len(snap.get('review_queue_rows', [])),
      'review_events_rows=', len(snap.get('review_events_rows', [])))
print('written', path)
