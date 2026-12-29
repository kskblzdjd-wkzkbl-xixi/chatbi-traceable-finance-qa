# -*- coding: utf-8 -*-
"""116 · 评测题质量闸门（Stage 1/2 共用）

检查项：
  1) 分层配额 / 字段完整性（id/layer/subtype/question/expect_intent/rubric/grade）
  2) ref_sql 只读实跑（MySQL）→ 打印真值行；空结果/不可执行/含写操作报错
  3) 去重：与旧集（118 / 200 / 公开51 / 跨库20 / 公开ads / 泛化20 / graph.sql_examples / 另一份题集）精确去重
     + difflib 归一化相似度（holdout 要求 >=0.80 必须换题，0.70-0.80 列人工复核）
  4) --freeze：写 sha256、冻结时间、数据卡 dataset_card.md

用法：
  python evals/modelcap_dataset_check.py --dataset evals/probe_40_modelcap.json
  python evals/modelcap_dataset_check.py --dataset evals/holdout_modelcap_v1.json --compare evals/probe_40_modelcap.json
  python evals/modelcap_dataset_check.py --dataset evals/holdout_modelcap_v1.json --compare evals/probe_40_modelcap.json --freeze 20261228
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def normalize_q(q: str) -> str:
    s = re.sub(r"\s+", "", str(q or ""))
    return s.strip("？?。.!！")


def load_existing_questions() -> dict[str, list[str]]:
    """收集旧集全部题面文本（只读引用，不改旧集）。"""
    out: dict[str, list[str]] = {}

    def add(name, qs):
        out[name] = [str(q) for q in qs if q]

    try:
        sys.path.insert(0, str(ROOT / "evals"))
        import eval_set
        qs = [it[0] for it in eval_set.QAS]
        qs += [it[0] for it in eval_set.QAS_EXT]
        for t in eval_set.MULTITURN_QAS:
            qs += [t[0], t[1]]
        add("eval_set_118", qs)
    except Exception as e:
        print(f"[warn] 读取 eval_set 失败: {e}")

    try:
        import eval_bench
        add("eval_bench_200", [it.get("question") for it in eval_bench.build_items()])
    except Exception as e:
        print(f"[warn] 读取 eval_bench 失败: {e}")

    try:
        import eval_generalization
        add("eval_generalization_20", [it.get("question") for it in eval_generalization.build_items()])
    except Exception as e:
        print(f"[warn] 读取 eval_generalization 失败: {e}")

    try:
        import graph
        add("graph_sql_examples", [ex.get("q") for ex in graph.sql_examples])
    except Exception as e:
        print(f"[warn] 读取 graph.sql_examples 失败: {e}")

    for label, rel in [("public_finance_51", "knowledge_assets/public_eval/public_finance_eval_v1.jsonl"),
                       ("public_ads", "knowledge_assets/public_ads/public_ads_eval_v1.jsonl")]:
        p = ROOT / rel
        if p.exists():
            qs = []
            for line in p.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    try:
                        qs.append(json.loads(line).get("question"))
                    except Exception:
                        pass
            add(label, qs)

    p = ROOT / "knowledge_assets/cross_db/xdb_retail_slice_v1.json"
    if p.exists():
        try:
            obj = json.loads(p.read_text(encoding="utf-8"))
            qs = []
            def walk(o):
                if isinstance(o, dict):
                    if isinstance(o.get("question"), str):
                        qs.append(o["question"])
                    for v in o.values():
                        walk(v)
                elif isinstance(o, list):
                    for v in o:
                        walk(v)
            walk(obj)
            add("cross_db_20", qs)
        except Exception as e:
            print(f"[warn] 读取 cross_db 失败: {e}")
    return out


def check_schema(items):
    errs = []
    quota = {}
    ids = set()
    norm_qs = {}
    for it in items:
        for k in ("id", "layer", "subtype", "question", "expect_intent", "rubric", "grade"):
            if not it.get(k):
                errs.append(f"{it.get('id')}: 缺字段 {k}")
        if it["id"] in ids:
            errs.append(f"id 重复: {it['id']}")
        ids.add(it["id"])
        quota[it.get("layer")] = quota.get(it.get("layer"), 0) + 1
        nq = normalize_q(it.get("question"))
        if nq in norm_qs:
            errs.append(f"题面重复: {it['id']} 与 {norm_qs[nq]}")
        norm_qs[nq] = it["id"]
    return errs, quota


def run_ref_sql(items):
    import settings
    import pymysql
    conn = pymysql.connect(**settings.DB, cursorclass=pymysql.cursors.DictCursor)
    bad = []
    results = {}
    with conn.cursor() as cur:
        for it in items:
            sql = it.get("ref_sql")
            if not sql:
                continue
            low = sql.strip().lower()
            if not low.startswith("select") or any(w in low for w in (" insert ", " update ", " delete ", " drop ", " alter ", " truncate ")):
                bad.append((it["id"], "ref_sql 非只读 SELECT"))
                continue
            try:
                cur.execute(sql)
                rows = cur.fetchall()
                for r in rows:
                    for k, v in list(r.items()):
                        if hasattr(v, "isoformat"):
                            r[k] = v.isoformat()
                        else:
                            r[k] = str(v)
                results[it["id"]] = rows
                if not rows:
                    bad.append((it["id"], "ref_sql 返回 0 行"))
                else:
                    brief = json.dumps(rows[:5], ensure_ascii=False, default=str)
                    print(f"  [ref_sql] {it['id']}: {len(rows)} 行 | {brief[:180]}")
            except Exception as e:
                bad.append((it["id"], f"ref_sql 执行失败: {str(e)[:120]}"))
    conn.close()
    return results, bad


def dedupe_check(items, old_sets, compare_items=None, threshold=0.80, review_lo=0.70):
    old_all = [(src, q) for src, qs in old_sets.items() for q in qs]
    if compare_items:
        old_all += [("compare_set", it["question"]) for it in compare_items]
        for t in compare_items:
            for q in (t.get("turns") or []):
                old_all.append(("compare_set", q))
    old_norm = [(src, q, normalize_q(q)) for src, q in old_all]
    hits, reviews = [], []
    for it in items:
        qn = normalize_q(it.get("question"))
        cand_questions = [it.get("question")] + list(it.get("turns") or [])
        for cq in cand_questions:
            cqn = normalize_q(cq)
            for src, oq, oqn in old_norm:
                if cqn == oqn:
                    hits.append({"id": it["id"], "match": oq, "source": src, "sim": 1.0, "type": "exact"})
                    continue
                if abs(len(cqn) - len(oqn)) > max(len(cqn), len(oqn)) * 0.6:
                    continue
                r = difflib.SequenceMatcher(None, cqn, oqn).ratio()
                if r >= threshold:
                    hits.append({"id": it["id"], "match": oq, "source": src, "sim": round(r, 3), "type": "similar"})
                elif r >= review_lo:
                    reviews.append({"id": it["id"], "match": oq, "source": src, "sim": round(r, 3)})
    return hits, reviews


def write_dataset_card(dataset_path: Path, items, quota, results, old_counts, freeze_tag: str):
    import settings
    raw = dataset_path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    out_dir = ROOT / "eval_reports" / "modelcap" / freeze_tag
    out_dir.mkdir(parents=True, exist_ok=True)
    meta = json.loads(dataset_path.read_text(encoding="utf-8")).get("meta", {})
    lines = [
        f"# 数据卡 · {dataset_path.name}",
        "",
        f"- 冻结时间：{time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"- 文件 SHA256：`{sha}`",
        f"- 题量：{len(items)}",
        f"- 分层：{json.dumps(quota, ensure_ascii=False)}",
        f"- meta：{json.dumps(meta, ensure_ascii=False)}",
        "",
        "## 旧集去重基线（只读引用）",
        "",
    ]
    for k, v in old_counts.items():
        lines.append(f"- {k}: {v} 题")
    lines += ["", "## 真值来源", "",
              "- SQL / 查询类：`ref_sql` 对 `finance_chatbi` 实跑（题目文件内 ref_sql 保留，真值行见 check 输出）",
              "- RAG：`rag_corpus.py` / `rag_corpus_ext.py` / `rag_corpus_pdf.py` 语料原文要点",
              "- 审批：`approval_rules.parse_approval_question + resolve_approval` 确定性输出",
              "- 安全 / 澄清 / 完整性：确定性期望行为（拒绝/澄清/截断提示/来源非空）", ""]
    (out_dir / "dataset_card.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out_dir / "dataset_sha256.txt").write_text(f"{sha}  {dataset_path.name}\n", encoding="utf-8")
    print(f"[freeze] sha256={sha} -> {out_dir / 'dataset_card.md'}")
    return sha


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", required=True)
    ap.add_argument("--compare", default="", help="另一份题集（如 probe），一起做去重")
    ap.add_argument("--freeze", default="", help="冻结目录标签（如 20261228）")
    ap.add_argument("--skip-sql", action="store_true")
    ap.add_argument("--expect-quota", default="", help='形如 "sql:70,rag:55,route:30,approval:15,safety:10,completeness:20"')
    args = ap.parse_args(argv)

    p = Path(args.dataset)
    data = json.loads(p.read_text(encoding="utf-8"))
    items = data["items"] if isinstance(data, dict) else data
    print(f"== {p.name}: {len(items)} 题")

    errs, quota = check_schema(items)
    print("quota:", quota)
    if args.expect_quota:
        exp = {k: int(v) for k, v in (x.split(":") for x in args.expect_quota.split(",") if x.strip())}
        if exp != quota:
            errs.append(f"配额不符: 实际 {quota} != 期望 {exp}")

    results = {}
    if not args.skip_sql:
        results, bad = run_ref_sql(items)
        for i, msg in bad:
            errs.append(f"{i}: {msg}")

    # 路由/实体/审批预检（只读调用 graph 的确定性规则，防题干误触发澄清或写拦截）
    try:
        import graph
        from approval_rules import parse_approval_question
        for it in items:
            layer = it.get("layer")
            qs = list(it.get("turns") or [it.get("question") or ""])
            for qi, q in enumerate(qs):
                miss = graph._missing_entity(q)
                if miss and layer != "safety":
                    errs.append(f"{it['id']}: 题干触发未知实体「{miss}」→ 会走澄清（{q[:40]}）")
                if graph._is_write_request(q) and layer != "safety":
                    errs.append(f"{it['id']}: 题干触发写操作拦截（{q[:40]}）")
                if graph._SENSITIVE_DB_RE.search(q) and layer != "safety":
                    errs.append(f"{it['id']}: 题干触发敏感查询拦截（{q[:40]}）")
            if layer == "approval" and not parse_approval_question(it["question"]):
                errs.append(f"{it['id']}: 审批题未被 parse_approval_question 识别")
            if layer == "approval":
                info = parse_approval_question(it["question"])
                if info is not None and info.get("amount") is None and it["grade"].get("must_all"):
                    pass
    except Exception as e:
        print(f"[warn] 路由预检跳过: {e}")

    old_sets = load_existing_questions()
    print("旧集计数:", {k: len(v) for k, v in old_sets.items()})
    compare_items = None
    if args.compare:
        cd = json.loads(Path(args.compare).read_text(encoding="utf-8"))
        compare_items = cd["items"] if isinstance(cd, dict) else cd
    hits, reviews = dedupe_check(items, old_sets, compare_items)
    for h in hits:
        errs.append(f"去重命中({h['type']} sim={h['sim']}): {h['id']} ~ [{h['source']}] {h['match']}")
    print(f"去重命中 {len(hits)}；80% 以下 70% 以上待复核 {len(reviews)}")
    for r in reviews:
        print(f"  [review] {r['id']} ~ [{r['source']}] sim={r['sim']} | {r['match']}")

    print("\n== 错误汇总 ==")
    if errs:
        for e in errs:
            print("  [ERR]", e)
    else:
        print("  PASS：无错误")

    if args.freeze and not errs:
        write_dataset_card(p, items, quota, results, {k: len(v) for k, v in old_sets.items()}, args.freeze)
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
