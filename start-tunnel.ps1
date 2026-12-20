# start-tunnel.ps1 - temporary public URL for the local demo (localhost.run, free, ephemeral)
# Keep this window open while sharing; closing it kills the link.
# Usage: .\start-tunnel.ps1            (default port 8000)
param([int]$Port = 8000)

Write-Host ""
Write-Host "  Local service must be running first:  .\start-chatbi.ps1" -ForegroundColor Yellow
Write-Host "  A public https URL will appear below in a few seconds." -ForegroundColor Yellow
Write-Host "  Share URL + token, e.g. : https://xxxx.app.lhr.life/?token=chatbi-demo-2026"
Write-Host "  Known issue : localhost.run may refuse connections (rate limit). Retry in 1-2 minutes."
Write-Host ""

ssh -o StrictHostKeyChecking=no -o ServerAliveInterval=30 -o ExitOnForwardFailure=yes -T -R 80:localhost:$Port nokey@localhost.run

Write-Host ""
Write-Host "  Tunnel closed. The public URL is no longer valid."
