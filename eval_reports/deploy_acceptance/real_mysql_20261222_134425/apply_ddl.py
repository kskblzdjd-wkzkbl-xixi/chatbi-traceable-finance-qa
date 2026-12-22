# -*- coding: utf-8 -*-
"""Apply sql/state_tables_mysql.sql using settings.DB and dump schema summary (JSON)."""
import json
import os
import sys

REPO = r'C:\Users\26647\Desktop\CHATBI-github'
sys.path.insert(0, REPO)
import pymysql
import settings

OUT_DIR = os.path.dirname(os.path.abspath(__file__))
SQL_PATH = os.path.join(REPO, 'sql', 'state_tables_mysql.sql')

with open(SQL_PATH, encoding='utf-8') as f:
    raw = f.read()

stmts = []
buf = []
for line in raw.splitlines():
    s = line.strip()
    if not s or s.startswith('--'):
        continue
    buf.append(line)
    if s.endswith(';'):
        stmts.append('\n'.join(buf).rstrip().rstrip(';'))
        buf = []

conn = pymysql.connect(**settings.DB)
result = {'db': settings.DB.get('database'), 'host': settings.DB.get('host'),
          'statements_executed': 0, 'errors': [], 'tables': {}}
try:
    with conn.cursor() as cur:
        for st in stmts:
            try:
                cur.execute(st)
                result['statements_executed'] += 1
            except Exception as e:
                result['errors'].append(f'{type(e).__name__}: {e}')
        cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema=DATABASE() ORDER BY table_name")
        all_tables = [r[0] for r in cur.fetchall()]
        result['all_tables_in_db'] = all_tables
        target = ['jobs', 'audit', 'feedback', 'query_log', 'review_queue', 'review_events']
        for t in target:
            cur.execute(f"SHOW CREATE TABLE `{t}`")
            row = cur.fetchone()
            cur.execute(
                "SELECT column_name, column_type, is_nullable, column_key, column_default "
                "FROM information_schema.columns WHERE table_schema=DATABASE() AND table_name=%s "
                "ORDER BY ordinal_position", (t,))
            cols = [{'name': r[0], 'type': r[1], 'nullable': r[2], 'key': r[3], 'default': r[4]}
                    for r in cur.fetchall()]
            cur.execute(
                "SELECT index_name, non_unique, GROUP_CONCAT(column_name ORDER BY seq_in_index) "
                "FROM information_schema.statistics WHERE table_schema=DATABASE() AND table_name=%s "
                "GROUP BY index_name, non_unique", (t,))
            idx = [{'name': r[0], 'unique': not bool(r[1]), 'columns': r[2]} for r in cur.fetchall()]
            cur.execute(f"SELECT COUNT(*) FROM `{t}`")
            cnt = int(cur.fetchone()[0])
            result['tables'][t] = {
                'exists': t in all_tables,
                'create_table': row[1] if row else None,
                'columns': cols,
                'indexes': idx,
                'row_count': cnt,
            }
finally:
    conn.close()

out_path = os.path.join(OUT_DIR, 'ddl_apply_summary.json')
with open(out_path, 'w', encoding='utf-8') as f:
    json.dump(result, f, ensure_ascii=False, indent=2)
print(json.dumps({k: v for k, v in result.items() if k != 'tables'}, ensure_ascii=False))
for t, info in result['tables'].items():
    print(t, 'exists=', info['exists'], 'rows=', info['row_count'],
          'cols=', len(info['columns']), 'idx=', [i['name'] for i in info['indexes']])
print('written', out_path)
