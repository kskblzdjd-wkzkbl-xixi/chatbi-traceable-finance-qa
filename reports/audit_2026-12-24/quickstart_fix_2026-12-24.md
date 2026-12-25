# CHATBI README 冷启动验证与 Quickstart 修正报告（2026-12-24）

> **验证角色**：首次接触本项目的外部工程师  
> **验证方式**：在完全干净的独立目录（`t5_clean/repo`）+ 全新 `python -m venv` 虚拟环境中，仅依据 `README.md` 与 `.env.example`（复制为 `.env` 并填入占位密码 `DB_PASSWORD=placeholder_pass`，**未读取任何外部 `.env`**）从零按步骤执行。  
> **目标**：记录每条命令的实际输出、卡住点、README/`.env.example` 缺失与过期之处，并给出一份 **10 分钟内可跑通** 的修正版 Quickstart。

---

## 一、测试环境基线

| 检查项 | 实测状态 |
|---|---|
| 操作系统 / Shell | Windows / PowerShell (`pwsh`) |
| Python | Python 3.13.3（全新 `venv`，`pip 25.0.1`，另安装了 `uv`） |
| MySQL (`127.0.0.1:3306`) | 端口开放，但使用 `.env.example` 占位密码 `placeholder_pass` 鉴权拒绝（1045） |
| Ollama (`127.0.0.1:11434`) | 未运行 / 命令不在 `PATH`（`WinError 10061`） |
| Docker / Java | 均已安装（`docker.exe` / `java.exe`） |

---

## 二、按 README 逐步执行实测记录

### 步骤 1：安装依赖（`README.md:196-201`）

#### 1a. 按 README 原命令执行
```powershell
pip install -r requirements.txt
pip install -r requirements-dev.txt
```
- **实际输出**（退出码 `1`，耗时 `10.8s` + `20.4s`）：
```text
Looking in indexes: https://pypi.tuna.tsinghua.edu.cn/simple
ERROR: Could not find a version that satisfies the requirement langchain==1.4.0 (from versions: none)
ERROR: No matching distribution found for langchain==1.4.0
```
- **卡住原因**：
  1. `requirements.txt` 全部强锁定了较新的精确版本（如 `langchain==1.4.0`、`fastapi==0.141.1`、`sqlglot==30.41.0`）。
  2. 当用户本机 pip 全局配置了国内镜像源（如清华大学镜像源）且索引元数据滞后或兼容性解析失败时，直接报错 `from versions: none`。
  3. README 未提示先创建虚拟环境（`python -m venv .venv`），新手直接 `pip install` 容易污染系统 Python。

#### 1b. 切官方 PyPI 源（或 `uv pip install`）后重试
```powershell
uv pip install --python venv\Scripts\python.exe --default-index https://pypi.org/simple -r requirements-dev.txt
```
- **实际输出**（退出码 `0`，耗时 **`37.9s`**）：
```text
Resolved 85 packages in 12.02s
Prepared 85 packages in 21.86s
Installed 85 packages in 2.26s
=== uv pip install exit=0 elapsed=37.9s ===
```

---

### 步骤 2：灌数据（`README.md:203-216`）

```powershell
python load_data.py
```
- **实际输出**（退出码 `1`）：
```text
File "load_data.py", line 15, in init_db_and_tables
  conn = pymysql.connect(host=DB['host'],port=DB['port'],user=DB['user'],password=DB['password'],charset='utf8mb4')
pymysql.err.OperationalError: (1045, "Access denied for user 'root'@'localhost' (using password: YES)")
```
- **卡住原因**：
  1. README 在步骤 2 之前**从未提示执行 `cp .env.example .env` 并修改 `DB_PASSWORD`**（复制 `.env.example` 的命令直到第 7 节 Docker 章节 `README.md:292` 才出现）。
  2. 未说明如果没有现成 MySQL 账号密码，如何用仓库自带的 `docker compose up -d mysql` 快速拉起一个零配置的 MySQL 容器。

---

### 步骤 3：构建向量索引（`README.md:218-225`）

```powershell
python build_index.py
python build_index.py --backend qdrant
```
- **实际输出**（均退出码 `1`）：
```text
Embedding 后端: provider=ollama model=bge-m3 backend=faiss
ConnectionError: Failed to connect to Ollama. Please check that Ollama is downloaded, running and accessible. https://ollama.com/download

Embedding 后端: provider=ollama model=bge-m3 backend=qdrant
ConnectionError: Failed to connect to Ollama. Please check that Ollama is downloaded, running and accessible. https://ollama.com/download
```
- **卡住原因**：
  1. 两条命令均依赖本地 Ollama 运行且已拉取 `bge-m3`。
  2. **但实际上仓库已入库完整的 FAISS 索引 `rag_index/`**（经步骤 5a `preflight.py` 验证为 `[PASS] count=118，语料指纹一致 5e5c7948d5595485`），且默认 `CHATBI_VECTOR_BACKEND=auto` 在无 Qdrant 索引时会自动回退到 FAISS。外部工程师首次冷启动**完全无需**先运行 `build_index.py`，README 将其作为必选第 3 步会误导新手在此卡死。

---

### 步骤 4：Spark SQL 离线分析（可选，`README.md:227-232`）

```powershell
python spark_analytics.py
```
- **实际输出**（退出码 `1`）：
```text
File "spark_analytics.py", line 110, in _ensure_tables
  conn = pymysql.connect(**DB)
pymysql.err.OperationalError: (1045, "Access denied for user 'root'@'localhost' (using password: YES)")
```
- **额外发现**：`requirements.txt` 与 `requirements-dev.txt` **均未包含 `pyspark`**。即便 MySQL 连通，外部工程师按步骤 1 装完依赖后直接跑 `spark_analytics.py` 也会在导入 `pyspark` 时失败，README 未列出 `pip install pyspark==3.5.*` 与 MySQL JDBC 驱动获取方式。

---

### 步骤 5：自检与启动服务（`README.md:234-240`）

#### 5a. 上线前自检
```powershell
python preflight.py
```
- **实际输出**（退出码 `1`）：
```text
=== CHATBI 上线前自检（LLM qwen3:8b（ollama） / Embedding bge-m3（ollama））===
[FAIL] MySQL 连接: (1045, "Access denied for user 'root'@'localhost' (using password: YES)")
[FAIL] Ollama 服务: http://127.0.0.1:11434 不可用: <urlopen error [WinError 10061] 由于目标计算机积极拒绝，无法连接。>
[FAIL] Ollama 服务: http://127.0.0.1:11434 不可用: <urlopen error [WinError 10061] 由于目标计算机积极拒绝，无法连接。>
[PASS] FAISS 索引: count=118，语料指纹一致 5e5c7948d5595485，领域={'财务制度': 33, '项目云手册': 85}
[WARN] CHATBI 服务: 未启动（部署前执行: python server.py；HOST=127.0.0.1 PORT=8000）
--- 结果: PASS=1 WARN=1 FAIL=3 ---
```
- **观察**：`Ollama 服务` 失败行打印了两次（LLM 检查与 Embedding 检查共用同名标签）；`FAISS 索引` 开箱即用直接 `[PASS]`。

#### 5b. 启动 `server.py` 并探测接口
```powershell
$env:PORT = "18099"
python server.py
```
- **实际输出**：
  - 服务在 **~4 秒内**启动完成并监听端口：`Uvicorn running on http://127.0.0.1:18099`。
  - `GET /api/health`（超时设 10s）：返回 **`HTTP 200`**，耗时约 4.5s：
    ```json
    {"status":"degraded","version":"2.0.0","uptime_s":4.6,"checks":{"mysql":"down","ollama":"down"},"queue_len":0,"state_backend":"sqlite"}
    ```
  - `GET /api/metrics`：返回 **`HTTP 200`**（完整指标 JSON）。
  - `POST /api/chat`（`{"question":"经营性支出超过50万元需要谁审批？","session_id":"t5_cold"}`）→ `GET /api/job/{job_id}`：**无需 MySQL、无需 Ollama 直接跑通**，2 秒内返回 `status: "done"`、确定性审批链与可追溯四件套：
    ```json
    {"status":"done","result":{"answer":"审批链：分管领导 → 总经理 → 董事长\n依据：经营性支出 500000 元 > 50万元，须在分管领导、总经理之后加签董事长。...","source":"审批规则引擎","intent":"rule","provenance":{"metric":"经营性支出审批阈值","source_table":"approval_rules（规则引擎）","data_as_of":"2026-08-31"}}}
    ```
- **关键卡住点（`start-chatbi.ps1` 探活超时 + 默认口令）**：
  1. `start-chatbi.ps1:29` 探活使用 `Invoke-WebRequest ... -TimeoutSec 3`。当 MySQL/Ollama 任一不可达时，`/api/health` 同步串行等待探测超时（总耗时 ~4.5s > 3s），导致 `start-chatbi.ps1` 每次探活都超时，**循环等待 90 秒后误判 `[FAIL] not up within 90s`**，而实际上后台进程已经正常监听端口。
  2. `start-chatbi.ps1:24` 在未设置 `CHATBI_ACCESS_TOKEN` 且未传 `-Open` 时会自动注入默认口令 `chatbi-demo-2026`；但 `README.md:12` 写的是直接运行 `.\start-chatbi.ps1` → 打开 `http://127.0.0.1:8000`（不带 `?token=chatbi-demo-2026` 或 `-Open` 会触发 API 401）。

---

### 步骤 6：离线测试与确定性评估（`README.md:273-290`）

```powershell
python -m pytest -q
python eval_approval.py
```
- **`python -m pytest -q`**：退出码 `0`（耗时 `68s`，全绿通过，仅需外部 MySQL/Ollama 的少量用例自动 skip）。
- **`python eval_approval.py`**：退出码 `0`，**`审批规则引擎评估: 14/14 = 100.0%`**。
- **`python eval_safety.py`**：退出码 `0`，**`安全层评估: 13/13 = 100.0%`**。
- **`python check_docs.py`**：退出码 `0`，**`文档数字自检：全部一致`**。

---

## 三、README.md 与 `.env.example` 缺失 / 过期 / 矛盾清单

| 编号 | 位置 | 问题描述 | 严重程度 |
|---|---|---|---|
| 1 | `README.md:196-201` | 未提示创建虚拟环境；强锁版本的 `requirements.txt` 在国内镜像源可能报错 `from versions: none`，未给出 `--index-url https://pypi.org/simple` 或 `uv pip install` 兜底方案 | 高 |
| 2 | `README.md:203-216` | 步骤 2 `python load_data.py` 前遗漏 `cp .env.example .env` 及填写 `DB_PASSWORD` 的说明（复制命令迟至第 7 节 `README.md:292` 才出现） | 高 |
| 3 | `README.md:218-225` | 将 `build_index.py` 列为必选第 3 步，但仓库自带可用 `rag_index/`（FAISS）；新手无 Ollama 时直接在此阻塞 | 中 |
| 4 | `README.md:12, 237` + `start-chatbi.ps1:24, 29` | 1）`start-chatbi.ps1` 未加 `-Open` 时会自动启用 `chatbi-demo-2026` 口令，与 README L12 直接打开 `http://127.0.0.1:8000` 不一致；2）`-TimeoutSec 3` 在依赖未就绪时小于 `/api/health` 响应时间，导致误报启动失败 | 高 |
| 5 | `README.md:227-232` | 未说明 `pyspark` 不在 `requirements.txt` 中，直接执行 `spark_analytics.py` 会缺依赖 | 中 |
| 6 | `.env.example:22-33` vs `.env.example:56-59` | **重复且矛盾的配置段**：两处都叫 `# ---- 多 Agent 协同`，前段写 `CHATBI_MULTI_AGENT=1` 与 `MULTI_AGENT_EXECUTORS`，后段写 `CHATBI_MULTI_AGENT=0` 与 `MULTI_AGENT_REVIEWERS`（旧变量名） | 中 |
| 7 | `README.md:195` | `git clone <repo-url> chatbi` 为占位符，未直接写仓库真实 URL | 低 |

---

## 四、修正后的 Quickstart（目标：10 分钟内跑通）

下面按「**3 分钟最小可运行（零外部依赖）**」与「**10 分钟完整闭环（MySQL + Ollama）**」两阶段给出可直接复制执行的步骤。

### 阶段 A：3 分钟最小可运行验证（无需 MySQL / Ollama）

适合首次拉取代码、快速验证服务启动、审批规则问答、UI 与全套单测。

```powershell
# 1. 克隆仓库并进入目录
git clone https://github.com/kskblzdjd-wkzkbl-xixi/chatbi-traceable-finance-qa.git chatbi
cd chatbi

# 2. 创建并激活虚拟环境（Python 3.11+，推荐 3.13）
python -m venv .venv
.\.venv\Scripts\Activate.ps1          # Linux/macOS: source .venv/bin/activate

# 3. 安装依赖（若国内镜像源找不到锁定版本，直接指定官方 PyPI 源或使用 uv）
pip install -i https://pypi.org/simple -r requirements-dev.txt
# 或使用 uv（约 35–40 秒）：
# uv pip install --default-index https://pypi.org/simple -r requirements-dev.txt

# 4. 复制配置模板（本地零依赖验证可直接保留占位值，无需修改）
Copy-Item .env.example .env           # Linux/macOS: cp .env.example .env

# 5. 运行离线单测与确定性审批评估（约 1 分钟）
python -m pytest -q
python eval_approval.py

# 6. 直接启动服务（不走 start-chatbi.ps1 的 3s 探活超时，免口令）
python server.py
```

打开浏览器访问 `http://127.0.0.1:8000`（以及人工确认台 `http://127.0.0.1:8000/review.html`），试着提问：
- `经营性支出超过50万元需要谁审批？` → 立即走确定性审批规则引擎，返回审批链 + 可追溯四件套。

---

### 阶段 B：10 分钟完整闭环（开启 NL2SQL + 混合检索 RAG + 合同审查 Agent）

#### 1. 准备 MySQL 8+（二选一）

- **方式 1（本机已有 MySQL）**：编辑 `.env`，填入本机 `DB_HOST` / `DB_PORT` / `DB_USER` / `DB_PASSWORD`。
- **方式 2（Docker 一键拉起，推荐新手）**：
  ```powershell
  docker compose up -d mysql
  ```
  并将 `.env` 中的 `DB_PASSWORD` 设为 `docker-compose.yml` 中对应的密码。

#### 2. 灌入合成业务台账数据（约 5 秒）

```powershell
python load_data.py
```

#### 3. 准备 Ollama 模型（本地推理 + 向量）

确保 Ollama 已启动（`http://127.0.0.1:11434` 可访问），拉取必需模型：

```powershell
ollama pull qwen3:8b    # 对话 / NL2SQL / RAG 生成
ollama pull bge-m3      # 向量检索（如仅用仓库自带 FAISS 索引，查询时仍需 bge-m3 编码问句）
# 可选（仅开启 CHATBI_MULTI_AGENT=1 时需要）：
# ollama pull qwen3:4b
```

> **提示**：仓库已自带 `rag_index/`（FAISS 118 段索引），默认 `CHATBI_VECTOR_BACKEND=auto` 开箱即用，**无需**先跑 `build_index.py`。仅当你想切本地 Qdrant 索引或修改了语料文件时再执行：
> ```powershell
> python build_index.py --backend qdrant
> ```

#### 4. 自检并启动完整服务

```powershell
python preflight.py            # 确认 MySQL / Ollama / FAISS 全部 PASS
.\start-chatbi.ps1 -Open       # 免口令启动；如需默认演示口令请去掉 -Open 并访问 ?token=chatbi-demo-2026
```

#### 5. （可选）启用 Spark SQL 离线分析

仅在需要离线预计算宽表时执行（需本机 Java 8+ 且额外安装 PySpark）：

```powershell
pip install -i https://pypi.org/simple pyspark==3.5.5
python spark_analytics.py
python eval_spark.py
```
