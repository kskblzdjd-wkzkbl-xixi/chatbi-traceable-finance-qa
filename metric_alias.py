# -*- coding: utf-8 -*-
"""dim_metric_alias：公开数据 Top 科目/概念 → 中文指标的口径别名维度。

口径边界：
- mapped_seed 是人工种子映射，可作为查询/提示候选；
- candidate_manual_review 尚未人工确认，不得自动进入正式指标口径；
- 仅当 human_reviewed=true（或存在于人工确认覆盖文件）时才允许把候选项升级为正式口径。

人工确认覆盖文件（默认 knowledge_assets/dim_metric_alias_confirmed.json）由
scripts/confirm_metric_alias.py 在人工显式 --confirm / --revoke 时写入，
本模块只读该文件，不会自动生成，也不会修改基础资产里的 human_reviewed。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEFAULT_PATH = Path(os.getenv("CHATBI_METRIC_ALIAS_FILE", ROOT / "knowledge_assets" / "dim_metric_alias.json"))
DEFAULT_CONFIRMED_PATH = Path(os.getenv(
    "CHATBI_METRIC_ALIAS_CONFIRMED_FILE",
    ROOT / "knowledge_assets" / "dim_metric_alias_confirmed.json",
))


def _confirmed_path_for(path: str | Path | None = None, confirmed_path: str | Path | None = None) -> Path:
    if confirmed_path:
        return Path(confirmed_path)
    if path is None:
        return DEFAULT_CONFIRMED_PATH
    p = Path(path)
    return p.with_name(p.stem + "_confirmed.json")


def load_confirmed(path: str | Path | None = None, confirmed_path: str | Path | None = None) -> dict:
    """读取人工确认覆盖文件；文件不存在/为空时返回空确认列表，不影响 41/59 统计。"""
    p = _confirmed_path_for(path, confirmed_path)
    if not p.exists():
        return {"schema_version": "dim_metric_alias_confirmed_v1", "confirmed": [], "revoked": []}
    data = json.loads(p.read_text(encoding="utf-8"))
    if isinstance(data, list):
        data = {"confirmed": data, "revoked": []}
    if not isinstance(data, dict):
        data = {"confirmed": [], "revoked": []}
    data.setdefault("confirmed", [])
    data.setdefault("revoked", [])
    return data


def _find_confirmation(item: dict, confirmed_entries: list[dict]) -> dict | None:
    tag = item.get("tag")
    dataset = item.get("dataset")
    for entry in confirmed_entries:
        if not isinstance(entry, dict):
            continue
        if entry.get("tag") != tag:
            continue
        entry_dataset = entry.get("dataset")
        if entry_dataset and entry_dataset != dataset:
            continue
        return entry
    return None


def _apply_confirmations(items: list[dict], confirmed_entries: list[dict]) -> list[dict]:
    if not confirmed_entries:
        return items
    effective: list[dict] = []
    for item in items:
        row = dict(item)
        entry = _find_confirmation(item, confirmed_entries)
        if entry:
            alias = str(entry.get("alias") or entry.get("mapped_alias_cn") or "").strip()
            if alias:
                row["mapped_alias_cn"] = alias
            row["human_reviewed"] = True
            row["reviewer"] = entry.get("reviewer", "")
            row["review_note"] = entry.get("note", "")
            row["confirmed_at"] = entry.get("confirmed_at", "")
        effective.append(row)
    return effective


def load_payload(path: str | Path | None = None, confirmed_path: str | Path | None = None) -> dict:
    p = Path(path) if path else DEFAULT_PATH
    if not p.exists():
        return {"items": [], "total_candidates": 0, "mapped_seed": 0,
                "candidate_manual_review": 0, "note": "别名文件不存在"}
    data = json.loads(p.read_text(encoding="utf-8"))
    confirmed = load_confirmed(path, confirmed_path).get("confirmed", [])
    if confirmed:
        data = dict(data)
        data["items"] = _apply_confirmations(data.get("items", []), confirmed)
    return data


def stats(path: str | Path | None = None, confirmed_path: str | Path | None = None) -> dict:
    data = load_payload(path, confirmed_path)
    items = data.get("items", [])
    mapped = sum(1 for x in items if x.get("mapping_status") == "mapped_seed")
    candidates = sum(1 for x in items if x.get("mapping_status") == "candidate_manual_review")
    return {
        "total_candidates": len(items),
        "mapped_seed": mapped,
        "candidate_manual_review": candidates,
        "manual_confirmed": sum(1 for x in items if x.get("human_reviewed") is True),
    }


def list_items(status: str = "all", path: str | Path | None = None,
               confirmed_path: str | Path | None = None) -> list[dict]:
    items = load_payload(path, confirmed_path).get("items", [])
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


def lookup(term: str, path: str | Path | None = None,
           confirmed_path: str | Path | None = None) -> dict | None:
    key = (term or "").strip().lower()
    if not key:
        return None
    for item in load_payload(path, confirmed_path).get("items", []):
        tag = str(item.get("tag", "")).strip().lower()
        alias = str(item.get("mapped_alias_cn", "")).strip().lower()
        if key == tag or (alias and key == alias):
            return item
    return None


def resolve_alias(term: str, path: str | Path | None = None, allow_candidates: bool = False,
                  confirmed_path: str | Path | None = None) -> str:
    """返回可用于正式口径的中文别名；未确认候选默认返回空串。"""
    item = lookup(term, path, confirmed_path)
    if not item or not item.get("mapped_alias_cn"):
        return ""
    if item.get("mapping_status") == "mapped_seed" or item.get("human_reviewed") is True:
        return str(item.get("mapped_alias_cn", ""))
    if allow_candidates:
        return str(item.get("mapped_alias_cn", ""))
    return ""
