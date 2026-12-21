#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""构建 CHATBI 公开数据固定评测集（public_finance_eval_v1）。

数据来源仅限公开审计产物 clean_samples.jsonl.gz（SEC FSDS / SEC companyfacts /
SEC submissions / USAspending contracts / USAspending assistance），不含任何客户或
企业内部数据。本脚本不调用 LLM、不联网，所有 truth 均由抽样记录的真实字段按下述
确定性规则计算/提取：

- 固定随机种子 + 固定槽位谓词 + sha256 排序取最小值，保证重复运行结果逐字节一致；
- 生成仓库内固定 JSONL、元数据（版本/生成参数/来源行号/确定性 sha256）以及
  独立财务评审（盲评）输入样例（仅白名单字段，不泄露模型身份）。

用法：
    python scripts/build_public_eval_set.py
    python scripts/build_public_eval_set.py --source-gz <path> --out-dir <dir>
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------
ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE_GZ = Path(
    r"C:\Users\26647\Desktop\chatbi_public_data\derived\full_audit\clean_samples.jsonl.gz"
)
DEFAULT_OUT_DIR = ROOT / "knowledge_assets" / "public_eval"

DATASET_VERSION = "public_finance_eval_v1"
SUITE = "public_v1"
RULE_VERSION = "v2-full-20261221"
GENERATOR_VERSION = "1.0.0"
SEED = 20261222
GENERATED_AT_UTC = "2026-12-22T00:00:00Z"

DATASET_ORDER = [
    "sec_fsds",
    "sec_companyfacts",
    "sec_submissions",
    "usaspending_contracts",
    "usaspending_assistance",
]
ALLOWED_DATASETS = tuple(DATASET_ORDER)
SHORT_NAME = {
    "sec_fsds": "fsds",
    "sec_companyfacts": "cf",
    "sec_submissions": "sub",
    "usaspending_contracts": "con",
    "usaspending_assistance": "asst",
}
DATASET_CN = {
    "sec_fsds": "SEC 财务报表数据集（FSDS）",
    "sec_companyfacts": "SEC EDGAR companyfacts",
    "sec_submissions": "SEC EDGAR submissions",
    "usaspending_contracts": "USAspending 合同交易",
    "usaspending_assistance": "USAspending 援助交易",
}

EVAL_FILENAME = "public_finance_eval_v1.jsonl"
META_FILENAME = "public_finance_eval_v1.meta.json"
REVIEW_FILENAME = "public_finance_review_input_v1.jsonl"

QUERY_TYPES = ("lookup", "filter", "aggregate", "compare")
AUDIT_SOURCE_LABEL = "chatbi_public_data/derived/full_audit/clean_samples.jsonl.gz"

FSDS_ZIP_RE = re.compile(r"^\d{4}q\d\.zip$")
USA_ZIP_PREFIX = "usaspending_"

EVIDENCE_FIELDS = {
    "sec_fsds": [
        "source_zip", "adsh", "tag", "ddate", "qtrs", "uom", "value", "form",
        "fy", "fp", "statement_type", "period_type",
    ],
    "sec_companyfacts": [
        "cik", "entity_name", "taxonomy", "concept", "unit", "value", "start",
        "end", "form", "fy", "fp", "frame", "accn", "period_type",
    ],
    "sec_submissions": [
        "record_type", "cik", "entity_name", "accession", "form", "form_group",
        "filing_date", "report_date", "fy", "fp", "ticker", "sic",
    ],
    "usaspending_contracts": [
        "source_csv", "row_number", "recipient_name", "recipient_uei",
        "awarding_agency_name", "awarding_sub_agency_name", "action_date",
        "fiscal_year", "federal_action_obligation", "obligation_direction",
        "obligation_bucket", "recipient_country", "naics_code", "award_id_piid",
        "contract_award_unique_key",
    ],
    "usaspending_assistance": [
        "source_csv", "row_number", "recipient_name", "recipient_uei",
        "awarding_agency_name", "awarding_sub_agency_name", "action_date",
        "fiscal_year", "federal_action_obligation", "obligation_direction",
        "obligation_bucket", "recipient_country", "naics_code", "award_id_fain",
        "assistance_award_unique_key",
    ],
}

# 盲评输入样例：取自固定评测集的 8 道题（覆盖 5 个来源与负向/零值/币种/缺失陷阱）
REVIEW_SAMPLE_IDS = [
    "pub-v1-fsds-001",
    "pub-v1-fsds-003",
    "pub-v1-cf-002",
    "pub-v1-sub-005",
    "pub-v1-con-002",
    "pub-v1-con-003",
    "pub-v1-asst-002",
    "pub-v1-asst-003",
]

REQUIRED_ITEM_FIELDS = (
    "id",
    "suite",
    "source_dataset",
    "question",
    "query_type",
    "truth",
    "python_truth",
    "evidence",
    "source_evidence",
    "rubric",
    "dataset_version",
    "rule_version",
    "traps",
    "source_records",
    "source_line_nos",
    "source_record_sha256s",
)

# 私有/内部数据禁止标记（仅用于公开数据来源守卫）
FORBIDDEN_KEY_TOKENS = ("customer", "tenant", "internal", "secret")
FORBIDDEN_TEXT_MARKERS = (
    "客户数据",
    "企业内部",
    "内部数据",
    "contract_pay_stage_tb",
    "HT-2026-",
)


# ---------------------------------------------------------------------------
# 基础工具：规范 JSON / 哈希 / 十进制
# ---------------------------------------------------------------------------
def canonical_json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def record_sha256(record: dict) -> str:
    return sha256_text(canonical_json(record))


def _dec(value) -> Decimal:
    try:
        return Decimal(str(value).strip())
    except (InvalidOperation, ValueError, AttributeError):
        raise ValueError(f"无法解析十进制数值: {value!r}")


def canonical_decimal(value) -> str:
    """十进制规范化：去尾零、不用科学计数法、保留负号，零统一为 '0'。"""
    if isinstance(value, Decimal):
        d = value
    else:
        d = _dec(value)
    if d == 0:
        return "0"
    text = format(d.normalize(), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _text(value) -> str:
    return "" if value is None else str(value).strip()


def _or_null(value):
    text = _text(value)
    return text if text else None


# ---------------------------------------------------------------------------
# truth 复算：所有题目共用同一套确定性算子
# ---------------------------------------------------------------------------
def compute_truth(spec: dict, source_records: list[dict]):
    """按 python_truth 规范从真实记录复算 truth；不调用 LLM、不使用浮点。"""
    if not isinstance(spec, dict) or not source_records:
        raise ValueError("python_truth/source_records 无效")
    op = spec.get("op")

    if op == "field_decimal":
        return canonical_decimal(source_records[0][spec["field"]])
    if op == "field_text":
        return _text(source_records[0][spec["field"]])
    if op == "field_or_null":
        return _or_null(source_records[0][spec["field"]])
    if op == "sign_class":
        value = _dec(source_records[0][spec["field"]])
        if value > 0:
            return "positive"
        if value < 0:
            return "negative"
        return "zero"
    if op == "sum_decimal_filtered":
        field = spec["value_field"]
        filters = spec.get("filters", [])
        total = Decimal(0)
        for rec in source_records:
            if all(_text(rec.get(f["field"])) == str(f["value"]) for f in filters):
                total += _dec(rec[field])
        return canonical_decimal(total)
    if op == "count_rows_filtered":
        filters = spec.get("filters", [])
        count = 0
        for rec in source_records:
            if all(_match_filter(rec, f) for f in filters):
                count += 1
        return count
    if op == "compare_two_values":
        if len(source_records) != 2:
            raise ValueError("compare_two_values 需要恰好两条记录")
        field = spec["field"]
        left = _dec(source_records[0][field])
        right = _dec(source_records[1][field])
        return right > left
    raise ValueError(f"不支持的 python_truth op: {op!r}")


def _match_filter(rec: dict, f: dict) -> bool:
    field = f["field"]
    op = f.get("op", "equals")
    raw = _text(rec.get(field))
    if op == "equals":
        return raw == str(f["value"])
    if op == "missing":
        return raw == ""
    if op == "present":
        return raw != ""
    if op == "lt_zero":
        return _dec(raw) < 0
    if op == "gt_zero":
        return _dec(raw) > 0
    if op == "zero":
        return _dec(raw) == 0
    raise ValueError(f"不支持的 filter op: {op!r}")


# ---------------------------------------------------------------------------
# 槽位定义（每个数据集 9 个记录级槽位，覆盖币种/期间/零负/缺失/实体陷阱）
# ---------------------------------------------------------------------------
def _slot(slot, pred, query_type, traps, question, truth_spec):
    return {
        "slot": slot,
        "pred": pred,
        "query_type": query_type,
        "traps": traps,
        "question": question,
        "truth_spec": truth_spec,
    }


SLOTS = {
    "sec_fsds": [
        _slot(
            "usd_instant_balance",
            lambda r: r["uom"] == "USD" and r["period_type"] == "instant"
            and r["statement_type"] == "BS" and _dec(r["value"]) > 0,
            "lookup", ["currency", "period", "entity"],
            "在 SEC FSDS 公开抽样记录（申报号 {adsh}，标签 {tag}，期末日 {ddate}，表格 {form}）中，"
            "该 uom=USD 的时点余额（period_type=instant）记录 value 的精确数值是多少？",
            {"op": "field_decimal", "field": "value"},
        ),
        _slot(
            "shares_treasury",
            lambda r: r["uom"] == "shares" and r["period_type"] == "duration",
            "lookup", ["currency", "unit", "period"],
            "在 SEC FSDS 公开抽样记录（申报号 {adsh}，标签 {tag}，期末日 {ddate}，qtrs={qtrs}）中，"
            "该以 shares 计量的期间发生额记录 value 是多少？",
            {"op": "field_decimal", "field": "value"},
        ),
        _slot(
            "negative_value",
            lambda r: r["uom"] == "USD" and _dec(r["value"]) < 0,
            "lookup", ["negative", "sign", "entity"],
            "在 SEC FSDS 公开抽样记录（申报号 {adsh}，标签 {tag}，期末日 {ddate}，表格 {form}）中，"
            "该 uom=USD 记录的 value 是多少？请保留正负号。",
            {"op": "field_decimal", "field": "value"},
        ),
        _slot(
            "zero_value",
            lambda r: r["uom"] == "USD" and _dec(r["value"]) == 0,
            "lookup", ["zero", "sign"],
            "在 SEC FSDS 公开抽样记录（申报号 {adsh}，标签 {tag}，期末日 {ddate}，表格 {form}）中，"
            "该 uom=USD 记录的 value 数值是多少？",
            {"op": "field_decimal", "field": "value"},
        ),
        _slot(
            "missing_fp",
            lambda r: _text(r["fp"]) == "",
            "filter", ["missing", "period"],
            "在 SEC FSDS 公开抽样记录（申报号 {adsh}，标签 {tag}，期末日 {ddate}，表格 {form}）中，"
            "字段 fp（财季）的原始值是什么？若为空字符串请回答 null。",
            {"op": "field_or_null", "field": "fp"},
        ),
        _slot(
            "annual_qtrs4",
            lambda r: r["qtrs"] == "4" and r["period_type"] == "duration"
            and r["statement_type"] == "IS" and r["uom"] == "USD" and _dec(r["value"]) > 0,
            "lookup", ["period", "entity"],
            "在 SEC FSDS 公开抽样记录（申报号 {adsh}，标签 {tag}，期末日 {ddate}，表格 {form}）中，"
            "该年度期间（qtrs=4、period_type=duration）记录 value 的数值是多少？",
            {"op": "field_decimal", "field": "value"},
        ),
        _slot(
            "non_usd_currency",
            lambda r: _text(r["uom"]) not in ("", "USD", "shares", "pure"),
            "lookup", ["currency", "entity"],
            "在 SEC FSDS 公开抽样记录（申报号 {adsh}，标签 {tag}，期末日 {ddate}，表格 {form}）中，"
            "该记录列报使用的货币/计量单位 uom 是什么？",
            {"op": "field_text", "field": "uom"},
        ),
        _slot(
            "foreign_form",
            lambda r: r["form"] in ("20-F", "6-K"),
            "filter", ["entity", "form"],
            "在 SEC FSDS 公开抽样记录（申报号 {adsh}，标签 {tag}，期末日 {ddate}）中，"
            "该记录所属的申报表格类型 form 是什么？",
            {"op": "field_text", "field": "form"},
        ),
        _slot(
            "equity_role",
            lambda r: r["concept_role"] == "equity" and r["uom"] == "USD" and _dec(r["value"]) > 0,
            "lookup", ["entity", "role", "currency"],
            "在 SEC FSDS 公开抽样记录（申报号 {adsh}，标签 {tag}，科目角色 concept_role={concept_role_cn}）中，"
            "该 uom=USD 记录的 value 数值是多少？",
            {"op": "field_decimal", "field": "value"},
        ),
    ],
    "sec_companyfacts": [
        _slot(
            "usd_duration",
            lambda r: r["unit"] == "USD" and r["period_type"] == "duration"
            and _text(r["start"]) != "" and _dec(r["value"]) > 0,
            "lookup", ["currency", "period", "entity"],
            "在 SEC EDGAR companyfacts 公开抽样中，公司 {entity_name}（CIK {cik}）的概念 {concept}"
            "（期间 {start} 至 {end}，表格 {form}）以 USD 列报的 value 是多少？",
            {"op": "field_decimal", "field": "value"},
        ),
        _slot(
            "cny_unit",
            lambda r: r["unit"] == "CNY",
            "lookup", ["currency", "entity"],
            "在 SEC EDGAR companyfacts 公开抽样中，公司 {entity_name}（CIK {cik}）的概念 {concept}"
            "（期末日 {end}）以何种单位 unit 列报？",
            {"op": "field_text", "field": "unit"},
        ),
        _slot(
            "eur_value",
            lambda r: r["unit"] == "EUR",
            "lookup", ["currency", "entity"],
            "在 SEC EDGAR companyfacts 公开抽样中，公司 {entity_name}（CIK {cik}）的概念 {concept}"
            "（期末日 {end}）以 EUR 列报的 value 数值是多少？",
            {"op": "field_decimal", "field": "value"},
        ),
        _slot(
            "shares_unit",
            lambda r: r["unit"] == "shares",
            "lookup", ["unit", "entity"],
            "在 SEC EDGAR companyfacts 公开抽样中，公司 {entity_name}（CIK {cik}）的概念 {concept}"
            "（期末日 {end}）以 shares 计量的 value 数值是多少？",
            {"op": "field_decimal", "field": "value"},
        ),
        _slot(
            "per_share_unit",
            lambda r: r["unit"] == "USD/shares",
            "lookup", ["unit", "currency", "entity"],
            "在 SEC EDGAR companyfacts 公开抽样中，公司 {entity_name}（CIK {cik}）的概念 {concept}"
            "（期末日 {end}）的每单位数值指标（unit=USD/shares）value 是多少？",
            {"op": "field_decimal", "field": "value"},
        ),
        _slot(
            "negative_value",
            lambda r: r["unit"] == "USD" and _dec(r["value"]) < 0,
            "lookup", ["negative", "sign", "currency"],
            "在 SEC EDGAR companyfacts 公开抽样中，公司 {entity_name}（CIK {cik}）的概念 {concept}"
            "（期末日 {end}，表格 {form}）以 USD 列报的 value 是多少？请保留负号。",
            {"op": "field_decimal", "field": "value"},
        ),
        _slot(
            "zero_value",
            lambda r: r["unit"] == "USD" and _dec(r["value"]) == 0,
            "lookup", ["zero", "sign"],
            "在 SEC EDGAR companyfacts 公开抽样中，公司 {entity_name}（CIK {cik}）的概念 {concept}"
            "（期末日 {end}，表格 {form}）以 USD 列报的 value 数值是多少？",
            {"op": "field_decimal", "field": "value"},
        ),
        _slot(
            "instant_missing_start",
            lambda r: r["period_type"] == "instant" and _text(r["start"]) == "",
            "filter", ["missing", "period"],
            "在 SEC EDGAR companyfacts 公开抽样中，公司 {entity_name}（CIK {cik}）的概念 {concept}"
            "（end={end}，period_type=instant）的 start（期间开始日）字段原始值是什么？若为空请回答 null。",
            {"op": "field_or_null", "field": "start"},
        ),
        _slot(
            "frame_present",
            lambda r: _text(r["frame"]) != "",
            "lookup", ["period", "frame", "entity"],
            "在 SEC EDGAR companyfacts 公开抽样中，公司 {entity_name}（CIK {cik}）的概念 {concept}"
            "（end={end}）的 XBRL frame 标识 frame 是什么？",
            {"op": "field_text", "field": "frame"},
        ),
    ],
    "sec_submissions": [
        _slot(
            "form_10k",
            lambda r: r["form"] == "10-K" and _text(r["report_date"]) != ""
            and _text(r["entity_name"]) != "" and _text(r["cik"]) != "",
            "lookup", ["entity", "period", "form"],
            "在 SEC EDGAR submissions 公开抽样中，{entity_name}（CIK {cik}）的 {form} 申报"
            "（accession={accession}）的 filing_date（申报日期）是什么？",
            {"op": "field_text", "field": "filing_date"},
        ),
        _slot(
            "form_10q",
            lambda r: r["form"] == "10-Q" and _text(r["report_date"]) != ""
            and _text(r["entity_name"]) != "" and _text(r["cik"]) != "",
            "lookup", ["entity", "period"],
            "在 SEC EDGAR submissions 公开抽样中，{entity_name}（CIK {cik}）的 {form} 申报"
            "（accession={accession}）的 report_date（报告期截止日）是什么？",
            {"op": "field_text", "field": "report_date"},
        ),
        _slot(
            "form_8k",
            lambda r: r["form"] == "8-K"
            and _text(r["entity_name"]) != "" and _text(r["cik"]) != "",
            "lookup", ["entity", "form"],
            "在 SEC EDGAR submissions 公开抽样中，{entity_name}（CIK {cik}）的 {form} 申报"
            "（accession={accession}）的 form_group 是什么？",
            {"op": "field_text", "field": "form_group"},
        ),
        _slot(
            "form_4_ticker",
            lambda r: r["form"] == "4" and _text(r["ticker"]) != ""
            and _text(r["entity_name"]) != "" and _text(r["cik"]) != "",
            "lookup", ["entity", "ticker"],
            "在 SEC EDGAR submissions 公开抽样中，{entity_name}（CIK {cik}）的 {form} 申报"
            "（accession={accession}）关联的 ticker 字段值是什么？",
            {"op": "field_text", "field": "ticker"},
        ),
        _slot(
            "missing_ticker",
            lambda r: _text(r["ticker"]) == ""
            and _text(r["entity_name"]) != "" and _text(r["cik"]) != "",
            "filter", ["missing", "ticker", "entity"],
            "在 SEC EDGAR submissions 公开抽样中，{entity_name}（CIK {cik}）的 {form} 申报"
            "（accession={accession}）的 ticker 字段原始值是什么？若为空请回答 null。",
            {"op": "field_or_null", "field": "ticker"},
        ),
        _slot(
            "missing_sic",
            lambda r: _text(r["sic"]) == ""
            and _text(r["entity_name"]) != "" and _text(r["cik"]) != "",
            "filter", ["missing", "entity"],
            "在 SEC EDGAR submissions 公开抽样中，{entity_name}（CIK {cik}）的 {form} 申报"
            "（accession={accession}）的 sic（标准行业分类代码）字段原始值是什么？若为空请回答 null。",
            {"op": "field_or_null", "field": "sic"},
        ),
        _slot(
            "missing_report_date",
            lambda r: _text(r["report_date"]) == ""
            and _text(r["entity_name"]) != "" and _text(r["cik"]) != "",
            "filter", ["missing", "period"],
            "在 SEC EDGAR submissions 公开抽样中，{entity_name}（CIK {cik}）的 {form} 申报"
            "（accession={accession}，申报日 {filing_date}）的 report_date 字段原始值是什么？若为空请回答 null。",
            {"op": "field_or_null", "field": "report_date"},
        ),
        _slot(
            "missing_fy",
            lambda r: _text(r["fy"]) == "" and _text(r["fp"]) == ""
            and _text(r["entity_name"]) != "" and _text(r["cik"]) != "",
            "filter", ["missing", "period"],
            "在 SEC EDGAR submissions 公开抽样中，{entity_name}（CIK {cik}）的 {form} 申报"
            "（accession={accession}）的 fy（财年）字段原始值是什么？若为空请回答 null。",
            {"op": "field_or_null", "field": "fy"},
        ),
        _slot(
            "part_record_type",
            lambda r: r["record_type"] == "submissions_part"
            and _text(r["accession"]) != "",
            "lookup", ["entity", "source_structure"],
            "在 SEC EDGAR submissions 公开抽样中，accession={accession}（申报日 {filing_date}，"
            "表格 {form}）记录的 record_type 是什么？",
            {"op": "field_text", "field": "record_type"},
        ),
    ],
    "usaspending_contracts": [
        _slot(
            "positive_obligation",
            lambda r: r["obligation_direction"] == "positive"
            and r["recipient_country"] == "USA" and _text(r["naics_code"]) != "",
            "lookup", ["entity", "currency", "positive"],
            "在 USAspending 合同交易公开抽样中，受益方 {recipient_name} 的合同交易"
            "（授标号 {award_id_piid}，行动日 {action_date}，财年 {fiscal_year}）的 "
            "federal_action_obligation 是多少？",
            {"op": "field_decimal", "field": "federal_action_obligation"},
        ),
        _slot(
            "negative_obligation",
            lambda r: r["obligation_direction"] == "negative",
            "lookup", ["negative", "sign", "zero_negative_obligation"],
            "在 USAspending 合同交易公开抽样中，受益方 {recipient_name} 的合同交易"
            "（授标号 {award_id_piid}，行动日 {action_date}）属负向义务"
            "（obligation_direction=negative），其 federal_action_obligation 精确数值是多少？请保留负号。",
            {"op": "field_decimal", "field": "federal_action_obligation"},
        ),
        _slot(
            "zero_obligation",
            lambda r: r["obligation_direction"] == "zero",
            "lookup", ["zero", "sign", "zero_negative_obligation"],
            "在 USAspending 合同交易公开抽样中，受益方 {recipient_name} 的合同交易"
            "（授标号 {award_id_piid}，行动日 {action_date}）的 federal_action_obligation 数值是多少？",
            {"op": "field_decimal", "field": "federal_action_obligation"},
        ),
        _slot(
            "missing_naics",
            lambda r: _text(r["naics_code"]) == "",
            "filter", ["missing", "entity"],
            "在 USAspending 合同交易公开抽样中，受益方 {recipient_name} 的合同交易"
            "（授标号 {award_id_piid}）的 naics_code 字段原始值是什么？若为空请回答 null。",
            {"op": "field_or_null", "field": "naics_code"},
        ),
        _slot(
            "non_us_country",
            lambda r: _text(r["recipient_country"]) not in ("", "USA"),
            "lookup", ["entity", "country"],
            "在 USAspending 合同交易公开抽样中，受益方 {recipient_name}"
            "（授标号 {award_id_piid}）的 recipient_country 代码是什么？",
            {"op": "field_text", "field": "recipient_country"},
        ),
        _slot(
            "old_fiscal_year",
            lambda r: _text(r["fiscal_year"]).isdigit() and int(r["fiscal_year"]) <= 2015,
            "lookup", ["period"],
            "在 USAspending 合同交易公开抽样中，受益方 {recipient_name} 的合同交易"
            "（授标号 {award_id_piid}，行动日 {action_date}）的 fiscal_year 是多少？",
            {"op": "field_text", "field": "fiscal_year"},
        ),
        _slot(
            "large_bucket",
            lambda r: r["obligation_bucket"] == "large" and r["obligation_direction"] == "positive",
            "lookup", ["positive", "bucket"],
            "在 USAspending 合同交易公开抽样中，受益方 {recipient_name} 的大额义务"
            "（obligation_bucket=large，授标号 {award_id_piid}）的 federal_action_obligation 是多少？",
            {"op": "field_decimal", "field": "federal_action_obligation"},
        ),
        _slot(
            "missing_correction_ind",
            lambda r: _text(r["correction_delete_ind"]) == "",
            "filter", ["missing"],
            "在 USAspending 合同交易公开抽样中，受益方 {recipient_name} 的合同交易"
            "（授标号 {award_id_piid}，行动日 {action_date}）的 correction_delete_ind"
            "（更正/删除标记）字段原始值是什么？若为空请回答 null。",
            {"op": "field_or_null", "field": "correction_delete_ind"},
        ),
        _slot(
            "medium_agency",
            lambda r: r["obligation_bucket"] == "medium" and r["obligation_direction"] == "positive",
            "lookup", ["entity"],
            "在 USAspending 合同交易公开抽样中，受益方 {recipient_name} 的合同交易"
            "（授标号 {award_id_piid}，行动日 {action_date}）的 awarding_agency_name 是什么？",
            {"op": "field_text", "field": "awarding_agency_name"},
        ),
    ],
    "usaspending_assistance": [
        _slot(
            "positive_obligation",
            lambda r: r["obligation_direction"] == "positive"
            and _text(r["recipient_uei"]) != "" and r["recipient_country"] == "USA"
            and _text(r["award_id_fain"]) != "",
            "lookup", ["entity", "currency", "positive"],
            "在 USAspending 援助交易公开抽样中，受益方 {recipient_name} 的援助交易"
            "（FAIN {award_id_fain}，行动日 {action_date}，财年 {fiscal_year}）的 "
            "federal_action_obligation 是多少？",
            {"op": "field_decimal", "field": "federal_action_obligation"},
        ),
        _slot(
            "negative_obligation",
            lambda r: r["obligation_direction"] == "negative"
            and _text(r["award_id_fain"]) != "",
            "lookup", ["negative", "sign", "zero_negative_obligation"],
            "在 USAspending 援助交易公开抽样中，受益方 {recipient_name} 的援助交易"
            "（FAIN {award_id_fain}，行动日 {action_date}）属负向义务"
            "（obligation_direction=negative），其 federal_action_obligation 精确数值是多少？请保留负号。",
            {"op": "field_decimal", "field": "federal_action_obligation"},
        ),
        _slot(
            "zero_obligation",
            lambda r: r["obligation_direction"] == "zero"
            and _text(r["award_id_fain"]) != "",
            "lookup", ["zero", "sign", "zero_negative_obligation"],
            "在 USAspending 援助交易公开抽样中，受益方 {recipient_name} 的援助交易"
            "（FAIN {award_id_fain}，行动日 {action_date}）的 federal_action_obligation 数值是多少？",
            {"op": "field_decimal", "field": "federal_action_obligation"},
        ),
        _slot(
            "missing_uei",
            lambda r: _text(r["recipient_uei"]) == ""
            and _text(r["award_id_fain"]) != "",
            "filter", ["missing", "entity"],
            "在 USAspending 援助交易公开抽样中，受益方 {recipient_name} 的援助交易"
            "（FAIN {award_id_fain}）的 recipient_uei 字段原始值是什么？若为空请回答 null。",
            {"op": "field_or_null", "field": "recipient_uei"},
        ),
        _slot(
            "non_us_country",
            lambda r: _text(r["recipient_country"]) not in ("", "USA")
            and _text(r["award_id_fain"]) != "",
            "lookup", ["entity", "country"],
            "在 USAspending 援助交易公开抽样中，受益方 {recipient_name}"
            "（FAIN {award_id_fain}）的 recipient_country 代码是什么？",
            {"op": "field_text", "field": "recipient_country"},
        ),
        _slot(
            "old_fiscal_year",
            lambda r: _text(r["fiscal_year"]) in ("2019", "2020")
            and _text(r["award_id_fain"]) != "",
            "lookup", ["period"],
            "在 USAspending 援助交易公开抽样中，受益方 {recipient_name} 的援助交易"
            "（FAIN {award_id_fain}，行动日 {action_date}）的 fiscal_year 是多少？",
            {"op": "field_text", "field": "fiscal_year"},
        ),
        _slot(
            "large_bucket",
            lambda r: r["obligation_bucket"] == "large" and r["obligation_direction"] == "positive"
            and _text(r["award_id_fain"]) != "",
            "lookup", ["positive", "bucket"],
            "在 USAspending 援助交易公开抽样中，受益方 {recipient_name} 的大额援助义务"
            "（obligation_bucket=large，FAIN {award_id_fain}）的 federal_action_obligation 是多少？",
            {"op": "field_decimal", "field": "federal_action_obligation"},
        ),
        _slot(
            "missing_naics",
            lambda r: _text(r["naics_code"]) == ""
            and _text(r["award_id_fain"]) != "",
            "filter", ["missing", "entity"],
            "在 USAspending 援助交易公开抽样中，受益方 {recipient_name} 的援助交易"
            "（FAIN {award_id_fain}，行动日 {action_date}）的 naics_code 字段原始值是什么？"
            "若为空请回答 null。",
            {"op": "field_or_null", "field": "naics_code"},
        ),
        _slot(
            "assistance_type",
            lambda r: r["obligation_bucket"] == "micro" and r["obligation_direction"] == "positive"
            and _text(r["assistance_type"]) != "" and _text(r["award_id_fain"]) != "",
            "lookup", ["entity", "type"],
            "在 USAspending 援助交易公开抽样中，受益方 {recipient_name} 的援助交易"
            "（FAIN {award_id_fain}）的 assistance_type 是什么？",
            {"op": "field_text", "field": "assistance_type"},
        ),
    ],
}


def _is_public_safe_record(dataset: str, record: dict) -> bool:
    if dataset != "usaspending_assistance":
        return True
    name = _text(record.get("recipient_name")).upper()
    if not name:
        return False
    if "REDACTED" in name or "PII" in name:
        return False
    return True


# ---------------------------------------------------------------------------
# 确定性选择
# ---------------------------------------------------------------------------
def selection_key(seed: int, dataset: str, slot: str, line_no: int, rec_sha: str) -> str:
    return sha256_text(f"{seed}|{dataset}|{slot}|{line_no}|{rec_sha}")


def pick_slot_record(candidates: list[dict], dataset: str, slot: str, pred, seed: int,
                     used_lines: set[int]) -> dict | None:
    """从候选记录中按谓词筛选，再按 sha256 排序键取最小值；与候选输入顺序无关。"""
    best = None
    best_key = None
    for cand in candidates:
        line_no = cand["line_no"]
        if line_no in used_lines:
            continue
        record = cand["record"]
        if not _is_public_safe_record(dataset, record):
            continue
        try:
            ok = bool(pred(record))
        except (ValueError, KeyError, InvalidOperation):
            ok = False
        if not ok:
            continue
        key = selection_key(seed, dataset, slot, line_no, cand["sha256"])
        if best_key is None or key < best_key or (key == best_key and line_no < best["line_no"]):
            best_key = key
            best = cand
    return best


def load_clean_samples(gz_path: Path):
    """读取公开审计抽样，只允许 5 类公开数据源，返回按来源分组的候选与源统计。"""
    records_by_dataset: dict[str, list[dict]] = defaultdict(list)
    total_rows = 0
    type_counts: Counter = Counter()
    rule_versions: Counter = Counter()
    with gzip.open(gz_path, "rt", encoding="utf-8") as f:
        for line_no, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            record = json.loads(line)
            dataset = record.get("dataset_type")
            if dataset not in ALLOWED_DATASETS:
                raise ValueError(f"发现非公开/未授权数据源 dataset_type={dataset!r} (line {line_no})")
            _validate_public_record(dataset, record)
            total_rows += 1
            type_counts[dataset] += 1
            rv = _text(record.get("label_taxonomy_version"))
            rule_versions[rv] += 1
            records_by_dataset[dataset].append({
                "line_no": line_no,
                "record": record,
                "sha256": record_sha256(record),
            })
    return records_by_dataset, {
        "total_rows": total_rows,
        "type_counts": dict(type_counts),
        "rule_versions": dict(rule_versions),
    }


def _validate_public_record(dataset: str, record: dict) -> None:
    for key in record:
        lowered = str(key).lower()
        for token in FORBIDDEN_KEY_TOKENS:
            if token in lowered:
                raise ValueError(f"记录包含疑似内部字段名 {key!r} (dataset={dataset})")
    if dataset == "sec_fsds":
        if not FSDS_ZIP_RE.match(_text(record.get("source_zip"))):
            raise ValueError(f"FSDS 记录 source_zip 非公开季度文件: {record.get('source_zip')!r}")
    elif dataset in ("usaspending_contracts", "usaspending_assistance"):
        if not _text(record.get("source_zip")).startswith(USA_ZIP_PREFIX):
            raise ValueError(f"USAspending 记录 source_zip 非公开文件: {record.get('source_zip')!r}")


# ---------------------------------------------------------------------------
# 条目构造
# ---------------------------------------------------------------------------
def _display_context(record: dict) -> dict:
    return {k: ("" if v is None else str(v)) for k, v in record.items()}


def _rubric_for(spec: dict, query_type: str) -> str:
    op = spec["op"]
    if op == "field_decimal":
        return (
            f"答案须与记录字段 {spec['field']} 的十进制规范化值完全一致：去尾零但保留符号"
            "（例如 0.0000→0、-32820.96→-32820.96），不得使用浮点近似或改动数字正负号。"
        )
    if op == "field_text":
        return (
            f"答案须与记录字段 {spec['field']} 的原始文本（去除首尾空白）完全一致；"
            "不得改写、翻译或补充记录中不存在的值。"
        )
    if op == "field_or_null":
        return (
            f"答案须与记录字段 {spec['field']} 的原始值一致；空字符串视为缺失，必须回答 null，"
            "不得把缺失臆测为 0、N/A 或其他值。"
        )
    if op == "sum_decimal_filtered":
        return (
            "须按 python_truth 的过滤条件筛选记录后用十进制精确求和（包含负数和零值），"
            "并与给定 truth 完全一致；不得遗漏记录或使用浮点近似。"
        )
    if op == "count_rows_filtered":
        return (
            "须按 python_truth 的过滤条件逐条计数，返回整数并与给定 truth 完全一致；"
            "不得把空字符串误判为有效值。"
        )
    if op == "compare_two_values":
        return (
            "须用两条记录的真实字段值做十进制比较，严格大于才为 true，否则 false；"
            "不得凭语感或忽略负号/零值判断。"
        )
    return "答案须与公开抽样记录真实字段的确定性结果完全一致。"


def _make_record_item(dataset: str, slot: dict, cand: dict, index: int) -> dict:
    record = cand["record"]
    line_no = cand["line_no"]
    rec_sha = cand["sha256"]
    truth_spec = dict(slot["truth_spec"])
    truth = compute_truth(truth_spec, [record])
    question = slot["question"].format(**_display_context(record))
    for bad in ("（CIK ）", "（FAIN ）", "accession=（", "fy=", "{", "}"):
        if bad in question:
            raise ValueError(
                f"题目出现空标识/未展开占位符 ({bad!r}): dataset={dataset} slot={slot['slot']} line={line_no}"
            )
    evidence_fields = [
        f"{f}={_text(record.get(f))!r}" for f in EVIDENCE_FIELDS[dataset] if f in record
    ]
    evidence = (
        f"公开抽样来源 {AUDIT_SOURCE_LABEL} 第 {line_no} 行（{dataset}），"
        + "；".join(evidence_fields)
        + f"（规则预标注版本 {_text(record.get('label_taxonomy_version'))}）"
    )
    source_evidence = [
        f"{AUDIT_SOURCE_LABEL} line_no={line_no}",
        f"source_dataset={dataset}",
        f"record_sha256={rec_sha}",
    ] + [f"{f}={_text(record.get(f))}" for f in EVIDENCE_FIELDS[dataset] if f in record]
    return {
        "id": f"pub-v1-{SHORT_NAME[dataset]}-{index:03d}",
        "suite": SUITE,
        "source_dataset": dataset,
        "question": question,
        "query_type": slot["query_type"],
        "truth": truth,
        "python_truth": truth_spec,
        "evidence": evidence,
        "source_evidence": source_evidence,
        "rubric": _rubric_for(truth_spec, slot["query_type"]),
        "dataset_version": DATASET_VERSION,
        "rule_version": _text(record.get("label_taxonomy_version")),
        "traps": list(slot["traps"]),
        "source_records": [record],
        "source_line_nos": [line_no],
        "source_record_sha256s": [rec_sha],
    }


def _make_multi_item(dataset: str, item_id: str, question: str, query_type: str,
                     truth_spec: dict, source_records: list[dict],
                     line_nos: list[int], rec_shas: list[str], traps: list[str],
                     evidence_note: str) -> dict:
    truth = compute_truth(truth_spec, source_records)
    source_evidence = [
        f"{AUDIT_SOURCE_LABEL} line_no={line_no}" for line_no in line_nos
    ] + [f"source_dataset={dataset}"] + [
        f"record_{i + 1}_sha256={sha}" for i, sha in enumerate(rec_shas)
    ]
    evidence = (
        f"公开抽样来源 {AUDIT_SOURCE_LABEL} 行号 {line_nos}（{dataset}）；{evidence_note}；"
        f"规则预标注版本 {RULE_VERSION}"
    )
    return {
        "id": item_id,
        "suite": SUITE,
        "source_dataset": dataset,
        "question": question,
        "query_type": query_type,
        "truth": truth,
        "python_truth": truth_spec,
        "evidence": evidence,
        "source_evidence": source_evidence,
        "rubric": _rubric_for(truth_spec, query_type),
        "dataset_version": DATASET_VERSION,
        "rule_version": RULE_VERSION,
        "traps": traps,
        "source_records": source_records,
        "source_line_nos": line_nos,
        "source_record_sha256s": rec_shas,
    }


def _find_compare_pair(records: list[dict], seed: int) -> tuple[dict, dict]:
    """在同一授标的多笔合同交易中确定性选取较晚义务与较早义务不同的一对记录。"""
    groups: dict[str, list[dict]] = defaultdict(list)
    for cand in records:
        rec = cand["record"]
        if not _is_public_safe_record("usaspending_contracts", rec):
            continue
        groups[_text(rec.get("contract_award_unique_key"))].append(cand)
    best = None
    best_key = None
    for award_key, group in groups.items():
        if not award_key:
            continue
        ordered = sorted(
            group,
            key=lambda c: (
                _text(c["record"].get("action_date")),
                _text(c["record"].get("modification_number")),
                _text(c["record"].get("transaction_number")),
                c["line_no"],
            ),
        )
        for earlier, later in zip(ordered, ordered[1:]):
            if _text(earlier["record"].get("action_date")) == _text(later["record"].get("action_date")):
                continue
            if _text(earlier["record"].get("federal_action_obligation")) == _text(
                later["record"].get("federal_action_obligation")
            ):
                continue
            try:
                _dec(earlier["record"].get("federal_action_obligation"))
                _dec(later["record"].get("federal_action_obligation"))
            except ValueError:
                continue
            key = sha256_text(
                f"{seed}|usaspending_contracts|compare_award|{earlier['line_no']}|"
                f"{later['line_no']}|{earlier['sha256']}|{later['sha256']}"
            )
            if best_key is None or key < best_key:
                best_key = key
                best = (earlier, later)
    if best is None:
        raise ValueError("未找到可用于 compare 题目的同授标合同交易对")
    return best


def _build_extra_items(dataset: str, selected: list[dict], all_records: list[dict],
                       seed: int) -> list[dict]:
    records = [c["record"] for c in selected]
    line_nos = [c["line_no"] for c in selected]
    shas = [c["sha256"] for c in selected]
    short = SHORT_NAME[dataset]
    extras: list[dict] = []

    if dataset == "sec_fsds":
        extras.append(_make_multi_item(
            dataset, f"pub-v1-{short}-010",
            "在公开评测集 v1 选定的 9 条 SEC FSDS 记录中，uom=USD 的记录 value 合计是多少"
            "（按十进制精确求和）？",
            "aggregate",
            {"op": "sum_decimal_filtered", "value_field": "value",
             "filters": [{"field": "uom", "value": "USD"}]},
            records, line_nos, shas,
            ["aggregate", "currency", "period"],
            "仅对 uom=USD 的选定记录求和",
        ))
    elif dataset == "sec_companyfacts":
        extras.append(_make_multi_item(
            dataset, f"pub-v1-{short}-010",
            "在公开评测集 v1 选定的 9 条 SEC EDGAR companyfacts 记录中，value 小于 0 的记录数是多少？",
            "aggregate",
            {"op": "count_rows_filtered",
             "filters": [{"field": "value", "op": "lt_zero"}]},
            records, line_nos, shas,
            ["aggregate", "negative", "sign"],
            "统计选定记录中 value<0 的行数",
        ))
    elif dataset == "sec_submissions":
        extras.append(_make_multi_item(
            dataset, f"pub-v1-{short}-010",
            "在公开评测集 v1 选定的 9 条 SEC EDGAR submissions 记录中，report_date 缺失"
            "（空字符串）的记录数是多少？",
            "aggregate",
            {"op": "count_rows_filtered",
             "filters": [{"field": "report_date", "op": "missing"}]},
            records, line_nos, shas,
            ["aggregate", "missing", "period"],
            "统计选定记录中 report_date 为空字符串的行数",
        ))
    elif dataset == "usaspending_contracts":
        extras.append(_make_multi_item(
            dataset, f"pub-v1-{short}-010",
            "在公开评测集 v1 选定的 9 条 USAspending 合同交易记录中，federal_action_obligation "
            "的合计是多少（含负数和零值，按十进制精确求和）？",
            "aggregate",
            {"op": "sum_decimal_filtered", "value_field": "federal_action_obligation"},
            records, line_nos, shas,
            ["aggregate", "currency", "zero_negative_obligation", "negative", "zero"],
            "对选定 9 条合同交易记录的 federal_action_obligation 精确求和",
        ))
        earlier, later = _find_compare_pair(all_records, seed)
        rec_a, rec_b = earlier["record"], later["record"]
        question = (
            "在 USAspending 合同交易公开抽样中，同一授标 "
            f"{_text(rec_a.get('contract_award_unique_key'))} 的两笔交易分别发生于 "
            f"{_text(rec_a.get('action_date'))}（记录 A）与 {_text(rec_b.get('action_date'))}（记录 B），"
            f"且 federal_action_obligation 分别为 {_text(rec_a.get('federal_action_obligation'))} 与 "
            f"{_text(rec_b.get('federal_action_obligation'))}。较晚行动（记录 B）的 "
            "federal_action_obligation 是否严格大于较早行动（记录 A）？请回答 true 或 false。"
        )
        extras.append(_make_multi_item(
            dataset, f"pub-v1-{short}-011",
            question,
            "compare",
            {"op": "compare_two_values", "field": "federal_action_obligation"},
            [rec_a, rec_b], [earlier["line_no"], later["line_no"]],
            [earlier["sha256"], later["sha256"]],
            ["compare", "period", "zero_negative_obligation", "negative", "zero"],
            "按行动日期升序比较同一授标两笔交易的 federal_action_obligation",
        ))
    elif dataset == "usaspending_assistance":
        extras.append(_make_multi_item(
            dataset, f"pub-v1-{short}-010",
            "在公开评测集 v1 选定的 9 条 USAspending 援助交易记录中，federal_action_obligation "
            "的合计是多少（含负数和零值，按十进制精确求和）？",
            "aggregate",
            {"op": "sum_decimal_filtered", "value_field": "federal_action_obligation"},
            records, line_nos, shas,
            ["aggregate", "currency", "zero_negative_obligation", "negative", "zero"],
            "对选定 9 条援助交易记录的 federal_action_obligation 精确求和",
        ))
    return extras


def build_eval_items(records_by_dataset: dict[str, list[dict]], seed: int = SEED) -> list[dict]:
    items: list[dict] = []
    for dataset in DATASET_ORDER:
        candidates = records_by_dataset.get(dataset, [])
        used_lines: set[int] = set()
        selected: list[dict] = []
        rules = SLOTS[dataset]
        for index, slot in enumerate(rules, 1):
            cand = pick_slot_record(candidates, dataset, slot["slot"], slot["pred"], seed, used_lines)
            if cand is None:
                raise ValueError(f"槽位无可用记录: dataset={dataset} slot={slot['slot']}")
            used_lines.add(cand["line_no"])
            selected.append(cand)
            items.append(_make_record_item(dataset, slot, cand, index))
        items.extend(_build_extra_items(dataset, selected, candidates, seed))
    return items


# ---------------------------------------------------------------------------
# 盲评输入样例（白名单字段，不泄露模型身份）
# ---------------------------------------------------------------------------
def _truth_text(truth) -> str:
    if truth is None:
        return "null"
    if isinstance(truth, bool):
        return "true" if truth else "false"
    return str(truth)


def build_review_input(items: list[dict]) -> list[dict]:
    by_id = {item["id"]: item for item in items}
    review_items: list[dict] = []
    for item_id in REVIEW_SAMPLE_IDS:
        if item_id not in by_id:
            raise ValueError(f"盲评样例引用了不存在的题目 id: {item_id}")
        item = by_id[item_id]
        db_result = _truth_text(item["truth"])
        candidate_answer = (
            f"依据公开抽样记录（{DATASET_CN[item['source_dataset']]}），答案为：{db_result}。"
        )
        review_items.append({
            "id": item["id"],
            "question": item["question"],
            "candidate_answer": candidate_answer,
            "evidence": item["evidence"],
            "db_result": db_result,
            "source_evidence": list(item["source_evidence"]),
            "rubric": item["rubric"],
        })
    return review_items


# ---------------------------------------------------------------------------
# 序列化、落盘与元数据
# ---------------------------------------------------------------------------
def serialize_jsonl(items: list[dict]) -> bytes:
    lines = [json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":")) for item in items]
    return ("\n".join(lines) + "\n").encode("utf-8")


def build_all(gz_path: Path = DEFAULT_SOURCE_GZ, seed: int = SEED) -> tuple[list[dict], list[dict], dict]:
    if not Path(gz_path).exists():
        raise FileNotFoundError(f"公开审计抽样文件不存在: {gz_path}")
    records_by_dataset, source_stats = load_clean_samples(Path(gz_path))
    items = build_eval_items(records_by_dataset, seed=seed)
    review_items = build_review_input(items)
    eval_bytes = serialize_jsonl(items)
    review_bytes = serialize_jsonl(review_items)

    rule_versions = {item["rule_version"] for item in items}
    if len(rule_versions) != 1:
        raise ValueError(f"存在多个规则标注版本: {sorted(rule_versions)}")

    meta = {
        "dataset_version": DATASET_VERSION,
        "suite": SUITE,
        "rule_version": sorted(rule_versions)[0],
        "generator_script": "scripts/build_public_eval_set.py",
        "generator_version": GENERATOR_VERSION,
        "seed": seed,
        "selection_rule": (
            "每个来源按固定槽位谓词筛选候选记录，排除已选行与 USAspending 中受益方名称含 REDACTED/PII 的记录，"
            "按 sha256('{seed}|{dataset}|{slot}|{line_no}|{record_sha256}') 最小者确定性选取；"
            "extra 聚合/比较题从已选记录或同授标交易对按同规则确定性构造。"
        ),
        "generated_at_utc": GENERATED_AT_UTC,
        "source_file": AUDIT_SOURCE_LABEL,
        "source_file_sha256": file_sha256(Path(gz_path)),
        "source_total_rows": source_stats["total_rows"],
        "source_type_counts": source_stats["type_counts"],
        "source_rule_versions": source_stats["rule_versions"],
        "allowed_source_datasets": list(ALLOWED_DATASETS),
        "count": len(items),
        "counts_by_source": dict(Counter(item["source_dataset"] for item in items)),
        "counts_by_query_type": dict(Counter(item["query_type"] for item in items)),
        "traps_coverage": dict(Counter(trap for item in items for trap in item["traps"])),
        "items_source_lines": [
            {
                "id": item["id"],
                "source_dataset": item["source_dataset"],
                "source_line_nos": item["source_line_nos"],
                "source_record_sha256s": item["source_record_sha256s"],
            }
            for item in items
        ],
        "eval_jsonl": {
            "path": f"knowledge_assets/public_eval/{EVAL_FILENAME}",
            "sha256": sha256_bytes(eval_bytes),
            "bytes": len(eval_bytes),
            "lines": len(items),
        },
        "review_input_jsonl": {
            "path": f"knowledge_assets/public_eval/{REVIEW_FILENAME}",
            "sha256": sha256_bytes(review_bytes),
            "bytes": len(review_bytes),
            "lines": len(review_items),
            "ids": [x["id"] for x in review_items],
            "note": "候选答案为按 truth 确定性拼装，仅用于独立财务评审链路样例，不是 LLM 生成结果。",
        },
        "truth_computation": (
            "truth 全部由抽样记录真实字段按 python_truth 算子确定性计算（十进制精确、无浮点、无 LLM）；"
            "可用 scripts/run_public_eval.py 只读复算校验。"
        ),
    }
    return items, review_items, meta


def write_outputs(out_dir: Path, items: list[dict], review_items: list[dict], meta: dict) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    with (out_dir / EVAL_FILENAME).open("wb") as f:
        f.write(serialize_jsonl(items))
    with (out_dir / REVIEW_FILENAME).open("wb") as f:
        f.write(serialize_jsonl(review_items))
    meta_text = json.dumps(meta, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    with (out_dir / META_FILENAME).open("wb") as f:
        f.write(meta_text.encode("utf-8"))


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="构建公开数据固定评测集 public_finance_eval_v1（确定性、无 LLM）")
    parser.add_argument("--source-gz", default=str(DEFAULT_SOURCE_GZ), help="公开审计抽样 clean_samples.jsonl.gz 路径")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR), help="输出目录（评测集/元数据/盲评输入）")
    parser.add_argument("--seed", type=int, default=SEED, help="固定随机种子")
    args = parser.parse_args(argv)

    try:
        items, review_items, meta = build_all(Path(args.source_gz), seed=args.seed)
    except (FileNotFoundError, ValueError, OSError) as exc:
        print(f"[构建失败] {exc}", file=sys.stderr)
        return 2

    out_dir = Path(args.out_dir)
    write_outputs(out_dir, items, review_items, meta)
    print(
        f"公开固定评测集已生成: count={meta['count']} "
        f"sources={meta['counts_by_source']} "
        f"eval_sha256={meta['eval_jsonl']['sha256']}"
    )
    print(f"评测集: {out_dir / EVAL_FILENAME}")
    print(f"元数据: {out_dir / META_FILENAME}")
    print(f"盲评输入样例: {out_dir / REVIEW_FILENAME} ({len(review_items)} 条)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
