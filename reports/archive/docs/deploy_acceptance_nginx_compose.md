# Nginx 与 Compose 模板真实校验验收报告（Agent-J）

- 验收日期：2026-12-22（Asia/Shanghai）
- 验收对象：`deploy/nginx.conf`（真实 nginx 容器 `nginx -t` + 高位端口启动 + 真实 HTTP/HTTPS 请求）、`docker-compose.prod.yml`（`docker compose config` 真实解析）、`tests/test_deploy_templates.py`（离线静态测试）
- 证据目录：`eval_reports/deploy_acceptance/drill_nginx_compose_20261222/`
- 边界遵守：未修改 `docker-compose.prod.yml`、`.env.prod.example`、部署手册、部署检查表、已有代码/测试；**未修改 `deploy/nginx.conf`**；未 `git commit/push`；未触碰 `.env`、8000 旧进程（PID 54808）、MySQL 业务表；临时证书/htpasswd/变体配置只放在系统临时目录并已删除，evidence 仅保留脱敏输出。

## 1. 结论表

| 检查项 | 结果 | 关键真实结果 |
|---|---|---|
| `deploy/nginx.conf` 语法 `nginx -t` | 通过（需 upstream 解析） | 无 `app` DNS 时 `exit 1`（`host not found in upstream "app:8000"`，与 compose 内行为一致）；`--add-host app:127.0.0.1` 后 `exit 0`、`syntax is ok / test is successful` |
| `/api/health` 反向代理与请求头透传 | 通过 | HTTP 200；上游收到 `X-Request-Id`、`Host`、`X-Forwarded-For`、`X-Real-IP`、`X-Forwarded-Proto`、`X-Access-Token` |
| `/metrics`、`/api/metrics` 仅内网可访问 | 通过 | 宿主机端口映射/172.23.x 来源 → 403；10.250.77.x（`10.0.0.0/8`）→ 200；容器内 127.0.0.1 → 200；403 响应带安全头 |
| 安全响应头 | 通过 | 200/401/403/503 与静态资源均含 `X-Content-Type-Options`、`X-Frame-Options`、`Referrer-Policy`、`Permissions-Policy`、`CSP`；`Server: nginx`（无版本号） |
| 限流（`limit_req`/`limit_conn`） | 通过（实测触发） | `/api/chat` 40 并发：11×200 + 29×503；`/api/review` 25 并发：11×200 + 14×503；默认拒绝码 503 |
| `/review.html`、`/api/review*` 访问控制 | **默认配置未启用网关鉴权（风险）** | 默认配置从非内网来源实测 200；按模板注释启用 `auth_basic` + `allow 10.0.0.0/8` + `deny all` 的临时变体实测：172.x → 403、10.x 无凭据/错密码 → 401、正确凭据 → 200 |
| 静态缓存 / 请求体上限 / TLS 占位 | 通过 | `/app.css` 200 且 `Cache-Control: max-age=604800`；>256k 请求体 → 413；自签证书 TLS 变体 TLSv1.3 200 且 `X-Forwarded-Proto: https` |
| `docker compose config` 解析 | 通过（临时占位 env + 临时项目目录副本） | Compose v5.1.1；默认 6 服务、`--profile vllm-4b --profile redis` 8 服务；退出码 0 |
| 离线静态测试 | 通过 | `python -m pytest tests/test_deploy_templates.py -q -p no:warnings` → 13 passed，退出码 0 |
| 模板文件改动 | 无 | 实测未发现 `deploy/nginx.conf` 语法/指令缺陷；发现的问题见第 5 节（超出本次允许修改范围或属模板设计） |

## 2. 测试环境与真实命令

- 主机：Windows PowerShell 5，Docker Engine 29.3.1，Docker Compose v5.1.1（`docker compose version` 实测）。
- 镜像：`docker pull nginx:1.27-alpine` 成功；容器内 `nginx -v` → `nginx/1.27.5`；digest `sha256:65645c7bb6a0661892a8b03b89d0743208a18dd2f3f17a54ef4b76fb8e2f2a10`。
- 临时拓扑（均为一次性容器/网络，测试后已清理）：
  - `chatbi-nginx-acc-pub`：普通 bridge（实测网段 `172.23.0.0/16`），模拟公网/边缘侧；内含 stub upstream 容器（别名 `app`，监听 8000，返回固定 JSON 并回显请求头）与待测 nginx（`127.0.0.1:18080->80`）。
  - `chatbi-nginx-acc-prom`：`--subnet 10.250.77.0/24`，模拟 `10.0.0.0/8` 内网 Prometheus 来源；nginx 同时接入该网络（实测 `10.250.77.2`）。
  - 变体容器：`chatbi-nginx-acc-auth`（`127.0.0.1:18081->80`，临时 htpasswd 占位账号）、`chatbi-nginx-acc-tls`（`127.0.0.1:18443->443`，自签证书，CN=chatbi.example.com，2 天）。
- 所有请求带 `Host: chatbi.example.com`（模板 `server_name` 占位）。

真实命令（节选）：

```powershell
# 1) nginx -t：不带 DNS vs 提供 upstream 解析
docker run --rm -v "<repo>\deploy\nginx.conf:/etc/nginx/conf.d/default.conf:ro" nginx:1.27-alpine nginx -t
docker run --rm --add-host app:127.0.0.1 -v "<repo>\deploy\nginx.conf:/etc/nginx/conf.d/default.conf:ro" nginx:1.27-alpine nginx -t

# 2) 临时网络/容器
docker network create chatbi-nginx-acc-pub
docker network create --subnet 10.250.77.0/24 chatbi-nginx-acc-prom
docker run -d --name chatbi-nginx-acc-app --network chatbi-nginx-acc-pub --network-alias app `
  -v "<tmp>\upstream.conf:/etc/nginx/conf.d/default.conf:ro" nginx:1.27-alpine
docker run -d --name chatbi-nginx-acc-nginx --network chatbi-nginx-acc-pub -p 127.0.0.1:18080:80 `
  -v "<repo>\deploy\nginx.conf:/etc/nginx/conf.d/default.conf:ro" nginx:1.27-alpine
docker network connect chatbi-nginx-acc-prom chatbi-nginx-acc-nginx

# 3) 真实 HTTP 探针（Python http.client，输出到 evidence/http_checks.json）
python "<tmp>\run_checks.py" "<evidence>\http_checks.json"

# 4) 变体 A（按模板注释启用 Basic Auth+内网白名单）/ 变体 B（按模板注释启用 TLS 自签证书）
python "<tmp>\make_variants.py"
& 'C:\Program Files\Git\usr\bin\openssl.exe' passwd -apr1 ...   # 仅生成一次性测试 htpasswd 到临时目录
& 'C:\Program Files\Git\usr\bin\openssl.exe' req -x509 -nodes -newkey rsa:2048 -days 2 -subj "/CN=chatbi.example.com" ...
python "<tmp>\run_variant_checks.py" "<evidence>\variant_checks.json"

# 5) compose config（临时占位 env + 临时项目目录副本，不改仓库）
docker compose --env-file "<tmp>\.env.prod" -f docker-compose.prod.yml config          # 在仓库根执行（预期报错，见 4.1）
docker compose --env-file .env.prod -f docker-compose.prod.yml config --format json    # 在临时副本目录执行
docker compose --profile vllm-4b --profile redis --env-file .env.prod -f docker-compose.prod.yml config --format json
docker compose --env-file .env.prod -f docker-compose.prod.yml config --services

# 6) 离线静态测试
python -m pytest tests/test_deploy_templates.py -q -p no:warnings
```

## 3. Nginx 真实结果

### 3.1 `nginx -t`

| 场景 | 退出码 | 结果 |
|---|---|---|
| 原仓库 `deploy/nginx.conf`，无 `app` 解析 | 1 | `[emerg] host not found in upstream "app:8000" in /etc/nginx/conf.d/default.conf:14`。nginx 在启动/测试时解析 upstream 主机名；compose 内 `app` 服务由 Docker DNS 解析，属预期前置条件，非配置缺陷 |
| 原仓库配置 + `--add-host app:127.0.0.1` | 0 | `syntax is ok` / `test is successful` |
| 变体 A：取消注释 `/api/review`、`/review.html` 的 `auth_basic`/`auth_basic_user_file`/`allow`/`deny` + 临时 htpasswd | 0 | `test is successful` |
| 变体 B：`listen 443 ssl;` + 自签证书（`/etc/nginx/certs/chatbi.fullchain.pem`/`chatbi.key`） | 0 | `test is successful` |

证据：`nginx_t_checks.json`。

### 3.2 `/api/health` 反代与请求头透传

请求：`GET /api/health`，`Host: chatbi.example.com`，`X-Request-Id: accept-req-20261222-001`，伪造 `X-Forwarded-For: 203.0.113.9`、`X-Real-IP: 203.0.113.9`、`X-Forwarded-Proto: https`，`X-Access-Token: dummy-token-for-header-pass-through`。

- 响应：**HTTP 200**，`Server: nginx`（`server_tokens off` 已生效，无版本号）。
- 上游 stub 回显真实收到的头（`http_checks.json` → `health_proxy.upstream_body`）：
  - `request_id = "accept-req-20261222-001"`（`X-Request-Id` 原样透传）
  - `host = "chatbi.example.com"`（`proxy_set_header Host $host`）
  - `x_real_ip = "172.23.0.1"`（客户端伪造的 `203.0.113.9` 被 `$remote_addr` 覆盖）
  - `x_forwarded_for = "203.0.113.9, 172.23.0.1"`（`$proxy_add_x_forwarded_for` 追加真实来源，符合预期）
  - `x_forwarded_proto = "http"`（`$scheme` 覆盖客户端伪造的 `https`，符合预期）
- 小请求 `POST /api/chat` → 200，`X-Request-Id: chat-single-1` 透传；300KB 请求体（超 `client_max_body_size 256k`）→ **413**。
- 根路径 `/`、`/index.html` → 200，均由 `chatbi_app` 代理。

### 3.3 `/metrics` 与 `/api/metrics` 内网 allow-deny

| 请求来源 | 目标 | HTTP 状态 | 说明 |
|---|---|---|---|
| 宿主机映射端口 `127.0.0.1:18080`（nginx 看到来源 `172.23.0.1`） | `/metrics` | **403** | 不在 allow 列表 |
| 同上 | `/api/metrics` | **403** | 同上 |
| `chatbi-nginx-acc-pub` 容器（`172.23.0.x`） | `/metrics` | **403** | 公网/边缘侧来源被拒 |
| 同上 | `/api/metrics` | **403** | 同上 |
| `chatbi-nginx-acc-prom` 容器（`10.250.77.x`，命中 `allow 10.0.0.0/8`） | `/metrics` | **200** | 返回 stub 指标文本 |
| 同上 | `/api/metrics` | **200** | 返回 stub JSON |
| nginx 容器内 `127.0.0.1`（`wget http://127.0.0.1/metrics`） | `/metrics` | **200** | 命中 `allow 127.0.0.1` |

- 403 响应（`always` 生效）包含全部安全头；`access_log off` 实测：403 仅在容器 error log 出现 `access forbidden by rule`，无 access log 行；200 放行请求也未写入 access log；`/api/health` 同样不写 access log；`/api/review` 有 access log。
- 证据：`http_checks.json`、`variant_checks.json`、`nginx_container_logs.txt`、`nginx_runtime_topology.txt`。

### 3.4 安全响应头与基础限制

- 200（`/api/health`、`/`、`/review.html`、静态资源）、401（Basic Auth）、403（metrics/deny）、503（限流）响应均实测带：
  - `X-Content-Type-Options: nosniff`
  - `X-Frame-Options: DENY`
  - `Referrer-Policy: no-referrer`
  - `Permissions-Policy: geolocation=(), microphone=(), camera=()`
  - `Content-Security-Policy: default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'`
- 静态资源 `/app.css`：200，`Cache-Control: max-age=604800`、`Expires` 7 天后，且有安全头。
- 证据：`http_checks.json`（各响应完整头）。

### 3.5 限流实测

- `/api/chat`（`zone=chatbi_chat rate=5r/s burst=10 nodelay`）：先等待 3s 恢复，再 40 并发 → 状态分布 `{"200": 11, "503": 29}`；抽样 503 响应带安全头。
- `/api/review`（`zone=chatbi_review rate=2r/s burst=10 nodelay`）：等待 6s 后 25 并发 → `{"200": 11, "503": 14}`。
- 结论：限流真实生效；nginx 默认 `limit_req_status` 为 **503**（模板未自定义 429）。`limit_conn chatbi_conn 50` 仅静态检查存在，未构造 50+ 慢连接并发验证。

### 3.6 人工确认入口保护（默认配置 vs 变体）

- **默认配置实测**（`http_checks.json` → `review_default_config`）：从 `172.23.0.1`（非内网）请求 `/review.html` → **200**、`/api/review` → **200**、`/api/review/stats` → **200**。原因：模板中 `auth_basic`/`htpasswd`/`allow`/`deny` 均按设计保持注释，等待运维注入；应用层仍应依赖 `CHATBI_ACCESS_TOKEN` + RBAC。**这是模板默认上线前必须补齐的运维步骤，不是配置语法问题。**
- **变体 A（按模板注释启用 `auth_basic "CHATBI Human Review"` + `auth_basic_user_file /etc/nginx/.htpasswd_chatbi` + `allow 10.0.0.0/8; deny all;`）实测**：

| 场景 | `/review.html` | `/api/review` |
|---|---|---|
| 172.x（pub 容器） | 403 | 403 |
| 10.250.77.x 无凭据 | 401，`WWW-Authenticate: Basic realm="CHATBI Human Review"` | 401 |
| 10.250.77.x 错误口令 | 401 | 401 |
| 10.250.77.x 正确测试凭据 | 200 | 200 |
| pub 容器 `/api/health`（未受保护路径） | 200（不受影响） | — |

- 测试 htpasswd 为一次性占位账号（用户 `reviewer`，`$apr1$` 哈希），仅存在于系统临时目录，已随清理删除，未入库、未写入 evidence。
- 说明：第一次生成测试 htpasswd 时因 PowerShell 管道附带 CRLF 导致哈希与口令不一致，正确口令也返回 401；改为 LF 输入重生成后恢复 200，验证流程本身正确。

### 3.7 TLS 占位变体（自签证书，仅验证模板可用性）

- 变体 B 在临时副本中把 `listen 80;` 改为 `listen 443 ssl;` 并按注释取消证书指令，使用一次性自签证书启动 `127.0.0.1:18443->443`。
- 实测：`GET /api/health` → **200**，TLS 版本 **TLSv1.3**，加密套件 `TLS_AES_256_GCM_SHA384`；上游回显 `x_forwarded_proto = "https"`、`request_id = "tls-req-001"`；安全头齐全；HTTPS 下从宿主机访问 `/metrics` 仍 403；从 pub 容器经 `curl -sk https://.../api/health` 也返回 200。
- 观察：TLS 变体响应头无 `Strict-Transport-Security`（模板未配置 HSTS），启用 443 前建议补充。
- 证据：`variant_checks.json` → `tls_variant`。

## 4. Compose 模板校验结果

### 4.1 真实 `docker compose config`

| 场景 | 退出码 | 结果 |
|---|---|---|
| 仓库根执行 `docker compose --env-file <TEMP>\.env.prod -f docker-compose.prod.yml config`（仓库无 `.env.prod`） | 1 | `env file C:\Users\26647\Desktop\CHATBI-github\.env.prod not found`。因为各服务 `env_file: .env.prod` 相对项目目录解析；与文档前置步骤 `cp .env.prod.example .env.prod` 一致，非 compose 语法错误 |
| 临时项目目录副本（含占位 `.env.prod`），默认 profiles | 0 | 通过；服务：`app, mysql, nginx, qdrant, vllm-qwen3-8b, xinference` |
| 临时项目目录副本，`--profile vllm-4b --profile redis` | 0 | 通过；服务追加 `vllm-qwen3-4b, redis`（共 8 个） |
| `config --services`（默认 / 全 profiles） | 0 | 同上服务列表，顺序可能不同 |
| Docker Compose 版本 | — | `Docker Compose version v5.1.1` |

> 校验为保证不修改仓库，将 `docker-compose.prod.yml` 与 `deploy/nginx.conf` 原样复制到系统临时目录，使用 `.env.prod.example` 派生的一次性占位 env（所有 `CHANGE_ME_*` 替换为 `TestOnly*` 测试值，随后全部脱敏），在临时目录执行；仓库内未创建 `.env.prod`。compose 文件内容与仓库逐字节一致。

### 4.2 解析后的关键约定（摘要，完整见 `compose_config_summary.json`）

- 项目名：`chatbi-prod`。
- 服务与镜像：`mysql:8.4`、`qdrant/qdrant:latest`、`vllm/vllm-openai:latest`（8B/4B）、`xprobe/xinference:latest`、`app`（build `.`/`Dockerfile`，image `chatbi-app:prod-20261222`）、`nginx:1.27-alpine`、`redis:7-alpine`（profile `redis`）；`vllm-qwen3-4b` 仅 profile `vllm-4b`。
- 端口：除 nginx 外全部 `127.0.0.1:<host>:<container>` 回环绑定（`3306/6333/6334/8001/8002/9997/8000/6379`）；nginx 仅发布 `${NGINX_HTTP_PORT:-80}:80`（默认值 80，面向公网设计），`443` 映射保持注释。
- 健康检查：`mysql`（mysqladmin ping）、`qdrant`（bash /dev/tcp 探活）、`vllm-qwen3-8b`/`vllm-qwen3-4b`（python3 urllib `/health`）、`xinference`（python urllib `/v1/models`）、`app`（python urllib `/api/health`）、`redis`（redis-cli ping）；**`nginx` 无 healthcheck**。
- 日志：`x-logging: &default-logging`（`json-file`，`max-size: "20m"`，`max-file: "5"`），8 个服务全部 `logging: *default-logging`。
- 网络：`chatbi_edge`（bridge）、`chatbi_backend`（bridge，`internal: true`）；`app` 同时接入两者；`nginx` 仅 `chatbi_edge`；`mysql/qdrant/vllm-*/xinference/redis` 仅 `chatbi_backend`。
- GPU：`vllm-qwen3-8b`、`vllm-qwen3-4b` 均含 `deploy.resources.reservations.devices`（`driver: nvidia`、`count: 1`、`capabilities: [gpu]`）；xinference 的 GPU 配置为注释可选。
- 卷与挂载：命名卷 `mysql_data`、`qdrant_data`、`app_data`、`hf_cache`、`xinference_data`、`redis_data`；`app` 只读 bind mount `./rag_index`、`./rag_index_qdrant`；`nginx` 只读挂载 `./deploy/nginx.conf:/etc/nginx/conf.d/default.conf:ro`；证书与 htpasswd 挂载保持注释。
- 变量插值：`.env.prod.example` 的 `CHATBI_STATE_BACKEND=sqlite          # ...` 等行内注释被 compose 正确剥离（解析结果 `sqlite`/`1`/`120`/`0` 等）；compose 中所有 `${VAR...}` 变量均能在 `.env.prod.example` 找到定义；`MYSQL_ROOT_PASSWORD`、`QDRANT_API_KEY`、`VLLM_API_KEY`、`REDIS_PASSWORD` 使用 `${VAR:?}` 必填校验。
- 启动顺序：`nginx` `depends_on app: condition: service_healthy`；`app` 依赖 `mysql`/`qdrant` 健康。

## 5. 发现的问题与建议（及本次修复情况）

1. **【高】`.env.prod` 实际未被 `.gitignore` 忽略（文档声明不成立）**
   - 实测：`git check-ignore -v .env .env.prod .env.prod.example` 仅输出 `.gitignore:2:.env	.env`；`.env.prod` 与 `.env.prod.example` 均未命中。`.env.prod.example` 第 3 行“`.env.prod` 已被 `.gitignore`（`.env` 规则）忽略”是不成立的：gitignore 的 `.env` 只匹配精确文件名 `.env`。
   - 风险：按文档创建 `.env.prod` 后执行 `git add .` 会把真实密码/密钥加入暂存区。
   - 最小修复建议：在 `.gitignore` 增加 `.env.prod`（或 `.env.*` 配合 `!.env.example`、`!.env.prod.example`）。
   - 本次状态：`.gitignore` 不在允许修改范围，**未修改**，仅留证 `gitignore_env_check.json`。
2. **【中】人工确认入口默认无网关侧鉴权**
   - 实测默认 `deploy/nginx.conf` 下 `/review.html`、`/api/review*` 从非内网来源返回 200，仅剩应用层 token/RBAC 一道防线；模板注释明确写了启用方式，但若运维直接 `up` 会裸奔。
   - 已验证按注释启用 Basic Auth + `allow 10.0.0.0/8` + `deny all` 后行为正确（403/401/200）。
   - 本次状态：**未修改 `nginx.conf`**（缺少生产 htpasswd 文件，且注释本身是模板设计），强烈建议上线前完成注入并在验收时复测。
3. **【中】`env_file: .env.prod` 把全部密钥注入多个服务容器**
   - `compose config` 实测：`mysql`、`qdrant`、`vllm-qwen3-8b`、`vllm-qwen3-4b`、`xinference`、`app`、`redis` 各自环境含 **71~74** 个变量，并包含 `MYSQL_ROOT_PASSWORD`、`DB_PASSWORD`、`OPENAI_API_KEY`、`QDRANT_API_KEY`、`VLLM_API_KEY`、`REDIS_PASSWORD`、`CHATBI_ACCESS_TOKEN`、`CHATBI_AUTH_SECRET`、`CHATBI_ROLE_TOKENS` 等敏感键（`nginx` 无 `env_file`，0 个变量）。例如 MySQL/Xinference 容器也能读到 DeepSeek Key 与访问令牌。
   - 最小修复建议：按服务拆分 env 文件（如 `.env.prod.app` / `.env.prod.mysql` / `.env.prod.llm`）或改用每服务显式 `environment:` 白名单。
   - 本次状态：`docker-compose.prod.yml` 禁止修改，**未修改**，留证 `compose_env_scope_check.json`。
4. **【低】`nginx` 服务缺少 healthcheck**：建议增加轻量探活（如 `wget -qO- http://127.0.0.1/api/health`），不影响当前 config 解析。
5. **【低】TLS/限流细节**：TLS 变体无 HSTS 头；限流拒绝码为默认 503 而非 429（如需 429 可加 `limit_req_status 429;`），均非缺陷，供上线前决策。
6. **预期行为（非问题）**：裸 `nginx -t` 无 `app` DNS 会失败；仓库根直接 `compose config` 在未创建 `.env.prod` 时会报 env file not found。均已在文档/注释说明前置条件。
7. **模板文件修复**：`nginx -t` 与真实请求均未发现 `deploy/nginx.conf` 的语法或行为缺陷，故**未改一行**；`docker-compose.prod.yml` 未改。

## 6. 离线静态测试

- 新增：`tests/test_deploy_templates.py`（纯 Python 读取文件断言，不依赖 docker、PyYAML）。
- 命令与结果：`python -m pytest tests/test_deploy_templates.py -q -p no:warnings` → `13 passed`，退出码 0。
- 覆盖：
  - nginx：upstream `app:8000`/keepalive、全部代理头与超时、`limit_req_zone`/`limit_conn` 及 6 个 location 的限流、`/metrics` 与 `/api/metrics` allow 顺序与 `deny all`、安全头（含 CSP 关键指令与 `always`）、`server_tokens off`、`client_max_body_size`、review 保护模板注释且默认不启用、TLS 占位注释且只有 `listen 80`、静态缓存 `expires 7d`、兜底路由、无证书/私钥/htpasswd 入库。
  - compose：项目名、8 个服务与镜像、profile `vllm-4b`/`redis`、7 个 healthcheck、`x-logging` 锚点与全服务 logging、除 nginx 外仅 `127.0.0.1` 回环端口、nginx 80 端口与 443 注释、内部网络 `internal: true` 与成员边界、vLLM GPU reservations、6 个命名卷、`rag_index*` 只读 bind mount、nginx 配置只读挂载且证书/htpasswd 仅注释、`CHANGE_ME` 不出现于有效配置、`:?` 必填变量、compose 引用变量与 `.env.prod.example` 一致性、示例敏感项均为 `CHANGE_ME`、upstream 与 compose 服务名/端口接线、模板“未验证”声明存在。

## 7. 诚实未做项 / 阻塞

- 没有真实域名、DNS、公网入口或生产 CA 证书；`chatbi.example.com` 仅通过 `Host` 请求头模拟，TLS 仅用 2 天期自签证书验证模板指令可用，**未验证证书链、OCSP、自动续期（ACME）、80→443 跳转**（模板跳转仍为注释）。
- Basic Auth 使用一次性测试账号，**没有真实用户目录/SSO**；未验证 `CHATBI_AUTH_ENABLED=1` 等应用层身份绑定与网关 Basic Auth 联动。
- **未执行 `docker compose up` 整栈**：未启动 MySQL（真实业务表/数据未触碰）、Qdrant、Redis、vLLM、Xinference 容器；未拉取 vLLM/Xinference/MySQL 大镜像，未在 GPU 上验证模型服务与 compose 健康检查探针（如 qdrant 镜像是否有 bash、vLLM 镜像是否有 python3，模板注释已标未验证）。
- 未对运行中的 CHATBI 应用做端到端联调：8000 端口旧进程 PID 54808 全程未停止/未重启/未修改、未发送业务请求；nginx 上游为返回固定 JSON 的 stub 容器，仅验证网关层行为。
- 限流为小规模突发测试（25/40 并发单来源），不代表生产压测；`limit_conn 50` 未做慢连接占满验证。
- compose 校验基于临时目录副本，bind mount 路径展示为临时目录绝对路径；未验证真实宿主机路径存在性（`rag_index`、`rag_index_qdrant` 在仓库中存在）。
- 未修改 `.gitignore`、`docker-compose.prod.yml`、`.env.prod.example`、部署手册/检查表、业务代码；未 `git commit/push`。

## 8. 清理

- 已删除临时容器：`chatbi-nginx-acc-nginx`、`chatbi-nginx-acc-app`、`chatbi-nginx-acc-auth`、`chatbi-nginx-acc-tls`；临时网络：`chatbi-nginx-acc-pub`、`chatbi-nginx-acc-prom`；系统临时目录 `%TEMP%\chatbi_nginx_accept`（含一次性自签证书、私钥、测试 htpasswd、变体配置、upstream 配置、脚本）已删除。
- 验证：`docker ps -a --filter name=chatbi-nginx-acc` 为空；端口 18080/18081/18443 无监听；端口 8000 仍由 PID 54808 监听（未受影响）；其他人容器未触碰。
- 保留镜像缓存 `nginx:1.27-alpine`（供复用，不含任何密钥/证书）。
- 证据：`cleanup.txt`。

## 9. 证据清单（`eval_reports/deploy_acceptance/drill_nginx_compose_20261222/`）

| 文件 | 内容 |
|---|---|
| `nginx_t_checks.json` | 4 个场景真实 `nginx -t` 输出与退出码、nginx 版本/digest、Docker 版本 |
| `http_checks.json` | 默认配置下真实 HTTP 请求：反代头透传、/metrics 403、review 200、静态缓存、413、限流状态分布与 503 响应头、跨容器来源 403/200、loopback 200 |
| `variant_checks.json` | 变体 A（Basic Auth+白名单 403/401/200）与变体 B（TLSv1.3 200、X-Forwarded-Proto=https、无 HSTS）真实结果 |
| `nginx_runtime_topology.txt` | 临时容器/网络/IP 拓扑快照 |
| `nginx_container_logs.txt` | nginx 容器日志：`/metrics` 403 仅 error log（`access_log off` 生效）、review 有 access log、`/api/health` 无 access log |
| `compose_commands.json` | compose 5 个场景的命令、退出码、真实 stderr/服务列表、版本 |
| `compose_repo_root_without_env_prod.json` | 仓库根直接 `config` 的真实报错（缺 `.env.prod`） |
| `compose_config_summary.json` | 脱敏后的 compose 解析摘要（服务/端口/healthcheck/logging/网络/卷/GPU/环境变量键名） |
| `compose_config_default_redacted.json` | 默认 profiles 的 `compose config --format json` 脱敏全文 |
| `compose_config_all_profiles_redacted.json` | 含 `vllm-4b`/`redis` profiles 的脱敏全文 |
| `compose_env_scope_check.json` | 各服务环境变量数量与敏感键存在性（仅键名，无值） |
| `gitignore_env_check.json` | `git check-ignore` 实测：仅 `.env` 被忽略、`.env.prod` 未被忽略 |
| `cleanup.txt` | 清理记录与清理后检查（临时资源已删、8000 进程未受影响） |
