#!/usr/bin/env bash
sed -n '1535,1615p' /home/wsl/xinference-venv/lib/python3.12/site-packages/xinference/api/restful_api.py
echo '--- auth env definitions ---'
grep -RIn 'XINFERENCE_AUTH_ADVANCED\|XINFERENCE_AUTH_DB_PATH\|XINFERENCE_AUTH_JWT\|XINFERENCE_AUTH_ENCRYPTION\|XINFERENCE_AUTH' /home/wsl/xinference-venv/lib/python3.12/site-packages/xinference/constants.py /home/wsl/xinference-venv/lib/python3.12/site-packages/xinference/api/oauth2/advanced/*.py 2>/dev/null | head -40
echo '--- is_authenticated ---'
grep -RIn 'def is_authenticated' -A 20 /home/wsl/xinference-venv/lib/python3.12/site-packages/xinference/api/restful_api.py | head -30
