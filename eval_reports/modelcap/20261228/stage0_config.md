# Stage 0 · 环境与配置快照（2026-12-28）

> 状态：**已解除阻塞（用户确认授权公网 DeepSeek API 例外）**；MySQL / Ollama / 本地生成模型 / DeepSeek 审核端点全部连通。

## 1. 代码基线

| 项 | 值 |
|---|---|
| 仓库 | `C:\Users\26647\Desktop\CHATBI-github` |
| branch | `master` |
| HEAD | `1fde60c` |
| 工作区 | 已有 30 个已修改文件（均为执行前既有状态，本次评测未改动）；未 commit |

## 2. 本地服务连通性

| 服务 | 配置 | 结果 |
|---|---|---|
| MySQL | `127.0.0.1:3306` / db `finance_chatbi` | ✅ 连接成功，40 张表 |
| Ollama | `http://127.0.0.1:11434` | ✅ 在线，模型 `qwen3:8b`、`qwen3:4b`、`bge-m3:latest` |
| Python | 3.13.14 | ✅ 可 `import settings`、`graph`（前序已验证） |
| vLLM | `127.0.0.1:8001` | ❌ 未监听（无本地 vLLM） |

## 3. 模型配置（密钥不落盘）

| 项 | 值 | 是否满足 116 计划 |
|---|---|---|
| `LLM_PROVIDER` | `ollama` | ✅ |
| `LLM_MODEL`（Base 生成） | `qwen3:8b` | ✅ |
| `EMBED_PROVIDER` / `EMBED_MODEL` | `ollama` / `bge-m3` | ✅ |
| `CHATBI_MULTI_AGENT` | `1` | ✅ |
| `CHATBI_MULTI_AGENT_MAX_ROUNDS` | `2` | ✅ |
| 默认 Planner / Supervisor | `openai/deepseek-flash`（取 `OPENAI_MODEL` + `OPENAI_BASE_URL`） | — |
| 默认 Executors | `ollama/qwen3:8b, ollama/qwen3:4b` | ✅ |
| `OPENAI_BASE_URL` | `https://api.deepseek.com` | ❌ **公网地址，不是内网** |
| `OPENAI_API_KEY` | 已配置（值不打印） | — |

## 4. 出网门禁检查（`settings.py`）

| 检查 | 结果 |
|---|---|
| `settings.is_local_or_private_url("https://api.deepseek.com")` | `False`（DNS 解析为公网 IPv6 `240e:946:...`） |
| `settings.multi_agent_egress_allowed("openai", "deepseek-flash")`（`MULTI_AGENT_ENABLED=True`） | `False` |
| `server.py` `_multi_agent_review` 若直接调用 | 返回 `verdict=refused`，`blocked_endpoints=["openai/deepseek-flash"]` |
| TCP 到 `api.deepseek.com:443` | 可连通（0.08s），但属于公网 |

## 5. 结论与用户裁决（2026-12-28）

- MySQL ✅、Ollama + `qwen3:8b` / `qwen3:4b` / `bge-m3` ✅；DeepSeek API 实测可用：`/models` 返回 `['deepseek-flash', 'deepseek-v4-pro']`，用户所述“DeepSeek V4.1 flash 1214”对应的 API 模型 id 为 `deepseek-flash`（`deepseek-v4.1-flash-1214` 报 400 invalid model）。
- 阻塞点：`.env` 的 `OPENAI_BASE_URL` 为公网 `https://api.deepseek.com`，被 `settings.is_local_or_private_url` 判 False（内网 DeepSeek 端点不存在）。
- **用户 2026-12-28 明确裁决：“确认用公网 api.deepseek.com”**（模型 `deepseek-flash`）。
  - 例外记录：本次评测脚本直调 `multi_agent.build_llm('openai','deepseek-flash')` 与 `multi_agent.evaluate_result`，**不经过 `server.py` 的 `_multi_agent_review` 门禁，也不修改 `settings.is_local_or_private_url` / 业务代码**；问答文本、SQL、db_rows 会发送到公网 DeepSeek，仅限本次 200 题离线评测。
- 运行配置：Base `ollama/qwen3:8b`；审核 Planner/Supervisor `openai/deepseek-flash`；Executors `ollama/qwen3:8b` + `ollama/qwen3:4b` 并发；`max_rounds=2`；单题 base 超时 150s（超时重试 1 次并记录）；审核超时 300s。
- 证据：`/models` 与最小 chat 探测均 200；密钥只从 `.env` 读取，不打印、不落盘。
