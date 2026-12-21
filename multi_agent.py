# -*- coding: utf-8 -*-
"""可选的多 Agent 协同层：规划框架 → 多模型独立复核 → 人工确认标记。

设计原则：
1. 主回答仍由原 LangGraph/规则链路生成，本模块只做旁路复核，不篡改数字；
2. SQL 的数字真值来自数据库执行结果，RAG 来自证据段，不让 LLM 自证正确；
3. 多个复核模型（默认本地 qwen3:8b + qwen3:4b）彼此独立，和主生成模型分离；
4. 复核失败/模型分歧/高风险结果 → requires_human=True；
5. 通过 settings.MULTI_AGENT_ENABLED 开关控制，默认关闭，保证旧链路和评测不受影响。
"""
from __future__ import annotations

import json
import os
import re
from typing import Any, Callable

import settings

ALLOWED_AGENTS = {
    "sql_generator",
    "rag_retriever",
    "approval_rule_engine",
    "contract_review_agent",
    "verifier_models",
    "human_review",
}
ALLOWED_CHECKS = {
    "sql_readonly_whitelist",
    "db_execution_truth",
    "evidence_coverage",
    "number_grounding",
    "multi_model_consistency",
    "deterministic_rule",
    "human_confirmation",
}
DEFAULT_REVIEWERS = "ollama/qwen3:8b,ollama/qwen3:4b"
_NUM_RE = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?")


def _reviewer_specs() -> list[tuple[str, str]]:
    raw = os.getenv("MULTI_AGENT_REVIEWERS", DEFAULT_REVIEWERS)
    out = []
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        if "/" in item:
            provider, model = item.split("/", 1)
        else:
            provider, model = "ollama", item
        out.append((provider.strip().lower(), model.strip()))
    return out


def build_llm(provider: str, model: str):
    """按 provider/model 构建独立模型客户端。"""
    if provider == "openai":
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(
            model=model or settings.OPENAI_MODEL,
            base_url=settings.OPENAI_BASE_URL,
            api_key=settings.OPENAI_API_KEY,
            temperature=0.0,
            timeout=120.0,
        )
    from langchain_ollama import ChatOllama

    return ChatOllama(
        model=model or settings.LLM_MODEL,
        base_url=settings.OLLAMA_URL,
        temperature=0.0,
        client_kwargs={"timeout": 120.0},
    )


def _content_of(resp: Any) -> str:
    if isinstance(resp, str):
        return resp
    return str(getattr(resp, "content", resp))


def _parse_json_object(text: str) -> dict:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    if "```" in text:
        parts = text.split("```")
        if len(parts) >= 3:
            text = parts[1]
        text = text.replace("json", "", 1) if text.lstrip().startswith("json") else text
    text = text.strip()
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    m = re.search(r"\{.*\}", text, flags=re.S)
    if m:
        obj = json.loads(m.group(0))
        if isinstance(obj, dict):
            return obj
    raise ValueError("模型输出不是 JSON 对象")


def default_plan(question: str, intent: str) -> dict:
    """无 LLM/LLM 失败时的确定性模板计划（也用来兜底规划节点）。"""
    intent = (intent or "chat").lower()
    mapping = {
        "sql": (
            ["sql_generator", "verifier_models", "human_review"],
            ["sql_readonly_whitelist", "db_execution_truth", "multi_model_consistency", "human_confirmation"],
        ),
        "rag": (
            ["rag_retriever", "verifier_models", "human_review"],
            ["evidence_coverage", "number_grounding", "multi_model_consistency", "human_confirmation"],
        ),
        "rule": (
            ["approval_rule_engine", "verifier_models", "human_review"],
            ["deterministic_rule", "multi_model_consistency", "human_confirmation"],
        ),
        "agent": (
            ["contract_review_agent", "verifier_models", "human_review"],
            ["deterministic_rule", "multi_model_consistency", "human_confirmation"],
        ),
        "chat": (["human_review"], ["human_confirmation"]),
    }
    steps, checks = mapping.get(intent, mapping["chat"])
    return {
        "question": question,
        "intent": intent,
        "framework": "financial_qa_multi_agent_v1",
        "steps": [
            {"agent": a, "purpose": {
                "sql_generator": "只读 SQL 生成与执行",
                "rag_retriever": "制度证据检索与回答",
                "approval_rule_engine": "审批权限规则匹配",
                "contract_review_agent": "合同风险体检",
                "verifier_models": "独立模型交叉复核",
                "human_review": "高风险/分歧结果人工确认",
            }.get(a, a)}
            for a in steps
        ],
        "required_checks": checks,
        "planner_source": "template_fallback",
    }


def build_plan(question: str, intent: str, planner_llm: Any = None) -> dict:
    """让规划 LLM 产出受约束的执行框架；非法/失败自动退回模板。"""
    fallback = default_plan(question, intent)
    if planner_llm is None:
        return fallback
    prompt = f"""你是财务问答系统的规划 Agent。根据用户问题和链路提示，给出一个受约束的执行框架。
只允许使用这些 agent：{sorted(ALLOWED_AGENTS)}
只允许这些检查：{sorted(ALLOWED_CHECKS)}
只输出 JSON：
{{"framework":"financial_qa_multi_agent_v1","steps":[{{"agent":"...","purpose":"..."}}],"required_checks":["..."],"risk_notes":["..."]}}
不要编造数字，不要改变意图；若不确定使用模板。用户问题：{question}
链路提示 intent={intent}"""
    try:
        obj = _parse_json_object(_content_of(planner_llm.invoke(prompt)))
        steps = []
        for s in obj.get("steps", []):
            if not isinstance(s, dict):
                continue
            agent = str(s.get("agent", "")).strip()
            if agent in ALLOWED_AGENTS:
                steps.append({"agent": agent, "purpose": str(s.get("purpose", ""))[:120]})
        checks = [str(c) for c in obj.get("required_checks", []) if str(c) in ALLOWED_CHECKS]
        if not steps:
            return fallback
        # 强制保留人工确认步骤，避免模型规划出“全自动财务结论”
        if "human_review" not in {s["agent"] for s in steps}:
            steps.append({"agent": "human_review", "purpose": "关键结果人工确认"})
        if "human_confirmation" not in checks:
            checks.append("human_confirmation")
        return {
            "question": question,
            "intent": (intent or "chat").lower(),
            "framework": "financial_qa_multi_agent_v1",
            "steps": steps,
            "required_checks": checks,
            "risk_notes": [str(x)[:160] for x in obj.get("risk_notes", [])][:5],
            "planner_source": "llm",
        }
    except Exception:
        return fallback


def deterministic_checks(question: str, result: dict) -> dict:
    """不依赖 LLM 的硬检查，返回检查明细与是否需要人工确认。"""
    intent = str(result.get("intent", "") or "").lower()
    answer = str(result.get("answer", "") or "")
    source = str(result.get("source", "") or "")
    sql = str(result.get("sql", "") or "")
    sources = result.get("sources") or []
    checks: list[dict] = []

    def add(name: str, passed: bool, detail: str):
        checks.append({"name": name, "passed": bool(passed), "detail": detail})

    add("answer_present", bool(answer.strip()), "回答非空" if answer.strip() else "回答为空")
    add("source_present", bool(source.strip()), source or "无来源标签")

    db_truth = False
    if intent == "sql":
        sql_ok = bool(sql.strip()) and not source.startswith("SQL-FAIL")
        add("sql_present", sql_ok, "SQL 已生成" if sql.strip() else "缺少 SQL")
        db_truth = sql_ok and source.startswith("SQL查询")
        add("db_execution_truth", db_truth, "数字来自数据库执行结果" if db_truth else f"来源={source or '空'}")
    elif intent == "rag":
        has_evidence = bool(sources)
        add("evidence_coverage", has_evidence, f"sources={len(sources)}")
        has_cite = "【参考来源】" in answer
        add("number_grounding", has_evidence and has_cite,
            "有证据段与参考来源" if has_evidence and has_cite else "缺少证据段或参考来源")
    elif intent in ("rule", "agent"):
        add("deterministic_rule", bool(source.strip()), f"确定性路径：{source}")
        db_truth = True  # 规则引擎/合同 Agent 走确定性分支，非 LLM 自证

    high_risk = intent in ("sql", "rule", "agent")
    if intent == "rag" and _NUM_RE.search(answer):
        high_risk = True
    requires_human = high_risk
    add("human_confirmation", not high_risk,
        "高风险/关键数字，需要用户确认" if high_risk else "无需人工确认")
    failed = [c for c in checks if not c["passed"] and c["name"] != "human_confirmation"]
    # db_execution_truth 为真表明有独立真值；但人工确认仍是最终闸门
    deterministic_pass = not failed
    return {
        "checks": checks,
        "deterministic_pass": deterministic_pass,
        "db_truth": db_truth,
        "high_risk": high_risk,
        "requires_human": requires_human or not deterministic_pass,
        "failed": failed,
    }


REVIEW_PROMPT = """你是独立的财务复核模型，不是回答生成模型。请检查下面的回答是否存在：
1) 无依据数字或与 SQL/证据不一致；2) 口径、表关系、审批规则风险；3) 幻觉或过度承诺。
不要自己编造数字；数据库执行结果和制度证据才是真值。只输出 JSON：
{{"verdict":"pass" 或 "flag", "numeric_issue": true/false, "reasons":["..."], "suggested_fix":"..."}}
问题：{question}
路由 intent：{intent}
来源 label：{source}
SQL：{sql}
证据数量：{sources_count}
待复核回答：
{answer}"""


def run_reviewers(payload: dict, reviewer_llms: list[tuple[str, Any]] | None) -> list[dict]:
    """调用多个独立复核模型；单个失败不拖垮其余，但会触发人工确认。"""
    if not reviewer_llms:
        return []
    prompt = REVIEW_PROMPT.format(
        question=payload.get("question", ""),
        intent=payload.get("intent", ""),
        source=payload.get("source", ""),
        sql=payload.get("sql", ""),
        sources_count=len(payload.get("sources") or []),
        answer=payload.get("answer", ""),
    )
    out = []
    for name, llm in reviewer_llms:
        try:
            obj = _parse_json_object(_content_of(llm.invoke(prompt)))
            verdict = str(obj.get("verdict", "flag")).lower()
            if verdict not in ("pass", "flag"):
                verdict = "flag"
            out.append({
                "model": name,
                "verdict": verdict,
                "numeric_issue": bool(obj.get("numeric_issue", False)),
                "reasons": [str(x)[:200] for x in obj.get("reasons", [])][:5],
                "suggested_fix": str(obj.get("suggested_fix", ""))[:300],
            })
        except Exception as e:
            out.append({
                "model": name,
                "verdict": "error",
                "numeric_issue": True,
                "reasons": [f"复核失败: {str(e)[:160]}"],
                "suggested_fix": "",
            })
    return out


def evaluate_result(
    question: str,
    result: dict,
    *,
    planner_llm: Any = None,
    reviewer_llms: list[tuple[str, Any]] | None = None,
) -> dict:
    """对一条回答做框架规划 + 多模型复核 + 人工确认判定；绝不修改原回答。"""
    intent = str(result.get("intent", "") or "")
    plan = build_plan(question, intent, planner_llm=planner_llm)
    det = deterministic_checks(question, result)
    payload = {
        "question": question,
        "intent": intent,
        "source": result.get("source", ""),
        "sql": result.get("sql", ""),
        "answer": result.get("answer", ""),
        "sources": result.get("sources") or [],
    }
    reviews = run_reviewers(payload, reviewer_llms)
    disagreements = len({r["verdict"] for r in reviews}) > 1
    any_flag = any(r["verdict"] != "pass" or r.get("numeric_issue") for r in reviews)
    reviewer_error = any(r["verdict"] == "error" for r in reviews)
    if not reviews:
        consensus = "not_run"
        verdict = "degraded"
        requires_human = True
        reason = "未配置或未执行复核模型"
    elif any_flag or disagreements or reviewer_error:
        consensus = "flag"
        verdict = "flag"
        requires_human = True
        reason = "存在模型分歧/复核标记/复核失败"
    else:
        consensus = "pass"
        verdict = "pass" if det["deterministic_pass"] else "flag"
        requires_human = bool(det["requires_human"])
        reason = "多模型一致通过" if verdict == "pass" else "确定性检查未通过"

    if not det["deterministic_pass"] and verdict != "degraded":
        verdict = "flag"
        requires_human = True
        reason = "确定性检查未通过：" + ", ".join(c["name"] for c in det["failed"])

    return {
        "enabled": True,
        "framework": plan.get("framework"),
        "plan": plan,
        "deterministic_checks": det["checks"],
        "deterministic_pass": det["deterministic_pass"],
        "reviewers": reviews,
        "consensus": consensus,
        "verdict": verdict,
        "requires_human": requires_human,
        "human_confirmation": "pending" if requires_human else "not_required",
        "reason": reason,
        "note": "LLM 复核不是数字真值；SQL 以数据库执行结果、RAG 以证据段、高风险以人工确认为准",
    }
