import json
import sys
import time
import urllib.error
import urllib.request

port = sys.argv[1]
label = sys.argv[2]
question = sys.argv[3]
wait_s = float(sys.argv[4])
out_path = sys.argv[5]
base = f'http://127.0.0.1:{port}'


def call(method, path, payload=None, timeout=20):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode('utf-8', errors='replace')
            return resp.status, body, time.perf_counter() - t0
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode('utf-8', errors='replace'), time.perf_counter() - t0
    except Exception as exc:
        return 0, str(exc), time.perf_counter() - t0


result = {'label': label, 'port': port, 'question': question}
st, body, dt = call('GET', '/api/health', timeout=15)
result['health'] = {'http_status': st, 'elapsed_s': round(dt, 3), 'body': body[:1000]}

st, body, dt = call('POST', '/api/chat', {'question': question, 'session_id': f'{label}_probe'}, timeout=30)
result['submit'] = {'http_status': st, 'elapsed_s': round(dt, 3), 'body': body[:1000]}
job_id = None
try:
    job_id = json.loads(body).get('job_id')
except Exception:
    pass
result['job_id'] = job_id

if job_id:
    deadline = time.time() + wait_s
    last = None
    while time.time() < deadline:
        st2, body2, dt2 = call('GET', f'/api/job/{job_id}', timeout=15)
        last = {'http_status': st2, 'elapsed_s': round(dt2, 3), 'body': body2[:1500]}
        status_val = None
        try:
            status_val = json.loads(body2).get('status')
        except Exception:
            pass
        if status_val in ('done', 'error', 'failed', 'timeout'):
            break
        time.sleep(1.0)
    result['job_poll'] = last

with open(out_path, 'w', encoding='utf-8') as f:
    json.dump(result, f, ensure_ascii=False, indent=2)
print(json.dumps(result, ensure_ascii=False, indent=2))
