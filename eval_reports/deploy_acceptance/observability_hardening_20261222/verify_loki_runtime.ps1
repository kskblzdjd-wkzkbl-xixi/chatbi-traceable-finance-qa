$ErrorActionPreference = 'Continue'
$ev = 'eval_reports\deploy_acceptance\observability_hardening_20261222'
$log = Join-Path $ev 'loki_runtime_verify.txt'
$name = 'chatbi-obs-loki-verify'
$pushFile = Join-Path $ev 'loki_test_push.json'
$ns = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() * 1000000
$payload = '{"streams":[{"stream":{"job":"chatbi-loki-hardening-test","service":"loki"},"values":[["' + $ns + '","CHATBI Loki hardening verification test log line"]]}]}'
Set-Content -Path $pushFile -Value $payload -Encoding ascii -NoNewline
"=== Loki runtime verification (temporary container, localhost only) ===" | Set-Content -Path $log -Encoding utf8
"COMMAND: docker run -d --name $name -p 127.0.0.1:13100:3100 -v `"$PWD\deploy\loki:/etc/loki:ro`" grafana/loki:3.2.1 -config.file=/etc/loki/loki-config.yml" | Add-Content -Path $log -Encoding utf8
$cid = docker run -d --name $name -p 127.0.0.1:13100:3100 -v "$PWD\deploy\loki:/etc/loki:ro" grafana/loki:3.2.1 '-config.file=/etc/loki/loki-config.yml' 2>&1
"container_id=$cid" | Add-Content -Path $log -Encoding utf8
try {
  $ready = ''
  for ($i = 0; $i -lt 45; $i++) {
    Start-Sleep -Seconds 1
    $status = & curl.exe -s -o NUL -w '%{http_code}' 'http://127.0.0.1:13100/ready' 2>$null
    if ($status -eq '200') { $ready = $status; break }
  }
  "GET /ready status=$ready" | Add-Content -Path $log -Encoding utf8
  $readyBody = & curl.exe -s 'http://127.0.0.1:13100/ready' 2>&1
  "GET /ready body=$readyBody" | Add-Content -Path $log -Encoding utf8

  & docker exec $name sh -c 'wget -q -O /dev/null http://127.0.0.1:3100/ready || exit 1'
  "healthcheck_cmd_exit=$LASTEXITCODE" | Add-Content -Path $log -Encoding utf8

  $post = & curl.exe -sS -w 'HTTP_CODE=%{http_code}' -X POST -H 'Content-Type: application/json' --data-binary "@$pushFile" 'http://127.0.0.1:13100/loki/api/v1/push' 2>&1
  "POST /loki/api/v1/push response=$post" | Add-Content -Path $log -Encoding utf8

  Start-Sleep -Seconds 2
  $logql = [uri]::EscapeDataString('{job="chatbi-loki-hardening-test"}')
  $queryUrl = "http://127.0.0.1:13100/loki/api/v1/query_range?query=$logql&limit=5"
  $query = & curl.exe -sS $queryUrl 2>&1
  "GET /loki/api/v1/query_range response=$query" | Add-Content -Path $log -Encoding utf8

  $logs = & docker logs $name 2>&1
  "=== container logs ===" | Add-Content -Path $log -Encoding utf8
  $logs | Select-Object -Last 40 | Add-Content -Path $log -Encoding utf8
}
finally {
  docker rm -f $name *> $null
  "CLEANUP: docker rm -f $name exit=$LASTEXITCODE" | Add-Content -Path $log -Encoding utf8
}
"=== runtime verification complete ===" | Add-Content -Path $log -Encoding utf8
Get-Content $log
