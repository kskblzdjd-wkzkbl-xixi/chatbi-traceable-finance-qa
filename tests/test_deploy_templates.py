# -*- coding: utf-8 -*-
"""部署模板静态校验：deploy/nginx.conf 与 docker-compose.prod.yml（全离线，不依赖 docker/PyYAML）。

仅读取仓库文件做文本/结构断言，覆盖：
- nginx：upstream、代理头、限流 zone 与 location、/metrics 内网 allow-deny、安全响应头、
  review 保护模板（默认注释）、静态缓存、TLS 占位、无真实密钥/证书入库；
- compose：服务与 profiles、healthcheck、logging、回环端口、内部网络边界、GPU 配置、
  命名卷与只读 bind mount、env_file 占位与变量一致性、nginx 挂载接线。
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEPLOY_DIR = ROOT / 'deploy'
NGINX_CONF = DEPLOY_DIR / 'nginx.conf'
COMPOSE_PROD = ROOT / 'docker-compose.prod.yml'
ENV_PROD_EXAMPLE = ROOT / '.env.prod.example'


# ---------------------------------------------------------------------------
# 文本解析辅助
# ---------------------------------------------------------------------------
def _active_lines(text: str) -> str:
    return '\n'.join(ln for ln in text.splitlines()
                     if ln.strip() and not ln.strip().startswith('#'))


def _nginx_block(conf: str, header_prefix: str) -> str:
    """按大括号配对提取以 header_prefix 开头的 nginx 块（含头行）。"""
    lines = conf.splitlines()
    pattern = re.compile(r'^\s*' + re.escape(header_prefix) + r'\s*\{$')
    for i, line in enumerate(lines):
        if pattern.match(line):
            depth = 0
            out = []
            for ln in lines[i:]:
                out.append(ln)
                depth += ln.count('{') - ln.count('}')
                if depth == 0:
                    return '\n'.join(out)
            raise AssertionError(f'unbalanced block: {header_prefix}')
    raise AssertionError(f'nginx block not found: {header_prefix}')


def _compose_block(text: str, name: str) -> str:
    """提取 compose services 下某个顶层服务块（2 空格缩进键）。"""
    lines = text.splitlines()
    start = None
    for i, line in enumerate(lines):
        if re.match(rf'^  {re.escape(name)}:\s*$', line):
            start = i
            break
    assert start is not None, f'service not found in compose: {name}'
    block = [lines[start]]
    for line in lines[start + 1:]:
        if line.strip() and not line.startswith('    '):
            break
        block.append(line)
    return '\n'.join(block)


def _top_level_block(text: str, key: str) -> str:
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.startswith(key + ':'):
            block = [line]
            for ln in lines[i + 1:]:
                if ln.strip() and not ln[0].isspace():
                    break
                block.append(ln)
            return '\n'.join(block)
    raise AssertionError(f'top-level key not found: {key}')


def _child_block(parent_block: str, child: str) -> str:
    lines = parent_block.splitlines()
    for i, line in enumerate(lines):
        if re.match(rf'^  {re.escape(child)}:\s*$', line):
            block = [line]
            for ln in lines[i + 1:]:
                if ln.strip() and not ln.startswith('    '):
                    break
                block.append(ln)
            return '\n'.join(block)
    raise AssertionError(f'child key not found: {child}')


def _list_items(block: str, key: str, *, active_only: bool = True) -> list:
    """提取 YAML 块中 key: 下的 `- item` 列表项；active_only 时跳过注释行。"""
    lines = block.splitlines()
    items = []
    collecting = False
    for ln in lines:
        raw = ln.strip()
        if not collecting:
            if raw.startswith(key + ':'):
                rest = raw[len(key) + 1:].strip()
                collecting = True
                if rest and not rest.startswith('#'):
                    items.append(rest.strip('"\''))
            continue
        if not raw:
            continue
        if raw.startswith('#'):
            if active_only:
                continue
            continue
        if raw.startswith('- '):
            items.append(raw[2:].strip().strip('"\''))
        elif not ln.startswith(' '):
            break
        else:
            collecting = False
    return items


def _env_example_keys() -> set:
    keys = set()
    for line in ENV_PROD_EXAMPLE.read_text(encoding='utf-8').splitlines():
        m = re.match(r'^([A-Z][A-Z0-9_]*)=', line)
        if m:
            keys.add(m.group(1))
    return keys


# ---------------------------------------------------------------------------
# deploy/nginx.conf
# ---------------------------------------------------------------------------
def test_nginx_upstream_proxy_headers_and_timeouts():
    conf = NGINX_CONF.read_text(encoding='utf-8')
    active = _active_lines(conf)
    upstream = _nginx_block(conf, 'upstream chatbi_app')
    assert 'server app:8000;' in upstream
    assert 'keepalive 16;' in upstream

    for directive in (
        'proxy_http_version 1.1;',
        'proxy_set_header Host $host;',
        'proxy_set_header X-Real-IP $remote_addr;',
        'proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;',
        'proxy_set_header X-Forwarded-Proto $scheme;',
        'proxy_set_header Connection "";',
        'proxy_connect_timeout 5s;',
        'proxy_send_timeout 60s;',
        'proxy_read_timeout 60s;',
    ):
        assert directive in active, directive


def test_nginx_rate_limit_zones_and_locations():
    conf = NGINX_CONF.read_text(encoding='utf-8')
    active = _active_lines(conf)
    assert 'limit_req_zone $binary_remote_addr zone=chatbi_api:10m rate=20r/s;' in active
    assert 'limit_req_zone $binary_remote_addr zone=chatbi_chat:10m rate=5r/s;' in active
    assert 'limit_req_zone $binary_remote_addr zone=chatbi_review:10m rate=2r/s;' in active
    assert 'limit_conn_zone $binary_remote_addr zone=chatbi_conn:10m;' in active
    assert 'limit_conn chatbi_conn 50;' in active

    expectations = {
        'location = /api/health': 'limit_req zone=chatbi_api burst=10 nodelay;',
        'location = /api/chat': 'limit_req zone=chatbi_chat burst=10 nodelay;',
        'location = /api/agent/review': 'limit_req zone=chatbi_chat burst=5 nodelay;',
        'location ^~ /api/review': 'limit_req zone=chatbi_review burst=10 nodelay;',
        'location = /review.html': 'limit_req zone=chatbi_review burst=10 nodelay;',
        'location ^~ /api/': 'limit_req zone=chatbi_api burst=20 nodelay;',
    }
    for header, expected in expectations.items():
        block = _active_lines(_nginx_block(conf, header))
        assert expected in block, header
        assert 'proxy_pass http://chatbi_app;' in block, header


def test_nginx_metrics_allow_deny_only_internal():
    conf = NGINX_CONF.read_text(encoding='utf-8')
    for header in ('location = /metrics', 'location = /api/metrics'):
        block = _active_lines(_nginx_block(conf, header))
        assert 'allow 127.0.0.1;' in block
        assert 'allow 10.0.0.0/8;' in block
        assert 'deny all;' in block
        assert 'allow all;' not in block
        assert 'access_log off;' in block
        assert 'proxy_pass http://chatbi_app;' in block
        # allow 必须在 deny all 之前，否则规则无效
        assert block.index('allow 127.0.0.1;') < block.index('deny all;')
        assert block.index('allow 10.0.0.0/8;') < block.index('deny all;')


def test_nginx_security_headers_and_limits():
    active = _active_lines(NGINX_CONF.read_text(encoding='utf-8'))
    assert 'server_tokens off;' in active
    assert 'client_max_body_size 256k;' in active
    assert 'client_body_timeout 10s;' in active
    assert 'keepalive_timeout 65s;' in active
    for header in (
        'add_header X-Content-Type-Options "nosniff" always;',
        'add_header X-Frame-Options "DENY" always;',
        'add_header Referrer-Policy "no-referrer" always;',
        'add_header Permissions-Policy "geolocation=(), microphone=(), camera=()" always;',
    ):
        assert header in active, header
    csp = re.search(r'add_header Content-Security-Policy "([^"]+)" always;', active)
    assert csp, 'CSP header missing'
    policy = csp.group(1)
    for token in ("default-src 'self'", "frame-ancestors 'none'", "base-uri 'self'", "connect-src 'self'"):
        assert token in policy, token


def test_nginx_details_review_tls_placeholders_and_no_secrets():
    raw = NGINX_CONF.read_text(encoding='utf-8')
    active = _active_lines(raw)

    # 默认只监听 80；TLS 为按注释启用的占位，证书由运维挂载而非入库
    assert 'listen 80;' in active
    assert 'listen 443 ssl;' not in active
    assert '# ssl_certificate     /etc/nginx/certs/chatbi.fullchain.pem;' in raw
    assert '# ssl_certificate_key /etc/nginx/certs/chatbi.key;' in raw
    assert '# ssl_protocols TLSv1.2 TLSv1.3;' in raw
    assert raw.count('ssl_certificate ') == 1  # 仅在注释中出现

    # 人工确认入口默认强制 Basic Auth（fail-closed：未挂载 htpasswd 时该入口 500，不裸奔）
    for header in ('location ^~ /api/review', 'location = /review.html'):
        block = _nginx_block(raw, header)
        active_block = _active_lines(block)
        assert 'auth_basic "CHATBI Human Review";' in active_block
        assert 'auth_basic_user_file /etc/nginx/.htpasswd_chatbi;' in active_block
        assert '# allow 10.0.0.0/8;' in block
        assert '# deny all;' in block
        assert 'proxy_pass http://chatbi_app;' in active_block
    # 反代必须剥离客户端自带的 X-Auth-* 身份头（否则客户端可自封管理员）
    for h in ('X-Auth-User', 'X-Auth-Role', 'X-Auth-Dept', 'X-Auth-Token'):
        assert f'proxy_set_header {h} "";' in active, h

    # 仓库 deploy/ 不允许出现真实证书/私钥/htpasswd
    assert 'BEGIN PRIVATE KEY' not in raw and 'BEGIN CERTIFICATE' not in raw
    for path in DEPLOY_DIR.iterdir():
        if path.is_file():
            assert not path.name.endswith(('.key', '.pem', '.crt', '.p12')), path.name
            assert not path.name.startswith('.htpasswd'), path.name


def test_nginx_routes_static_cache_and_fallback():
    raw = NGINX_CONF.read_text(encoding='utf-8')
    active = _active_lines(raw)
    assert 'location = / {' in active
    assert 'location = /index.html {' in active
    static_block = _active_lines(_nginx_block(raw, 'location ~* \\.(?:css|js|png|jpg|jpeg|gif|ico|svg|webp|woff|woff2|ttf)$'))
    assert 'expires 7d;' in static_block
    assert 'proxy_pass http://chatbi_app;' in static_block
    fallback_block = _active_lines(_nginx_block(raw, 'location /'))
    assert 'proxy_pass http://chatbi_app;' in fallback_block
    # 所有代理目标统一指向 chatbi_app upstream
    targets = set(re.findall(r'proxy_pass\s+([^;]+);', active))
    assert targets == {'http://chatbi_app'}


# ---------------------------------------------------------------------------
# docker-compose.prod.yml
# ---------------------------------------------------------------------------
def test_compose_project_services_and_profiles():
    compose = COMPOSE_PROD.read_text(encoding='utf-8')
    assert re.search(r'^name:\s*chatbi-prod\s*$', compose, re.M)

    expected_images = {
        'mysql': 'mysql:8.4',
        'qdrant': 'qdrant/qdrant:latest',
        'vllm-qwen3-8b': 'vllm/vllm-openai:latest',
        'vllm-qwen3-4b': 'vllm/vllm-openai:latest',
        'xinference': 'xprobe/xinference:latest',
        'nginx': 'nginx:1.27-alpine',
        'redis': 'redis:7-alpine',
    }
    for svc, image in expected_images.items():
        block = _compose_block(compose, svc)
        assert f'image: {image}' in block, svc
        assert 'restart: unless-stopped' in block, svc

    app = _compose_block(compose, 'app')
    assert 'build:' in app and 'context: .' in app and 'dockerfile: Dockerfile' in app
    assert 'image: chatbi-app:${CHATBI_IMAGE_TAG:-prod}' in app
    assert 'command: ["python", "server.py"]' in app

    assert 'profiles: ["vllm-4b"]' in _compose_block(compose, 'vllm-qwen3-4b')
    assert 'profiles: ["redis"]' in _compose_block(compose, 'redis')
    # 默认常驻服务不带 profiles
    for svc in ('mysql', 'qdrant', 'vllm-qwen3-8b', 'xinference', 'app', 'nginx'):
        assert 'profiles:' not in _active_lines(_compose_block(compose, svc)), svc


def test_compose_healthchecks_and_logging():
    compose = COMPOSE_PROD.read_text(encoding='utf-8')
    assert 'x-logging: &default-logging' in compose
    logging_anchor = _top_level_block(compose, 'x-logging')
    assert 'driver: json-file' in logging_anchor
    assert 'max-size: "20m"' in logging_anchor
    assert 'max-file: "5"' in logging_anchor

    for svc in ('mysql', 'qdrant', 'vllm-qwen3-8b', 'vllm-qwen3-4b', 'xinference', 'app', 'redis'):
        block = _compose_block(compose, svc)
        active = _active_lines(block)
        assert 'healthcheck:' in active, svc
        assert 'test:' in active, svc
        assert 'interval:' in active and 'timeout:' in active, svc
    for svc in ('mysql', 'qdrant', 'vllm-qwen3-8b', 'vllm-qwen3-4b', 'xinference', 'app', 'nginx', 'redis'):
        block = _compose_block(compose, svc)
        assert 'logging: *default-logging' in block, svc

    app = _compose_block(compose, 'app')
    assert '/api/health' in app


def test_compose_ports_only_loopback_except_nginx():
    compose = COMPOSE_PROD.read_text(encoding='utf-8')
    for svc in ('mysql', 'qdrant', 'vllm-qwen3-8b', 'vllm-qwen3-4b', 'xinference', 'app', 'redis'):
        block = _compose_block(compose, svc)
        ports = _list_items(block, 'ports')
        assert ports, f'{svc} should declare ports'
        for mapping in ports:
            assert mapping.startswith('127.0.0.1:'), f'{svc} port not loopback-only: {mapping}'

    nginx_ports = _list_items(_compose_block(compose, 'nginx'), 'ports')
    assert nginx_ports == ['${NGINX_HTTP_PORT:-80}:80']
    # 443 仅在注释中，需配置真实证书后手动启用
    assert '- "${NGINX_HTTPS_PORT:-443}:443"' in compose
    assert '443:443' not in _active_lines(_compose_block(compose, 'nginx'))


def test_compose_network_boundaries():
    compose = COMPOSE_PROD.read_text(encoding='utf-8')
    networks_top = _top_level_block(compose, 'networks')
    edge = _child_block(networks_top, 'chatbi_edge')
    backend = _child_block(networks_top, 'chatbi_backend')
    assert 'driver: bridge' in edge and 'internal: true' not in edge
    assert 'driver: bridge' in backend and 'internal: true' in backend

    app_nets = set(_list_items(_compose_block(compose, 'app'), 'networks'))
    assert app_nets == {'chatbi_edge', 'chatbi_backend'}
    assert set(_list_items(_compose_block(compose, 'nginx'), 'networks')) == {'chatbi_edge'}
    for svc in ('mysql', 'qdrant', 'vllm-qwen3-8b', 'vllm-qwen3-4b', 'xinference', 'redis'):
        assert set(_list_items(_compose_block(compose, svc), 'networks')) == {'chatbi_backend'}, svc


def test_compose_gpu_volumes_and_bind_mounts():
    compose = COMPOSE_PROD.read_text(encoding='utf-8')
    for svc in ('vllm-qwen3-8b', 'vllm-qwen3-4b'):
        block = _compose_block(compose, svc)
        assert 'deploy:' in block and 'reservations:' in block
        assert 'driver: nvidia' in block
        assert 'capabilities: [gpu]' in block
        assert 'count: 1' in block
        assert '/health' in block  # vllm healthcheck

    vol_top = _top_level_block(compose, 'volumes')
    for vol in ('mysql_data', 'qdrant_data', 'app_data', 'hf_cache', 'xinference_data', 'redis_data'):
        assert re.search(rf'^  {vol}:\s*$', vol_top, re.M), vol

    app = _compose_block(compose, 'app')
    app_vols = _list_items(app, 'volumes')
    assert 'app_data:/app/data' in app_vols
    assert './rag_index:/app/rag_index:ro' in app_vols
    assert './rag_index_qdrant:/app/rag_index_qdrant:ro' in app_vols

    nginx_vols = _list_items(_compose_block(compose, 'nginx'), 'volumes')
    assert nginx_vols == ['./deploy/nginx.conf:/etc/nginx/conf.d/default.conf:ro']
    nginx_block = _compose_block(compose, 'nginx')
    # 证书与 htpasswd 仅以注释模板存在，不默认挂载
    assert '# - ./deploy/certs:/etc/nginx/certs:ro' in nginx_block
    assert '# - ./deploy/.htpasswd_chatbi:/etc/nginx/.htpasswd_chatbi:ro' in nginx_block


def test_compose_env_placeholders_and_variable_consistency():
    compose = COMPOSE_PROD.read_text(encoding='utf-8')
    active_compose = _active_lines(compose)
    assert 'CHANGE_ME' not in active_compose
    assert 'env_file:' in active_compose and '- .env.prod' in active_compose

    # 必填变量用 :? 强制显式设置，避免空密码启动
    for var in ('MYSQL_ROOT_PASSWORD', 'QDRANT_API_KEY', 'VLLM_API_KEY', 'REDIS_PASSWORD'):
        assert re.search(rf'\$\{{{var}:\?[^}}]+\}}', compose), var

    # compose 中引用的变量都应在 .env.prod.example 中有定义
    referenced = set(re.findall(r'\$\{([A-Z][A-Z0-9_]*)', active_compose))
    missing = referenced - _env_example_keys()
    assert not missing, f'vars missing in .env.prod.example: {sorted(missing)}'

    # 模板示例中的敏感项必须是 CHANGE_ME 占位，不能是真实值
    env_text = ENV_PROD_EXAMPLE.read_text(encoding='utf-8')
    env_values = {}
    for line in env_text.splitlines():
        m = re.match(r'^([A-Z][A-Z0-9_]*)=(.*)$', line)
        if m:
            env_values[m.group(1)] = m.group(2).strip()
    for key in ('MYSQL_ROOT_PASSWORD', 'DB_PASSWORD', 'VLLM_API_KEY', 'OPENAI_API_KEY',
                'QDRANT_API_KEY', 'CHATBI_ACCESS_TOKEN', 'CHATBI_AUTH_SECRET', 'REDIS_PASSWORD'):
        assert key in env_values, key
        assert env_values[key].startswith('CHANGE_ME'), key
    assert 'CHANGE_ME' in env_values['CHATBI_ROLE_TOKENS']


def test_nginx_and_compose_wiring():
    compose = COMPOSE_PROD.read_text(encoding='utf-8')
    conf = NGINX_CONF.read_text(encoding='utf-8')
    app = _compose_block(compose, 'app')
    nginx = _compose_block(compose, 'nginx')

    # nginx 挂载 deploy/nginx.conf 且依赖 app 健康
    assert './deploy/nginx.conf:/etc/nginx/conf.d/default.conf:ro' in nginx
    assert 'depends_on:' in nginx and 'app:' in nginx and 'condition: service_healthy' in nginx
    # upstream app:8000 与 compose 服务名/容器端口一致
    assert 'server app:8000;' in conf
    assert 'CHATBI_HOST: 0.0.0.0' in app
    assert 'PORT: "8000"' in app
    # app 内部服务地址与 compose 服务名一致
    for expected in ('DB_HOST: mysql', 'QDRANT_URL: http://qdrant:6333',
                     'VLLM_BASE_URL: http://vllm-qwen3-8b:8000/v1',
                     'VLLM_BASE_URL_4B: http://vllm-qwen3-4b:8000/v1',
                     'EMBED_BASE_URL: http://xinference:9997/v1'):
        assert expected in app, expected
    # 依赖健康启动顺序
    assert 'condition: service_healthy' in app and 'mysql:' in app and 'qdrant:' in app
    # 明确模板未经真实环境验证的声明存在（避免被误当已验证配置）
    assert '未在真实' in compose and '未在真实' in conf
