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

# ---- LLM 适配层：LLM_PROVIDER=ollama（默认，本地 Ollama）/ openai（OpenAI 兼容接口）----
LLM_PROVIDER = os.getenv('LLM_PROVIDER', 'ollama').strip().lower()
OPENAI_BASE_URL = os.getenv('OPENAI_BASE_URL', 'https://api.deepseek.com')
OPENAI_API_KEY = os.getenv('OPENAI_API_KEY', '')
OPENAI_MODEL = os.getenv('OPENAI_MODEL', 'deepseek-chat')  # .env 里会覆盖为 deepseek-flash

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

# ---- 权限（RBAC 部门级数据隔离）----
# 默认关闭：不传 role/dept 时行为与旧版本完全一致（向后兼容）；开启后按角色白名单 + 部门行级过滤
RBAC_ENABLED = os.getenv('CHATBI_RBAC_ENABLED', '0') == '1'

# ---- 并发控制（本地 Ollama 单实例：信号量限流，超出排队而不是并发抢算力）----
OLLAMA_POOL_SIZE = int(os.getenv('CHATBI_OLLAMA_POOL', '1'))

# ---- 定时调度（spark 离线分析；默认关闭，ENABLE_SCHEDULER=1 开启）----
ENABLE_SCHEDULER = os.getenv('ENABLE_SCHEDULER', '0') == '1'
SCHEDULE_INTERVAL_SECONDS = int(os.getenv('SCHEDULE_INTERVAL_SECONDS', '3600'))   # 定时任务间隔（秒）
