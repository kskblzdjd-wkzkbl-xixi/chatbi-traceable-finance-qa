# 真实 Xinference bge-m3 验收报告（2026-12-22，Agent-D）

> 证据目录：`eval_reports/deploy_acceptance/real_xinference_20261222_175523/`
> 结论：**真实 Xinference 5.1.0 OpenAI 兼容 embedding 服务已跑通（CPU，bge-m3，1024 维）**；用 Xinference embedding 在临时 Qdrant 目录全量重建 131 块成功，检索评测 Hit@1 19/20、Hit@3/5 20/20、MRR 0.975、Recall@5 100%，与既有基线持平。发现并修复了一个真实缺陷：CPU 上 131 块批量 embedding 需约 86s，原 `request_timeout=30s` 硬编码会导致重建超时；已新增可配置 `EMBED_TIMEOUT_SECONDS`（默认 30s，CPU Xinference 重建建议 300s）。

## 1. 运行环境与服务

| 项 | 值 |
|---|---|
| 运行环境 | WSL Ubuntu 独立 venv `/home/wsl/xinference-venv`（未污染 `/home/wsl/chatbi-vllm` 与应用 Python） |
| 版本 | Python 3.12.16、`torch 2.16.0+cpu`（cuda=False）、`xinference 5.1.0`、`transformers 5.27.1`、`sentence-transformers 5.7.0` |
| 模型权重 | `/home/wsl/models/bge-m3`（ModelScope 下载，`pytorch_model.bin` 2,271,145,830 字节） |
| 服务 | `xinference-local --host 127.0.0.1 --port 9997`，模型 `bge-m3`（engine=`sentence_transformers`），CPU 运行、不占用 GPU |
| 关键启动选项 | `XINFERENCE_AUTH_ADVANCED=0`（否则新版本默认 401）；`--disable-virtual-env`（避免 Xinference 自建 venv 重装 torch）；卸载与 torch ABI 不匹配的 torchvision（纯文本 embedding 不需要） |
| 交互兼容 | `GET /v1/models` 200（含 `bge-m3`，dimensions=1024）；`POST /v1/embeddings` 200，1024 维、有限值、norm≈1.0；首次调用约 22.0s（含加载），预热后单条约 6.2~7.9s |

启动脚本证据：`scripts/start_xinference_and_launch.sh`、`xinference_server_run.log`、`server_info.txt`、`v1_models.json`、`embeddings_response.json`。

## 2. 临时 Qdrant 131 块全量重建

不修改生产 `rag_index_qdrant`，临时目录：`C:\Users\26647\AppData\Local\Temp\chatbi_qdrant_xinference_20261222_175523`。

- **第一次**：`update_kb.py --apply --full --backend qdrant --qdrant-dir <tmp> --corpus-json knowledge_assets/rag_blocks/corpus_knowledge_blocks_v1.json`，退出码 1，`Request timed out`（98.6s）：131 条一批在 CPU bge-m3 上实际需要约 **86.2s**，超过原 `settings.py` 硬编码 `request_timeout=30.0`。
- **第二次**：仅通过证据目录内运行时 `sitecustomize.py`（PYTHONPATH）将 `OpenAIEmbeddings` 超时提高到 300s（未改仓库代码/.env/测试）：退出码 0，耗时 117.45s：
  - `embedded=131`、`embedding_calls=1`、检索探针 **PASS**；
  - manifest：`count=131`、`collection=chatbi_kb_83b3224b`、`corpus_hash=d06e8c014f55f4a9`、`embed_provider=xinference`、`embed_model=bge-m3`、`embed_dim=1024`。
- **随后已修复**：`settings.py` 新增 `EMBED_TIMEOUT_SECONDS = float(os.getenv('EMBED_TIMEOUT_SECONDS', '30') or '30')`，Ollama/OpenAI 兼容 embedding 客户端统一使用该超时；CPU Xinference 重建请设 `EMBED_TIMEOUT_SECONDS=300`（GPU/高速服务可保持默认 30）。

## 3. 检索评测

使用临时 Xinference 索引执行 `eval_retrieval.py`（证据：`eval_retrieval.log` / `eval_retrieval_report.txt`）：

- **Hit@1 = 19/20 (95.0%)**
- **Hit@3 = 20/20**
- **Hit@5 = 20/20**
- **MRR = 0.975**
- **Recall@5 = 100.0%**

与既有基线持平（此前同 131 块级别 Hit@1 18~19/20、MRR 0.95~0.975），通过。

## 4. 边界与生产建议

- 本次 Xinference 为 **CPU** 运行：batch 131 需要约 86s、预热后单条 embedding 约 6~8s；生产建议用 GPU Xinference 或把 embedding 批量/超时配置化（已加 `EMBED_TIMEOUT_SECONDS`），不要把 CPU 86s 当生产吞吐能力。
- 本轮是“独立验收”：Xinference 与 vLLM 没有同时常驻验证（显卡/内存预算另算）；生产目标组合需在目标机器上做联合预算与压测。
- Xinference 5.1 默认高级鉴权：本次为验证设 `XINFERENCE_AUTH_ADVANCED=0`；生产应启用鉴权并同步 `EMBED_API_KEY`，不要沿用本地 `local`。
- 临时 Qdrant 目录仅为验收，生产索引仍是既有 `rag_index_qdrant`（131 块 / collection `chatbi_kb_475fc34f`）；切换 `EMBED_PROVIDER=xinference` 前必须按流程全量重建并核对 manifest/corpus_hash。
- 验收后已停止 Xinference（释放 CPU/内存）；Ollama 模型与 8000 旧实例未动。
