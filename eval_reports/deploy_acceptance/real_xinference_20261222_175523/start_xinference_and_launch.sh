#!/usr/bin/env bash
# Exact commands used for the real Xinference bge-m3 runtime validation (WSL Ubuntu).
# 1) Install isolated CPU venv + download weights:
#    bash install_xinference.sh
#    bash download_bge_m3.sh   # ModelScope BAAI/bge-m3 -> /home/wsl/models/bge-m3
#    (host venv torchvision 0.29.2 uninstalled due to torchvision::nms ABI mismatch; not needed for text embedding)
# 2) Start Xinference (auth disabled so OpenAI-compatible /v1 accepts EMBBED_API_KEY=local):
export HOME=/home/wsl
export XINFERENCE_HOME=/home/wsl/.xinference
export XINFERENCE_AUTH_ADVANCED=0
/home/wsl/xinference-venv/bin/xinference-local --host 127.0.0.1 --port 9997 --log-level INFO
# 3) Launch bge-m3 reusing host CPU torch/sentence-transformers:
/home/wsl/xinference-venv/bin/xinference launch \
  -e http://127.0.0.1:9997 \
  -n bge-m3 -t embedding -en sentence_transformers \
  -mp /home/wsl/models/bge-m3 --disable-virtual-env
# 4) Verify + temp Qdrant rebuild + retrieval eval:
#    bash verify_embedding.sh
#    powershell -File run_update_kb.ps1
#    powershell -File run_eval_retrieval.ps1
