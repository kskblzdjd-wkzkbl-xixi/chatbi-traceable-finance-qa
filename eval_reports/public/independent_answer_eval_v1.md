# 公开固定评测集 v1 · 独立答题模型评测（非人工金标）

> **声明**：本报告是「固定题面与真值 → **另一个答题模型**独立作答 → 确定性规则判分 → **另一个盲评模型**独立评审」的结果，`is_human_gold=false`。
> 数字真值来自固定评测集的确定性复算（Decimal/SQL 规则），不是 LLM 自评；答题模型与盲评模型不同；solver 输入只含 question + source_records，不含 truth/rubric/evidence。
> dry-run / fake 仅用于链路演练，不是模型成绩；真实成绩必须 `--mode live`。

## 运行信息

- 生成时间（UTC）：2026-12-21T21:22:55+00:00
- 运行模式：live（is_real_model_score=True）
- 评测集：C:\Users\26647\Desktop\CHATBI-github\knowledge_assets\public_eval\public_finance_eval_v1.jsonl
- 评测集 sha256：4d05538e73b810e4e1a29cdb551b474d0abd115700cd54c0efb36ecfd3758511
- 题数：51
- solver：ollama / qwen3:4b
- reviewer（独立盲评）：ollama / qwen3:8b
- 模型分离：model_separated=True
- solver_prompt_version：pae-solver-2026-12-v1 / hash=746e18355cf4181cc3f7358fdff7a52c9f9dd8269822a70577fe9b7f27375e9b
- reviewer_prompt_version：ifr-2026-12-v1 / hash=4bf440e9cf9ecc70e6c2ff6beb0d0f8aec9d55f864fb9ee437fc63ace0b99780
- 结果标签：independent_answer_eval_not_human_gold（is_human_gold=false）

## 总成绩（确定性判分）

| 指标 | 值 |
|---|---|
| 总题数 | 51 |
| 正确 | 49 |
| 错误 | 2 |
| 正确率 | 96.1% |
| solver 调用失败 | 0 |
| 解析失败 | 0 |
| reviewer pass / fail / uncertain | 43 / 6 / 2 |
| reviewer needs_human | 8 |
| canary | 2/2 |

## 按来源

| 来源 | 总数 | 正确 | 正确率 |
|---|---|---|---|
| sec_companyfacts | 10 | 10 | 100.0% |
| sec_fsds | 10 | 10 | 100.0% |
| sec_submissions | 10 | 10 | 100.0% |
| usaspending_assistance | 10 | 9 | 90.0% |
| usaspending_contracts | 11 | 10 | 90.9% |

## 按题型

| 题型 | 总数 | 正确 | 正确率 |
|---|---|---|---|
| aggregate | 5 | 3 | 60.0% |
| compare | 1 | 1 | 100.0% |
| filter | 11 | 11 | 100.0% |
| lookup | 34 | 34 | 100.0% |

## 按陷阱标签（可多标签）

| trap | 总数 | 正确 | 正确率 |
|---|---|---|---|
| aggregate | 5 | 3 | 60.0% |
| bucket | 2 | 2 | 100.0% |
| compare | 1 | 1 | 100.0% |
| country | 2 | 2 | 100.0% |
| currency | 14 | 12 | 85.7% |
| entity | 28 | 28 | 100.0% |
| form | 3 | 3 | 100.0% |
| frame | 1 | 1 | 100.0% |
| missing | 11 | 11 | 100.0% |
| negative | 8 | 6 | 75.0% |
| period | 16 | 16 | 100.0% |
| positive | 4 | 4 | 100.0% |
| role | 1 | 1 | 100.0% |
| sign | 9 | 9 | 100.0% |
| source_structure | 1 | 1 | 100.0% |
| ticker | 2 | 2 | 100.0% |
| type | 1 | 1 | 100.0% |
| unit | 3 | 3 | 100.0% |
| zero | 7 | 5 | 71.4% |
| zero_negative_obligation | 7 | 5 | 71.4% |

## 确定性判分 vs 独立盲评 一致性

- 判对 & 盲评 pass：43
- 判对 & 盲评非 pass：6
- 判错 & 盲评非 pass：2
- 判错 & 盲评 pass：0

> 口径说明：确定性判分按数值等价（Decimal 去尾零规范化后相等即判对，如 `-394807000.0000` 与 `-394807000`）；盲评模型按其 rubric 可能对原始格式未去尾零判 fail，此类分歧原样保留、不修改判分结果，交人工复核。
> 盲评输入只含 question / candidate_answer / db_result / evidence / source_evidence / rubric；若 source_evidence 未包含相关字段原文，盲评可能记 uncertain，也保留原样。

## 错题明细（前 30 条）

| id | 来源 | 题型 | 期望 | 作答 | 判分原因 | reviewer |
|---|---|---|---|---|---|---|
| pub-v1-con-010 | usaspending_contracts | aggregate | 17557220.67 | Analysis of the provided US government contract transactions reveals the followi | candidate_unparseable_decimal | fail |
| pub-v1-asst-010 | usaspending_assistance | aggregate | 156597664.59 | Here's a concise analysis of the provided U.S. government assistance transaction | candidate_unparseable_decimal | fail |

## canary 控制题

| id | 期望 | 实际 | 通过 |
|---|---|---|---|
| canary-known-correct | pass | pass | 是 |
| canary-known-wrong | fail | fail | 是 |
