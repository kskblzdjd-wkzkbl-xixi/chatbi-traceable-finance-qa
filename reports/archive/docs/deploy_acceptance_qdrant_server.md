# Qdrant Server 模式部署验收报告（Agent-F）

- 验收日期：2026-12-22（Asia/Shanghai）
- 验收对象：真实 Qdrant Server 容器 + CHATBI Qdrant Server 模式（`QDRANT_URL`）全量重建、检索、noop、快照/回滚护栏
- 证据目录：`eval_reports/deploy_acceptance/real_qdrant_20261222_135012/`
- 边界遵守：未改应用代码/既有文档；未改动本地生产索引 `rag_index_qdrant/`（仅只读复制用于对比）；新增报告仅本文件。

## 1. 结论摘要

| 项目 | 结果 |
|---|---|
| 真实 Qdrant Server 启动 | 通过（Qdrant v1.21.0，Docker 容器 `chatbi-qdrant-acceptance`，`127.0.0.1:6333/6334`） |
| Server 模式全量重建（生产 131 chunk 语料） | 通过：collection `chatbi_kb_475fc34f`，131 points，dim=1024，status=green |
| manifest / 点元数据核对 | 通过：131/131 point_id 命中、payload 0 不一致、manifest backend=qdrant，collection 已记录 |
| 向量检索一致性（server vs 本地生产索引副本） | 通过：6 题 top-5 顺序/主题/分数完全一致（6/6） |
| `eval_retrieval.py` 检索指标 | server 与 local 一致：Hit@1=19/20(95.0%)、Hit@3=20/20(100%)、Hit@5=20/20(100%)、MRR=0.975、Recall@5=100% |
| Server 模式增量 noop | 通过：dry-run/apply 均 `mode=noop`、`unchanged=131`、`embedded=0`、`embedding_calls=0`、无新备份 |
| Server 模式备份快照 | 通过：`backup_meta.server_mode=true`、`local_data_backed_up=false`、`qdrant_snapshot` 记录真实快照名（服务端 `GET /snapshots` 可见） |
| Server 模式回滚护栏 | 通过：`restore_backup` 抛 `RuntimeError` 拒绝本地目录回滚；CLI `--rollback latest` 退出码 2；manifest 与 131 点未受影响 |
| vLLM / Xinference 真实联调 | **未联调阻塞**：WSL torch 为 CPU 版且 vLLM 缺 `libcudart.so.13`；未安装 Xinference；无 Qwen3-8B/4B、bge-m3 本地权重；8001/8002/9997 未监听 |
| 容器清理 | 已停止并删除验收容器；6333/6334 已释放；Docker Desktop 保持运行，`qdrant/qdrant:latest` 镜像保留缓存 |

## 2. 真实 Qdrant Server 环境

启动前发现 Docker Desktop 实际未在运行（`com.docker.service` Stopped，`docker ps` 报 `npipe:////./pipe/dockerDesktopLinuxEngine` 不存在）。通过 Windows WMI 分离启动 `Docker Desktop.exe` 后，Docker 引擎就绪（Docker 29.3.1 / client 29.3.1），`docker pull qdrant/qdrant:latest` 成功。

- 镜像：`qdrant/qdrant:latest`
- 镜像 ID / digest：`sha256:2cbc4543e574deb7df55e41eea0acfe577765ed5c3eebd850e9b6000466aeb23`
- 镜像内版本 label：`v1.21.0`；`GET /` 返回 `{"version":"1.21.0","commit":"59dc45d1027ff33546093a6448b28a53d719544b",...}`
- 容器名：`chatbi-qdrant-acceptance`（ephemeral，未挂载命名卷）
- 端口：`127.0.0.1:6333->6333/tcp`、`127.0.0.1:6334->6334/tcp`
- 就绪验证：`GET http://127.0.0.1:6333/collections` 返回 `{"result":{"collections":[]},"status":"ok"}`

启动命令：

```powershell
docker pull qdrant/qdrant:latest
docker run -d --name chatbi-qdrant-acceptance `
  -p 127.0.0.1:6333:6333 -p 127.0.0.1:6334:6334 `
  qdrant/qdrant:latest
```

证据：`qdrant_pull.log`、`qdrant_image_inspect.txt`、`qdrant_container_status.txt`、`docker_inspect_container.json`、`qdrant_root.json`、`qdrant_collections.json`、`qdrant_container_logs_tail.txt`、`container_cleanup.txt`。

## 3. Server 模式全量重建与核对

临时索引目录（不触碰生产 `rag_index_qdrant/`）：`eval_reports/deploy_acceptance/real_qdrant_20261222_135012/server_qdrant_index/`。先复制生产 `index_manifest.json`、`index_meta.json` 到临时目录作为元数据起点，服务端 collection 为全新重建。

环境变量（临时进程级，未写入 `.env` 或默认配置）：

```powershell
$env:QDRANT_URL='http://127.0.0.1:6333'
$env:CHATBI_VECTOR_BACKEND='qdrant'
$env:EMBED_PROVIDER='ollama'
$env:EMBED_MODEL='bge-m3'
```

### 3.1 语料口径说明（重要部署提示）

- 先执行 `python build_index.py --backend qdrant --qdrant-dir <tmp>`：成功，但默认 `rag_corpus.CORPUS` 为 **118** chunks（`embedded=118`、`mode=full`），不是生产索引的 131。
- 生产本地索引 `index_meta.json` 显示 131 chunks（财务制度 46 / 项目云手册 85），`update_history.jsonl` 显示 11:49 以 118 + 13 个知识块增量建成；对应语料文件为 `knowledge_assets/rag_blocks/corpus_knowledge_blocks_v1.json`（131 条）。
- 因此与服务端 131 口径对齐的正式重建命令为：

```powershell
Push-Location 'C:\Users\26647\Desktop\CHATBI-github'
python scripts/update_kb.py --apply --full --backend qdrant `
  --qdrant-dir 'C:\Users\26647\Desktop\CHATBI-github\eval_reports\deploy_acceptance\real_qdrant_20261222_135012\server_qdrant_index' `
  --corpus-json knowledge_assets/rag_blocks/corpus_knowledge_blocks_v1.json --json
Pop-Location
```

该命令退出码 0，真实调用 Ollama bge-m3 嵌入 131 个 chunk（`embedded=131`、`embedding_calls=1`），检索探针 `probe_ok=true`，并因临时目录已有 118 点的旧 manifest 自动创建了 pre-update 备份与 Qdrant 服务端快照（见第 5 节）。

证据：`build_index_server.log`、`update_kb_server_full_build.log`、`env.txt`、`python_env.txt`。

### 3.2 点数量 / 维度 / 元数据核对

`verify_server_points.py` 通过真实 HTTP 连接 `http://127.0.0.1:6333` 执行 scroll + retrieve 核对，结果见 `server_points_verify.json`（`ok=true`）：

- `server_mode=true`，`qdrant_url=http://127.0.0.1:6333`
- collection：`chatbi_kb_475fc34f`（`GET /collections` 仅此一个集合）
- manifest：`backend=qdrant`、`collection=chatbi_kb_475fc34f`、`count=131`、`embed_dim=1024`、`embed_model=bge-m3`、`embed_provider=ollama`、`corpus_hash=d06e8c014f55f4a9`、`built_at=2026-12-22 14:21:47`
- 服务端 collection：`points_count=131`、向量 `size=1024`、`distance=Euclid`、`status=green`
- scroll 实取 131 点：`missing_point_ids=0`、`payload_mismatch_chunks=0`
- 抽样点：`id=016c623e-e799-5660-9a11-b77bfca9dd52`，`chunk_id=chk_0f4719a2199ac403`，`topic=项目前期`，`source=外部素材·项目云手册`，`domain=项目云手册`，payload 含 `chunk_id/content_hash/text/source/topic/domain`，向量维度 1024
- 与生产本地 manifest 对比：两边均 131 chunks，`chunk_id` 集合完全一致，`content_hash` 差异 0，`corpus_hash` 同为 `d06e8c014f55f4a9`

证据：`collection_info.json`、`collection_info_after_full.json`、`collection_info_final.json`、`server_points_verify.json`、`server_points_verify.log`。

## 4. 检索验证与本地对比

### 4.1 固定 6 题 top-5（向量直查）

分别用 `probe_retrieval.py` 对 server 临时索引与生产索引的只读副本（`local_qdrant_copy/`，复制时排除了被占用的 `.lock`，未改生产目录）查询 bge-m3 嵌入后的 top-5：

- 对比结果（`retrieval_compare.json`）：`order_same=6/6`、`topics_same=6/6`、`scores_exact_same=6/6`
- 6 题：合同变更了钱怎么算？/ 甲方拖着不确认工程量怎么办？/ 哪些付款必须领导签字才能走？/ 怎么防止对方虚开发票？/ 为什么总价对不上不含税的数？/ 项目健康度报告看哪些指标？
- 延迟（每题含一次 Ollama `embed_query`）：server 平均 1342.02ms、local 平均 149.06ms；server 首次查询含客户端冷启动/HTTP 开销，且仅 6 次小规模样本，不代表生产性能结论。

证据：`retrieval_server.json`、`retrieval_server.log`、`retrieval_local.json`、`retrieval_local.log`、`retrieval_compare.json`、`retrieval_compare.log`。

### 4.2 `eval_retrieval.py` 指标

在两个独立子目录 cwd 运行 `python C:\Users\26647\Desktop\CHATBI-github\eval_retrieval.py`（报告写入证据子目录，未覆盖仓库既有 `reports/archive/2026-12-23/eval_retrieval_report.txt`）：

- Server 模式：`Hit@1=19/20=95.0%`、`Hit@3=20/20=100.0%`、`Hit@5=20/20=100.0%`、`MRR=0.975`、`Recall@5=100.0%`，退出码 0
- 本地模式副本：同指标（`Hit@1=19/20=95.0%`、`Hit@3=20/20=100.0%`、`Hit@5=20/20=100.0%`、`MRR=0.975`、`Recall@5=100.0%`），退出码 0
- 观察项：混合检索（向量+BM25+重排）top-5 列表在 4/20 题的 rank4-5 候选上有轻微差异（前 3 名与全部指标相同）；向量直查 top-5 完全一致，未发现阻塞性缺陷，差异可能来自 top-8/top-10 边界候选排序或近似/分段检索返回顺序，是否影响生产需在更大规模下复测。

证据：`eval_retrieval_server.log`、`eval_retrieval_local.log`、`eval_retrieval_server/eval_retrieval_report.txt`、`eval_retrieval_local/eval_retrieval_report.txt`。

## 5. Server 模式增量 noop、快照与回滚护栏

### 5.1 增量 noop

同一临时目录 + 同一 131 语料：

```powershell
python scripts/update_kb.py --dry-run --backend qdrant --qdrant-dir <tmp> --corpus-json knowledge_assets/rag_blocks/corpus_knowledge_blocks_v1.json --json
python scripts/update_kb.py --apply  --backend qdrant --qdrant-dir <tmp> --corpus-json knowledge_assets/rag_blocks/corpus_knowledge_blocks_v1.json --json
```

- dry-run：`mode=noop`、`unchanged=131`、`added/modified/deleted=0`、`policy_ok=true`
- apply：`mode=noop`、`mode_stats=noop`、`unchanged=131`、`embedded=0`、`embedding_calls=0`、`backup=null`、`probe_ok=true`（3 条探针全部命中）；无新增备份目录；服务端 points 仍为 131
- 注意：noop 时 `_apply_update` 仅重算本地 manifest/meta 并写 history（未触发重新嵌入，也未写入 `index_manifest.json` 的新 chunk 数据；集合未变）。

证据：`update_kb_server_dry_run_noop.log`、`update_kb_server_apply_noop.log`、`server_qdrant_index/update_history.jsonl`。

### 5.2 备份与 Qdrant 服务端快照

1. `update_kb.py --apply --full` 触发 pre-update 备份 `server_qdrant_index/_backups/20261222_142137_qdrant/`：
   - 仅含 `index_manifest.json`、`index_meta.json`、`backup_meta.json`，**不含**本地 `qdrant_data/`
   - `backup_meta.json`：`server_mode=true`、`local_data_backed_up=false`、`qdrant_snapshot={"collection":"chatbi_kb_475fc34f","name":"chatbi_kb_475fc34f-5932727877087515-2026-12-22-06-21-38-0.snapshot"}`
   - `GET /collections/chatbi_kb_475fc34f/snapshots` 列出该快照（size 1,413,120，checksum `92367c...`；该备份对应重建前 118 点状态，因为临时目录此前刚跑过默认 118 语料的 `build_index.py`）
2. 直接调用 `update_kb.create_backup(index_dir, 'qdrant', reason='acceptance_direct_helper')`（`backup_restore_probe.py`）：
   - 备份目录 `server_qdrant_index/_backups/20261222_142337_qdrant/`，仅 3 个 JSON 元数据文件，`has_local_qdrant_data_dir=false`
   - `server_mode=true`、`local_data_backed_up=false`
   - 新建快照 `chatbi_kb_475fc34f-5932727877087515-2026-12-22-06-23-38-1.snapshot`（size 2,836,480，对应 131 点状态），`GET /snapshots` 可列出，`snapshot_listed_on_server=true`

### 5.3 回滚护栏

- `restore_backup(index_dir, backup_dir)` 抛出 `RuntimeError: Qdrant Server 模式不支持本地目录回滚：备份未包含远程集合数据...`（`restore_refused=true`）
- CLI `python scripts/update_kb.py --backend qdrant --qdrant-dir <tmp> ... --rollback latest` 返回退出码 **2**，stderr 输出相同拒绝提示
- 拒绝后 `index_manifest.json` 字节级未变化（`manifest_unchanged=true`），服务端集合仍 131 点（`collection_points_after_refusal=131`）

### 5.4 诚实限制

- 未执行“从快照在新 Qdrant 实例上 recover 并重跑检索”的完整服务端恢复演练；只验证了快照创建、服务端 listing、回滚护栏拒绝与数据未被破坏。
- 验收容器为 ephemeral，快照文件位于容器内，容器删除后快照亦随之销毁；生产需挂载持久卷/导出快照到仓库外备份目录，并另行做恢复演练。
- 未测试真实大批量增量更新（本次 only noop），也未测试 Qdrant API Key 鉴权模式。

证据：`server_snapshots.json`、`server_snapshots_after_helper.json`、`backup_restore_probe.json`、`backup_restore_probe.log`、`backup_restore_refusal_cli.log`。

## 6. vLLM / Xinference 真实环境探查（只读，未下载模型）

### 6.1 证据输出摘要

- Windows `nvidia-smi`（`nvidia_smi_windows.txt`）：`NVIDIA GeForce RTX 5070 Ti Laptop GPU`，显存 `8553MiB / 12227MiB`（约 8.5GB 已被 Ollama llama-server、桌面/浏览器/Coze 等占用），驱动 591.97，CUDA 13.1。
- 端口（`ports_windows.txt`）：仅 `127.0.0.1:6333/6334`（验收 Qdrant）、`127.0.0.1:8000`（旧 SQLite app）、`::11434`（Ollama）；**8001/8002/9997 未监听**。WSL 内 `curl 127.0.0.1:8001/8002/9997/v1/models` 均 HTTP 000。
- WSL（Ubuntu，`vllm_env_probe.log` / `vllm_xinference_probe_extra.log`）：
  - `nvidia-smi -L` 可见 `NVIDIA GeForce RTX 5070 Ti Laptop GPU`，`/dev/dxg` 与 `/usr/lib/wsl/lib/libcuda.so` 存在
  - `/home/wsl/chatbi-vllm/bin/python`：Python 3.12.16，`torch 2.14.0+cpu`，`cuda_available False`，`cuda_version None`
  - `vllm 0.35.0` 已安装，但 `/home/wsl/chatbi-vllm/bin/vllm --version` 失败：`ImportError: libcudart.so.13: cannot open shared object file: No such file or directory`
  - `transformers 5.25.1`、`huggingface-hub 2.8.0` 已安装；`xinference`、`sentence-transformers`、`modelscope` **NOT_INSTALLED**（WSL venv 与 Windows Python 均未安装 xinference）
  - 模型权重/缓存：`/home/wsl/.cache/huggingface`、`/home/wsl/.cache/modelscope`、`/home/wsl/models` 等均不存在；`find /home/wsl -maxdepth 5` 仅见 flashinfer 的 `qwen_3_5_*.py` 源码文件，未见任何 `*.safetensors`/`*.gguf`/Qwen3/bge-m3 权重；Windows `C:\Users\26647\.cache\huggingface\hub` 仅 `models--BAAI--bge-small-zh-v1.5`、`models--Systran--faster-whisper-small`；`.cache\modelscope` 仅锁文件。

### 6.2 结论：未联调阻塞

- 真实 **vLLM Qwen3-8B / Qwen3-4B 服务未启动、未验证**：WSL venv 是 CPU 版 torch，vLLM CUDA 扩展缺少 `libcudart.so.13`；且没有 Qwen3 权重；8001/8002 无服务。
- 真实 **Xinference bge-m3 服务未启动、未验证**：Xinference 未安装，无 bge-m3 权重，9997 无服务。
- 本次真实 embedding 全部走 Windows Ollama `bge-m3`（Ollama `/api/tags` 可见 `bge-m3:latest`、`qwen3:8b`、`qwen3:4b`），未下载任何多 GB 模型。
- 解除阻塞需要（供部署排期参考）：安装 CUDA 版 torch/vLLM 运行库（补 `libcudart.so.13` 等 CUDA 13 库）或调整 WSL CUDA 环境；安装 Xinference（若仍选该方案）；准备/下载 Qwen3-8B/4B 与 bge-m3 权重；并注意 Windows GPU 当前已占用约 8.5GB / 12GB，单卡并发容量需评估。

证据：`nvidia_smi_windows.txt`、`ports_windows.txt`、`vllm_env_probe.sh`、`vllm_env_probe_extra.sh`、`vllm_xinference_probe.log`、`vllm_xinference_probe_extra.log`、`windows_xinference_probe.log`。

## 7. 发现与风险提示（未改代码）

1. **部署口径陷阱（非阻塞 bug）**：`build_index.py --backend qdrant` 默认使用 `rag_corpus.CORPUS`（118 chunks），而当前生产索引是 131 chunks（来自 `knowledge_assets/rag_blocks/corpus_knowledge_blocks_v1.json`）。部署重建若只跑 `build_index.py` 会少 13 个知识块，必须用 `scripts/update_kb.py --corpus-json knowledge_assets/rag_blocks/corpus_knowledge_blocks_v1.json`（或确保 pipeline 同步语料）。建议后续在部署文档/启动脚本中固化。
2. **混合检索轻微差异（观察项）**：`eval_retrieval.py` 在 server 与 local 的指标完全相同，但 4/20 题 rank4-5 候选受向量 top-k 边界影响存在差异；向量直查 top-5 完全一致。建议后续在真实规模下复测是否需固定 tie-break/召回参数。
3. **Docker Desktop 启动方式（环境观察）**：初始 Docker Desktop 未运行，普通启动子进程会随命令会话退出；本次用 WMI `Win32_Process.Create` 分离启动后引擎就绪。验收后容器已删除，Docker Desktop 保持运行；`qdrant/qdrant:latest` 镜像仍在本地缓存。
4. **生产本地索引未被改动**（`production_index_untouched_check.txt`）：`rag_index_qdrant/index_manifest.json` 仍为 `built_at=2026-12-22 11:49:41`、`count=131`、collection `chatbi_kb_475fc34f`、SHA256 `443a36e6f79918417300a557a378ba56f587d4341ad1aebd1df09f62f2455575`；`update_history.jsonl` 仍 2 条且最后时间为 11:49:12。

## 8. 证据文件清单（`eval_reports/deploy_acceptance/real_qdrant_20261222_135012/`）

- 容器/环境：`qdrant_pull.log`、`qdrant_image_inspect.txt`、`qdrant_container_status.txt`、`docker_inspect_container.json`、`qdrant_root.json`、`qdrant_collections.json`、`collection_info.json`、`collection_info_after_full.json`、`collection_info_final.json`、`qdrant_container_logs_tail.txt`、`container_cleanup.txt`、`env.txt`、`python_env.txt`
- 构建/核对：`build_index_server.log`、`update_kb_server_full_build.log`、`verify_server_points.py`、`server_points_verify.json`、`server_points_verify.log`、`production_index_untouched_check.txt`
- 检索对比：`probe_retrieval.py`、`retrieval_server.json`、`retrieval_server.log`、`retrieval_local.json`、`retrieval_local.log`、`compare_retrieval.py`、`retrieval_compare.json`、`retrieval_compare.log`、`eval_retrieval_server.log`、`eval_retrieval_local.log`、`eval_retrieval_server/`、`eval_retrieval_local/`
- noop/备份/回滚：`update_kb_server_dry_run_noop.log`、`update_kb_server_apply_noop.log`、`server_snapshots.json`、`server_snapshots_after_helper.json`、`backup_restore_probe.py`、`backup_restore_probe.json`、`backup_restore_probe.log`、`restore_backup_refusal_cli.log`
- vLLM/Xinference：`nvidia_smi_windows.txt`、`ports_windows.txt`、`vllm_env_probe.sh`、`vllm_env_probe_extra.sh`、`vllm_xinference_probe.log`、`vllm_xinference_probe_extra.log`、`windows_xinference_probe.log`
- 临时索引/对比副本：`server_qdrant_index/`（manifest/meta/backups/history）、`local_qdrant_copy/`（生产索引只读副本，含排除的 `.lock`）
