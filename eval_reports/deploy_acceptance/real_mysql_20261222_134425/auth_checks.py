# -*- coding: utf-8 -*-
"""HTTP auth / RBAC / review decision checks against isolated 8010 server (MySQL backend, auth enabled)."""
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

BASE = 'http://127.0.0.1:8010'
OUT_DIR = os.path.dirname(os.path.abspath(__file__))
TOK = {'admin': 'tok-admin-123', 'finance': 'tok-fin-123',
       'auditor': 'tok-aud-123', 'access': 'tok-access-123'}


def http(method, path, payload=None, token=None, extra_headers=None, timeout=30.0):
    hdrs = {'Accept': 'application/json'}
    if payload is not None:
        hdrs['Content-Type'] = 'application/json'
    if token:
        hdrs['Authorization'] = 'Bearer ' + token
        hdrs['X-Access-Token'] = token
    if extra_headers:
        hdrs.update(extra_headers)
    data = json.dumps(payload, ensure_ascii=False).encode('utf-8') if payload is not None else None
    req = urllib.request.Request(BASE + path, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode('utf-8', 'replace')
            status = r.status
    except urllib.error.HTTPError as e:
        raw = e.read().decode('utf-8', 'replace')
        status = e.code
    except Exception as e:
        return 0, {'_transport_error': f'{type(e).__name__}: {e}'}
    try:
        body = json.loads(raw) if raw else None
    except Exception:
        body = raw[:500]
    return status, body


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


def seed_review(question_suffix):
    job_id = f'acceptance-seed-{question_suffix}-{int(time.time() * 1000)}'
    conn = pymysql.connect(**settings.DB)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """INSERT INTO review_queue(ts, job_id, session_id, question, intent, answer,
                                            sql_text, meta_json, status)
                   VALUES(%s,%s,%s,%s,%s,%s,%s,%s,'pending')""",
                (time.time(), job_id, 'acceptance-seed', f'[ACCEPTANCE-SEED-{question_suffix}] 测试待审核项',
                 'sql', 'seed answer (acceptance test data)', 'SELECT 1',
                 json.dumps({'verdict': 'uncertain', 'requires_human': True}, ensure_ascii=False)))
            rid = cur.lastrowid
            cur.execute(
                """INSERT INTO review_events(ts, review_id, job_id, action, reviewer, role, note)
                   VALUES(%s,%s,%s,'enqueued','system','','acceptance_seed')""",
                (time.time(), rid, job_id))
        conn.commit()
        return rid, job_id
    finally:
        conn.close()


results = []


def rec(name, passed, detail):
    results.append({'name': name, 'passed': bool(passed), 'detail': detail})
    print(('PASS' if passed else 'FAIL'), name, '-', detail)


# 1) no token -> 401
s, b = http('POST', '/api/chat', {'question': '测试', 'session_id': 'auth-none'}, token=None)
rec('chat_no_token_401', s == 401, f'HTTP {s} body={str(b)[:200]}')

# 2) invalid token -> 401
s, b = http('POST', '/api/chat', {'question': '测试', 'session_id': 'auth-bad'}, token='tok-invalid')
rec('chat_bad_token_401', s == 401, f'HTTP {s} body={str(b)[:200]}')

# 3) review list without token -> 401
s, b = http('GET', '/api/review?status=all', token=None)
rec('review_no_token_401', s == 401, f'HTTP {s} body={str(b)[:200]}')

# seed two pending review items
rid1, jid1 = seed_review('approve')
rid2, jid2 = seed_review('reject')
print('seeded review ids', rid1, rid2)

# 4) auditor chat with body role=admin (must not escalate)
q = '2026年二季度服务类收款合同税额合计多少？'
s, b = http('POST', '/api/chat', {'question': q, 'session_id': 'auth-auditor-1',
                                  'role': 'admin', 'dept': '总部'}, token=TOK['auditor'])
accepted = s == 200 and isinstance(b, dict) and b.get('job_id')
rec('auditor_chat_accepted', bool(accepted), f'HTTP {s} body={str(b)[:200]}')
job_id = b.get('job_id') if accepted else None
job_final = None
if job_id:
    deadline = time.time() + 180
    while time.time() < deadline:
        ps, pb = http('GET', f'/api/job/{job_id}', token=TOK['auditor'])
        if ps == 200 and pb.get('status') in ('done', 'error'):
            job_final = (ps, pb)
            break
        time.sleep(1.0)
    if job_final is None:
        rec('auditor_chat_done', False, 'timeout waiting for job')
    else:
        ps, pb = job_final
        res = pb.get('result') or {}
        rec('auditor_chat_done', pb.get('status') == 'done',
            f"status={pb.get('status')} intent={res.get('intent')} source={res.get('source')} "
            f"sql_present={bool(str(res.get('sql') or '').strip())} err={pb.get('error')}")
    rows = db_query("SELECT job_id,status,role,dept,worker_id,lease_until FROM jobs WHERE job_id=%s", (job_id,))
    row = rows[0] if rows else {}
    rec('auditor_role_not_escalated_by_body',
        row.get('role') == 'auditor' and row.get('dept') in (None, ''),
        f"db job row role={row.get('role')!r} dept={row.get('dept')!r} status={row.get('status')} "
        f"worker_id={row.get('worker_id')!r} lease_until={row.get('lease_until')!r}")

# 5) GET /api/review with auditor token
s, b = http('GET', '/api/review?status=all', token=TOK['auditor'])
ok_list = s == 200 and isinstance(b, dict) and any(it.get('id') == rid1 for it in (b.get('items') or []))
rec('auditor_review_list_200', ok_list,
    f"HTTP {s} total_items={len((b or {}).get('items') or []) if isinstance(b, dict) else 'n/a'} "
    f"review_total={(b or {}).get('review_total') if isinstance(b, dict) else 'n/a'}")

# 6) auditor decision with body role=admin -> must be 403 (no escalation)
s, b = http('POST', f'/api/review/{rid1}/decision',
            {'decision': 'approved', 'role': 'admin', 'reviewer': 'hacker', 'note': 'auditor escalation attempt'},
            token=TOK['auditor'])
rec('auditor_decision_forbidden_despite_body_role', s == 403, f'HTTP {s} body={str(b)[:200]}')
rows = db_query("SELECT status,reviewer FROM review_queue WHERE id=%s", (rid1,))
rec('auditor_decision_no_db_change', rows and rows[0]['status'] == 'pending',
    f'row={rows[0] if rows else None}')

# 7) access token (role user) on chat accepted; decision forbidden 403
s, b = http('POST', '/api/chat', {'question': '对甲签证为什么要三方确认？',
                                  'session_id': 'auth-user-1', 'role': 'admin'}, token=TOK['access'])
rec('access_token_user_chat_accepted', s == 200 and isinstance(b, dict) and bool(b.get('job_id')),
    f'HTTP {s} body={str(b)[:200]}')
user_job_id = b.get('job_id') if isinstance(b, dict) else None
s, b = http('POST', f'/api/review/{rid1}/decision',
            {'decision': 'approved', 'role': 'admin'}, token=TOK['access'])
rec('user_role_decision_forbidden', s == 403, f'HTTP {s} body={str(b)[:200]}')

# 8) admin approve rid1
s, b = http('POST', f'/api/review/{rid1}/decision',
            {'decision': 'approved', 'role': 'auditor', 'reviewer': 'forged', 'note': 'acceptance approve'},
            token=TOK['admin'])
item = (b or {}).get('item') if isinstance(b, dict) else None
ok_admin = (s == 200 and isinstance(item, dict) and item.get('status') == 'approved'
            and item.get('reviewer') == 'token:admin')
rec('admin_approve_rid1', ok_admin,
    f"HTTP {s} item_status={item.get('status') if item else None} "
    f"reviewer={item.get('reviewer') if item else None} body_keys={list((b or {}).keys()) if isinstance(b, dict) else None}")
ev = db_query("SELECT action,reviewer,role,note FROM review_events WHERE review_id=%s ORDER BY id", (rid1,))
rec('approve_event_persisted_mysql',
    any(e['action'] == 'approved' and e['reviewer'] == 'token:admin' and e['role'] == 'admin' for e in ev),
    f'events={ev}')

# 9) admin (finance check too) reject rid2 using finance token
s, b = http('POST', f'/api/review/{rid2}/decision',
            {'decision': 'rejected', 'note': 'acceptance reject'}, token=TOK['finance'])
item2 = (b or {}).get('item') if isinstance(b, dict) else None
rec('finance_reject_rid2',
    s == 200 and isinstance(item2, dict) and item2.get('status') == 'rejected'
    and item2.get('reviewer') == 'token:finance',
    f"HTTP {s} item_status={item2.get('status') if item2 else None} reviewer={item2.get('reviewer') if item2 else None}")
ev2 = db_query("SELECT action,reviewer,role FROM review_events WHERE review_id=%s ORDER BY id", (rid2,))
rec('reject_event_persisted_mysql',
    any(e['action'] == 'rejected' and e['reviewer'] == 'token:finance' and e['role'] == 'finance' for e in ev2),
    f'events={ev2}')

# 10) nonexistent review id -> 404
s, b = http('POST', '/api/review/999999/decision', {'decision': 'approved'}, token=TOK['admin'])
rec('nonexistent_review_404', s == 404, f'HTTP {s} body={str(b)[:200]}')

# 11) observation: re-decide already approved item (pending-state guard check)
s, b = http('POST', f'/api/review/{rid1}/decision', {'decision': 'rejected', 'note': 're-decide probe'},
            token=TOK['admin'])
rec('redecide_approved_item_observation', True,
    f'OBSERVATION HTTP {s} (status={((b or {}).get("item") or {}).get("status") if isinstance(b, dict) else None}); '
    'expected 200 if no pending-state guard')

summary = {
    'base_url': BASE,
    'checks': results,
    'passed': sum(1 for r in results if r['passed']),
    'total': len(results),
    'auditor_job_id': job_id,
    'auditor_job_status': (job_final[1] if job_final else {}),
    'user_access_job_id': user_job_id,
    'seeded_review_ids': {'approve': rid1, 'reject': rid2},
}
with open(os.path.join(OUT_DIR, 'auth_checks.json'), 'w', encoding='utf-8') as f:
    json.dump(summary, f, ensure_ascii=False, indent=2)
print('SUMMARY', summary['passed'], '/', summary['total'])
