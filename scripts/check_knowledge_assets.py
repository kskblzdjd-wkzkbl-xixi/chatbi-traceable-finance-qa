#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""知识资产指纹与版本同步校验（97 计划 04/13 的版本同步机制）。

校验对象（全部为仓库内确定性资产，不读 MySQL、不调模型）：
  - knowledge_assets/dim_metric_alias.json：科目别名资产 sha256 + 41/59/人工确认统计
  - knowledge_assets/public_eval/public_finance_eval_v1.jsonl：固定评测集 sha256 + 题数 + dataset_version
  - knowledge_assets/sql_slice/demo_slice_v1.json：演示切片 batch_id / rule_version / eval_ref_version / 行数
  - rag_corpus.CORPUS：知识块数 + 内容指纹 + 策略校验结果

用法：
  python scripts/check_knowledge_assets.py            # 校验，发现漂移退出码 1
  python scripts/check_knowledge_assets.py --json
  python scripts/check_knowledge_assets.py --update   # 资产显式变更后更新指纹清单
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_MANIFEST = ROOT / "knowledge_assets" / "asset_manifest.json"
SCHEMA_VERSION = "asset-manifest-v1"

ALIAS_PATH = "knowledge_assets/dim_metric_alias.json"
EVAL_PATH = "knowledge_assets/public_eval/public_finance_eval_v1.jsonl"
EVAL_META_PATH = "knowledge_assets/public_eval/public_finance_eval_v1.meta.json"
SLICE_MANIFEST_PATH = "knowledge_assets/sql_slice/demo_slice_v1.json"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _file_info(rel: str) -> dict:
    p = ROOT / rel
    data = p.read_bytes()
    return {"path": rel, "sha256": _sha256_bytes(data), "bytes": len(data)}


def compute_manifest() -> dict:
    import metric_alias
    import rag_policy
    from rag_corpus import CORPUS

    assets: dict[str, dict] = {}

    alias = _file_info(ALIAS_PATH)
    alias["stats"] = metric_alias.stats()
    assets["metric_alias"] = alias

    ev = _file_info(EVAL_PATH)
    ev["lines"] = (ROOT / EVAL_PATH).read_text(encoding="utf-8").count("\n")
    meta = json.loads((ROOT / EVAL_META_PATH).read_text(encoding="utf-8"))
    ev["dataset_version"] = meta.get("dataset_version", "")
    ev["meta_sha256"] = _file_info(EVAL_META_PATH)["sha256"]
    assets["public_eval_v1"] = ev

    sl = _file_info(SLICE_MANIFEST_PATH)
    slice_m = json.loads((ROOT / SLICE_MANIFEST_PATH).read_text(encoding="utf-8"))
    for k in ("batch_id", "rule_version", "eval_ref_version", "row_counts", "reconciliation_ok"):
        sl[k] = slice_m.get(k)
    assets["sql_slice_demo_v1"] = sl

    corpus_hash = _sha256_bytes("".join(c.get("text", "") for c in CORPUS).encode("utf-8"))
    report = rag_policy.validate_corpus(CORPUS)
    assets["rag_corpus"] = {
        "count": len(CORPUS),
        "content_hash": corpus_hash,
        "policy_version": rag_policy.POLICY_VERSION,
        "policy_ok": report["ok"],
        "per_domain": report["per_domain"],
    }

    return {"schema_version": SCHEMA_VERSION, "assets": assets}


def diff_manifest(expected: dict, actual: dict) -> list[dict]:
    """逐资产逐字段比较，返回差异明细。"""
    diffs = []
    exp_assets = (expected or {}).get("assets", {})
    act_assets = (actual or {}).get("assets", {})
    for name in sorted(set(exp_assets) | set(act_assets)):
        e = exp_assets.get(name)
        a = act_assets.get(name)
        if e is None:
            diffs.append({"asset": name, "field": "*", "expected": None, "actual": a})
            continue
        if a is None:
            diffs.append({"asset": name, "field": "*", "expected": e, "actual": None})
            continue
        for field in sorted(set(e) | set(a)):
            if e.get(field) != a.get(field):
                diffs.append({"asset": name, "field": field,
                              "expected": e.get(field), "actual": a.get(field)})
    return diffs


def main() -> int:
    parser = argparse.ArgumentParser(description="校验知识资产指纹与版本同步")
    parser.add_argument("--manifest", default=str(DEFAULT_MANIFEST))
    parser.add_argument("--update", action="store_true", help="写入/更新指纹清单")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    manifest_path = Path(args.manifest)
    actual = compute_manifest()

    if args.update:
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(json.dumps(actual, ensure_ascii=False, indent=2), encoding="utf-8")

    if not manifest_path.exists():
        report = {"ok": False, "error": f"manifest 不存在: {manifest_path}",
                  "manifest": str(manifest_path), "diffs": []}
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print(f"[check_knowledge_assets] FAIL  缺少指纹清单 {manifest_path}（先 --update 生成）")
        return 1

    stored = json.loads(manifest_path.read_text(encoding="utf-8"))
    diffs = diff_manifest(stored, actual)
    ok = not diffs and stored.get("schema_version") == SCHEMA_VERSION
    report = {"ok": ok, "manifest": str(manifest_path), "schema_version": SCHEMA_VERSION,
              "assets": sorted(actual["assets"]), "diffs": diffs}

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        if args.update:
            print(f"[check_knowledge_assets] 已更新指纹清单: {manifest_path}")
        print(f"[check_knowledge_assets] {'PASS' if ok else 'FAIL'}  {manifest_path}")
        for name, info in actual["assets"].items():
            print(f"  - {name}: sha256={info.get('sha256', info.get('content_hash', '-'))[:16]} "
                  f"count={info.get('lines', info.get('count', info.get('stats', {}).get('total_candidates', '-')))}")
        if diffs:
            print(f"- 漂移 {len(diffs)} 处（资产已变更，请确认后 --update 或回退）:")
            for d in diffs[:20]:
                print(f"  ! {d['asset']}.{d['field']}: 清单={str(d['expected'])[:80]} 实测={str(d['actual'])[:80]}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
