#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""演示切片 → schema v2 新表 的小规模导入与对账（97 计划 05 + 11）。

做什么：
  1) 只取仓库内 synthetic/*.csv（合成演示切片，不冒充真实企业数据）：
     contract_party / contract_main / contract_change / contract_pay_stage / contract_receive_stage；
  2) 映射到 schema v2 新表：party_tb / contract_txn_tb / contract_payment_plan_tb /
     contract_payment_tb / contract_receipt_tb / payment_allocation_tb；
  3) 按 idempotency_key 去重批量插入（重复运行为幂等跳过，不覆盖历史）；
  4) 用对账视图 v_contract_payment_summary / v_contract_balance 与旧表逐合同对账，
     输出差异说明；旧表只读、不修改、不删除；
  5) 默认 dry-run 只打印计划；--apply 才真正写 MySQL 并落 manifest / 历史台账。

边界：
  - 在线 MySQL 只放演示切片；亿级数据走 Spark / Parquet，不灌在线库；
  - 本脚本不读公开 10 GiB 原始数据、不跑 Spark、不改旧 9 表结构。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
for _p in (str(ROOT),):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import pymysql  # noqa: E402

from settings import DB  # noqa: E402

SYNTHETIC_DIR = ROOT / "synthetic"
DEFAULT_MANIFEST = ROOT / "knowledge_assets" / "sql_slice" / "demo_slice_v1.json"
DEFAULT_HISTORY_DIR = ROOT / "knowledge_assets" / "pipeline"
RULE_VERSION = "sql-slice-v1"
EVAL_REF_VERSION = "public_finance_eval_v1"

SOURCE_FILES = [
    "contract_party.csv",
    "contract_main.csv",
    "contract_change.csv",
    "contract_pay_stage.csv",
    "contract_receive_stage.csv",
]

TABLE_COLUMNS = {
    "party_tb": [
        "party_id", "party_name", "party_name_norm", "party_type", "status",
        "human_verified", "version_no", "created_by", "source_batch", "source_dataset",
        "source_file", "source_row_no", "source_row_hash", "rule_version", "idempotency_key",
    ],
    "contract_txn_tb": [
        "txn_no", "contract_no", "txn_type", "txn_date", "amount", "amount_type",
        "currency", "exchange_rate", "base_amount", "period_type", "fiscal_year",
        "fiscal_period", "correction_delete_ind", "is_deleted", "version_no", "created_by",
        "source_batch", "source_dataset", "source_file", "source_row_no",
        "source_row_hash", "rule_version", "idempotency_key",
    ],
    "contract_payment_plan_tb": [
        "plan_no", "contract_no", "installment_no", "due_date", "planned_amount",
        "amount_type", "currency", "exchange_rate", "base_amount", "period_type",
        "fiscal_year", "fiscal_period", "status", "version_no", "created_by",
        "source_batch", "source_dataset", "source_file", "source_row_no",
        "source_row_hash", "rule_version", "idempotency_key",
    ],
    "contract_payment_tb": [
        "payment_no", "contract_no", "payment_date", "amount", "amount_type",
        "currency", "exchange_rate", "base_amount", "period_type", "fiscal_year",
        "fiscal_period", "payer_party_id", "payee_party_id", "status", "version_no",
        "created_by", "source_batch", "source_dataset", "source_file", "source_row_no",
        "source_row_hash", "rule_version", "idempotency_key",
    ],
    "contract_receipt_tb": [
        "receipt_no", "contract_no", "receipt_date", "amount", "amount_type",
        "currency", "exchange_rate", "base_amount", "period_type", "fiscal_year",
        "fiscal_period", "payer_party_id", "payee_party_id", "status", "version_no",
        "created_by", "source_batch", "source_dataset", "source_file", "source_row_no",
        "source_row_hash", "rule_version", "idempotency_key",
    ],
    "payment_allocation_tb": [
        "allocation_no", "payment_no", "receipt_no", "contract_no", "allocated_amount",
        "amount_type", "currency", "exchange_rate", "base_amount", "period_type",
        "fiscal_year", "fiscal_period", "allocation_date", "difference_amount", "status",
        "version_no", "created_by", "source_batch", "source_dataset", "source_file",
        "source_row_no", "source_row_hash", "rule_version", "idempotency_key",
    ],
}


def _sha256(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _idem(table: str, business_key: str) -> str:
    return f"{table}:{_sha256(business_key)[:48]}"


def _row_hash(row: dict) -> str:
    blob = json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return _sha256(blob)


def _year_period(date_str: str):
    m = re.match(r"^(\d{4})-(\d{2})", (date_str or "").strip())
    if not m:
        return None, None
    return int(m.group(1)), int(m.group(2))


def load_csv(name: str) -> list[dict]:
    path = SYNTHETIC_DIR / name
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return [dict(r) for r in csv.DictReader(f)]


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def compute_batch_id() -> str:
    payload = {name: file_sha256(SYNTHETIC_DIR / name) for name in SOURCE_FILES}
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return "sqlslice-" + _sha256(blob)[:12]


def _norm_name(name: str) -> str:
    return re.sub(r"\s+", "", (name or "").strip())


# ---------------------------------------------------------------------------
# 纯函数映射（便于单测，不依赖数据库）
# ---------------------------------------------------------------------------
def build_party_rows(rows, batch_id, rule_version=RULE_VERSION):
    seen = {}
    out = []
    for idx, r in enumerate(rows, start=2):
        name = (r.get("party_name") or "").strip()
        if not name or name in seen:
            continue
        role = (r.get("party_role") or "").strip()
        party_type = "customer" if role == "甲方" else ("supplier" if role == "乙方" else "other")
        pid = "PTY-" + _sha256(_norm_name(name))[:12]
        seen[name] = pid
        out.append({
            "party_id": pid, "party_name": name, "party_name_norm": _norm_name(name),
            "party_type": party_type, "status": "active", "human_verified": 0,
            "version_no": 1, "created_by": "script:import_schema_v2_slice",
            "source_batch": batch_id, "source_dataset": "synthetic_demo_slice",
            "source_file": "synthetic/contract_party.csv", "source_row_no": idx,
            "source_row_hash": _row_hash(r), "rule_version": rule_version,
            "idempotency_key": _idem("party_tb", pid),
        })
    return out


def build_contract_party_map(rows):
    """contract_no -> {甲方: party_id, 乙方: party_id}"""
    out: dict[str, dict] = {}
    for r in rows:
        cno = (r.get("contract_no") or "").strip()
        role = (r.get("party_role") or "").strip()
        name = (r.get("party_name") or "").strip()
        if not cno or not name:
            continue
        out.setdefault(cno, {})[role] = "PTY-" + _sha256(_norm_name(name))[:12]
    return out


def build_txn_rows(contract_main_rows, change_rows, batch_id, rule_version=RULE_VERSION):
    out = []
    for idx, r in enumerate(contract_main_rows, start=2):
        cno = r["contract_no"].strip()
        d = r["sign_date"].strip()
        amt = Decimal(r["contract_amount"])
        y, p = _year_period(d)
        out.append({
            "txn_no": f"TXN-AWARD-{cno}", "contract_no": cno, "txn_type": "award",
            "txn_date": d, "amount": amt, "amount_type": "contract_amount",
            "currency": "CNY", "exchange_rate": Decimal("1.000000"), "base_amount": amt,
            "period_type": "duration", "fiscal_year": y, "fiscal_period": p,
            "correction_delete_ind": "N", "is_deleted": 0, "version_no": 1,
            "created_by": "script:import_schema_v2_slice",
            "source_batch": batch_id, "source_dataset": "synthetic_demo_slice",
            "source_file": "synthetic/contract_main.csv", "source_row_no": idx,
            "source_row_hash": _row_hash(r), "rule_version": rule_version,
            "idempotency_key": _idem("contract_txn_tb", f"TXN-AWARD-{cno}"),
        })
    for idx, r in enumerate(change_rows, start=2):
        cno = r["contract_no"].strip()
        d = r["change_date"].strip()
        amt = Decimal(r["change_amount"])
        y, p = _year_period(d)
        txn_no = f"TXN-{r['change_no'].strip()}"
        out.append({
            "txn_no": txn_no, "contract_no": cno, "txn_type": "change",
            "txn_date": d, "amount": amt, "amount_type": "change_amount",
            "currency": "CNY", "exchange_rate": Decimal("1.000000"), "base_amount": amt,
            "period_type": "duration", "fiscal_year": y, "fiscal_period": p,
            "correction_delete_ind": "N", "is_deleted": 0, "version_no": 1,
            "created_by": "script:import_schema_v2_slice",
            "source_batch": batch_id, "source_dataset": "synthetic_demo_slice",
            "source_file": "synthetic/contract_change.csv", "source_row_no": idx,
            "source_row_hash": _row_hash(r), "rule_version": rule_version,
            "idempotency_key": _idem("contract_txn_tb", txn_no),
        })
    return out


def build_plan_rows(pay_rows, batch_id, rule_version=RULE_VERSION):
    out = []
    seq: dict[str, int] = {}
    for idx, r in enumerate(pay_rows, start=2):
        cno = r["contract_no"].strip()
        seq[cno] = seq.get(cno, 0) + 1
        d = r["pay_date"].strip()
        amt = Decimal(r["pay_amount"])
        plan_no = f"PP-{r['pay_doc_no'].strip()}"
        y, p = _year_period(d)
        out.append({
            "plan_no": plan_no, "contract_no": cno, "installment_no": seq[cno],
            "due_date": d, "planned_amount": amt, "amount_type": "payment_plan",
            "currency": "CNY", "exchange_rate": Decimal("1.000000"), "base_amount": amt,
            "period_type": "duration", "fiscal_year": y, "fiscal_period": p,
            "status": "paid", "version_no": 1, "created_by": "script:import_schema_v2_slice",
            "source_batch": batch_id, "source_dataset": "synthetic_demo_slice",
            "source_file": "synthetic/contract_pay_stage.csv", "source_row_no": idx,
            "source_row_hash": _row_hash(r), "rule_version": rule_version,
            "idempotency_key": _idem("contract_payment_plan_tb", plan_no),
        })
    return out


def build_payment_rows(pay_rows, party_map, batch_id, rule_version=RULE_VERSION):
    out = []
    for idx, r in enumerate(pay_rows, start=2):
        cno = r["contract_no"].strip()
        d = r["pay_date"].strip()
        amt = Decimal(r["pay_amount"])
        payment_no = r["pay_doc_no"].strip()
        y, p = _year_period(d)
        pm = party_map.get(cno, {})
        out.append({
            "payment_no": payment_no, "contract_no": cno, "payment_date": d,
            "amount": amt, "amount_type": "payment", "currency": "CNY",
            "exchange_rate": Decimal("1.000000"), "base_amount": amt, "period_type": "instant",
            "fiscal_year": y, "fiscal_period": p,
            "payer_party_id": pm.get("甲方"), "payee_party_id": pm.get("乙方"),
            "status": "confirmed", "version_no": 1, "created_by": "script:import_schema_v2_slice",
            "source_batch": batch_id, "source_dataset": "synthetic_demo_slice",
            "source_file": "synthetic/contract_pay_stage.csv", "source_row_no": idx,
            "source_row_hash": _row_hash(r), "rule_version": rule_version,
            "idempotency_key": _idem("contract_payment_tb", payment_no),
        })
    return out


def build_receipt_rows(receive_rows, party_map, batch_id, rule_version=RULE_VERSION):
    out = []
    for idx, r in enumerate(receive_rows, start=2):
        cno = r["contract_no"].strip()
        d = r["receive_date"].strip()
        amt = Decimal(r["receive_amount"])
        receipt_no = r["receive_doc_no"].strip()
        y, p = _year_period(d)
        pm = party_map.get(cno, {})
        out.append({
            "receipt_no": receipt_no, "contract_no": cno, "receipt_date": d,
            "amount": amt, "amount_type": "receipt", "currency": "CNY",
            "exchange_rate": Decimal("1.000000"), "base_amount": amt, "period_type": "instant",
            "fiscal_year": y, "fiscal_period": p,
            # 收款合同：付款方=乙方（客户/承租方），收款方=甲方（我方）
            "payer_party_id": pm.get("乙方"), "payee_party_id": pm.get("甲方"),
            "status": "confirmed", "version_no": 1, "created_by": "script:import_schema_v2_slice",
            "source_batch": batch_id, "source_dataset": "synthetic_demo_slice",
            "source_file": "synthetic/contract_receive_stage.csv", "source_row_no": idx,
            "source_row_hash": _row_hash(r), "rule_version": rule_version,
            "idempotency_key": _idem("contract_receipt_tb", receipt_no),
        })
    return out


def build_allocation_rows(pay_rows, receive_rows, batch_id, rule_version=RULE_VERSION):
    out = []
    for idx, r in enumerate(pay_rows, start=2):
        d = r["pay_date"].strip()
        amt = Decimal(r["pay_amount"])
        payment_no = r["pay_doc_no"].strip()
        y, p = _year_period(d)
        alloc_no = f"ALLOC-{payment_no}"
        out.append({
            "allocation_no": alloc_no, "payment_no": payment_no, "receipt_no": None,
            "contract_no": r["contract_no"].strip(), "allocated_amount": amt,
            "amount_type": "allocation", "currency": "CNY",
            "exchange_rate": Decimal("1.000000"), "base_amount": amt, "period_type": "instant",
            "fiscal_year": y, "fiscal_period": p, "allocation_date": d,
            "difference_amount": Decimal("0.00"), "status": "posted", "version_no": 1,
            "created_by": "script:import_schema_v2_slice",
            "source_batch": batch_id, "source_dataset": "synthetic_demo_slice",
            "source_file": "synthetic/contract_pay_stage.csv", "source_row_no": idx,
            "source_row_hash": _row_hash(r), "rule_version": rule_version,
            "idempotency_key": _idem("payment_allocation_tb", alloc_no),
        })
    for idx, r in enumerate(receive_rows, start=2):
        d = r["receive_date"].strip()
        amt = Decimal(r["receive_amount"])
        receipt_no = r["receive_doc_no"].strip()
        y, p = _year_period(d)
        alloc_no = f"ALLOC-{receipt_no}"
        out.append({
            "allocation_no": alloc_no, "payment_no": None, "receipt_no": receipt_no,
            "contract_no": r["contract_no"].strip(), "allocated_amount": amt,
            "amount_type": "allocation", "currency": "CNY",
            "exchange_rate": Decimal("1.000000"), "base_amount": amt, "period_type": "instant",
            "fiscal_year": y, "fiscal_period": p, "allocation_date": d,
            "difference_amount": Decimal("0.00"), "status": "posted", "version_no": 1,
            "created_by": "script:import_schema_v2_slice",
            "source_batch": batch_id, "source_dataset": "synthetic_demo_slice",
            "source_file": "synthetic/contract_receive_stage.csv", "source_row_no": idx,
            "source_row_hash": _row_hash(r), "rule_version": rule_version,
            "idempotency_key": _idem("payment_allocation_tb", alloc_no),
        })
    return out


def build_all_rows(batch_id: str, rule_version: str = RULE_VERSION) -> dict:
    parties = load_csv("contract_party.csv")
    contract_main = load_csv("contract_main.csv")
    changes = load_csv("contract_change.csv")
    pays = load_csv("contract_pay_stage.csv")
    receives = load_csv("contract_receive_stage.csv")
    party_map = build_contract_party_map(parties)
    return {
        "party_tb": build_party_rows(parties, batch_id, rule_version),
        "contract_txn_tb": build_txn_rows(contract_main, changes, batch_id, rule_version),
        "contract_payment_plan_tb": build_plan_rows(pays, batch_id, rule_version),
        "contract_payment_tb": build_payment_rows(pays, party_map, batch_id, rule_version),
        "contract_receipt_tb": build_receipt_rows(receives, party_map, batch_id, rule_version),
        "payment_allocation_tb": build_allocation_rows(pays, receives, batch_id, rule_version),
    }


# ---------------------------------------------------------------------------
# 数据库写入（幂等）与对账
# ---------------------------------------------------------------------------
def _exists_idem(cur, table: str, idem: str) -> bool:
    cur.execute(f"SELECT id FROM `{table}` WHERE idempotency_key = %s", (idem,))
    return cur.fetchone() is not None


def import_rows(conn, rows_by_table: dict) -> list[dict]:
    report = []
    with conn.cursor() as cur:
        for table, rows in rows_by_table.items():
            cols = TABLE_COLUMNS[table]
            inserted = skipped = 0
            col_sql = ", ".join(f"`{c}`" for c in cols)
            ph = ", ".join(["%s"] * len(cols))
            for row in rows:
                if _exists_idem(cur, table, row["idempotency_key"]):
                    skipped += 1
                    continue
                cur.execute(
                    f"INSERT INTO `{table}` ({col_sql}) VALUES ({ph})",
                    [row[c] for c in cols],
                )
                inserted += 1
            # 付款单回填 plan_id（按 plan_no = PP-<payment_no>）
            if table == "contract_payment_tb":
                cur.execute(
                    "UPDATE contract_payment_tb p JOIN contract_payment_plan_tb pl "
                    "ON pl.plan_no = CONCAT('PP-', p.payment_no) "
                    "SET p.plan_id = pl.id WHERE p.plan_id IS NULL"
                )
            report.append({"table": table, "planned": len(rows),
                           "inserted": inserted, "skipped_existing": skipped})
    conn.commit()
    return report


def _to_dec(v):
    return Decimal(str(v if v is not None else 0))


def reconcile(conn) -> dict:
    """新旧表逐合同对账：金额要求精确一致；余额差异需给出可解释说明。"""
    with conn.cursor() as cur:
        cur.execute("""SELECT contract_no, COUNT(*), COALESCE(SUM(pay_amount),0)
                       FROM contract_pay_stage_tb GROUP BY contract_no""")
        legacy_pay = {r[0]: (int(r[1]), _to_dec(r[2])) for r in cur.fetchall()}
        cur.execute("""SELECT contract_no, COUNT(*), COALESCE(SUM(receive_amount),0)
                       FROM contract_receive_stage_tb GROUP BY contract_no""")
        legacy_recv = {r[0]: (int(r[1]), _to_dec(r[2])) for r in cur.fetchall()}
        cur.execute("SELECT contract_no, contract_amount, settlement_amount, paid_amount, payable_unpaid, received_amount, receivable_unpaid FROM contract_main_tb")
        legacy_main = {
            r[0]: {
                "contract_amount": _to_dec(r[1]), "settlement_amount": _to_dec(r[2]),
                "paid_amount": _to_dec(r[3]), "payable_unpaid": _to_dec(r[4]),
                "received_amount": _to_dec(r[5]), "receivable_unpaid": _to_dec(r[6]),
            } for r in cur.fetchall()
        }
        cur.execute("SELECT contract_no, COALESCE(SUM(change_amount),0) FROM contract_change_tb GROUP BY contract_no")
        legacy_change = {r[0]: _to_dec(r[1]) for r in cur.fetchall()}

        cur.execute("""SELECT contract_no,
                         COALESCE(SUM(CASE WHEN txn_type='award' THEN base_amount END),0),
                         COALESCE(SUM(CASE WHEN txn_type='change' THEN base_amount END),0)
                       FROM contract_txn_tb WHERE is_deleted=0 GROUP BY contract_no""")
        v2_txn = {r[0]: (_to_dec(r[1]), _to_dec(r[2])) for r in cur.fetchall()}
        cur.execute("""SELECT contract_no, payment_count, payment_amount,
                              receipt_count, receipt_amount, allocated_amount
                       FROM v_contract_payment_summary""")
        v2_pay = {r[0]: {"payment_count": int(r[1]), "payment_amount": _to_dec(r[2]),
                         "receipt_count": int(r[3]), "receipt_amount": _to_dec(r[4]),
                         "allocated_amount": _to_dec(r[5])} for r in cur.fetchall()}
        cur.execute("""SELECT contract_no, net_txn_base_amount, balance_base_amount
                       FROM v_contract_balance""")
        v2_bal = {r[0]: {"net_txn": _to_dec(r[1]), "balance": _to_dec(r[2])} for r in cur.fetchall()}

    mismatches = []
    balance_checks = []
    contracts = sorted(set(legacy_main) | set(v2_pay))
    for cno in contracts:
        lp_count, lp_amt = legacy_pay.get(cno, (0, Decimal("0")))
        lr_count, lr_amt = legacy_recv.get(cno, (0, Decimal("0")))
        lc = legacy_change.get(cno, Decimal("0"))
        award, change = v2_txn.get(cno, (Decimal("0"), Decimal("0")))
        vp = v2_pay.get(cno, {"payment_count": 0, "payment_amount": Decimal("0"),
                              "receipt_count": 0, "receipt_amount": Decimal("0"),
                              "allocated_amount": Decimal("0")})
        lm = legacy_main.get(cno, {})
        if (lp_count, lp_amt) != (vp["payment_count"], vp["payment_amount"]):
            mismatches.append({"contract_no": cno, "check": "payment",
                               "legacy": [lp_count, str(lp_amt)],
                               "v2": [vp["payment_count"], str(vp["payment_amount"])]})
        if (lr_count, lr_amt) != (vp["receipt_count"], vp["receipt_amount"]):
            mismatches.append({"contract_no": cno, "check": "receipt",
                               "legacy": [lr_count, str(lr_amt)],
                               "v2": [vp["receipt_count"], str(vp["receipt_amount"])]})
        if award != lm.get("contract_amount", Decimal("0")):
            mismatches.append({"contract_no": cno, "check": "award_vs_contract_amount",
                               "legacy": str(lm.get("contract_amount")), "v2": str(award)})
        if change != lc:
            mismatches.append({"contract_no": cno, "check": "change_sum",
                               "legacy": str(lc), "v2": str(change)})
        if vp["payment_amount"] != lm.get("paid_amount", Decimal("0")):
            mismatches.append({"contract_no": cno, "check": "paid_amount",
                               "legacy": str(lm.get("paid_amount")),
                               "v2": str(vp["payment_amount"])})
        if vp["receipt_amount"] != lm.get("received_amount", Decimal("0")):
            mismatches.append({"contract_no": cno, "check": "received_amount",
                               "legacy": str(lm.get("received_amount")),
                               "v2": str(vp["receipt_amount"])})

        balance = (v2_bal.get(cno) or {}).get("balance", Decimal("0"))
        contract_amount = lm.get("contract_amount", Decimal("0"))
        settlement = lm.get("settlement_amount", Decimal("0"))
        payable_unpaid = lm.get("payable_unpaid", Decimal("0"))
        receivable_unpaid = lm.get("receivable_unpaid", Decimal("0"))
        received = lm.get("received_amount", Decimal("0"))
        if receivable_unpaid > 0 or (received > 0 and payable_unpaid == 0):
            expected = receivable_unpaid + change
            note = "收款合同：以 receivable_unpaid 为基数 + 后续变更合计"
        else:
            effective_settlement = settlement if settlement > 0 else contract_amount + change
            expected = payable_unpaid + (contract_amount + change - effective_settlement)
            note = "付款合同：payable_unpaid + (合同额 + 变更 - 结算额)；settlement=0 视为未结算"
        balance_checks.append({
            "contract_no": cno,
            "v2_balance": str(balance),
            "legacy_expected_balance": str(expected),
            "matched": balance == expected,
            "note": note,
        })

    unexplained = [b for b in balance_checks if not b["matched"]]
    return {
        "contracts_checked": len(contracts),
        "exact_mismatches": mismatches,
        "balance_checks": balance_checks,
        "balance_unexplained": unexplained,
        "ok": not mismatches and not unexplained,
    }


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------
def _json_default(o):
    if isinstance(o, Decimal):
        return str(o)
    return str(o)


def main() -> int:
    parser = argparse.ArgumentParser(description="演示切片导入 schema v2 新表并对账（默认 dry-run）")
    parser.add_argument("--apply", action="store_true", help="真正写 MySQL 并写 manifest/history")
    parser.add_argument("--reconcile-only", action="store_true", help="只跑对账，不导入")
    parser.add_argument("--batch-id", default="", help="批次号（默认按 synthetic 文件 sha256 生成）")
    parser.add_argument("--rule-version", default=RULE_VERSION)
    parser.add_argument("--manifest-out", default=str(DEFAULT_MANIFEST))
    parser.add_argument("--history-dir", default=str(DEFAULT_HISTORY_DIR))
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    batch_id = args.batch_id or compute_batch_id()
    rows_by_table = build_all_rows(batch_id, args.rule_version)
    plan = {t: len(rows) for t, rows in rows_by_table.items()}

    result = {"batch_id": batch_id, "rule_version": args.rule_version,
              "mode": "apply" if args.apply else ("reconcile_only" if args.reconcile_only else "dry_run"),
              "planned_rows": plan}

    conn = pymysql.connect(**DB)
    try:
        if args.apply:
            result["import"] = import_rows(conn, rows_by_table)
        if args.apply or args.reconcile_only:
            result["reconciliation"] = reconcile(conn)
        if args.apply:
            manifest = {
                "schema_version": "sql-slice-v1",
                "batch_id": batch_id,
                "rule_version": args.rule_version,
                "eval_ref_version": EVAL_REF_VERSION,
                "data_scope": "synthetic_demo_slice（合成演示数据，不是真实企业/客户数据）",
                "online_mysql_policy": "在线 MySQL 只放演示切片；亿级数据走 Spark/Parquet",
                "data_as_of": "2026-08-31",
                "source_files": [
                    {"path": f"synthetic/{n}", "sha256": file_sha256(SYNTHETIC_DIR / n)}
                    for n in SOURCE_FILES
                ],
                "row_counts": plan,
                "reconciliation_ok": result["reconciliation"]["ok"],
                "generated_at": datetime.now(timezone.utc).isoformat(),
            }
            mpath = Path(args.manifest_out)
            mpath.parent.mkdir(parents=True, exist_ok=True)
            mpath.write_text(json.dumps(manifest, ensure_ascii=False, indent=2, default=_json_default),
                             encoding="utf-8")
            hdir = Path(args.history_dir)
            hdir.mkdir(parents=True, exist_ok=True)
            hist = hdir / "sql_slice_history.jsonl"
            rec = {
                "ts": datetime.now(timezone.utc).isoformat(),
                "batch_id": batch_id, "rule_version": args.rule_version,
                "row_counts": plan, "reconciliation_ok": result["reconciliation"]["ok"],
                "manifest": str(mpath),
            }
            with hist.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False, default=_json_default) + "\n")
    finally:
        conn.close()

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2, default=_json_default))
    else:
        print(f"[import_schema_v2_slice] mode={result['mode']} batch_id={batch_id}")
        print(f"- 计划行数: {plan}")
        if "import" in result:
            for item in result["import"]:
                print(f"  * {item['table']}: 插入 {item['inserted']} / 幂等跳过 {item['skipped_existing']}")
        rec = result.get("reconciliation")
        if rec:
            print(f"- 对账合同数: {rec['contracts_checked']}；精确差异 {len(rec['exact_mismatches'])}；"
                  f"余额未解释差异 {len(rec['balance_unexplained'])}；ok={rec['ok']}")
            for m in rec["exact_mismatches"][:10]:
                print(f"  ! {m['contract_no']} {m['check']}: legacy={m['legacy']} v2={m['v2']}")
            for b in rec["balance_unexplained"][:10]:
                print(f"  ! 余额差异 {b['contract_no']}: legacy期望={b['legacy_expected_balance']} v2={b['v2_balance']}")
        else:
            print("- dry-run 未写 MySQL；对账在 --apply / --reconcile-only 时执行")
    ok = bool(result.get("reconciliation", {}).get("ok", True))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
