# start-tunnel.ps1 - temporary public URL for the local demo (localhost.run, free, ephemeral)
# Security: fail-closed. Requires CHATBI_AUTH_ENABLED=1 + a strong random CHATBI_ACCESS_TOKEN.
# Token is never embedded in the URL; use X-Access-Token header or front with Nginx/TLS.
# Usage: .\start-tunnel.ps1            (default port 8000)
param([int]$Port = 8000)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path

function Read-EnvValue([string]$Name) {
    $v = [Environment]::GetEnvironmentVariable($Name)
    if (-not $v -and (Test-Path (Join-Path $root '.env'))) {
        $line = Get-Content (Join-Path $root '.env') |
            Where-Object { $_ -match ("^\s*" + [regex]::Escape($Name) + "\s*=") } |
            Select-Object -First 1
        if ($line) { $v = ($line -split '=', 2)[1].Trim().Trim('"').Trim("'") }
    }
    return $v
}

$authEnabled = Read-EnvValue 'CHATBI_AUTH_ENABLED'
$token = Read-EnvValue 'CHATBI_ACCESS_TOKEN'

if ($authEnabled -ne '1') {
    Write-Host "[REFUSED] CHATBI_AUTH_ENABLED must be 1 before exposing a public tunnel." -ForegroundColor Red
    Write-Host "          Set CHATBI_AUTH_ENABLED=1 in .env (or environment), then restart .\start-chatbi.ps1." -ForegroundColor Yellow
    exit 1
}
if (-not $token -or $token.Length -lt 16 -or $token -eq 'chatbi-demo-2026') {
    Write-Host "[REFUSED] CHATBI_ACCESS_TOKEN is missing/weak/default." -ForegroundColor Red
    Write-Host "          Generate a random token (>=16 chars), set it in .env, then restart .\start-chatbi.ps1." -ForegroundColor Yellow
    Write-Host "          Example: python -c \"import secrets; print(secrets.token_urlsafe(32))\"" -ForegroundColor DarkGray
    exit 1
}

Write-Host ""
Write-Host "  Local service must be running first:  .\start-chatbi.ps1" -ForegroundColor Yellow
Write-Host "  A public https URL will appear below in a few seconds." -ForegroundColor Yellow
Write-Host "  Security: auth is ON; do NOT paste the token into the URL or share it in chat." -ForegroundColor Yellow
Write-Host "  Use header X-Access-Token: <token>, or put Nginx/TLS in front for real use." -ForegroundColor Yellow
Write-Host "  Known issue : localhost.run may refuse connections (rate limit). Retry in 1-2 minutes."
Write-Host ""

# accept-new: trust host key on first use, then verify changes (no blanket StrictHostKeyChecking=no)
ssh -o StrictHostKeyChecking=accept-new -o ServerAliveInterval=30 -o ExitOnForwardFailure=yes -T -R 80:127.0.0.1:$Port nokey@localhost.run

Write-Host ""
Write-Host "  Tunnel closed. The public URL is no longer valid."
