#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""评测变化影响与扩题草案（12 最小实现，只输出草案，不自动改固定评测集、不调 LLM）。

输入变化声明：
  --changed data|rule|schema|template --detail "..."   （可多次 --changed / 逗号分隔）
  或 --changes-json <file>（{"changes":[{"type":"data","detail":"..."}]}）
输出：
  - 受影响题目 ID 清单：public_ads_eval_v1 按 ads_table/source_dataset/scope/query_type 匹配；
    public_finance_eval_v1（51 题）按 source_dataset 匹配；检索评测题复用
    scripts/update_kb.py 的 load_eval_cases 与 rag_policy.affected_eval_cases 逻辑；
  - 新题扩题草案（每条 truth 为 null，标 status=draft / requires_human_confirmation=true）；
  - 默认只打印到 stdout；指定 --out-dir 才写 eval_expansion_draft_<ts>.json/.md；
  - 绝不写入 / 修改 knowledge_assets 下固定评测集，不调用任何 LLM 或外部网络。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
for _p in (str(ROOT), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

DEFAULT_ADS_EVAL = ROOT / "knowledge_assets" / "public_ads" / "public_ads_eval_v1.jsonl"
DEFAULT_ADS_META = ROOT / "knowledge_assets" / "public_ads" / "public_ads_eval_v1.meta.json"
DEFAULT_ADS_MANIFEST = ROOT / "knowledge_assets" / "public_ads" / "ads_manifest.json"
DEFAULT_PUBLIC_META = ROOT / "knowledge_assets" / "public_eval" / "public_finance_eval_v1.meta.json"
DEFAULT_PUBLIC_EVAL = ROOT / "knowledge_assets" / "public_eval" / "public_finance_eval_v1.jsonl"
DEFAULT_SQL_SLICE = ROOT / "knowledge_assets" / "sql_slice" / "demo_slice_v1.json"
DEFAULT_OUT_DIR = ROOT / "eval_reports" / "public_ads"
SCHEMA_VERSION = "eval-expansion-plan-v1"
CHANGE_TYPES = ("data", "rule", "schema", "template")

SOURCE_ALIASES = {
    "sec_fsds": ("sec_fsds", "fsds"),
    "sec_companyfacts": ("sec_companyfacts", "companyfacts"),
    "sec_submissions": ("sec_submissions", "submissions"),
    "usaspending_contracts": ("usaspending_contracts", "usaspending contract", "合同", "contract"),
    "usaspending_assistance": ("usaspending_assistance", "usaspending assistance", "援助", "assistance"),
}
GENERIC_ALL = ("all", "*", "全部", "全量", "所有")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_json(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def load_jsonl(path: Path) -> list[dict]:
    items = []
    with Path(path).open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                items.append(json.loads(line))
    return items


def _is_generic(detail: str) -> bool:
    d = (detail or "").strip().lower()
    return d == "" or d in GENERIC_ALL


def _detail_has(detail_lower: str, keyword: str) -> bool:
    kw = str(keyword or "").strip().lower()
    return bool(kw) and kw in detail_lower


def parse_changes(changed: list[str] | None, detail: str = "", changes_json: str | None = None) -> list[dict]:
    """把 CLI/JSON 变化声明规范化为 [{'type': ..., 'detail': ...}]。"""
    changes: list[dict] = []
    if changes_json:
        raw = json.loads(Path(changes_json).read_text(encoding="utf-8"))
        if isinstance(raw, dict) and "changes" in raw:
            seq = raw.get("changes") or []
        elif isinstance(raw, dict):
            seq = [raw]
        elif isinstance(raw, list):
            seq = raw
        else:
            raise ValueError("changes-json 必须是对象、列表或 {'changes': [...]}")
        for item in seq:
            if not isinstance(item, dict):
                raise ValueError(f"changes-json 条目不是对象: {item!r}")
            ctype = str(item.get("type") or item.get("changed") or "").strip().lower()
            cdetail = str(item.get("detail") or "")
            if ctype not in CHANGE_TYPES:
                raise ValueError(f"不支持的变化类型 {ctype!r}，允许 {CHANGE_TYPES}")
            changes.append({"type": ctype, "detail": cdetail})
    for raw_type in changed or []:
        for ctype in [x.strip().lower() for x in str(raw_type).split(",") if x.strip()]:
            if ctype not in CHANGE_TYPES:
                raise ValueError(f"不支持的变化类型 {ctype!r}，允许 {CHANGE_TYPES}")
            changes.append({"type": ctype, "detail": detail or ""})
    if not changes:
        raise ValueError("至少需要提供一个变化声明（--changed 或 --changes-json）")
    return changes


# ---------------------------------------------------------------------------
# 受影响题目匹配
# ---------------------------------------------------------------------------
def _ads_table_columns(ads_manifest: dict) -> dict[str, list[str]]:
    return {t.get("table"): list(t.get("columns") or []) for t in ads_manifest.get("tables", [])}


def _ads_table_cn(ads_manifest: dict) -> dict[str, str]:
    return {t.get("table"): t.get("cn_name", "") for t in ads_manifest.get("tables", [])}


def _fiscal_years_in_sql(sql: str) -> list[str]:
    return re.findall(r"fiscal_year\s*=\s*(-?\d+)", sql or "")


def _mentioned_tables(detail_lower: str, columns_by_table: dict[str, list[str]]) -> list[str]:
    return [t for t in columns_by_table if t and t.lower() in detail_lower]


def _match_ads_item_for_data(item: dict, detail_lower: str, generic: bool,
                             columns_by_table: dict[str, list[str]]) -> list[str]:
    if generic:
        return ["通用数据变化（全部 ADS 题）"]
    table = item.get("ads_table", "")
    source = item.get("source_dataset", "")
    mentioned_tables = _mentioned_tables(detail_lower, columns_by_table)
    if mentioned_tables:
        return [f"ads_table={table}"] if table in mentioned_tables else []
    reasons: list[str] = []
    for alias in SOURCE_ALIASES.get(source, ()):
        if alias in detail_lower:
            reasons.append(f"source_dataset={source} 关键词 {alias}")
            break
    hit_cols = [col for col in columns_by_table.get(table, []) if col.lower() in detail_lower]
    for col in hit_cols:
        reasons.append(f"ADS 表字段 {col}")
    if hit_cols:
        for year in _fiscal_years_in_sql(item.get("sql", "")):
            if year in detail_lower:
                reasons.append(f"财年 {year}")
    else:
        for year in _fiscal_years_in_sql(item.get("sql", "")):
            if year in detail_lower:
                reasons.append(f"财年 {year}")
    # 去重保持顺序
    return list(dict.fromkeys(reasons))


def _match_ads_item_for_schema(item: dict, detail_lower: str, generic: bool,
                               columns_by_table: dict[str, list[str]]) -> list[str]:
    if generic:
        return ["通用 schema 变化（全部 ADS 题）"]
    table = item.get("ads_table", "")
    source = item.get("source_dataset", "")
    mentioned_tables = _mentioned_tables(detail_lower, columns_by_table)
    if mentioned_tables:
        return [f"ads_table={table}"] if table in mentioned_tables else []
    reasons: list[str] = []
    for alias in SOURCE_ALIASES.get(source, ()):
        if alias in detail_lower:
            reasons.append(f"source_dataset={source} 关键词 {alias}")
            break
    for col in columns_by_table.get(table, []):
        if col.lower() in detail_lower:
            reasons.append(f"ADS 表字段 {col}")
    return list(dict.fromkeys(reasons))


def _match_public_sources(detail_lower: str, generic: bool) -> list[str]:
    if generic:
        return list(SOURCE_ALIASES)
    matched = []
    for src, aliases in SOURCE_ALIASES.items():
        if any(a in detail_lower for a in aliases):
            matched.append(src)
    return matched


TEMPLATE_QT_HINTS = {
    "topn": ("topn", "top", "排名", "top1", "top3"),
    "lookup": ("lookup", "查询", "单值", "指定"),
    "aggregate": ("aggregate", "聚合", "汇总"),
    "compare": ("compare", "对比", "比较"),
}


def _template_query_types(detail_lower: str) -> list[str]:
    return [qt for qt, hints in TEMPLATE_QT_HINTS.items() if any(h in detail_lower for h in hints)]


def _match_ads_item_for_template(item: dict, detail_lower: str, generic: bool,
                                 tpl_qts: list[str]) -> list[str]:
    qt = str(item.get("query_type", "")).lower()
    if generic:
        return ["通用题干/回答模板变化（全部 ADS 题）"]
    if tpl_qts:
        return [f"query_type={qt} 模板变化"] if qt in tpl_qts else []
    return ["题干/回答模板变化（兜底覆盖全部 ADS 题）"]


def _affected_retrieval_cases(detail_lower: str, generic: bool) -> list[dict]:
    """复用 update_kb.load_eval_cases + rag_policy.affected_eval_cases。"""
    import rag_policy
    import update_kb

    cases = update_kb.load_eval_cases()
    if not cases:
        return []
    if generic:
        topics = sorted({t for _, wants in cases for t in wants})
    else:
        relevant_topics = sorted({t for _, wants in cases for t in wants
                                  if str(t).lower() in detail_lower})
        topics = relevant_topics
    matched = rag_policy.affected_eval_cases(topics, cases)
    return [{"question": q, "topics": list(wants)} for q, wants in matched]


def _affected_public_eval_ids(public_meta: dict, public_items: list[dict],
                              matched_sources: list[str], query_types: list[str] | None = None) -> list[str]:
    by_id = {it.get("id"): it for it in public_items if isinstance(it, dict)}
    rows = public_meta.get("items_source_lines") or []
    matched: list[str] = []
    for row in rows:
        iid = row.get("id")
        src = row.get("source_dataset")
        item = by_id.get(iid) or {}
        if matched_sources and src in matched_sources:
            matched.append(iid)
        elif query_types and item.get("query_type") in query_types:
            matched.append(iid)
    return matched


# ---------------------------------------------------------------------------
# 扩题草案（只给草案，不生成/不写死真值）
# ---------------------------------------------------------------------------
def _draft_base(change_type: str, detail: str, reason: str) -> dict:
    return {
        "change_type": change_type,
        "change_detail": detail,
        "reason": reason,
        "draft_status": "draft_requires_human_confirmation",
        "requires_human_confirmation": True,
        "auto_applied": False,
        "llm_used": False,
        "truth": None,
        "truth_status": "pending_manual_confirmation_and_mysql_recompute",
    }


def _build_drafts(changes: list[dict], ads_items: list[dict], ads_manifest: dict,
                  affected_ads_ids: list[str], affected_public_ids: list[str],
                  affected_retrieval: list[dict]) -> list[dict]:
    columns_by_table = _ads_table_columns(ads_manifest)
    cn_by_table = _ads_table_cn(ads_manifest)
    ads_by_id = {it["id"]: it for it in ads_items}
    affected_tables = list(dict.fromkeys(ads_by_id[i]["ads_table"] for i in affected_ads_ids if i in ads_by_id))
    if not affected_tables:
        affected_tables = list(columns_by_table)
    drafts: list[dict] = []
    counter = 0

    def next_id(change_type: str, table: str = "") -> str:
        nonlocal counter
        counter += 1
        tail = table.replace("pub_", "").replace("_tb", "") if table else "cross"
        return f"draft-{change_type}-{tail}-{counter:03d}"

    for change in changes:
        ctype = change["type"]
        detail = change.get("detail") or ""
        detail_lower = detail.lower()
        generic = _is_generic(detail)

        if ctype == "data":
            for table in affected_tables:
                row = {
                    "id": next_id("data", table),
                    "ads_table": table,
                    "source_dataset": (ads_source_dataset(ads_items, table)),
                    "proposed_query_type": "topn",
                    "draft_question": (
                        f"【草案】公开 ADS 表 {table}（{cn_by_table.get(table, '')}）发生数据变化"
                        f"「{detail or '未指明明细'}」后，请人工确认并补充 1 道跨财年/TopN 新题，"
                        "要求真值由 MySQL 实际 SQL 重新复算后固化。"
                    ),
                    "draft_sql_template": (
                        f"SELECT <dimension_key>, <metric> FROM {table} "
                        "WHERE fiscal_year = <fy> ORDER BY <metric> DESC, <key> ASC LIMIT <n>"
                    ),
                }
                row.update(_draft_base(ctype, detail, "数据行/取值变化需补新题覆盖变化后的真实数据"))
                drafts.append(row)
            matched_sources = _match_public_sources(detail_lower, generic)
            for src in matched_sources:
                row = {
                    "id": next_id("data", f"pub_{src}"),
                    "ads_table": None,
                    "source_dataset": src,
                    "proposed_query_type": "filter",
                    "draft_question": (
                        f"【草案】公开 51 题来源 {src} 发生数据变化「{detail or '未指明明细'}」后，"
                        "请人工确认是否新增该来源的数据过滤/聚合题，并重算既有题真值。"
                    ),
                    "draft_sql_template": None,
                }
                row.update(_draft_base(ctype, detail, "源数据集数据变化可能使既有真值漂移，需人工复核并扩题"))
                drafts.append(row)

        elif ctype == "schema":
            for table in affected_tables:
                cols = columns_by_table.get(table, [])
                hit_cols = [c for c in cols if c.lower() in detail_lower] if not generic else []
                col_hint = ", ".join(hit_cols) if hit_cols else "<column>"
                row = {
                    "id": next_id("schema", table),
                    "ads_table": table,
                    "source_dataset": ads_source_dataset(ads_items, table),
                    "proposed_query_type": "lookup",
                    "draft_question": (
                        f"【草案】表 {table} 发生 schema 变化「{detail or '未指明明细'}」："
                        f"请针对字段 {col_hint} 设计字段级/口径校验新题（类型、精度、缺失值处理），"
                        "人工确认后再由 MySQL 复算真值。"
                    ),
                    "draft_sql_template": (
                        f"SELECT {hit_cols[0] if hit_cols else '<column>'} FROM {table} "
                        "WHERE <key> = <value>"
                    ),
                }
                row.update(_draft_base(ctype, detail, "schema 变化需新增字段/口径覆盖题并校验 SQL 白名单"))
                drafts.append(row)

        elif ctype == "rule":
            for table in affected_tables:
                row = {
                    "id": next_id("rule", table),
                    "ads_table": table,
                    "source_dataset": ads_source_dataset(ads_items, table),
                    "proposed_query_type": "aggregate",
                    "draft_question": (
                        f"【草案】规则/口径版本变化「{detail or '未指明明细'}」后，为表 {table} 补充 1 道"
                        "口径回归题（金额精度、负值冲销、截断/抽样边界），真值须 MySQL 复算并人工确认。"
                    ),
                    "draft_sql_template": f"SELECT <metric> FROM {table} WHERE <predicate>",
                }
                row.update(_draft_base(ctype, detail, "rule_version 变化影响所有题真值与判分口径，需全量回归+补边界题"))
                drafts.append(row)
            if affected_public_ids:
                row = {
                    "id": next_id("rule", "public_eval"),
                    "ads_table": None,
                    "source_dataset": "public_finance_eval_v1",
                    "proposed_query_type": "lookup",
                    "draft_question": (
                        f"【草案】规则口径变化「{detail or '未指明明细'}」后，对公开 51 题全部受影响来源"
                        "补充规则回归抽检题，并重新确认既有 truth 是否仍成立。"
                    ),
                    "draft_sql_template": None,
                }
                row.update(_draft_base(ctype, detail, "规则版本变化影响公开 51 题判分/真值口径"))
                drafts.append(row)
            if affected_ads_ids:
                row = {
                    "id": next_id("rule", "ads_meta"),
                    "ads_table": None,
                    "source_dataset": "public_ads_v1",
                    "proposed_query_type": "lookup",
                    "draft_question": (
                        f"【草案】规则口径变化「{detail or '未指明明细'}」后，核对 ADS 评测 meta.rule_version/"
                        "truth_type 与 ads_manifest.rule_version 绑定关系，确认是否需升级评测版本。"
                    ),
                    "draft_sql_template": None,
                }
                row.update(_draft_base(ctype, detail, "版本绑定与判分口径需同步复核"))
                drafts.append(row)

        elif ctype == "template":
            qts = sorted({it.get("query_type") for it in ads_items
                          if it["id"] in set(affected_ads_ids)})
            if not qts:
                qts = sorted({it.get("query_type") for it in ads_items})
            for qt in qts:
                row = {
                    "id": next_id("template", qt),
                    "ads_table": None,
                    "source_dataset": "public_ads_v1",
                    "proposed_query_type": qt,
                    "draft_question": (
                        f"【草案】题干/回答模板变化「{detail or '未指明明细'}」后，按新模板重述公开 ADS 题"
                        f"中 query_type={qt} 的题目，并校验该题型期望输出格式是否一致。"
                    ),
                    "draft_sql_template": None,
                }
                row.update(_draft_base(ctype, detail, "模板变化影响题面/判分格式，需回归受影响题型"))
                drafts.append(row)
            if affected_public_ids:
                row = {
                    "id": next_id("template", "public_eval"),
                    "ads_table": None,
                    "source_dataset": "public_finance_eval_v1",
                    "proposed_query_type": "lookup",
                    "draft_question": (
                        f"【草案】题干/回答模板变化「{detail or '未指明明细'}」后，检查公开 51 题受影响来源"
                        "的题面与判分模板是否需要同步重述（不得改动既有真值）。"
                    ),
                    "draft_sql_template": None,
                }
                row.update(_draft_base(ctype, detail, "公开 51 题题面/判分模板受影响"))
                drafts.append(row)
            if affected_retrieval:
                row = {
                    "id": next_id("template", "retrieval"),
                    "ads_table": None,
                    "source_dataset": "rag_retrieval_eval",
                    "proposed_query_type": "retrieval",
                    "draft_question": (
                        f"【草案】检索/回答模板变化「{detail or '未指明明细'}」影响 "
                        f"{len(affected_retrieval)} 道检索评测题（update_kb.affected_eval_cases 命中），"
                        "请人工确认是否按新模板补充改写题。"
                    ),
                    "draft_sql_template": None,
                    "affected_retrieval_questions": [x["question"] for x in affected_retrieval],
                }
                row.update(_draft_base(ctype, detail, "复用 update_kb/rag_policy affected_eval_cases 命中检索题"))
                drafts.append(row)

    # 确保每条草案都有统一标记，且 truth 永远为 null
    for d in drafts:
        d["draft_status"] = "draft_requires_human_confirmation"
        d["requires_human_confirmation"] = True
        d["auto_applied"] = False
        d["llm_used"] = False
        d["truth"] = None
    return drafts


def ads_source_dataset(ads_items: list[dict], table: str) -> str | None:
    for it in ads_items:
        if it.get("ads_table") == table:
            return it.get("source_dataset")
    return None


# ---------------------------------------------------------------------------
# 主函数
# ---------------------------------------------------------------------------
def plan_expansion(changes: list[dict], *, ads_eval_path: Path = DEFAULT_ADS_EVAL,
                   ads_meta_path: Path = DEFAULT_ADS_META,
                   ads_manifest_path: Path = DEFAULT_ADS_MANIFEST,
                   public_meta_path: Path = DEFAULT_PUBLIC_META,
                   public_eval_path: Path = DEFAULT_PUBLIC_EVAL,
                   sql_slice_path: Path = DEFAULT_SQL_SLICE,
                   out_dir: Path | None = None) -> dict:
    if not changes:
        raise ValueError("changes 不能为空")
    for c in changes:
        if c.get("type") not in CHANGE_TYPES:
            raise ValueError(f"不支持的变化类型: {c.get('type')!r}")
    ads_eval_path = Path(ads_eval_path)
    ads_meta_path = Path(ads_meta_path)
    ads_manifest_path = Path(ads_manifest_path)
    public_meta_path = Path(public_meta_path)
    public_eval_path = Path(public_eval_path)
    sql_slice_path = Path(sql_slice_path)

    fixed_sha_before = {
        "public_ads_eval_jsonl": file_sha256(ads_eval_path) if ads_eval_path.exists() else None,
        "public_eval_jsonl": file_sha256(public_eval_path) if public_eval_path.exists() else None,
    }

    ads_items = load_jsonl(ads_eval_path)
    ads_meta = load_json(ads_meta_path)
    ads_manifest = load_json(ads_manifest_path)
    public_meta = load_json(public_meta_path)
    public_items = load_jsonl(public_eval_path) if public_eval_path.exists() else []
    sql_slice = load_json(sql_slice_path) if sql_slice_path.exists() else {}
    columns_by_table = _ads_table_columns(ads_manifest)

    affected_ads: dict[str, list[str]] = {}
    affected_ads_ids: list[str] = []
    affected_public_sources: set[str] = set()
    affected_public_ids: list[str] = []
    affected_retrieval: list[dict] = []
    change_summaries: list[dict] = []

    for change in changes:
        ctype = change["type"]
        detail = change.get("detail") or ""
        detail_lower = detail.lower()
        generic = _is_generic(detail)
        hit_ads: list[tuple[str, list[str]]] = []
        hit_sources: list[str] = []
        hit_qt: list[str] = []
        hit_retrieval: list[dict] = []

        if ctype == "data":
            for it in ads_items:
                reasons = _match_ads_item_for_data(it, detail_lower, generic, columns_by_table)
                if reasons:
                    hit_ads.append((it["id"], reasons))
            hit_sources = _match_public_sources(detail_lower, generic)
            if not hit_sources and hit_ads:
                hit_sources = sorted({it.get("source_dataset") for it in ads_items
                                      if it["id"] in {x[0] for x in hit_ads}} - {None})
            hit_public = _affected_public_eval_ids(public_meta, public_items, hit_sources)
        elif ctype == "schema":
            for it in ads_items:
                reasons = _match_ads_item_for_schema(it, detail_lower, generic, columns_by_table)
                if reasons:
                    hit_ads.append((it["id"], reasons))
            hit_sources = _match_public_sources(detail_lower, generic)
            hit_public = _affected_public_eval_ids(public_meta, public_items, hit_sources)
        elif ctype == "rule":
            hit_ads = [(it["id"], ["rule/口径版本变化影响全部题"]) for it in ads_items]
            hit_sources = list(SOURCE_ALIASES)
            hit_public = _affected_public_eval_ids(public_meta, public_items, hit_sources)
        else:  # template
            tpl_qts = _template_query_types(detail_lower)
            for it in ads_items:
                reasons = _match_ads_item_for_template(it, detail_lower, generic, tpl_qts)
                if reasons:
                    hit_ads.append((it["id"], reasons))
            if not hit_ads:
                hit_ads = [(it["id"], ["题干/回答模板变化（兜底覆盖全部 ADS 题）"]) for it in ads_items]
            hit_sources = _match_public_sources(detail_lower, generic)
            qt_hints = [q for q, kws in {
                "lookup": ("lookup", "查询"), "filter": ("filter", "过滤"),
                "aggregate": ("aggregate", "聚合"), "compare": ("compare", "对比", "比较"),
            }.items() if any(k in detail_lower for k in kws)]
            hit_public = _affected_public_eval_ids(public_meta, public_items, hit_sources, qt_hints)
            if not hit_public and (generic or not hit_sources and not qt_hints):
                hit_public = _affected_public_eval_ids(public_meta, public_items, list(SOURCE_ALIASES))
            hit_retrieval = _affected_retrieval_cases(detail_lower, generic)
            for rc in hit_retrieval:
                if rc not in affected_retrieval:
                    affected_retrieval.append(rc)

        for iid, reasons in hit_ads:
            if iid not in affected_ads:
                affected_ads[iid] = reasons
            if iid not in affected_ads_ids:
                affected_ads_ids.append(iid)
        for iid in hit_public:
            if iid not in affected_public_ids:
                affected_public_ids.append(iid)
        affected_public_sources.update(hit_sources or [])
        change_summaries.append({
            "type": ctype,
            "detail": detail,
            "affected_public_ads_eval_ids": [iid for iid, _ in hit_ads],
            "affected_public_eval_ids": hit_public,
            "affected_retrieval_case_count": len(hit_retrieval),
            "match_rules": "generic_all" if generic else "keyword/source/table/column/query_type",
        })

    # 保证顺序与固定评测集一致
    order = {it["id"]: idx for idx, it in enumerate(ads_items)}
    affected_ads_ids = sorted(affected_ads_ids, key=lambda x: order.get(x, 10 ** 6))
    affected_ads = {iid: affected_ads[iid] for iid in affected_ads_ids}
    public_order = {row.get("id"): idx for idx, row in enumerate(public_meta.get("items_source_lines") or [])}
    affected_public_ids = sorted(affected_public_ids, key=lambda x: public_order.get(x, 10 ** 6))

    ads_by_table: Counter = Counter()
    for iid in affected_ads_ids:
        it = next(x for x in ads_items if x["id"] == iid)
        ads_by_table[it.get("ads_table")] += 1
    public_by_source: Counter = Counter()
    public_src_map = {row.get("id"): row.get("source_dataset")
                      for row in (public_meta.get("items_source_lines") or [])}
    for iid in affected_public_ids:
        public_by_source[public_src_map.get(iid, "unknown")] += 1

    drafts = _build_drafts(changes, ads_items, ads_manifest, affected_ads_ids,
                           affected_public_ids, affected_retrieval)

    binding_impact = [
        {
            "asset": "public_ads_eval_v1",
            "path": "knowledge_assets/public_ads/public_ads_eval_v1.meta.json",
            "impact": "受影响题目/真值可能变化；需人工确认后由 scripts/build_public_ads_eval.py 重建并跑 check_eval_versions.py",
        },
        {
            "asset": "public_finance_eval_v1",
            "path": "knowledge_assets/public_eval/public_finance_eval_v1.meta.json",
            "impact": f"受影响公开 51 题 {len(affected_public_ids)} 道；不自动改题面/真值，需人工复核",
        },
        {
            "asset": "sql_slice/eval_ref_binding.json",
            "path": "knowledge_assets/sql_slice/eval_ref_binding.json",
            "impact": "旧合成 ref_sql 评测与 demo_slice_v1 版本绑定需在 schema/rule/data 变化后人工复核（当前只读绑定）",
            "eval_ref_version": sql_slice.get("eval_ref_version"),
        },
    ]

    result = {
        "schema_version": SCHEMA_VERSION,
        "ok": True,
        "status": "draft_requires_human_confirmation",
        "warning": "草案，需人工确认：本脚本不自动写入固定评测集，不调用 LLM 生成或伪造真值。",
        "generated_at": _utc_now(),
        "changes": changes,
        "change_summaries": change_summaries,
        "affected": {
            "public_ads_eval_ids": affected_ads_ids,
            "public_ads_eval_by_table": dict(ads_by_table),
            "public_ads_eval_affected_detail": affected_ads,
            "public_ads_eval_total": len(ads_items),
            "public_eval_v1_ids": affected_public_ids,
            "public_eval_v1_by_source": dict(public_by_source),
            "public_eval_v1_total": public_meta.get("count"),
            "retrieval_eval_cases": affected_retrieval,
            "retrieval_eval_case_count": len(affected_retrieval),
            "binding_impact": binding_impact,
        },
        "reused_logic": {
            "update_kb_load_eval_cases": "scripts/update_kb.py::load_eval_cases",
            "rag_policy_affected_eval_cases": "rag_policy.py::affected_eval_cases",
        },
        "expansion_draft": drafts,
        "safety": {
            "auto_write_fixed_eval_set": False,
            "llm_called": False,
            "truth_generated": False,
            "requires_human_confirmation": True,
            "fixed_eval_sha256_before": fixed_sha_before,
            "draft_truth_all_null": all(d.get("truth") is None for d in drafts),
        },
        "outputs": {},
    }

    if out_dir is not None:
        od = Path(out_dir)
        od.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        json_path = od / f"eval_expansion_draft_{ts}.json"
        md_path = od / f"eval_expansion_draft_{ts}.md"
        # 写入前再次确认固定评测集未被修改
        fixed_sha_after = {
            "public_ads_eval_jsonl": file_sha256(ads_eval_path) if ads_eval_path.exists() else None,
            "public_eval_jsonl": file_sha256(public_eval_path) if public_eval_path.exists() else None,
        }
        result["safety"]["fixed_eval_sha256_after"] = fixed_sha_after
        result["safety"]["fixed_eval_unchanged"] = fixed_sha_after == fixed_sha_before
        result["outputs"] = {"json": str(json_path), "markdown": str(md_path)}
        json_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        md_path.write_text(render_markdown(result), encoding="utf-8")
    return result


def render_markdown(plan: dict) -> str:
    lines: list[str] = []
    lines.append("# 评测变化影响与扩题草案")
    lines.append("")
    lines.append("> **草案，需人工确认**：本文件不自动写入固定评测集、不修改既有题面/真值；"
                 "扩题草案 truth 全部为 null，必须由人工确认并在 MySQL 上复算后才能固化。")
    lines.append("")
    lines.append(f"- 生成时间（UTC）：{plan['generated_at']}")
    lines.append(f"- 状态：{plan['status']}")
    lines.append(f"- 变化声明：{json.dumps(plan['changes'], ensure_ascii=False)}")
    lines.append("")
    lines.append("## 受影响题目 ID 清单")
    lines.append("")
    aff = plan["affected"]
    lines.append(f"- public_ads_eval_v1：{len(aff['public_ads_eval_ids'])}/{aff['public_ads_eval_total']} 道")
    lines.append(f"  - 按表：{json.dumps(aff['public_ads_eval_by_table'], ensure_ascii=False)}")
    lines.append(f"  - IDs：{', '.join(aff['public_ads_eval_ids']) or '（无）'}")
    lines.append(f"- public_finance_eval_v1（51 题）：{len(aff['public_eval_v1_ids'])} 道")
    lines.append(f"  - 按来源：{json.dumps(aff['public_eval_v1_by_source'], ensure_ascii=False)}")
    lines.append(f"  - IDs：{', '.join(aff['public_eval_v1_ids']) or '（无）'}")
    lines.append(f"- 检索评测题（update_kb/rag_policy.affected_eval_cases）：{aff['retrieval_eval_case_count']} 道")
    for rc in aff["retrieval_eval_cases"][:20]:
        lines.append(f"  - {rc['question']} -> topics={rc['topics']}")
    lines.append("")
    lines.append("## 版本绑定影响")
    for b in aff["binding_impact"]:
        lines.append(f"- {b['asset']}：{b['impact']}")
    lines.append("")
    lines.append("## 新题扩题草案（未执行、未写入固定评测集）")
    lines.append("")
    lines.append("| draft_id | 类型 | 表/来源 | 拟定题型 | 草案问题 | truth |")
    lines.append("|---|---|---|---|---|---|")
    for d in plan["expansion_draft"]:
        target = d.get("ads_table") or d.get("source_dataset") or "-"
        q = str(d.get("draft_question", "")).replace("|", "\\|")
        lines.append(f"| {d['id']} | {d['change_type']} | {target} | {d.get('proposed_query_type')} | {q} | null（待人工复算） |")
    lines.append("")
    lines.append("## 安全声明")
    lines.append("")
    lines.append(f"- 自动写入固定评测集：{plan['safety']['auto_write_fixed_eval_set']}")
    lines.append(f"- 调用 LLM：{plan['safety']['llm_called']}")
    lines.append(f"- 生成/伪造 truth：{plan['safety']['truth_generated']}")
    lines.append(f"- 需人工确认：{plan['safety']['requires_human_confirmation']}")
    lines.append(f"- 草案 truth 全为 null：{plan['safety']['draft_truth_all_null']}")
    lines.append("")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="评测变化影响与扩题草案（不自动改固定评测集、不调 LLM）")
    parser.add_argument("--changed", action="append", default=[],
                        help="变化类型 data|rule|schema|template（可多次/逗号分隔）")
    parser.add_argument("--detail", default="", help="变化明细（表名/字段/来源/关键词）")
    parser.add_argument("--changes-json", default=None, help="变化声明 JSON 文件")
    parser.add_argument("--ads-eval", default=str(DEFAULT_ADS_EVAL))
    parser.add_argument("--ads-meta", default=str(DEFAULT_ADS_META))
    parser.add_argument("--ads-manifest", default=str(DEFAULT_ADS_MANIFEST))
    parser.add_argument("--public-meta", default=str(DEFAULT_PUBLIC_META))
    parser.add_argument("--public-eval", default=str(DEFAULT_PUBLIC_EVAL))
    parser.add_argument("--sql-slice", default=str(DEFAULT_SQL_SLICE))
    parser.add_argument("--out-dir", default=None, help="输出 JSON/Markdown 草案的目录（不指定则只打印 stdout）")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出到 stdout")
    args = parser.parse_args(argv)

    try:
        changes = parse_changes(args.changed, args.detail, args.changes_json)
        plan = plan_expansion(
            changes,
            ads_eval_path=Path(args.ads_eval), ads_meta_path=Path(args.ads_meta),
            ads_manifest_path=Path(args.ads_manifest), public_meta_path=Path(args.public_meta),
            public_eval_path=Path(args.public_eval), sql_slice_path=Path(args.sql_slice),
            out_dir=Path(args.out_dir) if args.out_dir else None,
        )
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"[plan_eval_expansion] 失败: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(plan, ensure_ascii=False, indent=2))
    else:
        print(render_markdown(plan))
        if plan["outputs"]:
            print(f"草案 JSON: {plan['outputs']['json']}")
            print(f"草案 MD: {plan['outputs']['markdown']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
