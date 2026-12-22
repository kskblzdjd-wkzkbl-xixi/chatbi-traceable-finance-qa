# 可观测性加固：Alertmanager 告警路由 + Loki/Promtail 日志集中（2026-12-22）

## 1. 新增/修改配置

新增：
- `deploy/alertmanager/alertmanager.yml`：2 个 receiver（default/critical）、路由规则、2 条抑制规则（`ChatbiTargetDown` 抑制 warning）。
- `deploy/alertmanager.compose.yml`：Alertmanager 容器 overlay，端口仅 `127.0.0.1:19093`，仅加入 `chatbi_backend` 内网，含 healthcheck/日志轮转。
- `deploy/loki/loki-config.yml`：单机 filesystem、保留 7 天、无鉴权（仅内网 + 回环）。
- `deploy/promtail/promtail-config.yml`：Docker 容器日志采集配置（只读挂载 docker.sock 与容器日志目录）。
- `deploy/logging.compose.yml`：Loki + Promtail overlay，Loki 端口仅 `127.0.0.1:13100`，Promtail 无宿主端口。

修改：
- `deploy/prometheus/prometheus.yml`：仅新增 `alerting.alertmanagers` 指向 `alertmanager:9093`，保留原抓取与 6 条规则配置。

保持 `deploy/observability.compose.yml` 不变（既有单测要求仅含 prometheus/grafana 两个服务）。

## 2. 校验与真实容器验证

- 配置校验：YAML 6 文件解析通过；`amtool check-config` 通过（global/route/2 inhibit rules/2 receivers）；`promtool check config` 与 `check rules` 通过（6 条规则）；叠加 `docker-compose.prod.yml` + 三个 overlay `docker compose config` 退出码 0；`tests/test_observability_deploy.py` 10/10 通过；密钥扫描无真实 webhook/token。
- Alertmanager 临时容器实跑：`/-/ready` 200、healthcheck exit 0；POST 测试告警 200 且 active；warning 路由到 `chatbi-default-webhook`、critical 路由到 `chatbi-critical-webhook`；注入 `ChatbiTargetDown` 后 `ChatbiQueueDepthHigh` 为 suppressed 且 `inhibitedBy` 正确。验证后删除临时容器。
- Loki 临时容器实跑：`--verify-config` 通过、`/ready` 200、push 测试日志 204、query_range 返回该日志；验证后删除临时容器。
- Promtail：官方镜像 `--check-syntax` 输出 `Valid config file!`。
- 清理：无 `chatbi-obs*` 残留容器，19093/13100 无监听。

## 3. 使用方式

```bash
# 告警
docker compose --env-file .env.prod -f docker-compose.prod.yml -f deploy/observability.compose.yml -f deploy/alertmanager.compose.yml up -d prometheus alertmanager grafana
# 日志
docker compose --env-file .env.prod -f docker-compose.prod.yml -f deploy/observability.compose.yml -f deploy/logging.compose.yml up -d loki promtail
```

- 回环端口：Prometheus 19090、Grafana 13000、Alertmanager 19093、Loki 13100。
- 可选变量：`ALERTMANAGER_IMAGE_TAG=v0.27.0`、`ALERTMANAGER_HOST_PORT=19093`、`LOKI_IMAGE_TAG=3.2.1`、`LOKI_HOST_PORT=13100`、`PROMTAIL_IMAGE_TAG=3.2.1`。

## 4. 边界与待完成

- Receiver 默认指向本地占位地址，不会外发通知；Alertmanager 不展开 YAML 环境变量，生产需由配置管理/只读覆盖文件替换为真实 webhook/SMTP 凭据；**未验证企业微信/飞书/邮件真实送达**。
- Promtail 依赖 Linux 宿主 `/var/run/docker.sock` 与 `/var/lib/docker/containers`，当前 Windows Docker Desktop 无法等价映射，只完成静态校验与 compose 解析；**需在 Linux 生产主机开容器实跑确认权限/标签**。只读挂载 docker.sock 仍是高权限边界，可用 docker-socket-proxy 替代。
- 未把 Loki 添加为 Grafana 数据源（保持既有 provisioning/单测不变）；Alertmanager 单节点无 HA；Loki 单机 filesystem 7 天、无对象存储/多副本/鉴权，仅内网回环。
- 证据目录：`eval_reports/deploy_acceptance/observability_hardening_20261222/`（`verification_summary.txt` 及各校验/运行日志）。
