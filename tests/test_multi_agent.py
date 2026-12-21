# -*- coding: utf-8 -*-
import json
from types import SimpleNamespace

import multi_agent


class FakeLLM:
    def __init__(self, payload):
        self.payload = payload

    def invoke(self, prompt):
        if isinstance(self.payload, Exception):
            raise self.payload
        return SimpleNamespace(content=json.dumps(self.payload))


def test_default_plan_has_human_confirmation():
    plan = multi_agent.default_plan("合同付款合计", "sql")
    agents = [s["agent"] for s in plan["steps"]]
    assert "sql_generator" in agents
    assert "human_review" in agents
    assert "human_confirmation" in plan["required_checks"]
    assert plan["planner_source"] == "template_fallback"


def test_build_plan_filters_unknown_and_forces_human():
    planner = FakeLLM({
        "steps": [
            {"agent": "sql_generator", "purpose": "生成只读 SQL"},
            {"agent": "evil_shell", "purpose": "越权执行"},
        ],
        "required_checks": ["db_execution_truth", "not_allowed"],
    })
    plan = multi_agent.build_plan("某合同付款多少", "sql", planner_llm=planner)
    agents = [s["agent"] for s in plan["steps"]]
    assert agents == ["sql_generator", "human_review"]
    assert "db_execution_truth" in plan["required_checks"]
    assert "human_confirmation" in plan["required_checks"]
    assert "not_allowed" not in plan["required_checks"]
    assert plan["planner_source"] == "llm"


def test_build_plan_falls_back_on_bad_json():
    plan = multi_agent.build_plan("问题", "rag", planner_llm=FakeLLM(ValueError("bad")))
    assert plan["planner_source"] == "template_fallback"
    assert any(s["agent"] == "rag_retriever" for s in plan["steps"])


def test_sql_deterministic_truth_and_human_required():
    result = {
        "intent": "sql",
        "answer": "123.45",
        "source": "SQL查询 1 行",
        "sql": "SELECT SUM(pay_amount) FROM contract_pay_stage_tb",
        "sources": [],
    }
    det = multi_agent.deterministic_checks("HT-2026-001 付款合计多少", result)
    assert det["deterministic_pass"] is True
    assert det["db_truth"] is True
    assert det["requires_human"] is True


def test_rag_missing_evidence_flagged():
    result = {
        "intent": "rag",
        "answer": "根据制度应该三方确认。",
        "source": "RAG混合检索(向量+BM25)",
        "sql": "",
        "sources": [],
    }
    det = multi_agent.deterministic_checks("对甲签证为什么三方确认", result)
    assert det["deterministic_pass"] is False
    assert det["requires_human"] is True
    assert any(c["name"] == "evidence_coverage" and not c["passed"] for c in det["checks"])


def test_rag_with_evidence_and_no_numbers_can_skip_human():
    result = {
        "intent": "rag",
        "answer": "对甲签证需三方确认。\n\n【参考来源】工程管理制度",
        "source": "RAG混合检索(向量+BM25)",
        "sql": "",
        "sources": [{"text": "三方确认", "topic": "签证", "source": "制度"}],
    }
    det = multi_agent.deterministic_checks("对甲签证为什么三方确认", result)
    assert det["deterministic_pass"] is True
    assert det["requires_human"] is False


def test_evaluate_result_pass_reviewers_still_marks_human_for_sql():
    planner = FakeLLM({"steps": [{"agent": "sql_generator"}], "required_checks": ["db_execution_truth"]})
    reviewers = [
        ("ollama/qwen3:8b", FakeLLM({"verdict": "pass", "numeric_issue": False, "reasons": []})),
        ("ollama/qwen3:4b", FakeLLM({"verdict": "pass", "numeric_issue": False, "reasons": []})),
    ]
    result = {"intent": "sql", "answer": "123.45", "source": "SQL查询 1 行",
              "sql": "SELECT SUM(pay_amount) FROM contract_pay_stage_tb", "sources": []}
    meta = multi_agent.evaluate_result("HT-2026-001 付款合计", result, planner_llm=planner, reviewer_llms=reviewers)
    assert meta["verdict"] == "pass"
    assert meta["consensus"] == "pass"
    assert meta["requires_human"] is True
    assert meta["human_confirmation"] == "pending"
    assert len(meta["reviewers"]) == 2


def test_evaluate_result_flag_on_disagreement():
    reviewers = [
        ("m1", FakeLLM({"verdict": "pass", "numeric_issue": False, "reasons": []})),
        ("m2", FakeLLM({"verdict": "flag", "numeric_issue": True, "reasons": ["金额无依据"]})),
    ]
    result = {"intent": "sql", "answer": "999", "source": "SQL查询 1 行",
              "sql": "SELECT 1", "sources": []}
    meta = multi_agent.evaluate_result("付款多少", result, reviewer_llms=reviewers)
    assert meta["verdict"] == "flag"
    assert meta["requires_human"] is True
    assert meta["consensus"] == "flag"


def test_evaluate_result_degraded_without_reviewers():
    result = {"intent": "rag", "answer": "答案", "source": "RAG", "sql": "", "sources": []}
    meta = multi_agent.evaluate_result("制度问题", result, reviewer_llms=[])
    assert meta["verdict"] == "degraded"
    assert meta["requires_human"] is True
    assert meta["human_confirmation"] == "pending"


def test_reviewer_error_marks_flag():
    reviewers = [("m1", FakeLLM(ValueError("model down")))]
    reviews = multi_agent.run_reviewers({"question": "q", "answer": "a"}, reviewers)
    assert reviews[0]["verdict"] == "error"
    assert reviews[0]["numeric_issue"] is True
