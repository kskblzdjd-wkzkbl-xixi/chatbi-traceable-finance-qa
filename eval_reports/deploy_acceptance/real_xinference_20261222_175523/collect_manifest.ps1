$evid = 'C:\Users\26647\Desktop\CHATBI-github\eval_reports\deploy_acceptance\real_xinference_20261222_175523'
$tmp = 'C:\Users\26647\AppData\Local\Temp\chatbi_qdrant_xinference_20261222_175523'
Copy-Item "$tmp\index_manifest.json" "$evid\temp_qdrant_index_manifest.json" -Force
Copy-Item "$tmp\index_meta.json" "$evid\temp_qdrant_index_meta.json" -Force
Copy-Item "$tmp\update_history.jsonl" "$evid\temp_qdrant_update_history.jsonl" -Force
$m = Get-Content "$evid\temp_qdrant_index_manifest.json" -Raw -Encoding UTF8 | ConvertFrom-Json
$meta = Get-Content "$evid\temp_qdrant_index_meta.json" -Raw -Encoding UTF8 | ConvertFrom-Json
"manifest_fields: count=$($m.chunks.Count) backend=$($m.backend) collection=$($m.collection) corpus_hash=$($m.corpus_hash) embed_provider=$($m.embed_provider) embed_model=$($m.embed_model) embed_dim=$($m.embed_dim) config_version=$($m.config_version) created_at=$($m.created_at)"
"manifest_keys: $($m.PSObject.Properties.Name -join ',')"
"index_meta: $($meta | ConvertTo-Json -Compress)"
"temp_qdrant_data_points: $(Get-ChildItem "$tmp\qdrant_data" -Recurse -File | Measure-Object).Count files"
"prod_qdrant_manifest_lastwrite: $((Get-Item 'C:\Users\26647\Desktop\CHATBI-github\rag_index_qdrant\index_manifest.json').LastWriteTime.ToString('yyyy-MM-dd HH:mm:ss'))"
