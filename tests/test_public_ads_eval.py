# -*- coding: utf-8 -*-
"""公开 ADS 评测集 v1 + 评测版本绑定 + 变化影响/扩题草案 测试。"""
import copy
import hashlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import build_public_ads_eval as bpae  # noqa: E402
import check_eval_versions as cev  # noqa: E402
import plan_eval_expansion as pee  # noqa: E402

EVAL_PATH = ROOT / "knowledge_assets" / "public_ads" / "public_ads_eval_v1.jsonl"
META_PATH = ROOT / "knowledge_assets" / "public_ads" / "public_ads_eval_v1.meta.json"
MANIFEST_PATH = ROOT / "knowledge_assets" / "public_ads" / "ads_manifest.json"
DICT_PATH = ROOT / "knowledge_assets" / "public_ads" / "ads_dictionary.json"
PUBLIC_EVAL_PATH = ROOT / "knowledge_assets" / "public_eval" / "public_finance_eval_v1.jsonl"
PUBLIC_META_PATH = ROOT / "knowledge_assets" / "public_eval" / "public_finance_eval_v1.meta.json"
SQL_SLICE_PATH = ROOT / "knowledge_assets" / "sql_slice" / "demo_slice_v1.json"
REF_BINDING_PATH = ROOT / "knowledge_assets" / "sql_slice" / "eval_ref_binding.json"
ADS_TABLES = [
    "pub_contract_agency_year_tb",
    "pub_contract_naics_year_tb",
    "pub_contract_state_year_tb",
    "pub_fsds_tag_year_tb",
    "pub_assistance_agency_year_tb",
]


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _load_jsonl(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ---------------------------------------------------------------------------
# 1. 结构 / 字段 / 唯一 ID / sha256 / 覆盖
# ---------------------------------------------------------------------------
def test_eval_set_structure_fields_unique_ids_sha256_and_coverage():
    assert EVAL_PATH.exists() and META_PATH.exists()
    meta = _load_json(META_PATH)
    manifest = _load_json(MANIFEST_PATH)
    dictionary = _load_json(DICT_PATH)
    items = _load_jsonl(EVAL_PATH)
    tables = {t["table"]: t for t in manifest["tables"]}

    # 6~8 题，sha256/字节/行数与 meta 一致
    assert 6 <= len(items) <= 8
    assert len(items) == 8 == meta["count"]
    actual_sha = _sha(EVAL_PATH)
    assert meta["sha256"] == actual_sha
    assert meta["eval_jsonl"]["sha256"] == actual_sha
    assert meta["eval_jsonl"]["bytes"] == EVAL_PATH.stat().st_size == meta["bytes"]
    assert meta["eval_jsonl"]["lines"] == len(items) == meta["lines"]
    assert meta["eval_version"] == "public_ads_eval_v1"
    assert meta["dataset_version"] == manifest["dataset_version"] == "public_ads_v1"
    assert meta["batch_id"] == manifest["batch_id"]
    assert meta["rule_version"] == manifest["rule_version"]
    assert meta["generated_at"]
    for key in ("count", "sha256", "dataset_version", "batch_id", "generated_at", "scope_boundary"):
        assert key in meta

    # 唯一 ID + 必填字段
    ids = [it["id"] for it in items]
    assert len(ids) == len(set(ids)) == 8
    for item in items:
        for field in bpae.REQUIRED_ITEM_FIELDS:
            assert field in item, f"{item.get('id')} 缺少 {field}"
        for field in ("id", "question", "query_type", "source_dataset", "ads_table", "scope",
                      "batch_id", "dataset_version", "rule_version", "sql", "truth",
                      "truth_type", "notes"):
            assert field in item
        assert item["suite"] == "public_ads_v1"
        assert item["eval_version"] == "public_ads_eval_v1"
        assert item["query_type"] in bpae.QUERY_TYPES
        assert item["truth_type"] in bpae.TRUTH_TYPES
        assert isinstance(item["truth"], (str, list))
        assert not isinstance(item["truth"], float)
        assert str(item["question"]).strip() and str(item["notes"]).strip()
        assert "{" not in item["question"] and "}" not in item["question"]
        # SQL 仅 SELECT 且只查公开 ADS 表
        assert bpae.validate_sql_safety(item["sql"]) == []
        assert item["ads_table"] in item["sql"]

    # 5 张 ADS 表全覆盖，版本/scope/source_dataset 与 manifest/dictionary 一致
    covered = {it["ads_table"] for it in items}
    assert covered == set(ADS_TABLES)
    assert meta["counts_by_ads_table"] == {
        t: sum(1 for it in items if it["ads_table"] == t) for t in ADS_TABLES
    }
    for item in items:
        mt = tables[item["ads_table"]]
        assert item["scope"] == mt["scope"]
        assert item["batch_id"] == mt["batch_id"]
        assert item["dataset_version"] == mt["dataset_version"]
        assert item["rule_version"] == mt["rule_version"]
        assert item["source_dataset"] == dictionary["tables"][item["ads_table"]]["source_dataset"]
    # 截断/抽样边界如实写入 meta 与 notes
    assert meta["scope_boundary"]["pub_contract_naics_year_tb"]["truncated"] is True
    assert meta["scope_boundary"]["pub_fsds_tag_year_tb"]["truncated"] is True
    assert meta["scope_boundary"]["pub_contract_agency_year_tb"]["truncated"] is False
    assert meta["scope_boundary"]["pub_contract_agency_year_tb"]["scope"] == "full"
    assert meta["scope_boundary"]["pub_fsds_tag_year_tb"]["scope"] == "sample_8zips"
    assert meta["scope_boundary"]["pub_assistance_agency_year_tb"]["scope"] == "clean_sample_81163"
    by_id = {it["id"]: it for it in items}
    assert "截断" in by_id["pub-ads-naics-001"]["notes"]
    assert "8-ZIP" in by_id["pub-ads-fsds-001"]["notes"]
    assert "不是合同额" in by_id["pub-ads-assist-001"]["notes"]

    # 离线校验（不连 MySQL 的结构部分）：用静态字段先确认校验函数可发现篡改
    report = bpae.verify_eval(EVAL_PATH, META_PATH, MANIFEST_PATH, DICT_PATH, conn=None)
    assert report["count"] == 8
    # 允许因测试机无 MySQL 导致 truth 未复算，但结构/版本/sha 不应报错
    structural = [e for e in report["errors"] if "MySQL" in e or "truth" in e]
    assert len(structural) == len(report["errors"])


# ---------------------------------------------------------------------------
# 2. 每题 truth 用 MySQL 真实 SQL 复算一致 + 篡改可检出
# ---------------------------------------------------------------------------
def test_truth_recomputed_by_mysql_and_tamper_detected(tmp_path):
    try:
        conn = bpae.connect_db()
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"本机无可用 MySQL，跳过真值复算: {type(exc).__name__}: {exc}")

    try:
        items = _load_jsonl(EVAL_PATH)
        report = bpae.verify_eval(EVAL_PATH, META_PATH, MANIFEST_PATH, DICT_PATH, conn=conn)
        assert report["ok"] is True, report["errors"]
        assert report["truth_verified"] == report["count"] == 8
        assert report["tables_covered"] == sorted(ADS_TABLES)

        # 逐题独立执行 SQL 复算（decimal 保留两位；list 保序）
        for item in items:
            rows = bpae.execute_sql(conn, item["sql"])
            truth_db = bpae.compute_truth_from_rows(rows, item["truth_type"])
            assert bpae.truth_equal(truth_db, item["truth"]), (
                f"{item['id']} truth={item['truth']!r} db={truth_db!r}"
            )
            if item["truth_type"] == "decimal_str":
                assert str(item["truth"]).count(".") == 1
                assert len(str(item["truth"]).split(".")[1]) == 2
            if item["truth_type"] == "list":
                assert isinstance(item["truth"], list) and item["truth"]
        # 重建（只计算不写盘）与已保存 truth 一致
        rebuilt = bpae.build_items(conn)
        assert [(x["id"], x["truth"]) for x in rebuilt] == [(x["id"], x["truth"]) for x in items]

        # 篡改 truth（同步更新 meta sha/items，仅保留 truth 漂移）→ 必须被 SQL 复算检出
        tampered = copy.deepcopy(items)
        idx = 0
        tampered[idx]["truth"] = "TAMPERED_VALUE" if tampered[idx]["truth"] != "TAMPERED_VALUE" else "OTHER"
        tampered_bytes = bpae.serialize_jsonl(tampered)
        tmp_eval = tmp_path / "tampered_eval.jsonl"
        tmp_eval.write_bytes(tampered_bytes)
        meta = copy.deepcopy(_load_json(META_PATH))
        for row in meta["items"]:
            if row["id"] == tampered[idx]["id"]:
                row["truth"] = tampered[idx]["truth"]
        new_sha = hashlib.sha256(tampered_bytes).hexdigest()
        meta["sha256"] = new_sha
        meta["bytes"] = len(tampered_bytes)
        meta["lines"] = len(tampered)
        meta["eval_jsonl"].update({"sha256": new_sha, "bytes": len(tampered_bytes), "lines": len(tampered)})
        tmp_meta = tmp_path / "tampered_meta.json"
        tmp_meta.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

        bad = bpae.verify_eval(tmp_eval, tmp_meta, MANIFEST_PATH, DICT_PATH, conn=conn)
        assert bad["ok"] is False
        assert any("truth 复算不一致" in e for e in bad["errors"])
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 3. 版本绑定校验通过；篡改版本/sha 能检出；可写报告
# ---------------------------------------------------------------------------
def test_version_binding_passes_and_detects_tampering(tmp_path):
    before = {p: _sha(p) for p in (EVAL_PATH, META_PATH, PUBLIC_EVAL_PATH, PUBLIC_META_PATH,
                                   SQL_SLICE_PATH, REF_BINDING_PATH)}
    report = cev.run_version_check(write_report=False)
    assert report["ok"] is True, report["errors"]
    assert len(report["bindings"]) == 5
    assert all(b["ok"] for b in report["bindings"])
    names = {b["name"] for b in report["bindings"]}
    assert "public_ads_eval_v1<->ads_manifest" in names
    assert "asset_manifest<->public_eval_v1" in names
    assert "eval_ref_binding<->legacy_synthetic_eval" in names
    assert "independent_answer_eval_v1<->public_eval_v1" in names
    # 只读校验不改任何文件
    assert {p: _sha(p) for p in before} == before

    # 篡改 public ADS 评测 meta 的版本/sha → 检出
    ads_meta = _load_json(META_PATH)
    bad_ads = copy.deepcopy(ads_meta)
    bad_ads["dataset_version"] = "public_ads_v999"
    bad_ads["batch_id"] = "pubads-v1-000000000000"
    bad_ads["sha256"] = "0" * 64
    tmp_ads_meta = tmp_path / "bad_ads_meta.json"
    tmp_ads_meta.write_text(json.dumps(bad_ads, ensure_ascii=False), encoding="utf-8")
    r1 = cev.run_version_check(paths={"public_ads_eval_meta": tmp_ads_meta}, write_report=False)
    assert r1["ok"] is False
    blob1 = "\n".join(r1["errors"])
    assert "dataset_version" in blob1
    assert "batch_id" in blob1
    assert "sha256" in blob1

    # 篡改旧合成 ref_sql 绑定清单 → 检出
    binding = _load_json(REF_BINDING_PATH)
    bad_binding = copy.deepcopy(binding)
    bad_binding["data_slice"]["batch_id"] = "sqlslice-000000000000"
    bad_binding["legacy_eval"]["entrypoint_sha256"] = "0" * 64
    tmp_binding = tmp_path / "bad_ref_binding.json"
    tmp_binding.write_text(json.dumps(bad_binding, ensure_ascii=False), encoding="utf-8")
    r2 = cev.run_version_check(paths={"eval_ref_binding": tmp_binding}, write_report=False)
    assert r2["ok"] is False
    blob2 = "\n".join(r2["errors"])
    assert "batch_id" in blob2
    assert "eval_bench.py" in blob2

    # 篡改公开 51 题 meta 的 eval sha → 检出（资产清单/独立答题报告/版本链路）
    pub_meta = _load_json(PUBLIC_META_PATH)
    bad_pub = copy.deepcopy(pub_meta)
    bad_pub["eval_jsonl"]["sha256"] = "0" * 64
    tmp_pub_meta = tmp_path / "bad_public_meta.json"
    tmp_pub_meta.write_text(json.dumps(bad_pub, ensure_ascii=False), encoding="utf-8")
    r3 = cev.run_version_check(paths={"public_eval_meta": tmp_pub_meta}, write_report=False)
    assert r3["ok"] is False
    assert any("sha256" in e for e in r3["errors"])

    # 报告可写入 eval_version_check_*.json
    r4 = cev.run_version_check(report_dir=tmp_path, write_report=True)
    assert r4["ok"] is True
    rp = Path(r4["report_path"])
    assert rp.exists() and rp.name.startswith("eval_version_check_") and rp.suffix == ".json"
    saved = json.loads(rp.read_text(encoding="utf-8"))
    assert saved["ok"] is True and saved["schema_version"] == cev.SCHEMA_VERSION


# ---------------------------------------------------------------------------
# 4. 变化影响脚本：data / schema / template / rule 输出受影响题与扩题草案
# ---------------------------------------------------------------------------
def test_plan_expansion_affected_ids_and_drafts():
    before_ads = _sha(EVAL_PATH)
    before_pub = _sha(PUBLIC_EVAL_PATH)

    data_plan = pee.plan_expansion([
        {"type": "data", "detail": "pub_contract_agency_year_tb 新增/修正 2025 财年行"}
    ])
    assert data_plan["ok"] is True
    assert data_plan["status"] == "draft_requires_human_confirmation"
    assert "草案" in data_plan["warning"]
    assert data_plan["affected"]["public_ads_eval_ids"] == [
        "pub-ads-agency-001", "pub-ads-agency-002"
    ]
    assert data_plan["affected"]["public_eval_v1_by_source"].get("usaspending_contracts", 0) >= 1
    assert data_plan["expansion_draft"]
    assert any(d["change_type"] == "data" and d["ads_table"] == "pub_contract_agency_year_tb"
               for d in data_plan["expansion_draft"])

    schema_plan = pee.plan_expansion([{"type": "schema", "detail": "obligation_sum 字段精度调整"}])
    schema_ids = schema_plan["affected"]["public_ads_eval_ids"]
    assert "pub-ads-agency-002" in schema_ids
    assert "pub-ads-naics-002" in schema_ids
    assert "pub-ads-state-002" in schema_ids
    assert "pub-ads-fsds-001" not in schema_ids  # value_sum 表不受 obligation_sum 影响
    assert schema_plan["expansion_draft"]
    assert all(d["change_type"] == "schema" for d in schema_plan["expansion_draft"])

    template_plan = pee.plan_expansion([{"type": "template", "detail": "统一 topn 题干格式"}])
    assert template_plan["affected"]["public_ads_eval_ids"] == [
        "pub-ads-agency-001", "pub-ads-naics-001", "pub-ads-state-001", "pub-ads-assist-001"
    ]
    assert template_plan["expansion_draft"]
    assert any(d["change_type"] == "template" for d in template_plan["expansion_draft"])

    rule_plan = pee.plan_expansion([{"type": "rule", "detail": "public-ads-v1 口径修订"}])
    assert len(rule_plan["affected"]["public_ads_eval_ids"]) == 8
    assert len(rule_plan["affected"]["public_eval_v1_ids"]) == 51
    assert rule_plan["expansion_draft"]
    assert any(d["change_type"] == "rule" for d in rule_plan["expansion_draft"])

    # 任何计划都不改固定评测集
    assert _sha(EVAL_PATH) == before_ads
    assert _sha(PUBLIC_EVAL_PATH) == before_pub


def test_plan_expansion_out_dir_marked_draft_and_no_llm_or_autowrite(tmp_path):
    ads_files_before = sorted(p.name for p in EVAL_PATH.parent.iterdir())
    before_ads = _sha(EVAL_PATH)
    before_pub = _sha(PUBLIC_EVAL_PATH)

    plan = pee.plan_expansion([{"type": "template", "detail": "全部题干模板调整"}], out_dir=tmp_path)
    out_json = Path(plan["outputs"]["json"])
    out_md = Path(plan["outputs"]["markdown"])
    assert out_json.exists() and out_md.exists()
    assert "草案，需人工确认" in out_md.read_text(encoding="utf-8")
    saved = json.loads(out_json.read_text(encoding="utf-8"))
    assert saved["status"] == "draft_requires_human_confirmation"
    assert saved["safety"]["auto_write_fixed_eval_set"] is False
    assert saved["safety"]["llm_called"] is False
    assert saved["safety"]["truth_generated"] is False
    assert saved["safety"]["requires_human_confirmation"] is True
    assert saved["safety"]["draft_truth_all_null"] is True
    assert saved["safety"]["fixed_eval_unchanged"] is True

    # 扩题草案全部为占位：truth 为 null、未自动写入、未调用 LLM
    assert plan["expansion_draft"]
    for d in plan["expansion_draft"]:
        assert d["truth"] is None
        assert d["truth_status"] == "pending_manual_confirmation_and_mysql_recompute"
        assert d["draft_status"] == "draft_requires_human_confirmation"
        assert d["requires_human_confirmation"] is True
        assert d["auto_applied"] is False
        assert d["llm_used"] is False

    # 固定评测集未被修改，也未在 knowledge_assets/public_ads 下产生新文件
    assert _sha(EVAL_PATH) == before_ads
    assert _sha(PUBLIC_EVAL_PATH) == before_pub
    assert sorted(p.name for p in EVAL_PATH.parent.iterdir()) == ads_files_before

    # 脚本不引入 LLM/网络调用
    src = (SCRIPTS_DIR / "plan_eval_expansion.py").read_text(encoding="utf-8").lower()
    for token in ("openai", "requests", "urllib", "litellm", "anthropic"):
        assert token not in src


# ---------------------------------------------------------------------------
# 5. 旧合成评测 ref_sql 版本绑定清单 + 公开 ADS 评测元数据绑定
# ---------------------------------------------------------------------------
def test_legacy_ref_sql_binding_and_sql_slice_alignment():
    assert REF_BINDING_PATH.exists()
    binding = _load_json(REF_BINDING_PATH)
    sql_slice = _load_json(SQL_SLICE_PATH)
    public_meta = _load_json(PUBLIC_META_PATH)
    assert binding["schema_version"] == "eval-ref-binding-v1"
    assert binding["eval_ref_version"] == public_meta["dataset_version"] == "public_finance_eval_v1"
    assert binding["data_slice"]["sha256"] == _sha(SQL_SLICE_PATH)
    assert binding["data_slice"]["batch_id"] == sql_slice["batch_id"]
    assert binding["data_slice"]["rule_version"] == sql_slice["rule_version"]
    assert binding["data_slice"]["eval_ref_version"] == sql_slice["eval_ref_version"]
    legacy = binding["legacy_eval"]
    assert legacy["total_items"] == 200
    assert legacy["sql_items_with_ref_sql"] == 125
    assert legacy["entrypoint_sha256"] == _sha(ROOT / legacy["entrypoint"])
    assert legacy["eval_set_sha256"] == _sha(ROOT / legacy["eval_set"])
    assert len(legacy["ref_sql_questions_sha256"]) == 64
    # 旧合成评测只针对 demo slice 合成表，不混入 pub_* 公开 ADS 表
    assert all(not t.startswith("pub_") for t in legacy["ref_sql_tables"])
    # 版本绑定校验节点通过
    report = cev.run_version_check(write_report=False)
    node = next(b for b in report["bindings"] if b["name"] == "eval_ref_binding<->legacy_synthetic_eval")
    assert node["ok"] is True, node["errors"]
    assert node["fields"]["legacy_total_items"] == 200
    assert node["fields"]["legacy_sql_items_with_ref_sql"] == 125
