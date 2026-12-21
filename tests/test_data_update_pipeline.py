# -*- coding: utf-8 -*-
"""统一规则源 + 数据采集/清洗持续更新 + 版本联动测试（仅用临时目录，不依赖网络/MySQL/大文件）。"""
import hashlib
import json
import sys
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
for _p in (str(ROOT), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import finance_rules as fr  # noqa: E402
import update_data_pipeline as udp  # noqa: E402


# ---------------------------------------------------------------------------
# 规则源（finance_rules）
# ---------------------------------------------------------------------------
def test_rule_version_and_scripts_share_single_source():
    assert fr.RULES_VERSION == "v2-full-20261221"
    import audit_full_finance_data as audit
    import clean_label_finance_data as cld

    assert audit.RULES_VERSION == fr.RULES_VERSION
    assert audit.classify_unit("EUR") == "currency"
    assert audit.parse_amount_flag("") == (None, "missing")
    assert audit.parse_amount_flag("bad") == (None, "invalid")
    assert cld.parse_iso_date("2026-01-15", "20261231") == "20260115"
    assert cld.parse_date("2026-01-15", "20261231") is False  # SEC 8 位严格口径不变
    assert cld.parse_date("20260115", "20261231") is True
    assert cld.parse_amount("$1,234.50") == Decimal("1234.50")
    assert cld.parse_amount("") is None
    assert cld.parse_amount("NaN") is None


def test_check_date_legal_and_illegal_ranges():
    assert fr.check_date("2026-01-15", "20261231") == ("20260115", "ok")
    assert fr.check_date("20260115", "20261231") == ("20260115", "ok")
    assert fr.check_date("1990-01-01", "20261231") == ("19900101", "ok")
    assert fr.check_date("", "20261231") == (None, "missing")
    assert fr.check_date(None, "20261231") == (None, "missing")
    # 非法格式/不存在的日期
    assert fr.check_date("2026-13-40", "20261231")[1] == "invalid_format"
    assert fr.check_date("2026-02-30", "20261231")[1] == "invalid_format"
    assert fr.check_date("2026011", "20261231")[1] == "invalid_format"
    assert fr.check_date("2026/01/15", "20261231")[1] == "invalid_format"
    # 区间外：早于 1990 或晚于采集日
    assert fr.check_date("1989-12-31", "20261231")[1] == "out_of_range"
    assert fr.check_date("2027-01-01", "20261231")[1] == "out_of_range"
    # 履约结束等未来日期允许
    assert fr.check_date("2027-01-01", "20261231", allow_future=True) == ("20270101", "ok")

    assert fr.parse_iso_date("2026-01-15", "20261231") == "20260115"
    assert fr.parse_iso_date("20260115", "20261231") == "20260115"
    assert fr.parse_iso_date("2026-13-40", "20261231") is None
    assert fr.parse_iso_date("1989-12-31", "20261231") is None
    assert fr.parse_iso_date("2027-01-01", "20261231") is None

    assert fr.parse_date("20260115", "20261231") is True
    assert fr.parse_date("2026-01-15", "20261231") is False
    assert fr.parse_date("20261340", "20261231") is False
    assert fr.parse_date("19891231", "20261231") is False
    assert fr.parse_date("20270101", "20261231") is False
    assert fr.is_valid_date("2026-01-15", "20261231") is True
    assert fr.is_valid_date("2027-01-01", "20261231") is False


def test_currency_and_unit_whitelist_missing_vs_unknown():
    for code in ("USD", "CAD", "CNY", "EUR", "GBP", "BRL", "JPY", "KRW",
                 "MXN", "CHF", "ARS", "CLP", "AUD"):
        assert fr.is_iso_currency(code), code
        assert fr.classify_currency(code) == "iso_currency"
    assert fr.is_iso_currency("eur") is True  # 大小写归一
    assert fr.is_iso_currency("XXX") is False
    assert fr.classify_currency("") == "missing"
    assert fr.classify_currency("XXX") == "unknown"
    assert fr.is_usd_currency("usd") is True
    assert fr.is_usd_currency("EUR") is False
    assert fr.is_usd_unit("DOLLARS") is True
    assert fr.is_usd_unit("EUR") is False

    # 缺失按 missing，未知按 unknown，不混为一谈
    assert fr.classify_unit("") == "missing"
    assert fr.classify_unit("   ") == "missing"
    assert fr.classify_unit("USD") == "currency"
    assert fr.classify_unit("eur") == "currency"
    assert fr.classify_unit("SHARES") == "other_known"
    assert fr.classify_unit("usd/shares") == "other_known"
    assert fr.classify_unit("CAD/SHARE") == "other_known"
    assert fr.classify_unit("FOO") == "unknown"
    assert fr.classify_unit("US DOLLARS") == "unknown"


def test_validate_number_missing_vs_invalid_and_flags():
    assert fr.validate_number("1,234.50") == (Decimal("1234.50"), "ok")
    assert fr.validate_number("$1,234.50") == (Decimal("1234.50"), "ok")
    assert fr.validate_number("-5000") == (Decimal("-5000"), "ok")
    assert fr.validate_number("") == (None, "missing")
    assert fr.validate_number("   ") == (None, "missing")
    assert fr.validate_number("$") == (None, "missing")
    assert fr.validate_number("N/A") == (None, "invalid")
    assert fr.validate_number("12abc") == (None, "invalid")
    assert fr.validate_number("NaN") == (None, "invalid")
    assert fr.validate_number("Infinity") == (None, "invalid")
    assert fr.parse_amount_flag is fr.validate_number
    assert fr.parse_amount("1,234.50") == Decimal("1234.50")
    assert fr.parse_amount("") is None
    assert fr.parse_amount("N/A") is None

    # 质量标记枚举覆盖缺失/非法/未知
    for flag in ("missing_value", "invalid_value", "missing_amount", "invalid_date",
                 "unknown_unit", "unknown_currency", "duplicate", "correction_or_delete"):
        assert flag in fr.QUALITY_FLAG_ENUM
        assert fr.QUALITY_FLAGS[flag]


def test_label_status_and_human_reviewed_semantics():
    fields = fr.make_label_fields()
    assert fields == {
        "label_status": "rule_preselected",
        "human_reviewed": False,
        "label_taxonomy_version": fr.RULES_VERSION,
    }
    assert fr.is_human_gold(fields) is False
    assert fr.is_human_gold({"label_status": "rule_preselected", "human_reviewed": True}) is False
    assert fr.is_human_gold({"label_status": "human_confirmed", "human_reviewed": True}) is True
    assert fr.is_human_gold({"label_status": "human_confirmed", "human_reviewed": False}) is False
    assert fr.is_human_gold({"label_status": "human_rejected", "human_reviewed": True}) is False
    with pytest.raises(ValueError):
        fr.make_label_fields(label_status="unknown_status")


# ---------------------------------------------------------------------------
# 持续更新 / 版本联动
# ---------------------------------------------------------------------------
def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _base_data(tmp_path: Path) -> Path:
    data = tmp_path / "data"
    _write(data / "raw" / "sec" / "fsds_2025q4.zip", "zip-sec-content")
    _write(data / "raw" / "usaspending" / "contracts_delta.csv", "csv-contracts-content")
    return data


def _base_kwargs(tmp_path: Path) -> dict:
    return {
        "pipeline_dir": tmp_path / "pipeline",
        "index_version": "idx-20261222",
        "eval_version": "public_finance_eval_v1",
        "embed_model": "bge-m3",
    }


def test_directory_batch_initial_dry_run_and_idempotent_apply(tmp_path, capsys):
    data = _base_data(tmp_path)
    kwargs = _base_kwargs(tmp_path)
    pipeline = kwargs["pipeline_dir"]

    # 1) 默认 dry-run：只出计划，不写任何台账
    plan = udp.run_update_pipeline(data_dir=data, dry_run=True, **kwargs)
    assert plan["dry_run"] is True
    assert plan["change_type"] == "initial_batch"
    assert plan["duplicate_batch"] is False
    assert plan["diff_summary"] == {"added": 2, "changed": 0, "unchanged": 0, "removed": 0}
    assert plan["sources_touched"] == ["sec", "usaspending"]
    assert {a["action"] for a in plan["actions"]} == {
        "reclean_data", "rebuild_rag_index", "update_eval_set", "rerun_eval",
    }
    assert plan["writes"] == {"batch_history": True, "version_links": True, "change_events": True}
    assert plan["written"] == {"batch_history": False, "version_links": False, "change_events": False}
    assert not (pipeline / udp.BATCH_HISTORY_NAME).exists()
    assert not (pipeline / udp.VERSION_LINKS_NAME).exists()
    assert not (pipeline / udp.CHANGE_EVENTS_NAME).exists()

    # 文件 sha256/source/size 正确
    files_by_path = {f["path"]: f for f in plan["batch_record"]["files"]}
    assert files_by_path["raw/sec/fsds_2025q4.zip"]["sha256"] == _sha("zip-sec-content")
    assert files_by_path["raw/sec/fsds_2025q4.zip"]["source"] == "sec"
    assert files_by_path["raw/usaspending/contracts_delta.csv"]["source"] == "usaspending"
    assert plan["batch_id"] == udp.compute_batch_id(plan["batch_record"]["files"])

    # 2) apply：写出 batch / version_link / change_event 各一条
    applied = udp.run_update_pipeline(data_dir=data, dry_run=False, **kwargs)
    assert applied["written"] == {"batch_history": True, "version_links": True, "change_events": True}
    history = _read_jsonl(pipeline / udp.BATCH_HISTORY_NAME)
    links = _read_jsonl(pipeline / udp.VERSION_LINKS_NAME)
    events = _read_jsonl(pipeline / udp.CHANGE_EVENTS_NAME)
    assert len(history) == len(links) == len(events) == 1

    link = links[0]
    assert link["batch_id"] == applied["batch_id"]
    assert link["rule_version"] == fr.RULES_VERSION
    assert link["index_version"] == "idx-20261222"
    assert link["eval_version"] == "public_finance_eval_v1"
    assert link["embed_model"] == "bge-m3"
    assert link["sources"] == ["sec", "usaspending"]

    event = events[0]
    assert event["event_type"] == "initial_batch"
    assert event["affected_rule_version"] == fr.RULES_VERSION
    assert event["rule_version_before"] is None
    assert sorted(event["added_files"]) == [
        "raw/sec/fsds_2025q4.zip", "raw/usaspending/contracts_delta.csv",
    ]
    assert event["changed_files"] == []
    assert [a["action"] for a in event["actions"]] == [
        "reclean_data", "rebuild_rag_index", "update_eval_set", "rerun_eval",
    ]

    # 3) 同样内容重复运行：幂等，不重复写任何台账
    again = udp.run_update_pipeline(data_dir=data, dry_run=False, **kwargs)
    assert again["batch_id"] == applied["batch_id"]
    assert again["duplicate_batch"] is True
    assert again["change_type"] == "duplicate_noop"
    assert again["diff_summary"] == {"added": 0, "changed": 0, "unchanged": 2, "removed": 0}
    assert again["actions"] == []
    assert again["writes"] == {"batch_history": False, "version_links": False, "change_events": False}
    assert again["written"] == {"batch_history": False, "version_links": False, "change_events": False}
    assert len(_read_jsonl(pipeline / udp.BATCH_HISTORY_NAME)) == 1
    assert len(_read_jsonl(pipeline / udp.VERSION_LINKS_NAME)) == 1
    assert len(_read_jsonl(pipeline / udp.CHANGE_EVENTS_NAME)) == 1

    # 4) CLI 默认只输出计划（--dry-run），退出码 0 且不落盘
    cli_pipeline = tmp_path / "cli_pipeline"
    rc = udp.main([
        "--data-dir", str(data), "--pipeline-dir", str(cli_pipeline),
        "--index-version", "idx-cli", "--dry-run",
    ])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["dry_run"] is True
    assert out["change_type"] == "initial_batch"
    assert out["written"] == {"batch_history": False, "version_links": False, "change_events": False}
    assert not cli_pipeline.exists()


def test_sha256_change_and_new_file_trigger_update_and_skip_unchanged(tmp_path):
    data = _base_data(tmp_path)
    kwargs = _base_kwargs(tmp_path)
    pipeline = kwargs["pipeline_dir"]
    first = udp.run_update_pipeline(data_dir=data, dry_run=False, **kwargs)
    old_sha = {f["path"]: f["sha256"] for f in first["batch_record"]["files"]}

    # 未变文件保持不动；修改一个文件；新增一个文件
    _write(data / "raw" / "sec" / "fsds_2025q4.zip", "zip-sec-content-v2")
    _write(data / "raw" / "sec" / "fsds_2026q1.zip", "zip-sec-2026q1")
    second = udp.run_update_pipeline(data_dir=data, dry_run=False, **kwargs)

    assert second["duplicate_batch"] is False
    assert second["batch_id"] != first["batch_id"]
    assert second["change_type"] == "data_update"
    assert second["diff_summary"] == {"added": 1, "changed": 1, "unchanged": 1, "removed": 0}

    added_paths = [d["path"] for d in second["diff"]["added"]]
    changed = {d["path"]: d for d in second["diff"]["changed"]}
    assert added_paths == ["raw/sec/fsds_2026q1.zip"]
    assert list(changed) == ["raw/sec/fsds_2025q4.zip"]
    assert changed["raw/sec/fsds_2025q4.zip"]["sha256_before"] == old_sha["raw/sec/fsds_2025q4.zip"]
    assert changed["raw/sec/fsds_2025q4.zip"]["sha256_after"] == _sha("zip-sec-content-v2")
    # 未变更文件不在 added/changed 中
    assert second["diff"]["unchanged"] == ["raw/usaspending/contracts_delta.csv"]
    assert second["sources_touched"] == ["sec"]
    assert {a["action"] for a in second["actions"]} == {
        "reclean_data", "rebuild_rag_index", "update_eval_set", "rerun_eval",
    }

    history = _read_jsonl(pipeline / udp.BATCH_HISTORY_NAME)
    links = _read_jsonl(pipeline / udp.VERSION_LINKS_NAME)
    events = _read_jsonl(pipeline / udp.CHANGE_EVENTS_NAME)
    assert len(history) == len(links) == len(events) == 2
    assert links[-1]["batch_id"] == second["batch_id"]
    assert events[-1]["event_type"] == "data_update"
    assert events[-1]["added_files"] == ["raw/sec/fsds_2026q1.zip"]
    assert events[-1]["changed_files"] == ["raw/sec/fsds_2025q4.zip"]
    assert events[-1]["unchanged_files_count"] == 1

    # 再跑一次相同状态仍幂等
    third = udp.run_update_pipeline(data_dir=data, dry_run=False, **kwargs)
    assert third["change_type"] == "duplicate_noop"
    assert len(_read_jsonl(pipeline / udp.BATCH_HISTORY_NAME)) == 2


def test_removed_file_counts_as_data_change(tmp_path):
    data = _base_data(tmp_path)
    kwargs = _base_kwargs(tmp_path)
    udp.run_update_pipeline(data_dir=data, dry_run=False, **kwargs)
    (data / "raw" / "usaspending" / "contracts_delta.csv").unlink()
    plan = udp.run_update_pipeline(data_dir=data, dry_run=False, **kwargs)
    assert plan["duplicate_batch"] is False
    assert plan["data_changed"] is True
    assert plan["change_type"] == "data_update"
    assert [d["path"] for d in plan["diff"]["removed"]] == ["raw/usaspending/contracts_delta.csv"]
    assert plan["sources_touched"] == ["usaspending"]
    assert "reclean_data" in {a["action"] for a in plan["actions"]}


def test_manifest_mode_version_link_change_and_config_file(tmp_path):
    pipeline = tmp_path / "pipeline"
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({
        "files": [
            {"path": "raw/sec/fsds.zip", "sha256": "a" * 64, "size": 10, "source": "sec"},
            {"path": "raw/usaspending/contracts.zip", "sha256": "b" * 64, "size": 20},
        ],
    }), encoding="utf-8")

    cfg = tmp_path / "versions.json"
    cfg.write_text(json.dumps({
        "rule_version": fr.RULES_VERSION,
        "index_version": "idx-1",
        "eval_version": "eval-1",
        "embed_model": "bge-m3",
    }), encoding="utf-8")
    versions = udp.resolve_versions(cfg)
    assert versions == {
        "rule_version": fr.RULES_VERSION,
        "index_version": "idx-1",
        "eval_version": "eval-1",
        "embed_model": "bge-m3",
    }
    # 命令行参数优先于配置文件
    assert udp.resolve_versions(cfg, rule_version="v2-override")["rule_version"] == "v2-override"

    first = udp.run_update_pipeline(
        manifest_path=manifest, pipeline_dir=pipeline, config_path=cfg, dry_run=False)
    assert first["change_type"] == "initial_batch"
    assert first["sources_touched"] == ["sec", "usaspending"]
    first_files = {f["path"]: f for f in first["batch_record"]["files"]}
    assert first_files["raw/usaspending/contracts.zip"]["source"] == "usaspending"
    links = _read_jsonl(pipeline / udp.VERSION_LINKS_NAME)
    history = _read_jsonl(pipeline / udp.BATCH_HISTORY_NAME)
    events = _read_jsonl(pipeline / udp.CHANGE_EVENTS_NAME)
    assert len(history) == len(links) == len(events) == 1
    assert links[0]["rule_version"] == fr.RULES_VERSION
    assert links[0]["index_version"] == "idx-1"
    assert links[0]["eval_version"] == "eval-1"

    # 同一批内容 + 仅 rule_version 变化：不重复写批次，但写新的版本联动与变更事件
    second = udp.run_update_pipeline(
        manifest_path=manifest, pipeline_dir=pipeline, config_path=cfg,
        rule_version="v2-full-20261222", dry_run=False,
    )
    assert second["duplicate_batch"] is True
    assert second["change_type"] == "version_change"
    assert second["version_changes"] == {
        "rule_changed": True, "index_changed": False, "eval_changed": False,
    }
    assert second["writes"] == {"batch_history": False, "version_links": True, "change_events": True}
    assert {a["action"] for a in second["actions"]} == {
        "reclean_data", "rebuild_rag_index", "update_eval_set", "rerun_eval",
    }
    history = _read_jsonl(pipeline / udp.BATCH_HISTORY_NAME)
    links = _read_jsonl(pipeline / udp.VERSION_LINKS_NAME)
    events = _read_jsonl(pipeline / udp.CHANGE_EVENTS_NAME)
    assert len(history) == 1
    assert len(links) == len(events) == 2
    assert links[-1]["rule_version"] == "v2-full-20261222"
    assert links[-1]["batch_id"] == first["batch_id"]
    assert events[-1]["event_type"] == "version_change"
    assert events[-1]["rule_version_before"] == fr.RULES_VERSION
    assert events[-1]["rule_version_after"] == "v2-full-20261222"
    assert events[-1]["affected_rule_version"] == "v2-full-20261222"
    assert events[-1]["data_changed"] is False

    # 重复提交同一版本组合：幂等
    third = udp.run_update_pipeline(
        manifest_path=manifest, pipeline_dir=pipeline, config_path=cfg,
        rule_version="v2-full-20261222", dry_run=False,
    )
    assert third["change_type"] == "duplicate_noop"
    assert third["actions"] == []
    assert len(_read_jsonl(pipeline / udp.VERSION_LINKS_NAME)) == 2
    assert len(_read_jsonl(pipeline / udp.CHANGE_EVENTS_NAME)) == 2

    # 仅 eval_version 变化：只触发重跑评测
    fourth = udp.run_update_pipeline(
        manifest_path=manifest, pipeline_dir=pipeline, config_path=cfg,
        rule_version="v2-full-20261222", eval_version="eval-2", dry_run=False,
    )
    assert fourth["change_type"] == "version_change"
    assert fourth["version_changes"] == {
        "rule_changed": False, "index_changed": False, "eval_changed": True,
    }
    assert [a["action"] for a in fourth["actions"]] == ["rerun_eval"]
    assert len(_read_jsonl(pipeline / udp.BATCH_HISTORY_NAME)) == 1
    assert len(_read_jsonl(pipeline / udp.VERSION_LINKS_NAME)) == 3
    links = _read_jsonl(pipeline / udp.VERSION_LINKS_NAME)
    assert links[-1]["eval_version"] == "eval-2"


def test_manifest_missing_sha_computes_from_existing_file(tmp_path):
    data = tmp_path / "data"
    _write(data / "raw" / "sec" / "fsds.zip", "small-file")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps([{"path": "raw/sec/fsds.zip"}]), encoding="utf-8")
    files = udp.load_manifest(manifest, base_dir=data)
    assert len(files) == 1
    assert files[0]["sha256"] == _sha("small-file")
    assert files[0]["size"] == len("small-file")
    assert files[0]["source"] == "sec"
