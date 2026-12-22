# -*- coding: utf-8 -*-
"""RAG 内容增长边界策略（单一规则源）。

解决的问题：数据/知识资产会持续增长，但向量库不能无限膨胀成“什么都往里灌”：
  1. 入库白名单：只允许制度、口径、调研、数据字典、模板/别名等知识型内容；
  2. 原始数据/明细记录禁止进向量库（它们属于 SQL / Spark / Parquet）；
  3. 单块长度有上下限，防止把整张表/整篇原文塞成一个大块；
  4. 检索上下文始终固定 top_k + 单块上限，库变大也不会让提示词线性膨胀；
  5. 语料发生变化时，按 topic 自动映射到对应的检索评测题，提示重跑回归。

本模块只做确定性校验/diff，不读数据库、不调模型。
"""
from __future__ import annotations

import hashlib

POLICY_VERSION = "v1"

# 允许进入向量库的知识来源白名单（新增来源必须显式更新本策略，避免默默混入原始数据）
ALLOWED_SOURCES = (
    "57号口径",
    "50号调研",
    "55号底稿",
    "外部素材·项目云手册",
    "外部素材·报销标准",
    "外部素材·报销单据",
    "外部素材·审批流",
    "外部素材·合同数据字典",
    "外部素材·基础数据",
    "外部素材·担保台账",
    # 知识资产入库管线（scripts/build_knowledge_blocks.py）：
    # 只允许知识资产类（指标口径/数据字典/口径模板/质量报告）与公开 ADS 字典，
    # 原始明细/评测集原文仍不得入库（明细特征与长度校验不受影响）。
    "知识资产·指标口径",
    "知识资产·数据字典",
    "知识资产·口径模板",
    "知识资产·质量报告",
    "外部素材·公开ADS字典",
)

# 原始数据/明细/清洗产物特征：出现即拒绝入库
FORBIDDEN_SOURCE_KEYWORDS = (
    "sec_fsds", "usaspending", "companyfacts", "submissions",
    "clean", "quarantine", "raw", "detail", "row",
)
FORBIDDEN_META_KEYS = frozenset({
    "source_row_hash", "source_row_no", "source_batch", "idempotency_key",
    "raw_row", "clean_row", "quarantine_row",
})

MIN_CHUNK_CHARS = 10
MAX_CHUNK_CHARS = 600


def normalize_text(text: str) -> str:
    return " ".join((text or "").split())


def content_hash(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def validate_chunk(chunk: dict) -> list[str]:
    """返回该知识块的违规原因列表；空列表 = 可入库。"""
    errors: list[str] = []
    if not isinstance(chunk, dict):
        return ["知识块不是 dict"]
    text = chunk.get("text")
    source = chunk.get("source")
    topic = chunk.get("topic")
    if not isinstance(text, str) or not normalize_text(text):
        errors.append("缺少 text")
    else:
        n = len(normalize_text(text))
        if n < MIN_CHUNK_CHARS:
            errors.append(f"text 过短（{n} < {MIN_CHUNK_CHARS}）")
        if n > MAX_CHUNK_CHARS:
            errors.append(f"text 过长（{n} > {MAX_CHUNK_CHARS}），应拆分或改为摘要")
        if "\t" in text:
            errors.append("text 含制表符，疑似原始表格行/明细记录")
    if not isinstance(topic, str) or not topic.strip():
        errors.append("缺少 topic")
    if not isinstance(source, str) or not source.strip():
        errors.append("缺少 source")
    else:
        src_norm = source.strip().lower()
        if any(k in src_norm for k in FORBIDDEN_SOURCE_KEYWORDS):
            errors.append(f"source 命中原始数据/明细特征: {source}")
        if source not in ALLOWED_SOURCES:
            errors.append(f"source 不在知识入库白名单: {source}")
    bad_meta = sorted(set(chunk.keys()) & FORBIDDEN_META_KEYS)
    if bad_meta:
        errors.append(f"携带明细/批次级元数据字段: {', '.join(bad_meta)}")
    return errors


def validate_corpus(corpus: list[dict]) -> dict:
    """校验整份语料，返回统计与违规明细。"""
    violations = []
    for idx, chunk in enumerate(corpus or []):
        errs = validate_chunk(chunk)
        if errs:
            violations.append({"index": idx, "source": (chunk or {}).get("source"),
                               "topic": (chunk or {}).get("topic"), "errors": errs})
    per_source: dict[str, int] = {}
    per_domain: dict[str, int] = {}
    for chunk in corpus or []:
        if not isinstance(chunk, dict):
            continue
        per_source[chunk.get("source", "")] = per_source.get(chunk.get("source", ""), 0) + 1
        domain = "项目云手册" if "项目云" in (chunk.get("source") or "") else "财务制度"
        per_domain[domain] = per_domain.get(domain, 0) + 1
    return {
        "policy_version": POLICY_VERSION,
        "ok": not violations,
        "count": len(corpus or []),
        "per_source": per_source,
        "per_domain": per_domain,
        "violations": violations,
    }


def context_budget(top_k: int) -> dict:
    """固定检索上下文预算：块数由 top_k 决定，字符上限 = top_k × 单块上限。"""
    k = max(int(top_k or 0), 0)
    return {"top_k": k, "max_chunks": k, "max_chars": k * MAX_CHUNK_CHARS}


def validate_context_budget(chunks: list, top_k: int) -> list[str]:
    """检索结果必须受 top_k 与单块长度约束，防止语料变多后提示词膨胀。"""
    errors = []
    budget = context_budget(top_k)
    if len(chunks or []) > budget["max_chunks"]:
        errors.append(f"命中块数 {len(chunks)} 超过 top_k={budget['max_chunks']}")
    total = sum(len(normalize_text(c if isinstance(c, str) else c.get("text", "")))
                for c in (chunks or []))
    if total > budget["max_chars"]:
        errors.append(f"命中文本总长度 {total} 超过预算 {budget['max_chars']}")
    return errors


def snapshot_corpus(corpus: list[dict]) -> list[dict]:
    """生成可比较的语料快照（只存哈希/source/topic，不存正文全文）。"""
    return [
        {"text_hash": content_hash(c.get("text", "")),
         "source": c.get("source", ""), "topic": c.get("topic", "")}
        for c in (corpus or []) if isinstance(c, dict)
    ]


def diff_snapshots(prev: list[dict], new: list[dict]) -> dict:
    """按 (text_hash, source, topic) 做多重集合 diff，返回受影响 topic 与是否需要触发检索评测。"""
    def key(item):
        return (item.get("text_hash", ""), item.get("source", ""), item.get("topic", ""))

    prev_multi: dict[tuple, int] = {}
    new_multi: dict[tuple, int] = {}
    for it in prev or []:
        prev_multi[key(it)] = prev_multi.get(key(it), 0) + 1
    for it in new or []:
        new_multi[key(it)] = new_multi.get(key(it), 0) + 1

    added, removed = [], []
    for k, n in new_multi.items():
        if n > prev_multi.get(k, 0):
            added.extend([k] * (n - prev_multi.get(k, 0)))
    for k, n in prev_multi.items():
        if n > new_multi.get(k, 0):
            removed.extend([k] * (n - new_multi.get(k, 0)))
    topics = sorted({k[2] for k in added + removed if k[2]})
    return {
        "added": len(added),
        "removed": len(removed),
        "affected_topics": topics,
        "trigger_retrieval_eval": bool(added or removed),
    }


def affected_eval_cases(affected_topics: list[str], cases: list[tuple]) -> list[tuple]:
    """按 topic 选出受影响的检索评测题（cases 形如 eval_retrieval.CASES: [(问题, [topic...])]）。"""
    topics = set(affected_topics or [])
    if not topics:
        return []
    return [(q, wants) for q, wants in (cases or []) if set(wants) & topics]
