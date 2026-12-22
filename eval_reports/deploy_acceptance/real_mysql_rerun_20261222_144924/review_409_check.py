# -*- coding: utf-8 -*-
"""Verify duplicate review decision returns 409 and does not write new review_events."""
import json
import os
import sys
import time
import urllib.error
import urllib.request

REPO = r'C:\Users\26647\Desktop\CHATBI-github'
sys.path.insert(0, REPO)
import pymysql
import settings

OUT_DIR = os.path.dirname(os.path.abspath(__file__))
BASE = 'http://127.0.0.1:8010'
ADMIN = 'tok-admin-123'


def call(method, path, payload=None, timeout=30):
    data = json.dumps(payload, ensure_ascii=False).encode('utf-8') if payload is not None else None
    headers = {'Accept': 'application/json', 'Authorization': f'Bearer {ADMIN}', 'X-Access-Token': ADMIN}
    if data is not None:
        headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode('utf-8', 'replace')
            status = resp.status
    except urllib.error.HTTPError as e:
        status = e.code
        raw = e.read().decode('utf-8', 'replace')
    except Exception as e:
        return 0, f'{type(e).__name__}: {e}'
    try:
        return status, json.loads(raw)
    except Exception:
        return status, raw


out = {'ts': time.time()}
conn = pymysql.connect(**settings.DB)
conn.autocommit(True)
out['cleanup_prior_rerun_seeds'] = {}
try:
    marker = f'[RERUN-ACCEPTANCE-SEED-409-{int(time.time())}]'
    job_id = marker
    with conn.cursor(pymysql.cursors.DictCursor) as cur:
        # remove only previous seeds created by this script (clean evidence, no other review data exists)
        cur.execute("SELECT id FROM review_queue WHERE job_id LIKE '[RERUN-ACCEPTANCE-SEED-409-%%]'")
        old_ids = [r['id'] for r in cur.fetchall()]
        if old_ids:
            fmt = ','.join(['%s'] * len(old_ids))
            cur.execute(f'DELETE FROM review_events WHERE review_id IN ({fmt})', old_ids)
            cur.execute(f'DELETE FROM review_queue WHERE id IN ({fmt})', old_ids)
        cur.execute('SELECT COUNT(*) AS c FROM review_events')
        events_left = int(cur.fetchone()['c'])
        out['cleanup_prior_rerun_seeds'] = {'deleted_ids': old_ids, 'events_after_cleanup': events_left}
        cur.execute(
            "INSERT INTO review_queue (ts, job_id, session_id, question, intent, answer, sql_text, "
            "meta_json, status) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'pending')",
            (time.time(), job_id, 'rerun-acceptance', marker + ' 请确认由 admin 批准，再以 rejected 重复决定应返回 409',
             'sql', 'seed answer', 'SELECT 1', '{}'))
        seed_id = cur.lastrowid
        conn.commit()
        out['seed_id'] = int(seed_id)
        cur.execute('SELECT COUNT(*) c FROM review_events')
        out['events_before'] = int(cur.fetchone()['c'])

        # 1) approve via admin token
        st1, body1 = call('POST', f'/api/review/{seed_id}/decision',
                          {'decision': 'approved', 'note': 'rerun approve'})
        out['approve_http_status'] = st1
        out['approve_body'] = body1
        cur.execute('SELECT COUNT(*) c FROM review_events')
        out['events_after_approve'] = int(cur.fetchone()['c'])

        cur.execute('SELECT status, reviewer, decision_note, decided_ts FROM review_queue WHERE id=%s', (seed_id,))
        out['row_after_approve'] = cur.fetchone()

        # 2) duplicate decision (reject) on already-approved item -> expect 409
        st2, body2 = call('POST', f'/api/review/{seed_id}/decision',
                          {'decision': 'rejected', 'note': 'rerun duplicate reject'})
        out['duplicate_http_status'] = st2
        out['duplicate_body'] = body2
        cur.execute('SELECT COUNT(*) c FROM review_events')
        out['events_after_duplicate'] = int(cur.fetchone()['c'])

        cur.execute('SELECT status, reviewer, decision_note, decided_ts FROM review_queue WHERE id=%s', (seed_id,))
        out['row_after_duplicate'] = cur.fetchone()

        # 3) non-existent id -> expect 404
        st3, body3 = call('POST', '/api/review/999999/decision', {'decision': 'approved', 'note': 'x'})
        out['missing_id_http_status'] = st3
        out['missing_id_body'] = body3

        # 4) review events for this seed
        cur.execute('SELECT id, review_id, job_id, action, reviewer, role, note FROM review_events '
                    'WHERE review_id=%s ORDER BY id', (seed_id,))
        out['events_for_seed'] = cur.fetchall()

    out['checks'] = {
        'approve_200': st1 == 200,
        'approve_wrote_one_event': out['events_after_approve'] == out['events_before'] + 1,
        'duplicate_409': st2 == 409,
        'duplicate_no_new_event': out['events_after_duplicate'] == out['events_after_approve'],
        'duplicate_keeps_approved': (out['row_after_duplicate'] or {}).get('status') == 'approved',
        'duplicate_keeps_reviewer': (out['row_after_duplicate'] or {}).get('reviewer') == (out['row_after_approve'] or {}).get('reviewer'),
        'missing_404': st3 == 404,
        'only_approve_event_for_seed': len(out['events_for_seed']) == 1 and out['events_for_seed'][0].get('action') == 'approved',
    }
    out['all_pass'] = all(out['checks'].values())
except Exception as e:
    out['error'] = f'{type(e).__name__}: {e}'
finally:
    conn.close()

with open(os.path.join(OUT_DIR, 'review_409.json'), 'w', encoding='utf-8') as f:
    json.dump(out, f, ensure_ascii=False, indent=2, default=str)
print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
