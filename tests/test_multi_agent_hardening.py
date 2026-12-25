# -*- coding: utf-8 -*-
"""多 Agent 加固单测：数字真值校验、熔断 half-open 单探测、墙钟超时。"""
import json
import threading
import time
from types import SimpleNamespace

import multi_agent


class _RespLLM:
    def __init__(self, payload=None, exc=None, sleep=0.0):
        self.payload = payload
        self.exc = exc
        self.sleep = sleep
        self.calls = 0

    def invoke(self, prompt):
        self.calls += 1
        if self.sleep:
            time.sleep(self.sleep)
        if self.exc is not None:
            raise self.exc
        return SimpleNamespace(content=json.dumps(self.payload, ensure_ascii=False))


def test_numeric_truth_flags_answer_number_not_in_db_rows():
    result = {
        "intent": "sql", "answer": "999.00", "source": "SQL查询 1 行",
        "sql": "SELECT SUM(pay_amount) FROM contract_pay_stage_tb",
        "db_rows": [[123.45]], "db_columns": ["total"], "db_row_count": 1,
    }
    det = multi_agent.deterministic_checks("付款合计多少", result)
    checks = {c["name"]: c for c in det["checks"]}
    assert checks["numeric_truth"]["passed"] is False
    assert "999" in checks["numeric_truth"]["detail"]
    assert det["deterministic_pass"] is False
    assert det["requires_human"] is True


def test_numeric_truth_accepts_equivalent_formats_and_skips_without_rows():
    result = {
        "intent": "sql", "answer": "1,234.50", "source": "SQL查询 1 行",
        "sql": "SELECT SUM(x) FROM contract_tb",
        "db_rows": [["1234.5"]], "db_columns": ["total"], "db_row_count": 1,
    }
    det = multi_agent.deterministic_checks("合计多少", result)
    checks = {c["name"]: c for c in det["checks"]}
    assert checks["numeric_truth"]["passed"] is True
    assert det["deterministic_pass"] is True

    legacy = {
        "intent": "sql", "answer": "123.45", "source": "SQL查询 1 行",
        "sql": "SELECT SUM(x) FROM contract_tb",
    }
    det2 = multi_agent.deterministic_checks("合计多少", legacy)
    checks2 = {c["name"]: c for c in det2["checks"]}
    assert checks2["numeric_truth"]["passed"] is True
    assert "跳过" in checks2["numeric_truth"]["detail"]


def test_circuit_half_open_allows_only_one_probe(monkeypatch):
    multi_agent.reset_circuit_breaker()
    clock = {"now": 1000.0}
    monkeypatch.setattr(multi_agent.time, "monotonic", lambda: clock["now"])
    monkeypatch.setenv("MULTI_AGENT_CIRCUIT_FAIL_THRESHOLD", "1")
    monkeypatch.setenv("MULTI_AGENT_CIRCUIT_COOLDOWN_S", "30")
    try:
        multi_agent._circuit_record("m/half", False)  # 首次失败 → open
        allowed, reason = multi_agent._circuit_acquire("m/half")
        assert allowed is False and "冷却" in reason

        clock["now"] += 31  # 冷却结束 → half-open
        results = []
        barrier = threading.Barrier(2, timeout=2.0)

        def _probe():
            barrier.wait()
            results.append(multi_agent._circuit_acquire("m/half"))

        threads = [threading.Thread(target=_probe) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert sorted(a for a, _ in results) == [False, True]
        blocked = [r for a, r in results if not a][0]
        assert "半开" in blocked
        # 探测成功 → 恢复 closed
        multi_agent._circuit_record("m/half", True)
        assert multi_agent._circuit_acquire("m/half") == (True, "")
    finally:
        multi_agent.reset_circuit_breaker()


def test_run_reviewers_wall_clock_timeout_returns_error(monkeypatch):
    monkeypatch.setenv("MULTI_AGENT_ROUND_TIMEOUT_S", "0.08")
    slow = _RespLLM({"verdict": "pass", "numeric_issue": False, "reasons": []}, sleep=0.6)
    started = time.monotonic()
    reviews = multi_agent.run_reviewers(
        {"question": "q", "intent": "sql", "answer": "1", "source": "SQL查询 1 行",
         "sql": "SELECT 1", "db_rows": [[1]], "db_columns": ["x"], "db_row_count": 1},
        [("m/slow", slow)],
    )
    elapsed = time.monotonic() - started
    assert elapsed < 0.45
    assert reviews[0]["verdict"] == "error"
    assert "墙钟超时" in reviews[0]["reasons"][0]


def test_supervisor_wall_clock_timeout_degrades_to_uncertain(monkeypatch):
    monkeypatch.setenv("MULTI_AGENT_ROUND_TIMEOUT_S", "0.08")
    slow = _RespLLM({"verdict": "pass", "reasons": []}, sleep=0.6)
    det = {"deterministic_pass": True, "failed": []}
    payload = {"question": "q", "intent": "rag", "answer": "a", "source": "RAG", "sources": []}
    started = time.monotonic()
    sup = multi_agent.run_supervisor(payload, {}, det, [], ("sup/slow", slow))
    assert time.monotonic() - started < 0.45
    assert sup["verdict"] == "uncertain"
    assert "墙钟超时" in sup["reasons"][0]
