# -*- coding: utf-8 -*-
"""公开财务/合同数据清洗与规则预标注测试：USAspending 压缩 CSV、SEC companyfacts/submissions、非人工金标约束。"""
import csv
import gzip
import io
import json
import sys
import zipfile
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import clean_label_finance_data as cld  # noqa: E402


USA_FIELDS = [
    "contract_transaction_unique_key", "contract_award_unique_key", "award_id_piid",
    "modification_number", "transaction_number", "recipient_uei", "recipient_name",
    "recipient_country_code", "primary_place_of_performance_country_code",
    "naics_code", "product_or_service_code", "award_or_idv_flag", "award_type", "idv_type",
    "type_of_contract_pricing", "extent_competed", "action_date", "action_date_fiscal_year",
    "period_of_performance_start_date", "period_of_performance_current_end_date",
    "period_of_performance_potential_end_date", "federal_action_obligation",
    "total_dollars_obligated", "total_outlayed_amount_for_overall_award",
    "base_and_exercised_options_value", "current_total_value_of_award",
    "base_and_all_options_value", "potential_total_value_of_award",
    "awarding_agency_name", "awarding_sub_agency_code", "awarding_sub_agency_name",
    "awarding_office_code", "action_type", "correction_delete_ind", "currency_code",
]


def _usa_row(**kw):
    row = {f: "" for f in USA_FIELDS}
    row.update({
        "contract_transaction_unique_key": "TX_1",
        "contract_award_unique_key": "CONT_AWD_1",
        "award_id_piid": "W912-26-C-0001",
        "modification_number": "0",
        "transaction_number": "0",
        "recipient_uei": "ABC123XYZ789",
        "recipient_name": "EXAMPLE CONTRACTOR LLC",
        "recipient_country_code": "USA",
        "primary_place_of_performance_country_code": "USA",
        "naics_code": "541512",
        "product_or_service_code": "DA01",
        "award_or_idv_flag": "AWARD",
        "award_type": "DEFINITIVE CONTRACT",
        "idv_type": "",
        "type_of_contract_pricing": "FIRM FIXED PRICE",
        "extent_competed": "FULL AND OPEN COMPETITION",
        "action_date": "2026-01-15",
        "action_date_fiscal_year": "2026",
        "period_of_performance_start_date": "2026-01-01",
        "period_of_performance_current_end_date": "2026-12-31",
        "period_of_performance_potential_end_date": "2027-12-31",
        "federal_action_obligation": "250000.00",
        "total_dollars_obligated": "1500000.50",
        "total_outlayed_amount_for_overall_award": "100000.00",
        "base_and_exercised_options_value": "1500000.50",
        "current_total_value_of_award": "1500000.50",
        "base_and_all_options_value": "3000000.00",
        "potential_total_value_of_award": "3500000.00",
        "awarding_agency_name": "Department of Defense",
        "awarding_sub_agency_code": "1700",
        "awarding_sub_agency_name": "Department of the Navy",
        "awarding_office_code": "N00001",
        "action_type": "NEW AWARD",
        "correction_delete_ind": "",
        "currency_code": "USD",
    })
    row.update(kw)
    return row


def _write_usa_zip(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=USA_FIELDS, lineterminator="\n")
    writer.writeheader()
    for r in rows:
        writer.writerow(r)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("FY(All)_All_Contracts_Delta_test.csv", buf.getvalue())


def _read_jsonl_gz(path: Path) -> list[dict]:
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def _build_usa_sample(tmp_path: Path) -> Path:
    duplicate = _usa_row()
    rows = [
        _usa_row(),  # 1 正常
        _usa_row(contract_transaction_unique_key="TX_2", contract_award_unique_key="CONT_AWD_2",
                 award_id_piid="P2", federal_action_obligation="N/A"),  # 2 数值无效
        _usa_row(contract_transaction_unique_key="TX_3", contract_award_unique_key="CONT_AWD_3",
                 award_id_piid="P3", action_date="2026-13-40"),  # 3 日期异常
        duplicate,  # 4 与第 1 行重复
        _usa_row(contract_transaction_unique_key="TX_4", contract_award_unique_key="CONT_AWD_4",
                 award_id_piid="P4", federal_action_obligation="-5000.00"),  # 5 负义务正常
        _usa_row(contract_transaction_unique_key="TX_5", contract_award_unique_key="CONT_AWD_5",
                 award_id_piid="P5", federal_action_obligation=""),  # 6 必填金额缺失
        _usa_row(contract_transaction_unique_key="TX_6", contract_award_unique_key="CONT_AWD_6",
                 award_id_piid="P6", period_of_performance_start_date="2026-12-01",
                 period_of_performance_current_end_date="2026-06-01"),  # 7 日期倒挂
        _usa_row(contract_transaction_unique_key="TX_7", contract_award_unique_key="CONT_AWD_7",
                 award_id_piid="P7", currency_code="EUR"),  # 8 非 USD 币种
        _usa_row(contract_transaction_unique_key="TX_8", contract_award_unique_key="CONT_AWD_8",
                 award_id_piid="P8", award_type="", idv_type="", type_of_contract_pricing="",
                 extent_competed="", federal_action_obligation="50"),  # 9 缺标签但数值合法
        _usa_row(contract_transaction_unique_key="TX_9", contract_award_unique_key="CONT_AWD_9",
                 award_id_piid="P9", correction_delete_ind="C"),  # 10 修正/删除记录
    ]
    zp = tmp_path / "raw" / "usaspending" / "usaspending_contracts_delta_test.zip"
    _write_usa_zip(zp, rows)
    return zp


def test_parse_amount_and_iso_date_edge_cases():
    assert cld.parse_amount("$1,234.50") == Decimal("1234.50")
    assert cld.parse_amount("") is None
    assert cld.parse_amount("12abc") is None
    assert cld.parse_amount("NaN") is None
    assert cld.parse_iso_date("2026-01-15", "20261231") == "20260115"
    assert cld.parse_iso_date("20260115", "20261231") == "20260115"
    assert cld.parse_iso_date("2026-13-40", "20261231") is None
    assert cld.parse_iso_date("1989-12-31", "20261231") is None
    assert cld.parse_iso_date("2027-01-01", "20261231") is None


def test_clean_usaspending_compressed_csv_and_rule_labels(tmp_path):
    _build_usa_sample(tmp_path)
    out = tmp_path / "out"
    payload = cld.clean_usaspending(tmp_path, out, 0, 0, "20261231", 100)

    assert payload["dataset_type"] == "usaspending_contracts"
    assert payload["zips_scanned"] == 1
    assert payload["csv_files"] == 1
    assert payload["counts"] == {"raw_rows": 10, "clean_rows": 3, "quarantine_rows": 7}
    assert payload["quality_flags"] == {
        "invalid_value": 1, "invalid_date": 1, "duplicate": 1,
        "missing_amount": 1, "invalid_date_order": 1, "unknown_currency": 1,
        "correction_or_delete": 1,
    }

    clean = _read_jsonl_gz(out / "cleaned_contracts.jsonl.gz")
    quar = _read_jsonl_gz(out / "quarantine_contracts.jsonl.gz")
    assert len(clean) == 3 and len(quar) == 7

    clean_by = {r["contract_transaction_unique_key"]: r for r in clean}
    quar_by = {r["contract_transaction_unique_key"]: r for r in quar}
    assert set(clean_by) == {"TX_1", "TX_4", "TX_8"}
    assert set(quar_by) == {"TX_1", "TX_2", "TX_3", "TX_5", "TX_6", "TX_7", "TX_9"}

    assert clean_by["TX_1"]["quality_flags"] == []
    assert clean_by["TX_1"]["record_type"] == "contract_transaction"
    assert clean_by["TX_1"]["federal_action_obligation"] == "250000.00"
    assert clean_by["TX_1"]["total_dollars_obligated"] == "1500000.50"
    assert clean_by["TX_1"]["obligation_bucket"] == "small"
    assert clean_by["TX_1"]["obligation_direction"] == "positive"
    assert clean_by["TX_1"]["currency"] == "USD"
    assert clean_by["TX_1"]["amount_unit"] == "USD"
    assert clean_by["TX_1"]["fiscal_year"] == "2026"
    assert clean_by["TX_1"]["contract_type"] == "DEFINITIVE CONTRACT"
    assert clean_by["TX_1"]["is_foreign_recipient"] is False
    assert "duplicate" in quar_by["TX_1"]["quality_flags"]

    assert "invalid_value" in quar_by["TX_2"]["quality_flags"]
    assert "invalid_date" in quar_by["TX_3"]["quality_flags"]
    assert clean_by["TX_4"]["obligation_bucket"] == "deobligation"
    assert clean_by["TX_4"]["obligation_direction"] == "negative"
    assert "missing_amount" in quar_by["TX_5"]["quality_flags"]
    assert "invalid_date_order" in quar_by["TX_6"]["quality_flags"]
    assert "unknown_currency" in quar_by["TX_7"]["quality_flags"]
    assert clean_by["TX_8"]["quality_flags"] == []
    assert clean_by["TX_8"]["contract_type"] == "unknown"
    assert clean_by["TX_8"]["pricing_type"] == "unknown"
    assert "correction_or_delete" in quar_by["TX_9"]["quality_flags"]

    # 所有记录必须是规则预标注，不能冒充人工金标
    for rec in clean + quar:
        assert rec["label_status"] == "rule_preselected"
        assert rec["human_reviewed"] is False
        assert rec["label_taxonomy_version"] == "v1"

    review = [json.loads(line) for line in (out / "human_review_queue.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    reasons = {r["contract_transaction_unique_key"]: r["review_reason"] for r in review}
    assert "unknown_contract_type" in reasons["TX_8"]
    assert "unknown_pricing_type" in reasons["TX_8"]
    assert "invalid_value" in reasons["TX_2"]
    assert payload["human_review_exported"] == len(review) == 8

    summary = json.loads((out / "label_summary.json").read_text(encoding="utf-8"))
    assert summary["counts"]["raw_rows"] == 10
    assert "rule_preselected" in summary["label_schema"]["label_status"]
    report = (out / "cleaning_report.md").read_text(encoding="utf-8")
    assert "USAspending" in report and "rule_preselected" in report and "不是人工金标" in report


def test_clean_usaspending_name_filter(tmp_path):
    _build_usa_sample(tmp_path)
    payload = cld.clean_usaspending(tmp_path, tmp_path / "out", 0, 10, "20261231", 10, "contracts")
    assert payload["counts"]["raw_rows"] == 10
    skipped = cld.clean_usaspending(tmp_path, tmp_path / "out2", 0, 10, "20261231", 10, "assistance")
    assert "skipped" in skipped


def test_clean_usaspending_respects_max_rows_and_ignores_part(tmp_path):
    _build_usa_sample(tmp_path)
    part = tmp_path / "raw" / "usaspending" / "usaspending_contracts_delta_test.zip.part"
    part.write_bytes(b"not a zip")
    out = tmp_path / "out"
    payload = cld.clean_usaspending(tmp_path, out, 0, 2, "20261231", 10)
    assert payload["counts"]["raw_rows"] == 2


USB_FIELDS = [
    "correction_delete_ind", "assistance_transaction_unique_key", "assistance_award_unique_key",
    "award_id_fain", "modification_number", "recipient_uei", "recipient_name",
    "recipient_country_code", "primary_place_of_performance_country_code", "action_date",
    "action_date_fiscal_year", "period_of_performance_start_date",
    "period_of_performance_current_end_date", "federal_action_obligation",
    "total_obligated_amount", "total_outlayed_amount_for_overall_award",
    "non_federal_funding_amount", "awarding_agency_name", "awarding_sub_agency_code",
    "awarding_sub_agency_name", "awarding_office_code", "assistance_type_code",
    "assistance_type_description", "cfda_number", "award_amount_basis_name",
    "award_recipient_basis_name", "business_types_description", "action_type_description",
]


def _assist_row(**kw):
    row = {f: "" for f in USB_FIELDS}
    row.update({
        "correction_delete_ind": "",
        "assistance_transaction_unique_key": "ASST_TX_1",
        "assistance_award_unique_key": "ASST_AWD_1",
        "award_id_fain": "M26-MC420205",
        "modification_number": "0",
        "recipient_uei": "ASSTUEI123456",
        "recipient_name": "EXAMPLE GRANTEE",
        "recipient_country_code": "USA",
        "primary_place_of_performance_country_code": "USA",
        "action_date": "2026-10-23",
        "action_date_fiscal_year": "2027",
        "period_of_performance_start_date": "2026-10-23",
        "period_of_performance_current_end_date": "2035-09-30",
        "federal_action_obligation": "588128.49",
        "total_obligated_amount": "588128.49",
        "total_outlayed_amount_for_overall_award": "",
        "non_federal_funding_amount": "",
        "awarding_agency_name": "Department of Housing and Urban Development",
        "awarding_sub_agency_code": "8620",
        "awarding_sub_agency_name": "Assistant Secretary for Community Planning and Development",
        "awarding_office_code": "861783",
        "assistance_type_code": "02",
        "assistance_type_description": "FORMULA GRANTS",
        "cfda_number": "14.239",
        "award_amount_basis_name": "ACTUAL",
        "award_recipient_basis_name": "RECIPIENT",
        "business_types_description": "COUNTY GOVERNMENT",
        "action_type_description": "NEW ASSISTANCE",
    })
    row.update(kw)
    return row


def test_clean_usaspending_assistance_compressed_csv(tmp_path):
    rows = [
        _assist_row(),
        _assist_row(assistance_transaction_unique_key="ASST_TX_2", assistance_award_unique_key="ASST_AWD_2",
                    award_id_fain="F2", federal_action_obligation="bad"),
        _assist_row(assistance_transaction_unique_key="ASST_TX_3", assistance_award_unique_key="ASST_AWD_3",
                    award_id_fain="F3", federal_action_obligation=""),
        _assist_row(assistance_transaction_unique_key="ASST_TX_4", assistance_award_unique_key="ASST_AWD_4",
                    award_id_fain="F4", action_date="2026-02-30"),
        _assist_row(),
        _assist_row(assistance_transaction_unique_key="ASST_TX_5", assistance_award_unique_key="ASST_AWD_5",
                    award_id_fain="F5", correction_delete_ind="C"),
        _assist_row(assistance_transaction_unique_key="ASST_TX_6", assistance_award_unique_key="ASST_AWD_6",
                    award_id_fain="F6", assistance_type_code="", assistance_type_description="",
                    award_amount_basis_name="", federal_action_obligation="100"),
    ]
    zp = tmp_path / "raw" / "usaspending" / "usaspending_assistance_delta_test.zip"
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=USB_FIELDS, lineterminator="\n")
    writer.writeheader()
    for r in rows:
        writer.writerow(r)
    zp.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("FY(All)_All_Assistance_Delta_test_1.csv", buf.getvalue())

    out = tmp_path / "out"
    payload = cld.clean_usaspending(tmp_path, out, 0, 0, "20261231", 100)
    assert payload["dataset_type"] == "usaspending_assistance"
    assert payload["counts"] == {"raw_rows": 7, "clean_rows": 2, "quarantine_rows": 5}
    assert payload["quality_flags"] == {
        "invalid_value": 1, "missing_amount": 1, "invalid_date": 1,
        "duplicate": 1, "correction_or_delete": 1,
    }
    clean = _read_jsonl_gz(out / "cleaned_contracts.jsonl.gz")
    quar = _read_jsonl_gz(out / "quarantine_contracts.jsonl.gz")
    clean_by = {r["assistance_transaction_unique_key"]: r for r in clean}
    quar_by = {r["assistance_transaction_unique_key"]: r for r in quar}
    assert set(clean_by) == {"ASST_TX_1", "ASST_TX_6"}
    assert set(quar_by) == {"ASST_TX_1", "ASST_TX_2", "ASST_TX_3", "ASST_TX_4", "ASST_TX_5"}
    rec = clean_by["ASST_TX_1"]
    assert rec["dataset_type"] == "usaspending_assistance"
    assert rec["record_type"] == "assistance_transaction"
    assert rec["total_obligated_amount"] == "588128.49"
    assert rec["federal_action_obligation"] == "588128.49"
    assert rec["fiscal_year"] == "2027"
    assert rec["assistance_type"] == "FORMULA GRANTS"
    assert rec["obligation_bucket"] == "small"
    assert rec["label_status"] == "rule_preselected" and rec["human_reviewed"] is False
    assert clean_by["ASST_TX_6"]["assistance_type"] == "unknown"
    assert clean_by["ASST_TX_6"]["award_amount_basis"] == "unknown"
    review = [json.loads(line) for line in (out / "human_review_queue.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    reasons = {r["assistance_transaction_unique_key"]: r["review_reason"] for r in review}
    assert "unknown_assistance_type" in reasons["ASST_TX_6"]
    assert "unknown_amount_basis" in reasons["ASST_TX_6"]
    assert len(review) == 6
    assert "assistance_transaction" in payload["label_schema"]["record_type"].values()


def test_clean_usaspending_skips_when_no_zip(tmp_path):
    payload = cld.clean_usaspending(tmp_path, tmp_path / "out", 0, 0, "20261231", 10)
    assert "skipped" in payload


def test_companyfacts_and_submissions_cleaning_are_supported(tmp_path):
    sec = tmp_path / "raw" / "sec"
    sec.mkdir(parents=True)
    cf_obj = {
        "cik": "0000000001", "entityName": "Example Corp",
        "facts": {"us-gaap": {"Assets": {"units": {"USD": [
            {"val": 1000, "end": "2025-12-31", "start": "", "form": "10-K",
             "fy": 2025, "fp": "FY", "accn": "0001-25-000001"},
            {"val": "bad", "end": "2025-12-31", "start": "", "form": "10-K",
             "fy": 2025, "fp": "FY", "accn": "0001-25-000002"},
        ]}}}},
    }
    with zipfile.ZipFile(sec / "companyfacts.zip", "w") as zf:
        zf.writestr("CIK0000000001.json", json.dumps(cf_obj))
    sub_obj = {
        "cik": "0000000001", "entityName": "Example Corp", "tickers": ["EX"], "sic": "1234",
        "filings": {"recent": {
            "accessionNumber": ["0001-25-000001", "0001-25-000002"],
            "form": ["10-K", "10-Q"],
            "filingDate": ["2025-11-01", "2025-13-99"],
            "reportDate": ["2025-09-30", ""],
            "fy": ["2025", "2025"], "fp": ["FY", "Q3"],
        }},
    }
    with zipfile.ZipFile(sec / "submissions.zip", "w") as zf:
        zf.writestr("CIK0000000001.json", json.dumps(sub_obj))
    out = tmp_path / "out"

    cf_payload = cld.clean_companyfacts(tmp_path, out / "companyfacts", 0, 0, "20261231", 10)
    assert cf_payload["counts"]["raw_rows"] == 2
    assert cf_payload["counts"]["clean_rows"] == 1
    assert cf_payload["counts"]["quarantine_rows"] == 1
    assert cf_payload["quality_flags"] == {"invalid_value": 1}
    cf_clean = _read_jsonl_gz(out / "companyfacts" / "cleaned_facts.jsonl.gz")
    assert cf_clean[0]["dataset_type"] == "sec_companyfacts"
    assert cf_clean[0]["label_status"] == "rule_preselected" and cf_clean[0]["human_reviewed"] is False

    # max_rows 必须严格截断（跨 taxonomy/unit 也不超限）
    cf_limited = cld.clean_companyfacts(tmp_path, out / "companyfacts_limited", 0, 1, "20261231", 10)
    assert cf_limited["counts"]["raw_rows"] == 1

    sub_payload = cld.clean_submissions(tmp_path, out / "submissions", 0, 0, "20261231", 10)
    assert sub_payload["counts"]["raw_rows"] == 2
    assert sub_payload["counts"]["clean_rows"] == 1
    assert sub_payload["counts"]["quarantine_rows"] == 1
    assert sub_payload["form_counts"] == {"10-K": 1, "10-Q": 1}
    sub_clean = _read_jsonl_gz(out / "submissions" / "cleaned_filings.jsonl.gz")
    assert sub_clean[0]["form_group"] == "annual"
    assert sub_clean[0]["label_status"] == "rule_preselected" and sub_clean[0]["human_reviewed"] is False
    assert (out / "submissions" / "human_review_queue.jsonl").exists()
    assert (out / "submissions" / "label_summary.json").exists()
    assert (out / "submissions" / "cleaning_report.md").exists()
