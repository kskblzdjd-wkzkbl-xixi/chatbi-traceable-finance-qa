import json
import urllib.request
import urllib.error

BASE = 'http://127.0.0.1:8016'
OUT = 'eval_reports/deploy_acceptance/user_usage_scenarios_20261222/isolation_runs_20261223/s07_s12_probe.json'


def call(method, path, payload=None, timeout=15):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode('utf-8', errors='replace')
            return resp.status, body[:1000]
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode('utf-8', errors='replace')[:1000]
    except Exception as exc:
        return 0, str(exc)


result = {}

# S07: long input > 2000 chars
long_question = '测试超长输入校验。' * 250
status, body = call('POST', '/api/chat', {'question': long_question, 'session_id': 's07_probe'})
result['s07_long_input'] = {'question_len': len(long_question), 'http_status': status, 'body': body}

# S12: inspect review queue backlog after S02/S03
status, body = call('GET', '/api/review?status=all&limit=100', timeout=15)
result['s12_review_queue'] = {'http_status': status, 'body': body}

# S13: check unauthenticated access to review page and review API on isolated instance
status_page, body_page = call('GET', '/review.html', timeout=10)
status_api, body_api = call('GET', '/api/review?status=all&limit=5', timeout=10)
result['s13_unauthenticated'] = {
    'review_page_status': status_page,
    'review_page_len': len(body_page),
    'review_api_status': status_api,
    'review_api_body': body_api,
}

with open(OUT, 'w', encoding='utf-8') as f:
    json.dump(result, f, ensure_ascii=False, indent=2)
print(json.dumps(result, ensure_ascii=False, indent=2))
