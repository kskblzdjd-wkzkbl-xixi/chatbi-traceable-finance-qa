import json
import time
import urllib.request
from pathlib import Path

body = {
    "model": "chatbi-qwen3-4b-awq",
    "messages": [{"role": "user", "content": "用一句话说明财务数字为什么要可追溯。"}],
    "max_tokens": 64,
    "temperature": 0,
}
req = urllib.request.Request(
    "http://127.0.0.1:8001/v1/chat/completions",
    data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
    headers={"Content-Type": "application/json"},
)
t0 = time.time()
with urllib.request.urlopen(req, timeout=120) as resp:
    raw = resp.read().decode("utf-8")
elapsed = round(time.time() - t0, 3)
out = Path(__file__).resolve().parent.parent / "vllm_chat_smoke.json"
out.write_text(raw, encoding="utf-8")
data = json.loads(raw)
print("elapsed_s:", elapsed)
print("model:", data.get("model"))
print("content:", data["choices"][0]["message"]["content"])
print("usage:", data.get("usage"))
