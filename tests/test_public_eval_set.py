# -*- coding: utf-8 -*-
"""公开数据固定评测集测试：确定性、题数/来源覆盖、truth 自洽、无客户数据、盲评白名单。"""
import hashlib
import json
import re
import sys
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import build_public_eval_set as bpe  # noqa: E402
import independent_finance_review as ifr  # noqa: E402
import run_public_eval as rpe  # noqa: E402

EVAL_PATH = ROOT / "knowledge_assets" / "public_eval" / bpe.EVAL_FILENAME
META_PATH = ROOT / "knowledge_assets" / "public_eval" / bpe.META_FILENAME
REVIEW_PATH = ROOT / "knowledge_assets" / "public_eval" / bpe.REVIEW_FILENAME
AUDIT_GZ = Path(
    r"C:\Users\26647\Desktop\chatbi_public_data\derived\full_audit\clean_samples.jsonl.gz"
)
FSDS_ZIP_RE = re.compile(r"^\d{4}q\d\.zip$")


def _load_jsonl(path: Path) -> list[dict]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _load_eval() -> list[dict]:
    return _load_jsonl(EVAL_PATH)


def _load_meta() -> dict:
    return json.loads(META_PATH.read_text(encoding="utf-8"))


def _load_review() -> list[dict]:
    return _load_jsonl(REVIEW_PATH)


def test_fixed_eval_set_hash_metadata_fields_and_coverage():
    assert EVAL_PATH.exists() and META_PATH.exists() and REVIEW_PATH.exists()
    meta = _load_meta()
    items = _load_eval()

    eval_sha = hashlib.sha256(EVAL_PATH.read_bytes()).hexdigest()
    assert meta["eval_jsonl"]["sha256"] == eval_sha
    assert meta["eval_jsonl"]["lines"] == len(items) == meta["count"]
    assert meta["eval_jsonl"]["bytes"] == EVAL_PATH.stat().st_size
    assert 40 <= len(items) <= 60
    assert len(items) == 51
    assert meta["dataset_version"] == bpe.DATASET_VERSION
    assert meta["suite"] == "public_v1"
    assert meta["rule_version"] == "v2-full-20261221"
    assert meta["seed"] == bpe.SEED
    assert meta["generated_at_utc"] == bpe.GENERATED_AT_UTC
    assert meta["generator_script"] == "scripts/build_public_eval_set.py"
    assert len(meta["source_file_sha256"]) == 64
    assert meta["source_total_rows"] == 81163

    ids = [item["id"] for item in items]
    assert len(ids) == len(set(ids))
    for item in items:
        for field in bpe.REQUIRED_ITEM_FIELDS:
            assert field in item, f"{item['id']} 缺少 {field}"
        assert item["suite"] == "public_v1"
        assert item["dataset_version"] == bpe.DATASET_VERSION
        assert item["rule_version"] == "v2-full-20261221"
        assert item["query_type"] in bpe.QUERY_TYPES
        assert str(item["question"]).strip()
        assert str(item["evidence"]).strip()
        assert str(item["rubric"]).strip()
        assert isinstance(item["source_evidence"], list) and item["source_evidence"]
        assert isinstance(item["traps"], list) and item["traps"]
        assert isinstance(item["source_records"], list) and item["source_records"]
        assert len(item["source_line_nos"]) == len(item["source_records"])
        assert len(item["source_record_sha256s"]) == len(item["source_records"])
        assert "{" not in item["question"] and "}" not in item["question"]
        for bad in ("（CIK ）", "（FAIN ）", "accession=（"):
            assert bad not in item["question"]

    # 全部 5 个公开来源均覆盖，且每个来源 >= 9 题
    counts = {}
    for item in items:
        counts[item["source_dataset"]] = counts.get(item["source_dataset"], 0) + 1
    assert set(counts) == set(bpe.ALLOWED_DATASETS)
    assert counts == meta["counts_by_source"]
    for source in bpe.ALLOWED_DATASETS:
        assert counts[source] >= 9

    query_types = {item["query_type"] for item in items}
    assert {"lookup", "filter", "aggregate", "compare"} <= query_types
    assert meta["counts_by_query_type"] == {
        qt: sum(1 for x in items if x["query_type"] == qt) for qt in query_types
    }

    # 元数据逐题来源行号/记录哈希一致
    line_map = {row["id"]: row for row in meta["items_source_lines"]}
    assert set(line_map) == set(ids)
    for item in items:
        row = line_map[item["id"]]
        assert row["source_dataset"] == item["source_dataset"]
        assert row["source_line_nos"] == item["source_line_nos"]
        assert row["source_record_sha256s"] == item["source_record_sha256s"]
        for rec, sha in zip(item["source_records"], item["source_record_sha256s"]):
            assert bpe.record_sha256(rec) == sha
            assert len(sha) == 64


def test_traps_cover_currency_period_zero_negative_missing_entity():
    items = _load_eval()
    meta = _load_meta()
    by_id = {item["id"]: item for item in items}
    trap_counts = {}
    for item in items:
        for trap in item["traps"]:
            trap_counts[trap] = trap_counts.get(trap, 0) + 1
    assert trap_counts == meta["traps_coverage"]
    assert trap_counts["currency"] >= 10
    assert trap_counts["period"] >= 10
    assert trap_counts["zero"] >= 4
    assert trap_counts["negative"] >= 5
    assert trap_counts["missing"] >= 8
    assert trap_counts["entity"] >= 20
    assert trap_counts["zero_negative_obligation"] >= 4
    assert trap_counts["aggregate"] >= 4
    assert trap_counts["compare"] >= 1

    # 币种/单位陷阱
    assert by_id["pub-v1-fsds-007"]["truth"] == "EUR"
    assert by_id["pub-v1-fsds-002"]["source_records"][0]["uom"] == "shares"
    assert by_id["pub-v1-cf-002"]["truth"] == "CNY"
    assert by_id["pub-v1-cf-003"]["source_records"][0]["unit"] == "EUR"
    assert by_id["pub-v1-cf-004"]["source_records"][0]["unit"] == "shares"
    assert by_id["pub-v1-cf-005"]["source_records"][0]["unit"] == "USD/shares"

    # 期间/缺失陷阱
    assert by_id["pub-v1-fsds-005"]["truth"] is None
    assert by_id["pub-v1-fsds-006"]["source_records"][0]["qtrs"] == "4"
    assert by_id["pub-v1-cf-008"]["truth"] is None
    assert by_id["pub-v1-cf-008"]["source_records"][0]["period_type"] == "instant"
    assert by_id["pub-v1-sub-005"]["truth"] is None
    assert by_id["pub-v1-sub-006"]["truth"] is None
    assert by_id["pub-v1-sub-007"]["truth"] is None
    assert by_id["pub-v1-sub-008"]["truth"] is None
    assert by_id["pub-v1-con-004"]["truth"] is None
    assert by_id["pub-v1-con-008"]["truth"] is None
    assert by_id["pub-v1-asst-004"]["truth"] is None
    assert by_id["pub-v1-asst-008"]["truth"] is None
    assert int(by_id["pub-v1-con-006"]["truth"]) <= 2015
    assert by_id["pub-v1-asst-006"]["truth"] == "2019"

    # 零值/负向义务陷阱
    for neg_id in ("pub-v1-fsds-003", "pub-v1-cf-006", "pub-v1-con-002", "pub-v1-asst-002"):
        assert Decimal(by_id[neg_id]["truth"]) < 0
    for zero_id in ("pub-v1-fsds-004", "pub-v1-cf-007", "pub-v1-con-003", "pub-v1-asst-003"):
        assert Decimal(by_id[zero_id]["truth"]) == 0
    assert by_id["pub-v1-con-002"]["source_records"][0]["obligation_direction"] == "negative"
    assert by_id["pub-v1-con-003"]["source_records"][0]["obligation_direction"] == "zero"
    assert by_id["pub-v1-asst-002"]["source_records"][0]["obligation_direction"] == "negative"
    assert by_id["pub-v1-asst-003"]["source_records"][0]["obligation_direction"] == "zero"

    # 实体/国家陷阱
    assert by_id["pub-v1-con-005"]["truth"] != "USA"
    assert by_id["pub-v1-con-005"]["truth"] == by_id["pub-v1-con-005"]["source_records"][0]["recipient_country"]
    assert by_id["pub-v1-asst-005"]["truth"] == "AUS"
    assert by_id["pub-v1-sub-004"]["truth"] == by_id["pub-v1-sub-004"]["source_records"][0]["ticker"]
    assert by_id["pub-v1-con-009"]["truth"].startswith("Department")


def _independent_recompute(item: dict):
    """测试侧独立复算（不复用 bpe.compute_truth），验证 truth 与真实字段一致。"""
    spec = item["python_truth"]
    records = item["source_records"]
    op = spec["op"]
    if op in ("field_decimal", "field_text", "field_or_null"):
        field_val = records[0][spec["field"]]
        if op == "field_decimal":
            d = Decimal(str(field_val).strip())
            if d == 0:
                return "0"
            text = format(d.normalize(), "f")
            if "." in text:
                text = text.rstrip("0").rstrip(".")
            return text
        if op == "field_text":
            return str(field_val).strip()
        text = str(field_val).strip()
        return text if text else None
    if op == "sum_decimal_filtered":
        total = Decimal(0)
        for rec in records:
            matched = True
            for f in spec.get("filters", []):
                if str(rec.get(f["field"], "")).strip() != str(f["value"]):
                    matched = False
                    break
            if matched:
                total += Decimal(str(rec[spec["value_field"]]).strip())
        if total == 0:
            return "0"
        text = format(total.normalize(), "f")
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        return text
    if op == "count_rows_filtered":
        count = 0
        for rec in records:
            ok = True
            for f in spec.get("filters", []):
                raw = str(rec.get(f["field"], "")).strip()
                if f.get("op") == "missing" and raw != "":
                    ok = False
                if f.get("op") == "lt_zero" and not (Decimal(raw) < 0):
                    ok = False
            if ok:
                count += 1
        return count
    if op == "compare_two_values":
        field = spec["field"]
        return Decimal(str(records[1][field]).strip()) > Decimal(str(records[0][field]).strip())
    raise AssertionError(f"未覆盖的 op: {op}")


def test_truth_is_deterministic_and_self_consistent():
    items = _load_eval()
    for item in items:
        recomputed = bpe.compute_truth(item["python_truth"], item["source_records"])
        assert bpe.canonical_json(recomputed) == bpe.canonical_json(item["truth"]), item["id"]
        manual = _independent_recompute(item)
        assert bpe.canonical_json(manual) == bpe.canonical_json(item["truth"]), item["id"]
        # truth 不得使用浮点近似
        assert not isinstance(item["truth"], float), item["id"]

    by_id = {x["id"]: x for x in items}
    # 聚合题独立复算：显式覆盖负值/零值/缺失计数
    con_agg = by_id["pub-v1-con-010"]
    con_sum = sum(Decimal(str(r["federal_action_obligation"])) for r in con_agg["source_records"])
    assert Decimal(con_agg["truth"]) == con_sum
    assert len(con_agg["source_records"]) == 9
    assert any(Decimal(str(r["federal_action_obligation"])) < 0 for r in con_agg["source_records"])
    assert any(Decimal(str(r["federal_action_obligation"])) == 0 for r in con_agg["source_records"])

    asst_agg = by_id["pub-v1-asst-010"]
    asst_sum = sum(Decimal(str(r["federal_action_obligation"])) for r in asst_agg["source_records"])
    assert Decimal(asst_agg["truth"]) == asst_sum
    assert len(asst_agg["source_records"]) == 9

    fsds_agg = by_id["pub-v1-fsds-010"]
    usd_sum = sum(
        Decimal(str(r["value"])) for r in fsds_agg["source_records"] if r["uom"] == "USD"
    )
    assert Decimal(fsds_agg["truth"]) == usd_sum

    sub_agg = by_id["pub-v1-sub-010"]
    missing_report = sum(
        1 for r in sub_agg["source_records"] if str(r["report_date"]).strip() == ""
    )
    assert sub_agg["truth"] == missing_report

    cf_agg = by_id["pub-v1-cf-010"]
    neg_count = sum(1 for r in cf_agg["source_records"] if Decimal(str(r["value"])) < 0)
    assert cf_agg["truth"] == neg_count

    # compare 题：较晚行动记录严格大于较早行动记录
    cmp_item = by_id["pub-v1-con-011"]
    early, late = cmp_item["source_records"]
    assert early["action_date"] < late["action_date"]
    assert early["contract_award_unique_key"] == late["contract_award_unique_key"]
    expected = Decimal(str(late["federal_action_obligation"])) > Decimal(
        str(early["federal_action_obligation"])
    )
    assert cmp_item["truth"] is expected


def test_public_audit_only_no_customer_or_internal_data():
    items = _load_eval()
    meta = _load_meta()
    assert meta["allowed_source_datasets"] == list(bpe.ALLOWED_DATASETS)
    assert set(meta["counts_by_source"]) == set(bpe.ALLOWED_DATASETS)
    assert set(meta["source_rule_versions"]) == {"v2-full-20261221"}

    for item in items:
        dataset = item["source_dataset"]
        assert dataset in bpe.ALLOWED_DATASETS
        text_blob = "\n".join([
            item["question"],
            item["evidence"],
            item["rubric"],
            "\n".join(str(x) for x in item["source_evidence"]),
        ])
        for marker in bpe.FORBIDDEN_TEXT_MARKERS:
            assert marker not in text_blob, f"{item['id']} 出现内部/客户标记 {marker}"
        for rec in item["source_records"]:
            assert rec["dataset_type"] == dataset
            for key in rec:
                lowered = str(key).lower()
                for token in bpe.FORBIDDEN_KEY_TOKENS:
                    assert token not in lowered, f"{item['id']} 字段 {key} 疑似内部字段"
            if dataset == "sec_fsds":
                assert FSDS_ZIP_RE.match(rec["source_zip"]), rec["source_zip"]
            if dataset in ("usaspending_contracts", "usaspending_assistance"):
                assert rec["source_zip"].startswith("usaspending_")
                # 不接受源内标记为 PII 脱敏的受益方名称进入固定集
                assert "REDACTED" not in rec["recipient_name"].upper()
                assert "PII" not in rec["recipient_name"].upper()
        raw = json.dumps(item, ensure_ascii=False)
        for marker in bpe.FORBIDDEN_TEXT_MARKERS:
            assert marker not in raw, f"{item['id']} 源记录出现内部/客户标记 {marker}"


def test_selector_and_truth_helpers_are_deterministic():
    # 选择与候选输入顺序无关
    candidates = [
        {"line_no": i, "record": {"value": str(i)}, "sha256": hashlib.sha256(f"r{i}".encode()).hexdigest()}
        for i in range(1, 6)
    ]
    pred = lambda r: Decimal(r["value"]) > 0  # noqa: E731
    first = bpe.pick_slot_record(candidates, "sec_fsds", "slot", pred, bpe.SEED, set())
    reversed_pick = bpe.pick_slot_record(list(reversed(candidates)), "sec_fsds", "slot", pred, bpe.SEED, set())
    assert first["line_no"] == reversed_pick["line_no"]
    used = {first["line_no"]}
    second = bpe.pick_slot_record(candidates, "sec_fsds", "slot", pred, bpe.SEED, used)
    assert second["line_no"] != first["line_no"]
    # 同一输入重复调用结果一致
    assert bpe.pick_slot_record(candidates, "sec_fsds", "slot", pred, bpe.SEED, set())["line_no"] == first["line_no"]

    # 十进制与 truth 算子边界
    assert bpe.canonical_decimal("0.0000") == "0"
    assert bpe.canonical_decimal("-32820.9600") == "-32820.96"
    assert bpe.canonical_decimal("8960000000.0000") == "8960000000"
    assert bpe.canonical_decimal(Decimal("-0.02")) == "-0.02"
    records = [
        {"v": "10.00", "kind": "a", "note": ""},
        {"v": "-2.50", "kind": "a", "note": "x"},
        {"v": "0.00", "kind": "b", "note": ""},
    ]
    assert bpe.compute_truth(
        {"op": "sum_decimal_filtered", "value_field": "v",
         "filters": [{"field": "kind", "value": "a"}]}, records
    ) == "7.5"
    assert bpe.compute_truth(
        {"op": "count_rows_filtered", "filters": [{"field": "note", "op": "missing"}]}, records
    ) == 2
    assert bpe.compute_truth({"op": "compare_two_values", "field": "v"}, [records[1], records[0]]) is True
    assert bpe.compute_truth({"op": "field_or_null", "field": "note"}, records) is None
    assert bpe.compute_truth({"op": "field_text", "field": "kind"}, records) == "a"


@pytest.mark.skipif(not AUDIT_GZ.exists(), reason="本机无公开审计抽样源文件，跳过重建确定性校验")
def test_rebuild_from_clean_samples_is_byte_identical(tmp_path):
    items_a, review_a, meta_a = bpe.build_all(AUDIT_GZ, seed=bpe.SEED)
    eval_bytes_a = bpe.serialize_jsonl(items_a)
    review_bytes_a = bpe.serialize_jsonl(review_a)
    bpe.write_outputs(tmp_path, items_a, review_a, meta_a)
    assert (tmp_path / bpe.EVAL_FILENAME).read_bytes() == EVAL_PATH.read_bytes()
    assert (tmp_path / bpe.REVIEW_FILENAME).read_bytes() == REVIEW_PATH.read_bytes()
    assert (tmp_path / bpe.META_FILENAME).read_text(encoding="utf-8") == META_PATH.read_text(encoding="utf-8")

    # 再构建一次，验证重复运行逐字节一致
    items_b, review_b, meta_b = bpe.build_all(AUDIT_GZ, seed=bpe.SEED)
    assert bpe.serialize_jsonl(items_b) == eval_bytes_a
    assert bpe.serialize_jsonl(review_b) == review_bytes_a
    assert meta_b == meta_a
    assert hashlib.sha256(eval_bytes_a).hexdigest() == _load_meta()["eval_jsonl"]["sha256"]


def test_review_input_whitelist_and_no_model_identity_leak():
    items = _load_eval()
    item_ids = {x["id"] for x in items}
    review_items = _load_review()
    meta = _load_meta()
    assert 5 <= len(review_items) <= 10
    assert len(review_items) == 8
    assert [x["id"] for x in review_items] == meta["review_input_jsonl"]["ids"]
    assert hashlib.sha256(REVIEW_PATH.read_bytes()).hexdigest() == meta["review_input_jsonl"]["sha256"]
    allowed_keys = {"id"} | set(ifr.BLIND_FIELDS)
    assert allowed_keys == {
        "id", "question", "candidate_answer", "evidence", "db_result", "source_evidence", "rubric"
    }

    covered_sources = set()
    for review in review_items:
        assert set(review) <= allowed_keys
        assert review["id"] in item_ids
        payload = ifr.build_blind_payload(review)
        assert set(payload) <= set(ifr.BLIND_FIELDS)
        dumped = json.dumps(payload, ensure_ascii=False, sort_keys=True).lower()
        for marker in ("qwen", "generated_by", "generator_model", "internal_prompt",
                       "system_prompt", "tuning", "canary"):
            assert marker not in dumped
        assert str(review["question"]).strip()
        assert str(review["db_result"]).strip()
        assert review["db_result"] in review["candidate_answer"]
        assert review["evidence"] and review["source_evidence"] and review["rubric"]
        eval_item = next(x for x in items if x["id"] == review["id"])
        covered_sources.add(eval_item["source_dataset"])
        expected_db = bpe._truth_text(eval_item["truth"])
        assert review["db_result"] == expected_db
        assert ifr.has_evidence(review) is True
    assert covered_sources == set(bpe.ALLOWED_DATASETS)


def test_runner_readonly_verifies_and_detects_tampering(tmp_path, monkeypatch, capsys):
    import urllib.request

    def _no_network(*args, **kwargs):
        raise AssertionError("公开评测校验 runner 不应发起任何网络请求")

    monkeypatch.setattr(urllib.request, "urlopen", _no_network)
    before = (
        hashlib.sha256(EVAL_PATH.read_bytes()).hexdigest(),
        hashlib.sha256(REVIEW_PATH.read_bytes()).hexdigest(),
        hashlib.sha256(META_PATH.read_bytes()).hexdigest(),
    )
    report = rpe.verify_eval_set(EVAL_PATH, META_PATH, REVIEW_PATH)
    assert report["ok"] is True, report["errors"]
    assert report["count"] == report["truth_verified"] == 51
    assert report["review_items"] == 8
    assert report["errors"] == []
    after = (
        hashlib.sha256(EVAL_PATH.read_bytes()).hexdigest(),
        hashlib.sha256(REVIEW_PATH.read_bytes()).hexdigest(),
        hashlib.sha256(META_PATH.read_bytes()).hexdigest(),
    )
    assert before == after

    code = rpe.main(["--eval-set", str(EVAL_PATH), "--meta", str(META_PATH),
                     "--review-input", str(REVIEW_PATH)])
    assert code == 0
    out = capsys.readouterr().out
    assert "校验通过" in out and "truth_verified=51" in out

    # 篡改 truth -> 必须被只读复算发现
    items = _load_eval()
    items[0]["truth"] = "999999999" if items[0]["truth"] != "999999999" else "888888888"
    tampered_eval = tmp_path / "tampered_eval.jsonl"
    tampered_eval.write_bytes(bpe.serialize_jsonl(items))
    bad_report = rpe.verify_eval_set(tampered_eval, META_PATH, REVIEW_PATH)
    assert bad_report["ok"] is False
    assert any("truth" in e for e in bad_report["errors"])
    assert any("sha256" in e for e in bad_report["errors"])

    # 盲评输入夹带非白名单字段 -> 必须被发现
    reviews = _load_review()
    reviews[0]["generator_model"] = "qwen3:4b"
    tampered_review = tmp_path / "tampered_review.jsonl"
    tampered_review.write_bytes(bpe.serialize_jsonl(reviews))
    bad_review_report = rpe.verify_eval_set(EVAL_PATH, META_PATH, tampered_review)
    assert bad_review_report["ok"] is False
    assert any("非白名单字段" in e for e in bad_review_report["errors"])
