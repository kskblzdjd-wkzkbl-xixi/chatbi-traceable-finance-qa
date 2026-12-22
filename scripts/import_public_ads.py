#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""公开数据 ADS 问答小表 → MySQL 导入与对账（默认 dry-run）。

做了什么：
  1) 读取仓库外 warehouse/catalog.json 与 warehouse/ads/*.csv（5 张 ADS 表）；
  2) 校验 CSV 表头、行数、sha256 与 catalog 一致，并做 DWS ↔ ADS 对账；
  3) 默认 dry-run 只打印计划，不连 MySQL、不写 manifest；
  4) --apply 时：
     - 只执行 sql/public_ads_tables.sql 中的 CREATE TABLE IF NOT EXISTS（5 张 pub_* 表）；
     - 逐表 DELETE 本次表 + 分块 INSERT（单事务提交，重复执行幂等，不动任何老表）；
     - 导入后查 MySQL 行数/金额/计数汇总与 ADS 对账；
     - 写 knowledge_assets/public_ads/ads_manifest.json、ads_dictionary.json，
       追加 knowledge_assets/pipeline/public_ads_history.jsonl。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
for _p in (str(ROOT), str(SCRIPT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from build_public_warehouse import (  # noqa: E402
    ADS_MAX_ROWS,
    ADS_TABLES,
    DATASET_VERSION,
    DEFAULT_PUBLIC_DATA_DIR,
    RULE_VERSION,
    utc_now,
    write_json,
)

DEFAULT_WAREHOUSE = DEFAULT_PUBLIC_DATA_DIR / "warehouse"
DEFAULT_CATALOG = DEFAULT_WAREHOUSE / "catalog.json"
DEFAULT_DDL = ROOT / "sql" / "public_ads_tables.sql"
DEFAULT_MANIFEST = ROOT / "knowledge_assets" / "public_ads" / "ads_manifest.json"
DEFAULT_DICTIONARY = ROOT / "knowledge_assets" / "public_ads" / "ads_dictionary.json"
DEFAULT_HISTORY = ROOT / "knowledge_assets" / "pipeline" / "public_ads_history.jsonl"
ALLOWED_TABLES = set(ADS_TABLES)


# ---------------------------------------------------------------------------
# 字段中文口径（ads_dictionary.json 使用）
# ---------------------------------------------------------------------------
FIELD_DOCS = {
    "awarding_agency_code": {"cn": "授标机构代码", "unit": "—", "description": "USAspending awarding_agency_code；缺失记 '(missing)'"},
    "awarding_agency_name": {"cn": "授标机构名称", "unit": "—", "description": "USAspending awarding_agency_name；缺失记 '(missing)'"},
    "naics_code": {"cn": "NAICS 行业代码", "unit": "—", "description": "北美行业分类代码 naics_code；缺失记 '(missing)'"},
    "naics_description": {"cn": "NAICS 行业描述", "unit": "—", "description": "源数据 naics_description 英文描述，未翻译"},
    "recipient_state_code": {"cn": "受援州/地区代码", "unit": "—", "description": "USAspending recipient_state_code；缺失记 '(missing)'"},
    "fiscal_year": {"cn": "财年", "unit": "年", "description": "美国联邦财年 FY（合同按 action_date_fiscal_year，10-12 月计入下一财年）；SEC 按申报财年；-1 表示缺失"},
    "transaction_count": {"cn": "交易笔数", "unit": "笔", "description": "聚合组内交易记录数 COUNT(*)"},
    "award_count": {"cn": "合同/奖励数", "unit": "个", "description": "聚合组内 COUNT(DISTINCT award_key)，空值不计"},
    "recipient_count": {"cn": "受援方数", "unit": "个", "description": "聚合组内 COUNT(DISTINCT recipient_uei)，空白/脱敏 UEI 不计"},
    "obligation_sum": {"cn": "联邦义务金额合计", "unit": "USD", "description": "federal_action_obligation 合计（可加总，含负值冲销/降义务）"},
    "obligation_avg": {"cn": "单笔联邦义务金额均值", "unit": "USD", "description": "federal_action_obligation 平均值（含 0 值/负值交易）"},
    "obligation_max": {"cn": "单笔联邦义务金额最大值", "unit": "USD", "description": "federal_action_obligation 最大值"},
    "tag": {"cn": "XBRL 科目 tag", "unit": "—", "description": "SEC FSDS num.txt 的 tag 科目名；缺失记 '(missing)'"},
    "uom": {"cn": "计量单位", "unit": "—", "description": "SEC 计量单位 uom（USD/SHARES/PURE 等）；不同 uom 不可直接相加或比较"},
    "company_count": {"cn": "公司数", "unit": "家", "description": "COUNT(DISTINCT cik)，空值不计"},
    "fact_count": {"cn": "事实条数", "unit": "条", "description": "SEC FSDS 清洗后 num 事实行数 COUNT(*)"},
    "value_sum": {"cn": "数值合计", "unit": "由 uom 决定（USD 行才是美元）", "description": "同一 tag+财年+uom 组内 value 合计；非 USD 单位不是美元，不可跨 uom 加总"},
    "value_avg": {"cn": "数值均值", "unit": "由 uom 决定（USD 行才是美元）", "description": "同一 tag+财年+uom 组内 value 均值"},
}

TABLE_FIELD_OVERRIDES = {
    "pub_assistance_agency_year_tb": {
        "awarding_agency_name": {"cn": "援助机构名称", "unit": "—", "description": "USAspending 援助数据 awarding_agency_name；clean 抽样无 awarding_agency_code，故未建代码列"},
        "obligation_sum": {"cn": "联邦援助义务金额合计", "unit": "USD", "description": "federal_action_obligation 合计（援助资金义务，不是合同额；USD）"},
        "recipient_count": {"cn": "受援方数", "unit": "个", "description": "COUNT(DISTINCT recipient_uei)，空白/脱敏 UEI 不计"},
    },
}

TABLE_BOUNDARIES = {
    "pub_contract_agency_year_tb": (
        "来源 USAspending Contracts Delta 20261216 全量合同交易 3,671,500 行，剔除 correction_delete_ind='D' 的 27,296 行作废行后"
        "按 3,644,204 行有效交易聚合（scope=full）。金额口径 USD federal_action_obligation；不是中国企业合同/付款台账，不能冒充客户内部数据。"
    ),
    "pub_contract_naics_year_tb": (
        "来源 USAspending Contracts Delta 20261216 全量有效合同交易（3,644,204 行）按 NAICS×财年聚合（scope=full）；"
        "金额 USD federal_action_obligation；截断/覆盖情况见 selection 与 manifest reconciliation。"
    ),
    "pub_contract_state_year_tb": (
        "来源 USAspending Contracts Delta 20261216 全量有效合同交易（3,644,204 行）按受援州×财年聚合（scope=full，全量 1,689 行）；"
        "金额 USD federal_action_obligation；state 缺失归入 '(missing)'。"
    ),
    "pub_fsds_tag_year_tb": (
        "来源 SEC EDGAR FSDS 既有 Spark 8-ZIP 抽样产物：num 抽样 800,000 行清洗后 661,937 条事实（scope=sample_8zips，不是 71 个季度 ZIP 全量）；"
        "按 tag×财年×uom 聚合；value_sum/value_avg 单位由 uom 决定（仅 uom=USD 是美元，不可跨 uom 加总）；"
        "规则预标注非人工金标；截断/覆盖情况见 selection 与 manifest reconciliation。"
    ),
    "pub_assistance_agency_year_tb": (
        "来源 USAspending 援助数据在 clean_samples.jsonl.gz 的 81,163 条 clean 抽样中的 usaspending_assistance 5,504 条"
        "（scope=clean_sample_81163，非全量 5,825,350 行援助数据，属于公开数据抽样）；"
        "clean 抽样不含 awarding_agency_code，未编造代码列；obligation_sum 为联邦援助义务金额 federal_action_obligation（USD），不是合同额；"
        "recipient_count 仅统计非空 UEI。"
    ),
}


# ---------------------------------------------------------------------------
# 通用/纯函数
# ---------------------------------------------------------------------------
def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def chunk_rows(rows: list, size: int = 1000) -> list[list]:
    if size <= 0:
        raise ValueError("chunk size 必须 > 0")
    return [rows[i:i + size] for i in range(0, len(rows), size)]


def _dtype_is_money(dtype: str) -> bool:
    return str(dtype or "").lower().startswith("decimal")


def _dtype_is_int(dtype: str) -> bool:
    return str(dtype or "").lower().startswith(("bigint", "int", "smallint", "tinyint"))


def load_ads_rows(csv_path: Path, columns: list[str], dtypes: dict) -> list[dict]:
    """读取 ADS CSV 并按 catalog dtypes 转为 Decimal/int/str；表头必须与 catalog 完全一致。"""
    csv_path = Path(csv_path)
    rows = []
    with open(csv_path, "r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        header = list(reader.fieldnames or [])
        if header != list(columns):
            raise ValueError(f"ADS CSV 表头不一致: {csv_path.name} header={header} expected={list(columns)}")
        for line_no, raw in enumerate(reader, start=2):
            row = {}
            for c in columns:
                v = raw.get(c)
                dt = (dtypes or {}).get(c, "string")
                if v is None or v == "":
                    row[c] = None
                    continue
                try:
                    if _dtype_is_money(dt):
                        row[c] = Decimal(v.strip()).quantize(Decimal("0.01"))
                    elif _dtype_is_int(dt):
                        row[c] = int(v.strip())
                    else:
                        row[c] = v
                except Exception as exc:
                    raise ValueError(f"{csv_path.name} 第 {line_no} 行字段 {c}={v!r} 解析失败: {exc}") from exc
            rows.append(row)
    return rows


def compute_ads_metrics(rows: list[dict], spec: dict) -> dict:
    out = {"row_count": len(rows)}
    for m in spec["money_columns"]:
        total = sum((r.get(m) if isinstance(r.get(m), Decimal) else Decimal(str(r.get(m) or 0)) for r in rows), Decimal("0"))
        out[m] = total.quantize(Decimal("0.01"))
    for c in spec["count_columns"]:
        out[c] = sum(int(r.get(c) or 0) for r in rows)
    return out


def _metrics_equal(a: dict, b: dict) -> bool:
    if set(a) != set(b):
        return False
    for k in a:
        if isinstance(a[k], Decimal) or isinstance(b[k], Decimal):
            if Decimal(str(a[k])).quantize(Decimal("0.01")) != Decimal(str(b[k])).quantize(Decimal("0.01")):
                return False
        else:
            if int(a[k]) != int(b[k]):
                return False
    return True


def normalize_metrics(raw: dict, spec: dict) -> dict:
    out = {"row_count": int(raw.get("row_count", 0))}
    for m in spec["money_columns"]:
        out[m] = Decimal(str(raw.get(m, 0) or 0)).quantize(Decimal("0.01"))
    for c in spec["count_columns"]:
        out[c] = int(raw.get(c, 0) or 0)
    return out


def validate_catalog_ads(catalog: dict, warehouse_dir: Path) -> dict:
    """校验 catalog 中 5 张 ADS 表与 CSV 文件：存在、表头、行数、sha256、指标。"""
    tables = catalog.get("tables") or {}
    out = {}
    for name, spec in ADS_TABLES.items():
        entry = tables.get(name)
        if not entry or entry.get("layer") != "ads":
            raise ValueError(f"catalog 缺少 ADS 表: {name}")
        csv_path = Path(entry.get("csv_path") or (Path(warehouse_dir) / "ads" / f"{name}.csv"))
        if not csv_path.exists():
            raise FileNotFoundError(f"ADS CSV 不存在: {csv_path}")
        columns = entry.get("columns") or spec["columns"]
        dtypes = entry.get("dtypes") or {}
        rows = load_ads_rows(csv_path, columns, dtypes)
        if len(rows) != int(entry.get("row_count", -1)):
            raise ValueError(f"{name} CSV 行数 {len(rows)} 与 catalog {entry.get('row_count')} 不一致")
        actual_sha = file_sha256(csv_path)
        if entry.get("csv_sha256") and actual_sha != entry["csv_sha256"]:
            raise ValueError(f"{name} CSV sha256 与 catalog 不一致（文件可能被改动）")
        metrics = compute_ads_metrics(rows, spec)
        stored_raw = (entry.get("reconciliation") or {}).get("ads_metrics")
        if stored_raw:
            stored = normalize_metrics(stored_raw, spec)
            if not _metrics_equal(metrics, stored):
                raise ValueError(f"{name} CSV 聚合指标与 catalog ads_metrics 不一致")
        out[name] = {
            "entry": entry,
            "spec": spec,
            "csv_path": csv_path,
            "rows": rows,
            "row_count": len(rows),
            "sha256": actual_sha,
            "metrics": metrics,
        }
    return out


# ---------------------------------------------------------------------------
# 对账纯函数
# ---------------------------------------------------------------------------
def reconcile_dws_vs_ads(table_name: str, entry: dict, metrics: dict, spec: dict | None = None) -> dict:
    """用 catalog 记录的 DWS 指标与当前 ADS CSV 实测指标对账。"""
    spec = spec or ADS_TABLES[table_name]
    recon = entry.get("reconciliation") or {}
    dws_raw = recon.get("dws_metrics")
    if not dws_raw:
        raise ValueError(f"{table_name} catalog 缺少 DWS 对账指标")
    dws = normalize_metrics(dws_raw, spec)
    ads = normalize_metrics(metrics, spec)
    stored_ads_raw = recon.get("ads_metrics")
    csv_matches = True
    if stored_ads_raw:
        csv_matches = _metrics_equal(ads, normalize_metrics(stored_ads_raw, spec))

    diffs = {}
    for k in dws:
        if isinstance(dws[k], Decimal):
            diffs[k] = str((ads[k] - dws[k]).quantize(Decimal("0.01")))
        else:
            diffs[k] = int(ads[k]) - int(dws[k])
    amount_col = spec["amount_column"]
    count_col = spec["count_column"]
    row_diff = ads["row_count"] - dws["row_count"]
    amount_diff = (ads[amount_col] - dws[amount_col]).quantize(Decimal("0.01"))
    count_diff = int(ads[count_col]) - int(dws[count_col])
    truncated = bool(entry.get("truncated") or recon.get("truncated"))
    documented_ok = bool(recon.get("ok", True))
    if truncated:
        ok = csv_matches and documented_ok and ads["row_count"] == min(dws["row_count"], ADS_MAX_ROWS)
        note = ("v1 截断表：ADS 为 DWS 按主指标排序后的前 10,000 行子集；行数/金额差异如实记录，"
                "ADS 指标必须与 catalog 记录一致。")
    else:
        ok = csv_matches and documented_ok and all(
            (Decimal(v) == 0 if isinstance(v, str) and "." in v else int(v) == 0) for v in diffs.values()
        )
        note = "ADS 与 DWS 行数、全部金额/计数汇总差异均为 0。"
    return {
        "table": table_name,
        "truncated": truncated,
        "dws_row_count": dws["row_count"],
        "ads_row_count": ads["row_count"],
        "row_count_diff": row_diff,
        "amount_column": amount_col,
        "dws_amount_sum": str(dws[amount_col]),
        "ads_amount_sum": str(ads[amount_col]),
        "amount_sum_diff": str(amount_diff),
        "count_column": count_col,
        "dws_count_sum": int(dws[count_col]),
        "ads_count_sum": int(ads[count_col]),
        "count_sum_diff": count_diff,
        "all_metric_diffs": diffs,
        "csv_matches_catalog": csv_matches,
        "selection": entry.get("selection"),
        "ok": bool(ok),
        "note": note,
    }


def fetch_mysql_metrics(conn, table: str, amount_col: str, count_col: str) -> dict:
    if table not in ALLOWED_TABLES:
        raise ValueError(f"不允许查询非公开 ADS 表: {table}")
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT COUNT(*), COALESCE(SUM(`{amount_col}`), 0), COALESCE(SUM(`{count_col}`), 0) FROM `{table}`"
        )
        row = cur.fetchone()
    return {
        "row_count": int(row[0]),
        "amount_sum": Decimal(str(row[1] if row[1] is not None else 0)).quantize(Decimal("0.01")),
        "count_sum": int(row[2] if row[2] is not None else 0),
    }


def reconcile_mysql_vs_ads(table_name: str, expected_metrics: dict, actual_metrics: dict) -> dict:
    spec = ADS_TABLES[table_name]
    amount_col = spec["amount_column"]
    count_col = spec["count_column"]
    exp_rows = int(expected_metrics["row_count"])
    exp_amt = Decimal(str(expected_metrics[amount_col])).quantize(Decimal("0.01"))
    exp_cnt = int(expected_metrics[count_col])
    act_rows = int(actual_metrics["row_count"])
    act_amt = Decimal(str(actual_metrics["amount_sum"])).quantize(Decimal("0.01"))
    act_cnt = int(actual_metrics["count_sum"])
    row_diff = act_rows - exp_rows
    amt_diff = (act_amt - exp_amt).quantize(Decimal("0.01"))
    cnt_diff = act_cnt - exp_cnt
    ok = row_diff == 0 and amt_diff == Decimal("0.00") and cnt_diff == 0
    return {
        "table": table_name,
        "mysql_row_count": act_rows,
        "expected_row_count": exp_rows,
        "row_count_diff": row_diff,
        "amount_column": amount_col,
        "mysql_amount_sum": str(act_amt),
        "expected_amount_sum": str(exp_amt),
        "amount_sum_diff": str(amt_diff),
        "count_column": count_col,
        "mysql_count_sum": act_cnt,
        "expected_count_sum": exp_cnt,
        "count_sum_diff": cnt_diff,
        "ok": bool(ok),
    }


# ---------------------------------------------------------------------------
# DDL 解析/校验
# ---------------------------------------------------------------------------
def split_sql_statements(sql_text: str) -> list[str]:
    lines = []
    for line in sql_text.splitlines():
        idx = line.find("--")
        if idx >= 0:
            line = line[:idx]
        lines.append(line)
    body = "\n".join(lines)
    return [s.strip() for s in body.split(";") if s.strip()]


def load_ddl_statements(sql_path: Path) -> list[str]:
    return split_sql_statements(Path(sql_path).read_text(encoding="utf-8"))


def validate_ddl(sql_text: str, expected_tables: set[str] | None = None) -> list[str]:
    """只允许 SET NAMES 与 CREATE TABLE IF NOT EXISTS；表集合必须等于 5 张 pub_* ADS 表。"""
    expected = set(expected_tables or ALLOWED_TABLES)
    stmts = split_sql_statements(sql_text)
    if not stmts:
        raise ValueError("DDL 为空")
    names = []
    for s in stmts:
        if re.match(r"^SET\s+NAMES\b", s, re.I):
            continue
        m = re.match(r"^CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+`?([A-Za-z0-9_]+)`?", s, re.I)
        if not m:
            raise ValueError(f"DDL 含非 CREATE TABLE IF NOT EXISTS 语句: {s[:100]}")
        names.append(m.group(1))
    if len(names) != len(set(names)):
        raise ValueError(f"DDL 存在重复表: {names}")
    if set(names) != expected:
        raise ValueError(f"DDL 表集合不匹配: got={sorted(names)} expected={sorted(expected)}")
    for kw in ("DROP TABLE", "TRUNCATE", "ALTER TABLE", "DELETE FROM", "REPLACE INTO"):
        if re.search(kw, sql_text, re.I):
            raise ValueError(f"DDL 含禁止语句: {kw}")
    return names


# ---------------------------------------------------------------------------
# MySQL 写入（每表先清空本次表再分块插入，单事务，幂等）
# ---------------------------------------------------------------------------
def build_insert_sql(table: str, columns: list[str]) -> str:
    if table not in ALLOWED_TABLES:
        raise ValueError(f"不允许写入非公开 ADS 表: {table}")
    col_sql = ", ".join(f"`{c}`" for c in columns)
    ph = ", ".join(["%s"] * len(columns))
    return f"INSERT INTO `{table}` ({col_sql}) VALUES ({ph})"


def row_values_for_insert(row: dict, columns: list[str], dtypes: dict) -> tuple:
    vals = []
    for c in columns:
        v = row.get(c)
        dt = (dtypes or {}).get(c, "string")
        if v is None or v == "":
            vals.append(None)
        elif _dtype_is_money(dt):
            vals.append(v if isinstance(v, Decimal) else Decimal(str(v)))
        elif _dtype_is_int(dt):
            vals.append(int(v))
        else:
            vals.append(str(v))
    return tuple(vals)


def sync_table_rows(conn, table: str, columns: list[str], rows: list[dict], dtypes: dict,
                    chunk_size: int = 1000) -> int:
    """清空本次表并插入当前 ADS 行；不 commit（由调用方统一事务提交）。"""
    if table not in ALLOWED_TABLES:
        raise ValueError(f"不允许写入非公开 ADS 表: {table}")
    sql = build_insert_sql(table, columns)
    inserted = 0
    with conn.cursor() as cur:
        cur.execute(f"DELETE FROM `{table}`")
        for chunk in chunk_rows(rows, chunk_size):
            params = [row_values_for_insert(r, columns, dtypes) for r in chunk]
            cur.executemany(sql, params)
            inserted += len(params)
    return inserted


# ---------------------------------------------------------------------------
# manifest / dictionary 构建
# ---------------------------------------------------------------------------
def _field_doc(table_name: str, col: str, entry: dict) -> dict:
    override = (TABLE_FIELD_OVERRIDES.get(table_name) or {}).get(col)
    doc = dict(override or FIELD_DOCS.get(col) or {"cn": col, "unit": "—", "description": ""})
    doc["type"] = (entry.get("dtypes") or {}).get(col, "string")
    doc["is_key"] = col in (entry.get("key_columns") or [])
    doc["is_metric"] = col in (entry.get("money_columns") or []) + (entry.get("count_columns") or [])
    return doc


def _amount_unit(table_name: str) -> str:
    if table_name == "pub_fsds_tag_year_tb":
        return "由 uom 列决定：uom=USD 行为美元，其他单位（SHARES/PURE 等）不是美元，不可跨 uom 加总"
    if table_name == "pub_assistance_agency_year_tb":
        return "USD（federal_action_obligation 援助义务金额，不是合同额）"
    return "USD（federal_action_obligation）"


def _boundary(table_name: str, entry: dict) -> str:
    base = TABLE_BOUNDARIES.get(table_name, "")
    base += f" DWS 全量 {entry.get('dws_row_count', entry.get('row_count')):,} 行，ADS {entry.get('row_count'):,} 行。"
    if entry.get("truncated"):
        base += f" ADS v1 截断：{entry.get('selection')}"
    return base


def build_dictionary(catalog: dict, generated_at: str) -> dict:
    tables = catalog.get("tables") or {}
    out_tables = {}
    for name, spec in ADS_TABLES.items():
        entry = tables.get(name)
        if not entry:
            raise ValueError(f"catalog 缺少 ADS 表: {name}")
        fields = {}
        for c in entry.get("columns") or spec["columns"]:
            fields[c] = _field_doc(name, c, entry)
        out_tables[name] = {
            "table": name,
            "cn_name": entry.get("cn_name"),
            "grain": entry.get("grain"),
            "source_table": spec["dws_table"],
            "source_dataset": entry.get("source_dataset") or spec["source_dataset"],
            "source": entry.get("source"),
            "scope": entry.get("scope"),
            "batch_id": entry.get("batch_id"),
            "rule_version": entry.get("rule_version"),
            "dataset_version": catalog.get("dataset_version"),
            "row_count": entry.get("row_count"),
            "dws_row_count": entry.get("dws_row_count"),
            "truncated": bool(entry.get("truncated")),
            "selection": entry.get("selection"),
            "decimals": 2,
            "amount_unit": _amount_unit(name),
            "boundary": _boundary(name, entry),
            "fields": fields,
        }
    return {
        "schema_version": "public-ads-dictionary-v1",
        "dataset_version": catalog.get("dataset_version"),
        "batch_id": catalog.get("batch_id"),
        "rule_version": catalog.get("rule_version"),
        "generated_at": generated_at,
        "notes": [
            "全部为单位公开数据的 ADS 问答小表，不是客户/企业内部经营数据。",
            "金额列统一 DECIMAL(18,2)；单位与样本边界见每张表 amount_unit / boundary。",
        ],
        "tables": out_tables,
    }


def build_manifest(catalog: dict, catalog_path: Path, table_infos: dict, dws_vs_ads: dict,
                   ads_vs_mysql: dict | None, generated_at: str, database_name: str = "") -> dict:
    entry_tables = catalog.get("tables") or {}
    tables_list = []
    row_counts = {}
    sha_index = {}
    for name, spec in ADS_TABLES.items():
        entry = entry_tables.get(name)
        if not entry:
            raise ValueError(f"catalog 缺少 ADS 表: {name}")
        info = table_infos[name]
        row_counts[name] = info["row_count"]
        sha_index[name] = info["sha256"]
        tables_list.append({
            "table": name,
            "cn_name": entry.get("cn_name"),
            "dws_table": spec["dws_table"],
            "decimals": 2,
            "row_count": info["row_count"],
            "dws_row_count": entry.get("dws_row_count", entry.get("row_count")),
            "scope": entry.get("scope"),
            "batch_id": entry.get("batch_id"),
            "rule_version": entry.get("rule_version"),
            "dataset_version": catalog.get("dataset_version"),
            "generated_at": generated_at,
            "sha256": info["sha256"],
            "csv_path": str(info["csv_path"]),
            "parquet_path": entry.get("parquet_path"),
            "columns": entry.get("columns") or spec["columns"],
            "dtypes": entry.get("dtypes") or {},
            "money_columns": spec["money_columns"],
            "count_columns": spec["count_columns"],
            "truncated": bool(entry.get("truncated")),
            "selection": entry.get("selection"),
            "source": entry.get("source"),
            "reconciliation": dws_vs_ads[name],
        })
    mysql_ok = True if ads_vs_mysql is None else all(v.get("ok") for v in ads_vs_mysql.values())
    dws_ok = all(v.get("ok") for v in dws_vs_ads.values())
    recon_ok = bool(dws_ok and mysql_ok)
    return {
        "schema_version": "public-ads-manifest-v1",
        "dataset_version": catalog.get("dataset_version"),
        "batch_id": catalog.get("batch_id"),
        "rule_version": catalog.get("rule_version"),
        "build_scope": catalog.get("build_scope"),
        "ads_max_rows": catalog.get("ads_max_rows", ADS_MAX_ROWS),
        "decimals": 2,
        "generated_at": generated_at,
        "warehouse_catalog": str(catalog_path),
        "warehouse_dir": catalog.get("warehouse_dir"),
        "mysql_database": database_name,
        "row_counts": row_counts,
        "table_sha256": sha_index,
        "tables": tables_list,
        "reconciliation": {
            "dws_vs_ads": dws_vs_ads,
            "ads_vs_mysql": ads_vs_mysql or {},
            "ok": recon_ok,
            "notes": [
                "DWS↔ADS：未截断表要求行数与全部金额/计数汇总差异为 0；v1 截断表如实记录行数/金额差异，并校验 ADS 指标与 catalog 一致。",
                "ADS↔MySQL：导入后逐表 COUNT(*)、SUM(金额列)、SUM(计数列) 必须与 ADS CSV 完全一致。",
            ],
        },
    }


def append_history(history_path: Path, manifest: dict, dictionary_path: Path, manifest_path: Path) -> None:
    history_path = Path(history_path)
    history_path.parent.mkdir(parents=True, exist_ok=True)
    rec = {
        "ts": manifest.get("generated_at"),
        "batch_id": manifest.get("batch_id"),
        "rule_version": manifest.get("rule_version"),
        "dataset_version": manifest.get("dataset_version"),
        "scope": manifest.get("build_scope"),
        "row_counts": manifest.get("row_counts"),
        "reconciliation_ok": (manifest.get("reconciliation") or {}).get("ok"),
        "manifest": str(manifest_path),
        "dictionary": str(dictionary_path),
        "mysql_database": manifest.get("mysql_database"),
    }
    with open(history_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description="公开数据 ADS 小表导入 MySQL 并对账（默认 dry-run）")
    ap.add_argument("--apply", action="store_true", help="真正建表 + 清空本次 5 表 + 分块导入 + 写 manifest/dictionary/history")
    ap.add_argument("--catalog", default=str(DEFAULT_CATALOG))
    ap.add_argument("--ddl", default=str(DEFAULT_DDL))
    ap.add_argument("--manifest-out", default=str(DEFAULT_MANIFEST))
    ap.add_argument("--dictionary-out", default=str(DEFAULT_DICTIONARY))
    ap.add_argument("--history-path", default=str(DEFAULT_HISTORY))
    ap.add_argument("--chunk-size", type=int, default=1000)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    catalog_path = Path(args.catalog)
    if not catalog_path.exists():
        print(json.dumps({"ok": False, "error": f"catalog 不存在: {catalog_path}（先运行构建脚本）"}, ensure_ascii=False))
        return 1
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    warehouse_dir = Path(catalog.get("warehouse_dir") or catalog_path.parent)

    try:
        table_infos = validate_catalog_ads(catalog, warehouse_dir)
        dws_vs_ads = {
            name: reconcile_dws_vs_ads(name, catalog["tables"][name], table_infos[name]["metrics"], ADS_TABLES[name])
            for name in ADS_TABLES
        }
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
        return 1

    if not args.apply:
        result = {
            "mode": "dry_run",
            "catalog": str(catalog_path),
            "batch_id": catalog.get("batch_id"),
            "rule_version": catalog.get("rule_version"),
            "dataset_version": catalog.get("dataset_version"),
            "row_counts": {k: v["row_count"] for k, v in table_infos.items()},
            "table_sha256": {k: v["sha256"] for k, v in table_infos.items()},
            "dws_vs_ads": dws_vs_ads,
            "planned": [
                {"table": name, "rows": table_infos[name]["row_count"], "columns": catalog["tables"][name]["columns"]}
                for name in ADS_TABLES
            ],
            "ok": all(v["ok"] for v in dws_vs_ads.values()),
            "note": "dry-run：未连接 MySQL、未建表、未写 manifest/dictionary/history；--apply 才执行。",
        }
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        else:
            print(f"[import_public_ads] mode=dry_run batch_id={result['batch_id']} scope={catalog.get('build_scope')}")
            for name in ADS_TABLES:
                print(f"  - {name}: rows={table_infos[name]['row_count']:,} recon_ok={dws_vs_ads[name]['ok']} "
                      f"truncated={dws_vs_ads[name]['truncated']}")
            print("- dry-run 未写 MySQL；使用 --apply 建表并幂等导入")
        return 0 if result["ok"] else 1

    # ---- apply ----
    ddl_path = Path(args.ddl)
    if not ddl_path.exists():
        print(json.dumps({"ok": False, "error": f"DDL 不存在: {ddl_path}"}, ensure_ascii=False))
        return 1
    ddl_text = ddl_path.read_text(encoding="utf-8")
    try:
        validate_ddl(ddl_text)
        ddl_statements = load_ddl_statements(ddl_path)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"DDL 校验失败: {exc}"}, ensure_ascii=False))
        return 1

    try:
        import pymysql
        from settings import DB
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"无法加载 MySQL 配置/pymysql: {exc}"}, ensure_ascii=False))
        return 1

    conn = None
    mysql_vs_ads = {}
    try:
        conn = pymysql.connect(**DB)
        with conn.cursor() as cur:
            for stmt in ddl_statements:
                cur.execute(stmt)
        try:
            for name in ADS_TABLES:
                entry = catalog["tables"][name]
                info = table_infos[name]
                sync_table_rows(conn, name, entry["columns"], info["rows"], entry.get("dtypes") or {},
                                chunk_size=args.chunk_size)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        for name in ADS_TABLES:
            spec = ADS_TABLES[name]
            actual = fetch_mysql_metrics(conn, name, spec["amount_column"], spec["count_column"])
            mysql_vs_ads[name] = reconcile_mysql_vs_ads(name, table_infos[name]["metrics"], actual)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"MySQL 导入失败: {type(exc).__name__}: {exc}"}, ensure_ascii=False))
        return 1
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    generated_at = utc_now()
    manifest = build_manifest(
        catalog, catalog_path, table_infos, dws_vs_ads, mysql_vs_ads, generated_at,
        database_name=str(DB.get("database", "")),
    )
    dictionary = build_dictionary(catalog, generated_at)
    manifest_path = Path(args.manifest_out)
    dictionary_path = Path(args.dictionary_out)
    write_json(manifest_path, manifest)
    write_json(dictionary_path, dictionary)
    append_history(Path(args.history_path), manifest, dictionary_path, manifest_path)

    result = {
        "mode": "apply",
        "ok": manifest["reconciliation"]["ok"],
        "batch_id": manifest["batch_id"],
        "rule_version": manifest["rule_version"],
        "dataset_version": manifest["dataset_version"],
        "row_counts": manifest["row_counts"],
        "manifest": str(manifest_path),
        "dictionary": str(dictionary_path),
        "history": str(Path(args.history_path)),
        "dws_vs_ads_ok": all(v["ok"] for v in dws_vs_ads.values()),
        "ads_vs_mysql_ok": all(v["ok"] for v in mysql_vs_ads.values()),
        "dws_vs_ads": dws_vs_ads,
        "ads_vs_mysql": mysql_vs_ads,
    }
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    else:
        print(f"[import_public_ads] mode=apply batch_id={result['batch_id']} ok={result['ok']}")
        for name in ADS_TABLES:
            print(f"  - {name}: rows={manifest['row_counts'][name]:,} "
                  f"dws_ads_ok={dws_vs_ads[name]['ok']} mysql_ok={mysql_vs_ads[name]['ok']} "
                  f"mysql_row_diff={mysql_vs_ads[name]['row_count_diff']} mysql_amt_diff={mysql_vs_ads[name]['amount_sum_diff']}")
        print(f"- manifest: {manifest_path}")
        print(f"- dictionary: {dictionary_path}")
        print(f"- history: {args.history_path}")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
