# -*- coding: utf-8 -*-
# settings.py — 统一配置入口：读脚本同目录 .env（可选），提供 DB / LLM / 服务 / 状态 全局配置
# .env 不存在时用内置默认值（本地开发零配置即可跑）；GitHub 只提交 .env.example，密钥类配置不入库
import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_ENV_FILE = os.path.join(BASE_DIR, '.env')
if os.path.exists(_ENV_FILE):
    with open(_ENV_FILE, encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith('#') and '=' in line:
                k, _, v = line.partition('=')
                os.environ.setdefault(k.strip(), v.strip().strip('"'))

# ↓ DB 连接参数：供 graph.py / load_data.py 共用；字段名与 pymysql.connect 入参一致
DB = dict(host=os.getenv('DB_HOST', '127.0.0.1'),
          port=int(os.getenv('DB_PORT', '3306')),
          user=os.getenv('DB_USER', 'root'),
          password=os.getenv('DB_PASSWORD', ''),
          charset='utf8mb4',
          database=os.getenv('DB_NAME', 'finance_chatbi'))
OLLAMA_URL = os.getenv('OLLAMA_URL', 'http://127.0.0.1:11434')   # Ollama 服务地址
LLM_MODEL = os.getenv('LLM_MODEL', 'qwen3:8b')                    # 对话/生成用模型
EMBED_MODEL = os.getenv('EMBED_MODEL', 'bge-m3')                  # 向量模型

# ---- 服务层 ----
HOST = os.getenv('CHATBI_HOST', '127.0.0.1')                      # 容器里设 0.0.0.0
PORT = int(os.getenv('PORT', '8000'))
MAX_QUEUE = int(os.getenv('CHATBI_MAX_QUEUE', '30'))              # 全局等待队列上限（满了 503；默认覆盖 20 人并发）
MAX_SESSIONS = int(os.getenv('CHATBI_MAX_SESSIONS', '200'))       # 会话检查点保留数（淘汰最旧）
ACCESS_TOKEN = os.getenv('CHATBI_ACCESS_TOKEN', '').strip()       # 访问口令；空=不启用
JOB_TTL_SECONDS = int(os.getenv('CHATBI_JOB_TTL', '600'))         # 已完成 job 结果保留时长
LOG_LEVEL = os.getenv('CHATBI_LOG_LEVEL', 'INFO').upper()

# ---- 状态持久化（SQLite：任务 / 审计 / 会话检查点，重启不丢）----
STATE_DB = os.getenv('CHATBI_STATE_DB',
                     os.path.join(BASE_DIR, 'data', 'chatbi.sqlite'))

# ---- 检索 ----
RAG_TOP_K = int(os.getenv('CHATBI_RAG_TOP_K', '4'))             # 混合检索最终 top-k 喂给 LLM
