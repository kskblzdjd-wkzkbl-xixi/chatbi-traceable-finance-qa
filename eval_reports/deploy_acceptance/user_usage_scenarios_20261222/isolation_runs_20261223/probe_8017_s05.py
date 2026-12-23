import concurrent.futures
import json
import urllib.error
import urllib.request

BASE = 'http://127.0.0.1:8017'
OUT = 'eval_reports/deploy_acceptance/user_usage_scenarios_20261222/isolation_runs_20261223/s05_queue_full.json'
QUESTION = '2026年二季度服务类收款合同税额合计多少？'


def submit(i):
    payload = {'question': QUESTION, 'session_id': f's05_{i}'}
    data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(BASE + '/api/chat', data=data, headers={'Content-Type': 'application/json'}, method='POST')
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return {'index': i, 'http_status': resp.status, 'body': resp.read().decode('utf-8', errors='replace')[:500]}
    except urllib.error.HTTPError as exc:
        return {'index': i, 'http_status': exc.code, 'body': exc.read().decode('utf-8', errors='replace')[:500]}
    except Exception as exc:
        return {'index': i, 'http_status': 0, 'body': str(exc)}


with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
    results = list(pool.map(submit, range(4)))

summary = {
    'scenario': 'S05_queue_full',
    'config': {'CHATBI_MAX_QUEUE': '1', 'CHATBI_WORKERS': '1', 'concurrent_submissions': 4},
    'results': results,
    'http_status_counts': {},
}
for r in results:
    k = str(r['http_status'])
    summary['http_status_counts'][k] = summary['http_status_counts'].get(k, 0) + 1

with open(OUT, 'w', encoding='utf-8') as f:
    json.dump(summary, f, ensure_ascii=False, indent=2)
print(json.dumps(summary, ensure_ascii=False, indent=2))
