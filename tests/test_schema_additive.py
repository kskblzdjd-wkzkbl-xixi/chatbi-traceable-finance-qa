# -*- coding: utf-8 -*-
import importlib.util
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SQL_PATH = ROOT / "sql" / "schema_v2_additive.sql"
CHECK_SCRIPT = ROOT / "scripts" / "check_schema_additive.py"


def _load_check_module():
    spec = importlib.util.spec_from_file_location("check_schema_additive", CHECK_SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


CHECK = _load_check_module()


def test_additive_sql_passes_structure_and_legacy_safety():
    sql = SQL_PATH.read_text(encoding="utf-8")
    report = CHECK.validate_sql(sql)
    assert report["ok"], report["errors"]
    assert report["table_count"] == report["required_table_count"] == 13
    assert report["legacy_tables_untouched"] is True
    assert set(report["tables"]) == set(CHECK.NEW_TABLES)
    # 没有额外创建旧表，也没有任何旧表被重建
    parsed = CHECK.parse_sql(sql)
    assert set(parsed["tables"]) == set(CHECK.NEW_TABLES)
    for view in ("v_contract_payment_summary", "v_contract_balance", "v_contract_txn_summary"):
        assert view in report["views"]
    assert report["constraints"]["unique_keys"] >= 13
    assert report["constraints"]["foreign_keys"] >= len(CHECK.REQUIRED_FOREIGN_KEYS)
    assert report["constraints"]["checks"] >= 20


def test_new_tables_have_required_columns_constraints_and_types():
    sql = SQL_PATH.read_text(encoding="utf-8")
    parsed = CHECK.parse_sql(sql)
    tables = parsed["tables"]

    for name in CHECK.NEW_TABLES:
        cols = tables[name]["columns"]
        for col in CHECK.COMMON_TRACE_COLUMNS:
            assert col in cols, f"{name} 缺 {col}"
        assert tables[name]["primary_key"] == ["id"]
        assert any(u["columns"] == ["idempotency_key"] for u in tables[name]["uniques"])

    for name in CHECK.MONEY_TABLES:
        cols = tables[name]["columns"]
        for col in CHECK.MONEY_COLUMNS:
            assert col in cols, f"{name} 缺金额/期间列 {col}"
        assert cols["currency"].upper().startswith("CURRENCY CHAR(3)")
        assert "DECIMAL(18,6)" in cols["exchange_rate"].upper()
        assert "DECIMAL(18,2)" in cols["base_amount"].upper()

    txn_cols = tables["contract_txn_tb"]["columns"]
    for col in ("txn_type", "correction_delete_ind", "is_deleted", "reversal_of_txn_no",
                "valid_from", "last_modified", "award_key", "source_dataset", "source_row_hash"):
        assert col in txn_cols
    assert txn_cols["txn_date"].upper().startswith("TXN_DATE DATE")
    assert "CHECK (txn_type IN ('award', 'change', 'obligation', 'deobligation', 'payment', 'reversal'))" in \
        " ".join(c["expression"] for c in tables["contract_txn_tb"]["checks"])

    assert tables["contract_payment_tb"]["columns"]["payment_date"].upper().startswith("PAYMENT_DATE DATE")
    assert tables["contract_payment_tb"]["columns"]["amount"].upper().startswith("AMOUNT DECIMAL(18,2)")
    assert "draft" in tables["contract_payment_tb"]["raw"] and "reversed" in tables["contract_payment_tb"]["raw"]

    assert tables["contract_payment_plan_tb"]["columns"]["due_date"].upper().startswith("DUE_DATE DATE")
    assert tables["payment_allocation_tb"]["columns"]["allocation_date"].upper().startswith("ALLOCATION_DATE DATE")
    assert any(
        ("contract_no", "line_no") == tuple(u["columns"])
        for u in tables["contract_line_tb"]["uniques"]
    )
    assert any(
        ("invoice_no", "line_no") == tuple(u["columns"])
        for u in tables["invoice_line_tb"]["uniques"]
    )
    assert any(
        ("instance_no", "step_no", "approver") == tuple(u["columns"])
        for u in tables["approval_record_tb"]["uniques"]
    )
    assert any(
        ("contract_no", "installment_no", "version_no") == tuple(u["columns"])
        for u in tables["contract_payment_plan_tb"]["uniques"]
    )
    assert "payment_no IS NOT NULL OR receipt_no IS NOT NULL" in \
        " ".join(c["expression"] for c in tables["payment_allocation_tb"]["checks"])


def test_foreign_keys_only_reference_new_tables():
    sql = SQL_PATH.read_text(encoding="utf-8")
    parsed = CHECK.parse_sql(sql)
    fk_count = 0
    for name, table in parsed["tables"].items():
        for fk in table["foreign_keys"]:
            fk_count += 1
            assert fk["ref_table"] in CHECK.NEW_TABLES
            assert fk["ref_table"] not in CHECK.LEGACY_TABLES
    assert fk_count >= len(CHECK.REQUIRED_FOREIGN_KEYS)


def test_views_comment_legacy_table_dependencies():
    raw = SQL_PATH.read_text(encoding="utf-8")
    for legacy in CHECK.LEGACY_VIEW_NOTES:
        assert legacy in raw, f"视图注释缺少旧表口径说明 {legacy}"
    parsed = CHECK.parse_sql(raw)
    refs = parsed["views"]["v_contract_payment_summary"]["references"]
    assert set(CHECK.REQUIRED_VIEWS["v_contract_payment_summary"]).issubset(set(refs))
    assert set(CHECK.REQUIRED_VIEWS["v_contract_balance"]).issubset(
        set(parsed["views"]["v_contract_balance"]["references"]))
    assert set(CHECK.REQUIRED_VIEWS["v_contract_txn_summary"]).issubset(
        set(parsed["views"]["v_contract_txn_summary"]["references"]))


def test_detects_destructive_statements_against_legacy_tables():
    sql = SQL_PATH.read_text(encoding="utf-8")
    mutations = [
        "ALTER TABLE payment_tb ADD COLUMN x INT;",
        "DROP TABLE contract_tb;",
        "TRUNCATE TABLE contract_main_tb;",
        "RENAME TABLE contract_pay_stage_tb TO contract_pay_stage_bak;",
        "DELETE FROM contract_receive_stage_tb WHERE 1=1;",
        "UPDATE payment_tb SET paid_amount = 0;",
        "CREATE TABLE IF NOT EXISTS contract_change_tb (id INT PRIMARY KEY);",
    ]
    for stmt in mutations:
        report = CHECK.validate_sql(sql + "\n" + stmt + "\n")
        assert not report["ok"], f"未拦截: {stmt}"
        assert report["legacy_tables_untouched"] is False, f"未标记旧表风险: {stmt}"
        assert any("旧表" in err or "DML" in err or "破坏性" in err for err in report["errors"])


def test_rejects_check_on_fk_column_with_referential_action():
    """真实 MySQL 8.4 报 ERR 3823：CHECK 不能引用带 ON UPDATE/ON DELETE 动作的外键列。"""
    sql = SQL_PATH.read_text(encoding="utf-8")
    assert "CONSTRAINT chk_allocation_source CHECK (payment_no IS NOT NULL OR receipt_no IS NOT NULL)" in sql
    bad = sql.replace(
        "REFERENCES contract_payment_tb (payment_no),",
        "REFERENCES contract_payment_tb (payment_no) ON DELETE RESTRICT ON UPDATE CASCADE,",
    )
    assert bad != sql
    report = CHECK.validate_sql(bad)
    assert not report["ok"]
    assert any(
        "chk_allocation_source" in err and "payment_no" in err and "MySQL 8.0.16+" in err
        for err in report["errors"]
    ), report["errors"]


def test_check_script_cli_reports_pass_and_fail(tmp_path):
    ok = subprocess.run(
        [sys.executable, str(CHECK_SCRIPT)], cwd=ROOT,
        capture_output=True, text=True, encoding="utf-8",
    )
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert "PASS" in ok.stdout
    assert "旧表保护: PASS" in ok.stdout
    for name in ("party_tb", "contract_txn_tb", "payment_allocation_tb",
                 "v_contract_payment_summary", "v_contract_balance"):
        assert name in ok.stdout

    bad_sql = tmp_path / "bad.sql"
    bad_sql.write_text(
        SQL_PATH.read_text(encoding="utf-8") + "\nALTER TABLE payment_tb ADD COLUMN bad INT;\n",
        encoding="utf-8",
    )
    bad = subprocess.run(
        [sys.executable, str(CHECK_SCRIPT), "--sql", str(bad_sql)], cwd=ROOT,
        capture_output=True, text=True, encoding="utf-8",
    )
    assert bad.returncode == 1
    assert "FAIL" in bad.stdout
    assert "payment_tb" in bad.stdout
