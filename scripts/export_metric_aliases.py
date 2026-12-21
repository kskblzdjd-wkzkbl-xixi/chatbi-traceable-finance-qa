#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把全量公开数据审计生成的科目别名候选导出到仓库 data/dim_metric_alias.json。

只导出小体积元数据（候选清单/映射状态/来源），不包含原始数据。
candidate_manual_review 必须人工确认后才能进入正式口径。
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_SOURCE = Path(r"C:\Users\26647\Desktop\chatbi_public_data\derived\full_audit\dim_metric_alias_candidates.json")
ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = ROOT / "knowledge_assets" / "dim_metric_alias.json"


def main() -> int:
    parser = argparse.ArgumentParser(description="导出 dim_metric_alias 科目别名候选到仓库")
    parser.add_argument("--source", default=str(DEFAULT_SOURCE))
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    args = parser.parse_args()

    src = Path(args.source)
    data = json.loads(src.read_text(encoding="utf-8"))
    payload = {
        "schema_version": "dim_metric_alias_v1",
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "source_rules_version": data.get("rules_version", ""),
        "note": "mapped_seed 为种子映射；candidate_manual_review 需人工确认后才能进入正式口径，未确认不得标金标",
        "total_candidates": data.get("total_candidates", len(data.get("items", []))),
        "mapped_seed": data.get("mapped_seed", 0),
        "candidate_manual_review": data.get("candidate_manual_review", 0),
        "items": data.get("items", []),
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已导出 {len(payload['items'])} 条别名候选 -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
