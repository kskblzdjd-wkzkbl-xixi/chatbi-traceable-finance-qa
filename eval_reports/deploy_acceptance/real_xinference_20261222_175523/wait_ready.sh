#!/usr/bin/env bash
for i in $(seq 1 60); do
  code=$(curl -s -m 2 -o /tmp/xinf_models.json -w '%{http_code}' http://127.0.0.1:9997/v1/models || true)
  if [ "$code" = "200" ]; then
    echo "READY after $((i*2))s: $(cat /tmp/xinf_models.json)"
    exit 0
  fi
  sleep 2
done
echo "NOT READY"
exit 1
