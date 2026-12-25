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

# ---- Embedding 适配层：EMBED_PROVIDER=ollama（默认）/ xinference / openai（OpenAI 兼容接口）----
EMBED_PROVIDER = os.getenv('EMBED_PROVIDER', 'ollama').strip().lower()
EMBED_BASE_URL = os.getenv('EMBED_BASE_URL', '').strip().rstrip('/')
EMBED_API_KEY = os.getenv('EMBED_API_KEY', 'local').strip()
# Embedding 请求超时（秒）：CPU 上 bge-m3 大批量重建较慢，可调大（如 300）；默认保持 30s
EMBED_TIMEOUT_SECONDS = float(os.getenv('EMBED_TIMEOUT_SECONDS', '30') or '30')


def embeddings_base_url():
    if EMBED_BASE_URL:
        return EMBED_BASE_URL
    if EMBED_PROVIDER == 'ollama':
        return OLLAMA_URL.rstrip('/')
    if EMBED_PROVIDER == 'xinference':
        return 'http://127.0.0.1:9997/v1'
    return ''


def make_embeddings():
    """按 EMBED_PROVIDER 创建向量模型客户端；graph.py 与 build_index.py 共用同一入口。"""
    base = embeddings_base_url()
    if EMBED_PROVIDER == 'ollama':
        from langchain_ollama import OllamaEmbeddings
        return OllamaEmbeddings(model=EMBED_MODEL, base_url=base,
                                client_kwargs={'timeout': EMBED_TIMEOUT_SECONDS})
    if EMBED_PROVIDER in ('xinference', 'openai'):
        if not base:
            raise RuntimeError('EMBED_PROVIDER=openai 需要配置 EMBED_BASE_URL')
        from langchain_openai import OpenAIEmbeddings
        key = EMBED_API_KEY or (OPENAI_API_KEY if EMBED_PROVIDER == 'openai' else 'local')
        return OpenAIEmbeddings(model=EMBED_MODEL,
                                base_url=base,
                                api_key=key,
                                check_embedding_ctx_length=False,
                                request_timeout=EMBED_TIMEOUT_SECONDS)
    raise RuntimeError(f'未知 EMBED_PROVIDER: {EMBED_PROVIDER}')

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
# 状态后端：sqlite（本地开发/默认）/ mysql（生产多 worker 共享状态、审核队列、任务队列）
STATE_BACKEND = os.getenv('CHATBI_STATE_BACKEND', 'sqlite').strip().lower()
# 会话检查点后端：sqlite（默认，兼容旧行为）/ mysql（多进程/多副本共享 LangGraph 检查点）
CHECKPOINT_BACKEND = os.getenv('CHATBI_CHECKPOINT_BACKEND', 'sqlite').strip().lower()
# 后台任务消费 worker 数（SQLite 后端应保持 1；MySQL 后端可 >1）
WORKER_CONCURRENCY = max(1, int(os.getenv('CHATBI_WORKERS', '1')))
# MySQL 任务租约秒数：worker 崩溃后超过租约可被其他 worker 重新认领
JOB_LEASE_SECONDS = max(10, int(os.getenv('CHATBI_JOB_LEASE', '120')))

# ---- 检索 ----
RAG_TOP_K = int(os.getenv('CHATBI_RAG_TOP_K', '4'))             # 混合检索最终 top-k 喂给 LLM
RAG_INDEX_DIR = os.getenv('CHATBI_RAG_INDEX_DIR',
                          os.path.join(BASE_DIR, 'rag_index'))      # FAISS 基线/回退索引目录
QDRANT_DIR = os.getenv('CHATBI_QDRANT_DIR',
                       os.path.join(BASE_DIR, 'rag_index_qdrant')) # Qdrant 本地持久化索引目录
# 向量后端：auto（有可用 Qdrant 优先，否则 FAISS）/ faiss / qdrant
VECTOR_BACKEND = os.getenv('CHATBI_VECTOR_BACKEND', 'auto').strip().lower()
# Qdrant Server 模式（部署）：配置 QDRANT_URL 后优先走远程服务；留空则使用本地持久化目录 QDRANT_DIR
QDRANT_URL = os.getenv('QDRANT_URL', '').strip().rstrip('/')
QDRANT_API_KEY = os.getenv('QDRANT_API_KEY', '').strip()

# ---- vLLM 模型服务（OpenAI 兼容接口；LLM_PROVIDER=vllm 或多 Agent provider=vllm 时使用）----
VLLM_BASE_URL = os.getenv('VLLM_BASE_URL', 'http://127.0.0.1:8001/v1').strip().rstrip('/')
VLLM_BASE_URL_8B = os.getenv('VLLM_BASE_URL_8B', VLLM_BASE_URL).strip().rstrip('/')
VLLM_BASE_URL_4B = os.getenv('VLLM_BASE_URL_4B', VLLM_BASE_URL).strip().rstrip('/')
VLLM_API_KEY = os.getenv('VLLM_API_KEY', 'local').strip()

# ---- 权限（RBAC 部门级数据隔离）----
# 默认关闭：不传 role/dept 时行为与旧版本完全一致（向后兼容）；开启后按角色白名单 + 部门行级过滤
RBAC_ENABLED = os.getenv('CHATBI_RBAC_ENABLED', '0') == '1'

# ---- 并发控制（本地 Ollama 单实例：信号量限流，超出排队而不是并发抢算力）----
OLLAMA_POOL_SIZE = int(os.getenv('CHATBI_OLLAMA_POOL', '1'))

# ---- 定时调度（spark 离线分析；默认关闭，ENABLE_SCHEDULER=1 开启）----
ENABLE_SCHEDULER = os.getenv('ENABLE_SCHEDULER', '0') == '1'
SCHEDULE_INTERVAL_SECONDS = int(os.getenv('SCHEDULE_INTERVAL_SECONDS', '3600'))   # 定时任务间隔（秒）

# ---- 多 Agent 协同（默认关闭：主链路和评测不变；开启后 规划→执行复核→最终审查→人工确认）----
# 模型角色默认：Planner/Reviewer = DeepSeek Flash 1214（openai/deepseek-flash）；Executors = ollama/qwen3:8b + qwen3:4b
MULTI_AGENT_ENABLED = os.getenv('CHATBI_MULTI_AGENT', '0') == '1'
MULTI_AGENT_PLANNER_LLM = os.getenv('CHATBI_MULTI_AGENT_PLANNER_LLM', '1') == '1'
# 兼容两种写法：CHATBI_MULTI_AGENT_MAX_ROUNDS（推荐）或旧写法 MULTI_AGENT_MAX_ROUNDS
MULTI_AGENT_MAX_ROUNDS = int(os.getenv('CHATBI_MULTI_AGENT_MAX_ROUNDS',
                                       os.getenv('MULTI_AGENT_MAX_ROUNDS', '2')))


def is_local_or_private_url(url: str) -> bool:
    """判断 URL 是否指向本机或内网地址（多 Agent 数据出网硬门禁用）。"""
    import ipaddress
    import socket
    from urllib.parse import urlparse

    raw = (url or '').strip()
    if not raw:
        return False
    try:
        parsed = urlparse(raw)
    except Exception:
        return False
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    if host in ('localhost', 'host.docker.internal', 'gateway.docker.internal') or host.endswith(('.local', '.internal')):
        return True

    def _ip_ok(addr: str) -> bool:
        try:
            ip = ipaddress.ip_address(addr.split('%')[0])
            return ip.is_loopback or ip.is_private or ip.is_link_local
        except ValueError:
            return False

    if _ip_ok(host):
        return True
    try:
        infos = socket.getaddrinfo(
            host, parsed.port or (443 if parsed.scheme == 'https' else 80),
            proto=socket.IPPROTO_TCP)
    except Exception:
        return False
    ips = [info[4][0] for info in infos if info and info[4]]
    return bool(ips) and all(_ip_ok(addr) for addr in ips)


def multi_agent_egress_allowed(provider: str = 'openai', model: str = '') -> bool:
    """多 Agent 复核调用的模型端点是否允许出网：openai/vllm 必须为本机或内网地址。

    - 多 Agent 默认关闭（MULTI_AGENT_ENABLED=False）时始终返回 True；
    - 开启后，任何指向公网地址的 openai/vllm 端点都会被拒绝（fail-closed）。
    """
    if not MULTI_AGENT_ENABLED:
        return True
    if provider == 'openai':
        return is_local_or_private_url(OPENAI_BASE_URL)
    if provider == 'vllm':
        url = VLLM_BASE_URL_4B if '4b' in (model or '').lower() else VLLM_BASE_URL_8B
        return is_local_or_private_url(url)
    return True
