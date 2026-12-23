import json
import urllib.request

payload = {'question': '2026年二季度服务类收款合同税额合计多少？', 'session_id': 's11_restart_probe'}
data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
req = urllib.request.Request('http://127.0.0.1:8021/api/chat', data=data, headers={'Content-Type': 'application/json'}, method='POST')
with urllib.request.urlopen(req, timeout=20) as resp:
    body = resp.read().decode('utf-8')
print(body)
with open('eval_reports/deploy_acceptance/user_usage_scenarios_20261222/isolation_runs_20261223/s11_submit.json', 'w', encoding='utf-8') as f:
    f.write(body)
