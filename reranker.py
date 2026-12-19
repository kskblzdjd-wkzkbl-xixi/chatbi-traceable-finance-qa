# -*- coding: utf-8 -*-
# 轻量重排层（Retrieval 两阶段：召回 → 精排）
# 取舍：本机未装 torch/sentence-transformers，未上 bge-reranker cross-encoder（~1GB 依赖 + 模型）；
#       这里用确定性轻量信号重排：RRF 基础分 + 查询词面覆盖 + 实体/数字命中 + 领域一致 - 冗余惩罚(MMR)。
#       接口固定 rerank(query, hits, top_k)，生产可直接把实现换成 bge-reranker cross-encoder。
import re

_ASIAN_ENTITY_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9\-_\.]{1,}|[0-9]+(?:\.[0-9]+)?')


def _bigrams(s: str):
    s = re.sub(r'\s+', '', s or '')
    return {s[i:i + 2] for i in range(len(s) - 1)} if len(s) > 1 else ({s} if s else set())


def _coverage(q_grams, text: str) -> float:
    if not q_grams:
        return 0.0
    t_grams = _bigrams(text)
    return len(q_grams & t_grams) / len(q_grams)


def _entity_hit(q: str, text: str) -> float:
    ents = _ASIAN_ENTITY_RE.findall(q or '')
    if not ents:
        return 0.0
    hit = sum(1 for e in ents if e in text)
    return hit / len(ents)


def rerank(query: str, hits: list, top_k: int = 4, mmr_lambda: float = 0.15) -> list:
    """hits: [(text, meta, rrf_score)] → 重排后 top_k（含 MMR 去冗余）"""
    if not hits:
        return []
    q_grams = _bigrams(query)
    scored = []
    for text, meta, rrf in hits:
        cov = _coverage(q_grams, text)
        ent = _entity_hit(query, text)
        total = float(rrf) + 0.35 * cov + 0.25 * ent
        scored.append((total, text, meta))
    scored.sort(key=lambda x: -x[0])

    picked = []
    picked_grams = []
    remaining = scored[:]
    while remaining and len(picked) < top_k:
        best_i, best_val = 0, None
        for i, (base, text, meta) in enumerate(remaining):
            g = _bigrams(text)
            red = 0.0
            for pg in picked_grams:
                union = len(g | pg) or 1
                red = max(red, len(g & pg) / union)
            val = base - mmr_lambda * red
            if best_val is None or val > best_val:
                best_val, best_i = val, i
        base, text, meta = remaining.pop(best_i)
        picked.append((text, meta, base))
        picked_grams.append(_bigrams(text))
    return picked
