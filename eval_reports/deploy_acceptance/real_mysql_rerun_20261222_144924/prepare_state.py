# -*- coding: utf-8 -*-
"""Rerun step 1: backup prior acceptance residue in state tables, reset state tables, verify DDL."""
import json
import os
import sys
import time

REPO = r'C:\Users\26647\Desktop\CHATBI-github'
sys.path.insert(0, REPO)
import pymysql
import settings

OUT_DIR = os.path.dirname(os.path.abspath(__file__))
TABLES = ('jobs', 'audit', 'feedback', 'query_log', 'review_queue', 'review_events')

EXPECTED_COLUMNS = {
    'jobs': ['job_id', 'session_id', 'question', 'status', 'created', 'started', 'finished',
             'result_json', 'error', 'worker_id', 'lease_until', 'role', 'dept', 'kind',
             'request_id', 'log_id'],
    'audit': ['id', 'ts', 'request_id', 'job_id', 'session_id', 'question', 'intent', 'source',
              'sql_text', 'answer_len', 'latency_ms'],
    'feedback': ['id', 'ts', 'job_id', 'session_id', 'rating', 'comment', 'question', 'intent', 'source'],
    'query_log': ['id', 'ts', 'job_id', 'session_id', 'question', 'intent', 'source', 'status',
                  'elapsed_ms', 'ua'],
    'review_queue': ['id', 'ts', 'job_id', 'session_id', 'question', 'intent', 'answer', 'sql_text',
                     'meta_json', 'status', 'reviewer', 'decision_note', 'decided_ts'],
    'review_events': ['id', 'ts', 'review_id', 'job_id', 'action', 'reviewer', 'role', 'note'],
}

conn = pymysql.connect(**settings.DB)
summary = {'ts': time.time(), 'tables': TABLES}
backup = {}
try:
    with conn.cursor(pymysql.cursors.DictCursor) as cur:
        cur.execute('SELECT DATABASE() AS db, VERSION() AS ver')
        summary['db_info'] = cur.fetchone()

        # 1) pre-reset snapshot + full row backup (prior acceptance data preserved in JSON)
        pre = {}
        for t in TABLES:
            cur.execute(f'SELECT COUNT(*) c FROM `{t}`')
            pre[t] = int(cur.fetchone()['c'])
            cur.execute(f'SELECT * FROM `{t}`')
            backup[t] = cur.fetchall()
        cur.execute('SELECT status, COUNT(*) c FROM jobs GROUP BY status')
        pre_jobs_by_status = {str(r['status']): int(r['c']) for r in cur.fetchall()}
        summary['pre_reset'] = {'row_counts': pre, 'jobs_by_status': pre_jobs_by_status}
        with open(os.path.join(OUT_DIR, 'prior_state_backup.json'), 'w', encoding='utf-8') as f:
            json.dump({'backed_up_at': time.time(), 'db': summary['db_info'],
                       'row_counts': pre, 'jobs_by_status': pre_jobs_by_status, 'rows': backup},
                      f, ensure_ascii=False, indent=2, default=str)

        # 2) consistent reset of acceptance state tables only (business tables untouched)
        cur.execute('SET FOREIGN_KEY_CHECKS=0')
        for t in TABLES:
            cur.execute(f'TRUNCATE TABLE `{t}`')
        cur.execute('SET FOREIGN_KEY_CHECKS=1')
        conn.commit()
        summary['actions'] = ['backup state tables to prior_state_backup.json',
                              'TRUNCATE TABLE ' + ', '.join(TABLES)]

        # 3) post-reset counts
        post = {}
        for t in TABLES:
            cur.execute(f'SELECT COUNT(*) c FROM `{t}`')
            post[t] = int(cur.fetchone()['c'])
        summary['post_reset_counts'] = post

        # 4) DDL column / index verification
        ddl = {}
        for t in TABLES:
            cur.execute(
                'SELECT COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, COLUMN_DEFAULT FROM information_schema.COLUMNS '
                'WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s ORDER BY ORDINAL_POSITION', (t,))
            cols = [r['COLUMN_NAME'] for r in cur.fetchall()]
            cur.execute(
                'SELECT INDEX_NAME, GROUP_CONCAT(COLUMN_NAME ORDER BY SEQ_IN_INDEX) cols, NON_UNIQUE '
                'FROM information_schema.STATISTICS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s '
                'GROUP BY INDEX_NAME, NON_UNIQUE ORDER BY INDEX_NAME', (t,))
            idx = [{'name': r['INDEX_NAME'], 'columns': r['cols'], 'unique': (int(r['NON_UNIQUE']) == 0)}
                   for r in cur.fetchall()]
            ddl[t] = {'columns': cols, 'column_count': len(cols), 'missing_expected':
                      [c for c in EXPECTED_COLUMNS[t] if c not in cols], 'indexes': idx}
        summary['ddl_check'] = ddl

        # 5) business tables still intact (sample row counts)
        biz = {}
        for t in ('contract_tb', 'audit_log_tb', 'pub_contract_agency_year_tb'):
            try:
                cur.execute(f'SELECT COUNT(*) c FROM `{t}`')
                biz[t] = int(cur.fetchone()['c'])
            except Exception as e:
                biz[t] = f'ERR:{type(e).__name__}'
        summary['business_tables_sample_counts'] = biz
except Exception as e:
    summary['error'] = f'{type(e).__name__}: {e}'
finally:
    conn.close()

with open(os.path.join(OUT_DIR, 'reset_summary.json'), 'w', encoding='utf-8') as f:
    json.dump(summary, f, ensure_ascii=False, indent=2, default=str)
print(json.dumps({k: v for k, v in summary.items() if k != 'ddl_check'}, ensure_ascii=False, indent=2))
print('ddl_missing=', {t: v['missing_expected'] for t, v in summary.get('ddl_check', {}).items()})
print('ddl_column_counts=', {t: v['column_count'] for t, v in summary.get('ddl_check', {}).items()})
