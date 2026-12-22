import json
import time
import urllib.request

body = {"model": "bge-m3", "input": "财务数字为什么要可追溯"}
req = urllib.request.Request(
    "http://127.0.0.1:11434/api/embed",
    data=json.dumps(body).encode("utf-8"),
    headers={"Content-Type": "application/json"},
)
t0 = time.time()
try:
    with urllib.request.urlopen(req, timeout=90) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    emb = data.get("embeddings", [[]])[0]
    print("ok", round(time.time() - t0, 2), "dim", len(emb))
except Exception as e:
    print("failed", round(time.time() - t0, 2), type(e).__name__, e)
