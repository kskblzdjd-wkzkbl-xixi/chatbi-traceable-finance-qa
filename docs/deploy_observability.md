# CHATBI 可观测性部署资产与校验（Prometheus + Grafana）

> 状态（2026-12-22）：新增 Prometheus/Grafana 部署资产与离线单测；`promtool` 配置/规则校验、叠加 compose 解析、临时 Prometheus 容器启动并真实抓取本机 8000 服务、Grafana 11.3.0 容器实跑（provisioning 数据源/12 面板看板加载、数据源代理读取 6 条规则）均已通过（见第 7 节证据）。**未接入 Alertmanager/企业微信/邮件通知渠道，未部署到真实生产环境，未接入 GPU/模型服务监控**。

## 1. 产物清单

| 路径 | 作用 |
|---|---|
| `deploy/prometheus/prometheus.yml` | Prometheus 抓取配置：`job_name=chatbi-app`，`metrics_path=/metrics`，目标 `app:8000`；`rule_files` 指向容器内 `/etc/prometheus/alerts.yml`；访问口令通过只读文件注入 `X-Access-Token`（注释示例） |
| `deploy/prometheus/alerts.yml` | 6 条告警规则（队列深度、失败率、慢请求近似、target down、应用内活跃告警、任务量突增），PromQL 只使用 `server.py` 真实导出指标与内置 `up` |
| `deploy/grafana/provisioning/datasources/prometheus.yml` | Grafana 数据源 provisioning：`Prometheus`（uid `chatbi-prometheus`，url `http://prometheus:9090`） |
| `deploy/grafana/provisioning/dashboards/dashboards.yml` | Grafana 看板 provisioning：从 `/var/lib/grafana/dashboards` 加载 JSON，禁用 UI 删除/修改 |
| `deploy/grafana/dashboards/chatbi-overview.json` | CHATBI 总览看板（12 个面板，全部使用真实指标，JSON 合法、无密钥） |
| `deploy/observability.compose.yml` | 叠加编排：`prometheus`（`127.0.0.1:${PROMETHEUS_HOST_PORT:-19090}:9090`）+ `grafana`（`127.0.0.1:${GRAFANA_HOST_PORT:-13000}:3000`），复用 `docker-compose.prod.yml` 的 `chatbi_backend` 内网 |
| `tests/test_observability_deploy.py` | 离线单测（不依赖 Docker/网络）：指标名真实性、阈值一致性、看板 JSON、compose 端口/网络/占位密钥 |
| `docs/deploy_observability.md` | 本说明 |
| `eval_reports/deploy_acceptance/drill_observability_20261222/` | 真实验证输出证据（脱敏） |

未修改 `docker-compose.prod.yml`、`deploy/nginx.conf`、`.env*`、`server.py`、`alerting.py`、`settings.py` 或任何既有代码/文档/测试。

## 2. 架构说明

```text
                           Docker Compose 项目 chatbi-prod
┌──────────────────────────────────────────────────────────────────────────────┐
│  chatbi_backend（internal bridge，仅容器间可达）                              │
│                                                                              │
│   app:8000  ──/metrics (Prometheus 文本)──◄── scrape every 15s ── prometheus  │
│   (server.py)                                  :9090                   │      │
│     ▲                                          │  rules: alerts.yml   │      │
│     │ 复用现有编排，不改 app                    │                     ▼      │
│     │                                          └──────────────► grafana:3000   │
│                                                                        │      │
└────────────────────────────────────────────────────────────────────────┼──────┘
                                                                         │ provisioning:
                                               宿主回环 127.0.0.1:13000 ─┘ datasources + dashboards
                                               （仅本机/跳板机访问，不公网暴露）
                        Prometheus 调试/验证口：127.0.0.1:19090 -> 9090
```

- `deploy/observability.compose.yml` 作为 overlay 与 `docker-compose.prod.yml` 叠加：项目名 `chatbi-prod`、网络 `chatbi_backend`（`internal: true`）均沿用基础文件，不新增公网入口。
- `prometheus` 与 app 同在 `chatbi_backend`，因此可直接抓取 `app:8000/metrics`；`grafana` 通过内网 `http://prometheus:9090` 查询。
- Prometheus/Grafana 的宿主端口只绑定 `127.0.0.1`（默认 19090/13000），生产公网入口仍只有 `nginx` 的 80/443；远程访问应走堡垒机/SSH 隧道或额外加固的反向代理。
- Grafana admin 口令从环境变量 `GRAFANA_ADMIN_PASSWORD` 读取；未设置时回退为 `CHANGE_ME_GRAFANA_ADMIN_PASSWORD` 占位值，**生产必须在 `.env.prod` 设置强口令**（不要提交到 Git）。

## 3. 当前真实指标与标签映射

`server.py` 的 `/metrics` 为手写 Prometheus 文本，**当前所有指标均无自定义标签**（`_render_prometheus` 只输出指标名和值）。Prometheus 抓取后会自动附加：

- `job="chatbi-app"`
- `instance="app:8000"`
- 以及 `prometheus.yml` 中静态配置的 `service="chatbi"`、`component="api"`

| 指标名 | 类型 | server.py 来源 | Prometheus 标签 | 含义 | 使用位置 |
|---|---|---|---|---|---|
| `chatbi_jobs_total` | counter | `_counters["jobs_submitted"]` | 自动：`job`/`instance`；静态：`service`/`component` | 提交的任务总数（排队/执行/完成/失败合计） | 提交速率面板、失败率告警、任务量突增告警 |
| `chatbi_jobs_failed_total` | counter | `_counters["jobs_error"]` | 同上 | 失败任务总数（worker 执行异常） | 失败速率/失败率面板、失败率告警 |
| `chatbi_queue_depth` | gauge | `_queue_depth()`（SQLite 取内存队列，MySQL 取 DB queued 数） | 同上 | 当前等待队列深度 | 队列深度面板、`ChatbiQueueDepthHigh` |
| `chatbi_request_duration_seconds_count` | summary 计数 | `_durations["count"]` | 同上 | 完成任务的端到端耗时累计次数 | 平均耗时面板、慢请求告警 |
| `chatbi_request_duration_seconds_sum` | summary 累加 | `_durations["sum"]` | 同上 | 完成任务的端到端耗时累计秒数 | 平均耗时面板、慢请求告警 |
| `chatbi_llm_calls_total` | counter | `_counters["llm_calls"]` | 同上 | 走 LLM 的任务数（近似统计） | LLM 调用速率面板 |
| `chatbi_sql_rejected_total` | counter | `_counters["sql_rejected"]` | 同上 | SQL 校验/反思未通过被拒绝次数 | SQL 拒绝速率面板 |
| `chatbi_uptime_seconds` | gauge | `time.time() - START_TIME` | 同上 | 进程运行时长（秒） | 运行时长面板 |
| `chatbi_alerts_active` | gauge | `len(alerting.check_alerts(...))` | 同上 | 当前命中的应用内告警条数 | 活跃告警面板、`ChatbiInternalAlertsActive` |
| `up` | Prometheus 内置 | Prometheus 抓取结果 | `job="chatbi-app"` 等 | 抓取目标是否健康（1/0） | 目标状态面板、`ChatbiTargetDown` |

**能力边界（不伪造指标）**：

- `/metrics` 的 summary 只有 `_count` / `_sum`，没有 histogram buckets 或 `_max`，因此 PromQL 只能算**平均耗时**，无法计算真实 P95；`alerting.py` 内部跟踪的 `max_request_seconds` 也没有导出到 `/metrics`。
- `/metrics` 未导出 HTTP 状态码计数，无法直接做 5xx 比例告警（现有 Nginx 访问日志/指标也未接入）。
- `review_pending`（多 Agent 待审核积压）等字段只存在于 `/api/metrics` JSON，不在 `/metrics` 文本中；在不修改 `server.py` 的约束下无法用 Prometheus 直接告警。
- `/api/metrics` 还包含 `requests`、`active_jobs`、`max_queue`、`avg_latency_s`、`max_latency_s`、`audit_rows`、`feedback_*`、`review_*`、`alerts` 等 JSON 字段，当前未转为 Prometheus 指标。

## 4. 告警规则

`alerting.py` 的集中阈值：`queue_depth=20`、`request_seconds=60.0`、`failure_rate=0.20`、`min_jobs_for_rate=5`。

| 告警名 | PromQL（摘要） | for | severity | 与 `alerting.py` 的关系 |
|---|---|---:|---|---|
| `ChatbiQueueDepthHigh` | `chatbi_queue_depth > 20` | 2m | warning | 阈值与 `queue_depth=20` 一致（`>20`） |
| `ChatbiTaskFailureRateHigh` | `sum(rate(chatbi_jobs_failed_total[5m])) / clamp_min(sum(rate(chatbi_jobs_total[5m])), 1e-9) > 0.20 and sum(increase(chatbi_jobs_total[5m])) >= 5` | 2m | critical | 阈值 20%、样本下限 5 与 `failure_rate`/`min_jobs_for_rate` 一致；差异：`alerting.py` 用累计计数，这里用 5 分钟窗口避免历史失败长期不清零 |
| `ChatbiSlowRequestAverageHigh` | `sum(rate(chatbi_request_duration_seconds_sum[5m])) / clamp_min(sum(rate(chatbi_request_duration_seconds_count[5m])), 1e-9) > 60` | 2m | warning | 阈值 60s 与 `request_seconds=60.0` 一致；差异：`alerting.py` 用最慢单请求 `max_request_seconds > 60s`，`/metrics` 无 `_max`/buckets，这里用 5 分钟平均耗时近似，无法算 P95 |
| `ChatbiTargetDown` | `up{job="chatbi-app"} == 0` | 1m | critical | 新增：抓取失败或 `/metrics` 返回非 2xx（如口令不匹配 401） |
| `ChatbiInternalAlertsActive` | `chatbi_alerts_active > 0` | 5m | warning | 应用内 `alerting.py` 告警汇总；比应用内即时值增加 5 分钟持续窗口 |
| `ChatbiJobVolumeSpike` | `sum(increase(chatbi_jobs_total[5m])) > 100` | 2m | warning | 新增经验阈值（近 5 分钟新增 100 个任务），需按生产基线调整；`alerting.py` 无对应规则 |

- 每条规则均带 `severity` 与 `rule` 标签，便于后续接 Alertmanager 路由；**当前未部署 Alertmanager，也没有企业微信/飞书/邮件/电话通知渠道**，规则命中只体现在 Prometheus `/api/v1/rules` 与 Grafana 中。
- 未实现项：5xx 比例、真实 P95、多 Agent 待审核积压（`review_pending`）、`/api/health status=degraded`、MySQL/Redis/GPU 显存、DeepSeek 429/超时等告警；需先扩展指标导出或接入黑盒/日志/主机监控。

## 5. Grafana provisioning 与看板

- 数据源：`Prometheus`，uid `chatbi-prometheus`，`http://prometheus:9090`，默认数据源，禁编辑。
- 看板：`CHATBI 可观测总览`（uid `chatbi-overview`），12 个面板：
  - 抓取目标 `up` 状态、当前队列深度、应用内活跃告警数、进程运行时长（stat）
  - 任务提交速率、任务失败速率、任务失败率（阈值 20% 参考线）
  - 平均任务耗时（`request_duration_seconds_sum / _count`，阈值 60s 参考线）
  - 请求耗时 summary 原始速率（`_sum` / `_count`）
  - SQL 拒绝速率、LLM 调用速率、队列深度趋势（阈值 20 参考线）
- 看板 JSON 无任何密钥、口令或 `CHANGE_ME` 占位，全部表达式只引用真实指标与 `up`。

## 6. 使用方式

```bash
# 1) 在 .env.prod 增加（示例；请替换为强口令，不要提交真实值）
# GRAFANA_ADMIN_USER=admin
# GRAFANA_ADMIN_PASSWORD=<强随机口令>
# PROMETHEUS_HOST_PORT=19090
# GRAFANA_HOST_PORT=13000
# PROMETHEUS_IMAGE_TAG=v2.55.1
# GRAFANA_IMAGE_TAG=11.3.0
# PROMETHEUS_RETENTION=15d

# 2) 校验叠加配置（仓库默认没有 .env.prod；若尚未创建，可加 --no-env-resolution 先用临时 env 校验语法）
docker compose --env-file .env.prod -f docker-compose.prod.yml -f deploy/observability.compose.yml config

# 3) 启动可观测性服务（只起 Prometheus + Grafana，不影响已有 app/mysql 等）
docker compose --env-file .env.prod -f docker-compose.prod.yml -f deploy/observability.compose.yml up -d prometheus grafana

# 4) 本机检查（仅回环端口）
curl -s http://127.0.0.1:19090/-/ready
curl -s http://127.0.0.1:19090/api/v1/targets
curl -s http://127.0.0.1:19090/api/v1/rules
# 浏览器访问 http://127.0.0.1:13000（生产建议通过跳板机/SSH 隧道或加固反代访问）
```

**启用访问口令（`CHATBI_ACCESS_TOKEN`）时抓取 `/metrics`**：

1. 将口令写入仓库外的只读文件（如 `.secrets/chatbi_token`，权限 600，`.secrets/` 不入库）；
2. 取消 `deploy/prometheus/prometheus.yml` 中 `http_headers.X-Access-Token.files` 注释（Prometheus 不展开 YAML 环境变量，用文件挂载传递密钥）；
3. 取消 `deploy/observability.compose.yml` 中 `./.secrets/chatbi_token:/etc/prometheus/secrets/chatbi_token:ro` 挂载注释；
4. 当前 `server.py` 的 `_check_token` 只认 `X-Access-Token`（或 `?token=`），不认 `Authorization: Bearer`；`authorization` 仅作为额外代理场景的注释说明保留，默认不启用。

## 7. 真实验证结果（2026-12-22）

所有真实输出（脱敏）保存于 `eval_reports/deploy_acceptance/drill_observability_20261222/`。

### 7.1 镜像拉取

- `docker pull prom/prometheus:v2.55.1`：成功，Digest `sha256:2659f4c2ebb718e7695cb9b25ffa7d6be64db013daba13e05c875451cf51b0d3`。
- `docker pull grafana/grafana:11.3.0`：首轮 240s 超时；Supervisor 后续重试成功（`Image is up to date`，Digest `sha256:a0f881232a6fb71a0554a47d0fe2203b6888fe77f4cefb7ea62bed7eb54e13c3`），并完成 Grafana 容器实跑与 provisioning/数据源代理验证（见 7.5 节）。

### 7.2 promtool 校验（真实容器执行）

命令：

```text
docker run --rm --entrypoint /bin/promtool -v <repo>\deploy\prometheus:/etc/prometheus:ro \
  prom/prometheus:v2.55.1 check config /etc/prometheus/prometheus.yml
```

输出（退出码 0，见 `promtool_check_config.txt`）：

```text
Checking /etc/prometheus/prometheus.yml
  SUCCESS: 1 rule files found
 SUCCESS: /etc/prometheus/prometheus.yml is valid prometheus config file syntax

Checking /etc/prometheus/alerts.yml
  SUCCESS: 6 rules found
```

命令：

```text
docker run --rm --entrypoint /bin/promtool -v <repo>\deploy\prometheus:/etc/prometheus:ro \
  prom/prometheus:v2.55.1 check rules /etc/prometheus/alerts.yml
```

输出（退出码 0，见 `promtool_check_rules.txt`）：

```text
Checking /etc/prometheus/alerts.yml
  SUCCESS: 6 rules found
```

### 7.3 叠加 compose 解析

仓库按安全约定不含 `.env.prod`（已被 `.gitignore` 忽略），直接执行 `docker compose config` 会报 `.env.prod not found`。使用 `%TEMP%` 下的临时占位 env 文件并加 `--no-env-resolution`（跳过读取不存在的 service env_file，仍完成合并与变量插值）验证：

```text
docker compose --env-file %TEMP%\chatbi_obs_compose_env.txt \
  -f docker-compose.prod.yml -f deploy/observability.compose.yml config --no-env-resolution
```

- 退出码 0（输出见 `compose_config.txt`，临时 env 文件用后删除、未提交）。
- 合并结果确认：`name: chatbi-prod`；`prometheus` 端口 `127.0.0.1:19090->9090`、配置与告警文件只读挂载；`grafana` 端口 `127.0.0.1:13000->3000`、provisioning/dashboards 只读挂载、`GF_SECURITY_ADMIN_PASSWORD` 来自环境变量占位；两者均只加入 `chatbi_backend` 网络。

### 7.4 临时 Prometheus 容器启动与真实抓取

为在本机验证配置与抓取链路，同时**不触碰 8000 端口旧服务（PID 54808，未停止/重启/修改）**，使用临时容器：

```text
docker run -d --name chatbi-obs-prom-verify --add-host app:host-gateway \
  -p 127.0.0.1:19090:9090 -v <repo>\deploy\prometheus:/etc/prometheus:ro \
  prom/prometheus:v2.55.1
```

结果（详见 `ready.txt`、`targets.json`、`rules.json`、`query_*.json`、`prometheus_runtime_verify.txt`）：

- `/-/ready`：HTTP 200，`Prometheus Server is Ready.`
- `/api/v1/targets`：`job="chatbi-app"`、`instance="app:8000"`、`scrapeUrl=http://app:8000/metrics`，`health="up"`，`lastError=""`。
- `/api/v1/rules`：`chatbi-app-alerts` 组 6 条规则全部 `health="ok"`，状态 `inactive`。
- 实时查询真实样本：
  - `up{job="chatbi-app"} = 1`
  - `chatbi_queue_depth = 0`
  - `chatbi_jobs_total = 3`
  - `chatbi_request_duration_seconds_sum = 163.492`
  - `chatbi_alerts_active = 1`（当前旧服务确有 1 条应用内告警命中；与 `/metrics` 输出一致）
- 本机 `http://127.0.0.1:8000/metrics` 直接返回 HTTP 200（当前本地未启用访问口令），样本保存于 `app_metrics_sample.txt`；`app_health_sample.json` 为 `/api/health` 样本。
- 临时容器验证结束已 `docker rm -f chatbi-obs-prom-verify` 清理；未创建持久卷/未修改仓库外业务数据。`--add-host app:host-gateway` 仅用于临时验证让 `app:8000` 指向宿主机现有服务；在 `observability.compose.yml` 中 `app:8000` 由 `chatbi_backend` 内网服务名解析。

### 7.5 Grafana 容器实跑（Supervisor 补充，2026-12-22）

- 临时网络 `chatbi-obs-verify` 上启动 Prometheus（网络别名 `prometheus`）与 Grafana 11.3.0（`127.0.0.1:13001:3000`，临时 admin 口令不入库），挂载 `deploy/grafana/provisioning` 与 `deploy/grafana/dashboards` 只读。
- `GET /api/health`：HTTP 200，`database=ok`、`version=11.3.0`。
- `GET /api/datasources`：`Prometheus / chatbi-prometheus / http://prometheus:9090`，与 provisioning 一致。
- `GET /api/search?type=dash-db`：`CHATBI` 文件夹下加载 `chatbi-overview`（CHATBI 可观测总览）；`GET /api/dashboards/uid/chatbi-overview`：12 个面板。
- Grafana 数据源代理 `GET /api/datasources/proxy/uid/chatbi-prometheus/api/v1/rules`：1 个规则组、6 条规则（Grafana → Prometheus 连通）。
- 验证完成已删除两个临时容器与临时网络；证据 `grafana_runtime_verify.txt`。

### 7.6 离线单测

```text
python -m pytest tests/test_observability_deploy.py -q -p no:warnings
..........                                                               [100%]
```

10 项全部通过，输出见 `pytest_observability_deploy.txt`。覆盖：指标名来自 `server.py` 真实导出集合、阈值与 `alerting.py` 一致、Grafana provisioning/dashboard JSON 合法且包含关键指标、compose 端口仅绑 `127.0.0.1`、网络与基础 compose 对齐、admin 密码仅为环境变量占位且无真实密钥。

## 8. 未做项 / 阻塞

1. **未接告警通知渠道**：未部署 Alertmanager，未接企业微信/飞书/邮件/电话；告警目前仅存于 Prometheus 规则与 Grafana。
2. **未部署到真实生产环境**：验证使用临时容器与本机现有 8000 服务；`docker-compose.prod.yml` 中 MySQL/Qdrant/vLLM/Xinference/nginx 未在本轮启动验证。
3. **Grafana 仅临时容器验证**：11.3.0 容器实跑、provisioning 加载、数据源代理读取规则已通过（7.5 节），但未与生产 `docker-compose.prod.yml` 整栈一起启动、未使用生产持久卷/强口令、未验证看板在真实多 Agent 负载下的展示效果。
4. **指标缺口（需改 `server.py` 才能补齐）**：真实 P95（summary 无 buckets）、5xx 比例、多 Agent 待审核积压 `review_pending`、HTTP 请求状态码、`/api/metrics` 中 JSON-only 字段均未导出到 `/metrics`。
5. **未接 GPU/模型服务监控**：vLLM/Xinference/Qdrant/DeepSeek 依赖探活、GPU 显存/利用率、Nginx 5xx/429/503、MySQL/磁盘监控均未纳入。
6. **未做多实例指标聚合**：当前为单进程计数器；多副本/多 worker 后需在 Prometheus 侧聚合或实现共享指标。
7. **未做告警触发演练**：未人为制造慢请求/队列积压来验证规则从 pending 到 firing 及通知链路（无通知渠道）。
8. **未做日志集中采集/Loki/链路追踪**。
