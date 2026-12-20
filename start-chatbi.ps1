# start-chatbi.ps1 - idempotent launcher for the CHATBI demo server
# Usage:
#   .\start-chatbi.ps1            local only (127.0.0.1)
#   .\start-chatbi.ps1 -Lan       bind 0.0.0.0 so others on the same WiFi can open it
#   .\start-chatbi.ps1 -Status    report status only, do not start
#   .\start-chatbi.ps1 -Open      demo open mode: no access token (URL without ?token=)
param(
    [switch]$Lan,
    [switch]$Status,
    [switch]$Open,
    [int]$Port = 8000
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

# access token: env var > .env > demo default (already published in the project materials)
$token = $env:CHATBI_ACCESS_TOKEN
if (-not $token -and (Test-Path (Join-Path $root '.env'))) {
    $line = Get-Content (Join-Path $root '.env') | Where-Object { $_ -match '^\s*CHATBI_ACCESS_TOKEN\s*=' } | Select-Object -First 1
    if ($line) { $token = ($line -split '=', 2)[1].Trim().Trim('"') }
}
if (-not $token) { $token = 'chatbi-demo-2026' }
if ($Open) { $token = '' }   # demo open mode: server starts without access token

function Get-Health {
    try {
        $r = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/api/health" -UseBasicParsing -TimeoutSec 3
        return ($r.Content | ConvertFrom-Json)
    } catch { return $null }
}

function Show-Endpoints {
    $q = if ($token) { "?token=$token" } else { "" }
    Write-Host ""
    Write-Host "  URL    : http://127.0.0.1:$Port/$q" -ForegroundColor Green
    Write-Host "  Health : http://127.0.0.1:$Port/api/health"
    if ($Lan) {
        Get-NetIPAddress -AddressFamily IPv4 | Where-Object {
            $_.IPAddress -notlike '127.*' -and
            $_.IPAddress -notlike '169.254.*' -and
            $_.InterfaceAlias -notmatch 'vEthernet|VMware|Loopback|WSL|VirtualBox|Hyper-V'
        } | ForEach-Object {
            Write-Host ("  LAN    : http://{0}:{1}/{2}" -f $_.IPAddress, $Port, $q) -ForegroundColor Cyan
        }
    }
    Write-Host ""
}

$h = Get-Health
if ($h) {
    Write-Host "[OK] already running (version $($h.version), mysql=$($h.checks.mysql), ollama=$($h.checks.ollama))" -ForegroundColor Green
    Show-Endpoints
    exit 0
}

if ($Status) {
    Write-Host "[DOWN] port $Port not responding, service is not running" -ForegroundColor Yellow
    exit 1
}

Write-Host "[..] service is down, starting..."
$env:CHATBI_ACCESS_TOKEN = $token
if ($Lan) { $env:CHATBI_HOST = '0.0.0.0' } else { $env:CHATBI_HOST = '127.0.0.1' }

$logDir = Join-Path $root 'data'
if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir | Out-Null }
$outLog = Join-Path $logDir 'server.out.log'
$errLog = Join-Path $logDir 'server.err.log'

Start-Process -FilePath 'python' -ArgumentList 'server.py' -WorkingDirectory $root `
    -WindowStyle Hidden -RedirectStandardOutput $outLog -RedirectStandardError $errLog | Out-Null

$sw = [System.Diagnostics.Stopwatch]::StartNew()
$deadline = (Get-Date).AddSeconds(90)
while ((Get-Date) -lt $deadline) {
    Start-Sleep -Seconds 2
    $h = Get-Health
    if ($h) {
        Write-Host "[OK] started in $([int]$sw.Elapsed.TotalSeconds)s" -ForegroundColor Green
        Write-Host "     log: $outLog"
        Show-Endpoints
        exit 0
    }
}

Write-Host "[FAIL] not up within 90s, check log:" -ForegroundColor Red
Write-Host "       $errLog"
Write-Host "       usual causes: MySQL down / Ollama down"
exit 1
