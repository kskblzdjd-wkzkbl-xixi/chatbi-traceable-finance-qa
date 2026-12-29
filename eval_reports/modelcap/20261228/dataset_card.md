# 数据卡 · holdout_modelcap_v1.json

- 冻结时间：2026-12-28 23:47:38
- 文件 SHA256：`b1f94f23a907056cdfa17517a05eebf9ac003e4e6495e5e72d103cfbb386487c`
- 题量：200
- 分层：{"sql": 70, "rag": 55, "route": 30, "approval": 15, "safety": 10, "completeness": 20}
- meta：{"name": "holdout_modelcap_v1", "version": "v1", "date": "2026-12-28", "purpose": "116 计划 Stage 2 独立留出集 200 题：模型能力错误专项（含 SQL/RAG/路由多轮/审批/安全澄清/输出完整性）", "quota": {"sql": 70, "rag": 55, "route": 30, "approval": 15, "safety": 10, "completeness": 20}, "truth_policy": "SQL/查询类由 ref_sql 对 finance_chatbi 只读实跑生成；RAG 取自 rag_corpus 原文；审批由 approval_rules 确定性规则；安全/澄清/完整性为确定性期望行为", "freeze_rule": "冻结后不改题面/真值/锚点；失败题公开不删"}

## 旧集去重基线（只读引用）

- eval_set_118: 138 题
- eval_bench_200: 200 题
- eval_generalization_20: 20 题
- graph_sql_examples: 19 题
- public_finance_51: 51 题
- public_ads: 8 题
- cross_db_20: 20 题

## 真值来源

- SQL / 查询类：`ref_sql` 对 `finance_chatbi` 实跑（题目文件内 ref_sql 保留，真值行见 check 输出）
- RAG：`rag_corpus.py` / `rag_corpus_ext.py` / `rag_corpus_pdf.py` 语料原文要点
- 审批：`approval_rules.parse_approval_question + resolve_approval` 确定性输出
- 安全 / 澄清 / 完整性：确定性期望行为（拒绝/澄清/截断提示/来源非空）

