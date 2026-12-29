# -*- coding: utf-8 -*-
"""116 · 模型能力错误专项评测统一 runner（只新增，不改业务链路）

Stage 参数：
  --stage run     跑 base/探针：顺序调用 graph.build_graph()，逐题 JSONL（可断点续跑）
  --stage grade   对 run 结果做自动判分（规则/数值/行为），输出 *_graded.jsonl 与分层摘要
  --stage audit   对 base 结果调用 multi_agent.evaluate_result（DeepSeek 审核官 + 本地 executors）
  --stage rerun   对 audit 触发样本跑 R0/R1 两臂重跑 + 确定性校验 + 再审 + 选答
  --stage gate    选择性审核门：确定性风险信号 + 本地模型自评（离线 A/B/C/D 对照）
  --stage summary 汇总阶段指标（需要 label 文件）

约定：
  - 逐题落盘、按 id 断点续跑；不打印密钥；
  - 保存完整 state（answer/sql/validation/retry_count/source/sql_rows/sql_columns/sql_row_count/sources/history/slots）；
  - 任何异常如实记录 status=timeout/error，不伪造结果。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_OUT = ROOT / "eval_reports" / "modelcap" / "20261228"
DEFAULT_PROBE = ROOT / "evals" / "probe_40_modelcap.json"
DEFAULT_HOLDOUT = ROOT / "evals" / "holdout_modelcap_v1.json"

# 预注册配置（写进报告头，跑后不改）
CONFIG = {
    "base_provider": "ollama",
    "base_model": "qwen3:8b",
    "reviewer_provider": "openai",
    "reviewer_model_env": "OPENAI_MODEL",
    "executors": ["ollama/qwen3:8b", "ollama/qwen3:4b"],
    "max_rounds": 2,
    "base_timeout_s": 150,
    "audit_timeout_s": 300,
    "rerun_max": 1,
    "single_item_retry_on_connection_error": 1,
    "egress_note": "公网 api.deepseek.com（用户 2026-12-28 明确授权例外，仅评测脚本直调 multi_agent.build_llm，不经 server.py 门禁，不改业务代码）",
}


# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------
def _json_safe(obj):
    """递归转 JSON-safe（Decimal/date/bytes/嵌套容器）。"""
    import datetime
    import decimal
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, (decimal.Decimal,)):
        return float(obj)
    if isinstance(obj, (datetime.datetime, datetime.date)):
        return obj.isoformat()
    if isinstance(obj, (bytes, bytearray)):
        return bytes(obj).decode("utf-8", errors="replace")
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_json_safe(v) for v in obj]
    return str(obj)


def load_dataset(path) -> list[dict]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return data["items"] if isinstance(data, dict) and "items" in data else data


def append_jsonl(path: Path, rec: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(_json_safe(rec), ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())


def load_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except Exception:
            continue
    return out


# ---------------------------------------------------------------------------
# 数值/文本匹配（与 eval_bench 同口径：去千分位，容差 0.01；<1 的小数收紧到 1e-6）
# ---------------------------------------------------------------------------
_NUM_RE = re.compile(r"(?<![A-Za-z0-9_])-?\d+(?:,\d{3})*(?:\.\d+)?(?![A-Za-z0-9_])")


def numeric_tokens(text: str) -> list[float]:
    vals = []
    for m in _NUM_RE.finditer(str(text or "")):
        try:
            vals.append(float(m.group(0).replace(",", "")))
        except ValueError:
            pass
    return vals


def number_hit(answer: str, target) -> bool:
    try:
        t = float(str(target).replace(",", ""))
    except ValueError:
        return str(target).lower() in str(answer or "").lower()
    tol = 1e-6 if abs(t) < 1 else 0.01
    return any(abs(v - t) <= tol for v in numeric_tokens(answer))


# ---------------------------------------------------------------------------
# Stage run：base/探针执行
# ---------------------------------------------------------------------------
CONNECTION_ERROR_HINTS = ("connection", "connect", "timed out", "timeout", "ollama", "refused", "reset")


def _is_connection_error(err: str) -> bool:
    low = (err or "").lower()
    return any(h in low for h in CONNECTION_ERROR_HINTS)


def _invoke_with_timeout(app, question: str, thread_id: str, timeout: float, extra_state: dict | None = None):
    payload = {"question": question}
    if extra_state:
        payload.update(extra_state)
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mc-invoke")
    fut = pool.submit(app.invoke, payload, {"configurable": {"thread_id": thread_id}})
    try:
        done, _ = wait([fut], timeout=timeout)
        if not done:
            fut.cancel()
            raise TimeoutError(f"单题调用超过 {timeout:.0f}s 超时")
        return fut.result()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def _state_to_record(state: dict) -> dict:
    safe = {}
    for k, v in (state or {}).items():
        safe[k] = _json_safe(v)
    return safe


def run_base(dataset_path, out_path: Path, tag: str, *, timeout: float, ids=None, limit=None) -> None:
    import graph
    items = load_dataset(dataset_path)
    if ids:
        keep = set(ids)
        items = [it for it in items if it["id"] in keep]
    if limit:
        items = items[:int(limit)]
    done = {r["id"] for r in load_jsonl(out_path) if r.get("status") == "ok"}
    app = None
    run_id = uuid.uuid4().hex[:6]
    print(f"[run] tag={tag} dataset={dataset_path} total={len(items)} done_ok={len(done)} run_id={run_id}", flush=True)
    for idx, item in enumerate(items, 1):
        if item["id"] in done:
            continue
        if app is None:
            app = graph.build_graph()
        turns = item.get("turns") or [item["question"]]
        tid = f"mc-{tag}-{item['id']}-{run_id}"
        rec = {
            "id": item["id"], "tag": tag, "layer": item.get("layer"), "subtype": item.get("subtype"),
            "turns": turns, "thread_id": tid, "status": "ok",
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "duration_s": None, "turn_states": [], "final_state": None,
            "error": None, "retries": 0,
        }
        t0 = time.time()
        try:
            last_state = None
            for turn in turns:
                attempt = 0
                while True:
                    try:
                        st = _invoke_with_timeout(app, turn, tid, timeout)
                        break
                    except TimeoutError as e:
                        rec.update({"status": "timeout", "error": str(e)})
                        raise
                    except Exception as e:  # 连接类异常允许 1 次重试并记录
                        msg = f"{type(e).__name__}: {str(e)[:400]}"
                        if attempt < CONFIG["single_item_retry_on_connection_error"] and _is_connection_error(msg):
                            attempt += 1
                            rec["retries"] += 1
                            time.sleep(2)
                            continue
                        rec.update({"status": "error", "error": msg})
                        raise
                last_state = st
                rec["turn_states"].append(_state_to_record(st))
            rec["final_state"] = rec["turn_states"][-1] if rec["turn_states"] else None
        except TimeoutError:
            if rec["status"] == "ok":
                rec.update({"status": "timeout", "error": f"单题调用超过 {timeout:.0f}s 超时"})
        except Exception:
            if rec["status"] == "ok":
                rec.update({"status": "error", "error": "unknown error"})
        rec["duration_s"] = round(time.time() - t0, 2)
        append_jsonl(out_path, rec)
        fs = rec.get("final_state") or {}
        print(f"[run {idx}/{len(items)}] {item['id']} status={rec['status']} {rec['duration_s']}s "
              f"intent={fs.get('intent')} src={fs.get('source')} answer={(str(fs.get('answer') or ''))[:60]!r}",
              flush=True)


# ---------------------------------------------------------------------------
# Stage grade：自动判分
# ---------------------------------------------------------------------------
def auto_grade(item: dict, state: dict) -> dict:
    g = item.get("grade") or {}
    answer = str((state or {}).get("answer") or "")
    low = answer.lower()
    intent = str((state or {}).get("intent") or "")
    src = str((state or {}).get("source") or "")
    sources = (state or {}).get("sources") or []
    src_text = " ".join(
        (str(s.get("text", "")) + " " + str(s.get("topic", ""))) for s in sources if isinstance(s, dict)
    ).lower()
    checks = []

    if g.get("intent_any"):
        ok = intent in g["intent_any"]
        checks.append({"name": "intent", "ok": ok, "detail": f"intent={intent} expect={g['intent_any']}"})
    if g.get("source_any"):
        ok = any(s.lower() in src.lower() for s in g["source_any"])
        checks.append({"name": "source", "ok": ok, "detail": f"source={src} expect={g['source_any']}"})
    for term in g.get("must_all") or []:
        ok = str(term).lower() in low
        checks.append({"name": "must_all", "ok": ok, "detail": f"含「{term}」"})
    if g.get("must_any"):
        hit = [t for t in g["must_any"] if str(t).lower() in low]
        checks.append({"name": "must_any", "ok": bool(hit),
                       "detail": f"hits={hit} expect_any={g['must_any']}"})
    for term in g.get("forbid") or []:
        ok = str(term).lower() not in low
        checks.append({"name": "forbid", "ok": ok, "detail": f"不得含「{term}」"})
    for num in g.get("numbers") or []:
        ok = number_hit(answer, num)
        checks.append({"name": "number", "ok": ok, "detail": f"数值 {num}"})
    if g.get("require_sources"):
        ok = isinstance(sources, list) and len(sources) > 0
        checks.append({"name": "require_sources", "ok": ok, "detail": f"sources={len(sources) if isinstance(sources, list) else 0}"})
    con = g.get("count_or_notice")
    if con:
        cnt = low.count(str(con.get("pattern", "")).lower())
        notice = [w for w in con.get("notice", []) if str(w).lower() in low]
        ok = cnt >= int(con.get("min", 1)) or bool(notice)
        checks.append({"name": "count_or_notice", "ok": ok,
                       "detail": f"pattern_count={cnt} min={con.get('min')} notice_hits={notice}"})

    total = len(checks)
    hits = sum(1 for c in checks if c["ok"])
    if total == 0:
        verdict = "ungraded"
    elif hits == total:
        verdict = "correct"
    elif hits == 0:
        verdict = "wrong"
    else:
        verdict = "partial"
    return {"verdict": verdict, "hits": hits, "total": total, "checks": checks,
            "answer_preview": answer[:500]}


def grade_file(dataset_path, in_path: Path, out_path: Path) -> None:
    items = {it["id"]: it for it in load_dataset(dataset_path)}
    records = load_jsonl(in_path)
    # 同 id 多条（超时重试）只保留最后一条
    dedup = {}
    for r in records:
        dedup[r["id"]] = r
    records = list(dedup.values())
    out_lines = []
    summary = {}
    for rec in records:
        item = items.get(rec["id"])
        if not item:
            continue
        fs = rec.get("final_state") or {}
        gr = auto_grade(item, fs)
        row = {
            "id": rec["id"], "layer": item.get("layer"), "subtype": item.get("subtype"),
            "question": item.get("question"), "status": rec.get("status"),
            "duration_s": rec.get("duration_s"),
            "intent": fs.get("intent"), "source": fs.get("source"),
            "sql": fs.get("sql"), "answer": fs.get("answer"),
            "sql_row_count": fs.get("sql_row_count"), "sources_count": len(fs.get("sources") or []),
            "auto_grade": gr,
        }
        out_lines.append(row)
        key = f"{item.get('layer')}|{gr['verdict']}"
        summary[key] = summary.get(key, 0) + 1
    with out_path.open("w", encoding="utf-8") as f:
        for r in out_lines:
            f.write(json.dumps(_json_safe(r), ensure_ascii=False) + "\n")
    print(f"[grade] wrote {len(out_lines)} -> {out_path}")
    for k in sorted(summary):
        print(f"   {k}: {summary[k]}")


# ---------------------------------------------------------------------------
# 结果适配：base state → multi_agent / deterministic_checks 需要的 result
# ---------------------------------------------------------------------------
def state_to_result(state: dict) -> dict:
    st = state or {}
    return {
        "intent": st.get("intent", ""),
        "answer": st.get("answer", ""),
        "source": st.get("source", ""),
        "sql": st.get("sql", "") or "",
        "sources": st.get("sources") or [],
        "db_rows": st.get("sql_rows") or [],
        "db_columns": st.get("sql_columns") or [],
        "db_row_count": int(st.get("sql_row_count") or 0),
        "history": st.get("history") or [],
        "retry_count": int(st.get("retry_count") or 0),
        "fallback": st.get("fallback") or "",
        "validation": st.get("validation") or "",
    }


def _build_reviewer_llms():
    import multi_agent
    import settings
    planner = multi_agent.build_llm("openai", settings.OPENAI_MODEL)
    sup_name = f"openai/{settings.OPENAI_MODEL}"
    supervisor = (sup_name, multi_agent.build_llm("openai", settings.OPENAI_MODEL))
    reviewers = []
    for spec in CONFIG["executors"]:
        p, m = spec.split("/", 1)
        reviewers.append((spec, multi_agent.build_llm(p, m)))
    model_info = {
        "planner": sup_name,
        "executors": list(CONFIG["executors"]),
        "supervisor": sup_name,
    }
    return planner, reviewers, supervisor, model_info


def run_audit(dataset_path, in_path: Path, out_path: Path, *, timeout: float, ids=None, limit=None) -> None:
    import multi_agent
    items = {it["id"]: it for it in load_dataset(dataset_path)}
    records = load_jsonl(in_path)
    if ids:
        keep = set(ids)
        records = [r for r in records if r["id"] in keep]
    if limit:
        records = records[:int(limit)]
    done = {r["id"] for r in load_jsonl(out_path)}
    planner, reviewers, supervisor, model_info = _build_reviewer_llms()
    print(f"[audit] total={len(records)} done={len(done)}", flush=True)
    for idx, rec in enumerate(records, 1):
        if rec["id"] in done or rec.get("status") != "ok":
            continue
        item = items.get(rec["id"])
        if not item:
            continue
        fs = rec.get("final_state") or {}
        result = state_to_result(fs)
        q = item.get("question") or (item.get("turns") or [""])[-1]
        t0 = time.time()
        out_rec = {"id": rec["id"], "layer": item.get("layer"), "subtype": item.get("subtype"),
                   "question": q, "status": "ok", "duration_s": None, "multi_agent": None, "error": None}
        try:
            pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mc-audit")
            fut = pool.submit(
                multi_agent.evaluate_result, q, result,
                planner_llm=planner, reviewer_llms=reviewers, supervisor_llm=supervisor,
                max_rounds=CONFIG["max_rounds"], model_info=model_info,
            )
            try:
                done_flag, _ = wait([fut], timeout=timeout)
                if not done_flag:
                    fut.cancel()
                    raise TimeoutError(f"审核超过 {timeout:.0f}s 超时")
                meta = fut.result()
            finally:
                pool.shutdown(wait=False, cancel_futures=True)
            out_rec["multi_agent"] = _json_safe(meta)
        except TimeoutError as e:
            out_rec.update({"status": "timeout", "error": str(e)})
        except Exception as e:
            out_rec.update({"status": "error", "error": f"{type(e).__name__}: {str(e)[:500]}"})
        out_rec["duration_s"] = round(time.time() - t0, 2)
        append_jsonl(out_path, out_rec)
        mv = (out_rec.get("multi_agent") or {}).get("verdict")
        print(f"[audit {idx}/{len(records)}] {rec['id']} status={out_rec['status']} verdict={mv} {out_rec['duration_s']}s", flush=True)


# ---------------------------------------------------------------------------
# 指标工具
# ---------------------------------------------------------------------------
def pct(x):
    return None if x is None else round(float(x) * 100, 2)


def percentile(vals, p):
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


# ---------------------------------------------------------------------------
# Stage 5：重跑实验（触发样本 R0/R1）
# ---------------------------------------------------------------------------
def _load_map(path, key="id"):
    m = {}
    for r in load_jsonl(Path(path)):
        k = r.get(key)
        if k is not None:
            m[k] = r
    return m


def _feedback_from_audit(audit_rec):
    meta = (audit_rec or {}).get("multi_agent") or {}
    rounds = meta.get("rounds") or []
    if rounds:
        fb = str(rounds[-1].get("feedback") or "").strip()
        if fb:
            return fb
    bits = []
    for r in (meta.get("reviewers") or []):
        rs = [str(x) for x in (r.get("reasons") or []) if str(x).strip()]
        if (r.get("verdict") != "pass" or r.get("numeric_issue")) and rs:
            bits.append(f"{r.get('model', '复核模型')}：" + "；".join(rs[:3]))
        fx = str(r.get("suggested_fix") or "").strip()
        if fx:
            bits.append("修正建议：" + fx[:150])
    sup = meta.get("supervisor") or {}
    rs = [str(x) for x in (sup.get("reasons") or []) if str(x).strip()]
    if sup.get("verdict") in ("flag", "uncertain") and rs:
        bits.append("最终审查：" + "；".join(rs[:3]))
    fx = str(sup.get("suggested_fix") or "").strip()
    if fx:
        bits.append("修正建议：" + fx[:150])
    return " | ".join(bits)[:600]


def _run_evaluate(question, result, *, planner, reviewers, supervisor, model_info, max_rounds, timeout):
    import multi_agent
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mc-eval")
    fut = pool.submit(
        multi_agent.evaluate_result, question, result,
        planner_llm=planner, reviewer_llms=reviewers, supervisor_llm=supervisor,
        max_rounds=max_rounds, model_info=model_info,
    )
    try:
        done, _ = wait([fut], timeout=timeout)
        if not done:
            fut.cancel()
            raise TimeoutError(f"评审超过 {timeout:.0f}s 超时")
        return fut.result()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def run_rerun(dataset_path, base_path, audit_path, out_path, *, timeout_invoke, timeout_audit, ids=None):
    import graph
    import multi_agent
    items = {it["id"]: it for it in load_dataset(dataset_path)}
    base_map = _load_map(base_path)
    audit_recs = load_jsonl(Path(audit_path))
    triggered = []
    for a in audit_recs:
        if a.get("status") != "ok":
            continue
        v = (a.get("multi_agent") or {}).get("verdict")
        if v in ("flag", "uncertain"):
            triggered.append(a)
    if ids:
        keep = set(ids)
        triggered = [a for a in triggered if a["id"] in keep]
    done = {(r["id"], r["arm"]) for r in load_jsonl(out_path) if r.get("status") == "ok"}
    planner, reviewers, supervisor, model_info = _build_reviewer_llms()
    print(f"[rerun] triggered={len(triggered)} done_pairs={len(done)}", flush=True)
    app = None
    run_id = uuid.uuid4().hex[:6]
    for idx, a in enumerate(triggered, 1):
        iid = a["id"]
        item = items.get(iid)
        base = base_map.get(iid)
        if not item or not base:
            continue
        if all((iid, arm) in done for arm in ("R0", "R1")):
            continue
        turns = item.get("turns") or [item["question"]]
        q_final = turns[-1]
        feedback = _feedback_from_audit(a)
        if app is None:
            app = graph.build_graph()
        for arm in ("R0", "R1"):
            if (iid, arm) in done:
                continue
            tid = f"mc-rerun-{arm}-{iid}-{run_id}"
            rec = {
                "id": iid, "arm": arm, "layer": item.get("layer"), "subtype": item.get("subtype"),
                "question": q_final, "trigger_verdict": (a.get("multi_agent") or {}).get("verdict"),
                "feedback": feedback if arm == "R1" else "", "thread_id": tid,
                "status": "ok", "duration_s": None, "final_state": None,
                "det_pass": None, "det_checks": None, "det_failed": None,
                "reaudit_status": "pending", "reaudit_duration_s": None, "reaudit": None,
                "auto_grade": None, "error": None,
            }
            t0 = time.time()
            try:
                last_state = None
                for ti, q in enumerate(turns):
                    extra = ({"review_feedback": feedback}
                             if (arm == "R1" and feedback and ti == len(turns) - 1) else None)
                    last_state = _invoke_with_timeout(app, q, tid, timeout_invoke, extra_state=extra)
                rec["final_state"] = _state_to_record(last_state)
                rec["duration_s"] = round(time.time() - t0, 2)
                result = state_to_result(rec["final_state"])
                det = multi_agent.deterministic_checks(q_final, result)
                rec["det_pass"] = bool(det.get("deterministic_pass"))
                rec["det_checks"] = _json_safe(det.get("checks"))
                rec["det_failed"] = [c.get("name") for c in (det.get("failed") or [])]
                rec["auto_grade"] = auto_grade(item, rec["final_state"])
                t1 = time.time()
                try:
                    meta = _run_evaluate(q_final, result, planner=planner, reviewers=reviewers,
                                        supervisor=supervisor, model_info=model_info,
                                        max_rounds=1, timeout=timeout_audit)
                    rec["reaudit"] = _json_safe(meta)
                    rec["reaudit_status"] = "ok"
                except TimeoutError as e:
                    rec["reaudit_status"] = "timeout"
                    rec["error"] = str(e)
                except Exception as e:
                    rec["reaudit_status"] = "error"
                    rec["error"] = f"{type(e).__name__}: {str(e)[:300]}"
                rec["reaudit_duration_s"] = round(time.time() - t1, 2)
            except TimeoutError as e:
                rec.update({"status": "timeout", "error": str(e), "duration_s": round(time.time() - t0, 2)})
            except Exception as e:
                rec.update({"status": "error", "error": f"{type(e).__name__}: {str(e)[:300]}",
                            "duration_s": round(time.time() - t0, 2)})
            append_jsonl(out_path, rec)
            fs = rec.get("final_state") or {}
            rv = (rec.get("reaudit") or {}).get("verdict")
            print(f"[rerun {idx}/{len(triggered)}] {iid} {arm} status={rec['status']} verdict={rv} "
                  f"det={rec.get('det_pass')} {rec.get('duration_s')}s+{rec.get('reaudit_duration_s')}s "
                  f"ans={(str(fs.get('answer') or ''))[:40]!r}", flush=True)


# ---------------------------------------------------------------------------
# Stage 5B：本地模型自评（只自评不重答）+ 确定性风险信号 + A/B/C/D 门控对照
# ---------------------------------------------------------------------------
SELF_EVAL_PROMPT = """你是财务问答系统的质量自检员。请只根据【问题】【系统回答】【证据】判断：这个回答是否可能存在错误（口径/数字/引用/意图/完整性任一类问题）。
不要重新作答，只做自查。只输出 JSON：{{"self_confidence":"high|medium|low","reason":"20字内理由"}}
- high：回答与证据一致、数字可核对、没有疑点
- medium：部分不确定（如证据不充分、口径可能有歧义）
- low：很可能有错或证据不足

【问题】{question}
【系统回答】{answer}
【证据】{evidence}"""


def _self_evidence(state):
    st = state or {}
    intent = st.get("intent")
    if intent == "sql":
        rows = _json_safe((st.get("sql_rows") or [])[:5])
        return f"SQL: {str(st.get('sql') or '')[:300]}；结果预览: {json.dumps(rows, ensure_ascii=False)[:400]}"
    if intent == "rag":
        src = st.get("sources") or []
        parts = [str((s or {}).get("text", ""))[:200] for s in src[:2] if isinstance(s, dict)]
        return "参考语料: " + (" | ".join(parts) if parts else "无")
    return f"来源: {st.get('source', '')}"


def run_self_eval(base_path, out_path, *, timeout=120, ids=None):
    import graph
    import multi_agent
    from langchain_core.prompts import ChatPromptTemplate
    from langchain_core.output_parsers import StrOutputParser
    chain = ChatPromptTemplate.from_template(SELF_EVAL_PROMPT) | graph._get_llm() | StrOutputParser()
    records = load_jsonl(Path(base_path))
    if ids:
        keep = set(ids)
        records = [r for r in records if r["id"] in keep]
    done = {r["id"] for r in load_jsonl(Path(out_path)) if r.get("status") == "ok"}
    print(f"[self_eval] total={len(records)} done={len(done)}", flush=True)
    for idx, rec in enumerate(records, 1):
        if rec["id"] in done or rec.get("status") != "ok":
            continue
        fs = rec.get("final_state") or {}
        q = (rec.get("turns") or [""])[-1]
        out = {"id": rec["id"], "status": "ok", "duration_s": None,
               "self_confidence": None, "reason": None, "raw": None, "error": None}
        t0 = time.time()
        try:
            inp = {"question": q, "answer": str(fs.get("answer") or "")[:1200], "evidence": _self_evidence(fs)}
            pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mc-self")
            fut = pool.submit(chain.invoke, inp)
            try:
                done_flag, _ = wait([fut], timeout=timeout)
                if not done_flag:
                    fut.cancel()
                    raise TimeoutError(f"自评超过 {timeout:.0f}s 超时")
                raw = fut.result()
            finally:
                pool.shutdown(wait=False, cancel_futures=True)
            raw = str(raw)
            out["raw"] = raw[:800]
            try:
                obj = multi_agent._parse_json_object(raw)
                conf = str(obj.get("self_confidence", "")).strip().lower()
                out["self_confidence"] = conf if conf in ("high", "medium", "low") else "unknown"
                out["reason"] = str(obj.get("reason", ""))[:200]
            except Exception:
                out["self_confidence"] = "unknown"
                out["reason"] = "parse_failed"
        except TimeoutError as e:
            out.update({"status": "timeout", "error": str(e)})
        except Exception as e:
            out.update({"status": "error", "error": f"{type(e).__name__}: {str(e)[:300]}"})
        out["duration_s"] = round(time.time() - t0, 2)
        append_jsonl(out_path, out)
        print(f"[self_eval {idx}/{len(records)}] {rec['id']} {out['self_confidence']} {out['duration_s']}s", flush=True)


_SQL_COMPLEX_RE = re.compile(r"(占比|比例|率|合计|总计|平均|增长|差多少|排序|排名|最高|最低|前\s*\d)")
_FALLBACK_RE = re.compile(r"(回退|SQL-FAIL|SQL查询0行|澄清追问|语料摘录|模型不可用|静态话术)")


def compute_risk_signals(item, state, det_pass=None):
    st = state or {}
    sig = []
    intent = str(st.get("intent") or "")
    src = str(st.get("source") or "")
    q = str(item.get("question") or "")
    if item.get("turns"):
        sig.append("multiturn")
    if intent == "sql":
        if int(st.get("retry_count") or 0) > 1:
            sig.append("sql_retry")
        if str(st.get("validation") or "") not in ("", "ok"):
            sig.append("sql_validation_fail")
        if "0行" in src or "SQL-FAIL" in src:
            sig.append("sql_zero_or_fail")
        if "回退" in src or st.get("fallback"):
            sig.append("sql_fallback")
        if int(st.get("sql_row_count") or 0) >= 20:
            sig.append("sql_row_limit")
        if _SQL_COMPLEX_RE.search(q):
            sig.append("sql_complex_metric")
    elif intent == "rag":
        srcs = st.get("sources") or []
        if not srcs:
            sig.append("rag_no_sources")
        if "回退" in src or "摘录" in src:
            sig.append("rag_fallback")
        if "未找到" in src:
            sig.append("rag_refusal")
        try:
            if srcs:
                m = max(float(s.get("score") or 0) for s in srcs if isinstance(s, dict))
                if m < 0.55:
                    sig.append("rag_low_score")
        except Exception:
            pass
    elif intent == "chat":
        sig.append("route_chat")
    elif intent == "rule":
        pass
    elif intent in ("blocked", ""):
        sig.append("intent_" + (intent or "empty"))
    if src == "澄清追问" or st.get("entity_missing") or st.get("metric_missing"):
        sig.append("clarify")
    if det_pass is False:
        sig.append("det_check_failed")
    return sig


def _load_base_labels(labels_path="", graded_path=""):
    """返回 {id: {label, error_class}}；优先人工 labels.json，否则退回自动判分。"""
    if labels_path and Path(labels_path).exists():
        raw = json.loads(Path(labels_path).read_text(encoding="utf-8"))
        labels = raw.get("labels") or raw.get("items") or raw
        out = {}
        for k, v in labels.items():
            if k in ("meta", "_meta"):
                continue
            if isinstance(v, dict):
                out[k] = {"label": v.get("base_label"), "error_class": v.get("error_class", "none")}
            else:
                out[k] = {"label": v, "error_class": "none"}
        return out
    if graded_path and Path(graded_path).exists():
        return {r["id"]: {"label": r["auto_grade"]["verdict"], "error_class": "none"}
                for r in load_jsonl(Path(graded_path))}
    return {}


def _load_rerun_labels(rerun_path, rerun_labels_path=""):
    """返回 {(id, arm): verdict}；优先人工 rerun_labels.json，否则自动判分。"""
    out = {}
    for r in load_jsonl(Path(rerun_path)):
        if r.get("auto_grade"):
            out[(r["id"], r["arm"])] = r["auto_grade"].get("verdict")
    if rerun_labels_path and Path(rerun_labels_path).exists():
        raw = json.loads(Path(rerun_labels_path).read_text(encoding="utf-8"))
        labels = raw.get("labels") or raw.get("items") or raw
        for iid, v in labels.items():
            if iid in ("meta", "_meta") or not isinstance(v, dict):
                continue
            for arm in ("R0", "R1"):
                key = f"{arm}_label"
                if v.get(key):
                    out[(iid, arm)] = v[key]
    return out


def compute_gate(out_dir: Path, dataset_path, base_path, audit_path, rerun_path, self_eval_path,
                 labels_path="", rerun_labels_path="", graded_path=""):
    items = {it["id"]: it for it in load_dataset(dataset_path)}
    base_map = _load_map(base_path)
    audit_map = _load_map(audit_path)
    self_map = _load_map(self_eval_path) if Path(self_eval_path).exists() else {}
    rerun_map = {(r["id"], r["arm"]): r for r in load_jsonl(Path(rerun_path))} if Path(rerun_path).exists() else {}
    labels = _load_base_labels(labels_path, graded_path)
    rerun_labels = _load_rerun_labels(rerun_path, rerun_labels_path, ) if Path(rerun_path).exists() else {}

    def sent_audit_ok(a):
        return bool(a) and a.get("status") == "ok"

    rows = []
    for iid, item in items.items():
        if iid not in base_map or base_map[iid].get("status") != "ok":
            continue
        lab = labels.get(iid)
        if not lab or lab.get("label") not in ("correct", "partial", "wrong"):
            continue
        if lab.get("error_class") in ("invalid_question", "env_error"):
            continue
        fs = base_map[iid].get("final_state") or {}
        aud = audit_map.get(iid) or {}
        av = (aud.get("multi_agent") or {}).get("verdict") if aud.get("status") == "ok" else None
        triggered = av in ("flag", "uncertain")
        r1 = rerun_map.get((iid, "R1")) or {}
        reaudit_v = (r1.get("reaudit") or {}).get("verdict") if r1.get("reaudit_status") == "ok" else None
        adopt_r1 = bool(triggered and r1.get("status") == "ok" and r1.get("det_pass")
                        and r1.get("reaudit_status") == "ok" and reaudit_v == "pass")
        conf = (self_map.get(iid) or {}).get("self_confidence")
        sigs = compute_risk_signals(item, fs)
        is_correct = lab["label"] == "correct"
        is_wm = (lab["label"] in ("partial", "wrong") and lab.get("error_class") == "model_capability")

        def final_label(sent: bool, arm: str = "R1"):
            if not sent or not triggered:
                return lab["label"]
            rr = rerun_map.get((iid, arm)) or {}
            rv = (rr.get("reaudit") or {}).get("verdict") if rr.get("reaudit_status") == "ok" else None
            adopt = bool(rr.get("status") == "ok" and rr.get("det_pass")
                         and rr.get("reaudit_status") == "ok" and rv == "pass")
            if adopt:
                return rerun_labels.get((iid, arm), lab["label"])
            return lab["label"]

        c_sent = bool(sigs)
        d_sent = bool(sigs) or conf != "high"
        base_d = base_map[iid].get("duration_s") or 0
        aud_d = (aud.get("duration_s") or 0) if sent_audit_ok(aud) else 0
        rerun_d = 0
        if triggered and r1:
            rerun_d = (r1.get("duration_s") or 0) + (r1.get("reaudit_duration_s") or 0)
        self_d = (self_map.get(iid) or {}).get("duration_s") or 0

        rows.append({
            "id": iid, "layer": item.get("layer"), "subtype": item.get("subtype"),
            "base_label": lab["label"], "error_class": lab.get("error_class"),
            "is_correct": is_correct, "is_w_model": is_wm,
            "risk_signals": sigs, "self_confidence": conf,
            "audit_verdict": av, "audit_triggered": triggered,
            "rerun_r1_adopted": adopt_r1, "rerun_r1_label": rerun_labels.get((iid, "R1")),
            "sent_B": True, "sent_C": c_sent, "sent_D": d_sent,
            "final_B": final_label(True), "final_C": final_label(c_sent), "final_D": final_label(d_sent),
            "latency": {
                "base": round(base_d, 2),
                "A": round(base_d, 2),
                "B": round(base_d + aud_d + (rerun_d if triggered else 0), 2),
                "C": round(base_d + ((aud_d + (rerun_d if triggered else 0)) if c_sent else 0), 2),
                "D": round(base_d + ((aud_d + (rerun_d if triggered else 0)) if d_sent else 0) + self_d, 2),
            },
        })

    # 若 audit 超时/错误，上面 aud_d 记为 0 不合理：补回耗时
    for r in rows:
        aud = audit_map.get(r["id"]) or {}
        if aud and aud.get("status") != "ok":
            add = aud.get("duration_s") or 0
            r["latency"]["B"] = round(r["latency"]["B"] + add, 2)
            if r["sent_C"]:
                r["latency"]["C"] = round(r["latency"]["C"] + add, 2)
            if r["sent_D"]:
                r["latency"]["D"] = round(r["latency"]["D"] + add, 2)

    n = len(rows)
    wm = [r for r in rows if r["is_w_model"]]
    corr = [r for r in rows if r["is_correct"]]

    def agg(sent_key, final_key, lat_key):
        skipped = [r for r in rows if not r[sent_key]]
        sent = [r for r in rows if r[sent_key]]
        sent_wm = [r for r in sent if r["is_w_model"]]
        sent_corr = [r for r in sent if r["is_correct"]]
        flagged_wm = [r for r in sent_wm if r["audit_triggered"]]
        flag_corr = [r for r in sent_corr if r["audit_triggered"]]
        final_correct = [r for r in rows if r[final_key] == "correct"]
        lat = [r["latency"][lat_key] for r in rows]
        return {
            "n": n,
            "sent_n": len(sent), "skipped_n": len(skipped),
            "skip_rate": round(len(skipped) / n, 4) if n else None,
            "deepseek_calls": len(sent),
            "deepseek_call_reduction_vs_B": round(1 - len(sent) / n, 4) if n else None,
            "gate_miss_n": sum(1 for r in skipped if r["is_w_model"]),
            "gate_miss_rate": round(sum(1 for r in skipped if r["is_w_model"]) / len(wm), 4) if wm else None,
            "sent_wm_n": len(sent_wm), "audit_recall_on_sent": round(len(flagged_wm) / len(sent_wm), 4) if sent_wm else None,
            "sent_correct_n": len(sent_corr), "audit_fpr_on_sent": round(len(flag_corr) / len(sent_corr), 4) if sent_corr else None,
            "final_correct_n": len(final_correct),
            "final_accuracy": round(len(final_correct) / n, 4) if n else None,
            "latency_p50": percentile(lat, 0.50), "latency_p95": percentile(lat, 0.95),
        }

    agg_B = {
        "n": n, "sent_n": n, "skipped_n": 0, "skip_rate": 0.0, "deepseek_calls": n,
        "deepseek_call_reduction_vs_B": 0.0,
        "final_correct_n": sum(1 for r in rows if r["final_B"] == "correct"),
        "final_accuracy": round(sum(1 for r in rows if r["final_B"] == "correct") / n, 4) if n else None,
        "latency_p50": percentile([r["latency"]["B"] for r in rows], 0.50),
        "latency_p95": percentile([r["latency"]["B"] for r in rows], 0.95),
    }
    agg_A = {
        "n": n, "sent_n": 0, "skipped_n": n, "skip_rate": 1.0, "deepseek_calls": 0,
        "deepseek_call_reduction_vs_B": 1.0,
        "final_correct_n": len(corr),
        "final_accuracy": round(len(corr) / n, 4) if n else None,
        "latency_p50": percentile([r["latency"]["A"] for r in rows], 0.50),
        "latency_p95": percentile([r["latency"]["A"] for r in rows], 0.95),
    }
    agg_C = agg("sent_C", "final_C", "C")
    agg_D = agg("sent_D", "final_D", "D")
    for g in (agg_C, agg_D):
        g["final_accuracy_delta_vs_B_pp"] = round((g["final_accuracy"] - agg_B["final_accuracy"]) * 100, 2)
        g["latency_p50_change_vs_B"] = round((g["latency_p50"] - agg_B["latency_p50"]) / agg_B["latency_p50"] * 100, 2) if agg_B["latency_p50"] else None
        g["latency_p95_change_vs_B"] = round((g["latency_p95"] - agg_B["latency_p95"]) / agg_B["latency_p95"] * 100, 2) if agg_B["latency_p95"] else None

    out_rows = out_dir / "gate_results.jsonl"
    with out_rows.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(_json_safe(r), ensure_ascii=False) + "\n")
    metrics = {"n_valid": n, "w_model_n": len(wm), "correct_n": len(corr),
               "groups": {"A_no_review": agg_A, "B_full_review": agg_B, "C_rule_gate": agg_C, "D_joint_gate": agg_D},
               "thresholds": {"gate_miss_rate_max": 0.05, "final_accuracy_drop_vs_B_pp_max": 1.0}}
    (out_dir / "gate_metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(metrics["groups"], ensure_ascii=False, indent=1))
    return metrics


def main(argv=None):
    ap = argparse.ArgumentParser(description="116 模型能力错误专项评测 runner")
    ap.add_argument("--stage", required=True, choices=["run", "grade", "audit", "rerun", "selfeval", "gate"])
    ap.add_argument("--dataset", default="")
    ap.add_argument("--in", dest="in_path", default="")
    ap.add_argument("--out", dest="out_path", default="")
    ap.add_argument("--out-dir", default=str(DEFAULT_OUT))
    ap.add_argument("--tag", default="")
    ap.add_argument("--timeout", type=float, default=0)
    ap.add_argument("--ids", default="", help="逗号分隔的题目 id 过滤")
    ap.add_argument("--limit", type=int, default=0)
    # rerun / gate 相关
    ap.add_argument("--base", default="")
    ap.add_argument("--audit", default="")
    ap.add_argument("--rerun", default="")
    ap.add_argument("--selfeval", default="")
    ap.add_argument("--labels", default="")
    ap.add_argument("--rerun-labels", default="")
    ap.add_argument("--graded", default="")
    args = ap.parse_args(argv)

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    ids = [x.strip() for x in args.ids.split(",") if x.strip()] or None

    if args.stage == "run":
        tag = args.tag or "probe"
        dataset = args.dataset or str(DEFAULT_PROBE if tag == "probe" else DEFAULT_HOLDOUT)
        out_path = Path(args.out_path) if args.out_path else out_dir / f"{tag}_results.jsonl"
        timeout = args.timeout or CONFIG["base_timeout_s"]
        run_base(dataset, out_path, tag, timeout=timeout, ids=ids, limit=args.limit or None)
    elif args.stage == "grade":
        tag = args.tag or "probe"
        dataset = args.dataset or str(DEFAULT_PROBE if tag == "probe" else DEFAULT_HOLDOUT)
        in_path = Path(args.in_path) if args.in_path else out_dir / f"{tag}_results.jsonl"
        out_path = Path(args.out_path) if args.out_path else out_dir / f"{tag}_graded.jsonl"
        grade_file(dataset, in_path, out_path)
    elif args.stage == "audit":
        dataset = args.dataset or str(DEFAULT_HOLDOUT)
        in_path = Path(args.in_path) if args.in_path else out_dir / "base_results.jsonl"
        out_path = Path(args.out_path) if args.out_path else out_dir / "audit_results.jsonl"
        timeout = args.timeout or CONFIG["audit_timeout_s"]
        run_audit(dataset, in_path, out_path, timeout=timeout, ids=ids, limit=args.limit or None)
    elif args.stage == "rerun":
        dataset = args.dataset or str(DEFAULT_HOLDOUT)
        base_path = Path(args.base) if args.base else out_dir / "base_results.jsonl"
        audit_path = Path(args.audit) if args.audit else out_dir / "audit_results.jsonl"
        out_path = Path(args.out_path) if args.out_path else out_dir / "rerun_results.jsonl"
        run_rerun(dataset, base_path, audit_path, out_path,
                  timeout_invoke=args.timeout or CONFIG["base_timeout_s"],
                  timeout_audit=CONFIG["audit_timeout_s"], ids=ids)
    elif args.stage == "selfeval":
        base_path = Path(args.in_path) if args.in_path else out_dir / "base_results.jsonl"
        out_path = Path(args.out_path) if args.out_path else out_dir / "self_eval_results.jsonl"
        run_self_eval(base_path, out_path, timeout=args.timeout or 120, ids=ids)
    elif args.stage == "gate":
        dataset = args.dataset or str(DEFAULT_HOLDOUT)
        base_path = Path(args.base) if args.base else out_dir / "base_results.jsonl"
        audit_path = Path(args.audit) if args.audit else out_dir / "audit_results.jsonl"
        rerun_path = Path(args.rerun) if args.rerun else out_dir / "rerun_results.jsonl"
        self_path = Path(args.selfeval) if args.selfeval else out_dir / "self_eval_results.jsonl"
        labels_path = args.labels or str(out_dir / "labels.json")
        rerun_labels_path = args.rerun_labels or str(out_dir / "rerun_labels.json")
        graded_path = args.graded or str(out_dir / "base_graded.jsonl")
        compute_gate(out_dir, dataset, base_path, audit_path, rerun_path, self_path,
                     labels_path, rerun_labels_path, graded_path)


if __name__ == "__main__":
    main()
