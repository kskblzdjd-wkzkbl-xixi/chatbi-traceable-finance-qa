#!/usr/bin/env bash
ps aux | grep '/home/wsl/xinference-venv/bin/python' | grep -v grep | awk '{print "pid="$2, "pcpu="$3, "rss="$6, "cmd="$11" "$12" "$13}'
echo '--- start request, sample cpu ---'
( curl -s -m 60 -X POST http://127.0.0.1:9997/v1/embeddings -H 'Content-Type: application/json' -H 'Authorization: Bearer local' -d '{"model":"bge-m3","input":"财务数字为什么要可追溯"}' -o /tmp/cpu_probe.json -w 'req_time=%{time_total}\n' ) &
CPID=$!
for i in 1 2 3 4 5 6 7 8; do
  sleep 1
  ps -eo pid,pcpu,rss,comm,args | grep '/home/wsl/xinference-venv/bin/python' | grep -v grep | awk '{print "t+"'$i's", "pid="$1, "pcpu="$2, "rss="$3}' | head -5
done
wait $CPID
