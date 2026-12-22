# -*- coding: utf-8 -*-
"""Parse structured JSON records from server_8010.log (handles concatenated objects)."""
import json
import os
import re
import sys
from collections import Counter

OUT_DIR = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(OUT_DIR, 'server_8010.log')
text = open(LOG, encoding='utf-8', errors='replace').read()
recs = []
for m in re.finditer(r'\{"ts": [^{}]*\}', text):
    try:
        recs.append(json.loads(m.group(0)))
    except Exception:
        pass


def pct(vals, p):
    if not vals:
        return None
    vals = sorted(vals)
    if len(vals) == 1:
        return round(vals[0], 1)
    rank = (len(vals) - 1) * (p / 100.0)
    lo = int(rank)
    hi = min(lo + 1, len(vals) - 1)
    return round(vals[lo] + (vals[hi] - vals[lo]) * (rank - lo), 1)


def stats(vals):
    if not vals:
        return {'count': 0}
    return {'count': len(vals), 'min': round(min(vals), 1), 'p50': pct(vals, 50),
            'p95': pct(vals, 95), 'max': round(max(vals), 1), 'mean': round(sum(vals) / len(vals), 1)}


def window(start, end):
    rs = [r for r in recs if start <= r.get('ts', 0) < end]
    http = [r for r in rs if r.get('msg') == 'http']
    post_chat = [r for r in http if r.get('method') == 'POST' and r.get('path') == '/api/chat']
    get_job = [r for r in http if r.get('method') == 'GET' and str(r.get('path', '')).startswith('/api/job/')]
    done = [r for r in rs if r.get('msg') == 'job_done']
    claimed = [r for r in rs if r.get('msg') == 'job_claimed']
    errors = [r for r in rs if r.get('level') in ('ERROR', 'WARNING')]
    return {
        'record_count': len(rs),
        'post_chat': {'status_counts': dict(Counter(str(r.get('status')) for r in post_chat)),
                      'ms': stats([r.get('ms', 0) for r in post_chat])},
        'get_job': {'status_counts': dict(Counter(str(r.get('status')) for r in get_job)),
                    'ms': stats([r.get('ms', 0) for r in get_job])},
        'job_claimed': len(claimed),
        'job_done': len(done),
        'job_done_ms': stats([r.get('ms', 0) for r in done]),
        'errors': [{'ts': r.get('ts'), 'level': r.get('level'), 'msg': r.get('msg'),
                    'err': str(r.get('err', ''))[:200]} for r in errors[:20]],
        'error_count': len(errors),
        'last_record_ts': max((r.get('ts', 0) for r in rs), default=None),
    }


# epochs recorded from load output timestamps (Asia/Shanghai) via file start epoch
start_50 = float(open(os.path.join(OUT_DIR, 'load50_start_epoch.txt')).read().strip())
out = {
    'total_records_parsed': len(recs),
    'first_ts': recs[0].get('ts') if recs else None,
    'last_ts': recs[-1].get('ts') if recs else None,
    'startup_records': [r for r in recs if r.get('msg') in ('boot', 'startup')],
    'window_50': window(start_50, start_50 + 100000),
}
with open(os.path.join(OUT_DIR, 'server_log_summary.json'), 'w', encoding='utf-8') as f:
    json.dump(out, f, ensure_ascii=False, indent=2)
print(json.dumps(out, ensure_ascii=False, indent=2))
