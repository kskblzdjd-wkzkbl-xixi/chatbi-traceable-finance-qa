#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""对已下载的全部公开财务/合同数据做全量清洗、规则预标注与画像审计。

数据目录在仓库外（默认 C:\\Users\\26647\\Desktop\\chatbi_public_data）：
  - SEC FSDS（71 个季度 ZIP，sub/pre/num）
  - SEC companyfacts.zip（公司 XBRL facts）
  - SEC submissions.zip（公司主数据 + 申报记录）
  - USAspending Contracts / Assistance Delta（交易级 CSV）

做什么：
  1) 全量流式扫描（不是抽样）：数值/日期/单位/币种/修正删除/去重校验；
  2) 规则预标注：报表类型、科目角色、期间类型、合同/援助类型等（label_status=rule_preselected）；
  3) 全量分布统计：计数、质量标记、单位/币种、年份/财年、Top 科目/类型等；
  4) 按步长抽样导出 clean 样例（用于下游画像/模板挖掘）与分层人工复核队列；
  5) 输出 full_cleaning_report.md、all_summary.json、inventory.json。

口径说明（与旧 pilot v1 的差异，报告里会写清）：
  - 单位白名单升级：ISO 4217 主要币种按“币种”合法处理，不再把 CAD/EUR/CNY 误判为 unknown_unit；
  - 缺失值与非法值区分：空值 -> missing_value / missing_amount，非空但解析失败 -> invalid_value；
  - 规则版本 rules_version=v2-full；标签始终是规则预标注，human_reviewed=false，不是人工金标。
"""
from __future__ import annotations

import argparse
import csv
import gzip
import io
import json
import re
import sys
import time
import zipfile
from array import array
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from clean_label_finance_data import parse_date, parse_iso_date  # noqa: E402

DEFAULT_DATA_DIR = Path(r"C:\Users\26647\Desktop\chatbi_public_data")
DEFAULT_OUT_DIR = DEFAULT_DATA_DIR / "derived" / "full_audit"
RULES_VERSION = "v2-full-20261221"

STATEMENT_CN = {
    "BS": "资产负债表", "IS": "利润表", "CF": "现金流量表",
    "EQ": "所有者权益变动表", "CI": "综合收益表", "SI": "补充信息表", "UN": "未分类",
}

ISO_CURRENCIES = {
    "USD", "EUR", "GBP", "CAD", "AUD", "JPY", "CNY", "CHF", "HKD", "INR", "BRL",
    "KRW", "SGD", "NZD", "SEK", "NOK", "DKK", "ZAR", "MXN", "TWD", "PLN", "TRY",
    "RUB", "ILS", "AED", "SAR", "THB", "IDR", "MYR", "PHP", "VND", "CZK", "HUF",
    "CLP", "COP", "PEN", "ARS", "RON", "BGN", "ISK", "UAH", "EGP", "NGN", "KES",
    "PKR", "BDT", "LKR",
}
KNOWN_SPECIAL_UNITS = {
    "SHARES", "PURE", "%", "USD/SHARES", "USD/SHARE", "PERCENT", "PERCENTAGE",
    "USD/SHARES/UNIT",
}
UNIT_PER_SHARE_RE = re.compile(r"^[A-Z]{3}/(SHARES?|SHARE)$")

CONCEPT_ROLE_CN = {
    "Assets": "资产", "AssetsCurrent": "流动资产",
    "Liabilities": "负债", "LiabilitiesCurrent": "流动负债",
    "StockholdersEquity": "所有者权益",
    "CashAndCashEquivalentsAtCarryingValue": "现金及现金等价物",
    "AccountsReceivableNetCurrent": "应收账款", "AccountsPayableCurrent": "应付账款",
    "InventoryNet": "存货",
    "Revenues": "营业收入",
    "RevenueFromContractWithCustomerExcludingAssessedTax": "营业收入（合同收入）",
    "SalesRevenueNet": "营业收入",
    "CostOfRevenue": "营业成本", "CostOfGoodsAndServicesSold": "营业成本",
    "GrossProfit": "毛利",
    "OperatingExpenses": "营业费用",
    "ResearchAndDevelopmentExpense": "研发费用",
    "SellingGeneralAndAdministrativeExpense": "销售及管理费用",
    "OperatingIncomeLoss": "营业利润",
    "NetIncomeLoss": "净利润", "ProfitLoss": "净利润",
    "IncomeTaxExpenseBenefit": "所得税费用",
    "NetCashProvidedByUsedInOperatingActivities": "经营活动现金流",
    "PaymentsToAcquirePropertyPlantAndEquipment": "购建固定资产支出",
    "LongTermDebtNoncurrent": "长期借款", "LongTermDebt": "长期借款",
    "EarningsPerShareBasic": "基本每股收益", "EarningsPerShareDiluted": "稀释每股收益",
    "CommonStockSharesOutstanding": "流通股数",
}


def classify_role(tag: str) -> str:
    """把 XBRL tag 归入 9 个粗粒度角色（v2 规则）。"""
    t = (tag or "").upper()
    if re.search(r"NETINCOME|PROFITLOSS|EARNINGS|OPERATINGINCOME|INCOMELOSS", t):
        return "net_income"
    if re.search(r"^REVENUE|^REVENUES|SALESREVENUE|^SALES", t):
        return "revenue"
    if "ASSETS" in t:
        return "assets"
    if "LIABILIT" in t:
        return "liabilities"
    if "EQUITY" in t or "STOCKHOLDERS" in t:
        return "equity"
    if "CASH" in t:
        return "cash"
    if "EXPENSE" in t or "COSTOF" in t or "OPERATINGCOST" in t:
        return "expense"
    if "DEBT" in t or "BORROW" in t or "LOAN" in t:
        return "debt"
    return "other"


def classify_unit(uom: str) -> str:
    u = (uom or "").strip().upper()
    if not u:
        return "missing"
    if u in ISO_CURRENCIES:
        return "currency"
    if u in KNOWN_SPECIAL_UNITS or UNIT_PER_SHARE_RE.match(u):
        return "other_known"
    return "unknown"


AMOUNT_BUCKETS = ("missing", "negative", "zero", "<1e3", "1e3~1e6", "1e6~1e9", "1e9~1e12", ">=1e12")


def amount_bucket(v: Decimal | None) -> str:
    if v is None:
        return "missing"
    if v < 0:
        return "negative"
    if v == 0:
        return "zero"
    if v < Decimal("1000"):
        return "<1e3"
    if v < Decimal("1000000"):
        return "1e3~1e6"
    if v < Decimal("1000000000"):
        return "1e6~1e9"
    if v < Decimal("1000000000000"):
        return "1e9~1e12"
    return ">=1e12"


def parse_amount_flag(raw: str) -> tuple[Decimal | None, str]:
    """返回 (Decimal|None, status)；status = ok / missing / invalid。"""
    s = (raw or "").strip()
    if not s:
        return None, "missing"
    try:
        v = Decimal(s)
    except InvalidOperation:
        cleaned = s.replace(",", "").replace("$", "").replace(" ", "")
        if not cleaned:
            return None, "missing"
        try:
            v = Decimal(cleaned)
        except InvalidOperation:
            return None, "invalid"
    if not v.is_finite():
        return None, "invalid"
    return v, "ok"


def _merge_counter(dst: dict, src: dict) -> None:
    for k, v in src.items():
        dst[k] = dst.get(k, 0) + v


def _date_range_update(cur: list, dates: list) -> list:
    if not dates:
        return cur
    lo, hi = cur
    for d in dates:
        if d:
            if not lo or d < lo:
                lo = d
            if not hi or d > hi:
                hi = d
    return [lo, hi]


# ---------------------------------------------------------------------------
# SEC FSDS
# ---------------------------------------------------------------------------
def _fsds_worker(args):
    zip_path, max_date, sample_stride, sample_cap, review_cap = args
    zp = Path(zip_path)
    counts = Counter()
    flags_c = Counter()
    stmt_c = Counter()
    role_c = Counter()
    exact_role_c = Counter()
    unit_c = Counter()
    unit_type_c = Counter()
    period_c = Counter()
    qtrs_c = Counter()
    form_c = Counter()
    fy_c = Counter()
    fp_c = Counter()
    bucket_c = Counter()
    tag_c = Counter()
    samples: list[dict] = []
    reviews: list[dict] = []
    dmin, dmax = "", ""
    raw_min, raw_max = "", ""
    ciks: set[str] = set()
    with zipfile.ZipFile(zp) as zf:
        names = {n.lower(): n for n in zf.namelist()}

        sub_map: dict[str, tuple[str, str, str]] = {}
        sub_name = names.get("sub.txt")
        if sub_name:
            with zf.open(sub_name) as raw:
                text = io.TextIOWrapper(raw, encoding="utf-8", errors="ignore", newline="")
                reader = csv.DictReader(text, delimiter="\t")
                for r in reader:
                    counts["sub_rows"] += 1
                    adsh = (r.get("adsh") or "").strip()
                    form = (r.get("form") or "").strip()
                    fy = (r.get("fy") or "").strip()
                    fp = (r.get("fp") or "").strip()
                    if adsh:
                        sub_map[adsh] = (form, fy, fp)
                    form_c[form] += 1
                    fy_c[fy] += 1
                    fp_c[fp] += 1
                    cik = (r.get("cik") or "").strip()
                    if cik:
                        ciks.add(cik)

        pre_map: dict[int, str] = {}
        pre_name = names.get("pre.txt")
        if pre_name:
            with zf.open(pre_name) as raw:
                text = io.TextIOWrapper(raw, encoding="utf-8", errors="ignore", newline="")
                reader = csv.DictReader(text, delimiter="\t")
                for r in reader:
                    counts["pre_rows"] += 1
                    adsh = (r.get("adsh") or "").strip()
                    tag = (r.get("tag") or "").strip()
                    if adsh and tag:
                        pre_map[hash(adsh + "|" + tag)] = (r.get("stmt") or "UN").strip() or "UN"

        num_name = names.get("num.txt")
        if not num_name:
            return {"zip": zp.name, "bytes": zp.stat().st_size, "counts": dict(counts),
                    "error": "num.txt missing"}

        with zf.open(num_name) as raw:
            text = io.TextIOWrapper(raw, encoding="utf-8", errors="ignore", newline="")
            reader = csv.DictReader(text, delimiter="\t")
            seen: set[int] = set()
            date_cache: dict[str, bool] = {}
            unit_cache: dict[str, tuple[str, str]] = {}
            role_cache: dict[str, tuple[str, str]] = {}
            for idx, r in enumerate(reader):
                counts["raw_rows"] += 1
                adsh = (r.get("adsh") or "").strip()
                tag = (r.get("tag") or "").strip()
                version = (r.get("version") or "").strip()
                ddate = (r.get("ddate") or "").strip()
                qtrs = (r.get("qtrs") or "").strip()
                uom = (r.get("uom") or "").strip()
                segments = (r.get("segments") or "").strip()
                coreg = (r.get("coreg") or "").strip()
                raw_val = r.get("value") or ""
                value, vstatus = parse_amount_flag(raw_val)

                fl = []
                if vstatus == "missing":
                    fl.append("missing_value")
                elif vstatus == "invalid":
                    fl.append("invalid_value")
                ok_date = date_cache.get(ddate)
                if ok_date is None:
                    ok_date = parse_date(ddate, max_date)
                    if len(date_cache) < 200000:
                        date_cache[ddate] = ok_date
                if not ok_date:
                    fl.append("invalid_date")
                else:
                    if dmin == "" or ddate < dmin:
                        dmin = ddate
                    if dmax == "" or ddate > dmax:
                        dmax = ddate
                if ddate:
                    if raw_min == "" or ddate < raw_min:
                        raw_min = ddate
                    if raw_max == "" or ddate > raw_max:
                        raw_max = ddate
                uc = unit_cache.get(uom)
                if uc is None:
                    uc = (classify_unit(uom), uom.upper() if uom else "(empty)")
                    if len(unit_cache) < 20000:
                        unit_cache[uom] = uc
                utype, ucount_key = uc
                unit_type_c[utype] += 1
                unit_c[ucount_key] += 1
                if utype == "unknown":
                    fl.append("unknown_unit")

                key = hash((adsh, tag, version, ddate, qtrs, uom, segments, coreg))
                if key in seen:
                    fl.append("duplicate")
                else:
                    seen.add(key)

                stmt = pre_map.get(hash(adsh + "|" + tag), "UN")
                if stmt not in STATEMENT_CN:
                    stmt = "UN"
                rc = role_cache.get(tag)
                if rc is None:
                    rc = (classify_role(tag), CONCEPT_ROLE_CN.get(tag, "其他"))
                    if len(role_cache) < 200000:
                        role_cache[tag] = rc
                role, exact_role = rc
                period_type = "instant" if qtrs in ("0", "") else "duration"
                form, fy, fp = sub_map.get(adsh, ("", "", ""))

                stmt_c[stmt] += 1
                exact_role_c[exact_role] += 1
                role_c[role] += 1
                period_c[period_type] += 1
                qtrs_c[qtrs or "(empty)"] += 1
                if tag:
                    tag_c[tag] += 1
                bucket_c[amount_bucket(value)] += 1

                if fl:
                    counts["quarantine_rows"] += 1
                    flags_c.update(fl)
                else:
                    counts["clean_rows"] += 1

                if idx % sample_stride == 0 and not fl and len(samples) < sample_cap:
                    samples.append({
                        "dataset_type": "sec_fsds", "source_zip": zp.name,
                        "adsh": adsh, "tag": tag, "ddate": ddate, "qtrs": qtrs,
                        "uom": uom, "value": str(value) if value is not None else "",
                        "form": form, "fy": fy, "fp": fp,
                        "statement_type": stmt, "statement_cn": STATEMENT_CN.get(stmt, "未分类"),
                        "concept_role": role, "concept_role_cn": exact_role,
                        "period_type": period_type, "quality_flags": fl,
                        "label_status": "rule_preselected", "human_reviewed": False,
                        "label_taxonomy_version": RULES_VERSION,
                    })
                if (fl or role == "other") and len(reviews) < review_cap and idx % 997 == 0:
                    reviews.append({
                        "dataset_type": "sec_fsds", "source_zip": zp.name,
                        "adsh": adsh, "tag": tag, "ddate": ddate, "qtrs": qtrs,
                        "uom": uom, "value": str(value) if value is not None else "",
                        "form": form, "statement_type": stmt, "concept_role": role,
                        "quality_flags": fl,
                        "review_reason": fl or ["unknown_concept_role"],
                        "label_status": "rule_preselected", "human_reviewed": False,
                        "label_taxonomy_version": RULES_VERSION,
                    })
    return {
        "zip": zp.name, "bytes": zp.stat().st_size,
        "counts": dict(counts), "flags": dict(flags_c),
        "statement_counts": dict(stmt_c), "role_counts": dict(role_c),
        "exact_role_counts": dict(exact_role_c),
        "unit_counts": dict(unit_c), "unit_type_counts": dict(unit_type_c),
        "period_type_counts": dict(period_c), "qtrs_counts": dict(qtrs_c),
        "form_counts": dict(form_c), "fy_counts": dict(fy_c), "fp_counts": dict(fp_c),
        "value_buckets": dict(bucket_c),
        "top_tags": tag_c.most_common(300),
        "date_min": dmin, "date_max": dmax,
        "raw_date_min": raw_min, "raw_date_max": raw_max,
        "distinct_cik_in_zip": len(ciks),
        "samples": samples, "reviews": reviews,
    }


# ---------------------------------------------------------------------------
# SEC companyfacts
# ---------------------------------------------------------------------------
def _companyfacts_worker(args):
    zip_path, names_slice, max_date, sample_stride, sample_cap, review_cap = args
    zp = Path(zip_path)
    counts = Counter()
    flags_c = Counter()
    role_c = Counter()
    exact_role_c = Counter()
    unit_c = Counter()
    unit_type_c = Counter()
    taxonomy_c = Counter()
    period_c = Counter()
    form_c = Counter()
    fy_c = Counter()
    fp_c = Counter()
    bucket_c = Counter()
    tag_c = Counter()
    samples: list[dict] = []
    reviews: list[dict] = []
    dmin, dmax = "", ""
    date_cache: dict[str, bool] = {}
    unit_cache: dict[str, tuple[str, str]] = {}
    role_cache: dict[str, tuple[str, str]] = {}
    with zipfile.ZipFile(zp) as zf:
        for name in names_slice:
            try:
                obj = json.loads(zf.open(name).read().decode("utf-8", errors="ignore"))
            except Exception:
                counts["invalid_company_json"] += 1
                continue
            if not isinstance(obj, dict):
                counts["invalid_company_json"] += 1
                continue
            counts["company_files"] += 1
            cik = str(obj.get("cik", ""))
            entity = obj.get("entityName", "")
            facts = obj.get("facts") or {}
            if not isinstance(facts, dict):
                continue
            seen: set[int] = set()
            for taxonomy, concepts in facts.items():
                if not isinstance(concepts, dict):
                    continue
                taxonomy_c[taxonomy] += 1
                for concept, meta in concepts.items():
                    units = (meta or {}).get("units") or {}
                    if not isinstance(units, dict):
                        continue
                    rc = role_cache.get(concept)
                    if rc is None:
                        rc = (classify_role(concept), CONCEPT_ROLE_CN.get(concept, "其他"))
                        if len(role_cache) < 200000:
                            role_cache[concept] = rc
                    role, exact_role = rc
                    for unit, rows in units.items():
                        uc = unit_cache.get(unit)
                        if uc is None:
                            uc = (classify_unit(unit), str(unit))
                            if len(unit_cache) < 20000:
                                unit_cache[unit] = uc
                        utype, unit_key = uc
                        for r in rows or []:
                            counts["raw_rows"] += 1
                            raw_val = r.get("val", "")
                            value, vstatus = parse_amount_flag(str(raw_val) if raw_val is not None else "")
                            end = str(r.get("end", "")).replace("-", "")
                            start = str(r.get("start", "")).replace("-", "")
                            form = str(r.get("form", ""))
                            fy = str(r.get("fy", ""))
                            fp = str(r.get("fp", ""))
                            accn = str(r.get("accn", ""))
                            fl = []
                            if vstatus == "missing":
                                fl.append("missing_value")
                            elif vstatus == "invalid":
                                fl.append("invalid_value")
                            ok_end = date_cache.get(end)
                            if ok_end is None:
                                ok_end = parse_date(end, max_date)
                                if len(date_cache) < 200000:
                                    date_cache[end] = ok_end
                            if not ok_end:
                                fl.append("invalid_date")
                            else:
                                if dmin == "" or end < dmin:
                                    dmin = end
                                if dmax == "" or end > dmax:
                                    dmax = end
                            if start:
                                ok_start = date_cache.get(start)
                                if ok_start is None:
                                    ok_start = parse_date(start, max_date)
                                    if len(date_cache) < 200000:
                                        date_cache[start] = ok_start
                                if not ok_start:
                                    fl.append("invalid_date")
                            if utype == "unknown":
                                fl.append("unknown_unit")
                            key = hash((taxonomy, concept, unit, start, end, accn, str(value), form))
                            if key in seen:
                                fl.append("duplicate")
                            else:
                                seen.add(key)
                            period_type = "duration" if start else "instant"
                            role_c[role] += 1
                            exact_role_c[exact_role] += 1
                            tag_c[concept] += 1
                            unit_c[unit_key] += 1
                            unit_type_c[utype] += 1
                            period_c[period_type] += 1
                            if form:
                                form_c[form] += 1
                            if fy:
                                fy_c[fy] += 1
                            if fp:
                                fp_c[fp] += 1
                            bucket_c[amount_bucket(value)] += 1
                            if fl:
                                counts["quarantine_rows"] += 1
                                flags_c.update(fl)
                            else:
                                counts["clean_rows"] += 1
                            if counts["raw_rows"] % sample_stride == 0 and not fl and len(samples) < sample_cap:
                                samples.append({
                                    "dataset_type": "sec_companyfacts", "cik": cik,
                                    "entity_name": entity, "taxonomy": taxonomy,
                                    "concept": concept, "unit": unit,
                                    "value": str(value) if value is not None else "",
                                    "start": start, "end": end, "form": form,
                                    "fy": fy, "fp": fp, "frame": r.get("frame", ""),
                                    "accn": accn, "concept_role": role,
                                    "concept_role_cn": exact_role, "period_type": period_type,
                                    "quality_flags": fl,
                                    "label_status": "rule_preselected", "human_reviewed": False,
                                    "label_taxonomy_version": RULES_VERSION,
                                })
                            if (fl or role == "other") and counts["raw_rows"] % 1999 == 0 and len(reviews) < review_cap:
                                reviews.append({
                                    "dataset_type": "sec_companyfacts", "cik": cik,
                                    "entity_name": entity, "concept": concept,
                                    "unit": unit, "value": str(value) if value is not None else "",
                                    "start": start, "end": end, "form": form,
                                    "quality_flags": fl,
                                    "review_reason": fl or ["unknown_concept_role"],
                                    "label_status": "rule_preselected", "human_reviewed": False,
                                    "label_taxonomy_version": RULES_VERSION,
                                })
    return {
        "counts": dict(counts), "flags": dict(flags_c),
        "role_counts": dict(role_c), "exact_role_counts": dict(exact_role_c),
        "unit_counts": dict(unit_c), "unit_type_counts": dict(unit_type_c),
        "taxonomy_counts": dict(taxonomy_c), "period_type_counts": dict(period_c),
        "form_counts": dict(form_c), "fy_counts": dict(fy_c), "fp_counts": dict(fp_c),
        "value_buckets": dict(bucket_c), "top_concepts": tag_c.most_common(300),
        "date_min": dmin, "date_max": dmax,
        "samples": samples, "reviews": reviews,
    }


# ---------------------------------------------------------------------------
# SEC submissions
# ---------------------------------------------------------------------------
def _submissions_worker(args):
    zip_path, start_idx, end_idx, max_date, sample_stride, sample_cap, review_cap = args
    zp = Path(zip_path)
    counts = Counter()
    flags_c = Counter()
    form_c = Counter()
    group_c = Counter()
    fy_c = Counter()
    fp_c = Counter()
    year_c = Counter()
    record_type_c = Counter()
    extra_c = Counter()
    samples: list[dict] = []
    reviews: list[dict] = []
    dmin, dmax = "", ""
    date_cache: dict[str, bool] = {}
    group_cache: dict[str, str] = {}
    FORM_GROUP = {
        "10-K": "annual", "10-K/A": "annual", "20-F": "annual", "40-F": "annual",
        "10-Q": "quarterly", "10-Q/A": "quarterly",
        "8-K": "current", "6-K": "current",
        "S-1": "registration", "S-1/A": "registration", "S-3": "registration",
        "3": "ownership", "4": "ownership", "5": "ownership",
    }
    with zipfile.ZipFile(zp) as zf:
        infos = [i for i in zf.infolist() if not i.is_dir() and i.filename.lower().endswith(".json")]
        slice_infos = infos[start_idx:end_idx]
        for info in slice_infos:
            try:
                obj = json.loads(zf.open(info).read().decode("utf-8", errors="ignore"))
            except Exception:
                counts["invalid_json"] += 1
                continue
            if not isinstance(obj, dict):
                counts["invalid_json"] += 1
                continue
            cik = str(obj.get("cik", ""))
            entity = obj.get("entityName", "") or obj.get("name", "")
            tickers = ",".join(obj.get("tickers") or [])
            sic = str(obj.get("sic", ""))
            name = info.filename
            if "filings" in obj and isinstance(obj.get("filings"), dict):
                recent = (obj.get("filings") or {}).get("recent") or {}
                counts["company_files_primary"] += 1
                record_type = "submissions_recent"
                base = recent
            elif "accessionNumber" in obj:
                counts["company_files_part"] += 1
                record_type = "submissions_part"
                base = obj
            else:
                counts["company_files_other"] += 1
                continue
            if not isinstance(base, dict):
                continue
            accns = base.get("accessionNumber") or []
            forms = base.get("form") or []
            fdates = base.get("filingDate") or []
            rdates = base.get("reportDate") or []
            fys = base.get("fy") or []
            fps = base.get("fp") or []
            n = max(len(accns), len(forms))
            record_type_c[record_type] += 1
            for i in range(n):
                counts["raw_rows"] += 1
                accn = str(accns[i]) if i < len(accns) else ""
                form = str(forms[i]) if i < len(forms) else ""
                fdate = str(fdates[i]) if i < len(fdates) else ""
                rdate = str(rdates[i]) if i < len(rdates) else ""
                fdate_n = fdate.replace("-", "")
                rdate_n = rdate.replace("-", "")
                fy = str(fys[i]) if i < len(fys) else ""
                fp = str(fps[i]) if i < len(fps) else ""
                fl = []
                ok_f = date_cache.get(fdate_n)
                if ok_f is None:
                    ok_f = bool(fdate_n) and parse_date(fdate_n, max_date)
                    if len(date_cache) < 200000:
                        date_cache[fdate_n] = ok_f
                if not ok_f:
                    fl.append("invalid_filing_date")
                else:
                    if dmin == "" or fdate_n < dmin:
                        dmin = fdate_n
                    if dmax == "" or fdate_n > dmax:
                        dmax = fdate_n
                    year_c[fdate_n[:4]] += 1
                if not rdate_n:
                    extra_c["report_date_missing"] += 1
                else:
                    ok_r = date_cache.get(rdate_n)
                    if ok_r is None:
                        ok_r = parse_date(rdate_n, max_date)
                        if len(date_cache) < 200000:
                            date_cache[rdate_n] = ok_r
                    if not ok_r:
                        fl.append("invalid_report_date")
                group = group_cache.get(form)
                if group is None:
                    group = FORM_GROUP.get(form, "other")
                    if len(group_cache) < 5000:
                        group_cache[form] = group
                form_c[form] += 1
                group_c[group] += 1
                if fy:
                    fy_c[fy] += 1
                if fp:
                    fp_c[fp] += 1
                if fl:
                    counts["quarantine_rows"] += 1
                    flags_c.update(fl)
                else:
                    counts["clean_rows"] += 1
                if counts["raw_rows"] % sample_stride == 0 and not fl and len(samples) < sample_cap:
                    samples.append({
                        "dataset_type": "sec_submissions", "record_type": record_type,
                        "cik": cik, "entity_name": entity, "accession": accn,
                        "form": form, "form_group": group,
                        "filing_date": fdate_n, "report_date": rdate_n,
                        "fy": fy, "fp": fp, "ticker": tickers, "sic": sic,
                        "quality_flags": fl,
                        "label_status": "rule_preselected", "human_reviewed": False,
                        "label_taxonomy_version": RULES_VERSION,
                    })
                if fl and len(reviews) < review_cap and counts["raw_rows"] % 1999 == 0:
                    reviews.append({
                        "dataset_type": "sec_submissions", "record_type": record_type,
                        "cik": cik, "entity_name": entity, "accession": accn,
                        "form": form, "filing_date": fdate_n, "report_date": rdate_n,
                        "quality_flags": fl, "review_reason": fl,
                        "label_status": "rule_preselected", "human_reviewed": False,
                        "label_taxonomy_version": RULES_VERSION,
                    })
    return {
        "counts": dict(counts), "flags": dict(flags_c),
        "form_counts": dict(form_c), "form_group_counts": dict(group_c),
        "fy_counts": dict(fy_c), "fp_counts": dict(fp_c),
        "filing_year_counts": dict(year_c), "record_type_counts": dict(record_type_c),
        "extra_counts": dict(extra_c),
        "date_min": dmin, "date_max": dmax,
        "samples": samples, "reviews": reviews,
    }


# ---------------------------------------------------------------------------
# USAspending
# ---------------------------------------------------------------------------
USA_CONTRACT_AMOUNT_FIELDS = (
    "federal_action_obligation", "total_dollars_obligated",
    "total_outlayed_amount_for_overall_award", "base_and_exercised_options_value",
    "current_total_value_of_award", "base_and_all_options_value",
    "potential_total_value_of_award",
)
USA_ASSISTANCE_AMOUNT_FIELDS = (
    "federal_action_obligation", "total_obligated_amount",
    "total_outlayed_amount_for_overall_award", "indirect_cost_federal_share_amount",
    "non_federal_funding_amount", "total_non_federal_funding_amount",
    "face_value_of_loan", "original_loan_subsidy_cost",
    "total_face_value_of_loan", "total_loan_subsidy_cost",
    "generated_pragmatic_obligations",
)
USA_CONTRACT_DATE_FIELDS = (
    "action_date", "period_of_performance_start_date",
    "period_of_performance_current_end_date",
    "period_of_performance_potential_end_date", "ordering_period_end_date",
    "solicitation_date", "initial_report_date", "last_modified_date",
)
USA_ASSISTANCE_DATE_FIELDS = (
    "action_date", "period_of_performance_start_date",
    "period_of_performance_current_end_date", "initial_report_date", "last_modified_date",
)
USA_FUTURE_OK = {
    "period_of_performance_current_end_date", "period_of_performance_potential_end_date",
    "ordering_period_end_date",
}
USA_BUCKETS = {
    "deobligation": "负义务/冲销（<0）", "zero": "零金额（=0）",
    "micro": "0~10万美元", "small": "10万~100万美元",
    "medium": "100万~1000万美元", "large": ">1000万美元", "unknown": "未知",
}


def _usa_bucket(v: Decimal | None) -> str:
    if v is None:
        return "unknown"
    if v < 0:
        return "deobligation"
    if v == 0:
        return "zero"
    if v <= Decimal("100000"):
        return "micro"
    if v <= Decimal("1000000"):
        return "small"
    if v <= Decimal("10000000"):
        return "medium"
    return "large"


def _usa_worker(args):
    zip_path, csv_name, max_date, sample_stride, sample_cap, review_cap = args
    zp = Path(zip_path)
    counts = Counter()
    flags_c = Counter()
    dataset_c = Counter()
    bucket_c = Counter()
    direction_c = Counter()
    contract_type_c = Counter()
    pricing_type_c = Counter()
    competition_type_c = Counter()
    award_type_c = Counter()
    idv_type_c = Counter()
    assistance_type_c = Counter()
    amount_basis_c = Counter()
    recipient_basis_c = Counter()
    action_type_c = Counter()
    correction_c = Counter()
    fiscal_year_c = Counter()
    recipient_country_c = Counter()
    pop_country_c = Counter()
    agency_c = Counter()
    naics_c = Counter()
    psc_c = Counter()
    currency_c = Counter()
    unit_c = Counter()
    action_min, action_max = "", ""
    samples: list[dict] = []
    reviews: list[dict] = []
    key_hashes = array("Q")
    nonempty = Counter()
    TRACK_FIELDS = (
        "contract_transaction_unique_key", "contract_award_unique_key",
        "assistance_transaction_unique_key", "assistance_award_unique_key",
        "award_id_piid", "award_id_fain", "recipient_name", "recipient_uei",
        "awarding_agency_name", "awarding_sub_agency_name", "action_date",
        "period_of_performance_start_date", "period_of_performance_current_end_date",
        "naics_code", "product_or_service_code", "extent_competed",
        "type_of_contract_pricing", "award_type", "idv_type",
        "assistance_type_description", "correction_delete_ind",
        "recipient_country_code", "primary_place_of_performance_country_code",
        "federal_action_obligation", "total_dollars_obligated",
        "total_obligated_amount",
    )
    with zipfile.ZipFile(zp) as zf:
        with zf.open(csv_name) as raw:
            text = io.TextIOWrapper(raw, encoding="utf-8-sig", errors="replace", newline="")
            reader = csv.reader(text)
            header = next(reader, None) or []
            header = [str(h or "").strip().lstrip("\ufeff") for h in header]
            idx = {h: i for i, h in enumerate(header)}
            fields = set(header)
            is_assistance = (
                "assistance_transaction_unique_key" in fields
                or "assistance_award_unique_key" in fields
                or "assistance_type_code" in fields
            )
            amount_fields = USA_ASSISTANCE_AMOUNT_FIELDS if is_assistance else USA_CONTRACT_AMOUNT_FIELDS
            date_fields = USA_ASSISTANCE_DATE_FIELDS if is_assistance else USA_CONTRACT_DATE_FIELDS
            dataset_type = "usaspending_assistance" if is_assistance else "usaspending_contracts"
            record_type = "assistance_transaction" if is_assistance else "contract_transaction"

            def cell(row, name):
                i = idx.get(name)
                if i is None or i >= len(row):
                    return ""
                return (row[i] or "").strip()

            ncols = len(header)
            for row_idx, row in enumerate(reader, start=1):
                counts["raw_rows"] += 1
                dataset_c[dataset_type] += 1
                fl = []
                for tf in TRACK_FIELDS:
                    if idx.get(tf) is not None and tf in fields:
                        if cell(row, tf):
                            nonempty[tf] += 1

                # 金额
                amounts = {}
                for f in amount_fields:
                    if f not in fields:
                        continue
                    raw_val = cell(row, f)
                    if not raw_val:
                        amounts[f] = None
                        if f == "federal_action_obligation":
                            fl.append("missing_amount")
                    else:
                        v, st = parse_amount_flag(raw_val)
                        amounts[f] = v
                        if st == "invalid":
                            fl.append("invalid_value")
                if "federal_action_obligation" not in fields:
                    amounts["federal_action_obligation"] = None
                    fl.append("missing_amount")

                # 币种/单位
                currency = "USD"
                for cf in ("currency_code", "award_currency_code", "transaction_currency_code"):
                    if cf in fields and cell(row, cf):
                        currency = cell(row, cf).upper()
                        break
                currency_c[currency] += 1
                if currency != "USD":
                    fl.append("unknown_currency")
                unit_raw = (cell(row, "unit") or cell(row, "uom") or cell(row, "amount_unit")).upper()
                unit_c[unit_raw or "USD(default)"] += 1
                if unit_raw and unit_raw not in ("USD", "US DOLLARS", "DOLLAR", "DOLLARS"):
                    fl.append("unknown_unit")

                # 日期
                dates = {}
                for f in date_fields:
                    if f not in fields:
                        continue
                    raw_d = cell(row, f)
                    if not raw_d:
                        dates[f] = ""
                        if f == "action_date":
                            fl.append("invalid_date")
                        continue
                    norm = parse_iso_date(raw_d, "20991231" if f in USA_FUTURE_OK else max_date)
                    dates[f] = norm or ""
                    if norm is None:
                        fl.append("invalid_date")
                if "action_date" not in fields:
                    dates["action_date"] = ""
                    fl.append("invalid_date")
                ad = dates.get("action_date", "")
                if ad:
                    if action_min == "" or ad < action_min:
                        action_min = ad
                    if action_max == "" or ad > action_max:
                        action_max = ad
                start = dates.get("period_of_performance_start_date", "")
                end = dates.get("period_of_performance_current_end_date", "")
                if start and end and end < start:
                    fl.append("invalid_date_order")

                # 修正/删除
                correction_ind = cell(row, "correction_delete_ind")
                correction_c[correction_ind or "(empty)"] += 1
                if correction_ind:
                    fl.append("correction_or_delete")
                fl = list(dict.fromkeys(fl))

                # 业务键哈希（用于跨文件重复统计）
                if is_assistance:
                    biz = (
                        cell(row, "assistance_transaction_unique_key"),
                        cell(row, "assistance_award_unique_key"),
                        cell(row, "award_id_fain"), cell(row, "modification_number"),
                        cell(row, "action_date"), cell(row, "federal_action_obligation"),
                    )
                else:
                    biz = (
                        cell(row, "contract_transaction_unique_key"),
                        cell(row, "contract_award_unique_key"),
                        cell(row, "award_id_piid"), cell(row, "modification_number"),
                        cell(row, "transaction_number"), cell(row, "action_date"),
                        cell(row, "federal_action_obligation"),
                    )
                if not any(biz):
                    biz = tuple(row)
                key_hashes.append(hash(biz) & 0xFFFFFFFFFFFFFFFF)

                fao = amounts.get("federal_action_obligation")
                bucket = _usa_bucket(fao)
                direction = {"deobligation": "negative", "zero": "zero", "unknown": "unknown"}.get(bucket, "positive")
                fy_raw = cell(row, "action_date_fiscal_year")
                if fy_raw.isdigit():
                    fiscal_year = fy_raw
                elif ad:
                    year, month = int(ad[:4]), int(ad[4:6])
                    fiscal_year = str(year + 1 if month >= 10 else year)
                else:
                    fiscal_year = ""
                recipient_country = cell(row, "recipient_country_code").upper()
                pop_country = cell(row, "primary_place_of_performance_country_code").upper()
                agency = cell(row, "awarding_agency_name")
                naics = cell(row, "naics_code")
                psc = cell(row, "product_or_service_code")

                bucket_c[bucket] += 1
                direction_c[direction] += 1
                fiscal_year_c[fiscal_year or "(empty)"] += 1
                if recipient_country:
                    recipient_country_c[recipient_country] += 1
                if pop_country:
                    pop_country_c[pop_country] += 1
                if agency:
                    agency_c[agency] += 1
                if naics:
                    naics_c[naics] += 1
                if psc:
                    psc_c[psc] += 1
                action_type_c[cell(row, "action_type") or cell(row, "action_type_description") or "(empty)"] += 1

                if is_assistance:
                    support_type = (cell(row, "assistance_type_description")
                                    or cell(row, "assistance_type_code") or "unknown")
                    assistant_basis = cell(row, "award_amount_basis_name") or "unknown"
                    recipient_basis = cell(row, "award_recipient_basis_name") or "unknown"
                    assistance_type_c[support_type] += 1
                    amount_basis_c[assistant_basis] += 1
                    recipient_basis_c[recipient_basis] += 1
                    extra = {
                        "assistance_transaction_unique_key": cell(row, "assistance_transaction_unique_key"),
                        "assistance_award_unique_key": cell(row, "assistance_award_unique_key"),
                        "award_id_fain": cell(row, "award_id_fain"),
                        "modification_number": cell(row, "modification_number"),
                        "assistance_type": support_type,
                        "award_amount_basis": assistant_basis,
                        "award_recipient_basis": recipient_basis,
                    }
                else:
                    award_type = cell(row, "award_type")
                    idv_type = cell(row, "idv_type")
                    contract_type = award_type or idv_type or "unknown"
                    pricing_type = cell(row, "type_of_contract_pricing") or "unknown"
                    competition_type = cell(row, "extent_competed") or "unknown"
                    award_type_c[award_type or "(empty)"] += 1
                    idv_type_c[idv_type or "(empty)"] += 1
                    contract_type_c[contract_type] += 1
                    pricing_type_c[pricing_type] += 1
                    competition_type_c[competition_type] += 1
                    extra = {
                        "contract_transaction_unique_key": cell(row, "contract_transaction_unique_key"),
                        "contract_award_unique_key": cell(row, "contract_award_unique_key"),
                        "award_id_piid": cell(row, "award_id_piid"),
                        "modification_number": cell(row, "modification_number"),
                        "transaction_number": cell(row, "transaction_number"),
                        "contract_type": contract_type,
                        "pricing_type": pricing_type,
                        "competition_type": competition_type,
                    }

                if fl:
                    counts["quarantine_rows"] += 1
                    flags_c.update(fl)
                else:
                    counts["clean_rows"] += 1

                if (row_idx % sample_stride == 0 and not fl and len(samples) < sample_cap):
                    samples.append({
                        "dataset_type": dataset_type, "record_type": record_type,
                        "source_zip": zp.name, "source_csv": csv_name, "row_number": row_idx,
                        "recipient_name": cell(row, "recipient_name"),
                        "recipient_uei": cell(row, "recipient_uei"),
                        "awarding_agency_name": agency,
                        "awarding_sub_agency_name": cell(row, "awarding_sub_agency_name"),
                        "action_date": ad or cell(row, "action_date"),
                        "fiscal_year": fiscal_year,
                        "action_type": cell(row, "action_type") or cell(row, "action_type_description"),
                        "correction_delete_ind": correction_ind,
                        "currency": currency, "amount_unit": unit_raw or "USD",
                        "federal_action_obligation": str(fao) if fao is not None else "",
                        "obligation_direction": direction, "obligation_bucket": bucket,
                        "recipient_country": recipient_country,
                        "place_of_performance_country": pop_country,
                        "naics_code": naics, "product_or_service_code": psc,
                        **extra,
                        "quality_flags": fl,
                        "label_status": "rule_preselected", "human_reviewed": False,
                        "label_taxonomy_version": RULES_VERSION,
                    })
                if fl and len(reviews) < review_cap and row_idx % 1999 == 0:
                    reviews.append({
                        "dataset_type": dataset_type, "record_type": record_type,
                        "source_zip": zp.name, "source_csv": csv_name, "row_number": row_idx,
                        "federal_action_obligation": str(fao) if fao is not None else "",
                        "quality_flags": fl, "review_reason": fl,
                        "label_status": "rule_preselected", "human_reviewed": False,
                        "label_taxonomy_version": RULES_VERSION,
                    })
    return {
        "zip": zp.name, "csv": csv_name, "columns": ncols,
        "counts": dict(counts), "flags": dict(flags_c),
        "dataset_type_counts": dict(dataset_c), "obligation_bucket_counts": dict(bucket_c),
        "obligation_direction_counts": dict(direction_c),
        "contract_type_counts": dict(contract_type_c),
        "pricing_type_counts": dict(pricing_type_c),
        "competition_type_counts": dict(competition_type_c),
        "award_type_counts": dict(award_type_c), "idv_type_counts": dict(idv_type_c),
        "assistance_type_counts": dict(assistance_type_c),
        "award_amount_basis_counts": dict(amount_basis_c),
        "award_recipient_basis_counts": dict(recipient_basis_c),
        "action_type_counts": dict(action_type_c),
        "correction_delete_ind_counts": dict(correction_c),
        "fiscal_year_counts": dict(fiscal_year_c),
        "recipient_country_top": recipient_country_c.most_common(50),
        "pop_country_top": pop_country_c.most_common(50),
        "agency_top": agency_c.most_common(100),
        "naics_top": naics_c.most_common(100),
        "psc_top": psc_c.most_common(100),
        "currency_counts": dict(currency_c), "unit_counts": dict(unit_c),
        "nonempty_field_counts": dict(nonempty),
        "action_date_min": action_min, "action_date_max": action_max,
        "samples": samples, "reviews": reviews,
        "key_hash_bytes": key_hashes.tobytes(),
    }


# ---------------------------------------------------------------------------
# Orchestration & reports
# ---------------------------------------------------------------------------
def _inventory(data_dir: Path) -> dict:
    """基于 ZIP 中央目录的只读体量清单（压缩/解压后大小、成员数）。"""
    groups: dict[str, dict] = {}

    def add(group: str, zp: Path):
        with zipfile.ZipFile(zp) as zf:
            infos = [i for i in zf.infolist() if not i.is_dir()]
        g = groups.setdefault(group, {"files": 0, "compressed_bytes": 0, "uncompressed_bytes": 0, "members": 0})
        g["files"] += 1
        g["compressed_bytes"] += sum(i.compress_size for i in infos)
        g["uncompressed_bytes"] += sum(i.file_size for i in infos)
        g["members"] += len(infos)

    root = data_dir / "raw"
    for p in sorted((root / "sec" / "financial_statement_data_sets").glob("*.zip")):
        add("sec_financial_statements", p)
    for name, group in (("companyfacts.zip", "sec_companyfacts"), ("submissions.zip", "sec_submissions")):
        p = root / "sec" / name
        if p.exists():
            add(group, p)
    for p in sorted((root / "usaspending").glob("*.zip")):
        group = "usaspending_assistance" if "assistance" in p.name else "usaspending_contracts"
        add(group, p)
    return groups


def _write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _top_items(d: dict, n: int = 15) -> list[dict]:
    return [{"key": k, "count": v} for k, v in sorted(d.items(), key=lambda kv: kv[1], reverse=True)[:n]]


def _merge_fsds(results: list[dict], sample_limit: int, review_limit: int) -> dict:
    counts = Counter()
    flags = Counter()
    stmt = Counter()
    role = Counter()
    exact_role = Counter()
    unit = Counter()
    unit_type = Counter()
    period = Counter()
    qtrs = Counter()
    form = Counter()
    fy = Counter()
    fp = Counter()
    buckets = Counter()
    tags = Counter()
    samples, reviews = [], []
    dmin, dmax, rmin, rmax = "", "", "", ""
    cik_sum = 0
    for r in results:
        counts.update(r.get("counts", {}))
        flags.update(r.get("flags", {}))
        stmt.update(r.get("statement_counts", {}))
        role.update(r.get("role_counts", {}))
        exact_role.update(r.get("exact_role_counts", {}))
        unit.update(r.get("unit_counts", {}))
        unit_type.update(r.get("unit_type_counts", {}))
        period.update(r.get("period_type_counts", {}))
        qtrs.update(r.get("qtrs_counts", {}))
        form.update(r.get("form_counts", {}))
        fy.update(r.get("fy_counts", {}))
        fp.update(r.get("fp_counts", {}))
        buckets.update(r.get("value_buckets", {}))
        for t, n in r.get("top_tags", []):
            tags[t] += n
        if r.get("date_min") and (not dmin or r["date_min"] < dmin):
            dmin = r["date_min"]
        if r.get("date_max") and (not dmax or r["date_max"] > dmax):
            dmax = r["date_max"]
        if r.get("raw_date_min") and (not rmin or r["raw_date_min"] < rmin):
            rmin = r["raw_date_min"]
        if r.get("raw_date_max") and (not rmax or r["raw_date_max"] > rmax):
            rmax = r["raw_date_max"]
        cik_sum += r.get("distinct_cik_in_zip", 0)
        samples.extend(r.get("samples", []))
        reviews.extend(r.get("reviews", []))
    return {
        "dataset_type": "sec_fsds",
        "source": "SEC EDGAR Financial Statement Data Sets (all quarterly ZIPs)",
        "rules_version": RULES_VERSION,
        "sampling_note": "全量扫描所有已完成 ZIP 的 sub/pre/num；不是抽样计数。clean 样例与人工复核队列按步长抽样导出。",
        "zips_scanned": len(results),
        "counts": {
            "raw_rows": counts.get("raw_rows", 0), "clean_rows": counts.get("clean_rows", 0),
            "quarantine_rows": counts.get("quarantine_rows", 0),
            "sub_rows": counts.get("sub_rows", 0), "pre_rows": counts.get("pre_rows", 0),
        },
        "quality_flags": dict(flags),
        "distributions": {
            "statement_type": dict(stmt), "tag_role": dict(role),
            "concept_role_cn": dict(exact_role), "unit": dict(unit),
            "unit_type": dict(unit_type), "period_type": dict(period),
            "qtrs": dict(qtrs), "form_top": dict(form.most_common(30)),
            "fy": dict(fy), "fp": dict(fp),
        },
        "top_tags": [[t, n] for t, n in tags.most_common(50)],
        "top_tags_covered_rows": sum(n for _, n in tags.most_common(100)),
        "value_buckets": dict(buckets),
        "date_range_valid": [dmin, dmax],
        "date_range_raw": [rmin, rmax],
        "distinct_cik_sum_in_zips": cik_sum,
        "samples": samples[:sample_limit],
        "reviews": reviews[:review_limit],
        "per_zip_summary": [
            {"zip": r["zip"], "bytes": r.get("bytes", 0), "counts": r.get("counts", {}),
             "flags": r.get("flags", {})}
            for r in results
        ],
    }


def _merge_companyfacts(results: list[dict], sample_limit: int, review_limit: int) -> dict:
    counts, flags, role, exact_role, unit, unit_type, tax, period, form, fy, fp, buckets = (Counter() for _ in range(12))
    tags = Counter()
    samples, reviews = [], []
    dmin, dmax = "", ""
    for r in results:
        counts.update(r.get("counts", {}))
        flags.update(r.get("flags", {}))
        role.update(r.get("role_counts", {}))
        exact_role.update(r.get("exact_role_counts", {}))
        unit.update(r.get("unit_counts", {}))
        unit_type.update(r.get("unit_type_counts", {}))
        tax.update(r.get("taxonomy_counts", {}))
        period.update(r.get("period_type_counts", {}))
        form.update(r.get("form_counts", {}))
        fy.update(r.get("fy_counts", {}))
        fp.update(r.get("fp_counts", {}))
        buckets.update(r.get("value_buckets", {}))
        for c, n in r.get("top_concepts", []):
            tags[c] += n
        if r.get("date_min") and (not dmin or r["date_min"] < dmin):
            dmin = r["date_min"]
        if r.get("date_max") and (not dmax or r["date_max"] > dmax):
            dmax = r["date_max"]
        samples.extend(r.get("samples", []))
        reviews.extend(r.get("reviews", []))
    return {
        "dataset_type": "sec_companyfacts",
        "source": "SEC EDGAR XBRL companyfacts.zip",
        "rules_version": RULES_VERSION,
        "sampling_note": "全量扫描 companyfacts.zip 内全部公司 JSON 文件；clean 样例与人工复核队列按步长抽样导出。",
        "counts": {k: counts.get(k, 0) for k in (
            "company_files", "raw_rows", "clean_rows", "quarantine_rows", "invalid_company_json")},
        "quality_flags": dict(flags),
        "distributions": {
            "tag_role": dict(role), "concept_role_cn": dict(exact_role),
            "unit": dict(unit.most_common(50)), "unit_type": dict(unit_type),
            "taxonomy": dict(tax), "period_type": dict(period),
            "form_top": dict(form.most_common(30)), "fy": dict(fy), "fp": dict(fp),
        },
        "top_concepts": [[t, n] for t, n in tags.most_common(50)],
        "top_concepts_covered_rows": sum(n for _, n in tags.most_common(100)),
        "value_buckets": dict(buckets),
        "date_range_valid": [dmin, dmax],
        "samples": samples[:sample_limit],
        "reviews": reviews[:review_limit],
    }


def _merge_submissions(results: list[dict], sample_limit: int, review_limit: int) -> dict:
    counts, flags, form, group, fy, fp, year, rtype, extra = (Counter() for _ in range(9))
    samples, reviews = [], []
    dmin, dmax = "", ""
    for r in results:
        counts.update(r.get("counts", {}))
        flags.update(r.get("flags", {}))
        extra.update(r.get("extra_counts", {}))
        form.update(r.get("form_counts", {}))
        group.update(r.get("form_group_counts", {}))
        fy.update(r.get("fy_counts", {}))
        fp.update(r.get("fp_counts", {}))
        year.update(r.get("filing_year_counts", {}))
        rtype.update(r.get("record_type_counts", {}))
        if r.get("date_min") and (not dmin or r["date_min"] < dmin):
            dmin = r["date_min"]
        if r.get("date_max") and (not dmax or r["date_max"] > dmax):
            dmax = r["date_max"]
        samples.extend(r.get("samples", []))
        reviews.extend(r.get("reviews", []))
    return {
        "dataset_type": "sec_submissions",
        "source": "SEC EDGAR bulk submissions.zip",
        "rules_version": RULES_VERSION,
        "sampling_note": "全量扫描 submissions.zip 内全部 JSON（公司主文件 recent + 追加历史 part 文件）；clean 样例与人工复核队列按步长抽样导出。",
        "counts": {k: counts.get(k, 0) for k in (
            "company_files_primary", "company_files_part", "company_files_other",
            "raw_rows", "clean_rows", "quarantine_rows", "invalid_json")},
        "quality_flags": dict(flags),
        "extra_counts": dict(extra),
        "distributions": {
            "form_top": dict(form.most_common(40)),
            "form_group": dict(group), "fy": dict(fy.most_common(30)), "fp": dict(fp),
            "filing_year": dict(sorted(year.items())),
            "record_type": dict(rtype),
        },
        "date_range_valid": [dmin, dmax],
        "samples": samples[:sample_limit],
        "reviews": reviews[:review_limit],
    }


def _merge_usaspending(results: list[dict], sample_limit: int, review_limit: int) -> dict:
    counts, flags, dataset, bucket, direction = (Counter() for _ in range(5))
    contract_type, pricing, competition, award_type, idv_type = (Counter() for _ in range(5))
    assistance, basis, recipient_basis, action_type, correction, fy = (Counter() for _ in range(6))
    recipient_country, pop_country, agency, naics, psc, currency, unit, nonempty = (Counter() for _ in range(8))
    samples, reviews = [], []
    dmin, dmax = "", ""
    hash_chunks: list[bytes] = []
    row_count_for_cross = 0
    for r in results:
        counts.update(r.get("counts", {}))
        flags.update(r.get("flags", {}))
        dataset.update(r.get("dataset_type_counts", {}))
        bucket.update(r.get("obligation_bucket_counts", {}))
        direction.update(r.get("obligation_direction_counts", {}))
        contract_type.update(r.get("contract_type_counts", {}))
        pricing.update(r.get("pricing_type_counts", {}))
        competition.update(r.get("competition_type_counts", {}))
        award_type.update(r.get("award_type_counts", {}))
        idv_type.update(r.get("idv_type_counts", {}))
        assistance.update(r.get("assistance_type_counts", {}))
        basis.update(r.get("award_amount_basis_counts", {}))
        recipient_basis.update(r.get("award_recipient_basis_counts", {}))
        action_type.update(r.get("action_type_counts", {}))
        correction.update(r.get("correction_delete_ind_counts", {}))
        fy.update(r.get("fiscal_year_counts", {}))
        recipient_country.update(dict(r.get("recipient_country_top", [])))
        pop_country.update(dict(r.get("pop_country_top", [])))
        agency.update(dict(r.get("agency_top", [])))
        naics.update(dict(r.get("naics_top", [])))
        psc.update(dict(r.get("psc_top", [])))
        currency.update(r.get("currency_counts", {}))
        unit.update(r.get("unit_counts", {}))
        nonempty.update(r.get("nonempty_field_counts", {}))
        if r.get("action_date_min") and (not dmin or r["action_date_min"] < dmin):
            dmin = r["action_date_min"]
        if r.get("action_date_max") and (not dmax or r["action_date_max"] > dmax):
            dmax = r["action_date_max"]
        samples.extend(r.get("samples", []))
        reviews.extend(r.get("reviews", []))
        if r.get("key_hash_bytes"):
            hash_chunks.append(r["key_hash_bytes"])
            row_count_for_cross += r.get("counts", {}).get("raw_rows", 0)

    cross_dup_rows = None
    try:
        import numpy as np

        if hash_chunks:
            arr = np.frombuffer(b"".join(hash_chunks), dtype=np.uint64)
            if len(arr):
                uniq = len(np.unique(arr))
                cross_dup_rows = int(len(arr) - uniq)
    except Exception:
        cross_dup_rows = None

    raw_rows = counts.get("raw_rows", 0)
    clean_rows = counts.get("clean_rows", 0)
    quarantine_rows = counts.get("quarantine_rows", 0)
    return {
        "dataset_type": "usaspending_contracts+assistance",
        "source": "USAspending Award Data Archive (Contracts Delta + Assistance Delta)",
        "rules_version": RULES_VERSION,
        "sampling_note": "全量扫描 Contracts Delta 与 Assistance Delta 的 ZIP 内全部 CSV；clean 样例与人工复核队列按步长抽样导出。",
        "counts": {
            "raw_rows": raw_rows, "clean_rows": clean_rows,
            "quarantine_rows": quarantine_rows,
            "csv_files": len(results),
        },
        "dataset_type_counts": dict(dataset),
        "quality_flags": dict(flags),
        "distributions": {
            "obligation_bucket": dict(bucket), "obligation_direction": dict(direction),
            "contract_type_top": dict(contract_type.most_common(30)),
            "pricing_type_top": dict(pricing.most_common(20)),
            "competition_type_top": dict(competition.most_common(20)),
            "award_type_top": dict(award_type.most_common(20)),
            "idv_type_top": dict(idv_type.most_common(20)),
            "assistance_type_top": dict(assistance.most_common(30)),
            "award_amount_basis_top": dict(basis.most_common(20)),
            "award_recipient_basis_top": dict(recipient_basis.most_common(20)),
            "action_type_top": dict(action_type.most_common(30)),
            "correction_delete_ind": dict(correction.most_common(20)),
            "fiscal_year": dict(fy.most_common(50)),
            "currency": dict(currency.most_common(20)),
            "unit": dict(unit.most_common(20)),
        },
        "top_recipient_countries": [[k, v] for k, v in recipient_country.most_common(20)],
        "top_pop_countries": [[k, v] for k, v in pop_country.most_common(20)],
        "top_agencies": [[k, v] for k, v in agency.most_common(20)],
        "top_naics": [[k, v] for k, v in naics.most_common(20)],
        "top_psc": [[k, v] for k, v in psc.most_common(20)],
        "nonempty_field_rates": {
            k: round(v / raw_rows, 6) if raw_rows else None
            for k, v in sorted(nonempty.items())
        },
        "action_date_range_valid": [dmin, dmax],
        "cross_file_duplicate_key_rows_estimate": cross_dup_rows,
        "samples": samples[:sample_limit],
        "reviews": reviews[:review_limit],
        "per_csv_summary": [
            {"zip": r.get("zip"), "csv": r.get("csv"), "columns": r.get("columns"),
             "counts": r.get("counts", {}), "flags": r.get("flags", {})}
            for r in results
        ],
    }


def _fmt_int(n) -> str:
    return f"{int(n):,}" if isinstance(n, (int, float)) else str(n)


def _render_report(summary: dict, inventory: dict) -> str:
    lines = [
        "# 全量公开财务/合同数据清洗、规则预标注与画像报告",
        "",
        f"- 生成时间：{summary['generated_at']}",
        f"- 规则版本：`{RULES_VERSION}`；标签均为规则预标注（`label_status=rule_preselected`、`human_reviewed=false`），不是人工金标",
        "- 口径：全量流式扫描所有已完成原始文件；`clean` 样例与 `human_review_queue` 为按步长抽样导出，不冒充全量落库行",
        "- 单位口径 v2：ISO 4217 主要币种按合法币种处理（修正旧 v1 把 CAD/EUR/CNY 判成 unknown_unit 的问题）；空值与非空非法值分开标记",
        "",
        "## 1. 原始体量清单（ZIP 中央目录统计）",
        "",
        "| 数据集 | 文件数 | 成员数 | 压缩后 GiB | 解压后 GiB |",
        "|---|---:|---:|---:|---:|",
    ]
    tot_files = tot_comp = tot_uncomp = tot_members = 0
    for g, v in inventory.items():
        lines.append(
            f"| {g} | {v['files']:,} | {v['members']:,} | "
            f"{v['compressed_bytes'] / 1024 ** 3:.2f} | {v['uncompressed_bytes'] / 1024 ** 3:.2f} |"
        )
        tot_files += v["files"]; tot_members += v["members"]
        tot_comp += v["compressed_bytes"]; tot_uncomp += v["uncompressed_bytes"]
    lines.append(f"| **合计** | **{tot_files:,}** | **{tot_members:,}** | **{tot_comp / 1024 ** 3:.2f}** | **{tot_uncomp / 1024 ** 3:.2f}** |")
    lines += [
        "",
        "## 2. 全量清洗与规则预标注总表",
        "",
        "| 数据集 | 原始行/记录 | 清洗后 clean | 隔离 quarantine | 隔离率 |",
        "|---|---:|---:|---:|---:|",
    ]
    for key in ("sec_fsds", "sec_companyfacts", "sec_submissions", "usaspending"):
        s = summary["sources"].get(key)
        if not s:
            continue
        c = s["counts"]
        raw = c.get("raw_rows", 0); clean = c.get("clean_rows", 0); q = c.get("quarantine_rows", 0)
        rate = (q / raw) if raw else 0
        lines.append(f"| {s['dataset_type']} | {raw:,} | {clean:,} | {q:,} | {rate * 100:.2f}% |")

    for key, title in (
        ("sec_fsds", "3. SEC FSDS（全量 71 个季度 ZIP）"),
        ("sec_companyfacts", "4. SEC companyfacts（全量）"),
        ("sec_submissions", "5. SEC submissions（全量）"),
        ("usaspending", "6. USAspending Contracts + Assistance（全量）"),
    ):
        s = summary["sources"].get(key)
        if not s:
            continue
        lines += ["", f"## {title}", "", f"- {s.get('sampling_note', '')}",
                  f"- 质量标记：`{json.dumps(s.get('quality_flags', {}), ensure_ascii=False)}`"]
        c = s["counts"]
        lines.append(f"- 计数：`{json.dumps(c, ensure_ascii=False)}`")
        dist = s.get("distributions", {})
        for dname, dv in dist.items():
            if not isinstance(dv, dict) or not dv:
                continue
            lines += ["", f"### {dname}", "", "| 值 | 数量 |", "|---|---:|"]
            for k, v in sorted(dv.items(), key=lambda kv: kv[1], reverse=True)[:15]:
                lines.append(f"| {str(k)[:80]} | {_fmt_int(v)} |")
        if s.get("top_tags"):
            lines += ["", "### Top 科目 tag", "", "| tag | 行数 |", "|---|---:|"]
            for t, n in s["top_tags"][:20]:
                lines.append(f"| {t} | {n:,} |")
        if s.get("top_concepts"):
            lines += ["", "### Top concepts", "", "| concept | 行数 |", "|---|---:|"]
            for t, n in s["top_concepts"][:20]:
                lines.append(f"| {t} | {n:,} |")
        if s.get("top_agencies"):
            lines += ["", "### Top 授标机构", "", "| 机构 | 行数 |", "|---|---:|"]
            for t, n in s["top_agencies"][:10]:
                lines.append(f"| {str(t)[:80]} | {n:,} |")
        for rk in ("date_range_valid", "date_range_raw", "action_date_range_valid"):
            if s.get(rk):
                lines.append(f"- {rk}：{s[rk]}")
        if s.get("cross_file_duplicate_key_rows_estimate") is not None:
            lines.append(f"- 跨 CSV 文件重复业务键多余行（全局哈希去重估算）：{s['cross_file_duplicate_key_rows_estimate']}")
        lines.append("")

    lines += [
        "## 7. 输出产物",
        "",
        "- `all_summary.json`：机器可读全量摘要",
        "- `inventory.json`：原始文件压缩/解压体量清单",
        "- `clean_samples.jsonl.gz`：各源 clean 抽样（带规则标注）",
        "- `human_review_queue.jsonl`：分层人工复核候选（不是人工金标）",
        "- `full_cleaning_report.md`：本报告",
        "",
        "## 8. 边界声明",
        "",
        "> 以上数据均来自 SEC EDGAR 公开申报与 USAspending 美国联邦合同/援助归档，不是中国企业内部合同/付款/审批数据，也不是任何客户真实业务数据；清洗与标注是规则预标注，人工复核前不得称为人工金标。",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="全量公开财务/合同数据清洗、规则预标注与画像审计")
    ap.add_argument("--data-dir", default=str(DEFAULT_DATA_DIR))
    ap.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR))
    ap.add_argument("--sources", default="fsds,companyfacts,submissions,usaspending")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--fsds-workers", type=int, default=0, help="0=沿用 --workers")
    ap.add_argument("--companyfacts-workers", type=int, default=0, help="0=沿用 --workers")
    ap.add_argument("--usa-workers", type=int, default=0, help="0=沿用 --workers")
    ap.add_argument("--submissions-workers", type=int, default=2)
    ap.add_argument("--max-date", default=datetime.now(timezone.utc).strftime("%Y%m%d"))
    ap.add_argument("--sample-stride", type=int, default=0, help="0=按数据源自动")
    ap.add_argument("--sample-limit", type=int, default=30000)
    ap.add_argument("--review-limit", type=int, default=1000)
    ap.add_argument("--max-zips", type=int, default=0, help="FSDS 最多处理 ZIP 数，0=全部（仅测试用）")
    ap.add_argument("--max-company-files", type=int, default=0, help="companyfacts 最多公司文件数，0=全部（仅测试用）")
    ap.add_argument("--max-submission-files", type=int, default=0, help="submissions 最多文件数，0=全部（仅测试用）")
    ap.add_argument("--max-usa-csv", type=int, default=0, help="USAspending 最多 CSV 数，0=全部（仅测试用）")
    args = ap.parse_args()

    t_start = time.perf_counter()
    data_dir = Path(args.data_dir)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    selected = {s.strip() for s in args.sources.split(",") if s.strip()}
    summary: dict = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "rules_version": RULES_VERSION,
        "data_dir": str(data_dir),
        "sources": {},
    }
    samples_all: list[dict] = []
    reviews_all: list[dict] = []

    inventory = _inventory(data_dir)
    _write_json(out_dir / "inventory.json", inventory)

    def log(msg: str):
        print(msg, flush=True)

    # ---- FSDS ----
    if "fsds" in selected:
        t0 = time.perf_counter()
        root = data_dir / "raw" / "sec" / "financial_statement_data_sets"
        zips = sorted(root.glob("*.zip"))
        if args.max_zips:
            zips = zips[-args.max_zips:]
        stride = args.sample_stride or 5000
        fsds_workers = args.fsds_workers or args.workers
        log(f"[fsds] zips={len(zips)} workers={fsds_workers} start")
        tasks = [(str(p), args.max_date, stride, 600, 60) for p in zips]
        results = []
        if fsds_workers <= 1:
            for i, task in enumerate(tasks, 1):
                results.append(_fsds_worker(task))
                if i % 10 == 0 or i == len(tasks):
                    log(f"[fsds] {i}/{len(tasks)} done {time.perf_counter() - t0:.1f}s")
        else:
            with ProcessPoolExecutor(max_workers=fsds_workers) as ex:
                futs = {ex.submit(_fsds_worker, task): task[0] for task in tasks}
                done = 0
                for fut in as_completed(futs):
                    results.append(fut.result())
                    done += 1
                    if done % 10 == 0 or done == len(tasks):
                        log(f"[fsds] {done}/{len(tasks)} done {time.perf_counter() - t0:.1f}s")
        fsds = _merge_fsds(results, args.sample_limit, args.review_limit)
        fsds["elapsed_sec"] = round(time.perf_counter() - t0, 2)
        summary["sources"]["sec_fsds"] = fsds
        samples_all.extend(fsds.pop("samples", []))
        reviews_all.extend(fsds.pop("reviews", []))
        _write_json(out_dir / "fsds_summary.json", fsds)
        log(f"[fsds] raw={fsds['counts'].get('raw_rows')} clean={fsds['counts'].get('clean_rows')} "
            f"q={fsds['counts'].get('quarantine_rows')} elapsed={fsds['elapsed_sec']}s")

    # ---- companyfacts ----
    if "companyfacts" in selected:
        t0 = time.perf_counter()
        zp = data_dir / "raw" / "sec" / "companyfacts.zip"
        if zp.exists():
            with zipfile.ZipFile(zp) as zf:
                names = [i.filename for i in zf.infolist()
                         if not i.is_dir() and i.filename.lower().endswith(".json")]
            if args.max_company_files:
                names = names[:args.max_company_files]
            workers = max(1, args.companyfacts_workers or args.workers)
            chunks = [names[i::workers] for i in range(workers)]
            stride = args.sample_stride or 5000
            log(f"[companyfacts] files={len(names)} workers={workers} start")
            tasks = [(str(zp), ch, args.max_date, stride, 6000, 150) for ch in chunks if ch]
            results = []
            if len(tasks) == 1:
                results.append(_companyfacts_worker(tasks[0]))
            else:
                with ProcessPoolExecutor(max_workers=len(tasks)) as ex:
                    futs = [ex.submit(_companyfacts_worker, t) for t in tasks]
                    done = 0
                    for fut in as_completed(futs):
                        results.append(fut.result())
                        done += 1
                        log(f"[companyfacts] worker {done}/{len(tasks)} done {time.perf_counter() - t0:.1f}s")
            cf = _merge_companyfacts(results, args.sample_limit, args.review_limit)
            cf["elapsed_sec"] = round(time.perf_counter() - t0, 2)
            summary["sources"]["sec_companyfacts"] = cf
            samples_all.extend(cf.pop("samples", []))
            reviews_all.extend(cf.pop("reviews", []))
            _write_json(out_dir / "companyfacts_summary.json", cf)
            log(f"[companyfacts] raw={cf['counts'].get('raw_rows')} clean={cf['counts'].get('clean_rows')} "
                f"q={cf['counts'].get('quarantine_rows')} elapsed={cf['elapsed_sec']}s")
        else:
            log("[companyfacts] zip not found, skipped")

    # ---- submissions ----
    if "submissions" in selected:
        t0 = time.perf_counter()
        zp = data_dir / "raw" / "sec" / "submissions.zip"
        if zp.exists():
            with zipfile.ZipFile(zp) as zf:
                total_json = sum(1 for i in zf.infolist()
                                 if not i.is_dir() and i.filename.lower().endswith(".json"))
            total = min(total_json, args.max_submission_files) if args.max_submission_files else total_json
            workers = max(1, min(args.submissions_workers, args.workers))
            stride = args.sample_stride or 1000
            log(f"[submissions] files={total}/{total_json} workers={workers} start")
            tasks = []
            for w in range(workers):
                s_idx = total * w // workers
                e_idx = total * (w + 1) // workers
                if e_idx > s_idx:
                    tasks.append((str(zp), s_idx, e_idx, args.max_date, stride, 10000, 150))
            results = []
            if len(tasks) == 1:
                results.append(_submissions_worker(tasks[0]))
            else:
                with ProcessPoolExecutor(max_workers=len(tasks)) as ex:
                    futs = [ex.submit(_submissions_worker, t) for t in tasks]
                    done = 0
                    for fut in as_completed(futs):
                        results.append(fut.result())
                        done += 1
                        log(f"[submissions] worker {done}/{len(tasks)} done {time.perf_counter() - t0:.1f}s")
            sm = _merge_submissions(results, args.sample_limit, args.review_limit)
            sm["elapsed_sec"] = round(time.perf_counter() - t0, 2)
            summary["sources"]["sec_submissions"] = sm
            samples_all.extend(sm.pop("samples", []))
            reviews_all.extend(sm.pop("reviews", []))
            _write_json(out_dir / "submissions_summary.json", sm)
            log(f"[submissions] raw={sm['counts'].get('raw_rows')} clean={sm['counts'].get('clean_rows')} "
                f"q={sm['counts'].get('quarantine_rows')} elapsed={sm['elapsed_sec']}s")
        else:
            log("[submissions] zip not found, skipped")

    # ---- USAspending ----
    if "usaspending" in selected:
        t0 = time.perf_counter()
        root = data_dir / "raw" / "usaspending"
        tasks = []
        for zp in sorted(root.glob("*.zip")):
            with zipfile.ZipFile(zp) as zf:
                csv_names = [n for n in zf.namelist()
                             if n.lower().endswith(".csv") and not n.endswith("/")]
            for name in csv_names:
                tasks.append((str(zp), name, args.max_date, args.sample_stride or 1000, 3000, 80))
        if args.max_usa_csv:
            tasks = tasks[:args.max_usa_csv]
        if tasks:
            usa_workers = args.usa_workers or args.workers
            log(f"[usaspending] csv_files={len(tasks)} workers={usa_workers} start")
            results = []
            if usa_workers <= 1:
                for i, task in enumerate(tasks, 1):
                    results.append(_usa_worker(task))
                    log(f"[usaspending] {i}/{len(tasks)} done {time.perf_counter() - t0:.1f}s")
            else:
                with ProcessPoolExecutor(max_workers=usa_workers) as ex:
                    futs = [ex.submit(_usa_worker, t) for t in tasks]
                    done = 0
                    for fut in as_completed(futs):
                        results.append(fut.result())
                        done += 1
                        log(f"[usaspending] {done}/{len(tasks)} done {time.perf_counter() - t0:.1f}s")
            usa = _merge_usaspending(results, args.sample_limit, args.review_limit)
            usa["elapsed_sec"] = round(time.perf_counter() - t0, 2)
            summary["sources"]["usaspending"] = usa
            samples_all.extend(usa.pop("samples", []))
            reviews_all.extend(usa.pop("reviews", []))
            _write_json(out_dir / "usaspending_summary.json", usa)
            log(f"[usaspending] raw={usa['counts'].get('raw_rows')} clean={usa['counts'].get('clean_rows')} "
                f"q={usa['counts'].get('quarantine_rows')} elapsed={usa['elapsed_sec']}s")
        else:
            log("[usaspending] no csv found, skipped")

    summary["elapsed_sec"] = round(time.perf_counter() - t_start, 2)
    _write_json(out_dir / "all_summary.json", summary)

    with gzip.open(out_dir / "clean_samples.jsonl.gz", "wt", encoding="utf-8") as f:
        for rec in samples_all:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    with (out_dir / "human_review_queue.jsonl").open("w", encoding="utf-8") as f:
        for rec in reviews_all:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    report = _render_report(summary, inventory)
    (out_dir / "full_cleaning_report.md").write_text(report, encoding="utf-8")
    log(json.dumps({
        "ok": True,
        "out_dir": str(out_dir),
        "elapsed_sec": summary["elapsed_sec"],
        "clean_samples": len(samples_all),
        "review_candidates": len(reviews_all),
        "sources": {k: v["counts"] for k, v in summary["sources"].items()},
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
