# -*- coding: utf-8 -*-
"""List python processes and check which ports they own using powershell CIM (fallback)."""
import csv
import io
import subprocess

r = subprocess.run(['tasklist', '/FI', 'IMAGENAME eq python.exe', '/FO', 'CSV', '/NH'],
                   capture_output=True, text=True)
print('TASKLIST rc=', r.returncode)
for line in r.stdout.splitlines():
    if line.strip():
        print(line)
# netstat for ports 8000/8010
r2 = subprocess.run(['netstat', '-ano', '-p', 'TCP'], capture_output=True, text=True)
print('NETSTAT 8000/8010:')
for line in r2.stdout.splitlines():
    if ':8010 ' in line or ':8000 ' in line:
        print(line.strip())
