$ErrorActionPreference = 'Continue'
$ev = 'eval_reports\deploy_acceptance\observability_hardening_20261222'
$log = Join-Path $ev 'alertmanager_routing_verify.txt'
$name = 'chatbi-obs-am-routing-verify'
$starts = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
$ends = [DateTime]::UtcNow.AddMinutes(30).ToString('yyyy-MM-ddTHH:mm:ssZ')

function New-AlertFile($fileName, $alertname, $severity, $summary) {
  $one = @{
    labels = @{
      alertname = $alertname
      severity = $severity
      service = 'chatbi'
      rule = 'hardening_routing_test'
    }
    annotations = @{
      summary = $summary
      description = 'Temporary local verification only; placeholder receivers must not send external notifications.'
    }
    startsAt = $starts
    endsAt = $ends
    generatorURL = 'http://127.0.0.1:19090/graph'
  }
  $path = Join-Path $ev $fileName
  ('[' + ($one | ConvertTo-Json -Depth 6) + ']') | Set-Content -Path $path -Encoding ascii
  return $path
}

$warnFile = New-AlertFile 'am_test_warning.json' 'ChatbiHardeningWarning' 'warning' 'warning route test'
$critFile = New-AlertFile 'am_test_critical.json' 'ChatbiHardeningCritical' 'critical' 'critical route test'
$downFile = New-AlertFile 'am_test_target_down.json' 'ChatbiTargetDown' 'critical' 'inhibit source test'
$queueFile = New-AlertFile 'am_test_queue_high.json' 'ChatbiQueueDepthHigh' 'warning' 'inhibit target test'

"=== Alertmanager route/inhibit verification (temporary container, localhost only) ===" | Set-Content -Path $log -Encoding utf8
"COMMAND: docker run -d --name $name -p 127.0.0.1:19093:9093 -v `"$PWD\deploy\alertmanager:/etc/alertmanager:ro`" prom/alertmanager:v0.27.0 --config.file=/etc/alertmanager/alertmanager.yml --storage.path=/alertmanager --web.listen-address=0.0.0.0:9093 --cluster.listen-address=" | Add-Content -Path $log -Encoding utf8
$cid = docker run -d --name $name -p 127.0.0.1:19093:9093 -v "$PWD\deploy\alertmanager:/etc/alertmanager:ro" prom/alertmanager:v0.27.0 --config.file=/etc/alertmanager/alertmanager.yml --storage.path=/alertmanager --web.listen-address=0.0.0.0:9093 '--cluster.listen-address=' 2>&1
"container_id=$cid" | Add-Content -Path $log -Encoding utf8
try {
  $ready = ''
  for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Seconds 1
    $status = & curl.exe -s -o NUL -w '%{http_code}' 'http://127.0.0.1:19093/-/ready' 2>$null
    if ($status -eq '200') { $ready = $status; break }
  }
  "GET /-/ready status=$ready" | Add-Content -Path $log -Encoding utf8
  if ($ready -ne '200') { throw 'alertmanager not ready' }

  foreach ($pair in @(@('warning', $warnFile), @('critical', $critFile))) {
    $label = $pair[0]; $file = $pair[1]
    $resp = & curl.exe -sS -w 'HTTP_CODE=%{http_code}' -X POST -H 'Content-Type: application/json' --data-binary "@$file" 'http://127.0.0.1:19093/api/v2/alerts' 2>&1
    "POST $label route test response=$resp" | Add-Content -Path $log -Encoding utf8
  }
  Start-Sleep -Seconds 2
  $alerts = & curl.exe -sS 'http://127.0.0.1:19093/api/v2/alerts' 2>&1
  "GET /api/v2/alerts after route tests=$alerts" | Add-Content -Path $log -Encoding utf8

  foreach ($pair in @(@('target_down source', $downFile), @('queue_high target', $queueFile))) {
    $label = $pair[0]; $file = $pair[1]
    $resp = & curl.exe -sS -w 'HTTP_CODE=%{http_code}' -X POST -H 'Content-Type: application/json' --data-binary "@$file" 'http://127.0.0.1:19093/api/v2/alerts' 2>&1
    "POST $label response=$resp" | Add-Content -Path $log -Encoding utf8
  }
  Start-Sleep -Seconds 2
  $alerts = & curl.exe -sS 'http://127.0.0.1:19093/api/v2/alerts' 2>&1
  "GET /api/v2/alerts after inhibit test=$alerts" | Add-Content -Path $log -Encoding utf8
}
finally {
  docker rm -f $name *> $null
  "CLEANUP: docker rm -f $name exit=$LASTEXITCODE" | Add-Content -Path $log -Encoding utf8
}
"=== route/inhibit verification complete ===" | Add-Content -Path $log -Encoding utf8
Get-Content $log
