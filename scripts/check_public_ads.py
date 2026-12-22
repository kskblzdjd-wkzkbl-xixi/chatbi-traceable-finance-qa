#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""公开数据 ADS 资产/MySQL 校验脚本。

离线模式（默认，不依赖 MySQL / Spark / 网络）：
  - 校验 ads_manifest.json 结构、5 张表、row_count、sha256、金额 decimals；
  - 校验 5 张 ADS CSV 存在、表头一致、行数一致、sha256 一致、聚合指标一致；
  - 校验 ads_dictionary.json 覆盖 5 张表全部字段，且含中文口径/单位/样本边界；
  - 校验 sql/public_ads_tables.sql 只含 5 张表的 CREATE TABLE IF NOT EXISTS；
  - 若 warehouse/catalog.json 存在，校验 catalog 与 manifest 的 batch/行数/sha 对齐。

可选 DB 模式（--with-db）：
  - 校验 MySQL 中 5 张 pub_* 表存在、列齐全、行数/金额汇总与 manifest 一致。
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from decimal import Decimal
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
for _p in (str(ROOT), str(SCRIPT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from build_public_warehouse import ADS_MAX_ROWS, ADS_TABLES  # noqa: E402
from import_public_ads import (  # noqa: E402
    DEFAULT_DDL,
    DEFAULT_DICTIONARY,
    DEFAULT_HISTORY,
    DEFAULT_MANIFEST,
    compute_ads_metrics,
    file_sha256,
    load_ads_rows,
    validate_ddl,
)

EXPECTED_TABLES = list(ADS_TABLES.keys())
REQUIRED_MANIFEST_TABLE_KEYS = (
    "table", "decimals", "row_count", "scope", "batch_id", "rule_version",
    "dataset_version", "sha256", "generated_at", "columns",
)


def _metrics_equal(a: dict, b: dict) -> bool:
    if set(a) != set(b):
        return False
    for k in a:
        av, bv = a[k], b[k]
        if isinstance(av, Decimal) or isinstance(bv, Decimal):
            if Decimal(str(av)).quantize(Decimal("0.01")) != Decimal(str(bv)).quantize(Decimal("0.01")):
                return False
        else:
            if int(av) != int(bv):
                return False
    return True


def check_manifest_structure(manifest: dict) -> list[str]:
    errors = []
    if manifest.get("schema_version") != "public-ads-manifest-v1":
        errors.append(f"manifest schema_version 非 public-ads-manifest-v1: {manifest.get('schema_version')}")
    for k in ("dataset_version", "batch_id", "rule_version", "generated_at"):
        if not manifest.get(k):
            errors.append(f"manifest 缺少 {k}")
    if manifest.get("decimals") != 2:
        errors.append(f"manifest decimals 应为 2，实际 {manifest.get('decimals')}")
    tables = manifest.get("tables")
    if not isinstance(tables, list) or not tables:
        errors.append("manifest tables 必须为非空列表")
        return errors
    names = [t.get("table") for t in tables]
    if set(names) != set(EXPECTED_TABLES) or len(names) != len(EXPECTED_TABLES):
        errors.append(f"manifest 表集合不匹配: {names}")
    row_counts = manifest.get("row_counts") or {}
    for t in tables:
        name = t.get("table", "?")
        for k in REQUIRED_MANIFEST_TABLE_KEYS:
            if k not in t or t[k] in (None, ""):
                errors.append(f"{name} 缺少 manifest 字段 {k}")
        if t.get("decimals") != 2:
            errors.append(f"{name} decimals 应为 2")
        for k in ("batch_id", "rule_version", "dataset_version"):
            if t.get(k) != manifest.get(k):
                errors.append(f"{name}.{k} 与 manifest 顶层不一致")
        sha = str(t.get("sha256", ""))
        if len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha.lower()):
            errors.append(f"{name} sha256 非法: {sha!r}")
        rc = t.get("row_count")
        if not isinstance(rc, int) or rc < 0:
            errors.append(f"{name} row_count 非法: {rc!r}")
        if row_counts.get(name) != rc:
            errors.append(f"{name} row_count 与 row_counts 映射不一致")
        if manifest.get("build_scope") == "v1" and isinstance(rc, int) and rc > ADS_MAX_ROWS:
            errors.append(f"{name} v1 行数 {rc} 超过 ADS_MAX_ROWS={ADS_MAX_ROWS}")
        cols = t.get("columns")
        if not isinstance(cols, list) or not cols:
            errors.append(f"{name} columns 为空")
        rec = t.get("reconciliation") or {}
        if not isinstance(rec, dict) or "ok" not in rec:
            errors.append(f"{name} 缺少 reconciliation")
    top_rec = manifest.get("reconciliation") or {}
    if "ok" not in top_rec:
        errors.append("manifest 顶层 reconciliation 缺少 ok")
    mysql_recon = top_rec.get("ads_vs_mysql") or {}
    for name in EXPECTED_TABLES:
        if name not in mysql_recon:
            errors.append(f"manifest reconciliation.ads_vs_mysql 缺少 {name}")
        elif not mysql_recon[name].get("ok"):
            errors.append(f"{name} MySQL 对账 ok=false")
    return errors


def check_dictionary_structure(manifest: dict, dictionary: dict) -> list[str]:
    errors = []
    if dictionary.get("schema_version") != "public-ads-dictionary-v1":
        errors.append(f"dictionary schema_version 非法: {dictionary.get('schema_version')}")
    tables = dictionary.get("tables")
    if not isinstance(tables, dict):
        return ["dictionary tables 必须为对象"]
    if set(tables) != set(EXPECTED_TABLES):
        errors.append(f"dictionary 表集合不匹配: {sorted(tables)}")
    m_by_name = {t["table"]: t for t in manifest.get("tables", []) if isinstance(t, dict)}
    for name in EXPECTED_TABLES:
        dt = tables.get(name)
        if not isinstance(dt, dict):
            errors.append(f"dictionary 缺少表 {name}")
            continue
        for k in ("cn_name", "grain", "source", "scope", "boundary", "amount_unit", "fields"):
            if not dt.get(k):
                errors.append(f"dictionary.{name} 缺少 {k}")
        fields = dt.get("fields") or {}
        expected_cols = (m_by_name.get(name) or {}).get("columns") or []
        if set(fields) != set(expected_cols):
            errors.append(f"dictionary.{name}.fields 与 manifest columns 不一致: "
                          f"{sorted(set(fields) ^ set(expected_cols))}")
        for col, doc in fields.items():
            for k in ("cn", "unit", "description"):
                if k not in doc:
                    errors.append(f"dictionary.{name}.{col} 缺少 {k}")
            if not doc.get("cn"):
                errors.append(f"dictionary.{name}.{col} 中文名为空")
        # 抽样/范围边界必须写明
        boundary = str(dt.get("boundary", ""))
        if len(boundary) < 20:
            errors.append(f"dictionary.{name}.boundary 过短")
        scope = dt.get("scope")
        if scope in ("sample_8zips", "clean_sample_81163") and "抽样" not in boundary and "sample" not in boundary:
            errors.append(f"dictionary.{name}.boundary 未说明抽样边界")
        if name.startswith("pub_contract") or name == "pub_assistance_agency_year_tb":
            if "USD" not in str(dt.get("amount_unit", "")):
                errors.append(f"dictionary.{name}.amount_unit 未标明 USD")
        if dt.get("scope") != (m_by_name.get(name) or {}).get("scope"):
            errors.append(f"dictionary.{name}.scope 与 manifest 不一致")
    return errors


def check_ads_files(manifest: dict, base_dir: Path | None = None) -> tuple[list[str], dict]:
    errors = []
    details = {}
    for t in manifest.get("tables", []):
        name = t.get("table")
        spec = ADS_TABLES.get(name)
        if not spec:
            continue
        csv_path = Path(t.get("csv_path") or "")
        if base_dir is not None and not csv_path.is_absolute():
            csv_path = base_dir / csv_path
        if not csv_path.exists():
            errors.append(f"{name} CSV 不存在: {csv_path}")
            continue
        try:
            rows = load_ads_rows(csv_path, t.get("columns") or [], t.get("dtypes") or {})
        except Exception as exc:
            errors.append(f"{name} CSV 解析失败: {exc}")
            continue
        if len(rows) != int(t.get("row_count", -1)):
            errors.append(f"{name} CSV 行数 {len(rows)} 与 manifest {t.get('row_count')} 不一致")
        actual_sha = file_sha256(csv_path)
        if actual_sha != t.get("sha256"):
            errors.append(f"{name} CSV sha256 与 manifest 不一致")
        metrics = compute_ads_metrics(rows, spec)
        rec = t.get("reconciliation") or {}
        expected = {
            "row_count": int(rec.get("ads_row_count", t.get("row_count", -1))),
        }
        for m in spec["money_columns"]:
            # dws_vs_ads 的 ads_metrics 不在 manifest 表项内，但下面从 manifest 顶层取
            expected[m] = None
        details[name] = {
            "csv_path": str(csv_path),
            "rows": len(rows),
            "sha256": actual_sha,
            "metrics": {k: (str(v) if isinstance(v, Decimal) else v) for k, v in metrics.items()},
        }
    # 与 manifest 顶层 dws_vs_ads 中的 ADS 实测汇总交叉校验
    dws_ads = ((manifest.get("reconciliation") or {}).get("dws_vs_ads") or {})
    from import_public_ads import normalize_metrics
    for name, info in details.items():
        spec = ADS_TABLES[name]
        rec = dws_ads.get(name) or {}
        actual = normalize_metrics(info["metrics"], spec)
        amount_col = spec["amount_column"]
        count_col = spec["count_column"]
        if rec.get("ads_row_count") is not None and int(rec["ads_row_count"]) != actual["row_count"]:
            errors.append(f"{name} CSV 行数与 manifest 对账 ads_row_count 不一致")
        if rec.get("ads_amount_sum") is not None and Decimal(str(rec["ads_amount_sum"])).quantize(Decimal("0.01")) != actual[amount_col]:
            errors.append(f"{name} CSV 金额汇总与 manifest ads_amount_sum 不一致")
        if rec.get("ads_count_sum") is not None and int(rec["ads_count_sum"]) != actual[count_col]:
            errors.append(f"{name} CSV 计数汇总与 manifest ads_count_sum 不一致")
        # 非截断表必须 row_count_diff=0 且 amount_sum_diff=0.00
        if not rec.get("truncated"):
            if rec.get("row_count_diff") not in (0, "0"):
                errors.append(f"{name} 非截断表 row_count_diff 非 0: {rec.get('row_count_diff')}")
            if str(rec.get("amount_sum_diff")) not in ("0.00", "0", "0.0"):
                errors.append(f"{name} 非截断表 amount_sum_diff 非 0: {rec.get('amount_sum_diff')}")
    return errors, details


def check_catalog_alignment(manifest: dict, catalog_path: Path | None) -> tuple[list[str], dict]:
    errors = []
    info = {"catalog_path": str(catalog_path) if catalog_path else None, "checked": False}
    if not catalog_path or not Path(catalog_path).exists():
        info["skipped"] = "catalog 不存在，跳过（离线仅校验 manifest/dictionary/CSV/DDL）"
        return errors, info
    try:
        catalog = json.loads(Path(catalog_path).read_text(encoding="utf-8"))
    except Exception as exc:
        return [f"catalog 读取失败: {exc}"], info
    info["checked"] = True
    if catalog.get("batch_id") != manifest.get("batch_id"):
        errors.append(f"catalog batch_id {catalog.get('batch_id')} != manifest {manifest.get('batch_id')}")
    if catalog.get("dataset_version") != manifest.get("dataset_version"):
        errors.append("catalog dataset_version 与 manifest 不一致")
    cat_tables = catalog.get("tables") or {}
    for t in manifest.get("tables", []):
        name = t.get("table")
        ce = cat_tables.get(name)
        if not ce:
            errors.append(f"catalog 缺少 {name}")
            continue
        if int(ce.get("row_count", -1)) != int(t.get("row_count", -1)):
            errors.append(f"{name} catalog 行数 {ce.get('row_count')} != manifest {t.get('row_count')}")
        if ce.get("csv_sha256") and ce.get("csv_sha256") != t.get("sha256"):
            errors.append(f"{name} catalog csv_sha256 与 manifest 不一致")
        if ce.get("scope") != t.get("scope"):
            errors.append(f"{name} catalog scope 与 manifest 不一致")
    return errors, info


def check_ddl_file(ddl_path: Path) -> tuple[list[str], dict]:
    errors = []
    info = {"ddl_path": str(ddl_path), "checked": False}
    if not Path(ddl_path).exists():
        return [f"DDL 文件不存在: {ddl_path}"], info
    text = Path(ddl_path).read_text(encoding="utf-8")
    try:
        names = validate_ddl(text)
        info["tables"] = names
        info["checked"] = True
    except Exception as exc:
        errors.append(f"DDL 校验失败: {exc}")
        return errors, info
    # 金额列必须 DECIMAL(18,2)
    money_count = sum(len(spec["money_columns"]) for spec in ADS_TABLES.values())
    if text.upper().count("DECIMAL(18,2)") < money_count:
        errors.append(f"DDL DECIMAL(18,2) 出现次数不足: {text.upper().count('DECIMAL(18,2)')} < {money_count}")
    for name, spec in ADS_TABLES.items():
        block = text[text.find(name):]
        block = block[:block.find(";")] if ";" in block else block
        if "PRIMARY KEY" not in block.upper():
            errors.append(f"DDL {name} 缺少 PRIMARY KEY")
        if "UNIQUE KEY" not in block.upper():
            errors.append(f"DDL {name} 缺少 UNIQUE KEY")
        for m in spec["money_columns"]:
            if m not in block:
                errors.append(f"DDL {name} 缺少金额列 {m}")
    return errors, info


def check_history(manifest: dict, history_path: Path | None) -> tuple[list[str], dict]:
    errors = []
    info = {"history_path": str(history_path) if history_path else None, "checked": False}
    if not history_path or not Path(history_path).exists():
        info["skipped"] = "history 不存在，跳过"
        return errors, info
    lines = [ln for ln in Path(history_path).read_text(encoding="utf-8").splitlines() if ln.strip()]
    if not lines:
        return ["history 文件为空"], info
    try:
        last = json.loads(lines[-1])
        info["checked"] = True
        info["records"] = len(lines)
        if last.get("batch_id") != manifest.get("batch_id"):
            errors.append(f"history 最后一条 batch_id {last.get('batch_id')} != manifest {manifest.get('batch_id')}")
        if last.get("row_counts") != manifest.get("row_counts"):
            errors.append("history 最后一条 row_counts 与 manifest 不一致")
        if last.get("reconciliation_ok") is not True:
            errors.append("history 最后一条 reconciliation_ok 非 true")
    except Exception as exc:
        errors.append(f"history 解析失败: {exc}")
    return errors, info


def run_offline_checks(manifest_path: Path, dictionary_path: Path, ddl_path: Path,
                       catalog_path: Path | None = None, history_path: Path | None = None) -> dict:
    errors = []
    report = {
        "mode": "offline",
        "manifest_path": str(manifest_path),
        "dictionary_path": str(dictionary_path),
        "ddl_path": str(ddl_path),
        "errors": errors,
        "checks": {},
    }
    if not Path(manifest_path).exists():
        errors.append(f"manifest 不存在: {manifest_path}")
        return {"ok": False, **report}
    if not Path(dictionary_path).exists():
        errors.append(f"dictionary 不存在: {dictionary_path}")
        return {"ok": False, **report}
    try:
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    except Exception as exc:
        errors.append(f"manifest 解析失败: {exc}")
        return {"ok": False, **report}
    try:
        dictionary = json.loads(Path(dictionary_path).read_text(encoding="utf-8"))
    except Exception as exc:
        errors.append(f"dictionary 解析失败: {exc}")
        return {"ok": False, **report}

    e_manifest = check_manifest_structure(manifest)
    errors.extend(e_manifest)
    report["checks"]["manifest"] = {"ok": not e_manifest, "errors": e_manifest}

    e_dict = check_dictionary_structure(manifest, dictionary)
    errors.extend(e_dict)
    report["checks"]["dictionary"] = {"ok": not e_dict, "errors": e_dict}

    e_files, file_info = check_ads_files(manifest)
    errors.extend(e_files)
    report["checks"]["csv_files"] = {"ok": not e_files, "errors": e_files, "tables": file_info}

    if catalog_path is None:
        cand = manifest.get("warehouse_catalog")
        catalog_path = Path(cand) if cand else None
    e_cat, cat_info = check_catalog_alignment(manifest, catalog_path)
    errors.extend(e_cat)
    report["checks"]["catalog"] = {"ok": not e_cat, "errors": e_cat, **cat_info}

    e_ddl, ddl_info = check_ddl_file(ddl_path)
    errors.extend(e_ddl)
    report["checks"]["ddl"] = {"ok": not e_ddl, "errors": e_ddl, **ddl_info}

    e_hist, hist_info = check_history(manifest, history_path)
    errors.extend(e_hist)
    report["checks"]["history"] = {"ok": not e_hist, "errors": e_hist, **hist_info}

    return {"ok": not errors, **report, "manifest_summary": {
        "dataset_version": manifest.get("dataset_version"),
        "batch_id": manifest.get("batch_id"),
        "rule_version": manifest.get("rule_version"),
        "build_scope": manifest.get("build_scope"),
        "row_counts": manifest.get("row_counts"),
    }}


def run_db_checks(manifest: dict) -> dict:
    errors = []
    tables_report = {}
    try:
        import pymysql
        from settings import DB
        conn = pymysql.connect(**DB)
    except Exception as exc:
        return {"ok": False, "errors": [f"MySQL 连接失败: {type(exc).__name__}: {exc}"], "tables": {}}
    try:
        with conn.cursor() as cur:
            for t in manifest.get("tables", []):
                name = t.get("table")
                spec = ADS_TABLES.get(name)
                if not spec:
                    errors.append(f"未知表: {name}")
                    continue
                cur.execute(
                    "SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s",
                    (DB.get("database"), name),
                )
                exists = cur.fetchone()[0] > 0
                trec = {"exists": bool(exists), "ok": False}
                if not exists:
                    errors.append(f"MySQL 表不存在: {name}")
                    tables_report[name] = trec
                    continue
                cur.execute(
                    "SELECT COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s ORDER BY ORDINAL_POSITION",
                    (DB.get("database"), name),
                )
                db_cols = [r[0] for r in cur.fetchall()]
                missing_cols = [c for c in (t.get("columns") or []) if c not in db_cols]
                if missing_cols:
                    errors.append(f"{name} MySQL 缺少列: {missing_cols}")
                cur.execute(f"SELECT COUNT(*) FROM `{name}`")
                row_count = int(cur.fetchone()[0])
                amount_col = spec["amount_column"]
                count_col = spec["count_column"]
                cur.execute(f"SELECT COALESCE(SUM(`{amount_col}`), 0), COALESCE(SUM(`{count_col}`), 0) FROM `{name}`")
                amount_sum, count_sum = cur.fetchone()
                amount_sum = Decimal(str(amount_sum or 0)).quantize(Decimal("0.01"))
                count_sum = int(count_sum or 0)
                rec = t.get("reconciliation") or {}
                # DWS↔ADS 对账对象里的 ads_amount_sum/ads_count_sum 即 ADS CSV 实测汇总
                exp_amount = Decimal(str(rec.get("ads_amount_sum", 0))).quantize(Decimal("0.01"))
                exp_count = int(rec.get("ads_count_sum", 0))
                row_diff = row_count - int(t.get("row_count", -1))
                amt_diff = (amount_sum - exp_amount).quantize(Decimal("0.01"))
                cnt_diff = count_sum - exp_count
                ok = not missing_cols and row_diff == 0 and amt_diff == Decimal("0.00") and cnt_diff == 0
                if not ok:
                    errors.append(
                        f"{name} MySQL 校验失败: row_diff={row_diff} amount_diff={amt_diff} count_diff={cnt_diff} missing_cols={missing_cols}"
                    )
                trec.update({
                    "ok": ok,
                    "mysql_row_count": row_count,
                    "expected_row_count": int(t.get("row_count", -1)),
                    "row_count_diff": row_diff,
                    "amount_column": amount_col,
                    "mysql_amount_sum": str(amount_sum),
                    "expected_amount_sum": str(exp_amount),
                    "amount_sum_diff": str(amt_diff),
                    "count_sum_diff": cnt_diff,
                    "missing_columns": missing_cols,
                })
                tables_report[name] = trec
    finally:
        conn.close()
    return {"mode": "mysql", "ok": not errors, "errors": errors, "tables": tables_report}


def main() -> int:
    ap = argparse.ArgumentParser(description="校验公开数据 ADS manifest/dictionary/CSV/DDL，可选校验 MySQL")
    ap.add_argument("--manifest", default=str(DEFAULT_MANIFEST))
    ap.add_argument("--dictionary", default=str(DEFAULT_DICTIONARY))
    ap.add_argument("--ddl", default=str(DEFAULT_DDL))
    ap.add_argument("--catalog", default="", help="默认取 manifest.warehouse_catalog")
    ap.add_argument("--history", default=str(DEFAULT_HISTORY))
    ap.add_argument("--with-db", action="store_true", help="额外校验 MySQL 5 张 pub_* 表存在且行数/金额一致")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    t0 = time.perf_counter()
    result = run_offline_checks(
        Path(args.manifest), Path(args.dictionary), Path(args.ddl),
        Path(args.catalog) if args.catalog else None,
        Path(args.history) if args.history else None,
    )
    if args.with_db:
        try:
            manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
            result["mysql"] = run_db_checks(manifest)
        except Exception as exc:
            result["mysql"] = {"ok": False, "errors": [f"读取 manifest 失败: {exc}"], "tables": {}}
        result["ok"] = bool(result["ok"] and result["mysql"]["ok"])
    result["elapsed_sec"] = round(time.perf_counter() - t0, 3)

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    else:
        print(f"[check_public_ads] {'PASS' if result['ok'] else 'FAIL'} mode={'offline+db' if args.with_db else 'offline'} "
              f"elapsed={result['elapsed_sec']}s")
        for key, info in result.get("checks", {}).items():
            print(f"  - {key}: {'OK' if info.get('ok') else 'FAIL'}"
                  + (f" errors={info.get('errors')[:2]}" if info.get("errors") else ""))
        ms = result.get("manifest_summary") or {}
        if ms:
            print(f"  manifest: batch_id={ms.get('batch_id')} scope={ms.get('build_scope')} rows={ms.get('row_counts')}")
        if "mysql" in result:
            m = result["mysql"]
            print(f"  - mysql: {'OK' if m.get('ok') else 'FAIL'}")
            for name, t in (m.get("tables") or {}).items():
                print(f"    * {name}: exists={t.get('exists')} ok={t.get('ok')} rows={t.get('mysql_row_count')} "
                      f"row_diff={t.get('row_count_diff')} amount_diff={t.get('amount_sum_diff')}")
        if result.get("errors"):
            for e in result["errors"][:20]:
                print(f"  ! {e}")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
