# -*- coding: utf-8 -*-
"""公开数据 ADS 问答小表：manifest/dictionary 结构、DDL、纯函数/幂等、对账逻辑测试。

不启动 Spark、不跑全量构仓、不依赖 MySQL 连接（幂等/对账使用假连接/纯函数）。
实际 manifest/dictionary/sql 资产由 scripts/build_public_warehouse.py + import_public_ads.py 生成。
"""
import copy
import csv
import hashlib
import json
import sys
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import build_public_warehouse as BLD  # noqa: E402
import check_public_ads as CHK  # noqa: E402
import import_public_ads as IMP  # noqa: E402

MANIFEST_PATH = ROOT / "knowledge_assets" / "public_ads" / "ads_manifest.json"
DICTIONARY_PATH = ROOT / "knowledge_assets" / "public_ads" / "ads_dictionary.json"
DDL_PATH = ROOT / "sql" / "public_ads_tables.sql"
EXPECTED_TABLES = [
    "pub_contract_agency_year_tb",
    "pub_contract_naics_year_tb",
    "pub_contract_state_year_tb",
    "pub_fsds_tag_year_tb",
    "pub_assistance_agency_year_tb",
]


def _load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 1. manifest / dictionary 结构
# ---------------------------------------------------------------------------
def test_manifest_and_dictionary_structure():
    assert MANIFEST_PATH.exists(), "先运行构仓 + import_public_ads.py --apply 生成 manifest"
    assert DICTIONARY_PATH.exists(), "先运行 import_public_ads.py --apply 生成 dictionary"
    manifest = _load_json(MANIFEST_PATH)
    dictionary = _load_json(DICTIONARY_PATH)

    assert manifest["schema_version"] == "public-ads-manifest-v1"
    assert manifest["dataset_version"] == BLD.DATASET_VERSION
    assert manifest["rule_version"] == BLD.RULE_VERSION
    assert manifest["decimals"] == 2
    assert manifest["build_scope"] == "v1"
    assert manifest["batch_id"].startswith("pubads-v1-")
    assert manifest["generated_at"]

    assert CHK.check_manifest_structure(manifest) == []
    assert CHK.check_dictionary_structure(manifest, dictionary) == []

    tables = {t["table"]: t for t in manifest["tables"]}
    assert list(tables.keys()) == EXPECTED_TABLES
    assert set(dictionary["tables"].keys()) == set(EXPECTED_TABLES)
    assert manifest["row_counts"] == {name: tables[name]["row_count"] for name in EXPECTED_TABLES}
    for name in EXPECTED_TABLES:
        t = tables[name]
        assert t["row_count"] > 0
        assert t["row_count"] <= BLD.ADS_MAX_ROWS  # v1 问答小表 <= 10,000 行
        assert len(t["sha256"]) == 64
        assert t["decimals"] == 2
        assert t["scope"] in ("full", "sample_8zips", "clean_sample_81163")
        assert t["batch_id"] == manifest["batch_id"]
        assert t["rule_version"] == manifest["rule_version"]
        assert t["dataset_version"] == manifest["dataset_version"]
        fields = dictionary["tables"][name]["fields"]
        assert set(fields.keys()) == set(t["columns"])
        for col, doc in fields.items():
            assert doc.get("cn"), f"{name}.{col} 缺少中文名"
            assert doc.get("description"), f"{name}.{col} 缺少口径说明"
            assert "unit" in doc
        boundary = dictionary["tables"][name]["boundary"]
        assert "公开" in boundary or "USAspending" in boundary or "SEC" in boundary
    # 样本边界必须如实标注
    assert "sample_8zips" in dictionary["tables"]["pub_fsds_tag_year_tb"]["boundary"]
    assert "661,937" in dictionary["tables"]["pub_fsds_tag_year_tb"]["boundary"]
    assert "clean_sample_81163" in dictionary["tables"]["pub_assistance_agency_year_tb"]["boundary"]
    assert "5,504" in dictionary["tables"]["pub_assistance_agency_year_tb"]["boundary"]
    assert "不是合同额" in dictionary["tables"]["pub_assistance_agency_year_tb"]["boundary"]
    # 金额单位：FSDS 由 uom 决定，不能统称 USD
    assert "uom" in dictionary["tables"]["pub_fsds_tag_year_tb"]["amount_unit"]
    assert "USD" in dictionary["tables"]["pub_contract_agency_year_tb"]["amount_unit"]
    # 截断表必须在 selection/boundary 如实说明
    assert tables["pub_contract_naics_year_tb"]["truncated"] is True
    sel = tables["pub_contract_naics_year_tb"]["selection"].replace(",", "")
    assert "10000" in sel and "12451" in sel
    assert tables["pub_fsds_tag_year_tb"]["truncated"] is True
    assert tables["pub_contract_agency_year_tb"]["truncated"] is False

    # 若仓库外 ADS CSV 存在，进一步校验行数/sha256/指标
    for name in EXPECTED_TABLES:
        t = tables[name]
        csv_path = Path(t["csv_path"])
        if not csv_path.exists():
            continue
        assert len(IMP.load_ads_rows(csv_path, t["columns"], t["dtypes"])) == t["row_count"]
        assert IMP.file_sha256(csv_path) == t["sha256"]


def test_manifest_structure_detects_corruption():
    manifest = _load_json(MANIFEST_PATH)
    bad = copy.deepcopy(manifest)
    bad["tables"][0]["decimals"] = 3
    errors = CHK.check_manifest_structure(bad)
    assert any("decimals" in e for e in errors)
    bad2 = copy.deepcopy(manifest)
    bad2["batch_id"] = "other-batch"
    errors2 = CHK.check_manifest_structure(bad2)
    assert any("batch_id" in e for e in errors2)
    bad3 = copy.deepcopy(manifest)
    bad3["tables"][0]["row_count"] = 20000
    errors3 = CHK.check_manifest_structure(bad3)
    assert any("ADS_MAX_ROWS" in e or "row_count" in e for e in errors3)


# ---------------------------------------------------------------------------
# 2. DDL 校验
# ---------------------------------------------------------------------------
def test_ddl_structure_and_safety():
    assert DDL_PATH.exists()
    text = DDL_PATH.read_text(encoding="utf-8")
    names = IMP.validate_ddl(text)
    assert names == EXPECTED_TABLES
    stmts = IMP.load_ddl_statements(DDL_PATH)
    create_stmts = [s for s in stmts if s.upper().startswith("CREATE TABLE")]
    assert len(create_stmts) == 5
    assert all(s.upper().startswith("CREATE TABLE IF NOT EXISTS") for s in create_stmts)
    for forbidden in ("DROP TABLE", "TRUNCATE", "ALTER TABLE", "DELETE FROM", "INSERT INTO", "REPLACE INTO"):
        assert forbidden not in text.upper(), f"DDL 不应含 {forbidden}"
    # 每张表金额列 DECIMAL(18,2)
    assert text.upper().count("DECIMAL(18,2)") >= 8
    for name, spec in IMP.ADS_TABLES.items():
        start = text.find(f"CREATE TABLE IF NOT EXISTS {name}")
        assert start >= 0
        end = text.find(";", start)
        block = text[start:end].upper()
        assert "PRIMARY KEY" in block
        assert "UNIQUE KEY" in block
        for m in spec["money_columns"]:
            assert m.upper() in block
            assert f"{m.upper()} DECIMAL(18,2)" in block
    # 安全：不允许在 DDL 里夹带 DROP/ALTER 等语句
    with pytest.raises(ValueError):
        IMP.validate_ddl(text + "\nDROP TABLE contract_tb;")
    with pytest.raises(ValueError):
        IMP.validate_ddl("CREATE TABLE IF NOT EXISTS evil_tb (id INT);")


# ---------------------------------------------------------------------------
# 3. 导入纯函数 / 幂等
# ---------------------------------------------------------------------------
class _FakeCursor:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, sql, params=None):
        self.conn.calls.append(("execute", sql, params))
        if sql.strip().upper().startswith("DELETE FROM"):
            table = sql.split("`")[1]
            self.conn.state[table] = []
        return 1

    def executemany(self, sql, seq):
        rows = list(seq)
        self.conn.calls.append(("executemany", sql, len(rows)))
        table = sql.split("`")[1]
        self.conn.state.setdefault(table, []).extend(rows)
        return len(rows)


class _FakeConn:
    def __init__(self):
        self.calls = []
        self.state = {}

    def cursor(self):
        return _FakeCursor(self)


def test_ads_csv_parse_metrics_and_idempotent_sync(tmp_path):
    table = "pub_contract_agency_year_tb"
    spec = IMP.ADS_TABLES[table]
    columns = spec["columns"]
    dtypes = {
        "awarding_agency_code": "string", "awarding_agency_name": "string",
        "fiscal_year": "int", "transaction_count": "bigint", "award_count": "bigint",
        "recipient_count": "bigint", "obligation_sum": "decimal(18,2)",
        "obligation_avg": "decimal(18,2)", "obligation_max": "decimal(18,2)",
    }
    csv_path = tmp_path / "sample.csv"
    rows_in = [
        ["011", "Acme, Inc.", "2024", "10", "4", "3", "1234.50", "123.45", "500.00"],
        ["011", "Acme, Inc.", "2025", "2", "2", "2", "-20.25", "-10.13", "0.00"],
    ]
    with open(csv_path, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(columns)
        w.writerows(rows_in)
    rows = IMP.load_ads_rows(csv_path, columns, dtypes)
    assert len(rows) == 2
    assert isinstance(rows[0]["obligation_sum"], Decimal)
    assert rows[0]["obligation_sum"] == Decimal("1234.50")
    assert rows[0]["awarding_agency_name"] == "Acme, Inc."
    assert rows[1]["transaction_count"] == 2 and isinstance(rows[1]["transaction_count"], int)
    metrics = IMP.compute_ads_metrics(rows, spec)
    assert metrics["row_count"] == 2
    assert metrics["obligation_sum"] == Decimal("1214.25")
    assert metrics["obligation_avg"] == Decimal("113.32")
    assert metrics["transaction_count"] == 12
    assert IMP.compute_ads_metrics(rows, spec) == metrics  # 纯函数、可重复

    # 分块与 SQL 构造
    assert [len(c) for c in IMP.chunk_rows(list(range(5)), 2)] == [2, 2, 1]
    sql = IMP.build_insert_sql(table, columns)
    assert sql.startswith(f"INSERT INTO `{table}`")
    assert sql.count("%s") == len(columns)
    with pytest.raises(ValueError):
        IMP.build_insert_sql("contract_tb", ["id"])  # 禁止碰老表

    # 幂等：同一批数据重复同步，表状态保持一致（先 DELETE 再 INSERT，不累加）
    conn = _FakeConn()
    n1 = IMP.sync_table_rows(conn, table, columns, rows, dtypes, chunk_size=1)
    state1 = copy.deepcopy(conn.state[table])
    n2 = IMP.sync_table_rows(conn, table, columns, rows, dtypes, chunk_size=2)
    state2 = conn.state[table]
    assert n1 == n2 == 2
    assert len(state2) == 2  # 不是 4
    assert state1 == state2
    deletes = [c for c in conn.calls if c[0] == "execute" and "DELETE FROM" in c[1]]
    assert len(deletes) == 2
    executemany_calls = [c for c in conn.calls if c[0] == "executemany"]
    assert len(executemany_calls) == 1 + 2  # 第一次 chunk_size=1 -> 2 次；第二次 chunk_size=2 -> 1 次
    # 类型：金额为 Decimal、计数为 int
    assert isinstance(state2[0][columns.index("obligation_sum")], Decimal)
    assert isinstance(state2[0][columns.index("transaction_count")], int)
    with pytest.raises(ValueError):
        IMP.sync_table_rows(conn, "contract_tb", ["id"], [{"id": 1}], {"id": "bigint"})


# ---------------------------------------------------------------------------
# 4. 对账逻辑
# ---------------------------------------------------------------------------
def _stringify_metrics(metrics):
    return {k: (str(v) if isinstance(v, Decimal) else v) for k, v in metrics.items()}


def test_reconcile_dws_ads_and_mysql():
    # 4.1 非截断表：DWS 与 ADS 差异 0 -> ok
    name = "pub_contract_agency_year_tb"
    spec = IMP.ADS_TABLES[name]
    metrics = {
        "row_count": 3,
        "transaction_count": 10, "award_count": 4, "recipient_count": 5,
        "obligation_sum": Decimal("100.00"), "obligation_avg": Decimal("10.00"),
        "obligation_max": Decimal("50.00"),
    }
    entry = {
        "truncated": False,
        "selection": "全部 DWS 行（无截断）",
        "reconciliation": {
            "dws_metrics": _stringify_metrics(metrics),
            "ads_metrics": _stringify_metrics(metrics),
            "ok": True,
        },
    }
    res = IMP.reconcile_dws_vs_ads(name, entry, metrics, spec)
    assert res["ok"] is True
    assert res["row_count_diff"] == 0
    assert res["amount_sum_diff"] == "0.00"
    assert res["count_sum_diff"] == 0
    assert res["csv_matches_catalog"] is True

    # 4.2 非截断表出现金额/行数差异 -> ok false 且如实记录
    bad_metrics = dict(metrics)
    bad_metrics["obligation_sum"] = Decimal("99.00")
    bad_metrics["row_count"] = 2
    res_bad = IMP.reconcile_dws_vs_ads(name, entry, bad_metrics, spec)
    assert res_bad["ok"] is False
    assert res_bad["row_count_diff"] == -1
    assert res_bad["amount_sum_diff"] == "-1.00"
    assert res_bad["csv_matches_catalog"] is False

    # 4.3 截断表：如实记录行数差异，ADS 指标与 catalog 一致则 ok
    fsds_name = "pub_fsds_tag_year_tb"
    fsds_spec = IMP.ADS_TABLES[fsds_name]
    dws = {
        "row_count": 12000, "company_count": 100, "fact_count": 5000,
        "value_sum": Decimal("1000000.00"), "value_avg": Decimal("200.00"),
    }
    ads = {
        "row_count": 10000, "company_count": 80, "fact_count": 4000,
        "value_sum": Decimal("900000.00"), "value_avg": Decimal("225.00"),
    }
    fsds_entry = {
        "truncated": True,
        "selection": "v1 问答小表截断：保留前 10000 行",
        "reconciliation": {
            "dws_metrics": _stringify_metrics(dws),
            "ads_metrics": _stringify_metrics(ads),
            "truncated": True,
            "ok": True,
        },
    }
    res_trunc = IMP.reconcile_dws_vs_ads(fsds_name, fsds_entry, ads, fsds_spec)
    assert res_trunc["ok"] is True
    assert res_trunc["truncated"] is True
    assert res_trunc["row_count_diff"] == -2000
    assert res_trunc["amount_sum_diff"] == "-100000.00"

    # 4.4 MySQL 与 ADS 对账：一致 -> ok；不一致 -> 报差异
    mysql_ok = IMP.reconcile_mysql_vs_ads(
        name,
        metrics,
        {"row_count": 3, "amount_sum": Decimal("100.00"), "count_sum": 10},
    )
    assert mysql_ok["ok"] is True and mysql_ok["row_count_diff"] == 0 and mysql_ok["amount_sum_diff"] == "0.00"
    mysql_bad = IMP.reconcile_mysql_vs_ads(
        name,
        metrics,
        {"row_count": 2, "amount_sum": Decimal("80.00"), "count_sum": 9},
    )
    assert mysql_bad["ok"] is False
    assert mysql_bad["row_count_diff"] == -1
    assert mysql_bad["amount_sum_diff"] == "-20.00"
    assert mysql_bad["count_sum_diff"] == -1


# ---------------------------------------------------------------------------
# 5. 校验脚本（离线）与 manifest 漂移
# ---------------------------------------------------------------------------
def test_check_script_offline_assets_and_ddl():
    ddl_errors, ddl_info = CHK.check_ddl_file(DDL_PATH)
    assert ddl_errors == []
    assert ddl_info["checked"] is True
    assert ddl_info["tables"] == EXPECTED_TABLES

    manifest = _load_json(MANIFEST_PATH)
    dictionary = _load_json(DICTIONARY_PATH)
    assert CHK.check_manifest_structure(manifest) == []
    assert CHK.check_dictionary_structure(manifest, dictionary) == []

    # 若 ADS CSV 在仓库外存在，跑完整离线检查（含 CSV 行数/sha256/DDL/catalog/history）
    if all(Path(t["csv_path"]).exists() for t in manifest["tables"]):
        res = CHK.run_offline_checks(MANIFEST_PATH, DICTIONARY_PATH, DDL_PATH)
        assert res["ok"] is True, res.get("errors")
    # 破坏 dictionary 字段覆盖应被检出
    bad_dict = copy.deepcopy(dictionary)
    bad_dict["tables"]["pub_contract_agency_year_tb"]["fields"].pop("obligation_sum")
    errors = CHK.check_dictionary_structure(manifest, bad_dict)
    assert any("fields" in e for e in errors)


def test_batch_id_and_scope_contract():
    # batch_id 含 scope 前缀、合法长度；默认 v1 的 ADS 行数上限为 10000
    assert BLD.ADS_MAX_ROWS == 10000
    manifest = _load_json(MANIFEST_PATH)
    assert manifest["batch_id"].startswith("pubads-v1-")
    assert len(manifest["batch_id"].split("-")[-1]) == 12
    # 非截断表按 DWS 全量导出，截断表如实标注
    by_name = {t["table"]: t for t in manifest["tables"]}
    for name in ("pub_contract_agency_year_tb", "pub_contract_state_year_tb", "pub_assistance_agency_year_tb"):
        assert by_name[name]["truncated"] is False
        assert by_name[name]["row_count"] == by_name[name]["dws_row_count"]
    for name in ("pub_contract_naics_year_tb", "pub_fsds_tag_year_tb"):
        assert by_name[name]["truncated"] is True
        assert by_name[name]["row_count"] == 10000
        assert by_name[name]["dws_row_count"] > 10000
