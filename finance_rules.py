#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""公开财务/合同数据清洗与规则预标注的单一规则源（single source of truth）。

`scripts/audit_full_finance_data.py`（全量审计 v2）与
`scripts/clean_label_finance_data.py`（pilot v1 清洗）共同引用本模块，
避免币种/单位白名单、日期区间、数值解析与质量标记口径漂移。

说明：
  - 这里的标签一律是“规则预标注”（label_status=rule_preselected，human_reviewed=false），
    不是人工金标；只有人工复核后才能改成 human_confirmed；
  - 缺失（missing）与未知/非法（unknown/invalid）严格区分，逐条错误映射到质量标记枚举。
"""
from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal, InvalidOperation

# ---------------------------------------------------------------------------
# 版本
# ---------------------------------------------------------------------------
RULES_VERSION = "v2-full-20261221"
PILOT_TAXONOMY_VERSION = "v1"

# ---------------------------------------------------------------------------
# 币种与单位白名单
# ---------------------------------------------------------------------------
# ISO 4217 币种：v2 起按“币种”合法处理，不再把 CAD/EUR/CNY 等误判为 unknown_unit
ISO_CURRENCIES = frozenset({
    "USD", "EUR", "GBP", "CAD", "AUD", "JPY", "CNY", "CHF", "HKD", "INR", "BRL",
    "KRW", "SGD", "NZD", "SEK", "NOK", "DKK", "ZAR", "MXN", "TWD", "PLN", "TRY",
    "RUB", "ILS", "AED", "SAR", "THB", "IDR", "MYR", "PHP", "VND", "CZK", "HUF",
    "CLP", "COP", "PEN", "ARS", "RON", "BGN", "ISK", "UAH", "EGP", "NGN", "KES",
    "PKR", "BDT", "LKR",
})

# 非币种但已知的 XBRL/财务单位（统一大写后比较）
KNOWN_SPECIAL_UNITS = frozenset({
    "SHARES", "PURE", "%", "USD/SHARES", "USD/SHARE", "PERCENT", "PERCENTAGE",
    "USD/SHARES/UNIT",
})
UNIT_PER_SHARE_RE = re.compile(r"^[A-Z]{3}/(SHARES?|SHARE)$")

# 任意 ISO 币种的每股单位，如 EUR/SHARES
ANY_CURRENCY_PER_SHARE_RE = re.compile(r"^[A-Z]{3}/(SHARES?|SHARE)$")

# USAspending 归档默认美元；带单位列时仅接受以下美元别名
USD_UNIT_ALIASES = frozenset({"USD", "US DOLLARS", "DOLLAR", "DOLLARS"})

# pilot v1 的旧单位白名单（保留给 clean_label_finance_data 以维持已有行为）
PILOT_V1_UNITS = frozenset({"USD", "USD/shares", "shares", "pure", "%", "USD/share"})

UNIT_CLASS_MEANING = {
    "missing": "单位为缺失（空值）",
    "currency": "ISO 4217 币种",
    "other_known": "已知非币种单位（股数/比例/每股等）",
    "unknown": "无法识别的未知单位",
}


def normalize_unit(uom: str) -> str:
    return (uom or "").strip().upper()


def normalize_currency(code: str) -> str:
    return (code or "").strip().upper()


def classify_unit(uom: str) -> str:
    """把单位字符串分类为 missing / currency / other_known / unknown（v2 规则）。"""
    u = normalize_unit(uom)
    if not u:
        return "missing"
    if u in ISO_CURRENCIES:
        return "currency"
    if u in KNOWN_SPECIAL_UNITS or UNIT_PER_SHARE_RE.match(u):
        return "other_known"
    return "unknown"


def classify_currency(code: str) -> str:
    """把币种代码分类为 missing / iso_currency / unknown。"""
    c = normalize_currency(code)
    if not c:
        return "missing"
    return "iso_currency" if c in ISO_CURRENCIES else "unknown"


def is_iso_currency(code: str) -> bool:
    return normalize_currency(code) in ISO_CURRENCIES


def is_usd_currency(code: str) -> bool:
    """USAspending/归档校验口径：仅接受 USD（其他 ISO 币种也拒绝）。"""
    return normalize_currency(code) == "USD"


def is_usd_unit(unit: str) -> bool:
    return normalize_unit(unit) in USD_UNIT_ALIASES


# ---------------------------------------------------------------------------
# 质量标记枚举（缺失与未知/非法分开）
# ---------------------------------------------------------------------------
QUALITY_FLAGS = {
    "missing_value": "数值字段为空（缺失）",
    "invalid_value": "数值非空但无法解析为有限数值（非法）",
    "missing_amount": "必填金额字段为空（缺失）",
    "invalid_date": "日期缺失或非 YYYY-MM-DD/YYYYMMDD 或超出 1990..采集日",
    "invalid_date_order": "日期顺序倒挂（如履约结束早于开始）",
    "missing_unit": "单位为空（缺失）",
    "unknown_unit": "单位不在币种/已知单位白名单（未知）",
    "missing_currency": "币种为空（缺失）",
    "unknown_currency": "币种不在 ISO 白名单（未知/不接受）",
    "unknown_concept": "科目/标签不在已知角色映射（未知）",
    "duplicate": "业务键/全字段重复",
    "correction_or_delete": "修正/删除指示记录，单独隔离",
}
QUALITY_FLAG_ENUM = tuple(QUALITY_FLAGS)
TEXT_QUALITY_FLAGS = ("invalid_filing_date", "invalid_report_date")

# ---------------------------------------------------------------------------
# label_status / human_reviewed 语义
# ---------------------------------------------------------------------------
LABEL_STATUS_RULE_PRESELECTED = "rule_preselected"
LABEL_STATUS_HUMAN_CONFIRMED = "human_confirmed"
LABEL_STATUS_HUMAN_REJECTED = "human_rejected"
LABEL_STATUSES = {
    LABEL_STATUS_RULE_PRESELECTED: "仅规则预标注，human_reviewed=false；人工复核前不得称为人工金标",
    LABEL_STATUS_HUMAN_CONFIRMED: "已人工复核确认（human_reviewed=true）",
    LABEL_STATUS_HUMAN_REJECTED: "人工复核驳回，不得作为正样本",
}
HUMAN_REVIEWED_DEFAULT = False


def make_label_fields(rule_version: str = RULES_VERSION,
                      label_status: str = LABEL_STATUS_RULE_PRESELECTED,
                      human_reviewed: bool = HUMAN_REVIEWED_DEFAULT) -> dict:
    """生成统一的标签元数据字段（默认是规则预标注、未人工复核）。"""
    if label_status not in LABEL_STATUSES:
        raise ValueError(f"未知 label_status: {label_status}")
    return {
        "label_status": label_status,
        "human_reviewed": bool(human_reviewed),
        "label_taxonomy_version": rule_version,
    }


def is_human_gold(record: dict) -> bool:
    """只有人工确认且 human_reviewed=true 才算人工金标；规则预标注一律不是。"""
    return (
        (record or {}).get("label_status") == LABEL_STATUS_HUMAN_CONFIRMED
        and (record or {}).get("human_reviewed") is True
    )


# ---------------------------------------------------------------------------
# 日期
# ---------------------------------------------------------------------------
MIN_VALID_DATE = "19900101"
DEFAULT_MAX_DATE = "20991231"

DATE_STATUS_OK = "ok"
DATE_STATUS_MISSING = "missing"
DATE_STATUS_INVALID_FORMAT = "invalid_format"
DATE_STATUS_OUT_OF_RANGE = "out_of_range"


def check_date(s: str, max_yyyymmdd: str = DEFAULT_MAX_DATE, *,
               allow_future: bool = False) -> tuple[str | None, str]:
    """解析 YYYY-MM-DD 或 YYYYMMDD，并校验合法区间 [19900101, max_yyyymmdd]。

    返回 (YYYYMMDD | None, status)，status ∈ ok / missing / invalid_format / out_of_range。
    allow_future=True 时跳过“晚于采集日”的上界（仅用于履约结束等未来日期）。
    """
    raw = (s or "").strip()
    if not raw:
        return None, DATE_STATUS_MISSING
    text = raw[:10] if len(raw) >= 10 and raw[4] == "-" and raw[7] == "-" else raw
    fmt = "%Y-%m-%d" if "-" in text else "%Y%m%d"
    if fmt == "%Y%m%d" and (len(text) != 8 or not text.isdigit()):
        return None, DATE_STATUS_INVALID_FORMAT
    try:
        dt = datetime.strptime(text, fmt)
    except ValueError:
        return None, DATE_STATUS_INVALID_FORMAT
    ymd = dt.strftime("%Y%m%d")
    if ymd < MIN_VALID_DATE:
        return None, DATE_STATUS_OUT_OF_RANGE
    if not allow_future and ymd > max_yyyymmdd:
        return None, DATE_STATUS_OUT_OF_RANGE
    return ymd, DATE_STATUS_OK


def parse_iso_date(s: str, max_yyyymmdd: str = DEFAULT_MAX_DATE,
                   *, allow_future: bool = False) -> str | None:
    """解析 YYYY-MM-DD 或 YYYYMMDD；非法/早于 1990/晚于采集日返回 None，否则返回 YYYYMMDD。"""
    if allow_future:
        return check_date(s, max_yyyymmdd, allow_future=True)[0]
    return check_date(s, max_yyyymmdd)[0]


def is_valid_date(s: str, max_yyyymmdd: str = DEFAULT_MAX_DATE,
                  *, allow_future: bool = False) -> bool:
    return check_date(s, max_yyyymmdd, allow_future=allow_future)[1] == DATE_STATUS_OK


def parse_date(s: str, max_yyyymmdd: str = DEFAULT_MAX_DATE) -> bool:
    """SEC 8 位 YYYYMMDD 严格校验（兼容旧接口：不接受 YYYY-MM-DD）。"""
    raw = (s or "").strip()
    if len(raw) != 8 or not raw.isdigit():
        return False
    return check_date(raw, max_yyyymmdd)[1] == DATE_STATUS_OK


# ---------------------------------------------------------------------------
# 数值
# ---------------------------------------------------------------------------
NUMBER_STATUS_OK = "ok"
NUMBER_STATUS_MISSING = "missing"
NUMBER_STATUS_INVALID = "invalid"


def validate_number(raw) -> tuple[Decimal | None, str]:
    """返回 (Decimal | None, status)；status ∈ ok / missing / invalid。

    空值 -> missing；非空但无法解析为有限 Decimal（如 NaN/Inf/12abc）-> invalid。
    """
    s = ("" if raw is None else str(raw)).strip()
    if not s:
        return None, NUMBER_STATUS_MISSING
    try:
        value = Decimal(s)
    except InvalidOperation:
        cleaned = s.replace(",", "").replace("$", "").replace(" ", "")
        if not cleaned:
            return None, NUMBER_STATUS_MISSING
        try:
            value = Decimal(cleaned)
        except InvalidOperation:
            return None, NUMBER_STATUS_INVALID
    if not value.is_finite():
        return None, NUMBER_STATUS_INVALID
    return value, NUMBER_STATUS_OK


# 兼容旧接口名（audit v2）
parse_amount_flag = validate_number


def parse_amount(raw) -> Decimal | None:
    """兼容旧接口：合法返回 Decimal，缺失/非法返回 None。"""
    value, status = validate_number(raw)
    return value if status == NUMBER_STATUS_OK else None
