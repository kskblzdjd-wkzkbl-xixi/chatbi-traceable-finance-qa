# -*- coding: utf-8 -*-
"""schema v2 演示切片导入：映射纯函数、幂等键、金额守恒、对账口径。
不依赖 MySQL 的用例如常运行；依赖 MySQL 的用例在本地无库时跳过。"""
import importlib.util
import json
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "import_schema_v2_slice.py"


def _load():
    spec = importlib.util.spec_from_file_location("import_schema_v2_slice", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


IMP = _load()


def _mysql_available() -> bool:
    try:
        import pymysql
        from settings import DB
        conn = pymysql.connect(connect_timeout=2, read_timeout=2, **DB)
        conn.close()
        return True
    except Exception:
        return False


MYSQL_OK = _mysql_available()


def test_build_rows_counts_and_idempotency_stability():
    batch = IMP.compute_batch_id()
    assert batch.startswith("sqlslice-")
    assert batch == IMP.compute_batch_id()  # 同一批文件 sha256 确定性
    rows = IMP.build_all_rows(batch)
    counts = {t: len(v) for t, v in rows.items()}
    assert counts == {
        "party_tb": 8,
        "contract_txn_tb": 15,       # 8 award + 7 change
        "contract_payment_plan_tb": 10,
        "contract_payment_tb": 10,
        "contract_receipt_tb": 2,
        "payment_allocation_tb": 12,  # 10 付款核销 + 2 收款核销
    }
    # 幂等键唯一且跨批次稳定（不含 batch_id/rule_version）
    for table, items in rows.items():
        keys = [r["idempotency_key"] for r in items]
        assert len(keys) == len(set(keys)), f"{table} 幂等键重复"
        assert all(len(k) <= 128 for k in keys)
    rows_b2 = IMP.build_all_rows("another-batch")
    for table in rows:
        assert [r["idempotency_key"] for r in rows[table]] == \
            [r["idempotency_key"] for r in rows_b2[table]]


def test_party_dedupe_and_type_mapping():
    parties = IMP.load_csv("contract_party.csv")
    rows = IMP.build_party_rows(parties, "b1")
    names = [r["party_name"] for r in rows]
    assert len(names) == len(set(names)) == 8
    by_name = {r["party_name"]: r for r in rows}
    assert by_name["天晟建设集团"]["party_type"] == "customer"
    assert by_name["滨海建工有限公司"]["party_type"] == "supplier"
    assert all(r["human_verified"] == 0 for r in rows)
    for r in rows:
        assert r["party_id"].startswith("PTY-") and len(r["party_id"]) == 16


def test_txn_mapping_amounts_and_types():
    mains = IMP.load_csv("contract_main.csv")
    changes = IMP.load_csv("contract_change.csv")
    rows = IMP.build_txn_rows(mains, changes, "b1")
    awards = [r for r in rows if r["txn_type"] == "award"]
    chgs = [r for r in rows if r["txn_type"] == "change"]
    assert len(awards) == 8 and len(chgs) == 7
    assert sum(r["amount"] for r in awards) == sum(Decimal(r["contract_amount"]) for r in mains)
    assert sum(r["amount"] for r in chgs) == sum(Decimal(r["change_amount"]) for r in changes)
    for r in rows:
        assert r["currency"] == "CNY"
        assert r["base_amount"] == r["amount"]
        assert r["is_deleted"] == 0 and r["correction_delete_ind"] == "N"
        assert r["fiscal_year"] == 2026 and 1 <= r["fiscal_period"] <= 12


def test_payment_plan_receipt_and_allocation_conservation():
    pays = IMP.load_csv("contract_pay_stage.csv")
    receives = IMP.load_csv("contract_receive_stage.csv")
    parties = IMP.load_csv("contract_party.csv")
    pm = IMP.build_contract_party_map(parties)
    plans = IMP.build_plan_rows(pays, "b1")
    payments = IMP.build_payment_rows(pays, pm, "b1")
    receipts = IMP.build_receipt_rows(receives, pm, "b1")
    allocs = IMP.build_allocation_rows(pays, receives, "b1")

    pay_total = sum(Decimal(r["pay_amount"]) for r in pays)
    assert sum(r["planned_amount"] for r in plans) == pay_total
    assert sum(r["amount"] for r in payments) == pay_total
    assert sum(r["allocated_amount"] for r in allocs if r["payment_no"]) == pay_total
    recv_total = sum(Decimal(r["receive_amount"]) for r in receives)
    assert sum(r["amount"] for r in receipts) == recv_total
    assert sum(r["allocated_amount"] for r in allocs if r["receipt_no"]) == recv_total

    # 每条付款/收款链都有核销来源（chk_allocation_source）
    assert all((r["payment_no"] is not None) or (r["receipt_no"] is not None) for r in allocs)
    assert all(r["status"] == "posted" for r in allocs)
    assert all(r["status"] == "confirmed" for r in payments + receipts)
    # 付款单 payer=甲方、payee=乙方；收款单相反
    p0 = next(r for r in payments if r["payment_no"] == "FK-2026-001")
    assert p0["payer_party_id"] == pm["HT-2026-001"]["甲方"]
    assert p0["payee_party_id"] == pm["HT-2026-001"]["乙方"]
    r0 = next(r for r in receipts if r["receipt_no"] == "SK-2026-001")
    assert r0["payer_party_id"] == pm["HT-2026-008"]["乙方"]
    assert r0["payee_party_id"] == pm["HT-2026-008"]["甲方"]
    # 计划按合同分期编号
    ht1_plans = [r for r in plans if r["contract_no"] == "HT-2026-001"]
    assert [r["installment_no"] for r in ht1_plans] == [1, 2, 3]


def test_cli_help_and_dry_run():
    h = subprocess.run([sys.executable, str(SCRIPT), "--help"], cwd=ROOT,
                       capture_output=True, text=True, encoding="utf-8")
    assert h.returncode == 0
    assert "--apply" in h.stdout and "--reconcile-only" in h.stdout

    if not MYSQL_OK:
        pytest.skip("本地 MySQL 不可用")
    r = subprocess.run([sys.executable, str(SCRIPT), "--json"], cwd=ROOT,
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stdout + r.stderr
    out = json.loads(r.stdout)
    assert out["mode"] == "dry_run"
    assert out["planned_rows"]["party_tb"] == 8
    assert "reconciliation" not in out


def test_manifest_matches_computed_batch():
    manifest_path = ROOT / "knowledge_assets" / "sql_slice" / "demo_slice_v1.json"
    if not manifest_path.exists():
        pytest.skip("manifest 尚未生成（需一次 --apply）")
    m = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert m["batch_id"] == IMP.compute_batch_id()
    assert m["eval_ref_version"] == IMP.EVAL_REF_VERSION
    assert m["row_counts"]["party_tb"] == 8
    assert m["reconciliation_ok"] is True


@pytest.mark.skipif(not MYSQL_OK, reason="本地 MySQL 不可用")
def test_reconcile_only_matches_after_import():
    r = subprocess.run([sys.executable, str(SCRIPT), "--reconcile-only", "--json"],
                       cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stdout + r.stderr
    out = json.loads(r.stdout)
    rec = out["reconciliation"]
    assert rec["ok"] is True
    assert rec["contracts_checked"] == 8
    assert rec["exact_mismatches"] == []
    assert rec["balance_unexplained"] == []
    assert all(b["matched"] for b in rec["balance_checks"])
