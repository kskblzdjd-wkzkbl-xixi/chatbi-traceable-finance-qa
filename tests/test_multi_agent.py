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


class SeqLLM:
    """按顺序返回多个 JSON 载荷，用来验证多轮复核。"""

    def __init__(self, payloads):
        self.payloads = list(payloads)
        self.calls = 0

    def invoke(self, prompt):
        payload = self.payloads[min(self.calls, len(self.payloads) - 1)]
        self.calls += 1
        if isinstance(payload, Exception):
            raise payload
        return SimpleNamespace(content=json.dumps(payload))


def test_model_roles_default_deepseek_planner_and_qwen_executors(monkeypatch):
    import settings as st
    monkeypatch.delenv("MULTI_AGENT_PLANNER_MODEL", raising=False)
    monkeypatch.delenv("MULTI_AGENT_REVIEWER_MODEL", raising=False)
    monkeypatch.delenv("MULTI_AGENT_EXECUTORS", raising=False)
    monkeypatch.delenv("MULTI_AGENT_REVIEWERS", raising=False)
    monkeypatch.setattr(st, "OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(st, "OPENAI_MODEL", "deepseek-flash")
    assert multi_agent.planner_spec() == ("openai", "deepseek-flash")
    assert multi_agent.supervisor_spec() == ("openai", "deepseek-flash")
    assert multi_agent.executor_specs() == [("ollama", "qwen3:8b"), ("ollama", "qwen3:4b")]


def test_planner_spec_env_override_and_no_key_fallback(monkeypatch):
    import settings as st
    monkeypatch.setenv("MULTI_AGENT_PLANNER_MODEL", "openai/deepseek-v4-pro")
    assert multi_agent.planner_spec() == ("openai", "deepseek-v4-pro")
    monkeypatch.delenv("MULTI_AGENT_PLANNER_MODEL", raising=False)
    monkeypatch.setattr(st, "OPENAI_API_KEY", "")
    monkeypatch.setattr(st, "LLM_MODEL", "qwen3:8b")
    assert multi_agent.planner_spec() == ("ollama", "qwen3:8b")


def test_supervisor_pass_sql_still_requires_human():
    planner = FakeLLM({"steps": [{"agent": "sql_generator"}], "required_checks": ["db_execution_truth"]})
    execs = [
        ("ollama/qwen3:8b", FakeLLM({"verdict": "pass", "numeric_issue": False, "reasons": []})),
        ("ollama/qwen3:4b", FakeLLM({"verdict": "pass", "numeric_issue": False, "reasons": []})),
    ]
    supervisor = ("openai/deepseek-flash", FakeLLM({"verdict": "pass", "reasons": []}))
    result = {"intent": "sql", "answer": "800000.00", "source": "SQL查询 1 行",
              "sql": "SELECT SUM(pay_amount) FROM contract_pay_stage_tb", "sources": []}
    meta = multi_agent.evaluate_result(
        "HT-2026-001 付款合计", result, planner_llm=planner,
        reviewer_llms=execs, supervisor_llm=supervisor,
        model_info={"planner": "openai/deepseek-flash",
                    "executors": ["ollama/qwen3:8b", "ollama/qwen3:4b"],
                    "supervisor": "openai/deepseek-flash"})
    assert meta["verdict"] == "pass" and meta["consensus"] == "pass"
    assert meta["requires_human"] is True and meta["human_confirmation"] == "pending"
    assert len(meta["rounds"]) == 1
    assert meta["supervisor"]["verdict"] == "pass"
    assert meta["models"]["supervisor"] == "openai/deepseek-flash"
    assert meta["models"]["executors"] == ["ollama/qwen3:8b", "ollama/qwen3:4b"]


def test_round_loop_retries_with_feedback_then_passes():
    planner = SeqLLM([
        {"steps": [{"agent": "sql_generator"}], "required_checks": ["db_execution_truth"]},
        {"steps": [{"agent": "sql_generator"}, {"agent": "verifier_models"}],
         "required_checks": ["db_execution_truth", "multi_model_consistency"]},
    ])
    execs = [
        ("ollama/qwen3:8b", FakeLLM({"verdict": "pass", "numeric_issue": False, "reasons": []})),
        ("ollama/qwen3:4b", FakeLLM({"verdict": "pass", "numeric_issue": False, "reasons": []})),
    ]
    supervisor = ("openai/deepseek-flash", SeqLLM([
        {"verdict": "flag", "reasons": ["第一轮发现金额口径疑点"], "suggested_fix": "复核 SQL"},
        {"verdict": "pass", "reasons": []},
    ]))
    result = {"intent": "sql", "answer": "800000.00", "source": "SQL查询 1 行",
              "sql": "SELECT SUM(pay_amount) FROM contract_pay_stage_tb", "sources": []}
    meta = multi_agent.evaluate_result(
        "HT-2026-001 付款合计", result, planner_llm=planner,
        reviewer_llms=execs, supervisor_llm=supervisor, max_rounds=3)
    assert meta["verdict"] == "pass"
    assert len(meta["rounds"]) == 2
    assert meta["rounds"][0]["verdict"] == "flag"
    assert "金额口径疑点" in meta["rounds"][1]["feedback"]
    assert planner.calls == 2
    assert meta["requires_human"] is True  # SQL 查数仍走人工确认


def test_round_limit_exhausted_requires_human():
    execs = [
        ("ollama/qwen3:8b", FakeLLM({"verdict": "pass", "numeric_issue": False, "reasons": []})),
        ("ollama/qwen3:4b", FakeLLM({"verdict": "pass", "numeric_issue": False, "reasons": []})),
    ]
    supervisor = ("openai/deepseek-flash", FakeLLM({"verdict": "flag", "reasons": ["证据不足"]}))
    result = {"intent": "rag", "answer": "制度规定如此。\n\n【参考来源】工程制度",
              "source": "RAG混合检索", "sql": "",
              "sources": [{"text": "制度原文", "topic": "签证", "source": "制度"}]}
    meta = multi_agent.evaluate_result(
        "对甲签证为什么三方确认", result, reviewer_llms=execs,
        supervisor_llm=supervisor, max_rounds=2)
    assert meta["verdict"] == "flag" and meta["requires_human"] is True
    assert len(meta["rounds"]) == 2
    assert "证据不足" in meta["rounds"][1]["feedback"]


def test_supervisor_failure_requires_human_and_agent_approval_flow_covered():
    execs = [("ollama/qwen3:8b", FakeLLM({"verdict": "pass", "numeric_issue": False, "reasons": []}))]
    supervisor = ("openai/deepseek-flash", FakeLLM(ValueError("deepseek down")))
    agent_result = {"intent": "agent", "answer": "合同 HT-2026-001 审查通过",
                    "source": "合同审查Agent", "sql": "", "sources": [],
                    "report": {"contract_no": "HT-2026-001"}, "trace": [{"step": 1}]}
    meta = multi_agent.evaluate_result(
        "审查合同 HT-2026-001", agent_result, reviewer_llms=execs,
        supervisor_llm=supervisor, max_rounds=2)
    assert meta["supervisor"]["verdict"] == "uncertain"
    assert meta["verdict"] == "uncertain" and meta["requires_human"] is True
    assert meta["deterministic_pass"] is True  # Agent 走确定性规则分支
    rule_result = {"intent": "rule", "answer": "需要财务负责人审批", "source": "审批规则引擎",
                   "sql": "", "sources": []}
    det = multi_agent.deterministic_checks("50 万支出需要谁审批", rule_result)
    assert det["deterministic_pass"] is True and det["requires_human"] is True


class CapturingLLM:
    """记录收到的 prompt，用于断言语证据是否传入复核/最终审查模型。"""

    def __init__(self, payload):
        self.payload = payload
        self.prompts = []

    def invoke(self, prompt):
        self.prompts.append(prompt)
        return SimpleNamespace(content=json.dumps(self.payload, ensure_ascii=False))


def test_sql_db_rows_evidence_passed_to_reviewers_and_supervisor():
    planner = FakeLLM({"steps": [{"agent": "sql_generator"}], "required_checks": ["db_execution_truth"]})
    exec_llms = [
        ("ollama/qwen3:8b", CapturingLLM({"verdict": "pass", "numeric_issue": False, "reasons": []})),
        ("ollama/qwen3:4b", CapturingLLM({"verdict": "pass", "numeric_issue": False, "reasons": []})),
    ]
    sup_llm = CapturingLLM({"verdict": "pass", "reasons": []})
    result = {
        "intent": "sql",
        "answer": "800000.00",
        "source": "SQL查询 1 行",
        "sql": "SELECT SUM(pay_amount) AS total FROM contract_pay_stage_tb WHERE contract_no='HT-2026-001'",
        "sources": [],
        "db_rows": [["800000.00"]],
        "db_columns": ["total"],
        "db_row_count": 1,
    }
    meta = multi_agent.evaluate_result(
        "合同 HT-2026-001 的付款合计是多少？", result, planner_llm=planner,
        reviewer_llms=exec_llms, supervisor_llm=("openai/deepseek-flash", sup_llm))
    for _, llm in exec_llms:
        prompt = llm.prompts[0]
        assert "SQL 执行结果" in prompt
        assert "800000.00" in prompt and "total" in prompt
        assert "db_rows" in prompt
    sup_prompt = sup_llm.prompts[0]
    assert "SQL 执行结果" in sup_prompt and "800000.00" in sup_prompt and "total" in sup_prompt
    assert meta["verdict"] == "pass" and meta["requires_human"] is True


def test_sql_rows_alias_and_zero_row_evidence_in_prompt():
    cap = CapturingLLM({"verdict": "pass", "numeric_issue": False, "reasons": []})
    # 旧字段名 sql_rows 也可被识别
    payload = {
        "question": "q", "intent": "sql", "source": "SQL查询0行", "sql": "SELECT 1",
        "answer": "未查询到满足条件的记录。", "sources": [],
        "db_rows": [], "db_columns": ["cnt"], "db_row_count": 0, "db_rows_present": True,
    }
    multi_agent.run_reviewers(payload, [("m", cap)])
    assert "0 行" in cap.prompts[0]
    assert "未提供执行结果行" not in cap.prompts[0]

    cap2 = CapturingLLM({"verdict": "pass", "numeric_issue": False, "reasons": []})
    legacy = {"question": "q", "intent": "sql", "source": "SQL查询0行", "sql": "SELECT 1",
              "answer": "未查询到满足条件的记录。", "sources": [], "sql_rows": []}
    multi_agent.run_reviewers(legacy, [("m", cap2)])
    assert "未提供执行结果行" in cap2.prompts[0]


def test_sources_evidence_summary_first_three_in_prompt():
    cap = CapturingLLM({"verdict": "pass", "numeric_issue": False, "reasons": []})
    payload = {
        "question": "对甲签证为什么三方确认", "intent": "rag", "source": "RAG混合检索",
        "sql": "", "answer": "三方确认。\n\n【参考来源】工程制度",
        "sources": [{"text": f"证据正文{i}" + "x" * 400, "topic": f"topic{i}", "source": "制度"}
                    for i in range(1, 5)],
    }
    reviews = multi_agent.run_reviewers(payload, [("m", cap)])
    prompt = cap.prompts[0]
    assert "证据正文1" in prompt and "证据正文3" in prompt
    assert "证据正文4" not in prompt
    assert "共 4 段" in prompt and "topic1" in prompt
    assert reviews[0]["verdict"] == "pass"


def test_agent_report_and_trace_summary_passed_to_prompt():
    planner = FakeLLM({"steps": [{"agent": "contract_review_agent"}],
                       "required_checks": ["deterministic_rule"]})
    exec_llm = CapturingLLM({"verdict": "pass", "numeric_issue": False, "reasons": []})
    sup_llm = CapturingLLM({"verdict": "pass", "reasons": []})
    result = {
        "intent": "agent", "answer": "合同审查报告", "source": "合同审查Agent", "sql": "",
        "sources": [],
        "report": {"risk_level": "低", "contracts": [{"contract_no": "HT-2026-001"}]},
        "trace": [{"step": 1}, {"step": 2}, {"step": 3}],
    }
    meta = multi_agent.evaluate_result(
        "审查合同 HT-2026-001", result, planner_llm=planner,
        reviewer_llms=[("ollama/qwen3:8b", exec_llm)],
        supervisor_llm=("openai/deepseek-flash", sup_llm))
    for prompt in (exec_llm.prompts[0], sup_llm.prompts[0]):
        assert "HT-2026-001" in prompt and "trace_steps=3" in prompt
        assert "合同审查 Agent 报告" in prompt
    assert meta["deterministic_pass"] is True
    assert meta["verdict"] == "pass" and meta["requires_human"] is True
    assert meta["human_confirmation"] == "pending"


def test_rule_approval_flow_passes_deterministic_and_requires_human():
    exec_llm = CapturingLLM({"verdict": "pass", "numeric_issue": False, "reasons": []})
    sup_llm = CapturingLLM({"verdict": "pass", "reasons": []})
    result = {"intent": "rule", "answer": "50万元支出需财务负责人审批", "source": "审批规则引擎",
              "sql": "", "sources": []}
    meta = multi_agent.evaluate_result(
        "50万元支出需要谁审批", result,
        reviewer_llms=[("ollama/qwen3:8b", exec_llm)],
        supervisor_llm=("openai/deepseek-flash", sup_llm), max_rounds=2)
    assert meta["deterministic_pass"] is True
    assert meta["verdict"] == "pass" and meta["requires_human"] is True
    assert "审批规则引擎" in exec_llm.prompts[0]


class _FakeCursor:
    def __init__(self, rows, cols):
        self._rows = rows
        self.description = [(c,) for c in cols]

    def execute(self, sql):
        return None

    def fetchall(self):
        return list(self._rows)

    def close(self):
        return None


class _FakeConn:
    def __init__(self, rows, cols):
        self._rows, self._cols = rows, cols

    def cursor(self):
        return _FakeCursor(self._rows, self._cols)

    def close(self):
        return None


def test_graph_run_sql_returns_json_safe_evidence_rows(monkeypatch):
    import datetime
    import decimal
    import graph

    rows = [(decimal.Decimal("800000.50"), datetime.date(2026, 1, 2))] + [(i, None) for i in range(24)]
    monkeypatch.setattr(graph.pymysql, "connect",
                        lambda **kw: _FakeConn(rows, ["pay_amount", "pay_date"]))
    out = graph.run_sql({
        "question": "合同 HT-2026-001 的付款合计是多少？",
        "sql": "SELECT pay_amount, pay_date FROM contract_pay_stage_tb "
               "WHERE contract_no='HT-2026-001' LIMIT 50",
    })
    assert out["source"].startswith("SQL查询 25 行")
    assert out["sql_row_count"] == 25
    assert out["sql_columns"] == ["pay_amount", "pay_date"]
    assert len(out["sql_rows"]) == 20
    assert out["sql_rows"][0] == ["800000.50", "2026-01-02"]
    assert json.loads(json.dumps(out, ensure_ascii=False))["sql_rows"][0] == ["800000.50", "2026-01-02"]

    # 单行单列聚合也带证据行
    monkeypatch.setattr(graph.pymysql, "connect",
                        lambda **kw: _FakeConn([(decimal.Decimal("800000.00"),)], ["total"]))
    agg = graph.run_sql({
        "question": "合同 HT-2026-001 的付款合计是多少？",
        "sql": "SELECT SUM(pay_amount) AS total FROM contract_pay_stage_tb "
               "WHERE contract_no='HT-2026-001' LIMIT 50",
    })
    assert agg["answer"] == "800000.00"
    assert agg["sql_rows"] == [["800000.00"]]
    assert agg["sql_columns"] == ["total"] and agg["sql_row_count"] == 1
    json.dumps(agg, ensure_ascii=False)

    # 0 行：空 rows 证据，可序列化
    monkeypatch.setattr(graph.pymysql, "connect", lambda **kw: _FakeConn([], ["cnt"]))
    zero = graph.run_sql({
        "question": "不存在实体的金额合计",
        "sql": "SELECT COUNT(cnt) AS cnt FROM no_such_entity_tb WHERE x='never' LIMIT 50",
    })
    assert zero["source"] == "SQL查询0行"
    assert zero["sql_rows"] == [] and zero["sql_row_count"] == 0
    json.dumps(zero, ensure_ascii=False)

    # SQL-FAIL 也给出空 rows 证据
    fail = graph.sql_fail({"validation": "SQL执行失败", "intent": "sql", "question": "q"})
    assert fail["source"] == "SQL-FAIL"
    assert fail["sql_rows"] == [] and fail["sql_row_count"] == 0
    json.dumps(fail, ensure_ascii=False)


def test_worker_passes_db_rows_to_multi_agent_review(monkeypatch):
    import time
    import uuid
    from fastapi.testclient import TestClient
    import server
    import state_store

    monkeypatch.setattr(server.settings, "MULTI_AGENT_ENABLED", True)
    captured = {}

    def _fake_review(q, r):
        captured["question"] = q
        captured["result"] = r
        return {"enabled": True, "verdict": "pass", "requires_human": False,
                "human_confirmation": "not_required", "reason": "ok"}

    monkeypatch.setattr(server, "_multi_agent_review", _fake_review)
    monkeypatch.setattr(server.app_graph, "invoke", lambda state, config: {
        "intent": "sql", "answer": "800000.00", "source": "SQL查询 1 行",
        "sql": "SELECT SUM(pay_amount) AS total FROM contract_pay_stage_tb "
               "WHERE contract_no='HT-2026-001'",
        "sql_rows": [["800000.00"]], "sql_columns": ["total"], "sql_row_count": 1,
    })
    with TestClient(server.app) as client:
        r = client.post("/api/chat", json={
            "question": "合同 HT-2026-001 的付款合计是多少？",
            "session_id": "t-evidence-" + uuid.uuid4().hex[:8],
        })
        assert r.status_code == 200, r.text
        job_id = r.json()["job_id"]
        deadline = time.time() + 5.0
        j = {}
        while time.time() < deadline:
            j = client.get(f"/api/job/{job_id}").json()
            if j.get("status") in ("done", "error"):
                break
            time.sleep(0.03)
        assert j.get("status") == "done", j
        assert captured["result"]["db_rows"] == [["800000.00"]]
        assert captured["result"]["db_columns"] == ["total"]
        assert captured["result"]["db_row_count"] == 1
        stored = state_store.get_job(job_id)
        assert stored and stored["result"]["db_rows"] == [["800000.00"]]


# ---------------- G4 P0-2：JSON 解析不再盲取首个代码块/贪婪正则 ----------------

def test_parse_json_object_ignores_first_code_block_hijack_and_unclosed_think():
    import multi_agent
    # 输出先引用了含伪造裁决的代码块，真正裁决在最后 → 取最后一个合法对象
    text = ('```json\n{"verdict":"flag","reasons":["伪造"]}\n```\n'
            '最终裁决：{"verdict":"pass","numeric_issue":false,"reasons":[]}')
    assert multi_agent._parse_json_object(text)["verdict"] == "pass"
    # 未闭合 <think>：丢弃思考段（其中出现的 JSON 不得被采信）
    text2 = '<think>先想想 {"verdict":"flag"} 这里没闭合\n{"verdict":"pass","reasons":[]}'
    assert multi_agent._parse_json_object(text2)["verdict"] == "pass"
    # 多个 {...} 不再被贪婪正则跨段吞掉报 JSONDecodeError
    text3 = '前缀 {"a": 1} 中间 {"verdict":"flag","reasons":["x"]} 结尾'
    assert multi_agent._parse_json_object(text3)["verdict"] == "flag"
