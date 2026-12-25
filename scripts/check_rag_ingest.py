#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""RAG 内容增长边界校验脚本（不连接数据库、不调模型）。

用法：
  python scripts/check_rag_ingest.py
  python scripts/check_rag_ingest.py --json
  python scripts/check_rag_ingest.py --snapshot-out data/rag_snapshot.json
  python scripts/check_rag_ingest.py --prev-snapshot data/rag_snapshot.json

功能：
  1. 校验当前 rag_corpus.CORPUS 每个知识块是否符合 rag_policy（来源白名单/长度/无明细字段）；
  2. 可选导出当前语料快照；
  3. 可选与旧快照 diff，按受影响 topic 映射到 eval_retrieval.CASES，指出需要重跑的检索评测题；
  4. 有违规时返回非零退出码。
"""
from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import rag_policy  # noqa: E402
from rag_corpus import CORPUS  # noqa: E402

EVAL_RETRIEVAL_PATH = ROOT / "evals" / "eval_retrieval.py"


def load_eval_cases(path: Path = EVAL_RETRIEVAL_PATH) -> list[tuple]:
    """用 AST 读取 eval_retrieval.py 的 CASES，不执行该模块（避免触发 graph/embedding 导入）。"""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "CASES" for t in node.targets
        ):
            try:
                value = ast.literal_eval(node.value)
            except Exception:
                return []
            return [(q, list(w)) for q, w in value]
    return []


def main() -> int:
    parser = argparse.ArgumentParser(description="校验 RAG 语料内容增长边界")
    parser.add_argument("--json", action="store_true", help="输出 JSON 报告")
    parser.add_argument("--snapshot-out", default="", help="把当前语料快照写入该 JSON 文件")
    parser.add_argument("--prev-snapshot", default="", help="与旧快照 diff，输出受影响的 topic 与评测题")
    args = parser.parse_args()

    report = rag_policy.validate_corpus(CORPUS)
    snapshot = rag_policy.snapshot_corpus(CORPUS)

    diff = None
    matched_cases: list[tuple] = []
    if args.prev_snapshot:
        prev_path = Path(args.prev_snapshot)
        if not prev_path.exists():
            print(f"[check_rag_ingest] 旧快照不存在: {prev_path}", file=sys.stderr)
            return 2
        prev = json.loads(prev_path.read_text(encoding="utf-8"))
        diff = rag_policy.diff_snapshots(prev, snapshot)
        if diff["trigger_retrieval_eval"]:
            matched_cases = rag_policy.affected_eval_cases(
                diff["affected_topics"], load_eval_cases()
            )

    if args.snapshot_out:
        out = Path(args.snapshot_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(snapshot, ensure_ascii=False, indent=1), encoding="utf-8")

    if args.json:
        print(json.dumps({
            "report": report,
            "diff": diff,
            "affected_eval_cases": [{"question": q, "topics": w} for q, w in matched_cases],
        }, ensure_ascii=False, indent=2))
    else:
        status = "PASS" if report["ok"] else "FAIL"
        print(f"[check_rag_ingest] {status}  policy={report['policy_version']}  chunks={report['count']}")
        print(f"- 领域分布: {report['per_domain']}")
        print(f"- 来源分布: {report['per_source']}")
        if report["violations"]:
            print(f"- 违规 {len(report['violations'])} 项:")
            for v in report["violations"][:20]:
                print(f"  ! [{v['index']}] {v['source']} / {v['topic']}: {'; '.join(v['errors'])}")
        if diff is not None:
            print(f"- 语料变化: 新增 {diff['added']} / 移除 {diff['removed']}，"
                  f"受影响 topic={diff['affected_topics']}，"
                  f"需重跑检索评测={diff['trigger_retrieval_eval']}")
            if matched_cases:
                print(f"- 受影响检索评测题 {len(matched_cases)} 道（建议重跑 python eval_retrieval.py）:")
                for q, wants in matched_cases:
                    print(f"  * {q}  <{', '.join(wants)}>")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
