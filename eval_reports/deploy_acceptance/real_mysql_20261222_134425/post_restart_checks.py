# -*- coding: utf-8 -*-
"""Post-restart verification: MySQL persistence via HTTP + lease reclaim/re-claim evidence."""
import json
import os
import sys
import time
import urllib.request
import urllib.error

REPO = r'C:\Users\26647\Desktop\CHATBI-github'
sys.path.insert(0, REPO)
import pymysql
import settings

OUT_DIR = os.path.dirname(os.path.abspath(__file__))
BASE = 'http://127.0.0.1:8010'
TOKEN = 'tok-admin-123'


def http_get(path, token=TOKEN, timeout=60.0):
    req = urllib.request.Request(BASE + path, headers={
        'Accept': 'application/json', 'Authorization': 'Bearer ' + token,
        'X-Access-Token': token})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode('utf-8', 'replace'))
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode('utf-8', 'replace')[:300]
    except Exception as e:
        return 0, f'{type(e).__name__}: {e}'


def db_query(sql, params=None):
    conn = pymysql.connect(**settings.DB)
    try:
        with conn.cursor(pymysql.cursors.DictCursor) as cur:
            cur.execute(sql, params or ())
            rows = cur.fetchall()
        conn.commit()
        return rows
    finally:
        conn.close()


out = {}

# health + persistence through HTTP
s, b = http_get('/api/health', token='')
out['health'] = {'http': s, 'body': b}

# pick a previously done job (from load-20 file)
lt = json.load(open(os.path.join(OUT_DIR, 'load-20-ma0.json'), encoding='utf-8'))
done_jobs = [r['job_id'] for r in [] ]
# results aren't stored in load_test output; query DB for a done job from load-20 sessions
rows = db_query("SELECT job_id, session_id, status, result_json IS NOT NULL has_result FROM jobs "
                "WHERE status='done' AND session_id LIKE %s ORDER BY created ASC LIMIT 1", ('load-%',))
if rows:
    jid = rows[0]['job_id']
    s, b = http_get(f'/api/job/{jid}')
    res = (b or {}).get('result') if isinstance(b, dict) else None
    out['persisted_done_job_http'] = {
        'job_id': jid, 'http': s,
        'status': (b or {}).get('status') if isinstance(b, dict) else None,
        'intent': (res or {}).get('intent') if isinstance(res, dict) else None,
        'answer_len': len((res or {}).get('answer') or '') if isinstance(res, dict) else None,
        'sql_present': bool(str((res or {}).get('sql') or '').strip()) if isinstance(res, dict) else None,
    }

s, b = http_get('/api/review?status=all&limit=50')
items = (b or {}).get('items') if isinstance(b, dict) else []
out['persisted_review_list_http'] = {
    'http': s,
    'item_count': len(items),
    'items': [{'id': it.get('id'), 'status': it.get('status'), 'reviewer': it.get('reviewer'),
               'decision_note': it.get('decision_note')} for it in items],
    'review_stats': {k: (b or {}).get(k) for k in
                     ('review_pending', 'review_approved', 'review_rejected', 'review_total')}
    if isinstance(b, dict) else None,
    'events_count': len((b or {}).get('events') or []) if isinstance(b, dict) else None,
}

# reclaim / re-claim evidence for expired lease job
target = '9a971dfcb344'
for i in range(4):
    rows = db_query("SELECT job_id, status, worker_id, lease_until, started FROM jobs WHERE job_id=%s", (target,))
    r = rows[0] if rows else None
    out.setdefault('reclaimed_job_samples', []).append({
        'wait_s': i * 5,
        'status': r['status'] if r else None,
        'worker_id': r['worker_id'] if r else None,
        'lease_in_s': round((r['lease_until'] or 0) - time.time(), 1) if r and r['lease_until'] else None,
    })
    if r and r['status'] == 'running':
        break
    time.sleep(5)

# overall DB snapshot
rows = db_query("SELECT status, COUNT(*) c FROM jobs GROUP BY status")
out['jobs_by_status'] = {r['status']: int(r['c']) for r in rows}
rows = db_query("SELECT COUNT(*) c FROM audit")
out['audit_count'] = int(rows[0]['c'])
rows = db_query("SELECT COUNT(*) c FROM query_log")
out['query_log_count'] = int(rows[0]['c'])
rows = db_query("SELECT COUNT(*) c FROM review_queue")
out['review_queue_count'] = int(rows[0]['c'])
rows = db_query("SELECT COUNT(*) c FROM review_events")
out['review_events_count'] = int(rows[0]['c'])

with open(os.path.join(OUT_DIR, 'post_restart_checks.json'), 'w', encoding='utf-8') as f:
    json.dump(out, f, ensure_ascii=False, indent=2)
print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
