$ErrorActionPreference = 'Continue'
$evid = 'C:\Users\26647\Desktop\CHATBI-github\eval_reports\deploy_acceptance\real_xinference_20261222_175523'
$repo = 'C:\Users\26647\Desktop\CHATBI-github'
$tmp = 'C:\Users\26647\AppData\Local\Temp\chatbi_qdrant_xinference_20261222_175523'
if ((Test-Path "$evid\update_kb.log") -and -not (Test-Path "$evid\update_kb_attempt1_timeout.log")) {
  Copy-Item "$evid\update_kb.log" "$evid\update_kb_attempt1_timeout.log"
  Copy-Item "$evid\update_kb_env.txt" "$evid\update_kb_attempt1_timeout_env.txt"
}
if (Test-Path $tmp) { Remove-Item -Recurse -Force $tmp }
New-Item -ItemType Directory -Force -Path $tmp | Out-Null

$shim = "$evid\_shim"
$env:EMBED_PROVIDER = 'xinference'
$env:EMBED_BASE_URL = 'http://127.0.0.1:9997/v1'
$env:EMBED_MODEL = 'bge-m3'
$env:EMBED_API_KEY = 'local'
$env:CHATBI_QDRANT_DIR = $tmp
$env:CHATBI_VECTOR_BACKEND = 'qdrant'
$env:QDRANT_URL = ''
$env:PYTHONPATH = $shim

$corpusAbs = Join-Path $repo 'knowledge_assets\rag_blocks\corpus_knowledge_blocks_v1.json'
@"
timestamp=$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')
EMBED_PROVIDER=$($env:EMBED_PROVIDER)
EMBED_BASE_URL=$($env:EMBED_BASE_URL)
EMBED_MODEL=$($env:EMBED_MODEL)
EMBED_API_KEY=$($env:EMBED_API_KEY)
CHATBI_QDRANT_DIR=$($env:CHATBI_QDRANT_DIR)
CHATBI_VECTOR_BACKEND=$($env:CHATBI_VECTOR_BACKEND)
QDRANT_URL='$($env:QDRANT_URL)'
PYTHONPATH=$($env:PYTHONPATH)  # runtime-only shim: OpenAIEmbeddings request_timeout 30s -> 300s (no repo files changed)
corpus_hash_sha256=$((Get-FileHash $corpusAbs -Algorithm SHA256).Hash)
"@ | Set-Content -Encoding UTF8 "$evid\update_kb_env.txt"

Push-Location $repo
$sw = [System.Diagnostics.Stopwatch]::StartNew()
& python scripts\update_kb.py --apply --full --backend qdrant --qdrant-dir $tmp --corpus-json knowledge_assets\rag_blocks\corpus_knowledge_blocks_v1.json *> "$evid\update_kb.log"
$code = $LASTEXITCODE
$sw.Stop()
Pop-Location
"elapsed_seconds=$([math]::Round($sw.Elapsed.TotalSeconds,2))" | Add-Content "$evid\update_kb_env.txt"
"exit_code=$code" | Add-Content "$evid\update_kb_env.txt"
Write-Output "exit_code=$code elapsed=$([math]::Round($sw.Elapsed.TotalSeconds,2))s"
Get-Content "$evid\update_kb.log"
