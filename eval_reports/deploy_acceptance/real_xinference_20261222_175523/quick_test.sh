#!/usr/bin/env bash
date +%T
curl -s -m 12 -X POST http://127.0.0.1:9997/v1/embeddings \
  -H 'Content-Type: application/json' -H 'Authorization: Bearer local' \
  -d '{"model":"bge-m3","input":"hello"}' \
  -o /tmp/t.json -w 'code=%{http_code} time=%{time_total}\n'
head -c 300 /tmp/t.json; echo
ps -o pid,pcpu,rss,stat,cmd -p 25037,25271 2>/dev/null || true
date +%T
