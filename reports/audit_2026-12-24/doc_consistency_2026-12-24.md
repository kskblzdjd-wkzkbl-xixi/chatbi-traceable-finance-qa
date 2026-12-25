# CHATBI 文档一致性事实核对报告

- **核对日期**：2026-12-24
- **目标仓库**：`C:\Users\123\.gemini\antigravity\scratch\chatbi-traceable-finance-qa`
- **核对范围**：`README.md`、`docs/` 核心文档（`78-CHATBI-118条分层评估实测成绩单.md`、`给老师的项目评审材料.md`、`部署架构与运维手册.md`、`云上vLLM运维测试矩阵与实测结果.md`、`阶段复盘-从打补丁到封版.md`、`数据源与数据边界说明.md`、`验证方案.md`、`deploy-readiness-checklist.md`、`deploy_observability.md`、`部署与运维.md`、`业务背景与数据边界.md`、`data_sources_public.md`）、`reports/archive/2026-12-23/`、`eval_reports/`（**严格排除 `eval_reports/deploy_acceptance`**）、`tests/` 及真实源码。
- **审计约束**：未读取 `.env`；未遍历 `eval_reports/deploy_acceptance`；未修改任何现有文件。

---

## 一、核对总览与统计

| 统计项 | 数量 | 占比 |
|---|---:|---:|
| **总核对项数** | **60** | 100.0% |
| 一致 | 37 | 61.7% |
| 不一致 | 9 | 15.0% |
| 失效路径或命令 | 7 | 11.7% |
| 无法核验 | 7 | 11.7% |

> **补充全量自动化扫描结果**（不重复计入上表 60 项人工精选条目）：
> - 相对路径正则扫描（排除 `deploy_acceptance` 与模板占位符）：检查 **133** 处，缺失 **3** 处（`rag_index_qdrant/index_manifest.json`、`rag_index_qdrant/index_meta.json`、`reports/eval_summary.txt`）。
> - Markdown 超链接扫描：检查 **19** 处，失效 **0** 处。
> - Python CLI 命令及 `--flag` 参数存在性扫描：检查 **143** 处，脚本缺失或 flag 不存在 **0** 处。

---

## 二、核心不一致汇总（按严重度分类）

### 高严重度（直接影响对外数据可信度）

1. **`eval_faithfulness` 报告数据严重不符（D15）**
   - `README.md` 与 `docs/给老师的项目评审材料.md` 均声称：`2 条真实 RAG 输出、17 claims：15 supported / 2 uncertain / 0 unsupported，claim 支持率 0.8824，样本忠实率 1/2`。
   - 仓库内实际留存的 `eval_reports/faithfulness/20261223_rag12/faithfulness_report.json` 记录为：**12 条样本、70 claims：50 supported / 15 uncertain / 5 unsupported，claim 支持率 0.7143，样本忠实率 0.3333（4/12）**。两者差距巨大且无对应 2 条样本的 JSON 证据文件。
2. **pytest 测试文件数与用例数在多份文档中严重过时且相互冲突（D11–D14）**
   - 仓库 `tests/` 下实际存在 **70 个 `test_*.py` 文件**（含 `conftest.py` 共 **71 个 `.py` 文件**），AST 静态统计含 **571 个 `test_*` 函数定义**（未计 `@pytest.mark.parametrize` 展开）。
   - `README.md` 与 `docs/给老师的项目评审材料.md` 写 **58 个测试文件 / 498 项（497 passed / 1 skipped）**；
   - `docs/deploy-readiness-checklist.md` 写 **49 文件 / 410 项**；
   - `docs/验证方案.md` 写 **20 个测试文件 / 151 项**。
   - （注：本机默认 `python` 未安装 `pytest`，无法运行 `pytest --collect-only` 获取展开后的精确收集数。）
3. **环境变量前缀在 `README.md` / `settings.py` / `multi_agent.py` 间不一致（D18）**
   - `README.md` L237 写 `# MULTI_AGENT_MAX_ROUNDS=2` 并特别提示“注意 MAX_ROUNDS 无 CHATBI_ 前缀”；
   - `multi_agent.py` L706 实际读取 `os.getenv("MULTI_AGENT_MAX_ROUNDS", "2")`；
   - 但 `settings.py` L124 实际读取 `os.getenv('CHATBI_MULTI_AGENT_MAX_ROUNDS', '2')`。配置一个不会同时生效于两处。

### 中严重度（版本口径混用或引用失效）

4. **RAG 双版本对比成绩不符（D16）**
   - `docs/给老师的项目评审材料.md` 写 `5/12 → 11/12`，但 `reports/archive/2026-12-23/eval_report_rag_compare.txt` 实为 `6/12 → 12/12`（原 7 题 `5/7 → 7/7`，刁钻 5 题 `1/5 → 5/5`）。
5. **Qdrant 知识块数量 118 vs 131 在文档间混用（D10）**
   - `README.md` 称语料共 **118 段**；`docs/部署架构与运维手册.md` 同时出现 **118 chunks**（本地闭环重建）与 **131 chunks**（历史验收 `chatbi_kb_475fc34f`）；`docs/给老师的项目评审材料.md` 称 `118→131`。且当前工作区不存在 `rag_index_qdrant/index_manifest.json` 与 `index_meta.json`。
6. **Spark 离线宽表列数口径冲突（D17）**
   - `docs/给老师的项目评审材料.md` L77 写 `8 张 × 33 个指标表`（措辞也有歧义），而 `README.md` 与 `docs/验证方案.md` 写 `8 行 × 34 列`；`eval_spark.py` 仅校验行数（8 和 5），未校验列数。

### 低严重度（外部笔记路径/未生成日志引用）

7. **`docs/验证方案.md` 引用了不存在的 `.log` 通配符文件与未生成的汇总文件（P03–P05）**：`reports/archive/2026-12-23/` 下没有任何 `.log` 文件，且 `reports/eval_summary.txt` 在当前工作区不存在。
8. **`docs/给老师的项目评审材料.md` 与 `docs/阶段复盘-从打补丁到封版.md` 索引表引用了仓库外 Obsidian 笔记路径（P06–P07）**：如 `05-README项目总览.md`、`02-测评向/78-CHATBI-118条分层评估实测成绩单.md` 等，在仓库内均不存在。

---

## 三、完整数字一致性差异表（42 项）

| 编号 | 核对项 | 文档写的 | 实际 | 出处行号 | 是否一致 | 说明 |
|---|---|---|---|---|---|---|
| D01 | `FinanceState` 字段数 | 15 个 | 15 个 | `README.md:L103,L137` | 一致 | AST 解析 `graph.py` `FinanceState` 注解字段确为 15 个 |
| D02 | `server.py` API 端点数 | 13 个 | 13 个 | `部署架构与运维手册.md:L45` | 一致 | 正则提取 `@app.get/post` 装饰器共 13 个 |
| D03 | `server.py` 版本号 `VERSION` | `2.0.0` | `2.0.0` | `部署架构与运维手册.md:L5`、`部署与运维.md:L5` | 一致 | `server.py` 中 `VERSION = '2.0.0'` |
| D04 | `metrics.py` 核心指标数 | 20 个 | 20 个 | `README.md:L131`、`给老师的项目评审材料.md:L28` | 一致 | `import metrics; len(metrics.METRICS) == 20` |
| D05 | `contract_agent.py` 规则数 | 11 条 | 11 条 | `README.md:L31,L141`、`给老师的项目评审材料.md:L43` | 一致 | `rule_check` 内共 11 处 `add(...)` 调用（L121–L182） |
| D06 | 根目录 `eval_*.py` 脚本数 | 17 个 | 17 个 | `README.md:L281,L380`、`给老师的项目评审材料.md:L77` | 一致 | glob 实测根目录共 17 个 `eval_*.py` |
| D07 | `eval_harness.py` 步骤数 | 16 步（pytest + 15） | 16 步（pytest + 15） | `README.md:L257,L381`、`验证方案.md:L315` | 一致 | `eval_harness.py` L12–L27 共 16 个步骤 |
| D08 | `rag_corpus` 语料段数 | 118（22+15+81） | 118（22+15+81） | `README.md:L318`、`部署与运维.md` | 一致 | `CORPUS=118`, `EXT_CORPUS=15`, `PDF_CORPUS=81` |
| D09 | `rag_index/index_meta.json` | 118（财务制度 33 / 项目云手册 85） | 118（33 / 85） | `部署与运维.md`、`部署架构与运维手册.md` | 一致 | `count=118`, `domains={'财务制度':33,'项目云手册':85}` |
| D10 | Qdrant 索引块数 | README 118；评审材料 118→131；运维手册 118/131 并存 | 工作区无 `rag_index_qdrant/index_manifest.json` | `README.md:L318`、`给老师的项目评审材料.md:L77`、`部署架构与运维手册.md:L51,L213` | **不一致** | 文档间口径冲突且当前工作区无索引元数据文件 |
| D11 | `tests/` 测试文件数（README/评审） | 58 个 | **70** 个 `test_*.py`（含 `conftest.py` 71 个 `.py`） | `README.md:L9,L256,L351,L383`、`给老师的项目评审材料.md:L77,L241,L348` | **不一致** | 后续新增测试未同步更新文档 |
| D12 | pytest 用例总数（README/评审） | 498 项（497 passed / 1 skipped） | AST `test_*` 函数定义 **571** 个 | `README.md:L9,L256,L351`、`给老师的项目评审材料.md:L77,L138,L241` | **不一致** | 实际测试定义已远超 498（默认 Python 无 pytest 未运行收集） |
| D13 | pytest 用例/文件数（检查表） | 410 项 / 49 文件 | 70 个 `test_*.py` / AST 571 | `deploy-readiness-checklist.md:L4` | **不一致** | 2026-12-22 历史基线未更新 |
| D14 | pytest 用例/文件数（验证方案） | 151 项 / 20 文件 | 70 个 `test_*.py` / AST 571 | `验证方案.md:L57,L114,L223,L250,L302` | **不一致** | 早期历史基线未更新 |
| D15 | `eval_faithfulness` 实测结果 | 2 条 / 17 claims / 15 supported / 2 uncertain / 0 unsupported / 0.8824 | **12 条 / 70 claims / 50 supported / 15 uncertain / 5 unsupported / 0.7143（样本 4/12=0.3333）** | `README.md:L341`、`给老师的项目评审材料.md:L348` | **不一致** | 与 `eval_reports/faithfulness/20261223_rag12/faithfulness_report.json` 严重不符 |
| D16 | RAG 双版本对比成绩 | `5/12 → 11/12` | **`6/12 → 12/12`** | `给老师的项目评审材料.md:L128` | **不一致** | `eval_report_rag_compare.txt` 实为原 7 题 5/7→7/7、刁钻 5 题 1/5→5/5 |
| D17 | Spark 宽表列数 | 评审材料 `8 张 × 33 个指标表`；README/验证方案 `8 行 × 34 列` | `eval_spark.py` 仅校验 8 行/5 行，未校验列数 | `给老师的项目评审材料.md:L77`、`README.md:L143`、`验证方案.md:L196` | **不一致** | 文档间 33 vs 34 列冲突且“8 张”表述有误 |
| D18 | `MULTI_AGENT_MAX_ROUNDS` 环境变量 | `MULTI_AGENT_MAX_ROUNDS=2`（无 `CHATBI_` 前缀） | `multi_agent.py:L706` 读 `MULTI_AGENT_MAX_ROUNDS`；`settings.py:L124` 读 `CHATBI_MULTI_AGENT_MAX_ROUNDS` | `README.md:L237` | **不一致** | 源码两处环境变量名不一致 |
| D19 | 合成演示数据 9 表行数 | 100/7/78/8/7/16/5/10/2 | 100/7/78/8/7/16/5/10/2 | `README.md:L317`、`验证方案.md:L73` | 一致 | 逐文件统计 `synthetic/*.csv` 行数完全一致 |
| D20 | `schema_v2` 增量表与视图 | 13 表 + 3 视图 | 13 表 + 3 视图 | `README.md:L317`、`部署架构与运维手册.md:L50` | 一致 | `sql/schema_v2_additive.sql` 解析一致 |
| D21 | `schema_check_20261222.json` | 13 表、无修改老表 | `table_count=13`, `legacy_tables_untouched=True` | `eval_reports/schema_v2/schema_check_20261222.json` | 一致 | 另有 `unique_keys=27, foreign_keys=23, checks=47` |
| D22 | 118 条分层评估（开发集 94） | 87/90 = 96.7% | 87/90 = 96.7% | `README.md:L8,L337`、`78-...成绩单.md:L17` | 一致 | 对照 `eval_report_dev.txt` 一致 |
| D23 | 118 条分层评估（留出集 24） | 22/24 = 91.7% | 22/24 = 91.7% | `README.md:L8,L337`、`78-...成绩单.md:L18` | 一致 | 对照 `eval_report_holdout.txt` 一致 |
| D24 | 118 条全量回归第一轮 | 111/114 = 97.4% | 111/114 = 97.4% | `78-...成绩单.md:L36`、`阶段复盘.md:L13` | 一致 | 对照 `eval_report.txt` 一致 |
| D25 | 200 题主评测集开卷（4B 路由后） | 153/155 = 98.7% | 153/155 = 98.7% | `README.md:L338`、`给老师的项目评审材料.md:L122` | 一致 | 对照 `eval_bench_open_4b_after_routing_report.txt` 一致 |
| D26 | 200 题主评测集闭卷（4B） | 44/45 = 97.8% | 44/45 = 97.8% | `README.md:L338`、`给老师的项目评审材料.md:L122` | 一致 | 对照 `eval_bench_closed_4b_report.txt` 一致 |
| D27 | 三模型同题 70 题对照 | 4B 70/70 · DS 70/70 · 8B 67/70 (95.7%) | 4B 70/70 · DS 70/70 · 8B 67/70 (95.7%) | `给老师的项目评审材料.md:L123` | 一致 | 对照 `eval_models_*_report.txt` 一致 |
| D28 | `bench_v2` RAG 评测 | 开卷 22/23→23/23 · v2.1 10/10 · v2.2 30/30 | 开卷 22/23→23/23 · v2.1 10/10 · v2.2 30/30 | `给老师的项目评审材料.md:L124` | 一致 | 对照 `bench_v2_*_4b_report.txt` 一致 |
| D29 | `eval_trace.py` 可追溯评估 | 10/10 = 100% | 10/10 = 100.0% | `README.md:L348`、`78-...成绩单.md:L131` | 一致 | 对照 `eval_trace_report.txt` 一致 |
| D30 | `eval_hallucination.py` 压力集 | 20/20，越界 0/20 | 20/20 = 100.0%，越界 0/20 | `README.md:L349`、`给老师的项目评审材料.md:L126` | 一致 | 对照 `eval_hallucination_report.txt` 一致 |
| D31 | `eval_retrieval.py` 检索指标 | Hit@1 95% / Hit@3 100% / MRR 0.975 / Recall@5 100% | Hit@1=19/20, Hit@3=20/20, Hit@5=20/20, MRR=0.975, Recall@5=100.0% | `README.md:L342` | 一致 | 对照 `eval_retrieval_report.txt` 一致 |
| D32 | `eval_agent.py` 合同审查 | 8/8 | 8/8 | `README.md:L346`、`给老师的项目评审材料.md:L134` | 一致 | 对照 `eval_agent_report.txt` 一致 |
| D33 | RAG 检索诊断覆盖 | 37/37（NO_RETRIEVAL 0） | closed 7/7、open 30/30、NO_RETRIEVAL 0 | `给老师的项目评审材料.md:L124` | 一致 | 对照 `rag_retrieval_diagnostic_report.txt` 一致 |
| D34 | 公开固定评测集 v1（51 题） | qwen3:4b 49/51 = 96.1%（盲评 qwen3:8b） | 49/51 = 96.1%，solver qwen3:4b ≠ reviewer qwen3:8b | `README.md:L340`、`给老师的项目评审材料.md:L137` | 一致 | 对照 `eval_reports/public/independent_answer_eval_v1.md` 一致 |
| D35 | `smoke_ui.py` 前端冒烟项数 | 17 项 | 17 个具名 `check(...)` | `README.md:L350`、`给老师的项目评审材料.md:L127` | 一致 | 逐条提取共 17 项检查 |
| D36 | README 云上 A10 双 vLLM 压测数据 | 20 并发 P50 60.5s / P95 102.6s（单 worker 191.2s / 370.0s）；40 并发 34+6 个 503；浸泡 116/116 | — | `README.md:L10,L352`、`云上vLLM运维测试矩阵与实测结果.md:L17-L18,L32-L33` | 无法核验 | 因审计范围禁止遍历 `eval_reports/deploy_acceptance` 未核验底层证据，仅做文档间交叉比对（文档间一致） |
| D37 | 云上 vLLM 显存 `17684 MiB` / `18820 MiB` | 压测 17684 MiB、浸泡 18820 MiB | — | `云上vLLM运维测试矩阵与实测结果.md:L5,L32,L36` | 无法核验 | 因审计范围禁止遍历 `eval_reports/deploy_acceptance` 未核验底层证据，仅做文档间交叉比对 |
| D38 | 第五轮 MySQL+4 worker+vLLM 并发数据 | 50/50（P50 20.2s/P95 33.4s）、多 Agent 50/50（P50 122.7s） | — | `deploy-readiness-checklist.md:L4,L28-L35` | 无法核验 | 因审计范围禁止遍历 `eval_reports/deploy_acceptance` 未核验底层证据，仅做文档间交叉比对 |
| D39 | Prometheus/Grafana 临时容器实跑证据 | 12 面板看板、6 条规则、指标样本 | — | `deploy_observability.md:L193-L217` | 无法核验 | 因审计范围禁止遍历 `eval_reports/deploy_acceptance` 未核验底层证据，仅做文档间交叉比对 |
| D40 | 公开真实数据规模 | 75 文件 / 9.9868 GiB / 解压 69.35 GiB / 354,067,666 行 | — | `数据源与数据边界说明.md:L87-L108`、`README.md:L316` | 无法核验 | 原始目录 `C:\Users\26647\Desktop\chatbi_public_data` 在仓库外 |
| D41 | 118 条第二轮全量回归 `110/114` 与三轮留出集明细 | 110/114、三轮失败题不同 | — | `78-...成绩单.md:L23,L37` | 无法核验 | `reports/archive/2026-12-23/` 下无第二轮报告与 `eval_*_r*.log` |
| D42 | 本地 Ollama 单 Agent 20 并发延迟 | README 写 P50 85.1s / P95 151.9s；云上矩阵 A 组写 P50 87.35s / P95 163.40s | — | `README.md:L10,L352`、`云上vLLM运维测试矩阵与实测结果.md:L15` | 无法核验 | 因审计范围禁止遍历 `eval_reports/deploy_acceptance` 未核验底层证据，仅做文档间交叉比对（属不同历史轮次） |

---

## 四、命令与文件路径存在性核对表（18 项）

| 编号 | 类型(命令/路径) | 文档写的 | 实际状态 | 出处行号 | 是否一致 |
|---|---|---|---|---|---|
| P01 | 路径 | `rag_index_qdrant/index_manifest.json` | 当前工作区不存在（README 注明不入 Git，需本地构建） | `部署架构与运维手册.md:L345` | 失效路径 |
| P02 | 路径 | `rag_index_qdrant/index_meta.json` | 当前工作区不存在（README 注明不入 Git，需本地构建） | `部署架构与运维手册.md:L346` | 失效路径 |
| P03 | 路径 | `reports/eval_summary.txt` | 当前工作区不存在（尚未运行 `eval_harness.py` 生成） | `验证方案.md:L228` | 失效路径 |
| P04 | 路径 | `reports/archive/2026-12-23/eval_dev_r*.log` | 目录下没有任何 `.log` 文件 | `验证方案.md:L103` | 失效路径 |
| P05 | 路径 | `reports/archive/2026-12-23/eval_holdout_r*.log` | 目录下没有任何 `.log` 文件 | `验证方案.md:L103` | 失效路径 |
| P06 | 路径 | `05-README项目总览.md` / `02-评估成绩单-200题与封盘验收.md` / `06-过程与思考记录/*.md` | 仓库内不存在（外部 Obsidian 笔记路径） | `给老师的项目评审材料.md` 第十节 | 失效路径 |
| P07 | 路径 | `02-测评向/78-CHATBI-118条分层评估实测成绩单.md` / `00-决策日志.md` / `00-给老师的项目评审材料.md` | 仓库内不存在（外部 Obsidian 笔记路径） | `阶段复盘-从打补丁到封版.md` 第十节 | 失效路径 |
| P08 | 路径 | `docs/architecture-map.html` | 存在 | `README.md:L18` | 一致 |
| P09 | 路径 | `docs/78-CHATBI-118条分层评估实测成绩单.md` | 存在 | `README.md:L331` | 一致 |
| P10 | 路径 | `docs/云上vLLM运维测试矩阵与实测结果.md` | 存在 | `README.md:L14` | 一致 |
| P11 | 路径 | `docs/数据源与数据边界说明.md` | 存在 | `README.md:L316` | 一致 |
| P12 | 路径 | `eval_reports/faithfulness/20261223_rag12/faithfulness_report.json` | 存在（但数字与文档不符，见 D15） | 仓库实测 | 一致 |
| P13 | 路径 | `eval_reports/public/independent_answer_eval_v1.md` | 存在 | 仓库实测 | 一致 |
| P14 | 路径 | `synthetic/*.csv` | 存在（共 9 个 CSV，无 `_tb` 后缀） | `README.md:L388` | 一致 |
| P15 | 命令 | `.\start-chatbi.ps1`（含 `-Open` / `-Lan` / `-Status` / `-Port`） | 脚本及全部参数均存在 | `README.md:L211` | 一致 |
| P16 | 命令 | `python eval_set.py --baseline / --dev / --holdout` | 脚本及全部参数均存在 | `README.md:L262-L263`、`验证方案.md:L305-L307` | 一致 |
| P17 | 命令 | `python eval_bench.py --split open / closed` | 脚本及全部参数均存在 | `README.md:L264`、`验证方案.md:L308-L309` | 一致 |
| P18 | 命令 | `python scripts/run_public_answer_eval.py --mode live` | 脚本及全部参数均存在 | `README.md:L276` | 一致 |

---

## 五、修复建议（供后续统一修订参考）

1. **优先修正 `eval_faithfulness` 报告引用**：确认对外应引用的到底是 12 条样本报告（`0.7143`）还是另有一份 2 条冒烟报告，消除与 `faithfulness_report.json` 的明显矛盾。
2. **统一 `tests/` 测试数与文件数**：在装有 `pytest` 的环境中运行 `pytest --collect-only -q` 获取真实展开数量，同步更新 `README.md`、`docs/给老师的项目评审材料.md`、`docs/deploy-readiness-checklist.md` 与 `docs/验证方案.md`（或标注历史日期快照）。
3. **对齐 `MULTI_AGENT_MAX_ROUNDS` 环境变量名**：统一 `settings.py:L124` 与 `multi_agent.py:L706` 及 `README.md:L237` 的变量名。
4. **修正 `给老师的项目评审材料.md` 中 RAG 对比成绩（`5/12→11/12` → `6/12→12/12`）与 Spark 列数描述（`8 张 × 33 个指标表` → `8 行 × 34 列`）**。
5. **清理或标注外部 Obsidian 路径与未落盘 `.log` 引用**，确保仓库内文档自洽。
