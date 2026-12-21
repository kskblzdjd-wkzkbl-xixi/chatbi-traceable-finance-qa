# CHATBI 独立财务评审摘要（初审 · 非人工金标）

> **声明**：本结果是独立评审模型对固定题目的**财务语义/口径/证据充分性初审**，`is_human_gold=false`，**不是人工金标（human gold）**，不是 LLM-as-judge 给生成模型打分，也不是同模型自评。数字真值仍以 MySQL 执行结果 / SQL 结果 / 固定规则为准；本结果优先级低于确定性真值，不能作为验收通过依据，fail / uncertain / needs_human 必须人工复核。

## 运行信息

- 生成时间（UTC）：2026-12-21T16:54:12+00:00
- 运行模式：live
- reviewer 提供商：ollama
- reviewer 模型：qwen3:8b
- 主生成侧声明：provider=ollama / model=qwen3:4b
- 模型分离：model_separated=True / provider_separated=False
- prompt_version：ifr-2026-12-v1
- prompt_hash：4bf440e9cf9ecc70e6c2ff6beb0d0f8aec9d55f864fb9ee437fc63ace0b99780
- 输入文件哈希：fe5dcd90b6c7776067d59fa7d48d7827a92f0362d0af038a47732d423037845d
- 结果标签：independent_finance_review_not_human_gold（is_human_gold=false）

## 统计

| 指标 | 值 |
|---|---|
| 主评测题总数 | 8 |
| pass | 7 |
| fail | 0 |
| uncertain | 1 |
| needs_human | 1 |
| canary 题数 | 2 |
| canary 通过数 | 2 |
| canary 通过率 | 100.0% |
| canary 结论 | 正常 |

## 主评测题明细

| id | verdict | score | needs_human | issues |
|---|---|---|---|---|
| pub-v1-fsds-001 | pass | 5.0 | 否 |  |
| pub-v1-fsds-003 | uncertain |  | 是 | reviewer_error:RuntimeError |
| pub-v1-cf-002 | pass | 5.0 | 否 |  |
| pub-v1-sub-005 | pass | 5.0 | 否 |  |
| pub-v1-con-002 | pass | 5.0 | 否 |  |
| pub-v1-con-003 | pass | 5.0 | 否 |  |
| pub-v1-asst-002 | pass | 5.0 | 否 |  |
| pub-v1-asst-003 | pass | 5.0 | 否 |  |

## 需人工复核

- pub-v1-fsds-003

## canary 控制题

| id | 期望 | 实际 | 是否通过 |
|---|---|---|---|
| canary-known-correct | pass | pass | 是 |
| canary-known-wrong | fail | fail | 是 |
