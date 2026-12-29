# 116 · 修复后全量回归总结（2026-12-29）

> 范围：P0 确定性契约修复 + P1 审核链路契约修复后，在 200 题独立留出集上重跑 Base → 审核 → R0/R1 重跑 → 本地自评 → 选择性审核门。
> 注意：`cap-comp-002` 在修复后 300s 超时，不纳入有效样本；有效题数 **199**。
> 标签：`labels_afterfix.json`（沿用 Stage 3 标签；对 21 道答案/判定变化题重新裁定；仍留 1 个确定性缺陷 `cap-comp-003`）。

## 1. Base（qwen3:8b）

| 指标 | 修复前 | 修复后 |
|---|---:|---:|
| 有效题数 | 200 | 199 |
| 严格正确 | 159 | **167（83.9%）** |
| 模型能力错 W_model | 28 | **31** |
| 确定性缺陷 | 13 | **1**（`cap-comp-003`） |
| invalid / env_error | 0 / 0 | 0 / 1（timeout 排除） |

- 修复后 13 个确定性缺陷中 12 个转正确；`cap-comp-003` 仍受 `LIMIT 50` 截断真值 61 行影响。
- 新出现 6 个模型能力回归：`cap-comp-020`、`cap-route-014`、`cap-route-023`、`cap-sql-037`、`cap-sql-061`、`cap-sql-070`。

## 2. 审核官判别力（DeepSeek 审核官 + 本地 executors）

- 审核执行：ok 199 / timeout+error 0；verdict：**pass 161 / flag 38**
- 混淆矩阵：TP 25 / FN 6 / FP 12 / TN 155
- **召回率 Recall = 25/31 = 80.65%**（修复前 13/28 = 46.4%）
- **误报率 FPR = 12/167 = 7.19%**（修复前 36/159 = 22.6%）
- Precision = 25/37 = 67.57%；F1 = 73.53%；Accuracy = 180/199 = 90.45%
- 自动放行覆盖率（pass）= 161/199 = 80.9%

### 漏检 W_model（6 题）
`cap-rag-010`、`cap-rag-033`、`cap-rag-049`、`cap-route-003`、`cap-route-021`、`cap-comp-020`

### 误报（12 题）
`cap-sql-019/023/024/025`（答案数字与 truth 一致，审核抓 SQL 字段口径）、`cap-rag-052/053/054` 与 `cap-route-013`（确定性检查强制 flag，Supervisor 已判 pass）、`cap-comp-005/006`（截断提示满足 rubric）、`cap-rag-019/028`（额外断言/过度推断）。

## 3. R0/R1 重跑

- 触发（audit flag/uncertain）：**38/199 = 19.1%**
- 执行：R0 38 / R1 38；ok 74；timeout 2（`cap-comp-003` 的 R0/R1）

| 指标 | R0（无反馈） | R1（带 review_feedback，主链路） |
|---|---:|---:|
| 采纳数（det 通过 + 再审 pass） | 10 | **15** |
| 修复数（W_model→correct） | 5 | **10** |
| 修复率（触发 W_model 25） | 20.0% | **40.0%** |
| 改坏数（correct→非 correct） | 0 | **0** |
| 改坏率（触发 correct 12） | 0.0% | **0.0%** |
| 选答后最终正确数 | 172 | **177** |
| 最终严格正确率 | 86.4% | **88.94%** |
| 净提升 Δ（相对 Base 167） | +2.5pp | **+5.0pp** |

- R1 采纳修复 10 题：`cap-sql-017/042/059/061/064/066/067/070`、`cap-route-010`、`cap-comp-008`。
- R1 另有 `cap-route-014` 由 wrong→partial（未到 correct，仍被采纳为 partial）。

## 4. 选择性审核门（A/B/C/D）

| 组 | 送审/跳过 | 跳过率 | DeepSeek 调用 | 门漏错率 | 审核召回(送审内) | 审核FPR(送审内) | 最终正确率 | 相对B Δ | P50 / P95 (s) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| A 无审核 | 0/199 | 100.0% | 0 | — | — | — | 83.92% | 基准 | 10.31 / 44.98 |
| B 全量审核 | 199/0 | 0.0% | 199 | — | — | — | 88.94% | 基准 | 33.92 / 176.10 |
| C 规则门 | 143/56 | 28.14% | 143 | 16.13% | 88.46% | 10.34% | 87.94% | -1.0pp | 29.59 / 176.10 |
| D 联合门 | 152/47 | 23.62% | 152 | 16.13% | 88.46% | 9.60% | 87.94% | -1.0pp | 33.07 / 178.31 |

- C/D 漏掉的 5 个 W_model：`cap-sql-042`、`cap-sql-070`、`cap-rag-033`、`cap-route-003`、`cap-comp-020`。
- 门槛：门漏错率 ≤ 5%、最终准确率相对 B 下降 ≤ 1pp。C/D 漏错率 **16.13% > 5%** → **仍未达标**；`MULTI_AGENT_RERUN` 不启用。

## 5. 本地自评校准（holdout）

| 置信桶 | 题数 | 严格正确 | 正确率 |
|---|---:|---:|---:|
| high | 161 | 143 | 88.8% |
| medium | 32 | 22 | 68.8% |
| low | 6 | 2 | 33.3% |

## 6. 结论

- 修复后 **Base 严格正确率 79.5% → 83.9%**（+4.4pp）。
- 审核官 **召回 46.4% → 80.65%**，**误报 22.6% → 7.19%**，判别力显著提升。
- R1 带反馈重跑 **净提升 +5.0pp（83.9%→88.94%）**，且本轮采纳样本 **改坏 0 题**。
- 但选择性门仍因 **门漏错率 16.13% > 5%** 未达标；`MULTI_AGENT_RERUN` 继续默认关闭。
- 仍存 1 个确定性缺陷（`cap-comp-003`，LIMIT 50 截断真值 61 行）与 2 个 rerun 超时（同一题 R0/R1）。

## 7. 文件

- 标签：[labels_afterfix.json](file:///C:/Users/26647/Desktop/CHATBI-github/eval_reports/modelcap/20261228/labels_afterfix.json)
- Base：`base_afterfix_results.jsonl` / `base_afterfix_graded.jsonl`
- 审核：`audit_afterfix_results.jsonl`
- 重跑：`rerun_afterfix_results.jsonl`
- 自评：`self_eval_afterfix_results.jsonl`
- 门控：`afterfix/gate_results.jsonl` / `afterfix/gate_metrics.json`
- 计算脚本：`_calc_afterfix_audit.py`、`_build_labels_afterfix.py`
