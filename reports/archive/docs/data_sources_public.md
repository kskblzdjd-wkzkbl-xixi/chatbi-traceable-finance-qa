# 公开财务 / 合同数据源与清洗标注说明

> 定位：这里记录的是**官方公开数据**的采集、校验、清洗与规则预标注流程。
> 数据只落在仓库外目录（默认 `C:\Users\26647\Desktop\chatbi_public_data`），**不进 Git**；
> 不是任何客户/真实企业内部数据，也不冒充中国企业合同台账或人工金标。
> 不改变在线问答/验收口径：公开数据仅用于数据画像、规模验证与离线规则预标注实验。

## 1. 数据源清单（截至 2026-12-21）

| 数据集 | 文件数 | 字节数 | 仓库外相对路径 | 来源 URL | 许可 / 公开来源说明 |
|---|---:|---:|---|---|---|
| SEC Financial Statement Data Sets（FSDS） | 71 | 5,709,555,814 | `raw/sec/financial_statement_data_sets/{yyyy}q{q}.zip`（2009Q1–2026Q3） | `https://www.sec.gov/files/dera/data/financial-statement-data-sets/{yyyy}q{q}.zip` | SEC public data / public filings；再分发前核对 SEC 官网条款 |
| SEC submissions bulk archive | 1 | 1,586,836,656 | `raw/sec/submissions.zip` | `https://www.sec.gov/Archives/edgar/daily-index/bulkdata/submissions.zip` | SEC public data / public filings |
| SEC companyfacts bulk archive | 1 | 1,432,481,847 | `raw/sec/companyfacts.zip` | `https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip` | SEC public data / public filings |
| USAspending Contracts Delta 20261216 | 1 | 1,190,233,396 | `raw/usaspending/usaspending_contracts_delta_20261216.zip` | `https://files.usaspending.gov/award_data_archive/FY(All)_All_Contracts_Delta_20261216.zip` | USAspending.gov（美国财政部）公开联邦支出数据；开放政府数据，再分发前核对官网条款 |
| USAspending Assistance Delta 20261215 | 1 | 804,162,804 | `raw/usaspending/usaspending_assistance_delta_20261215.zip` | `https://files.usaspending.gov/award_data_archive/FY(All)_All_Assistance_Delta_20261215.zip` | 同上（联邦援助/拨款交易数据） |

- 合计：**75 个文件，10,723,270,517 字节 ≈ 9.9868 GiB**（目标 10 GiB）。
- 每个文件的 URL、许可、字节数、sha256、采集时间见数据目录 `manifest.jsonl`，汇总见 `manifest.json`。
- 新增三个大文件的 sha256：

| 文件 | 字节数 | sha256 | ZIP 校验 |
|---|---:|---|---|
| `raw/sec/companyfacts.zip` | 1,432,481,847 | `0426204eb0a7bd30df5ce8972755398e71dfcc99d90d79cc3aee4cb0beaa8b51` | `testzip()` 无坏成员，21,063 个 JSON |
| `raw/usaspending/usaspending_contracts_delta_20261216.zip` | 1,190,233,396 | `e13f3cbd078fe09f134b3fbe479339d9446a438ff47aa8081aa7bc9361dc209c` | `testzip()` 无坏成员，4 个 CSV（299 列） |
| `raw/usaspending/usaspending_assistance_delta_20261215.zip` | 804,162,804 | `bfb0df7ed1808ee9b01e2d37fd3e03ac67ad2463b44ad939379e0e25d419141b` | `testzip()` 无坏成员，6 个 CSV（117 列） |

> 说明：`raw/sec/companyfacts.zip.part` 与 `raw/sec/companyfacts_chunks/` 是分段续传遗留的中间文件，
> 不属于登记数据、不计入总大小；`companyfacts.zip` 由校验过的前缀 + 10 个 Range 分片拼装并通过完整性校验。

## 2. 采集脚本与续传

- `scripts/collect_public_finance_data.py`：SEC 公开数据采集（FSDS 季度包、companyfacts、submissions），
  流式 `curl.exe` 下载、ZIP 完整性校验、写入 `manifest.jsonl` 与 `manifest.json`，输出目录在仓库外。
- USAspending 归档（Contracts / Assistance Delta）与补充来源同样落在仓库外 `raw/usaspending/`；
  归档 URL 固定为 `https://files.usaspending.gov/award_data_archive/FY(All)_All_{Contracts|Assistance}_Delta_{YYYYMMDD}.zip`，
  只有最新可用日期可访问（其余日期通常 403），下载后同样校验 ZIP、记录字节数与 sha256 进 manifest。
- 不使用重复文件、随机生成数据或虚假数据凑数；不足 10 GiB 时只补充官方公开、与既有文件不重复的数据集。

## 3. 清洗 + 规则预标注

脚本：`scripts/clean_label_finance_data.py`（仅依赖标准库）。

支持来源：
- `fsds`：SEC FSDS ZIP（`sub.txt` / `pre.txt` / `num.txt`）；
- `companyfacts`：SEC `companyfacts.zip`（XBRL fact 扁平化）；
- `submissions`：SEC `submissions.zip`（公司主数据 + 最近申报记录）；
- `usaspending`：USAspending Contracts Delta / Assistance Delta 压缩 CSV，按表头自动识别（`assistance_*` 字段）。

常用命令：

```powershell
# 全部来源（auto/all 会自动检测数据目录下已存在的 ZIP）
python scripts/clean_label_finance_data.py --sources all --max-rows-per-file 50000

# USAspending 合同试点
python scripts/clean_label_finance_data.py --sources usaspending --usaspending-filter contracts \
  --max-rows-per-file 200000 \
  --out-dir C:\Users\26647\Desktop\chatbi_public_data\derived\cleaning_usaspending_pilot

# USAspending 援助试点
python scripts/clean_label_finance_data.py --sources usaspending --usaspending-filter assistance \
  --max-rows-per-file 100000 \
  --out-dir C:\Users\26647\Desktop\chatbi_public_data\derived\cleaning_usaspending_assistance_pilot
```

输出（每次运行到指定目录）：`cleaned_*.jsonl.gz`、`quarantine_*.jsonl.gz`、`human_review_queue.jsonl`、
`label_summary.json`、`cleaning_report.md`（另写 `all_summary.json`）。

清洗规则：
- **数值无效 / 金额缺失**：金额为空或无法解析为有限 Decimal；USAspending 中 `federal_action_obligation` 必填，其余金额列非空时校验；
- **日期异常**：`action_date` 缺失、格式非 `YYYY-MM-DD/YYYYMMDD`、早于 1990 或晚于采集日；履约结束日期早于开始日期；履约/期权结束日期允许晚于采集日；
- **单位 / 币种 / 金额字段校验**：USAspending 归档默认 USD（无币种/单位列）；若出现币种列仅接受 USD（否则 `unknown_currency`），单位列仅接受 USD/DOLLARS（否则 `unknown_unit`）；
- **重复行**：按业务键去重（SEC FSDS 用 `adsh/tag/version/ddate/qtrs/uom/segments/coreg`；USAspending 用交易唯一键/授权唯一键/业务号/日期/金额等）；
- **修正/删除记录**：USAspending `correction_delete_ind` 非空 → `correction_or_delete`，隔离待复核（Assistance Delta 中比例不低，属归档本身特征）。

标签口径（全部是规则预标注，**不是人工金标**）：
- 统一写入 `label_status="rule_preselected"`、`human_reviewed=false`、`label_taxonomy_version="v1"`；
- SEC：报表类型 `BS/IS/CF/EQ/CI/SI/UN`、科目角色、`period_type`；submissions 按 form 分 `annual/quarterly/current/registration/ownership/other`；
- USAspending 合同：记录类型 `contract_transaction`、合同类型（`award_type`/`idv_type`）、定价方式、竞争方式、金额方向（正/负冲销/零）与分档；
- USAspending 援助：记录类型 `assistance_transaction`、援助类型（`assistance_type_description`/`assistance_type_code`）、金额依据、受助人依据、金额方向与分档；
- 异常样本和未知标签样本进入 `human_review_queue.jsonl`，由 `review_limit` 限制导出量（默认 500）。

## 4. 试点结果（规则预标注，非人工金标）

| 试点 | 输入 | 原始行 | 清洗后 | 隔离 | 主要质量问题 | 人工复核候选 | 输出目录（仓库外） |
|---|---|---:|---:|---:|---|---:|---|
| USAspending 合同 | Contracts Delta 20261216（1 个 ZIP，4 CSV） | 200,000 | 198,635 | 1,365 | `invalid_date` 235、`invalid_date_order` 1,130 | 500 | `derived/cleaning_usaspending_pilot/` |
| USAspending 援助 | Assistance Delta 20261215（1 个 ZIP，6 CSV） | 100,000 | 84,562 | 15,438 | `correction_or_delete` 15,407、`invalid_date` 92 | 500 | `derived/cleaning_usaspending_assistance_pilot/` |
| SEC FSDS（既有） | 2 个最新季度 ZIP | 100,000 | 98,699 | 1,301 | `invalid_value` 554、`unknown_unit` 747 | 500 | `derived/cleaning_pilot/` |

## 5. 测试

```powershell
python -m pytest tests/test_clean_label_finance_data.py -q
```

覆盖：USAspending 合同/援助压缩 CSV 清洗与规则标签、金额缺失/无效、日期异常/倒挂/未来结束日期允许、
币种校验、重复行、修正/删除记录隔离、`max_rows` 截断、ZIP 过滤、companyfacts/submissions 支持、
`label_status=rule_preselected` 与 `human_reviewed=false` 约束。

## 6. 边界与注意

- 公开数据不进入在线问答链路与上线验收评分；若未来用于评测需单独建公开测试集并完成人工复核。
- 规则预标注不能称为人工金标；`human_review_queue.jsonl` 只是待人工抽检候选。
- 不要把 SEC/USAspending 数据称为客户真实业务数据；不要提交原始数据或大文件到 Git。
