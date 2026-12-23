# -*- coding: utf-8 -*-
"""multi_agent 并发复核、客户端缓存、超时与轻量熔断单测（全部使用 fake 客户端，不发起网络请求）。"""
import json
import threading
from types import SimpleNamespace

import multi_agent


class _RespLLM:
    def __init__(self, payload=None, exc=None):
        self.payload = payload
        self.exc = exc
        self.calls = 0

    def invoke(self, prompt):
        self.calls += 1
        if self.exc is not None:
            raise self.exc
        return SimpleNamespace(content=json.dumps(self.payload, ensure_ascii=False))


def test_run_reviewers_empty_and_none_return_empty():
    assert multi_agent.run_reviewers({"question": "q", "answer": "a"}, []) == []
    assert multi_agent.run_reviewers({"question": "q", "answer": "a"}, None) == []


def test_run_reviewers_concurrent_order_and_error_isolation():
    """三个复核模型必须真正并发（Barrier 汇合），顺序与输入一致，单模型异常不影响其他。"""
    barrier = threading.Barrier(3, timeout=3.0)

    class _BarrierLLM:
        def __init__(self, payload=None, exc=None):
            self.payload = payload
            self.exc = exc
            self.calls = 0

        def invoke(self, prompt):
            self.calls += 1
            barrier.wait()  # 串行执行会超时触发 BrokenBarrierError → 该模型变成 error
            if self.exc is not None:
                raise self.exc
            return SimpleNamespace(content=json.dumps(self.payload))

    llms = [
        ("m1", _BarrierLLM({"verdict": "pass", "numeric_issue": False, "reasons": []})),
        ("m2", _BarrierLLM(exc=TimeoutError("model timeout"))),
        ("m3", _BarrierLLM({"verdict": "flag", "numeric_issue": True, "reasons": ["金额无依据"]})),
    ]
    reviews = multi_agent.run_reviewers(
        {"question": "q", "intent": "sql", "answer": "1", "source": "SQL查询 1 行",
         "sql": "SELECT 1", "db_rows": [[1]], "db_columns": ["x"], "db_row_count": 1},
        llms,
    )
    assert [r["model"] for r in reviews] == ["m1", "m2", "m3"]
    assert [r["verdict"] for r in reviews] == ["pass", "error", "flag"]
    assert reviews[1]["numeric_issue"] is True
    assert reviews[1]["reasons"] and "复核失败" in reviews[1]["reasons"][0]
    assert reviews[2]["numeric_issue"] is True
    assert [llm.calls for _, llm in llms] == [1, 1, 1]


def test_run_reviewers_feedback_passed_to_all_models():
    cap1 = _RespLLM({"verdict": "pass", "numeric_issue": False, "reasons": []})
    cap2 = _RespLLM({"verdict": "pass", "numeric_issue": False, "reasons": []})
    prompts = {}
    for name, llm in (("a", cap1), ("b", cap2)):
        orig = llm.invoke

        def _wrap(prompt, _orig=orig, _name=name):
            prompts[_name] = prompt
            return _orig(prompt)

        llm.invoke = _wrap
    reviews = multi_agent.run_reviewers(
        {"question": "q", "intent": "rag", "answer": "a", "source": "RAG", "sources": []},
        [("a", cap1), ("b", cap2)], feedback="上一轮金额口径疑点",
    )
    assert [r["model"] for r in reviews] == ["a", "b"]
    for name in ("a", "b"):
        assert "上一轮金额口径疑点" in prompts[name]


class _CountingChat:
    last_kwargs = None
    created = 0

    def __init__(self, **kwargs):
        type(self).created += 1
        type(self).last_kwargs = kwargs


def test_build_llm_cache_reuses_and_invalidates_on_config_change(monkeypatch):
    import langchain_openai

    multi_agent.clear_llm_cache()
    _CountingChat.created = 0
    monkeypatch.setattr(langchain_openai, "ChatOpenAI", _CountingChat)
    monkeypatch.setattr(multi_agent.settings, "OPENAI_BASE_URL", "https://cache-test.example")
    monkeypatch.setattr(multi_agent.settings, "OPENAI_API_KEY", "sk-cache-1")
    monkeypatch.delenv("MULTI_AGENT_LLM_TIMEOUT_S", raising=False)
    try:
        llm1 = multi_agent.build_llm("openai", "cache-test-model")
        llm2 = multi_agent.build_llm("openai", "cache-test-model")
        assert llm1 is llm2
        assert _CountingChat.created == 1
        assert _CountingChat.last_kwargs["timeout"] == multi_agent.DEFAULT_LLM_TIMEOUT_S

        # settings 变更（如测试 monkeypatch）后缓存 key 变化，不能复用旧客户端
        monkeypatch.setattr(multi_agent.settings, "OPENAI_API_KEY", "sk-cache-2")
        llm3 = multi_agent.build_llm("openai", "cache-test-model")
        assert llm3 is not llm1
        assert _CountingChat.created == 2
        assert _CountingChat.last_kwargs["api_key"] == "sk-cache-2"
    finally:
        multi_agent.clear_llm_cache()


def test_build_llm_timeout_env_configurable_and_fallback(monkeypatch):
    import langchain_openai

    multi_agent.clear_llm_cache()
    monkeypatch.setattr(langchain_openai, "ChatOpenAI", _CountingChat)
    monkeypatch.setattr(multi_agent.settings, "OPENAI_BASE_URL", "https://timeout-test.example")
    monkeypatch.setattr(multi_agent.settings, "OPENAI_API_KEY", "sk-timeout")
    try:
        monkeypatch.setenv("MULTI_AGENT_LLM_TIMEOUT_S", "7.5")
        multi_agent.build_llm("openai", "timeout-model")
        assert _CountingChat.last_kwargs["timeout"] == 7.5

        monkeypatch.setenv("MULTI_AGENT_LLM_TIMEOUT_S", "not-a-number")
        assert multi_agent.llm_timeout_s() == multi_agent.DEFAULT_LLM_TIMEOUT_S
        multi_agent.build_llm("openai", "timeout-model")
        assert _CountingChat.last_kwargs["timeout"] == multi_agent.DEFAULT_LLM_TIMEOUT_S
    finally:
        multi_agent.clear_llm_cache()


def test_circuit_breaker_opens_and_recovers(monkeypatch):
    multi_agent.reset_circuit_breaker()
    clock = {"now": 1000.0}
    monkeypatch.setattr(multi_agent.time, "monotonic", lambda: clock["now"])
    monkeypatch.setenv("MULTI_AGENT_CIRCUIT_FAIL_THRESHOLD", "2")
    monkeypatch.setenv("MULTI_AGENT_CIRCUIT_COOLDOWN_S", "30")
    failing = _RespLLM(exc=RuntimeError("down"))
    try:
        payload = {"question": "q", "answer": "a"}
        # 前两次真实调用失败并累计计数
        for _ in range(2):
            r = multi_agent.run_reviewers(payload, [("test/circuit-model", failing)])
            assert r[0]["verdict"] == "error" and r[0]["numeric_issue"] is True
        assert failing.calls == 2

        # 冷却窗口内直接熔断，不再外呼
        r = multi_agent.run_reviewers(payload, [("test/circuit-model", failing)])
        assert r[0]["verdict"] == "error"
        assert "熔断" in r[0]["reasons"][0]
        assert failing.calls == 2

        # 冷却窗口结束后允许重新探测；成功则恢复
        clock["now"] += 31
        ok = _RespLLM({"verdict": "pass", "numeric_issue": False, "reasons": []})
        r = multi_agent.run_reviewers(payload, [("test/circuit-model", ok)])
        assert r[0]["verdict"] == "pass"
        assert ok.calls == 1
        # 恢复后状态清零，下一次仍正常调用
        r = multi_agent.run_reviewers(payload, [("test/circuit-model", ok)])
        assert r[0]["verdict"] == "pass" and ok.calls == 2
    finally:
        multi_agent.reset_circuit_breaker()


def test_supervisor_circuit_breaker_degrades_to_uncertain(monkeypatch):
    multi_agent.reset_circuit_breaker()
    monkeypatch.setenv("MULTI_AGENT_CIRCUIT_FAIL_THRESHOLD", "1")
    monkeypatch.setenv("MULTI_AGENT_CIRCUIT_COOLDOWN_S", "60")
    failing = _RespLLM(exc=RuntimeError("supervisor down"))
    det = {"deterministic_pass": True, "failed": []}
    payload = {"question": "q", "intent": "rag", "answer": "a", "source": "RAG", "sources": []}
    try:
        first = multi_agent.run_supervisor(payload, {}, det, [], ("test/sup-circuit", failing))
        assert first["verdict"] == "uncertain"
        assert failing.calls == 1
        second = multi_agent.run_supervisor(payload, {}, det, [], ("test/sup-circuit", failing))
        assert second["verdict"] == "uncertain"
        assert "熔断" in second["reasons"][0]
        assert failing.calls == 1
    finally:
        multi_agent.reset_circuit_breaker()


class _SeqSupervisor:
    def __init__(self, payloads):
        self.payloads = list(payloads)
        self.calls = 0

    def invoke(self, prompt):
        payload = self.payloads[min(self.calls, len(self.payloads) - 1)]
        self.calls += 1
        return SimpleNamespace(content=json.dumps(payload))


class _Planner:
    def __init__(self):
        self.calls = 0

    def invoke(self, prompt):
        self.calls += 1
        return SimpleNamespace(content=json.dumps({
            "steps": [{"agent": "sql_generator"}],
            "required_checks": ["db_execution_truth"],
        }))


def test_evaluate_result_overlaps_planner_with_reviewers():
    """首轮 LLM 规划与执行模型复核并发执行（Barrier 汇合；串行会超时失败），不改变结果语义。"""
    barrier = threading.Barrier(2, timeout=2.0)

    class _PlannerBarrier:
        def invoke(self, prompt):
            barrier.wait()
            return SimpleNamespace(content=json.dumps({
                "steps": [{"agent": "sql_generator"}],
                "required_checks": ["db_execution_truth"],
            }))

    class _ReviewerBarrier:
        def invoke(self, prompt):
            barrier.wait()
            return SimpleNamespace(content=json.dumps(
                {"verdict": "pass", "numeric_issue": False, "reasons": []}))

    result = {"intent": "sql", "answer": "1", "source": "SQL查询 1 行",
              "sql": "SELECT 1", "sources": [], "db_rows": [[1]],
              "db_columns": ["x"], "db_row_count": 1}
    meta = multi_agent.evaluate_result(
        "测试问题", result,
        planner_llm=_PlannerBarrier(),
        reviewer_llms=[("ollama/qwen3:8b", _ReviewerBarrier())],
        supervisor_llm=("openai/deepseek-flash", _RespLLM(
            {"verdict": "pass", "reasons": []})),
        max_rounds=1)
    assert meta["verdict"] == "pass"
    assert meta["plan"]["planner_source"] == "llm"
    assert meta["reviewers"][0]["verdict"] == "pass"


def test_evaluate_result_re_review_only_does_not_change_payload():
    """第二轮仅重新规划检查步骤并复审同一结果，不产生新答案/新检索/新 SQL。"""
    planner = _Planner()
    reviewer = _RespLLM({"verdict": "pass", "numeric_issue": False, "reasons": []})
    seen_prompts = []
    orig_invoke = reviewer.invoke

    def _capture(prompt):
        seen_prompts.append(prompt)
        return orig_invoke(prompt)

    reviewer.invoke = _capture
    supervisor = ("openai/deepseek-flash", _SeqSupervisor([
        {"verdict": "flag", "reasons": ["第一轮疑点"]},
        {"verdict": "pass", "reasons": []},
    ]))
    result = {"intent": "sql", "answer": "800000.00", "source": "SQL查询 1 行",
              "sql": "SELECT SUM(pay_amount) FROM contract_pay_stage_tb", "sources": [],
              "db_rows": [["800000.00"]], "db_columns": ["total"], "db_row_count": 1}
    original_answer = result["answer"]
    meta = multi_agent.evaluate_result(
        "HT-2026-001 付款合计", result, planner_llm=planner,
        reviewer_llms=[("ollama/qwen3:8b", reviewer)],
        supervisor_llm=supervisor, max_rounds=3)

    assert meta["verdict"] == "pass"
    assert meta["review_mode"] == "re_review_only"
    assert meta["rerun"] is False
    assert all(r["review_mode"] == "re_review_only" and r["rerun"] is False
               for r in meta["rounds"])
    assert len(meta["rounds"]) == 2
    assert planner.calls == 2  # 仍保留带 feedback 重新规划检查步骤
    # 两轮待复核回答/SQL/证据完全一致（第二轮只在末尾追加 feedback），未重新生成/检索/执行
    assert len(seen_prompts) == 2
    assert seen_prompts[1].startswith(seen_prompts[0])
    assert "第一轮疑点" in seen_prompts[1][len(seen_prompts[0]):]
    assert original_answer in seen_prompts[1]
    assert result["answer"] == original_answer
    assert "绝不修改原回答" in meta["note"]
