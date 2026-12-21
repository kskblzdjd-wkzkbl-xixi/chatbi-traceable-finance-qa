# -*- coding: utf-8 -*-
"""dim_metric_alias：公开数据 Top 科目/概念 → 中文指标的口径别名维度。

口径边界：
- mapped_seed 是人工种子映射，可作为查询/提示候选；
- candidate_manual_review 尚未人工确认，不得自动进入正式指标口径；
- 仅当 human_reviewed=true 时才允许把候选项升级为正式口径。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEFAULT_PATH = Path(os.getenv("CHATBI_METRIC_ALIAS_FILE", ROOT / "knowledge_assets" / "dim_metric_alias.json"))


def load_payload(path: str | Path | None = None) -> dict:
    p = Path(path) if path else DEFAULT_PATH
    if not p.exists():
        return {"items": [], "total_candidates": 0, "mapped_seed": 0,
                "candidate_manual_review": 0, "note": "别名文件不存在"}
    return json.loads(p.read_text(encoding="utf-8"))


def stats(path: str | Path | None = None) -> dict:
    data = load_payload(path)
    items = data.get("items", [])
    mapped = sum(1 for x in items if x.get("mapping_status") == "mapped_seed")
    candidates = sum(1 for x in items if x.get("mapping_status") == "candidate_manual_review")
    return {
        "total_candidates": len(items),
        "mapped_seed": mapped,
        "candidate_manual_review": candidates,
        "manual_confirmed": sum(1 for x in items if x.get("human_reviewed") is True),
    }


def list_items(status: str = "all", path: str | Path | None = None) -> list[dict]:
    items = load_payload(path).get("items", [])
    st = (status or "all").lower()
    if st == "all":
        return items
    if st == "mapped":
        return [x for x in items if x.get("mapping_status") == "mapped_seed"]
    if st == "candidate":
        return [x for x in items if x.get("mapping_status") == "candidate_manual_review"]
    if st == "confirmed":
        return [x for x in items if x.get("human_reviewed") is True and x.get("mapped_alias_cn")]
    raise ValueError("status 只能为 all/mapped/candidate/confirmed")


def lookup(term: str, path: str | Path | None = None) -> dict | None:
    key = (term or "").strip().lower()
    if not key:
        return None
    for item in load_payload(path).get("items", []):
        tag = str(item.get("tag", "")).strip().lower()
        alias = str(item.get("mapped_alias_cn", "")).strip().lower()
        if key == tag or (alias and key == alias):
            return item
    return None


def resolve_alias(term: str, path: str | Path | None = None, allow_candidates: bool = False) -> str:
    """返回可用于正式口径的中文别名；未确认候选默认返回空串。"""
    item = lookup(term, path)
    if not item or not item.get("mapped_alias_cn"):
        return ""
    if item.get("mapping_status") == "mapped_seed" or item.get("human_reviewed") is True:
        return str(item.get("mapped_alias_cn", ""))
    if allow_candidates:
        return str(item.get("mapped_alias_cn", ""))
    return ""
