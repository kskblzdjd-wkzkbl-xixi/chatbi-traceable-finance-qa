#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""评测版本绑定校验（11 最小实现，只读资产/报告，不连 MySQL、不调 LLM）。

校验链路：
  asset_manifest.json
    └─ public_eval_v1（51 题 meta + jsonl sha256）
         ├─ sql_slice/demo_slice_v1.json（eval_ref_version 对齐）
         │    └─ sql_slice/eval_ref_binding.json（旧合成 ref_sql 评测只读绑定）
         ├─ eval_reports/public/independent_answer_eval_v1.jsonl（若存在：题号/输入哈希对齐）
    └─ public_ads_eval_v1（8 题 meta + jsonl sha256）
         └─ ads_manifest.json / ads_dictionary.json（dataset_version/batch_id/rule_version/scope）

用法：
    python scripts/check_eval_versions.py               # 校验并写入 eval_reports/public_ads/eval_version_check_*.json
    python scripts/check_eval_versions.py --json
    python scripts/check_eval_versions.py --no-write    # 只校验不落报告
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
for _p in (str(ROOT), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

SCHEMA_VERSION = "eval-version-check-v1"
REPORT_DIR = ROOT / "eval_reports" / "public_ads"

DEFAULT_PATHS = {
    "asset_manifest": ROOT / "knowledge_assets" / "asset_manifest.json",
    "public_eval_meta": ROOT / "knowledge_assets" / "public_eval" / "public_finance_eval_v1.meta.json",
    "public_eval_jsonl": ROOT / "knowledge_assets" / "public_eval" / "public_finance_eval_v1.jsonl",
    "sql_slice_manifest": ROOT / "knowledge_assets" / "sql_slice" / "demo_slice_v1.json",
    "eval_ref_binding": ROOT / "knowledge_assets" / "sql_slice" / "eval_ref_binding.json",
    "ads_manifest": ROOT / "knowledge_assets" / "public_ads" / "ads_manifest.json",
    "ads_dictionary": ROOT / "knowledge_assets" / "public_ads" / "ads_dictionary.json",
    "public_ads_eval_meta": ROOT / "knowledge_assets" / "public_ads" / "public_ads_eval_v1.meta.json",
    "public_ads_eval_jsonl": ROOT / "knowledge_assets" / "public_ads" / "public_ads_eval_v1.jsonl",
    "independent_answer_report": ROOT / "eval_reports" / "public" / "independent_answer_eval_v1.jsonl",
    "independent_answer_md": ROOT / "eval_reports" / "public" / "independent_answer_eval_v1.md",
    "legacy_eval_bench": ROOT / "evals" / "eval_bench.py",
    "legacy_eval_set": ROOT / "evals" / "eval_set.py",
}
PUBLIC_AD_ADS_TABLES = (
    "pub_contract_agency_year_tb",
    "pub_contract_naics_year_tb",
    "pub_contract_state_year_tb",
    "pub_fsds_tag_year_tb",
    "pub_assistance_agency_year_tb",
)


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def canonical_json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def load_json(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def load_jsonl(path: Path) -> list[dict]:
    items = []
    with Path(path).open("r", encoding="utf-8") as fh:
        for line_no, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            if not isinstance(obj, dict):
                raise ValueError(f"{path} 第 {line_no} 行不是 JSON 对象")
            items.append(obj)
    return items


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _node(name: str, source: str, target: str, errors: list[str], fields: dict) -> dict:
    return {
        "name": name,
        "from": source,
        "to": target,
        "ok": not errors,
        "fields": fields,
        "errors": list(errors),
    }


# ---------------------------------------------------------------------------
# 校验主逻辑
# ---------------------------------------------------------------------------
def run_version_check(paths: dict | None = None, report_dir: Path | None = None,
                      write_report: bool = False) -> dict:
    p = {k: Path(v) for k, v in DEFAULT_PATHS.items()}
    if paths:
        for k, v in paths.items():
            if k in p and v is not None:
                p[k] = Path(v)

    errors: list[str] = []
    bindings: list[dict] = []
    files: dict[str, dict] = {}

    def record_file(key: str, required: bool = True) -> dict | None:
        fp = p[key]
        info = {"key": key, "path": str(fp), "exists": fp.exists(),
                "sha256": None, "bytes": None, "required": required}
        if fp.exists():
            info["sha256"] = file_sha256(fp)
            info["bytes"] = fp.stat().st_size
        elif required:
            errors.append(f"缺少必需文件: {key} -> {fp}")
        files[key] = info
        return info if fp.exists() else None

    # 先记录所有文件指纹
    for key in p:
        record_file(key, required=key not in ("independent_answer_report", "independent_answer_md",
                                              "legacy_eval_bench", "legacy_eval_set"))

    def _load(key: str):
        fp = p[key]
        if not fp.exists():
            return None
        try:
            return load_json(fp) if fp.suffix == ".json" else load_jsonl(fp)
        except (ValueError, OSError, json.JSONDecodeError) as exc:
            errors.append(f"{key} 解析失败: {exc}")
            return None

    asset_manifest = _load("asset_manifest")
    public_eval_meta = _load("public_eval_meta")
    public_eval_items = _load("public_eval_jsonl") or []
    sql_slice = _load("sql_slice_manifest")
    eval_ref_binding = _load("eval_ref_binding")
    ads_manifest = _load("ads_manifest")
    ads_dictionary = _load("ads_dictionary")
    public_ads_meta = _load("public_ads_eval_meta")
    public_ads_items = _load("public_ads_eval_jsonl") or []
    answer_report = _load("independent_answer_report") if p["independent_answer_report"].exists() else None

    versions: dict = {}

    # -------- 1) asset_manifest ↔ public_eval_v1 --------
    ev_errors: list[str] = []
    ev_fields: dict = {}
    if asset_manifest is not None and public_eval_meta is not None:
        asset_ev = (asset_manifest.get("assets") or {}).get("public_eval_v1") or {}
        meta_ev = public_eval_meta.get("eval_jsonl") or {}
        actual_eval_sha = files["public_eval_jsonl"]["sha256"]
        actual_meta_sha = files["public_eval_meta"]["sha256"]
        ev_fields = {
            "dataset_version": public_eval_meta.get("dataset_version"),
            "eval_version": public_eval_meta.get("dataset_version"),
            "rule_version": public_eval_meta.get("rule_version"),
            "suite": public_eval_meta.get("suite"),
            "count": public_eval_meta.get("count"),
            "eval_sha256": actual_eval_sha,
            "meta_sha256": actual_meta_sha,
            "source_file_sha256": public_eval_meta.get("source_file_sha256"),
        }
        versions["public_finance_eval_v1"] = ev_fields
        if asset_ev.get("dataset_version") != public_eval_meta.get("dataset_version"):
            ev_errors.append("asset_manifest.public_eval_v1.dataset_version 与 meta 不一致")
        if asset_ev.get("sha256") != actual_eval_sha:
            ev_errors.append("asset_manifest.public_eval_v1.sha256 与评测集实测 sha256 不一致")
        if asset_ev.get("meta_sha256") != actual_meta_sha:
            ev_errors.append("asset_manifest.public_eval_v1.meta_sha256 与 meta 实测 sha256 不一致")
        if meta_ev.get("sha256") != actual_eval_sha:
            ev_errors.append("public_finance_eval_v1.meta.eval_jsonl.sha256 与评测集实测 sha256 不一致")
        if asset_ev.get("lines") != public_eval_meta.get("count"):
            ev_errors.append("asset_manifest.public_eval_v1.lines 与 meta.count 不一致")
        if len(public_eval_items) != public_eval_meta.get("count"):
            ev_errors.append("public_finance_eval_v1 题数与 meta.count 不一致")
        if meta_ev.get("bytes") not in (None, files["public_eval_jsonl"]["bytes"]):
            ev_errors.append("public_finance_eval_v1 字节数与 meta 不一致")
    else:
        ev_errors.append("缺少 asset_manifest 或 public_eval meta，无法校验公开 51 题版本绑定")
    bindings.append(_node(
        "asset_manifest<->public_eval_v1",
        "knowledge_assets/asset_manifest.json:assets.public_eval_v1",
        "knowledge_assets/public_eval/public_finance_eval_v1.*",
        ev_errors, ev_fields,
    ))
    errors.extend(ev_errors)

    # -------- 2) asset_manifest ↔ sql_slice demo_slice_v1 --------
    sl_errors: list[str] = []
    sl_fields: dict = {}
    if asset_manifest is not None and sql_slice is not None:
        asset_sl = (asset_manifest.get("assets") or {}).get("sql_slice_demo_v1") or {}
        sl_fields = {
            "batch_id": sql_slice.get("batch_id"),
            "rule_version": sql_slice.get("rule_version"),
            "eval_ref_version": sql_slice.get("eval_ref_version"),
            "sha256": files["sql_slice_manifest"]["sha256"],
            "row_counts": sql_slice.get("row_counts"),
            "reconciliation_ok": sql_slice.get("reconciliation_ok"),
        }
        versions["sql_slice_demo_v1"] = sl_fields
        if asset_sl.get("sha256") != sl_fields["sha256"]:
            sl_errors.append("asset_manifest.sql_slice_demo_v1.sha256 与 demo_slice_v1.json 实测不一致")
        for key in ("batch_id", "rule_version", "eval_ref_version", "row_counts", "reconciliation_ok"):
            if asset_sl.get(key) != sql_slice.get(key):
                sl_errors.append(f"asset_manifest.sql_slice_demo_v1.{key} 与 demo_slice_v1.json 不一致")
        if public_eval_meta is not None and sql_slice.get("eval_ref_version") != public_eval_meta.get("dataset_version"):
            sl_errors.append("sql_slice.eval_ref_version 与 public_eval dataset_version 不一致")
    else:
        sl_errors.append("缺少 asset_manifest 或 sql_slice demo_slice_v1.json")
    bindings.append(_node(
        "asset_manifest<->sql_slice_demo_v1",
        "knowledge_assets/asset_manifest.json:assets.sql_slice_demo_v1",
        "knowledge_assets/sql_slice/demo_slice_v1.json",
        sl_errors, sl_fields,
    ))
    errors.extend(sl_errors)

    # -------- 3) eval_ref_binding（旧合成 ref_sql 评测最小版本绑定） --------
    ref_errors: list[str] = []
    ref_fields: dict = {}
    if eval_ref_binding is not None and sql_slice is not None and public_eval_meta is not None:
        legacy = eval_ref_binding.get("legacy_eval") or {}
        data_slice = eval_ref_binding.get("data_slice") or {}
        actual_bench_sha = files["legacy_eval_bench"]["sha256"]
        actual_set_sha = files["legacy_eval_set"]["sha256"]
        ref_fields = {
            "binding_id": eval_ref_binding.get("binding_id"),
            "eval_ref_version": eval_ref_binding.get("eval_ref_version"),
            "legacy_entrypoint_sha256": actual_bench_sha,
            "legacy_eval_set_sha256": actual_set_sha,
            "legacy_total_items": legacy.get("total_items"),
            "legacy_sql_items_with_ref_sql": legacy.get("sql_items_with_ref_sql"),
            "ref_sql_questions_sha256": legacy.get("ref_sql_questions_sha256"),
            "data_slice_batch_id": data_slice.get("batch_id"),
            "data_slice_sha256": data_slice.get("sha256"),
        }
        versions["legacy_synthetic_eval_ref"] = ref_fields
        if eval_ref_binding.get("schema_version") != "eval-ref-binding-v1":
            ref_errors.append("eval_ref_binding.schema_version 不是 eval-ref-binding-v1")
        if eval_ref_binding.get("eval_ref_version") != public_eval_meta.get("dataset_version"):
            ref_errors.append("eval_ref_binding.eval_ref_version 与 public_eval dataset_version 不一致")
        if eval_ref_binding.get("eval_ref_version") != sql_slice.get("eval_ref_version"):
            ref_errors.append("eval_ref_binding.eval_ref_version 与 demo_slice eval_ref_version 不一致")
        if actual_bench_sha is None or legacy.get("entrypoint_sha256") != actual_bench_sha:
            ref_errors.append("eval_bench.py 实测 sha256 与 eval_ref_binding.legacy_eval.entrypoint_sha256 不一致")
        if actual_set_sha is None or legacy.get("eval_set_sha256") != actual_set_sha:
            ref_errors.append("eval_set.py 实测 sha256 与 eval_ref_binding.legacy_eval.eval_set_sha256 不一致")
        if legacy.get("total_items") != 200:
            ref_errors.append(f"旧合成评测总题数绑定应为 200，实际记录={legacy.get('total_items')}")
        if legacy.get("sql_items_with_ref_sql") != 125:
            ref_errors.append(
                f"旧合成评测 ref_sql SQL 题数绑定应为 125，实际记录={legacy.get('sql_items_with_ref_sql')}"
            )
        if data_slice.get("sha256") != files["sql_slice_manifest"]["sha256"]:
            ref_errors.append("eval_ref_binding.data_slice.sha256 与 demo_slice_v1.json 实测不一致")
        for key in ("batch_id", "rule_version", "eval_ref_version"):
            if data_slice.get(key) != sql_slice.get(key):
                ref_errors.append(f"eval_ref_binding.data_slice.{key} 与 demo_slice_v1.json 不一致")
    else:
        ref_errors.append("缺少 eval_ref_binding 或 sql_slice/public_eval 资产，无法校验旧合成评测绑定")
    bindings.append(_node(
        "eval_ref_binding<->legacy_synthetic_eval",
        "knowledge_assets/sql_slice/eval_ref_binding.json",
        "eval_bench.py + eval_set.py + demo_slice_v1.json + public_finance_eval_v1",
        ref_errors, ref_fields,
    ))
    errors.extend(ref_errors)

    # -------- 4) public_ads_eval_v1 ↔ ads_manifest / ads_dictionary --------
    ads_errors: list[str] = []
    ads_fields: dict = {}
    if ads_manifest is not None and ads_dictionary is not None and public_ads_meta is not None:
        ads_fields = {
            "dataset_version": ads_manifest.get("dataset_version"),
            "batch_id": ads_manifest.get("batch_id"),
            "rule_version": ads_manifest.get("rule_version"),
            "eval_version": public_ads_meta.get("eval_version"),
            "count": public_ads_meta.get("count"),
            "eval_sha256": files["public_ads_eval_jsonl"]["sha256"],
            "meta_sha256": files["public_ads_eval_meta"]["sha256"],
            "scope_boundary": {
                t: {
                    "scope": (public_ads_meta.get("scope_boundary") or {}).get(t, {}).get("scope"),
                    "truncated": (public_ads_meta.get("scope_boundary") or {}).get(t, {}).get("truncated"),
                }
                for t in PUBLIC_AD_ADS_TABLES
            },
        }
        versions["public_ads_eval_v1"] = ads_fields
        actual_eval_sha = files["public_ads_eval_jsonl"]["sha256"]
        if public_ads_meta.get("dataset_version") != ads_manifest.get("dataset_version"):
            ads_errors.append("public_ads_eval meta.dataset_version 与 ads_manifest 不一致")
        if public_ads_meta.get("batch_id") != ads_manifest.get("batch_id"):
            ads_errors.append("public_ads_eval meta.batch_id 与 ads_manifest 不一致")
        if public_ads_meta.get("rule_version") != ads_manifest.get("rule_version"):
            ads_errors.append("public_ads_eval meta.rule_version 与 ads_manifest 不一致")
        if public_ads_meta.get("sha256") != actual_eval_sha:
            ads_errors.append("public_ads_eval meta.sha256 与评测集实测 sha256 不一致")
        if (public_ads_meta.get("eval_jsonl") or {}).get("sha256") != actual_eval_sha:
            ads_errors.append("public_ads_eval meta.eval_jsonl.sha256 与评测集实测 sha256 不一致")
        if (public_ads_meta.get("eval_jsonl") or {}).get("bytes") not in (None, files["public_ads_eval_jsonl"]["bytes"]):
            ads_errors.append("public_ads_eval 字节数与 meta 不一致")
        if public_ads_meta.get("count") != len(public_ads_items):
            ads_errors.append("public_ads_eval meta.count 与评测集题数不一致")
        recorded_manifest_sha = (public_ads_meta.get("ads_manifest") or {}).get("sha256")
        if recorded_manifest_sha != files["ads_manifest"]["sha256"]:
            ads_errors.append("public_ads_eval meta.ads_manifest.sha256 与 ads_manifest.json 实测不一致")
        recorded_dict_sha = (public_ads_meta.get("ads_dictionary") or {}).get("sha256")
        if recorded_dict_sha != files["ads_dictionary"]["sha256"]:
            ads_errors.append("public_ads_eval meta.ads_dictionary.sha256 与 ads_dictionary.json 实测不一致")

        tables = {t.get("table"): t for t in ads_manifest.get("tables", []) if isinstance(t, dict)}
        dict_tables = ads_dictionary.get("tables") or {}
        meta_items = {x.get("id"): x for x in public_ads_meta.get("items", []) if isinstance(x, dict)}
        scope_boundary = public_ads_meta.get("scope_boundary") or {}
        for t in PUBLIC_AD_ADS_TABLES:
            if t not in tables:
                ads_errors.append(f"ads_manifest 缺少表 {t}")
                continue
            mt = tables[t]
            sb = scope_boundary.get(t) or {}
            for key in ("scope", "source_dataset", "truncated", "row_count", "dws_row_count"):
                expect = dict_tables.get(t, {}).get("source_dataset") if key == "source_dataset" else mt.get(key)
                if key == "truncated":
                    expect = bool(mt.get("truncated"))
                if sb.get(key) != expect:
                    ads_errors.append(f"public_ads_eval meta.scope_boundary.{t}.{key}={sb.get(key)!r} 与 ads_manifest 不一致")
        seen_ids: set[str] = set()
        for item in public_ads_items:
            iid = item.get("id")
            if iid in seen_ids:
                ads_errors.append(f"public_ads_eval id 重复: {iid}")
            seen_ids.add(iid)
            table = item.get("ads_table")
            if table not in PUBLIC_AD_ADS_TABLES or table not in tables:
                ads_errors.append(f"{iid}: ads_table 非法或不在 ads_manifest: {table!r}")
                continue
            mt = tables[table]
            for key in ("scope", "batch_id", "dataset_version", "rule_version"):
                if item.get(key) != mt.get(key):
                    ads_errors.append(f"{iid}: {key}={item.get(key)!r} 与 ads_manifest[{table}]={mt.get(key)!r} 不一致")
            expected_src = dict_tables.get(table, {}).get("source_dataset")
            if item.get("source_dataset") != expected_src:
                ads_errors.append(f"{iid}: source_dataset={item.get('source_dataset')!r} 与 ads_dictionary={expected_src!r} 不一致")
            mrow = meta_items.get(iid)
            if mrow is None:
                ads_errors.append(f"{iid}: public_ads_eval meta.items 缺少该题")
            else:
                for key in ("ads_table", "source_dataset", "scope", "truth"):
                    if canonical_json(mrow.get(key)) != canonical_json(item.get(key)):
                        ads_errors.append(f"{iid}: meta.items.{key} 与题目不一致")
        if set(meta_items) != seen_ids:
            ads_errors.append("public_ads_eval meta.items id 集合与评测集不一致")
    else:
        ads_errors.append("缺少 ads_manifest/ads_dictionary/public_ads_eval meta，无法校验 ADS 评测版本绑定")
    bindings.append(_node(
        "public_ads_eval_v1<->ads_manifest",
        "knowledge_assets/public_ads/public_ads_eval_v1.meta.json",
        "knowledge_assets/public_ads/ads_manifest.json + ads_dictionary.json",
        ads_errors, ads_fields,
    ))
    errors.extend(ads_errors)

    # -------- 5) 独立答题评测报告（若存在） ↔ public_eval_v1 --------
    ans_errors: list[str] = []
    ans_fields: dict = {"present": bool(p["independent_answer_report"].exists())}
    if answer_report is not None and public_eval_meta is not None:
        answer_recs = [r for r in answer_report if r.get("kind") == "answer"]
        canary_recs = [r for r in answer_report if r.get("kind") == "canary"]
        expected_by_id = {it.get("id"): it for it in public_eval_items}
        report_ids = {r.get("id") for r in answer_recs}
        ans_fields.update({
            "path": "eval_reports/public/independent_answer_eval_v1.jsonl",
            "sha256": files["independent_answer_report"]["sha256"],
            "answer_count": len(answer_recs),
            "canary_count": len(canary_recs),
            "eval_version": "public_finance_eval_v1",
            "eval_sha256": files["public_eval_jsonl"]["sha256"],
            "solver_model": answer_recs[0].get("solver_model") if answer_recs else None,
            "reviewer_model": answer_recs[0].get("reviewer_model") if answer_recs else None,
            "is_human_gold": False,
        })
        versions["independent_answer_eval_v1"] = ans_fields
        if len(answer_recs) != public_eval_meta.get("count"):
            ans_errors.append(f"独立答题报告 answer 记录数 {len(answer_recs)} 与公开 51 题 meta.count 不一致")
        if report_ids != set(expected_by_id):
            missing = sorted(set(expected_by_id) - report_ids)[:5]
            extra = sorted(report_ids - set(expected_by_id))[:5]
            ans_errors.append(f"独立答题报告题号与固定评测集不一致 missing={missing} extra={extra}")
        if len(canary_recs) != 2:
            ans_errors.append(f"独立答题报告 canary 应为 2 条，实际 {len(canary_recs)}")
        for rec in answer_recs:
            iid = rec.get("id")
            item = expected_by_id.get(iid)
            if not item:
                continue
            payload = {"question": str(item.get("question", "")),
                       "source_records": item.get("source_records") or []}
            expected_hash = _sha256_bytes(
                json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
            )
            if rec.get("solver_input_hash") != expected_hash:
                ans_errors.append(f"{iid}: solver_input_hash 与固定评测集当前内容不一致")
            if rec.get("source_dataset") != item.get("source_dataset"):
                ans_errors.append(f"{iid}: 报告 source_dataset 与固定评测集不一致")
            if rec.get("query_type") != item.get("query_type"):
                ans_errors.append(f"{iid}: 报告 query_type 与固定评测集不一致")
        if answer_recs and answer_recs[0].get("solver_model") == answer_recs[0].get("reviewer_model"):
            ans_errors.append("独立答题报告 solver 与 reviewer 模型相同（违背独立评测约束）")
        if any(r.get("is_human_gold") for r in answer_recs):
            ans_errors.append("独立答题报告不应标记为人工金标 is_human_gold=true")
    elif answer_report is None and p["independent_answer_report"].exists():
        ans_errors.append("独立答题报告解析失败")
    bindings.append(_node(
        "independent_answer_eval_v1<->public_eval_v1",
        "eval_reports/public/independent_answer_eval_v1.jsonl",
        "knowledge_assets/public_eval/public_finance_eval_v1.jsonl",
        ans_errors, ans_fields,
    ))
    errors.extend(ans_errors)

    report = {
        "schema_version": SCHEMA_VERSION,
        "ok": not errors,
        "checked_at": _utc_now(),
        "versions": versions,
        "bindings": bindings,
        "files": files,
        "errors": errors,
    }
    if write_report:
        rd = Path(report_dir) if report_dir else REPORT_DIR
        rd.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        report_path = rd / f"eval_version_check_{ts}.json"
        report["report_path"] = str(report_path)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="评测版本绑定校验（只读，不连 MySQL/不调 LLM）")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出完整报告")
    parser.add_argument("--no-write", action="store_true", help="不写入 eval_reports/public_ads/eval_version_check_*.json")
    parser.add_argument("--report-dir", default=str(REPORT_DIR), help="版本校验报告目录")
    args = parser.parse_args(argv)

    report = run_version_check(report_dir=Path(args.report_dir), write_report=not args.no_write)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        status = "PASS" if report["ok"] else "FAIL"
        print(f"[check_eval_versions] {status}  绑定项={len(report['bindings'])}  错误={len(report['errors'])}")
        for b in report["bindings"]:
            print(f"  - {'OK ' if b['ok'] else 'FAIL'} {b['name']}")
            for e in b["errors"][:10]:
                print(f"      ! {e}")
        if report.get("report_path"):
            print(f"report={report['report_path']}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
