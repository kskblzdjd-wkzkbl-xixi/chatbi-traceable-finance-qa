# CHATBI 部署就绪检查表（Deployment Readiness Checklist）

> 用途：把《部署架构与运维手册》的 11 层架构映射为可执行检查项，逐项记录状态、执行命令与证据路径。
> 当前结论（2026-12-22 D1）：**未完成生产就绪验收**。MySQL 状态后端/队列/进程内多 worker 池、身份绑定模块与负载脚本已实现并通过离线单测（尚未真实 MySQL/并发压测验收）；API 多实例共享 LangGraph 检查点仍待迁移；vLLM/Qdrant Server 适配已实现并通过单元测试（尚未真实服务联调）；GPU/Docker 模板与 20/50 并发压测**没有实测证据**。
> 状态说明：`已实现` = 当前代码可用；`代码待改` = 目标能力需新增/迁移代码；`模板待验证` = 本次新增模板未实跑；`运维验收待完成` = 需目标环境执行并留证据。

## 1. 11 层就绪检查表

| # | 架构层 | 当前状态 | 已实现部分 | 待实现/待验证 | 建议执行命令/测试 | 证据路径/产物 |
|---:|---|---|---|---|---|---|
| 1 | Nginx 边缘 | 模板待验证 | `deploy/nginx.conf` 已给 upstream、`/api/`、静态、`/review.html`、`/metrics` 内网 allow/deny、限流、代理头、超时、TLS 占位、安全头、Basic Auth 注释 | 真实域名/TLS 证书；`nginx -t`；Basic Auth htpasswd 与 IP 白名单；限流/超时/CSP 实测；访问日志脱敏 | `docker compose --env-file .env.prod -f docker-compose.prod.yml exec nginx nginx -t`；公网/内网分别 `curl -I https://<domain>/`、`curl -I https://<domain>/metrics`、`curl -I https://<domain>/review.html` | `eval_reports/deploy_acceptance/<run-id>/nginx-t.txt`、响应头截图/日志、TLS 扫描结果 |
| 2 | 无状态 API workers | 部分代码待改（MySQL状态/队列已单测） | 单进程 FastAPI 13 端点、静态托管、`/api/health`、结构化日志 | MySQL 状态/任务租约队列/进程内多 worker 线程已实现并通过离线单测；仍限制：API 多进程/多副本共享 LangGraph 检查点仍是 SqliteSaver、共享指标未实现；迁移前不要直接 `--workers N`/多副本 | 迁移后：起 2 副本 + 压测；故障演练（杀一个 API 副本任务不丢）；检查 `/api/health` 与任务状态 | `eval_reports/deploy_acceptance/<run-id>/api-replicas.md`、压测 JSON、日志 |
| 3 | MySQL 任务队列 + worker 池 | 已实现/离线单测通过，待真实MySQL与压测 | 单 worker 串行、`CHATBI_MAX_QUEUE=30`、同 session 429、满队 503、SQLite `jobs` 持久化与重启标记中断 | MySQL `jobs` 队列表与租约/心跳/重试/死信；独立 worker 容器；并发消费；故障回收；`state_store.py` 迁移 | 迁移后：`pytest`、worker 崩溃/租约超时/重复消费测试；20/50 并发压测；`SHOW CREATE TABLE jobs` 校验 | `eval_reports/deploy_acceptance/<run-id>/queue-worker.md`、压测报告、故障注入记录 |
| 4 | 模型服务层 | 已合入适配未实测 / 运维验收待完成 | Ollama 本地默认链路；OpenAI 兼容适配（`LLM_PROVIDER=openai`）；Xinference Embedding 客户端适配；DeepSeek Planner/Reviewer 代码路径；`CHATBI_MULTI_AGENT=0/1`；工作区适配改动已接 vLLM `LLM_PROVIDER=vllm`/`VLLM_*` 与多 Agent `vllm/*` provider（未实测） | 在真实 GPU/vLLM 服务验证 8B/4B 启动、探活与多 Agent 角色；Xinference bge-m3 服务 launch；DeepSeek 配额/降级/数据出网合规；Ollama 自动回退未实现 | 在目标 GPU：`docker compose ... up -d vllm-qwen3-8b`（4B 加 `--profile vllm-4b`）→ `/health`、`/v1/models`、`curl` completion；Xinference `/v1/models` + embedding 维度；`python preflight.py`；`python scripts/smoke_multi_agent.py`（如可用，需按脚本参数核对） | `eval_reports/deploy_acceptance/<run-id>/models.txt`、各服务 `/v1/models` 输出、模型/镜像版本记录、DeepSeek 调用统计（不含 Key） |
| 5 | Qdrant Server + 索引重建/快照 | 已合入适配未实测 / 运维验收待完成 | 本地持久化 Qdrant 索引 131 chunks（bge-m3 / ollama / dim=1024 / collection `chatbi_kb_475fc34f`）；`scripts/update_kb.py` 备份/增量/探针/回滚；`build_index.py` 全量；FAISS 118 基线回退；工作区适配改动已接 `QDRANT_URL/QDRANT_API_KEY`、Server 模式快照记录与回滚护栏（未实测） | 在真实 Qdrant Server 验证远程检索/写入/全量重建；服务端快照恢复演练；切换 Embedding provider 后全量重建与 manifest 校验 | 本地：`python scripts/update_kb.py --backend qdrant` → `python scripts/update_kb.py --apply --backend qdrant` → `python eval_retrieval.py`；核验 manifest；Server 模式：建 collection/快照/恢复演练并核对点数与维数（注意 Server 模式 `update_kb --rollback` 不允许本地目录覆盖，需用 Qdrant 快照恢复） | `eval_reports/deploy_acceptance/<run-id>/index-rebuild.md`、`rag_index_qdrant/index_manifest.json` 快照、`eval_retrieval_report.txt` 更新记录、Qdrant snapshot 文件清单（仓库外） |
| 6 | MySQL 数据层 | 已实现 / 运维验收待完成 | 在线业务 9 表 + `load_data.py`；公开 ADS 5 表 DDL/导入/校验（951/10000/1689/10000/122 行）；schema v2 13 表+3 视图 DDL/静态校验/切片；SQLite 状态表自动建表 | 目标环境重新执行初始化并留证据；MySQL 状态表（jobs/audit/feedback/query_log/review_queue/review_events）与 checkpointer 迁移（代码待改）；schema v2 在线主表切换待办 | `load_data.py`（仅演示/首装）；`mysql ... < sql/public_ads_tables.sql`；`python scripts/import_public_ads.py --apply`；`python scripts/check_public_ads.py --with-db`；`python scripts/check_schema_additive.py`；`mysql ... < sql/schema_v2_additive.sql`；行数/表数核对 | `eval_reports/deploy_acceptance/<run-id>/mysql-init.md`、`SHOW TABLES`/行数输出、`check_public_ads` JSON/manifest、schema v2 对账 manifest |
| 7 | Redis 可选角色 | 代码待改（可选） | `docker-compose.prod.yml` 提供 `profiles: ["redis"]` 与密码/健康检查模板 | 代码未接 Redis；是否用于限流/会话缓存/队列需另行设计评审；非首版必需 | 启用 profile：`docker compose --env-file .env.prod -f docker-compose.prod.yml --profile redis up -d redis` → `redis-cli -a ... ping`；验证仅 internal 网络可达 | `eval_reports/deploy_acceptance/<run-id>/redis.md`（若启用）；端口扫描确认不暴露公网 |
| 8 | 人工确认认证/RBAC/审计 | 已实现（基础+auth.py 身份绑定单测）/ 运维验收待完成 | `/review.html`、`GET /api/review`、`POST /api/review/{id}/decision`、`_check_token`、RBAC 审核角色 `admin/finance`、`review_queue`/`review_events` 留痕 | 生产强制 `CHATBI_ACCESS_TOKEN`；Nginx Basic Auth/SSO + IP 白名单启用；真实用户身份与 `role/reviewer` 绑定（当前来自请求体，代码待改）；审计迁 MySQL/append-only/集中日志 | 无 token 调 `/api/review` 应 401；auditor 决定应 403；外网访问 `/review.html`/`/api/review*` 应被 Nginx 拒绝；审批/驳回各一条检查 `review_events`；`/metrics` 外网拒绝/内网可达 | `eval_reports/deploy_acceptance/<run-id>/auth-review.md`、401/403 输出、审核事件表导出、Nginx 拒绝日志 |
| 9 | 可观测 | 已实现（端点）/ 运维验收待完成 | JSON stdout 日志；`/api/health`；`/api/metrics`；`/metrics`；`alerting.py` 3 条阈值（队列>20、慢请求>60s、失败率>20% 且样本≥5） | Prometheus/Grafana/日志集中采集/告警通知部署；多实例指标聚合；vLLM/Xinference/Qdrant/DeepSeek 依赖探活与 GPU 监控 | `curl /api/health` 看 `status`/`checks`；带 token `curl /metrics`；Prometheus 抓取目标 UP；触发测试告警（如人工制造慢请求/队列）并验证通知 | `eval_reports/deploy_acceptance/<run-id>/observability.md`、Prometheus targets 截图、Grafana 看板、告警通知截图（不含敏感信息） |
| 10 | 备份/回滚 | 已实现（手工命令）/ 运维验收待完成 | MySQL dump、SQLite backup API、索引目录/`update_kb --rollback`、旧镜像 tag 回滚步骤（见手册第 9/10 节） | 自动定时备份；备份校验与异地/加密；恢复演练；生产模板回滚演练；RPO/RTO 实测 | 按手册第 9.3 节在隔离测试环境做恢复演练；按第 10.2 节做回滚演练；校验 sha256 与恢复后 smoke | `eval_reports/deploy_acceptance/restore-drill-<date>/`、备份文件清单与 sha256（仓库外）、演练报告（耗时/问题/改进） |
| 11 | 安全 | 部分已实现 / 代码待改 / 运维验收待完成 | SQL 只读白名单；PII 脱敏/输出过滤（演示级）；RBAC 开关；共享 token；安全响应头；只绑回环调试端口 | TLS/证书/HSTS；Secret Manager/密钥轮换；最小权限 DB 账号；internal 网络验证；WAF/限流加固；容器非 root/镜像扫描；DeepSeek 出网合规；真实身份认证 | `git check-ignore .env.prod`；检查 `.env.prod` 权限 600；端口扫描仅 80/443 暴露；数据库账号权限 `SHOW GRANTS`；敏感信息扫描（不含真实密钥）；依赖/镜像漏洞扫描 | `eval_reports/deploy_acceptance/<run-id>/security.md`、端口扫描、`SHOW GRANTS`、扫描报告、合规评审记录 |

## 2. 20 / 50 并发验收矩阵检查（必须实测并留证据）

> **当前状态：全部 `运维验收待完成（未实测）`。** 本表不是测试结果；请按《部署架构与运维手册》第 8 节执行 3 轮并归档。
> 默认 `CHATBI_MAX_QUEUE=30` 时，单 worker 基线在 50 并发下会有提交受控 503；不要把“50 个全部成功”当作当前基线的通过标准，除非升级目标架构或明确接受排队/限流。

| 并发 | `CHATBI_MULTI_AGENT` | 目标形态 | 验收重点 | 状态 | 证据路径 |
|---:|---|---|---|---|---|
| 20 | 0 | 基线单进程单 worker，或目标 MySQL 队列 + worker 池 + vLLM 8B | 提交/终态/0 重复/0 数据损坏；端到端 p50/p95/p99；`/api/health` 与告警；资源瓶颈 | 未实测 | `eval_reports/deploy_acceptance/<run-id>/load-20-ma0.json` + 报告 |
| 20 | 1 | 基线 Ollama 8b/4b + DeepSeek，或目标 vLLM 8B/4B + DeepSeek | 主回答不被篡改；`multi_agent` 降级/`requires_human` 正确入队；DeepSeek 错误/配额/成本；审核队列容量 | 未实测 | `eval_reports/deploy_acceptance/<run-id>/load-20-ma1.json` + 报告 |
| 50 | 0 | 目标（需先完成 MySQL 队列/worker/无状态 API + vLLM + Qdrant Server） | 50 并发成功/受控拒绝策略；0 丢失/重复；SLO 与资源；故障注入恢复 | 未实测（且目标架构代码待实现） | `eval_reports/deploy_acceptance/<run-id>/load-50-ma0.json` + 报告 |
| 50 | 1 | 50/0 目标 + vLLM 8B/4B 多副本/更大 GPU + DeepSeek 配额 + 审核台容量 | 多 Agent 成功率/降级率；外部 API 限流保护；审核队列与成本；不拖垮主链路 | 未实测（且目标架构代码待实现） | `eval_reports/deploy_acceptance/<run-id>/load-50-ma1.json` + 报告 |

## 3. 发布前必须确认的“不吹嘘”检查

- [ ] 不把 `docker-compose.prod.yml` / `deploy/nginx.conf` 称作“已验证生产配置”；未实跑前保持“模板待验证”。
- [ ] 不声称已实现 MySQL 状态后端、API 多副本、worker 池、Redis 接入、SSO；不声称已实测验证 vLLM/Qdrant Server 适配。
- [ ] 不声称已通过 20/50 并发或 GPU/Docker 实测；没有证据就写“未实测”。
- [ ] 不把公开 ADS / 合成演示数据描述为企业真实业务数据。
- [ ] `.env.prod`、真实密钥/证书/htpasswd、备份文件均不进 Git；文档与日志不出现真实口令/Key。
- [ ] 未完成对应代码迁移前，不把 app 改为多 worker/多副本；保持 `python server.py` 单进程单 worker。
