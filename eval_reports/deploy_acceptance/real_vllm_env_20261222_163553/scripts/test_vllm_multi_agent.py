import json
import time
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:8011"
QUESTION = "2026年二季度服务类收款合同税额合计多少？"

def post(path, payload):
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))

def get(path):
    with urllib.request.urlopen(BASE + path, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))

t0 = time.time()
sub = post("/api/chat", {"question": QUESTION, "session_id": "vllm-ma-smoke"})
job_id = sub.get("job_id") or sub.get("id")
print("submit:", {k: sub.get(k) for k in ("job_id", "id", "queue_position", "status")})
final = None
for _ in range(300):
    time.sleep(1.0)
    job = get(f"/api/job/{job_id}")
    st = job.get("status")
    if st in ("done", "error", "failed"):
        final = job
        break
elapsed = round(time.time() - t0, 2)
if final is None:
    print("timeout", job_id)
    raise SystemExit(2)
out = Path(__file__).resolve().parent.parent / "multi_agent_vllm_smoke.json"
out.write_text(json.dumps(final, ensure_ascii=False, indent=2), encoding="utf-8")
res = final.get("result") or final
ma = res.get("multi_agent") if isinstance(res, dict) else None
print("elapsed_s:", elapsed)
print("status:", final.get("status"))
print("error:", final.get("error"))
print("intent:", res.get("intent") if isinstance(res, dict) else None)
print("answer_preview:", (res.get("answer") or "")[:120] if isinstance(res, dict) else None)
print("multi_agent:", json.dumps(ma, ensure_ascii=False)[:1500] if ma else ma)
print("requires_human:", res.get("requires_human") if isinstance(res, dict) else None)
print("review_id:", res.get("review_id") if isinstance(res, dict) else None)
