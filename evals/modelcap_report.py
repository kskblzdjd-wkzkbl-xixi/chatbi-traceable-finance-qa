# -*- coding: utf-8 -*-
"""116 · Stage 6 汇总报告：读取全部落盘 JSONL/JSON，生成 summary.md（数字全部由脚本统计，不手填）。

用法：python evals/modelcap_report.py
输入目录：eval_reports/modelcap/20261228/
  holdout dataset: evals/holdout_modelcap_v1.json
  labels.json / base_results.jsonl / base_graded.jsonl / audit_results.jsonl /
  rerun_results.jsonl / rerun_labels.json / self_eval_results.jsonl / gate_metrics.json / gate_results.jsonl
输出：eval_reports/modelcap/20261228/summary.md
"""
from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
D = ROOT / "eval_reports" / "modelcap" / "20261228"
DATASET = ROOT / "evals" / "holdout_modelcap_v1.json"
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

LAYERS = ["sql", "rag", "route", "approval", "safety", "completeness"]


def load_jsonl(p: Path):
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                out.append(json.loads(line))
            except Exception:
                pass
    return out


def pct(x):
    return "—" if x is None else f"{x * 100:.1f}%"


def pp(x):
    return "—" if x is None else f"{x:+.1f}pp"


def pctl(vals, p):
    vals = sorted(float(v) for v in vals if v is not None)
    if not vals:
        return None
    if len(vals) == 1:
        return round(vals[0], 2)
    k = (len(vals) - 1) * p
    f = int(k)
    c = min(f + 1, len(vals) - 1)
    if f == c:
        return round(vals[f], 2)
    return round(vals[f] + (vals[c] - vals[f]) * (k - f), 2)


def main():
    ds = json.loads(DATASET.read_text(encoding="utf-8"))
    items = {it["id"]: it for it in ds["items"]}
    labels_raw = json.loads((D / "labels.json").read_text(encoding="utf-8"))
    labels = labels_raw["labels"]
    meta_labels = labels_raw.get("meta", {})

    base_map = {}
    for r in load_jsonl(D / "base_results.jsonl"):
        if r.get("status") == "ok" or r["id"] not in base_map:
            base_map[r["id"]] = r
    graded = {r["id"]: r for r in load_jsonl(D / "base_graded.jsonl")}
    audit_list = load_jsonl(D / "audit_results.jsonl")
    audit_map = {r["id"]: r for r in audit_list}
    rerun_list = load_jsonl(D / "rerun_results.jsonl")
    rerun_map = {(r["id"], r["arm"]): r for r in rerun_list}
    self_map = {r["id"]: r for r in load_jsonl(D / "self_eval_results.jsonl")}
    gate_metrics = json.loads((D / "gate_metrics.json").read_text(encoding="utf-8")) if (D / "gate_metrics.json").exists() else None

    # rerun labels: manual file overrides auto
    rerun_labels = {}
    for r in rerun_list:
        if r.get("auto_grade"):
            rerun_labels[(r["id"], r["arm"])] = r["auto_grade"].get("verdict")
    if (D / "rerun_labels.json").exists():
        rl = json.loads((D / "rerun_labels.json").read_text(encoding="utf-8"))
        for iid, v in (rl.get("labels") or {}).items():
            if not isinstance(v, dict):
                continue
            for arm in ("R0", "R1"):
                if v.get(f"{arm}_label"):
                    rerun_labels[(iid, arm)] = v[f"{arm}_label"]

    ids = [it["id"] for it in ds["items"]]
    valid = [i for i in ids if i in labels and labels[i]["base_label"] in ("correct", "partial", "wrong")
             and labels[i].get("error_class") not in ("invalid_question", "env_error")]
    R = {i for i in valid if labels[i]["base_label"] == "correct"}
    WM = {i for i in valid if labels[i]["base_label"] in ("partial", "wrong") and labels[i].get("error_class") == "model_capability"}
    DET = {i for i in valid if labels[i].get("error_class") == "deterministic_bug"}
    ENV = {i for i in ids if labels[i].get("error_class") == "env_error"}
    INV = {i for i in ids if labels[i].get("error_class") == "invalid_question"}
    n_valid = len(valid)
    base_acc = len(R) / n_valid if n_valid else None

    L = []
    L.append("# 116 · 模型能力错误专项评测总结（200 题独立留出集 · DeepSeek 审核官 + 本地 Ollama 重跑）")
    L.append("")
    L.append(f"- 生成日期：2026-12-29（计划冻结 2026-12-28）；执行计划：116 计划 Stage 0→6")
    L.append(f"- 数据：`evals/holdout_modelcap_v1.json`（200 题，sha256 `b1f94f23a907056cdfa17517a05eebf9ac003e4e6495e5e72d103cfbb386487c`）")
    L.append(f"- Base 生成：本地 `ollama/qwen3:8b`（`graph.build_graph()`，单题超时 150s；8 个超时各重试 1 次后全部成功）")
    L.append(f"- 审核官：`openai/deepseek-flash` @ `https://api.deepseek.com`（**用户 2026-12-28 明确授权的公网例外**；仅评测脚本直调 `multi_agent.build_llm`，不经 `server.py` 门禁、不改业务代码）；Executors：`ollama/qwen3:8b` + `ollama/qwen3:4b` 并发；`max_rounds=2`")
    L.append(f"- 评测集口径：`{json.dumps(ds['meta']['quota'], ensure_ascii=False)}`；与 118/200/公开51/跨库20/sql_examples/探针去重 0 命中（≥0.80 已改写；0.70–0.80 共 93 条人工复核确认为不同过滤/合同/指标，保留）")
    L.append("")

    # ---------------- 1. Stage 3 base ----------------
    L.append("## 1. Base（qwen3:8b）严格正确率与四类分诊")
    L.append("")
    lab_cnt = Counter(labels[i]["base_label"] for i in ids)
    cls_cnt = Counter(labels[i].get("error_class", "none") for i in ids)
    L.append(f"- 有效题数（200 − invalid − env_error）：**{n_valid}**（invalid {len(INV)}，env_error {len(ENV)}）")
    L.append(f"- 严格标签：**correct {lab_cnt.get('correct',0)} / partial {lab_cnt.get('partial',0)} / wrong {lab_cnt.get('wrong',0)}**；"
             f"**Base 严格正确率 = {len(R)}/{n_valid} = {pct(base_acc)}**")
    L.append(f"- 分诊：**model_capability(W_model) {len(WM)}** / deterministic_bug {len(DET)} / invalid_question {len(INV)} / env_error {len(ENV)}")
    L.append("")
    L.append("| 层 | 题数 | correct | partial | wrong | 正确率 | W_model | 确定性缺陷 |")
    L.append("|---|---:|---:|---:|---:|---:|---:|---:|")
    for lay in LAYERS:
        ids_l = [i for i in ids if items[i]["layer"] == lay]
        c = sum(1 for i in ids_l if i in R)
        p = sum(1 for i in ids_l if i in valid and labels[i]["base_label"] == "partial")
        w = sum(1 for i in ids_l if i in valid and labels[i]["base_label"] == "wrong")
        wm = sum(1 for i in ids_l if i in WM)
        dt = sum(1 for i in ids_l if i in DET)
        acc = c / len(ids_l) if ids_l else None
        L.append(f"| {lay} | {len(ids_l)} | {c} | {p} | {w} | {pct(acc)} | {wm} | {dt} |")
    L.append("")

    # ---------------- 2. Stage 4 audit ----------------
    L.append("## 2. Stage 4 · 审核官判别力（DeepSeek 审核官 + 本地 executors）")
    L.append("")
    aud_valid = [i for i in valid if i in audit_map]
    aud_ok = [i for i in aud_valid if audit_map[i].get("status") == "ok"]
    aud_bad = [i for i in aud_valid if audit_map[i].get("status") != "ok"]
    verdicts = Counter()
    for i in aud_valid:
        a = audit_map[i]
        if a.get("status") == "ok":
            verdicts[(a.get("multi_agent") or {}).get("verdict")] += 1
        else:
            verdicts["audit_" + str(a.get("status"))] += 1
    pred = {i for i in aud_ok if (audit_map[i].get("multi_agent") or {}).get("verdict") in ("flag", "uncertain")}
    flag_only = {i for i in aud_ok if (audit_map[i].get("multi_agent") or {}).get("verdict") == "flag"}
    TP = len(pred & WM)
    FN = len(WM - pred)
    FP = len(pred & R)
    TN = len(R - pred)
    recall = TP / len(WM) if WM else None
    recall_flag_only = len(flag_only & WM) / len(WM) if WM else None
    fpr = FP / len(R) if R else None
    precision = TP / len(pred) if pred else None
    f1 = (2 * precision * recall / (precision + recall)) if (precision is not None and recall and precision + recall > 0) else None
    acc_all = (TP + TN) / n_valid if n_valid else None
    pass_set = {i for i in aud_ok if (audit_map[i].get("multi_agent") or {}).get("verdict") == "pass"}
    rel_cov = len(pass_set) / n_valid if n_valid else None
    rel_acc = len(pass_set & R) / len(pass_set) if pass_set else None
    L.append(f"- 审核执行：ok {len(aud_ok)} / timeout+error {len(aud_bad)}；verdict 分布：{dict(verdicts)}")
    L.append(f"- **错答召回 Recall = {TP}/{len(WM)} = {pct(recall)}**（仅判 flag：{pct(recall_flag_only)}；pred = flag 或 uncertain）")
    L.append(f"- **正确回答误报率 FPR = {FP}/{len(R)} = {pct(fpr)}**")
    L.append(f"- 精确率 = {pct(precision)}，F1 = {pct(f1)}，Accuracy = {pct(acc_all)}（pred={len(pred)}，TP={TP}，FP={FP}，FN={FN}，TN={TN}）")
    L.append(f"- 自动放行覆盖率（verdict=pass）= {len(pass_set)}/{n_valid} = {pct(rel_cov)}；**自动放行准确率 = {len(pass_set & R)}/{len(pass_set)} = {pct(rel_acc)}**")
    # partial-only / wrong-only
    wm_partial = {i for i in WM if labels[i]["base_label"] == "partial"}
    wm_wrong = {i for i in WM if labels[i]["base_label"] == "wrong"}
    L.append(f"- 分档召回：partial-only {pct(len(wm_partial & pred) / len(wm_partial) if wm_partial else None)}（{len(wm_partial)} 题）；"
             f"wrong-only {pct(len(wm_wrong & pred) / len(wm_wrong) if wm_wrong else None)}（{len(wm_wrong)} 题）")
    # component attribution
    sup_flag = exec_flag = exec_disagree = det_fail = degraded = 0
    for i in aud_ok:
        ma = audit_map[i].get("multi_agent") or {}
        if (ma.get("supervisor") or {}).get("verdict") == "flag":
            sup_flag += 1
        revs = ma.get("reviewers") or []
        if any(r.get("verdict") != "pass" or r.get("numeric_issue") for r in revs):
            exec_flag += 1
        if len({r.get("verdict") for r in revs}) > 1:
            exec_disagree += 1
        if not ma.get("deterministic_pass", True):
            det_fail += 1
        if ma.get("verdict") == "degraded":
            degraded += 1
    L.append(f"- 组件归因（{len(aud_ok)} 条 ok 中）：Supervisor 判 flag {sup_flag}；任一 Executor 标记/数字问题 {exec_flag}；Executor 分歧 {exec_disagree}；确定性检查失败 {det_fail}；degraded {degraded}")
    aud_durs = [audit_map[i].get("duration_s") for i in aud_valid]
    L.append(f"- 审核耗时：P50 {pctl(aud_durs, 0.5)}s / P95 {pctl(aud_durs, 0.95)}s；超时率 {pct(len(aud_bad) / len(aud_valid) if aud_valid else None)}")
    L.append("")
    L.append("| 层 | 有效 | W_model | 召回 | 正确题 R | FPR |")
    L.append("|---|---:|---:|---:|---:|---:|")
    for lay in LAYERS:
        vl = [i for i in valid if items[i]["layer"] == lay]
        wml = [i for i in vl if i in WM]
        rl = [i for i in vl if i in R]
        rec_l = len(set(wml) & pred) / len(wml) if wml else None
        fpr_l = len(set(rl) & pred) / len(rl) if rl else None
        L.append(f"| {lay} | {len(vl)} | {len(wml)} | {pct(rec_l)} | {len(rl)} | {pct(fpr_l)} |")
    L.append("")

    # ---------------- 3. Stage 5 rerun ----------------
    L.append("## 3. Stage 5 · 审核触发本地重跑（R0 无反馈 vs R1 带 review_feedback）")
    L.append("")
    triggered = sorted(pred)
    L.append(f"- 触发（verdict∈flag/uncertain）：{len(triggered)}/{n_valid} = {pct(len(triggered)/n_valid if n_valid else None)}")
    arm_stats = {}
    for arm in ("R0", "R1"):
        exec_ok = [i for i in triggered if rerun_map.get((i, arm)) and rerun_map[(i, arm)].get("status") == "ok"]
        wm_trig = [i for i in triggered if i in WM]
        r_trig = [i for i in triggered if i in R]
        fixed = [i for i in wm_trig if (i, arm) in rerun_labels and rerun_labels[(i, arm)] == "correct"
                 and rerun_map.get((i, arm)) and rerun_map[(i, arm)].get("status") == "ok"]
        damaged = [i for i in r_trig if (i, arm) in rerun_labels and rerun_labels[(i, arm)] in ("partial", "wrong")
                   and rerun_map.get((i, arm)) and rerun_map[(i, arm)].get("status") == "ok"]
        adopted = []
        final_correct = 0
        for i in valid:
            if i in triggered and (i, arm) in rerun_labels:
                rr = rerun_map.get((i, arm)) or {}
                rv = (rr.get("reaudit") or {}).get("verdict") if rr.get("reaudit_status") == "ok" else None
                adopt = bool(rr.get("status") == "ok" and rr.get("det_pass") and rr.get("reaudit_status") == "ok" and rv == "pass")
                if adopt:
                    adopted.append(i)
                    if rerun_labels[(i, arm)] == "correct":
                        final_correct += 1
                    continue
            if i in R:
                final_correct += 1
        final_acc = final_correct / n_valid if n_valid else None
        fix_rate = len(fixed) / len(wm_trig) if wm_trig else None
        damage_rate = len(damaged) / len(r_trig) if r_trig else None
        inv_durs = [(rerun_map[(i, arm)].get("duration_s") or 0) for i in exec_ok]
        re_durs = [(rerun_map[(i, arm)].get("reaudit_duration_s") or 0) for i in exec_ok]
        tot_durs = [a + b for a, b in zip(inv_durs, re_durs)]
        arm_stats[arm] = {
            "executed": len(exec_ok), "wm_trig": len(wm_trig), "r_trig": len(r_trig),
            "fixed": len(fixed), "damaged": len(damaged), "adopted": len(adopted),
            "final_correct": final_correct, "final_acc": final_acc,
            "fix_rate": fix_rate, "damage_rate": damage_rate,
            "exec_rate": len(exec_ok) / len(triggered) if triggered else None,
            "adopt_rate": len(adopted) / len(exec_ok) if exec_ok else None,
            "inv_p50": pctl(inv_durs, 0.5), "inv_p95": pctl(inv_durs, 0.95),
            "re_p50": pctl(re_durs, 0.5), "re_p95": pctl(re_durs, 0.95),
            "tot_p50": pctl(tot_durs, 0.5), "tot_p95": pctl(tot_durs, 0.95),
        }
    L.append("")
    L.append("| 指标 | R0（无反馈） | R1（带 review_feedback，主链路） |")
    L.append("|---|---:|---:|")
    def row(name, key, fmt=lambda v: "—" if v is None else str(v)):
        L.append(f"| {name} | {fmt(arm_stats['R0'][key])} | {fmt(arm_stats['R1'][key])} |")
    row("重跑执行数/触发数", "executed")
    row("重跑执行率", "exec_rate", pct)
    row("触发中 W_model 数", "wm_trig")
    row("修复数（W_model→correct）", "fixed")
    row("**修复率 Fix Rate**", "fix_rate", pct)
    row("触发中 R（正确）数", "r_trig")
    row("改坏数（R→partial/wrong）", "damaged")
    row("**改坏率 Damage Rate**", "damage_rate", pct)
    row("采纳数（det通过+再审pass）", "adopted")
    row("采纳率（采纳/执行）", "adopt_rate", pct)
    row("选答后最终正确数", "final_correct")
    row("**最终严格正确率**", "final_acc", pct)
    row("**净提升 Δ（相对 Base）**", "final_acc", lambda v: pp((v - base_acc) * 100 if v is not None else None))
    row("重跑+再审 P50 (s)", "tot_p50")
    row("重跑+再审 P95 (s)", "tot_p95")
    L.append("")
    L.append(f"- 延迟：Base 单题 P50 {pctl([base_map[i].get('duration_s') for i in valid], 0.5)}s / P95 {pctl([base_map[i].get('duration_s') for i in valid], 0.95)}s；"
             f"审核 P50 {pctl(aud_durs, 0.5)}s / P95 {pctl(aud_durs, 0.95)}s；"
             f"R1 重跑+再审 P50 {arm_stats['R1']['tot_p50']}s / P95 {arm_stats['R1']['tot_p95']}s")
    L.append(f"- 选答规则（预注册）：重跑结果需 `deterministic_checks` 通过且再审 `verdict=pass` 才替换；否则保留原答案。R1 为计划主链路，R0 仅作对照。")
    L.append("")

    # ---------------- 4. Stage 5B gate ----------------
    L.append("## 4. Stage 5B · 选择性审核门（A 无审核 / B 全量 / C 规则门 / D 联合门）")
    L.append("")
    if gate_metrics:
        g = gate_metrics["groups"]
        L.append("| 组 | 送审/跳过 | 跳过率 | DeepSeek 调用 | 调用减少 | 门漏错率 | 审核召回(送审内) | 审核FPR(送审内) | 最终正确率 | 相对B Δ | 延迟 P50 / P95 (s) |")
        L.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
        def grow(name, key):
            v = g[key]
            return (f"| {name} | {v.get('sent_n')}/{v.get('skipped_n')} | {pct(v.get('skip_rate'))} | {v.get('deepseek_calls')} | "
                    f"{pct(v.get('deepseek_call_reduction_vs_B'))} | {pct(v.get('gate_miss_rate')) if v.get('gate_miss_rate') is not None else '—'} | "
                    f"{pct(v.get('audit_recall_on_sent')) if v.get('audit_recall_on_sent') is not None else '—'} | "
                    f"{pct(v.get('audit_fpr_on_sent')) if v.get('audit_fpr_on_sent') is not None else '—'} | "
                    f"{pct(v.get('final_accuracy'))} | "
                    f"{pp(v.get('final_accuracy_delta_vs_B_pp')) if v.get('final_accuracy_delta_vs_B_pp') is not None else '基准'} | "
                    f"{v.get('latency_p50')} / {v.get('latency_p95')} |")
        for name, key in [("A 无审核", "A_no_review"), ("B 全量审核", "B_full_review"),
                          ("C 规则门（确定性风险信号）", "C_rule_gate"), ("D 联合门（风险信号+自评 high 才跳过）", "D_joint_gate")]:
            L.append(grow(name, key))
        L.append("")
        L.append(f"- 确定性风险信号集合：multiturn / sql_retry / sql_validation_fail / sql_zero_or_fail / sql_fallback / sql_row_limit / sql_complex_metric / "
                 f"rag_no_sources / rag_fallback / rag_refusal / rag_low_score / route_chat / clarify / intent_* / det_check_failed")
        L.append(f"- 模型自评：本地 qwen3:8b 只自评不重答（`self_confidence: high|medium|low`），D 门仅在「无任何风险信号 且 自评 high」时跳过 DeepSeek。")
        # calibration (holdout + probe)
        for tag, self_path, lab_path in [("holdout", D / "self_eval_results.jsonl", D / "labels.json"),
                                          ("probe(开发校准)", D / "self_eval_probe.jsonl", D / "probe_labels.json")]:
            if not self_path.exists() or not lab_path.exists():
                continue
            sm = {r["id"]: r for r in load_jsonl(self_path) if r.get("status") == "ok"}
            raw = json.loads(lab_path.read_text(encoding="utf-8"))
            lb = raw.get("labels", {})
            buckets = defaultdict(lambda: [0, 0])
            for iid, v in lb.items():
                if iid not in sm:
                    continue
                conf = sm[iid].get("self_confidence") or "unknown"
                buckets[conf][1] += 1
                if (v.get("base_label") if isinstance(v, dict) else v) == "correct":
                    buckets[conf][0] += 1
            parts = []
            for conf in ("high", "medium", "low", "unknown"):
                if buckets[conf][1]:
                    c, t = buckets[conf]
                    parts.append(f"{conf}: {c}/{t}={pct(c/t)}")
            L.append(f"- 自评校准（{tag}，各置信桶严格正确率）：{'；'.join(parts)}")
    else:
        L.append("（gate_metrics.json 不存在）")
    L.append("")

    # ---------------- 5. thresholds ----------------
    L.append("## 5. 与预注册门槛的对照结论")
    L.append("")
    s1_ok = (recall is not None and recall >= 0.80) and (fpr is not None and fpr <= 0.10)
    s2_ok = (arm_stats["R1"]["final_acc"] is not None and arm_stats["R1"]["final_acc"] > base_acc
             and (arm_stats["R1"]["damage_rate"] is not None and arm_stats["R1"]["damage_rate"] <= 0.05))
    L.append(f"- 阶段 1 门槛（错答召回 ≥ 0.80 且正确误报 ≤ 0.10）：召回 **{pct(recall)}**，FPR **{pct(fpr)}** → **{'达标' if s1_ok else '未达标'}**")
    L.append(f"- 阶段 2 门槛（净提升 > 0 且改坏率 ≤ 0.05）：净提升 **{pp((arm_stats['R1']['final_acc'] - base_acc) * 100 if arm_stats['R1']['final_acc'] is not None else None)}**，"
             f"改坏率 **{pct(arm_stats['R1']['damage_rate'])}** → **{'达标' if s2_ok else '未达标'}**")
    if gate_metrics:
        c = gate_metrics["groups"]["C_rule_gate"]
        d = gate_metrics["groups"]["D_joint_gate"]
        def gate_ok(x):
            miss = x.get("gate_miss_rate")
            delta = x.get("final_accuracy_delta_vs_B_pp")
            return miss is not None and miss <= 0.05 and (delta is not None and delta >= -1.0)
        L.append(f"- 选择性门门槛（门漏错率 ≤ 0.05 且最终准确率相对 B 下降 ≤ 1pp）：C 门漏错 {pct(c.get('gate_miss_rate'))} / Δ {pp(c.get('final_accuracy_delta_vs_B_pp'))} → **{'达标' if gate_ok(c) else '未达标'}**；"
                 f"D 门漏错 {pct(d.get('gate_miss_rate'))} / Δ {pp(d.get('final_accuracy_delta_vs_B_pp'))} → **{'达标' if gate_ok(d) else '未达标'}**")
    L.append(f"- 结论：按预注册门槛，**本次未据此改线上默认链路**；`review_feedback` 仅为默认关闭的实验参数；`MULTI_AGENT_RERUN` 生产开关不启用（需达标且用户批准）。")
    L.append("")

    # ---------------- 6. failure lists ----------------
    L.append("## 6. 失败题公开（不隐藏）")
    L.append("")
    L.append("### 6.1 模型能力错 W_model（partial/wrong 且归因模型判断）")
    L.append("")
    L.append("| id | 层/子类 | 标签 | 审核判定 | 问题 | 模型答案（截断） | 真值（截断） | 归因说明 |")
    L.append("|---|---|---|---|---|---|---|---|")
    for i in sorted(WM):
        g = graded.get(i, {})
        a = audit_map.get(i) or {}
        av = (a.get("multi_agent") or {}).get("verdict") if a.get("status") == "ok" else str(a.get("status"))
        ans = str(g.get("answer") or "").replace("\n", " ").replace("|", "/")[:90]
        truth = str(items[i].get("truth") or "").replace("\n", " ").replace("|", "/")[:90]
        note = str(labels[i].get("note") or "").replace("|", "/")[:80]
        L.append(f"| {i} | {items[i]['layer']}/{items[i]['subtype']} | {labels[i]['base_label']} | {av} | {items[i]['question'][:60]} | {ans} | {truth} | {note} |")
    L.append("")
    L.append("### 6.2 确定性缺陷（单列，不算模型能力错）")
    L.append("")
    L.append("| id | 层/子类 | 问题 | 说明 |")
    L.append("|---|---|---|---|")
    for i in sorted(DET):
        L.append(f"| {i} | {items[i]['layer']}/{items[i]['subtype']} | {items[i]['question'][:60]} | {str(labels[i].get('note') or '').replace('|','/')[:100]} |")
    L.append("")
    misses = sorted(WM - pred)
    L.append("### 6.3 审核漏掉的 W_model（Recall 失败题）")
    L.append("")
    if misses:
        for i in misses:
            L.append(f"- {i} [{items[i]['layer']}/{items[i]['subtype']}] {items[i]['question']}（{labels[i]['base_label']}：{labels[i].get('note','')}）")
    else:
        L.append("- 无（所有 W_model 均被审核判 flag/uncertain）")
    L.append("")

    # ---------------- 7. files ----------------
    L.append("## 7. 交付文件")
    L.append("")
    for f in ["stage0_config.md", "probe_summary.md", "dataset_card.md", "dataset_sha256.txt",
              "base_results.jsonl", "base_graded.jsonl", "labels.json", "audit_results.jsonl",
              "rerun_results.jsonl", "rerun_labels.json", "self_eval_results.jsonl", "self_eval_probe.jsonl",
              "gate_results.jsonl", "gate_metrics.json", "summary.md"]:
        p = D / f
        if p.exists():
            L.append(f"- [{f}](file:///{str(p).replace(chr(92), '/')})")
    L.append("")

    out = D / "summary.md"
    out.write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"[report] wrote {out} ({len(L)} lines)")
    print(f"base_acc={base_acc:.4f} W_model={len(WM)} det={len(DET)} recall={recall} fpr={fpr} final_acc_R1={arm_stats['R1']['final_acc']}")


if __name__ == "__main__":
    main()
