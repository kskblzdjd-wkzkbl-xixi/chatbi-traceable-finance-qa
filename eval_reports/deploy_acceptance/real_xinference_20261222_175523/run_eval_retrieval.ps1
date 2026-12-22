$ErrorActionPreference = 'Continue'
$evid = 'C:\Users\26647\Desktop\CHATBI-github\eval_reports\deploy_acceptance\real_xinference_20261222_175523'
$repo = 'C:\Users\26647\Desktop\CHATBI-github'
$tmp = 'C:\Users\26647\AppData\Local\Temp\chatbi_qdrant_xinference_20261222_175523'

$env:EMBED_PROVIDER = 'xinference'
$env:EMBED_BASE_URL = 'http://127.0.0.1:9997/v1'
$env:EMBED_MODEL = 'bge-m3'
$env:EMBED_API_KEY = 'local'
$env:CHATBI_QDRANT_DIR = $tmp
$env:CHATBI_VECTOR_BACKEND = 'qdrant'
$env:QDRANT_URL = ''
$env:PYTHONPATH = ''

@"
timestamp=$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')
EMBED_PROVIDER=$($env:EMBED_PROVIDER)
EMBED_BASE_URL=$($env:EMBED_BASE_URL)
EMBED_MODEL=$($env:EMBED_MODEL)
EMBED_API_KEY=$($env:EMBED_API_KEY)
CHATBI_QDRANT_DIR=$($env:CHATBI_QDRANT_DIR)
CHATBI_VECTOR_BACKEND=$($env:CHATBI_VECTOR_BACKEND)
QDRANT_URL='$($env:QDRANT_URL)'
"@ | Set-Content -Encoding UTF8 "$evid\eval_retrieval_env.txt"

Push-Location $evid
$sw = [System.Diagnostics.Stopwatch]::StartNew()
& python "$repo\eval_retrieval.py" *> "$evid\eval_retrieval.log"
$code = $LASTEXITCODE
$sw.Stop()
Pop-Location
"elapsed_seconds=$([math]::Round($sw.Elapsed.TotalSeconds,2))" | Add-Content "$evid\eval_retrieval_env.txt"
"exit_code=$code" | Add-Content "$evid\eval_retrieval_env.txt"
Write-Output "exit_code=$code elapsed=$([math]::Round($sw.Elapsed.TotalSeconds,2))s"
if (Test-Path "$evid\eval_retrieval_report.txt") { Get-Content "$evid\eval_retrieval_report.txt" -Encoding UTF8 }
Get-Content "$evid\eval_retrieval.log" -Encoding UTF8
