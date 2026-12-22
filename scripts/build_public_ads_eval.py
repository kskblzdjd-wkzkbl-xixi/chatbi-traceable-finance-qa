#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""公开 ADS 确定性问答评测集 v1（public_ads_eval_v1）构建与真值校验。

数据边界：
  - 只使用 MySQL 中已导入的 5 张公开 ADS 问答小表（sql/public_ads_tables.sql），
    不读写任何业务表/台账表，不调用 LLM、不联网；
  - 每题真值由给定 SQL 在 MySQL 上实际执行得到，可通过 --check 重复复算校验；
  - ADS 截断/抽样边界（scope、truncated、selection）如实写入题目 notes 与 meta.scope_boundary。

用法：
    python scripts/build_public_ads_eval.py                 # 查询 MySQL 重建评测集 + meta
    python scripts/build_public_ads_eval.py --check         # 只读校验（sha256/字段/真值复算）
    python scripts/build_public_ads_eval.py --check --json
    python scripts/build_public_ads_eval.py --check --report eval_reports/public_ads/xxx.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
for _p in (str(ROOT), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

OUT_DIR = ROOT / "knowledge_assets" / "public_ads"
DEFAULT_EVAL = OUT_DIR / "public_ads_eval_v1.jsonl"
DEFAULT_META = OUT_DIR / "public_ads_eval_v1.meta.json"
DEFAULT_MANIFEST = OUT_DIR / "ads_manifest.json"
DEFAULT_DICTIONARY = OUT_DIR / "ads_dictionary.json"
DEFAULT_REPORT_DIR = ROOT / "eval_reports" / "public_ads"

SCHEMA_VERSION = "public-ads-eval-v1"
META_SCHEMA_VERSION = "public-ads-eval-meta-v1"
EVAL_VERSION = "public_ads_eval_v1"
SUITE = "public_ads_v1"
GENERATOR_VERSION = "1.0.0"
GENERATED_AT_UTC = "2026-12-22T00:00:00Z"

ALLOWED_TABLES = (
    "pub_contract_agency_year_tb",
    "pub_contract_naics_year_tb",
    "pub_contract_state_year_tb",
    "pub_fsds_tag_year_tb",
    "pub_assistance_agency_year_tb",
)
QUERY_TYPES = ("topn", "lookup", "aggregate", "compare")
TRUTH_TYPES = ("text", "decimal_str", "int", "list")
MIN_COUNT = 6
MAX_COUNT = 8

REQUIRED_ITEM_FIELDS = (
    "id",
    "suite",
    "eval_version",
    "question",
    "query_type",
    "source_dataset",
    "ads_table",
    "scope",
    "batch_id",
    "dataset_version",
    "rule_version",
    "sql",
    "truth",
    "truth_type",
    "notes",
    "rubric",
)

# ---------------------------------------------------------------------------
# 固定题面与参考 SQL（真值一律由 MySQL 实际执行复算，不在代码中硬编码结果）
# ---------------------------------------------------------------------------
QUESTION_SPECS = [
    {
        "id": "pub-ads-agency-001",
        "question": (
            "在公开合同授标机构财年汇总表（pub_contract_agency_year_tb）中，2025 财年"
            "（fiscal_year=2025）联邦义务金额合计（obligation_sum，USD）最高的授标机构名称是什么？"
        ),
        "query_type": "topn",
        "ads_table": "pub_contract_agency_year_tb",
        "truth_type": "text",
        "sql": (
            "SELECT awarding_agency_name FROM pub_contract_agency_year_tb "
            "WHERE fiscal_year = 2025 "
            "ORDER BY obligation_sum DESC, awarding_agency_code ASC LIMIT 1"
        ),
        "rubric": "答案须为唯一授标机构名称原文（去除首尾空白），不得改写或翻译。",
        "notes": (
            "按 obligation_sum 降序、授标机构代码升序取第 1 名；金额单位 USD；"
            "表 scope=full，ADS 951 行（无截断，DWS 951 行）。"
        ),
    },
    {
        "id": "pub-ads-agency-002",
        "question": (
            "在公开合同授标机构财年汇总表（pub_contract_agency_year_tb）中，授标机构代码 097"
            "（Department of Defense）在 2025 财年的联邦义务金额合计（obligation_sum）是多少 USD？"
            "请给出精确到 0.01 美元的数值。"
        ),
        "query_type": "lookup",
        "ads_table": "pub_contract_agency_year_tb",
        "truth_type": "decimal_str",
        "sql": (
            "SELECT obligation_sum FROM pub_contract_agency_year_tb "
            "WHERE awarding_agency_code = '097' AND awarding_agency_name = 'Department of Defense' "
            "AND fiscal_year = 2025"
        ),
        "rubric": "答案须与 obligation_sum 的 DECIMAL(18,2) 十进制值完全一致（保留两位小数），不得使用浮点近似或改动符号。",
        "notes": (
            "指定机构×财年单行查询；金额单位 USD；表 scope=full，ADS 951 行（无截断）；"
            "obligation_sum 含负值冲销，按可加总口径。"
        ),
    },
    {
        "id": "pub-ads-naics-001",
        "question": (
            "在公开合同 NAICS 行业财年汇总表（pub_contract_naics_year_tb）中，2025 财年"
            "（fiscal_year=2025）联邦义务金额合计（obligation_sum，USD）最高的 NAICS 行业代码是什么？"
        ),
        "query_type": "topn",
        "ads_table": "pub_contract_naics_year_tb",
        "truth_type": "text",
        "sql": (
            "SELECT naics_code FROM pub_contract_naics_year_tb "
            "WHERE fiscal_year = 2025 "
            "ORDER BY obligation_sum DESC, naics_code ASC LIMIT 1"
        ),
        "rubric": "答案须为 NAICS 行业代码原文（字符串，保留前导零/完整位数），不得只答描述或省略代码。",
        "notes": (
            "按 obligation_sum 降序、NAICS 代码升序取第 1 名；表 scope=full，但 ADS 为 v1 截断表"
            "（DWS 12,451 行按 obligation_sum 降序保留前 10,000 行，ADS 10,000 行），"
            "结论仅针对 ADS 10,000 行子集，不推断 DWS 全量。"
        ),
    },
    {
        "id": "pub-ads-naics-002",
        "question": (
            "在公开合同 NAICS 行业财年汇总表（pub_contract_naics_year_tb）中，NAICS 行业代码 541330"
            "（ENGINEERING SERVICES）在 2025 财年的联邦义务金额合计（obligation_sum）是多少 USD？"
            "请给出精确到 0.01 美元的数值。"
        ),
        "query_type": "lookup",
        "ads_table": "pub_contract_naics_year_tb",
        "truth_type": "decimal_str",
        "sql": (
            "SELECT obligation_sum FROM pub_contract_naics_year_tb "
            "WHERE naics_code = '541330' AND fiscal_year = 2025"
        ),
        "rubric": "答案须与 obligation_sum 的 DECIMAL(18,2) 十进制值完全一致（保留两位小数），不得近似或改写单位。",
        "notes": (
            "指定 NAICS 行业×财年单行查询；表 scope=full，但 ADS 为 v1 截断表"
            "（DWS 12,451 行 → ADS 10,000 行），仅代表 ADS 子集口径，完整明细见 DWS Parquet。"
        ),
    },
    {
        "id": "pub-ads-state-001",
        "question": (
            "在公开合同受援州财年汇总表（pub_contract_state_year_tb）中，2025 财年"
            "（fiscal_year=2025）联邦义务金额合计（obligation_sum，USD）最高的前 3 个受援州/地区代码"
            "按金额从高到低分别是什么？请返回代码列表。"
        ),
        "query_type": "topn",
        "ads_table": "pub_contract_state_year_tb",
        "truth_type": "list",
        "sql": (
            "SELECT recipient_state_code FROM pub_contract_state_year_tb "
            "WHERE fiscal_year = 2025 "
            "ORDER BY obligation_sum DESC, recipient_state_code ASC LIMIT 3"
        ),
        "rubric": "答案须为 3 个受援州/地区代码组成的列表，顺序按 obligation_sum 降序（并列按代码升序），不得漏项或调换顺序。",
        "notes": (
            "Top3 列表题；按 obligation_sum 降序、州代码升序排序；金额单位 USD；"
            "表 scope=full，ADS 1,689 行（无截断）；state 缺失会归入 '(missing)'，本题只取 2025 财年实际州代码。"
        ),
    },
    {
        "id": "pub-ads-state-002",
        "question": (
            "在公开合同受援州财年汇总表（pub_contract_state_year_tb）中，受援州代码 CA（加利福尼亚州）"
            "在 2025 财年的联邦义务金额合计（obligation_sum）是多少 USD？请给出精确到 0.01 美元的数值。"
        ),
        "query_type": "lookup",
        "ads_table": "pub_contract_state_year_tb",
        "truth_type": "decimal_str",
        "sql": (
            "SELECT obligation_sum FROM pub_contract_state_year_tb "
            "WHERE recipient_state_code = 'CA' AND fiscal_year = 2025"
        ),
        "rubric": "答案须与 obligation_sum 的 DECIMAL(18,2) 十进制值完全一致（保留两位小数），不得近似或省略小数位。",
        "notes": (
            "指定受援州×财年单行查询；金额单位 USD；表 scope=full，ADS 1,689 行（无截断）。"
        ),
    },
    {
        "id": "pub-ads-fsds-001",
        "question": (
            "在 SEC FSDS 科目财年汇总表（pub_fsds_tag_year_tb）中，XBRL 科目 tag 为 Assets、"
            "财年为 2025、计量单位 uom 为 USD 的数值合计（value_sum）是多少美元？请给出精确到 0.01 美元的数值。"
        ),
        "query_type": "lookup",
        "ads_table": "pub_fsds_tag_year_tb",
        "truth_type": "decimal_str",
        "sql": (
            "SELECT value_sum FROM pub_fsds_tag_year_tb "
            "WHERE tag = 'Assets' AND fiscal_year = 2025 AND uom = 'USD'"
        ),
        "rubric": "答案须与 uom=USD 行的 value_sum DECIMAL(18,2) 值完全一致；不得把非 USD 单位行混入或跨 uom 加总。",
        "notes": (
            "tag×财年×uom 唯一键单行查询；表 scope=sample_8zips（SEC FSDS 8-ZIP 抽样，非 71 个季度全量），"
            "ADS 为 v1 截断表（DWS 58,338 行 → ADS 10,000 行）；只有 uom=USD 行是美元，不可跨 uom 加总。"
        ),
    },
    {
        "id": "pub-ads-assist-001",
        "question": (
            "在公开援助机构财年汇总表（pub_assistance_agency_year_tb）中，2023 财年"
            "（fiscal_year=2023）联邦援助义务金额合计（obligation_sum，USD）最高的援助机构名称是什么？"
        ),
        "query_type": "topn",
        "ads_table": "pub_assistance_agency_year_tb",
        "truth_type": "text",
        "sql": (
            "SELECT awarding_agency_name FROM pub_assistance_agency_year_tb "
            "WHERE fiscal_year = 2023 "
            "ORDER BY obligation_sum DESC, awarding_agency_name ASC LIMIT 1"
        ),
        "rubric": "答案须为唯一援助机构名称原文（去除首尾空白），不得改写或翻译；注意这是援助义务金额不是合同额。",
        "notes": (
            "按 obligation_sum 降序、机构名称升序取第 1 名；表 scope=clean_sample_81163"
            "（clean 抽样中 usaspending_assistance 5,504 条），ADS 122 行（无截断）；"
            "obligation_sum 为联邦援助义务金额 USD，不是合同额，非全量援助数据（不能外推全量）。"
        ),
    },
]


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def canonical_json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def load_json(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def load_jsonl(path: Path) -> list[dict]:
    items = []
    with Path(path).open("r", encoding="utf-8") as fh:
        for line_no, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            if not isinstance(obj, dict):
                raise ValueError(f"{path} 第 {line_no} 行不是 JSON 对象")
            items.append(obj)
    return items


def serialize_jsonl(items: list[dict]) -> bytes:
    lines = [
        json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        for item in items
    ]
    return ("\n".join(lines) + "\n").encode("utf-8")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# MySQL 与 SQL 安全
# ---------------------------------------------------------------------------
def connect_db():
    import pymysql
    from settings import DB

    return pymysql.connect(**DB)


def validate_sql_safety(sql: str) -> list[str]:
    """只允许单条 SELECT，且只能查 5 张 pub_* ADS 表。"""
    errors: list[str] = []
    text = (sql or "").strip()
    if not text:
        return ["SQL 为空"]
    if not text.lower().startswith("select"):
        errors.append("SQL 必须以 SELECT 开头")
    if ";" in text.rstrip(";"):
        errors.append("SQL 含多条语句")
    lowered = text.lower()
    for kw in ("insert ", "update ", "delete ", "drop ", "alter ", "truncate ", "replace ", "into outfile"):
        if kw in lowered:
            errors.append(f"SQL 含禁止写操作关键字 {kw.strip()!r}")
    import re

    tables = re.findall(r"(?:from|join)\s+`?([A-Za-z0-9_]+)`?", text, flags=re.I)
    if not tables:
        errors.append("SQL 未引用任何表")
    for tbl in tables:
        if tbl not in ALLOWED_TABLES:
            errors.append(f"SQL 引用了非公开 ADS 表: {tbl}")
    return errors


def execute_sql(conn, sql: str) -> list[list]:
    with conn.cursor() as cur:
        cur.execute(sql)
        return [list(row) for row in cur.fetchall()]


def format_decimal_str(value) -> str:
    d = Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return format(d, "f")


def compute_truth_from_rows(rows: list[list], truth_type: str):
    """按 truth_type 把 SQL 结果行转换为确定性 truth。"""
    if truth_type == "list":
        if not rows:
            return []
        if len(rows[0]) == 1:
            vals = [row[0] for row in rows]
        else:
            vals = rows
        return [None if v is None else str(v) for v in vals]
    if not rows or not rows[0]:
        raise ValueError("SQL 查询返回空结果，无法确定唯一 truth")
    value = rows[0][0]
    if value is None:
        raise ValueError("SQL 查询首行首列为 NULL，当前题型要求非空 truth")
    if truth_type == "decimal_str":
        return format_decimal_str(value)
    if truth_type == "int":
        return int(value)
    if truth_type == "text":
        return str(value).strip()
    raise ValueError(f"不支持的 truth_type: {truth_type!r}")


def truth_equal(a, b) -> bool:
    return canonical_json(a) == canonical_json(b)


# ---------------------------------------------------------------------------
# 构建
# ---------------------------------------------------------------------------
def _table_index(manifest: dict) -> dict:
    return {t["table"]: t for t in manifest.get("tables", [])}


def build_items(conn, manifest: dict | None = None, dictionary: dict | None = None) -> list[dict]:
    manifest = manifest if manifest is not None else load_json(DEFAULT_MANIFEST)
    dictionary = dictionary if dictionary is not None else load_json(DEFAULT_DICTIONARY)
    tables = _table_index(manifest)
    dict_tables = dictionary.get("tables", {})
    items: list[dict] = []
    for spec in QUESTION_SPECS:
        table = spec["ads_table"]
        sql_errors = validate_sql_safety(spec["sql"])
        if sql_errors:
            raise ValueError(f"{spec['id']} SQL 不安全/不合法: {sql_errors}")
        if table not in tables:
            raise ValueError(f"{spec['id']} ads_table 不在 ads_manifest: {table}")
        if table not in dict_tables:
            raise ValueError(f"{spec['id']} ads_table 不在 ads_dictionary: {table}")
        meta_t = tables[table]
        dict_t = dict_tables[table]
        rows = execute_sql(conn, spec["sql"])
        truth = compute_truth_from_rows(rows, spec["truth_type"])
        items.append({
            "id": spec["id"],
            "suite": SUITE,
            "eval_version": EVAL_VERSION,
            "question": spec["question"],
            "query_type": spec["query_type"],
            "source_dataset": dict_t.get("source_dataset"),
            "ads_table": table,
            "scope": meta_t.get("scope"),
            "batch_id": meta_t.get("batch_id"),
            "dataset_version": meta_t.get("dataset_version"),
            "rule_version": meta_t.get("rule_version"),
            "sql": spec["sql"],
            "truth": truth,
            "truth_type": spec["truth_type"],
            "notes": spec["notes"],
            "rubric": spec["rubric"],
        })
    return items


def build_meta(items: list[dict], eval_bytes: bytes, manifest: dict, dictionary: dict,
               manifest_path: Path = DEFAULT_MANIFEST, dictionary_path: Path = DEFAULT_DICTIONARY) -> dict:
    dict_tables = dictionary.get("tables", {})
    tables = _table_index(manifest)
    scope_boundary = {}
    for name in ALLOWED_TABLES:
        mt = tables.get(name) or {}
        dt = dict_tables.get(name) or {}
        scope_boundary[name] = {
            "scope": mt.get("scope"),
            "source_dataset": dt.get("source_dataset"),
            "truncated": bool(mt.get("truncated")),
            "row_count": mt.get("row_count"),
            "dws_row_count": mt.get("dws_row_count"),
            "selection": mt.get("selection"),
            "amount_unit": dt.get("amount_unit"),
            "boundary": dt.get("boundary"),
        }
    meta = {
        "schema_version": META_SCHEMA_VERSION,
        "dataset_version": manifest.get("dataset_version"),
        "eval_version": EVAL_VERSION,
        "suite": SUITE,
        "batch_id": manifest.get("batch_id"),
        "rule_version": manifest.get("rule_version"),
        "generated_at": GENERATED_AT_UTC,
        "generator_script": "scripts/build_public_ads_eval.py",
        "generator_version": GENERATOR_VERSION,
        "count": len(items),
        "sha256": _sha256_bytes(eval_bytes),
        "bytes": len(eval_bytes),
        "lines": len(items),
        "eval_jsonl": {
            "path": "knowledge_assets/public_ads/public_ads_eval_v1.jsonl",
            "sha256": _sha256_bytes(eval_bytes),
            "bytes": len(eval_bytes),
            "lines": len(items),
        },
        "ads_manifest": {
            "path": "knowledge_assets/public_ads/ads_manifest.json",
            "sha256": file_sha256(manifest_path),
            "dataset_version": manifest.get("dataset_version"),
            "batch_id": manifest.get("batch_id"),
            "rule_version": manifest.get("rule_version"),
            "generated_at": manifest.get("generated_at"),
            "ads_max_rows": manifest.get("ads_max_rows"),
        },
        "ads_dictionary": {
            "path": "knowledge_assets/public_ads/ads_dictionary.json",
            "sha256": file_sha256(dictionary_path),
        },
        "scope_boundary": scope_boundary,
        "counts_by_ads_table": dict(Counter(item["ads_table"] for item in items)),
        "counts_by_source_dataset": dict(Counter(item["source_dataset"] for item in items)),
        "counts_by_query_type": dict(Counter(item["query_type"] for item in items)),
        "counts_by_truth_type": dict(Counter(item["truth_type"] for item in items)),
        "allowed_query_types": list(QUERY_TYPES),
        "allowed_truth_types": list(TRUTH_TYPES),
        "truth_computation": (
            "每题 truth 在构建时通过 scripts/build_public_ads_eval.py 对 MySQL 公开 ADS 表执行 item.sql 实际查询得到；"
            "--check 会重新执行 SQL 复算并比对保存的 truth（十进制精确、无浮点、无 LLM）。"
        ),
        "items": [
            {
                "id": it["id"],
                "ads_table": it["ads_table"],
                "source_dataset": it["source_dataset"],
                "scope": it["scope"],
                "query_type": it["query_type"],
                "truth_type": it["truth_type"],
                "truth": it["truth"],
            }
            for it in items
        ],
    }
    return meta


def write_outputs(out_dir: Path, items: list[dict], meta: dict) -> tuple[Path, Path]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    eval_path = out_dir / DEFAULT_EVAL.name
    meta_path = out_dir / DEFAULT_META.name
    eval_bytes = serialize_jsonl(items)
    # meta.sha256 必须与落盘字节一致
    meta = dict(meta)
    meta["sha256"] = _sha256_bytes(eval_bytes)
    meta["bytes"] = len(eval_bytes)
    meta["lines"] = len(items)
    meta["eval_jsonl"] = {
        "path": "knowledge_assets/public_ads/public_ads_eval_v1.jsonl",
        "sha256": meta["sha256"],
        "bytes": len(eval_bytes),
        "lines": len(items),
    }
    eval_path.write_bytes(eval_bytes)
    meta_text = json.dumps(meta, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    meta_path.write_text(meta_text, encoding="utf-8")
    return eval_path, meta_path


def build_eval(conn=None, out_dir: Path = OUT_DIR, manifest_path: Path = DEFAULT_MANIFEST,
               dictionary_path: Path = DEFAULT_DICTIONARY) -> dict:
    manifest = load_json(manifest_path)
    dictionary = load_json(dictionary_path)
    own_conn = conn is None
    if own_conn:
        conn = connect_db()
    try:
        items = build_items(conn, manifest, dictionary)
    finally:
        if own_conn:
            conn.close()
    eval_bytes = serialize_jsonl(items)
    meta = build_meta(items, eval_bytes, manifest, dictionary, manifest_path, dictionary_path)
    eval_path, meta_path = write_outputs(out_dir, items, meta)
    return {
        "ok": True,
        "count": len(items),
        "sha256": file_sha256(eval_path),
        "eval_path": str(eval_path),
        "meta_path": str(meta_path),
        "counts_by_ads_table": meta["counts_by_ads_table"],
        "counts_by_query_type": meta["counts_by_query_type"],
        "counts_by_truth_type": meta["counts_by_truth_type"],
    }


# ---------------------------------------------------------------------------
# 校验（只读）
# ---------------------------------------------------------------------------
def verify_eval(eval_path: Path = DEFAULT_EVAL, meta_path: Path = DEFAULT_META,
                manifest_path: Path = DEFAULT_MANIFEST, dictionary_path: Path = DEFAULT_DICTIONARY,
                conn=None) -> dict:
    eval_path = Path(eval_path)
    meta_path = Path(meta_path)
    errors: list[str] = []
    report = {
        "ok": False,
        "mode": "check",
        "eval_path": str(eval_path),
        "meta_path": str(meta_path),
        "checked_at": _utc_now(),
        "sha256": None,
        "meta_sha256": None,
        "count": 0,
        "truth_verified": 0,
        "counts_by_ads_table": {},
        "counts_by_query_type": {},
        "counts_by_truth_type": {},
        "tables_covered": [],
        "items": [],
        "errors": errors,
    }
    if not eval_path.exists():
        errors.append(f"评测集不存在: {eval_path}")
        return report
    if not meta_path.exists():
        errors.append(f"元数据不存在: {meta_path}")
        return report
    if not Path(manifest_path).exists():
        errors.append(f"ads_manifest 不存在: {manifest_path}")
        return report
    if not Path(dictionary_path).exists():
        errors.append(f"ads_dictionary 不存在: {dictionary_path}")
        return report

    try:
        meta = load_json(meta_path)
        manifest = load_json(manifest_path)
        dictionary = load_json(dictionary_path)
    except (ValueError, OSError) as exc:
        errors.append(f"JSON 解析失败: {exc}")
        return report

    eval_bytes = eval_path.read_bytes()
    eval_sha = _sha256_bytes(eval_bytes)
    report["sha256"] = eval_sha
    report["meta_sha256"] = file_sha256(meta_path)

    if meta.get("sha256") != eval_sha:
        errors.append("评测集 sha256 与 meta.sha256 不一致")
    if meta.get("eval_jsonl", {}).get("sha256") != eval_sha:
        errors.append("评测集 sha256 与 meta.eval_jsonl.sha256 不一致")
    if meta.get("bytes") not in (None, len(eval_bytes)):
        errors.append("评测集字节数与 meta 不一致")
    if meta.get("lines") not in (None, len(eval_bytes.decode("utf-8").splitlines())):
        errors.append("评测集行数与 meta 不一致")

    try:
        items = load_jsonl(eval_path)
    except (ValueError, json.JSONDecodeError) as exc:
        errors.append(f"评测集 JSONL 解析失败: {exc}")
        return report

    report["count"] = len(items)
    if not (MIN_COUNT <= len(items) <= MAX_COUNT):
        errors.append(f"题数 {len(items)} 不在 [{MIN_COUNT}, {MAX_COUNT}] 范围内")
    if meta.get("count") != len(items):
        errors.append(f"meta.count={meta.get('count')} 与评测集题数 {len(items)} 不一致")
    if meta.get("eval_version") != EVAL_VERSION:
        errors.append(f"meta.eval_version 不是 {EVAL_VERSION}")
    if meta.get("suite") != SUITE:
        errors.append(f"meta.suite 不是 {SUITE}")
    if meta.get("dataset_version") != manifest.get("dataset_version"):
        errors.append("meta.dataset_version 与 ads_manifest 不一致")
    if meta.get("batch_id") != manifest.get("batch_id"):
        errors.append("meta.batch_id 与 ads_manifest 不一致")
    if meta.get("rule_version") != manifest.get("rule_version"):
        errors.append("meta.rule_version 与 ads_manifest 不一致")

    tables_meta = _table_index(manifest)
    dict_tables = dictionary.get("tables", {})
    if meta.get("scope_boundary") != build_meta(items, eval_bytes, manifest, dictionary,
                                                Path(manifest_path), Path(dictionary_path)).get("scope_boundary"):
        errors.append("meta.scope_boundary 与 ads_manifest/ads_dictionary 不一致")

    seen_ids: set[str] = set()
    counts_table: Counter = Counter()
    counts_qt: Counter = Counter()
    counts_tt: Counter = Counter()
    meta_items = {x.get("id"): x for x in meta.get("items", []) if isinstance(x, dict)}

    own_conn = False
    if conn is None:
        try:
            conn = connect_db()
            own_conn = True
        except Exception as exc:  # noqa: BLE001
            errors.append(f"MySQL 连接失败，无法复算 truth: {type(exc).__name__}: {exc}")
            conn = None
    try:
        for item in items:
            iid = str(item.get("id", "<missing-id>"))
            item_errors: list[str] = []
            if iid in seen_ids:
                item_errors.append("id 重复")
            seen_ids.add(iid)
            for field in REQUIRED_ITEM_FIELDS:
                if field not in item:
                    item_errors.append(f"缺少必需字段 {field}")
            if item.get("suite") != SUITE:
                item_errors.append(f"suite 不是 {SUITE}")
            if item.get("eval_version") != EVAL_VERSION:
                item_errors.append(f"eval_version 不是 {EVAL_VERSION}")
            if item.get("truth_type") not in TRUTH_TYPES:
                item_errors.append(f"truth_type 非法: {item.get('truth_type')!r}")
            if item.get("query_type") not in QUERY_TYPES:
                item_errors.append(f"query_type 非法: {item.get('query_type')!r}")
            if not str(item.get("question", "")).strip():
                item_errors.append("question 为空")
            if not str(item.get("notes", "")).strip():
                item_errors.append("notes 为空")
            if not str(item.get("rubric", "")).strip():
                item_errors.append("rubric 为空")
            table = item.get("ads_table")
            if table not in ALLOWED_TABLES:
                item_errors.append(f"ads_table 非公开 ADS 表: {table!r}")
            else:
                counts_table[table] += 1
                if table not in tables_meta:
                    item_errors.append(f"ads_table 不在 ads_manifest: {table}")
                else:
                    mt = tables_meta[table]
                    for key in ("scope", "batch_id", "dataset_version", "rule_version"):
                        if item.get(key) != mt.get(key):
                            item_errors.append(f"{key}={item.get(key)!r} 与 ads_manifest({mt.get(key)!r}) 不一致")
                if table not in dict_tables:
                    item_errors.append(f"ads_table 不在 ads_dictionary: {table}")
                elif item.get("source_dataset") != dict_tables[table].get("source_dataset"):
                    item_errors.append(
                        f"source_dataset={item.get('source_dataset')!r} 与 ads_dictionary"
                        f"({dict_tables[table].get('source_dataset')!r}) 不一致"
                    )
            qt = item.get("query_type")
            if qt in QUERY_TYPES:
                counts_qt[qt] += 1
            tt = item.get("truth_type")
            if tt in TRUTH_TYPES:
                counts_tt[tt] += 1
            sql = str(item.get("sql", ""))
            sql_errors = validate_sql_safety(sql)
            if sql_errors:
                item_errors.extend(sql_errors)
            elif table and table not in sql:
                item_errors.append("SQL 未引用 ads_table 指定的表")
            if "{" in str(item.get("question", "")) or "}" in str(item.get("question", "")):
                item_errors.append("question 含未展开占位符")

            truth_ok = False
            truth_db = None
            if not sql_errors and conn is not None:
                try:
                    rows = execute_sql(conn, sql)
                    truth_db = compute_truth_from_rows(rows, item.get("truth_type", "text"))
                    if not truth_equal(truth_db, item.get("truth")):
                        item_errors.append(
                            f"truth 复算不一致: db={truth_db!r} saved={item.get('truth')!r}"
                        )
                    else:
                        truth_ok = True
                        report["truth_verified"] += 1
                except Exception as exc:  # noqa: BLE001
                    item_errors.append(f"SQL 执行/复算失败: {type(exc).__name__}: {exc}")
            elif conn is None:
                item_errors.append("无法连接 MySQL，truth 未复算")

            # 与 meta.items 摘要一致
            mrow = meta_items.get(iid)
            if mrow is None:
                item_errors.append("meta.items 缺少该题")
            else:
                for key in ("ads_table", "source_dataset", "scope", "query_type", "truth_type", "truth"):
                    if canonical_json(mrow.get(key)) != canonical_json(item.get(key)):
                        item_errors.append(f"meta.items.{key} 与题目不一致")

            for e in item_errors:
                errors.append(f"{iid}: {e}")
            report["items"].append({
                "id": iid,
                "ads_table": table,
                "truth_type": item.get("truth_type"),
                "truth_saved": item.get("truth"),
                "truth_db": truth_db,
                "truth_ok": truth_ok,
                "ok": not item_errors,
                "errors": item_errors,
            })
    finally:
        if own_conn and conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    report["counts_by_ads_table"] = dict(counts_table)
    report["counts_by_query_type"] = dict(counts_qt)
    report["counts_by_truth_type"] = dict(counts_tt)
    report["tables_covered"] = sorted(counts_table)
    if set(counts_table) != set(ALLOWED_TABLES):
        errors.append(f"5 张 ADS 表未全部覆盖: covered={sorted(counts_table)}")
    if meta.get("counts_by_ads_table") != dict(counts_table):
        errors.append("meta.counts_by_ads_table 与题目统计不一致")
    if meta.get("counts_by_query_type") != dict(counts_qt):
        errors.append("meta.counts_by_query_type 与题目统计不一致")
    if meta.get("counts_by_truth_type") != dict(counts_tt):
        errors.append("meta.counts_by_truth_type 与题目统计不一致")

    report["ok"] = not errors and report["truth_verified"] == len(items)
    return report


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="公开 ADS 确定性问答评测集构建/校验（无 LLM）")
    parser.add_argument("--check", action="store_true", help="只读校验已保存评测集（字段/sha256/MySQL 真值复算）")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出结果")
    parser.add_argument("--out-dir", default=str(OUT_DIR), help="构建输出目录")
    parser.add_argument("--eval-set", default=str(DEFAULT_EVAL), help="待校验评测集 JSONL")
    parser.add_argument("--meta", default=str(DEFAULT_META), help="待校验 meta JSON")
    parser.add_argument("--manifest", default=str(DEFAULT_MANIFEST), help="ads_manifest.json")
    parser.add_argument("--dictionary", default=str(DEFAULT_DICTIONARY), help="ads_dictionary.json")
    parser.add_argument("--report", default=None, help="把校验/构建结果 JSON 写入指定路径")
    args = parser.parse_args(argv)

    if args.check:
        report = verify_eval(Path(args.eval_set), Path(args.meta), Path(args.manifest), Path(args.dictionary))
        if args.report:
            rp = Path(args.report)
            rp.parent.mkdir(parents=True, exist_ok=True)
            rp.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            status = "PASS" if report["ok"] else "FAIL"
            print(
                f"[public_ads_eval] {status} count={report['count']} "
                f"truth_verified={report['truth_verified']} tables={report['counts_by_ads_table']} "
                f"sha256={report['sha256']}"
            )
            for e in report["errors"][:30]:
                print(f"  ! {e}")
            if args.report:
                print(f"report={args.report}")
        return 0 if report["ok"] else 1

    try:
        result = build_eval(out_dir=Path(args.out_dir), manifest_path=Path(args.manifest),
                            dictionary_path=Path(args.dictionary))
    except Exception as exc:  # noqa: BLE001
        if args.json:
            print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False, indent=2))
        else:
            print(f"[public_ads_eval] 构建失败: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    # 构建后立即校验（复用同一批文件）
    report = verify_eval(Path(result["eval_path"]), Path(result["meta_path"]),
                         Path(args.manifest), Path(args.dictionary))
    result["verify"] = report
    result["ok"] = bool(report["ok"])
    if args.report:
        rp = Path(args.report)
        rp.parent.mkdir(parents=True, exist_ok=True)
        rp.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(
            f"[public_ads_eval] 已生成 count={result['count']} sha256={result['sha256']} "
            f"tables={result['counts_by_ads_table']} truth_types={result['counts_by_truth_type']}"
        )
        print(f"eval={result['eval_path']}")
        print(f"meta={result['meta_path']}")
        print(f"verify={'PASS' if report['ok'] else 'FAIL'} truth_verified={report['truth_verified']}")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
