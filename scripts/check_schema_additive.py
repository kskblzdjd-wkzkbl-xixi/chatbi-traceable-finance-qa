#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""无外部依赖的增量 schema 文本校验脚本。

不连接任何数据库，仅解析 sql/schema_v2_additive.sql：
- 断言必需的新表、列、唯一约束、外键、CHECK 约束和视图存在；
- 断言没有对旧 9 表执行 DROP/ALTER/TRUNCATE/RENAME，也没有 DML/DDL 破坏性语句；
- 输出校验报告，失败时返回非零退出码。
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SQL = ROOT / "sql" / "schema_v2_additive.sql"

LEGACY_TABLES = [
    "contract_tb",
    "payment_tb",
    "fin_report_tb",
    "contract_main_tb",
    "contract_change_tb",
    "contract_party_tb",
    "contract_acceptance_tb",
    "contract_pay_stage_tb",
    "contract_receive_stage_tb",
]

NEW_TABLES = [
    "party_tb",
    "contract_line_tb",
    "contract_txn_tb",
    "contract_payment_plan_tb",
    "contract_invoice_tb",
    "invoice_line_tb",
    "contract_payment_tb",
    "contract_receipt_tb",
    "payment_allocation_tb",
    "payment_ledger_tb",
    "approval_instance_tb",
    "approval_record_tb",
    "audit_log_tb",
]

COMMON_TRACE_COLUMNS = [
    "created_at",
    "updated_at",
    "source_batch",
    "idempotency_key",
    "created_by",
    "source_dataset",
    "source_file",
    "source_row_no",
    "source_row_hash",
    "rule_version",
]

MONEY_COLUMNS = [
    "currency",
    "exchange_rate",
    "base_amount",
    "amount_type",
    "period_type",
    "fiscal_year",
    "fiscal_period",
]

MONEY_TABLES = [
    "contract_line_tb",
    "contract_txn_tb",
    "contract_payment_plan_tb",
    "contract_invoice_tb",
    "invoice_line_tb",
    "contract_payment_tb",
    "contract_receipt_tb",
    "payment_allocation_tb",
    "payment_ledger_tb",
    "approval_instance_tb",
]

TABLE_REQUIRED_COLUMNS = {
    "party_tb": [
        "party_id", "party_name", "party_name_norm", "party_type", "tax_no",
        "bank_account", "uei", "parent_party_id", "status", "human_verified",
        "verified_by", "verified_at", "version_no",
    ],
    "contract_line_tb": [
        "contract_no", "line_no", "item_name", "quantity", "unit_price",
        "amount", "tax_rate", "tax_amount", "net_amount", "cost_center",
        "project_code", "status", "version_no", "amended_from_line_id",
        "is_deleted",
    ],
    "contract_txn_tb": [
        "txn_no", "contract_no", "award_key", "txn_type", "txn_date",
        "effective_date", "amount", "correction_delete_ind", "is_deleted",
        "reversal_of_txn_no", "version_no", "valid_from", "last_modified",
    ],
    "contract_payment_plan_tb": [
        "plan_no", "contract_no", "installment_no", "due_date", "portion_pct",
        "planned_amount", "status", "version_no", "amended_from_plan_no",
    ],
    "contract_invoice_tb": [
        "invoice_no", "contract_no", "invoice_type", "invoice_date", "due_date",
        "amount", "net_amount", "tax_amount", "status",
        "return_against_invoice_no", "original_invoice_no", "version_no",
        "is_deleted",
    ],
    "invoice_line_tb": [
        "invoice_no", "line_no", "item_name", "quantity", "unit_price",
        "amount", "tax_rate", "tax_amount", "net_amount", "version_no",
    ],
    "contract_payment_tb": [
        "payment_no", "contract_no", "plan_id", "payment_date", "amount",
        "payment_method", "bank_account", "payer_party_id", "payee_party_id",
        "status", "voucher_no", "external_ref", "reversal_of_payment_no",
        "version_no",
    ],
    "contract_receipt_tb": [
        "receipt_no", "contract_no", "plan_id", "receipt_date", "amount",
        "receipt_method", "bank_account", "payer_party_id", "payee_party_id",
        "status", "voucher_no", "external_ref", "reversal_of_receipt_no",
        "version_no",
    ],
    "payment_allocation_tb": [
        "allocation_no", "payment_no", "receipt_no", "invoice_no", "contract_no",
        "plan_id", "allocated_amount", "allocation_date", "difference_amount",
        "status", "reversal_of_allocation_no", "version_no",
    ],
    "payment_ledger_tb": [
        "entry_no", "posting_date", "account_type", "party_id", "contract_no",
        "voucher_type", "voucher_no", "against_voucher_type",
        "against_voucher_no", "debit_amount", "credit_amount", "due_date",
        "cost_center", "project_code", "status", "reversal_of_entry_no",
        "version_no",
    ],
    "approval_instance_tb": [
        "instance_no", "biz_type", "biz_no", "rule_id", "amount_threshold",
        "status", "current_step", "requester", "requested_at", "finished_at",
        "version_no",
    ],
    "approval_record_tb": [
        "instance_no", "step_no", "approver", "decision", "comment",
        "decided_at", "evidence_ref", "version_no",
    ],
    "audit_log_tb": [
        "entity_type", "entity_id", "action", "actor", "before_json",
        "after_json", "reason", "trace_id", "version_no",
    ],
}

REQUIRED_UNIQUE_KEYS = {
    "party_tb": [("party_id",)],
    "contract_line_tb": [("contract_no", "line_no")],
    "contract_txn_tb": [("txn_no",)],
    "contract_payment_plan_tb": [("plan_no",)],
    "contract_invoice_tb": [("invoice_no",)],
    "invoice_line_tb": [("invoice_no", "line_no")],
    "contract_payment_tb": [("payment_no",)],
    "contract_receipt_tb": [("receipt_no",)],
    "payment_allocation_tb": [("allocation_no",)],
    "payment_ledger_tb": [("entry_no",)],
    "approval_instance_tb": [("instance_no",)],
    "approval_record_tb": [("instance_no", "step_no", "approver")],
    "audit_log_tb": [("idempotency_key",)],
}

REQUIRED_FOREIGN_KEYS = [
    ("contract_line_tb", "amended_from_line_id", "contract_line_tb"),
    ("contract_txn_tb", "reversal_of_txn_no", "contract_txn_tb"),
    ("contract_payment_plan_tb", "amended_from_plan_no", "contract_payment_plan_tb"),
    ("contract_invoice_tb", "return_against_invoice_no", "contract_invoice_tb"),
    ("contract_invoice_tb", "original_invoice_no", "contract_invoice_tb"),
    ("invoice_line_tb", "invoice_no", "contract_invoice_tb"),
    ("contract_payment_tb", "plan_id", "contract_payment_plan_tb"),
    ("contract_payment_tb", "payer_party_id", "party_tb"),
    ("contract_payment_tb", "payee_party_id", "party_tb"),
    ("contract_payment_tb", "reversal_of_payment_no", "contract_payment_tb"),
    ("contract_receipt_tb", "plan_id", "contract_payment_plan_tb"),
    ("contract_receipt_tb", "reversal_of_receipt_no", "contract_receipt_tb"),
    ("payment_allocation_tb", "payment_no", "contract_payment_tb"),
    ("payment_allocation_tb", "receipt_no", "contract_receipt_tb"),
    ("payment_allocation_tb", "invoice_no", "contract_invoice_tb"),
    ("payment_allocation_tb", "plan_id", "contract_payment_plan_tb"),
    ("payment_allocation_tb", "reversal_of_allocation_no", "payment_allocation_tb"),
    ("payment_ledger_tb", "party_id", "party_tb"),
    ("payment_ledger_tb", "reversal_of_entry_no", "payment_ledger_tb"),
    ("approval_record_tb", "instance_no", "approval_instance_tb"),
]

REQUIRED_CHECKS = {
    "party_tb": [("status", ["active", "inactive", "merged"])],
    "contract_line_tb": [("status", ["draft", "active", "cancelled", "closed"])],
    "contract_txn_tb": [
        ("txn_type", ["award", "change", "obligation", "deobligation", "payment", "reversal"]),
        ("correction_delete_ind", ["N", "A", "C", "D"]),
    ],
    "contract_payment_plan_tb": [("status", ["pending", "partial", "paid", "overdue", "cancelled"])],
    "contract_invoice_tb": [("status", ["draft", "issued", "partially_paid", "paid", "void"])],
    "contract_payment_tb": [("status", ["draft", "submitted", "confirmed", "cancelled", "reversed"])],
    "contract_receipt_tb": [("status", ["draft", "submitted", "confirmed", "cancelled", "reversed"])],
    "payment_allocation_tb": [("status", ["draft", "posted", "reversed"])],
    "payment_ledger_tb": [
        ("account_type", ["Receivable", "Payable"]),
        ("status", ["draft", "posted", "reversed"]),
    ],
    "approval_instance_tb": [("status", ["pending", "approved", "rejected", "cancelled"])],
    "approval_record_tb": [("decision", ["approved", "rejected", "delegated", "recalled"])],
}

REQUIRED_DATE_COLUMNS = {
    "contract_txn_tb": ["txn_date", "valid_from"],
    "contract_payment_plan_tb": ["due_date"],
    "contract_invoice_tb": ["invoice_date", "due_date"],
    "contract_payment_tb": ["payment_date"],
    "contract_receipt_tb": ["receipt_date"],
    "payment_allocation_tb": ["allocation_date"],
    "payment_ledger_tb": ["posting_date", "due_date"],
}

REQUIRED_VIEWS = {
    "v_contract_payment_summary": {
        "contract_payment_tb", "contract_receipt_tb",
        "payment_allocation_tb", "contract_payment_plan_tb",
    },
    "v_contract_balance": {"v_contract_payment_summary", "contract_txn_tb"},
    "v_contract_txn_summary": {"contract_txn_tb"},
}

# 视图注释中应说明对应的旧表口径（只检查文本里是否出现旧表名，不执行）。
LEGACY_VIEW_NOTES = [
    "contract_main_tb", "contract_change_tb", "payment_tb",
    "contract_pay_stage_tb", "contract_receive_stage_tb",
]

DESTRUCTIVE_STMT_RE = re.compile(r"\b(DROP|ALTER|TRUNCATE|RENAME)\b", re.I)
DML_STMT_RE = re.compile(
    r"\b(INSERT\s+INTO|REPLACE\s+INTO|DELETE\s+FROM|UPDATE\s+[A-Za-z_`][\w`]*\s+SET)\b", re.I
)


def strip_sql_comments(sql: str) -> str:
    """去掉 -- / # / /* */ 注释，避免注释中的文字影响结构解析。"""
    text = re.sub(r"/\*.*?\*/", " ", sql, flags=re.S)
    text = re.sub(r"(?m)--[^\n]*", " ", text)
    text = re.sub(r"(?m)#[^\n]*", " ", text)
    return text


def split_top_level(text: str) -> list[str]:
    """按逗号切分，忽略括号与引号内部的逗号。"""
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    quote = ""
    i = 0
    while i < len(text):
        ch = text[i]
        if quote:
            buf.append(ch)
            if ch == quote:
                if quote == "'" and i + 1 < len(text) and text[i + 1] == "'":
                    i += 1
                    buf.append(text[i])
                else:
                    quote = ""
        elif ch in ("'", '"', "`"):
            quote = ch
            buf.append(ch)
        elif ch == "(":
            depth += 1
            buf.append(ch)
        elif ch == ")":
            depth -= 1
            buf.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return [p for p in parts if p]


def _extract_parens(text: str) -> str:
    start = text.find("(")
    if start < 0:
        return ""
    depth = 0
    quote = ""
    for i in range(start, len(text)):
        ch = text[i]
        if quote:
            if ch == quote:
                quote = ""
            continue
        if ch in ("'", '"', "`"):
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return text[start + 1:i]
    return ""


def _clean_cols(fragment: str) -> list[str]:
    cols = []
    for c in _extract_parens(fragment).split(","):
        name = c.strip().strip("`").strip()
        if name:
            cols.append(name)
    return cols


def _parse_body(body: str) -> dict:
    columns: dict[str, str] = {}
    primary_key: list[str] = []
    uniques: list[dict] = []
    indexes: list[dict] = []
    foreign_keys: list[dict] = []
    checks: list[dict] = []

    for item in split_top_level(body):
        one_line = re.sub(r"\s+", " ", item).strip()
        upper = one_line.upper()
        if upper.startswith("PRIMARY KEY"):
            primary_key = _clean_cols(one_line)
        elif upper.startswith("UNIQUE"):
            rest = re.sub(r"^UNIQUE\s+(?:(?:KEY|INDEX)\s+)?", "", one_line, flags=re.I)
            m = re.match(r"^`?(\w+)`?\s*(\(.*)$", rest)
            name = m.group(1) if m else ""
            cols = _clean_cols(rest)
            uniques.append({"name": name, "columns": cols})
        elif upper.startswith("KEY ") or upper.startswith("INDEX ") or upper.startswith("FULLTEXT"):
            m = re.match(r"^(?:KEY|INDEX|FULLTEXT(?:\s+KEY)?)\s+`?(\w+)`?\s*(\(.*)$", one_line, re.I)
            if m:
                indexes.append({"name": m.group(1), "columns": _clean_cols(m.group(2))})
        elif upper.startswith("CONSTRAINT") or upper.startswith("FOREIGN KEY") or upper.startswith("CHECK"):
            if "FOREIGN KEY" in upper:
                m = re.search(
                    r"FOREIGN\s+KEY\s*\(([^)]*)\)\s*REFERENCES\s+`?(\w+)`?\s*\(([^)]*)\)",
                    one_line, re.I,
                )
                if m:
                    cols = [x.strip().strip("`") for x in m.group(1).split(",") if x.strip()]
                    ref_cols = [x.strip().strip("`") for x in m.group(3).split(",") if x.strip()]
                    cm = re.match(r"^CONSTRAINT\s+`?(\w+)`?", one_line, re.I)
                    actions = re.findall(
                        r"ON\s+(?:DELETE|UPDATE)\s+(RESTRICT|CASCADE|SET\s+NULL|SET\s+DEFAULT|NO\s+ACTION)",
                        one_line, re.I,
                    )
                    foreign_keys.append({
                        "name": cm.group(1) if cm else "",
                        "columns": cols,
                        "ref_table": m.group(2),
                        "ref_columns": ref_cols,
                        "referential_actions": [re.sub(r"\s+", " ", a).upper() for a in actions],
                    })
            elif "CHECK" in upper:
                cm = re.match(r"^CONSTRAINT\s+`?(\w+)`?\s+CHECK", one_line, re.I)
                checks.append({"name": cm.group(1) if cm else "", "expression": one_line})
        else:
            name = one_line.split(" ", 1)[0].strip("`")
            if re.match(r"^[A-Za-z_]\w*$", name):
                columns[name] = one_line
                if "CHECK" in upper:
                    checks.append({"name": f"inline_{name}", "expression": one_line})

    return {
        "columns": columns,
        "primary_key": primary_key,
        "uniques": uniques,
        "indexes": indexes,
        "foreign_keys": foreign_keys,
        "checks": checks,
    }


def parse_sql(sql: str) -> dict:
    stripped = strip_sql_comments(sql)
    statements = [s.strip() for s in stripped.split(";") if s.strip()]
    tables: dict[str, dict] = {}
    views: dict[str, dict] = {}
    for stmt in statements:
        m = re.match(
            r"^CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?`?(\w+)`?\s*\(",
            stmt, re.I | re.S,
        )
        if m:
            name = m.group(1)
            open_idx = stmt.find("(")
            depth = 0
            quote = ""
            close_idx = -1
            for i in range(open_idx, len(stmt)):
                ch = stmt[i]
                if quote:
                    if ch == quote:
                        quote = ""
                    continue
                if ch in ("'", '"', "`"):
                    quote = ch
                elif ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth == 0:
                        close_idx = i
                        break
            body = stmt[open_idx + 1:close_idx] if close_idx > open_idx else ""
            parsed = _parse_body(body)
            parsed["raw"] = stmt
            tables[name] = parsed
            continue
        vm = re.match(
            r"^CREATE\s+(?:OR\s+REPLACE\s+)?VIEW\s+`?(\w+)`?\s+AS\s+(.*)$",
            stmt, re.I | re.S,
        )
        if vm:
            name = vm.group(1)
            body = vm.group(2)
            refs = set(re.findall(
                r"\b(?:FROM|JOIN)\s+`?([A-Za-z_]\w*)`?", body, re.I,
            ))
            refs.discard("DUAL")
            views[name] = {"raw": stmt, "body": body, "references": sorted(refs)}
    return {
        "stripped": stripped,
        "statements": statements,
        "tables": tables,
        "views": views,
    }


def validate_sql(sql: str) -> dict:
    errors: list[str] = []
    parsed = parse_sql(sql)
    tables = parsed["tables"]
    views = parsed["views"]

    for name in NEW_TABLES:
        if name not in tables:
            errors.append(f"缺少必需新表: {name}")

    # 每张新表基础结构、公共追溯字段、主键、幂等唯一键
    for name in NEW_TABLES:
        t = tables.get(name)
        if not t:
            continue
        cols = t["columns"]
        if not t["primary_key"]:
            errors.append(f"{name}: 缺少 PRIMARY KEY")
        for col in COMMON_TRACE_COLUMNS:
            if col not in cols:
                errors.append(f"{name}: 缺公共追溯/幂等列 {col}")
        if "idempotency_key" in cols:
            has_idem_unique = any(
                u["columns"] == ["idempotency_key"] for u in t["uniques"]
            )
            if not has_idem_unique:
                errors.append(f"{name}: idempotency_key 缺少唯一约束")
        for col in TABLE_REQUIRED_COLUMNS.get(name, []):
            if col not in cols:
                errors.append(f"{name}: 缺必需列 {col}")
        if name in MONEY_TABLES:
            for col in MONEY_COLUMNS:
                if col not in cols:
                    errors.append(f"{name}: 金额事件表缺列 {col}")
            if "currency" in cols and "CHAR(3)" not in cols["currency"].upper():
                errors.append(f"{name}.currency: 应为 CHAR(3)")
            if "exchange_rate" in cols and "DECIMAL(18,6)" not in cols["exchange_rate"].upper():
                errors.append(f"{name}.exchange_rate: 应为 DECIMAL(18,6)")
            if "base_amount" in cols and "DECIMAL(18,2)" not in cols["base_amount"].upper():
                errors.append(f"{name}.base_amount: 应为 DECIMAL(18,2)")
        for col, expected in (("amount", "DECIMAL(18,2)"), ("planned_amount", "DECIMAL(18,2)"),
                              ("allocated_amount", "DECIMAL(18,2)")):
            if col in cols and expected not in cols[col].upper():
                errors.append(f"{name}.{col}: 应为 {expected}")
        for col in REQUIRED_DATE_COLUMNS.get(name, []):
            if col in cols:
                tokens = cols[col].split()
                col_type = tokens[1].upper() if len(tokens) > 1 else ""
                if col_type != "DATE":
                    errors.append(f"{name}.{col}: 应为 DATE 类型（当前 {col_type}）")
        for required_cols in REQUIRED_UNIQUE_KEYS.get(name, []):
            if not any(tuple(u["columns"]) == tuple(required_cols) for u in t["uniques"]):
                errors.append(
                    f"{name}: 缺少唯一约束 {required_cols}（现有 {[u['columns'] for u in t['uniques']]}）"
                )
        for col, values in REQUIRED_CHECKS.get(name, []):
            matched = any(col in c["expression"].split("CHECK", 1)[-1] for c in t["checks"])
            if not matched:
                errors.append(f"{name}: 缺少对 {col} 的 CHECK 状态机约束")
                continue
            expr = next(c["expression"] for c in t["checks"] if col in c["expression"].split("CHECK", 1)[-1])
            for val in values:
                if val not in expr:
                    errors.append(f"{name}: {col} CHECK 缺枚举值 {val}")
        if name in ("contract_payment_tb", "contract_receipt_tb", "payment_allocation_tb",
                    "payment_ledger_tb", "contract_txn_tb", "contract_payment_plan_tb",
                    "contract_invoice_tb", "contract_line_tb", "approval_instance_tb"):
            if "version_no" not in cols:
                errors.append(f"{name}: 缺少版本字段 version_no")

    # 外键：必需的都在，且只引用新表/自身，不引用旧表
    all_fks = []
    for tname, t in tables.items():
        for fk in t["foreign_keys"]:
            all_fks.append((tname, fk))
            if fk["ref_table"] in LEGACY_TABLES:
                errors.append(f"{tname}: 外键引用了旧表 {fk['ref_table']}（违反不动老表原则）")
            if fk["ref_table"] not in NEW_TABLES:
                errors.append(f"{tname}: 外键引用未知表 {fk['ref_table']}")
    for tname, col, ref_table in REQUIRED_FOREIGN_KEYS:
        t = tables.get(tname)
        if not t:
            continue
        found = any(
            fk["columns"] == [col] and fk["ref_table"] == ref_table
            for fk in t["foreign_keys"]
        )
        if not found:
            errors.append(f"{tname}: 缺少外键 {col} -> {ref_table}")

    # MySQL 8.0.16+ 限制：CHECK 约束不能引用带 ON UPDATE/ON DELETE 参照动作的外键列
    # （真实 MySQL 8.4 执行 sql/schema_v2_additive.sql 时 ERR 3823 暴露，静态校验补齐）。
    for tname, t in tables.items():
        action_cols: dict[str, list[str]] = {}
        for fk in t["foreign_keys"]:
            if fk.get("referential_actions"):
                for col in fk["columns"]:
                    action_cols.setdefault(col, []).append(fk["name"] or "fk")
        if not action_cols:
            continue
        for chk in t["checks"]:
            expr = chk["expression"].split("CHECK", 1)[-1]
            hit_cols = sorted(set(re.findall(r"[A-Za-z_]\w*", expr)) & set(action_cols))
            for col in hit_cols:
                errors.append(
                    f"{tname}: CHECK {chk['name']} 引用了带外键参照动作的列 {col}"
                    f"（MySQL 8.0.16+ 禁止，冲突外键: {', '.join(action_cols[col])}）"
                )

    # 视图
    for vname, required_refs in REQUIRED_VIEWS.items():
        v = views.get(vname)
        if not v:
            errors.append(f"缺少必需视图: {vname}")
            continue
        missing = required_refs - set(v["references"])
        if missing:
            errors.append(f"{vname}: 未引用预期表/视图 {sorted(missing)}")
        for ref in v["references"]:
            if ref not in NEW_TABLES and ref not in views:
                errors.append(f"{vname}: 引用了未知表/视图 {ref}")

    # 旧表保护：禁止破坏性 DDL/DML；禁止重建旧表
    legacy_errors: list[str] = []
    for stmt in parsed["statements"]:
        if DESTRUCTIVE_STMT_RE.search(stmt):
            op = DESTRUCTIVE_STMT_RE.search(stmt).group(1).upper()
            touched = [t for t in LEGACY_TABLES if re.search(rf"\b{t}\b", stmt)]
            if touched:
                legacy_errors.append(f"禁止对旧表执行 {op}: {', '.join(touched)}")
            else:
                errors.append(f"增量迁移不应包含破坏性语句 {op}: {stmt[:80]}")
        if DML_STMT_RE.search(stmt):
            touched = [t for t in LEGACY_TABLES if re.search(rf"\b{t}\b", stmt)]
            if touched:
                legacy_errors.append(f"禁止对旧表执行 DML: {', '.join(touched)}")
            else:
                errors.append(f"增量迁移不应包含 DML 语句: {stmt[:80]}")
        cm = re.match(
            r"^CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?`?(\w+)`?", stmt, re.I,
        )
        if cm and cm.group(1) in LEGACY_TABLES:
            legacy_errors.append(f"禁止重建/覆盖旧表: {cm.group(1)}")
    errors.extend(legacy_errors)

    # 视图注释说明旧表口径
    raw_sql = sql
    missing_notes = [t for t in LEGACY_VIEW_NOTES if re.search(rf"\b{t}\b", raw_sql) is None]
    for t in missing_notes:
        errors.append(f"视图注释缺少旧表口径说明: {t}")

    unique_count = sum(len(t["uniques"]) for t in tables.values())
    fk_count = len(all_fks)
    check_count = sum(len(t["checks"]) for t in tables.values())

    return {
        "ok": not errors,
        "errors": errors,
        "tables": {name: {
            "columns": len(t["columns"]),
            "unique_keys": len(t["uniques"]),
            "foreign_keys": len(t["foreign_keys"]),
            "checks": len(t["checks"]),
        } for name, t in sorted(tables.items())},
        "table_count": len([n for n in NEW_TABLES if n in tables]),
        "required_table_count": len(NEW_TABLES),
        "views": {name: v["references"] for name, v in sorted(views.items())},
        "legacy_tables": LEGACY_TABLES,
        "legacy_tables_untouched": not legacy_errors,
        "constraints": {
            "unique_keys": unique_count,
            "foreign_keys": fk_count,
            "checks": check_count,
        },
    }


def format_report(report: dict, sql_path: str) -> str:
    lines = []
    status = "PASS" if report["ok"] else "FAIL"
    lines.append(f"[check_schema_additive] {status}  {sql_path}")
    lines.append(
        f"- 新表: {report['table_count']}/{report['required_table_count']}；"
        f"唯一约束 {report['constraints']['unique_keys']}，"
        f"外键 {report['constraints']['foreign_keys']}，"
        f"CHECK {report['constraints']['checks']}"
    )
    for name, info in report["tables"].items():
        lines.append(
            f"  - {name}: 列 {info['columns']}, 唯一 {info['unique_keys']}, "
            f"外键 {info['foreign_keys']}, CHECK {info['checks']}"
        )
    lines.append(f"- 视图: {', '.join(report['views'].keys()) or '无'}")
    for vname, refs in report["views"].items():
        lines.append(f"  - {vname} -> {', '.join(refs)}")
    lines.append(
        f"- 旧表保护: {'PASS' if report['legacy_tables_untouched'] else 'FAIL'} "
        f"({len(report['legacy_tables'])} 张旧表无破坏性 DDL/DML)"
    )
    if report["errors"]:
        lines.append(f"- 错误 {len(report['errors'])} 项:")
        for err in report["errors"]:
            lines.append(f"  ! {err}")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="校验增量 schema SQL（不连接数据库）")
    parser.add_argument("--sql", default=str(DEFAULT_SQL), help="待校验的 SQL 文件路径")
    parser.add_argument("--json", action="store_true", help="输出 JSON 报告")
    args = parser.parse_args()
    sql_path = Path(args.sql)
    if not sql_path.exists():
        print(f"[check_schema_additive] FAIL  文件不存在: {sql_path}")
        return 1
    report = validate_sql(sql_path.read_text(encoding="utf-8"))
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(format_report(report, str(sql_path)))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
