#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""公开财务/合同数据的清洗 + 规则预标注 + 人工复核候选导出。

数据源（均为官方公开数据，下载目录在仓库外，不抓取企业内部数据）：
  1. SEC Financial Statement Data Sets（FSDS，季度 ZIP：sub/pre/num 制表符文件）
     → cleaned_num.jsonl.gz / quarantine.jsonl.gz / human_review_queue.jsonl / label_summary.json / cleaning_report.md
  2. SEC companyfacts.zip（XBRL 公司事实 JSON 归档）
     → <out>/companyfacts/cleaned_facts.jsonl.gz / quarantine_facts.jsonl.gz / ...
  3. SEC submissions.zip（EDGAR 公司主数据 + 最近申报记录）
     → <out>/submissions/cleaned_filings.jsonl.gz / quarantine_filings.jsonl.gz / ...
  4. USAspending Award Data Archive 合同/援助归档（ZIP 内压缩 CSV：
     FY(All)_All_Contracts_*.zip 与 FY(All)_All_Assistance_*.zip，按表头自动识别）
     → <out>/usaspending/cleaned_contracts.jsonl.gz / quarantine_contracts.jsonl.gz / ...
     （仅选 --sources usaspending 时直接写 <out>/，便于单独试点）

流程：
  原始 ZIP → 清洗（数值/日期/单位/币种/金额/去重）→ 规则预标注（报表类型/科目角色/期间类型；
  合同类型/定价方式/竞争方式/金额方向与分档）→ clean 数据 / quarantine 隔离数据 /
  human_review_queue 人工抽检队列 / label_summary.json / cleaning_report.md。

说明：这里的标注一律是“规则预标注”（label_status=rule_preselected，human_reviewed=false），
不是人工金标；异常样本、unknown/缺失标签样本进入人工复核队列。
"""
from __future__ import annotations

import argparse
import csv
import gzip
import io
import json
import zipfile
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

DEFAULT_DATA_DIR = Path(r"C:\Users\26647\Desktop\chatbi_public_data")
DEFAULT_OUT_DIR = DEFAULT_DATA_DIR / "derived" / "cleaning_pilot"
STATEMENT_CN = {"BS": "资产负债表", "IS": "利润表", "CF": "现金流量表", "EQ": "所有者权益变动表", "CI": "综合收益表", "SI": "补充信息表", "UN": "未分类"}
KNOW_UNITS = {"USD", "USD/shares", "shares", "pure", "%", "USD/share"}
CONCEPT_ROLE = {
    "Assets": "资产", "Liabilities": "负债", "StockholdersEquity": "所有者权益",
    "CashAndCashEquivalentsAtCarryingValue": "现金及现金等价物",
    "AccountsReceivableNetCurrent": "应收账款", "AccountsPayableCurrent": "应付账款",
    "Revenues": "营业收入", "RevenueFromContractWithCustomerExcludingAssessedTax": "营业收入",
    "CostOfRevenue": "营业成本", "OperatingIncomeLoss": "营业利润",
    "NetIncomeLoss": "净利润", "ProfitLoss": "净利润",
    "NetCashProvidedByUsedInOperatingActivities": "经营活动现金流",
    "PaymentsToAcquirePropertyPlantAndEquipment": "购建固定资产支出",
    "IncomeTaxExpenseBenefit": "所得税费用",
    "CommonStockSharesOutstanding": "流通股数",
}


def iter_csv(zf: zipfile.ZipFile, name: str, max_rows: int):
    with zf.open(name) as raw:
        text = io.TextIOWrapper(raw, encoding="utf-8", errors="ignore", newline="")
        reader = csv.DictReader(text, delimiter="\t")
        for i, row in enumerate(reader):
            if max_rows and i >= max_rows:
                break
            yield row


def parse_date(s: str, max_yyyymmdd: str) -> bool:
    s = (s or "").strip()
    if len(s) != 8 or not s.isdigit():
        return False
    if s < "19900101" or s > max_yyyymmdd:
        return False
    try:
        datetime.strptime(s, "%Y%m%d")
        return True
    except ValueError:
        return False


def parse_amount(s: str):
    s = (s or "").strip().replace(",", "").replace("$", "")
    if not s:
        return None
    try:
        value = Decimal(s)
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def parse_iso_date(s: str, max_yyyymmdd: str):
    """解析 YYYY-MM-DD 或 YYYYMMDD；非法/早于 1990/晚于采集日返回 None，否则返回 YYYYMMDD。"""
    s = (s or "").strip()
    if not s:
        return None
    text = s[:10] if len(s) >= 10 and s[4] == "-" and s[7] == "-" else s
    fmt = "%Y-%m-%d" if "-" in text else "%Y%m%d"
    if fmt == "%Y%m%d" and (len(text) != 8 or not text.isdigit()):
        return None
    try:
        dt = datetime.strptime(text, fmt)
    except ValueError:
        return None
    ymd = dt.strftime("%Y%m%d")
    if ymd < "19900101" or ymd > max_yyyymmdd:
        return None
    return ymd


def clean_and_label(
    data_dir: Path,
    out_dir: Path,
    max_zips: int,
    max_rows: int,
    max_date: str,
    review_limit: int,
) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    root = data_dir / "raw" / "sec" / "financial_statement_data_sets"
    zips = sorted(root.glob("*.zip"), reverse=True)
    if max_zips:
        zips = zips[:max_zips]
    counts = Counter()
    stmt_counts = Counter()
    role_counts = Counter()
    flag_counts = Counter()
    seen = set()
    reviewed = 0
    clean_path = out_dir / "cleaned_num.jsonl.gz"
    quar_path = out_dir / "quarantine.jsonl.gz"
    review_path = out_dir / "human_review_queue.jsonl"
    with gzip.open(clean_path, "wt", encoding="utf-8") as clean_f, \
            gzip.open(quar_path, "wt", encoding="utf-8") as quar_f, \
            review_path.open("w", encoding="utf-8") as review_f:
        for zp in zips:
            seen.clear()  # 每个申报包独立去重，避免全量扫描内存无限增长
            with zipfile.ZipFile(zp) as zf:
                names = set(zf.namelist())
                sub_map = {}
                if "sub.txt" in names:
                    for r in iter_csv(zf, "sub.txt", max_rows):
                        if r.get("adsh"):
                            sub_map[r["adsh"]] = {
                                "form": r.get("form", ""), "period": r.get("period", ""),
                                "fy": r.get("fy", ""), "fp": r.get("fp", ""),
                            }
                pre_map = {}
                if "pre.txt" in names:
                    for r in iter_csv(zf, "pre.txt", max_rows):
                        adsh, tag = r.get("adsh", ""), r.get("tag", "")
                        if adsh and tag:
                            pre_map[(adsh, tag)] = r.get("stmt", "") or "UN"
                if "num.txt" not in names:
                    continue
                for r in iter_csv(zf, "num.txt", max_rows):
                    counts["raw_rows"] += 1
                    adsh, tag = r.get("adsh", ""), r.get("tag", "")
                    ddate, qtrs, uom = r.get("ddate", ""), r.get("qtrs", ""), r.get("uom", "")
                    segments, coreg, version = r.get("segments", ""), r.get("coreg", ""), r.get("version", "")
                    value = parse_amount(r.get("value", ""))
                    flags = []
                    if value is None:
                        flags.append("invalid_value")
                    if not parse_date(ddate, max_date):
                        flags.append("invalid_date")
                    if uom not in KNOW_UNITS:
                        flags.append("unknown_unit")
                    key = (adsh, tag, version, ddate, qtrs, uom, segments, coreg)
                    if key in seen:
                        flags.append("duplicate")
                    seen.add(key)
                    stmt = pre_map.get((adsh, tag), "UN")
                    if stmt not in STATEMENT_CN:
                        stmt = "UN"
                    role = CONCEPT_ROLE.get(tag, "其他")
                    period_type = "instant" if qtrs in ("0", "") else "duration"
                    rec = {
                        "source_zip": zp.name,
                        "adsh": adsh,
                        "tag": tag,
                        "ddate": ddate,
                        "qtrs": qtrs,
                        "uom": uom,
                        "segments": segments,
                        "coreg": coreg,
                        "version": version,
                        "value": str(value) if value is not None else "",
                        "form": sub_map.get(adsh, {}).get("form", ""),
                        "fy": sub_map.get(adsh, {}).get("fy", ""),
                        "fp": sub_map.get(adsh, {}).get("fp", ""),
                        "statement_type": stmt,
                        "statement_cn": STATEMENT_CN.get(stmt, "未分类"),
                        "concept_role": role,
                        "period_type": period_type,
                        "quality_flags": flags,
                        "label_status": "rule_preselected",
                        "human_reviewed": False,
                        "label_taxonomy_version": "v1",
                    }
                    stmt_counts[stmt] += 1
                    role_counts[role] += 1
                    if flags:
                        flag_counts.update(flags)
                        counts["quarantine_rows"] += 1
                        quar_f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                    else:
                        counts["clean_rows"] += 1
                        clean_f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                    # 人工复核候选：未知科目、异常值/格式、非标准单位，或定期随机抽样
                    need_review = bool(flags) or role == "其他" or uom not in KNOW_UNITS
                    if need_review and reviewed < review_limit:
                        review_f.write(json.dumps({**rec, "review_reason": flags or ["unknown_concept"]}, ensure_ascii=False) + "\n")
                        reviewed += 1
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": "SEC EDGAR Financial Statement Data Sets",
        "sampling_note": f"每个 ZIP 每文件最多采样 {max_rows} 行；标签为规则预标注，不是人工金标",
        "zips_scanned": len(zips),
        "counts": dict(counts),
        "statement_counts": dict(stmt_counts),
        "role_counts": dict(role_counts),
        "quality_flags": dict(flag_counts),
        "human_review_exported": reviewed,
        "label_schema": {
            "statement_type": STATEMENT_CN,
            "concept_role_sample": CONCEPT_ROLE,
            "period_type": {"instant": "时点（qtrs=0）", "duration": "期间累计（qtrs>0）"},
            "quality_flags": ["invalid_value", "invalid_date", "unknown_unit", "duplicate"],
            "label_status": "rule_preselected；人工复核前不能称为人工金标",
        },
    }
    (out_dir / "label_summary.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        "# SEC 公开财务数据清洗与规则预标注报告", "",
        f"- 生成时间：{payload['generated_at']}",
        f"- 扫描 ZIP：{len(zips)}",
        f"- 说明：{payload['sampling_note']}",
        f"- 原始采样行：{counts.get('raw_rows', 0)}",
        f"- 清洗后：{counts.get('clean_rows', 0)}；隔离：{counts.get('quarantine_rows', 0)}",
        f"- 人工复核候选导出：{reviewed}", "",
        "## 报表类型分布", "", "| 类型 | 行数 |", "|---|---:|",
    ]
    for k, v in stmt_counts.most_common():
        lines.append(f"| {k} {STATEMENT_CN.get(k, '')} | {v} |")
    lines += ["", "## 科目角色分布（Top 10）", "", "| 角色 | 行数 |", "|---|---:|"]
    for k, v in role_counts.most_common(10):
        lines.append(f"| {k} | {v} |")
    lines += ["", "## 清洗规则", "",
              "- 无效数值：无法解析为 Decimal → `invalid_value`，进隔离文件；",
              "- 异常日期：非 8 位、早于 1990 或晚于采集日 → `invalid_date`，进隔离文件；",
              "- 非标准单位：不在 USD/shares/pure 等白名单 → `unknown_unit`；",
              "- 重复：`(adsh, tag, version, ddate, qtrs, uom, segments, coreg)` 全字段重复才 → `duplicate`（避免把不同分部/重述误判重复）；",
              "- 标注是规则预标注：`label_status=rule_preselected`，`human_reviewed=false`；未知科目与异常样本导出到 `human_review_queue.jsonl` 待人工抽检。"]
    (out_dir / "cleaning_report.md").write_text("\n".join(lines), encoding="utf-8")
    return payload


def _safe_json_load(zf: zipfile.ZipFile, name: str):
    try:
        return json.loads(zf.open(name).read().decode("utf-8", errors="ignore"))
    except Exception:
        return None


def clean_companyfacts(data_dir: Path, out_dir: Path, max_files: int, max_rows: int,
                       max_date: str, review_limit: int) -> dict:
    """清洗 SEC companyfacts.zip：扁平化成 fact 行，规则预标注 + 隔离 + 人工复核候选。"""
    zp = data_dir / "raw" / "sec" / "companyfacts.zip"
    if not zp.exists():
        return {"skipped": "companyfacts.zip 尚未下载"}
    out_dir.mkdir(parents=True, exist_ok=True)
    counts, roles, flags = Counter(), Counter(), Counter()
    seen = set()
    reviewed = 0
    with gzip.open(out_dir / "cleaned_facts.jsonl.gz", "wt", encoding="utf-8") as cf, \
            gzip.open(out_dir / "quarantine_facts.jsonl.gz", "wt", encoding="utf-8") as qf, \
            (out_dir / "human_review_queue.jsonl").open("w", encoding="utf-8") as rf:
        with zipfile.ZipFile(zp) as zf:
            names = [n for n in zf.namelist() if n.endswith(".json")]
            if max_files:
                names = names[:max_files]
            for name in names:
                if max_rows and counts["raw_rows"] >= max_rows:
                    break
                obj = _safe_json_load(zf, name)
                if not isinstance(obj, dict):
                    counts["invalid_company_json"] += 1
                    continue
                counts["company_files"] += 1
                cik = str(obj.get("cik", ""))
                entity = obj.get("entityName", "")
                facts = obj.get("facts") or {}
                for taxonomy, concepts in facts.items():
                    if max_rows and counts["raw_rows"] >= max_rows:
                        break
                    if not isinstance(concepts, dict):
                        continue
                    for concept, meta in concepts.items():
                        if max_rows and counts["raw_rows"] >= max_rows:
                            break
                        units = (meta or {}).get("units") or {}
                        for unit, rows in units.items():
                            if max_rows and counts["raw_rows"] >= max_rows:
                                break
                            for r in rows or []:
                                if max_rows and counts["raw_rows"] >= max_rows:
                                    break
                                counts["raw_rows"] += 1
                                val = parse_amount(str(r.get("val", "")))
                                end = str(r.get("end", "")).replace("-", "")
                                start = str(r.get("start", "")).replace("-", "")
                                fl = []
                                if val is None:
                                    fl.append("invalid_value")
                                if not parse_date(end, max_date):
                                    fl.append("invalid_date")
                                if unit not in KNOW_UNITS:
                                    fl.append("unknown_unit")
                                key = (cik, taxonomy, concept, unit, end, start, r.get("accn", ""))
                                if key in seen:
                                    fl.append("duplicate")
                                seen.add(key)
                                rec = {
                                    "dataset_type": "sec_companyfacts",
                                    "cik": cik, "entity_name": entity,
                                    "taxonomy": taxonomy, "tag": concept,
                                    "unit": unit, "value": str(val) if val is not None else "",
                                    "start": start, "end": end, "form": r.get("form", ""),
                                    "fy": r.get("fy", ""), "fp": r.get("fp", ""),
                                    "frame": r.get("frame", ""), "accn": r.get("accn", ""),
                                    "statement_type": "FACT",
                                    "concept_role": CONCEPT_ROLE.get(concept, "其他"),
                                    "period_type": "duration" if start else "instant",
                                    "quality_flags": fl,
                                    "label_status": "rule_preselected", "human_reviewed": False,
                                    "label_taxonomy_version": "v1",
                                }
                                roles[rec["concept_role"]] += 1
                                if fl:
                                    flags.update(fl)
                                    counts["quarantine_rows"] += 1
                                    qf.write(json.dumps(rec, ensure_ascii=False) + "\n")
                                else:
                                    counts["clean_rows"] += 1
                                    cf.write(json.dumps(rec, ensure_ascii=False) + "\n")
                                if (fl or rec["concept_role"] == "其他") and reviewed < review_limit:
                                    rf.write(json.dumps({**rec, "review_reason": fl or ["unknown_concept"]}, ensure_ascii=False) + "\n")
                                    reviewed += 1
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "dataset_type": "sec_companyfacts",
        "source": "SEC companyfacts.zip",
        "sampling_note": f"最多 {max_files or '全部'} 个公司文件、{max_rows or '全部'} 条 fact；规则预标注",
        "counts": dict(counts), "role_counts": dict(roles), "quality_flags": dict(flags),
        "human_review_exported": reviewed,
    }
    (out_dir / "label_summary.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    # 写一个所有源共享的清洗说明
    (out_dir / "cleaning_report.md").write_text(
        "# SEC companyfacts 清洗与规则预标注报告\n\n"
        f"- 原始 fact：{counts.get('raw_rows', 0)}\n- clean：{counts.get('clean_rows', 0)}\n"
        f"- quarantine：{counts.get('quarantine_rows', 0)}\n- 人工复核候选：{reviewed}\n\n"
        "规则：数值无效、日期无效、单位未知、完全重复；标签为规则预标注，`human_reviewed=false`。\n",
        encoding="utf-8",
    )
    return payload


def clean_submissions(data_dir: Path, out_dir: Path, max_files: int, max_rows: int,
                      max_date: str, review_limit: int) -> dict:
    """清洗 SEC submissions.zip：公司主数据 + 最近申报记录，规则标注表单类型。"""
    zp = data_dir / "raw" / "sec" / "submissions.zip"
    if not zp.exists():
        return {"skipped": "submissions.zip 尚未下载"}
    out_dir.mkdir(parents=True, exist_ok=True)
    counts, forms, flags = Counter(), Counter(), Counter()
    reviewed = 0
    FORM_GROUP = {
        "10-K": "annual", "10-K/A": "annual", "20-F": "annual", "40-F": "annual",
        "10-Q": "quarterly", "10-Q/A": "quarterly",
        "8-K": "current", "6-K": "current",
        "S-1": "registration", "S-1/A": "registration", "S-3": "registration",
        "3": "ownership", "4": "ownership", "5": "ownership",
    }
    with gzip.open(out_dir / "cleaned_filings.jsonl.gz", "wt", encoding="utf-8") as cf, \
            gzip.open(out_dir / "quarantine_filings.jsonl.gz", "wt", encoding="utf-8") as qf, \
            (out_dir / "human_review_queue.jsonl").open("w", encoding="utf-8") as rf:
        with zipfile.ZipFile(zp) as zf:
            names = [n for n in zf.namelist() if n.endswith(".json")]
            if max_files:
                names = names[:max_files]
            for name in names:
                if max_rows and counts["raw_rows"] >= max_rows:
                    break
                obj = _safe_json_load(zf, name)
                if not isinstance(obj, dict):
                    counts["invalid_submission_json"] += 1
                    continue
                counts["company_files"] += 1
                cik, entity = str(obj.get("cik", "")), obj.get("entityName", "")
                recent = ((obj.get("filings") or {}).get("recent")) or {}
                n = len(recent.get("accessionNumber") or [])
                for i in range(n):
                    if max_rows and counts["raw_rows"] >= max_rows:
                        break
                    counts["raw_rows"] += 1
                    accn = str(recent.get("accessionNumber", [""] * n)[i])
                    form = str(recent.get("form", [""] * n)[i])
                    fdate = str(recent.get("filingDate", [""] * n)[i]).replace("-", "")
                    rdate = str(recent.get("reportDate", [""] * n)[i]).replace("-", "")
                    fl = []
                    if not fdate or not parse_date(fdate, max_date):
                        fl.append("invalid_filing_date")
                    if not rdate or not parse_date(rdate, max_date):
                        fl.append("invalid_report_date")
                    group = FORM_GROUP.get(form, "other")
                    rec = {
                        "dataset_type": "sec_submissions", "cik": cik, "entity_name": entity,
                        "accession": accn, "form": form, "form_group": group,
                        "filing_date": fdate, "report_date": rdate,
                        "fy": str(recent.get("fy", [""] * n)[i]), "fp": str(recent.get("fp", [""] * n)[i]),
                        "ticker": ",".join(obj.get("tickers") or []), "sic": str(obj.get("sic", "")),
                        "quality_flags": fl, "label_status": "rule_preselected", "human_reviewed": False,
                        "label_taxonomy_version": "v1",
                    }
                    forms[form] += 1
                    if fl:
                        flags.update(fl)
                        counts["quarantine_rows"] += 1
                        qf.write(json.dumps(rec, ensure_ascii=False) + "\n")
                    else:
                        counts["clean_rows"] += 1
                        cf.write(json.dumps(rec, ensure_ascii=False) + "\n")
                    if fl and reviewed < review_limit:
                        rf.write(json.dumps({**rec, "review_reason": fl}, ensure_ascii=False) + "\n")
                        reviewed += 1
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "dataset_type": "sec_submissions",
        "source": "SEC submissions.zip",
        "sampling_note": f"最多 {max_files or '全部'} 个公司文件、{max_rows or '全部'} 条申报记录；规则预标注",
        "counts": dict(counts), "form_counts": dict(forms), "quality_flags": dict(flags),
        "human_review_exported": reviewed,
    }
    (out_dir / "label_summary.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "cleaning_report.md").write_text(
        "# SEC submissions 清洗与规则预标注报告\n\n"
        f"- 原始申报记录：{counts.get('raw_rows', 0)}\n- clean：{counts.get('clean_rows', 0)}\n"
        f"- quarantine：{counts.get('quarantine_rows', 0)}\n- 人工复核候选：{reviewed}\n\n"
        "规则：申报日期/报告日期无效则隔离；按 form 标注 annual/quarterly/current/registration/ownership/other。\n",
        encoding="utf-8",
    )
    return payload


USA_AMOUNT_FIELDS = (
    "federal_action_obligation", "total_dollars_obligated", "total_outlayed_amount_for_overall_award",
    "base_and_exercised_options_value", "current_total_value_of_award",
    "base_and_all_options_value", "potential_total_value_of_award",
)
USA_REQUIRED_AMOUNTS = ("federal_action_obligation",)
USA_DATE_FIELDS = (
    "action_date", "period_of_performance_start_date", "period_of_performance_current_end_date",
    "period_of_performance_potential_end_date", "ordering_period_end_date",
    "solicitation_date", "initial_report_date", "last_modified_date",
)
USA_ASSISTANCE_AMOUNT_FIELDS = (
    "federal_action_obligation", "total_obligated_amount", "total_outlayed_amount_for_overall_award",
    "indirect_cost_federal_share_amount", "non_federal_funding_amount",
    "total_non_federal_funding_amount", "face_value_of_loan", "original_loan_subsidy_cost",
    "total_face_value_of_loan", "total_loan_subsidy_cost", "generated_pragmatic_obligations",
)
USA_ASSISTANCE_DATE_FIELDS = (
    "action_date", "period_of_performance_start_date", "period_of_performance_current_end_date",
    "initial_report_date", "last_modified_date",
)
USA_CURRENCY_FIELDS = ("currency_code", "award_currency_code", "transaction_currency_code")
# 履约结束/期权结束日期可以晚于采集日，属正常业务；其余日期不得晚于采集日
USA_FUTURE_OK_DATE_FIELDS = {
    "period_of_performance_current_end_date", "period_of_performance_potential_end_date",
    "ordering_period_end_date",
}
USA_OBLIGATION_BUCKETS = {
    "deobligation": "负义务/冲销（<0）",
    "zero": "零金额（=0）",
    "micro": "0~10 万美元",
    "small": "10 万~100 万美元",
    "medium": "100 万~1000 万美元",
    "large": ">1000 万美元",
    "unknown": "未知",
}


def _cell(row: dict, key: str) -> str:
    v = row.get(key)
    return "" if v is None else str(v).strip()


def _usaspending_amount_bucket(value):
    if value is None:
        return "unknown"
    if value < 0:
        return "deobligation"
    if value == 0:
        return "zero"
    if value <= Decimal("100000"):
        return "micro"
    if value <= Decimal("1000000"):
        return "small"
    if value <= Decimal("10000000"):
        return "medium"
    return "large"


def clean_usaspending(data_dir: Path, out_dir: Path, max_zips: int, max_rows: int,
                      max_date: str, review_limit: int, name_filter: str = "") -> dict:
    """清洗 USAspending 合同归档（ZIP 内压缩 CSV）：规则预标注 + 隔离 + 人工复核候选。

    USAspending Award Data Archive 的 Contracts Delta（约 299 列）与 Assistance Delta（约 117 列）
    文件都是 ZIP 包裹的 UTF-8 CSV（通常拆成多个 *_1.csv, *_2.csv ...，交易级 transaction 行，
    金额为 USD，无币种/单位列）；按表头是否含 assistance_* 字段自动识别。
    规则：
      - 金额：federal_action_obligation（本次交易联邦行动义务额）必填：空值 → missing_amount，
        无法解析为有限 Decimal → invalid_value；total_dollars_obligated / base_and_all_options_value 等
        可选金额列非空时必须可解析，空值不判异常（IDV 等场景允许为空）；
      - 币种/单位：归档金额默认 USD；若文件带币种列（currency_code 等）仅接受 USD，否则 unknown_currency；
        若带 unit/uom 列接受 USD/DOLLARS，否则 unknown_unit；
      - 日期：action_date 必填且须为 YYYY-MM-DD/YYYYMMDD 且在 1990..采集日 之间；其余日期列非空时校验；
        履约结束日期早于开始日期 → invalid_date_order；
      - 修正/删除记录：correction_delete_ind 非空 → correction_or_delete，单独隔离；
      - 重复：业务键 (contract_transaction_unique_key, contract_award_unique_key, piid,
        modification/transaction_number, action_date, federal_action_obligation) 重复 → duplicate。
    """
    root = data_dir / "raw" / "usaspending"
    zips = sorted(root.glob("*.zip"))
    if name_filter:
        zips = [z for z in zips if name_filter in z.name]
    if max_zips:
        zips = zips[:max_zips]
    if not zips:
        return {"skipped": "未找到匹配的 USAspending 归档 ZIP（raw/usaspending/*.zip）"}
    out_dir.mkdir(parents=True, exist_ok=True)
    counts, buckets, flags = Counter(), Counter(), Counter()
    contract_types, pricing_types, competition_types = Counter(), Counter(), Counter()
    assistance_types, amount_basis_counts, recipient_basis_counts = Counter(), Counter(), Counter()
    ds_counts = {"usaspending_contracts": Counter(), "usaspending_assistance": Counter()}
    seen_keys = set()
    reviewed = 0
    clean_path = out_dir / "cleaned_contracts.jsonl.gz"
    quar_path = out_dir / "quarantine_contracts.jsonl.gz"
    review_path = out_dir / "human_review_queue.jsonl"
    with gzip.open(clean_path, "wt", encoding="utf-8") as clean_f, \
            gzip.open(quar_path, "wt", encoding="utf-8") as quar_f, \
            review_path.open("w", encoding="utf-8") as review_f:
        for zp in zips:
            counts["zips_scanned"] += 1
            with zipfile.ZipFile(zp) as zf:
                csv_names = [n for n in zf.namelist()
                             if n.lower().endswith(".csv") and not n.endswith("/")]
                for name in csv_names:
                    counts["csv_files"] += 1
                    with zf.open(name) as raw:
                        text = io.TextIOWrapper(raw, encoding="utf-8-sig", errors="replace", newline="")
                        reader = csv.DictReader(text)
                        reader.fieldnames = [str(f or "").strip().lstrip("\ufeff") for f in (reader.fieldnames or [])]
                        fields = set(reader.fieldnames)
                        is_assistance = (
                            "assistance_transaction_unique_key" in fields
                            or "assistance_award_unique_key" in fields
                            or "assistance_type_code" in fields
                        )
                        amount_fields = USA_ASSISTANCE_AMOUNT_FIELDS if is_assistance else USA_AMOUNT_FIELDS
                        date_fields = USA_ASSISTANCE_DATE_FIELDS if is_assistance else USA_DATE_FIELDS
                        dataset_type = "usaspending_assistance" if is_assistance else "usaspending_contracts"
                        record_type = "assistance_transaction" if is_assistance else "contract_transaction"
                        for row_idx, row in enumerate(reader, start=1):
                            if max_rows and counts["raw_rows"] >= max_rows:
                                break
                            counts["raw_rows"] += 1
                            ds_counts[dataset_type]["raw_rows"] += 1
                            fl = []

                            # 1) 金额字段校验
                            amounts = {}
                            for f in amount_fields:
                                if f not in fields:
                                    continue
                                raw_val = _cell(row, f)
                                if not raw_val:
                                    amounts[f] = None
                                    if f in USA_REQUIRED_AMOUNTS:
                                        fl.append("missing_amount")
                                else:
                                    parsed = parse_amount(raw_val)
                                    amounts[f] = parsed
                                    if parsed is None:
                                        fl.append("invalid_value")
                            for f in USA_REQUIRED_AMOUNTS:
                                if f not in fields:
                                    fl.append("missing_amount")

                            # 2) 币种 / 单位校验（归档默认 USD）
                            currency = "USD"
                            for cf in USA_CURRENCY_FIELDS:
                                if cf in fields and _cell(row, cf):
                                    currency = _cell(row, cf).upper()
                                    break
                            if currency != "USD":
                                fl.append("unknown_currency")
                            unit_raw = (_cell(row, "unit") or _cell(row, "uom") or _cell(row, "amount_unit")).upper()
                            if unit_raw and unit_raw not in ("USD", "US DOLLARS", "DOLLAR", "DOLLARS"):
                                fl.append("unknown_unit")
                            amount_unit = unit_raw or "USD"

                            # 3) 日期校验
                            dates = {}
                            for f in date_fields:
                                if f not in fields:
                                    continue
                                raw_d = _cell(row, f)
                                if not raw_d:
                                    dates[f] = ""
                                    if f == "action_date":
                                        fl.append("invalid_date")
                                    continue
                                norm = parse_iso_date(raw_d, "20991231" if f in USA_FUTURE_OK_DATE_FIELDS else max_date)
                                dates[f] = norm or ""
                                if norm is None:
                                    fl.append("invalid_date")
                            if "action_date" not in fields:
                                dates["action_date"] = ""
                                fl.append("invalid_date")
                            start = dates.get("period_of_performance_start_date", "")
                            end = dates.get("period_of_performance_current_end_date", "")
                            if start and end and end < start:
                                fl.append("invalid_date_order")

                            # 4) 修正/删除记录 + 重复行校验（业务键）
                            correction_ind = _cell(row, "correction_delete_ind")
                            if correction_ind:
                                fl.append("correction_or_delete")
                            if is_assistance:
                                biz_key = (
                                    _cell(row, "assistance_transaction_unique_key"),
                                    _cell(row, "assistance_award_unique_key"),
                                    _cell(row, "award_id_fain"),
                                    _cell(row, "modification_number"),
                                    _cell(row, "action_date"), _cell(row, "federal_action_obligation"),
                                )
                            else:
                                biz_key = (
                                    _cell(row, "contract_transaction_unique_key"),
                                    _cell(row, "contract_award_unique_key"),
                                    _cell(row, "award_id_piid"),
                                    _cell(row, "modification_number"), _cell(row, "transaction_number"),
                                    _cell(row, "action_date"), _cell(row, "federal_action_obligation"),
                                )
                            if not any(biz_key):
                                biz_key = tuple(_cell(row, k) for k in sorted(fields))
                            if biz_key in seen_keys:
                                fl.append("duplicate")
                            seen_keys.add(biz_key)
                            fl = list(dict.fromkeys(fl))

                            # 5) 规则预标注
                            fao_val = amounts.get("federal_action_obligation")
                            bucket = _usaspending_amount_bucket(fao_val)
                            direction = {"deobligation": "negative", "zero": "zero", "unknown": "unknown"}.get(bucket, "positive")
                            action_ymd = dates.get("action_date", "")
                            fy_raw = _cell(row, "action_date_fiscal_year")
                            if fy_raw.isdigit():
                                fiscal_year = fy_raw
                            elif action_ymd:
                                year, month = int(action_ymd[:4]), int(action_ymd[4:6])
                                fiscal_year = str(year + 1 if month >= 10 else year)
                            else:
                                fiscal_year = ""
                            recipient_country = _cell(row, "recipient_country_code").upper()
                            pop_country = _cell(row, "primary_place_of_performance_country_code").upper()
                            review_reasons = list(fl)
                            rec = {
                                "source_zip": zp.name,
                                "source_csv": name,
                                "row_number": row_idx,
                                "dataset_type": dataset_type,
                                "record_type": record_type,
                                "recipient_uei": _cell(row, "recipient_uei"),
                                "recipient_name": _cell(row, "recipient_name"),
                                "awarding_agency_name": _cell(row, "awarding_agency_name"),
                                "awarding_sub_agency_name": _cell(row, "awarding_sub_agency_name"),
                                "awarding_office_code": _cell(row, "awarding_office_code"),
                                "action_date": action_ymd or _cell(row, "action_date"),
                                "action_date_fiscal_year": fy_raw,
                                "fiscal_year": fiscal_year,
                                "period_of_performance_start_date": dates.get("period_of_performance_start_date") or _cell(row, "period_of_performance_start_date"),
                                "period_of_performance_current_end_date": dates.get("period_of_performance_current_end_date") or _cell(row, "period_of_performance_current_end_date"),
                                "correction_delete_ind": correction_ind,
                                "currency": currency,
                                "amount_unit": amount_unit,
                                "obligation_direction": direction,
                                "obligation_bucket": bucket,
                                "recipient_country": recipient_country,
                                "place_of_performance_country": pop_country,
                                "is_foreign_recipient": (recipient_country not in ("USA", "US")) if recipient_country else None,
                                "quality_flags": fl,
                                "label_status": "rule_preselected",
                                "human_reviewed": False,
                                "label_taxonomy_version": "v1",
                            }
                            for f in amount_fields:
                                if f in fields:
                                    rec[f] = str(amounts[f]) if amounts.get(f) is not None else ""
                            if is_assistance:
                                support_type = (_cell(row, "assistance_type_description")
                                                or _cell(row, "assistance_type_code") or "unknown")
                                amount_basis = _cell(row, "award_amount_basis_name") or "unknown"
                                recipient_basis = _cell(row, "award_recipient_basis_name") or "unknown"
                                rec.update({
                                    "assistance_transaction_unique_key": _cell(row, "assistance_transaction_unique_key"),
                                    "assistance_award_unique_key": _cell(row, "assistance_award_unique_key"),
                                    "award_id_fain": _cell(row, "award_id_fain"),
                                    "modification_number": _cell(row, "modification_number"),
                                    "cfda_number": _cell(row, "cfda_number"),
                                    "assistance_type": support_type,
                                    "award_amount_basis": amount_basis,
                                    "award_recipient_basis": recipient_basis,
                                    "business_types": _cell(row, "business_types_description"),
                                    "action_type": (_cell(row, "action_type_description")
                                                    or _cell(row, "action_type_code")),
                                })
                                assistance_types[support_type] += 1
                                amount_basis_counts[amount_basis] += 1
                                recipient_basis_counts[recipient_basis] += 1
                                if support_type == "unknown":
                                    review_reasons.append("unknown_assistance_type")
                                if amount_basis == "unknown":
                                    review_reasons.append("unknown_amount_basis")
                                need_review = bool(review_reasons)
                            else:
                                award_type = _cell(row, "award_type")
                                idv_type = _cell(row, "idv_type")
                                contract_type = award_type or idv_type or "unknown"
                                pricing_type = _cell(row, "type_of_contract_pricing") or "unknown"
                                competition_type = _cell(row, "extent_competed") or "unknown"
                                rec.update({
                                    "contract_transaction_unique_key": _cell(row, "contract_transaction_unique_key"),
                                    "contract_award_unique_key": _cell(row, "contract_award_unique_key"),
                                    "award_id_piid": _cell(row, "award_id_piid"),
                                    "modification_number": _cell(row, "modification_number"),
                                    "transaction_number": _cell(row, "transaction_number"),
                                    "naics_code": _cell(row, "naics_code"),
                                    "product_or_service_code": _cell(row, "product_or_service_code"),
                                    "period_of_performance_potential_end_date": dates.get("period_of_performance_potential_end_date") or _cell(row, "period_of_performance_potential_end_date"),
                                    "award_or_idv_flag": _cell(row, "award_or_idv_flag"),
                                    "award_type": award_type,
                                    "idv_type": idv_type,
                                    "contract_type": contract_type,
                                    "pricing_type": pricing_type,
                                    "competition_type": competition_type,
                                    "action_type": _cell(row, "action_type"),
                                })
                                contract_types[contract_type] += 1
                                pricing_types[pricing_type] += 1
                                competition_types[competition_type] += 1
                                if contract_type == "unknown":
                                    review_reasons.append("unknown_contract_type")
                                if pricing_type == "unknown":
                                    review_reasons.append("unknown_pricing_type")
                                need_review = bool(review_reasons)
                            buckets[bucket] += 1
                            if fl:
                                flags.update(fl)
                                counts["quarantine_rows"] += 1
                                ds_counts[dataset_type]["quarantine_rows"] += 1
                                quar_f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                            else:
                                counts["clean_rows"] += 1
                                ds_counts[dataset_type]["clean_rows"] += 1
                                clean_f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                            if need_review and reviewed < review_limit:
                                review_f.write(json.dumps({**rec, "review_reason": review_reasons}, ensure_ascii=False) + "\n")
                                reviewed += 1
    processed_types = [k for k, v in ds_counts.items() if v.get("raw_rows")]
    if len(processed_types) == 1:
        dataset_type_out = processed_types[0]
    else:
        dataset_type_out = "+".join(processed_types) if processed_types else "usaspending_contracts"
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "dataset_type": dataset_type_out,
        "source": "USAspending Award Data Archive (Contracts Delta / Assistance Delta, transaction-level ZIP-compressed CSV)",
        "sampling_note": f"最多 {max_zips or '全部'} 个 ZIP、整体最多 {max_rows or '全部'} 行；标签为规则预标注，不是人工金标",
        "zips_scanned": counts.get("zips_scanned", 0),
        "csv_files": counts.get("csv_files", 0),
        "counts": {k: counts.get(k, 0) for k in ("raw_rows", "clean_rows", "quarantine_rows")},
        "dataset_type_counts": {k: dict(v) for k, v in ds_counts.items() if v},
        "obligation_bucket_counts": dict(buckets),
        "contract_type_counts": dict(contract_types.most_common(20)),
        "pricing_type_counts": dict(pricing_types.most_common(20)),
        "competition_type_counts": dict(competition_types.most_common(20)),
        "assistance_type_counts": dict(assistance_types.most_common(20)),
        "award_amount_basis_counts": dict(amount_basis_counts.most_common(20)),
        "award_recipient_basis_counts": dict(recipient_basis_counts.most_common(20)),
        "quality_flags": dict(flags),
        "human_review_exported": reviewed,
        "label_schema": {
            "record_type": {
                "usaspending_contracts": "contract_transaction",
                "usaspending_assistance": "assistance_transaction",
            },
            "obligation_direction": ["positive", "negative", "zero", "unknown"],
            "obligation_bucket": USA_OBLIGATION_BUCKETS,
            "contract_type": "award_type（AWARD）或 idv_type（IDV），均缺失为 unknown",
            "assistance_type": "assistance_type_description 或 assistance_type_code，均缺失为 unknown",
            "currency": "USD（USAspending 归档默认美元，无币种列；带币种列时仅接受 USD）",
            "quality_flags": ["missing_amount", "invalid_value", "invalid_date", "invalid_date_order", "unknown_currency", "unknown_unit", "correction_or_delete", "duplicate"],
            "label_status": "rule_preselected；human_reviewed=false，人工复核前不能称为人工金标",
        },
    }
    (out_dir / "label_summary.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        "# USAspending 公开合同/援助数据清洗与规则预标注报告", "",
        f"- 生成时间：{payload['generated_at']}",
        f"- 扫描 ZIP：{payload['zips_scanned']}；CSV 文件：{payload['csv_files']}",
        f"- 说明：{payload['sampling_note']}",
        f"- 原始行：{counts.get('raw_rows', 0)}",
        f"- 清洗后：{counts.get('clean_rows', 0)}；隔离：{counts.get('quarantine_rows', 0)}",
        f"- 人工复核候选导出：{reviewed}", "",
        "## 各数据集类型计数", "", "| 数据集类型 | 原始 | 清洗后 | 隔离 |", "|---|---:|---:|---:|",
    ]
    for k, v in ds_counts.items():
        if v:
            lines.append(f"| {k} | {v.get('raw_rows', 0)} | {v.get('clean_rows', 0)} | {v.get('quarantine_rows', 0)} |")
    lines += ["", "## 金额方向分档分布（按 federal_action_obligation）", "", "| 分档 | 含义 | 行数 |", "|---|---|---:|"]
    for k, v in buckets.most_common():
        lines.append(f"| {k} | {USA_OBLIGATION_BUCKETS.get(k, '')} | {v} |")
    lines += ["", "## 合同类型分布（Top 10）", "", "| 合同类型 | 行数 |", "|---|---:|"]
    for k, v in contract_types.most_common(10):
        lines.append(f"| {k} | {v} |")
    lines += ["", "## 定价方式分布（Top 10）", "", "| 定价方式 | 行数 |", "|---|---:|"]
    for k, v in pricing_types.most_common(10):
        lines.append(f"| {k} | {v} |")
    lines += ["", "## 竞争方式分布（Top 10）", "", "| 竞争方式 | 行数 |", "|---|---:|"]
    for k, v in competition_types.most_common(10):
        lines.append(f"| {k} | {v} |")
    lines += ["", "## 援助类型分布（Top 10，Assistance Delta）", "", "| 援助类型 | 行数 |", "|---|---:|"]
    for k, v in assistance_types.most_common(10):
        lines.append(f"| {k} | {v} |")
    lines += ["", "## 清洗规则", "",
              "- 金额无效/缺失：`federal_action_obligation` 必填，为空 → `missing_amount`；无法解析为有限 Decimal → `invalid_value`；其余金额列（合同：`total_dollars_obligated` 等；援助：`total_obligated_amount` 等）非空时必须可解析，空值不判异常；",
              "- 异常日期：`action_date` 缺失/非 YYYY-MM-DD/早于 1990/晚于采集日 → `invalid_date`；履约结束日期早于开始日期 → `invalid_date_order`（履约/期权结束日期允许晚于采集日）；",
              "- 币种/单位：USAspending 归档默认 USD（无币种/单位列）；若文件带币种列仅接受 USD → 否则 `unknown_currency`；单位列仅接受 USD/DOLLARS → 否则 `unknown_unit`；",
              "- 修正/删除记录：`correction_delete_ind` 非空 → `correction_or_delete`，单独隔离；",
              "- 重复：业务键（合同：contract_transaction_unique_key/contract_award_unique_key/piid/修饰号/交易号/action_date/federal_action_obligation；援助：assistance_transaction_unique_key/assistance_award_unique_key/fain/修饰号/action_date/federal_action_obligation）重复 → `duplicate`；",
              "- 标注为规则预标注：`label_status=rule_preselected`，`human_reviewed=false`；金额方向/分档按 `federal_action_obligation` 规则划分；异常样本和未知合同类型/定价方式/援助类型/金额依据导出到 `human_review_queue.jsonl` 待人工抽检。"]
    (out_dir / "cleaning_report.md").write_text("\n".join(lines), encoding="utf-8")
    return payload


def main() -> int:
    ap = argparse.ArgumentParser(description="公开财务/合同数据清洗与规则预标注（SEC FSDS / companyfacts / submissions / USAspending）")
    ap.add_argument("--data-dir", default=str(DEFAULT_DATA_DIR))
    ap.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR))
    ap.add_argument("--sources", default="auto", help="auto/all/fsds/companyfacts/submissions/usaspending 或逗号组合")
    ap.add_argument("--max-zips", type=int, default=0, help="FSDS 最多扫描几个最新 ZIP，0=全部")
    ap.add_argument("--max-usaspending-zips", type=int, default=0, help="USAspending 最多扫描几个 ZIP，0=全部")
    ap.add_argument("--usaspending-filter", default="", help="仅处理文件名包含该子串的 USAspending ZIP（如 contracts / assistance）")
    ap.add_argument("--max-company-files", type=int, default=0, help="companyfacts/submissions 最多公司文件数，0=全部")
    ap.add_argument("--max-rows-per-file", type=int, default=0, help="每个文件（或整体）最多采样行数，0=全部")
    ap.add_argument("--max-date", default=datetime.now(timezone.utc).strftime("%Y%m%d"))
    ap.add_argument("--review-limit", type=int, default=500)
    args = ap.parse_args()
    data_dir, out_dir = Path(args.data_dir), Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    src = args.sources.lower()
    selected = {s.strip() for s in src.split(",") if s.strip()}
    want = lambda name: src in ("auto", "all") or name in selected
    summaries = {}
    run_fsds = want("fsds") and any((data_dir / "raw" / "sec" / "financial_statement_data_sets").glob("*.zip"))
    if run_fsds:
        summaries["fsds"] = clean_and_label(data_dir, out_dir, args.max_zips,
                                           args.max_rows_per_file, args.max_date, args.review_limit)
    if want("companyfacts"):
        summaries["companyfacts"] = clean_companyfacts(
            data_dir, out_dir / "companyfacts", args.max_company_files,
            args.max_rows_per_file, args.max_date, args.review_limit)
    if want("submissions"):
        summaries["submissions"] = clean_submissions(
            data_dir, out_dir / "submissions", args.max_company_files,
            args.max_rows_per_file, args.max_date, args.review_limit)
    run_usa = want("usaspending") and any((data_dir / "raw" / "usaspending").glob("*.zip"))
    if run_usa:
        # 仅跑 usaspending 时输出直接写 out_dir（试点目录），与其他源混跑时写 out_dir/usaspending 避免文件名冲突
        usa_out = out_dir if src == "usaspending" else out_dir / "usaspending"
        summaries["usaspending"] = clean_usaspending(
            data_dir, usa_out, args.max_usaspending_zips,
            args.max_rows_per_file, args.max_date, args.review_limit,
            args.usaspending_filter)
    (out_dir / "all_summary.json").write_text(json.dumps(summaries, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "sources": list(summaries.keys()),
        "fsds_counts": (summaries.get("fsds") or {}).get("counts"),
        "usaspending_counts": (summaries.get("usaspending") or {}).get("counts"),
        "out_dir": str(out_dir),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
