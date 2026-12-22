# -*- coding: utf-8 -*-
"""Wait until http://127.0.0.1:8010/api/health returns HTTP 200 (timeout ~60s), print response."""
import json
import sys
import time
import urllib.request
import urllib.error

url = 'http://127.0.0.1:8010/api/health'
deadline = time.time() + float(sys.argv[1] if len(sys.argv) > 1 else 60)
last = ''
while time.time() < deadline:
    try:
        with urllib.request.urlopen(url, timeout=3) as r:
            body = r.read().decode('utf-8', 'replace')
            print('STATUS', r.status)
            print(body)
            sys.exit(0)
    except urllib.error.HTTPError as e:
        last = f'HTTP {e.code}: {e.read().decode("utf-8", "replace")[:200]}'
    except Exception as e:
        last = f'{type(e).__name__}: {e}'
    time.sleep(1.0)
print('TIMEOUT', last)
sys.exit(1)
