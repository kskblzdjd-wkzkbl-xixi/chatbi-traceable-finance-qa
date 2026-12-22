# -*- coding: utf-8 -*-
"""Dump MySQL state summary to JSON (argv[1]=output name; optional argv[2]=created_since epoch)."""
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
created_since = float(sys.argv[2]) if len(sys.argv) > 2 else None

conn = pymysql.connect(**settings.DB)
snap = {'ts': time.time(), 'created_since': created_since}
try:
    with conn.cursor(pymysql.cursors.DictCursor) as cur:
        for t in ('jobs', 'audit', 'feedback', 'query_log', 'review_queue', 'review_events'):
            cur.execute(f"SELECT COUNT(*) c FROM `{t}`")
            snap[f'{t}_count'] = int(cur.fetchone()['c'])

        cur.execute("SELECT status, COUNT(*) c FROM jobs GROUP BY status")
        snap['jobs_by_status'] = {str(r['status']): int(r['c']) for r in cur.fetchall()}

        cur.execute("SELECT COUNT(*) c FROM jobs WHERE status='done' AND (result_json IS NULL OR result_json='')")
        snap['done_jobs_without_result'] = int(cur.fetchone()['c'])

        cur.execute("SELECT COUNT(*) c FROM audit a JOIN jobs j ON a.job_id=j.job_id "
                    "WHERE j.status='done' AND NOT EXISTS (SELECT 1 FROM audit a2 WHERE a2.job_id=j.job_id)")
        snap['done_jobs_without_audit'] = int(cur.fetchone()['c'])

        cur.execute("SELECT COUNT(*) c FROM jobs j LEFT JOIN query_log q ON q.job_id=j.job_id WHERE q.job_id IS NULL")
        snap['jobs_without_query_log'] = int(cur.fetchone()['c'])

        cur.execute("SELECT COUNT(*) c FROM query_log q LEFT JOIN jobs j ON q.job_id=j.job_id WHERE j.job_id IS NULL")
        snap['query_log_without_job'] = int(cur.fetchone()['c'])

        cur.execute("SELECT status, COUNT(*) c FROM query_log GROUP BY status")
        snap['query_log_by_status'] = {str(r['status']): int(r['c']) for r in cur.fetchall()}

        cur.execute("SELECT intent, COUNT(*) c FROM audit GROUP BY intent")
        snap['audit_by_intent'] = {str(r['intent']): int(r['c']) for r in cur.fetchall()}

        cur.execute("SELECT COUNT(*) c FROM audit a LEFT JOIN jobs j ON a.job_id=j.job_id WHERE j.job_id IS NULL")
        snap['audit_without_job'] = int(cur.fetchone()['c'])
        # audit rows per done job >1 check
        cur.execute("SELECT COUNT(*) c FROM (SELECT job_id, COUNT(*) n FROM audit GROUP BY job_id HAVING n>1) x")
        snap['jobs_with_multiple_audit'] = int(cur.fetchone()['c'])

        cur.execute("SELECT COUNT(*) c FROM jobs WHERE worker_id IS NOT NULL")
        snap['jobs_with_worker_id_nonnull'] = int(cur.fetchone()['c'])
        cur.execute("SELECT DISTINCT worker_id FROM jobs WHERE worker_id IS NOT NULL")
        snap['distinct_worker_ids_nonnull_now'] = [r['worker_id'] for r in cur.fetchall()]

        cur.execute("SELECT session_id, COUNT(*) c FROM jobs WHERE status IN ('queued','running') GROUP BY session_id HAVING c > 1")
        snap['sessions_with_multiple_active_jobs'] = cur.fetchall()

        if created_since is not None:
            cur.execute("SELECT COUNT(*) c FROM jobs WHERE created >= %s", (created_since,))
            snap['jobs_created_since'] = int(cur.fetchone()['c'])
            cur.execute("SELECT status, COUNT(*) c FROM jobs WHERE created >= %s GROUP BY status", (created_since,))
            snap['jobs_created_since_by_status'] = {str(r['status']): int(r['c']) for r in cur.fetchall()}
            cur.execute("SELECT COUNT(*) c FROM jobs WHERE created >= %s AND session_id LIKE 'load-%%'", (created_since,))
            snap['jobs_created_since_load_sessions'] = int(cur.fetchone()['c'])
            cur.execute("SELECT job_id, session_id, status, created, started, finished, worker_id "
                        "FROM jobs WHERE created >= %s ORDER BY created ASC", (created_since,))
            snap['jobs_created_since_list'] = [
                {'job_id': r['job_id'], 'session_id': r['session_id'], 'status': r['status'],
                 'created': round(r['created'], 2) if r['created'] else None,
                 'started': round(r['started'], 2) if r['started'] else None,
                 'finished': round(r['finished'], 2) if r['finished'] else None,
                 'worker_id': r['worker_id']} for r in cur.fetchall()]

        cur.execute("SELECT id, job_id, status, reviewer, decision_note, decided_ts FROM review_queue ORDER BY id")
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
print(json.dumps({k: v for k, v in snap.items()
                  if k not in ('review_queue_rows', 'review_events_rows', 'jobs_created_since_list')},
                 ensure_ascii=False, indent=2, default=str))
print('written', path)
