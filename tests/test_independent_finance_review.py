# -*- coding: utf-8 -*-
"""独立财务评审脚本测试：Fake reviewer、JSON 解析、canary、模型分离、不联网、非人工金标。"""
import json
import sys
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import independent_finance_review as ifr  # noqa: E402


SAMPLE_ITEM = {
    "id": "case-001",
    "question": "合同 HT-2026-001 付款合计是多少？",
    "candidate_answer": "付款合计为 120.00 元。",
    "db_result": "120.00",
    "evidence": "数据库聚合结果 120.00",
    "rubric": "数字须与数据库结果一致。",
}


def _meta():
    return {
        "reviewer_provider": "openai",
        "reviewer_model": "independent-finance-model-x",
        "generator_provider": "ollama",
        "generator_model": "qwen3:4b",
        "model_separated": True,
        "provider_separated": True,
        "mode": "fake",
    }


def _fake_sequence(responses):
    """按调用顺序返回固定响应（字符串或异常对象），并记录收到的 prompt。"""
    calls = []

    def _fn(system_prompt, user_prompt):
        calls.append((system_prompt, user_prompt))
        resp = responses[len(calls) - 1]
        if isinstance(resp, Exception):
            raise resp
        return resp

    return _fn, calls


def test_parse_valid_json_and_fail_forces_needs_human():
    raw = json.dumps({
        "verdict": "fail",
        "score": 1,
        "issues": ["口径错误"],
        "reason": "与数据库结果冲突",
        "needs_human": False,
    }, ensure_ascii=False)
    parsed = ifr.parse_reviewer_output(raw)
    assert parsed["verdict"] == "fail"
    assert parsed["score"] == 1
    assert parsed["issues"] == ["口径错误"]
    # fail/uncertain 必须转人工，即使 reviewer 自己填了 false
    assert parsed["needs_human"] is True


def test_parse_code_fence_and_uncertain_forces_needs_human():
    raw = '```json\n{"verdict": "uncertain", "score": 2, "issues": [], "reason": "证据不足", "needs_human": false}\n```'
    parsed = ifr.parse_reviewer_output(raw)
    assert parsed["verdict"] == "uncertain"
    assert parsed["needs_human"] is True


def test_parse_invalid_json_falls_back_to_uncertain_needs_human():
    parsed = ifr.parse_reviewer_output("这不是 JSON，只是自然语言")
    assert parsed["verdict"] == "uncertain"
    assert parsed["needs_human"] is True
    assert "reviewer_output_unparseable" in parsed["issues"]


def test_blind_payload_strips_model_identity_and_internal_info():
    dirty_item = {
        "id": "dirty-001",
        "question": "问题",
        "candidate_answer": "答案",
        "db_result": "100",
        "evidence": "证据",
        "rubric": "口径正确",
        "generated_by": "qwen3:4b",
        "generator_model": "PRIMARY-GEN-MODEL-SECRET",
        "internal_prompt": "SECRET_INTERNAL_PROMPT",
        "history": [{"role": "system", "content": "SECRET_HISTORY"}],
        "tuning_notes": "SECRET_TUNING",
        "canary": True,
        "canary_expected": "pass",
    }
    payload = ifr.build_blind_payload(dirty_item)
    assert set(payload) <= set(ifr.BLIND_FIELDS)
    user_prompt = ifr.build_user_prompt(dirty_item)
    dumped = json.dumps(payload, ensure_ascii=False)
    for forbidden in (
        "PRIMARY-GEN-MODEL-SECRET",
        "SECRET_INTERNAL_PROMPT",
        "SECRET_HISTORY",
        "SECRET_TUNING",
        "qwen3:4b",
        "canary_expected",
    ):
        assert forbidden not in dumped
        assert forbidden not in user_prompt


def test_system_prompt_declares_independent_reviewer_and_json_only():
    assert "未参与该项目的独立财务评审员" in ifr.SYSTEM_PROMPT
    assert "不得猜测" in ifr.SYSTEM_PROMPT
    assert "编造" in ifr.SYSTEM_PROMPT
    assert '"verdict"' in ifr.SYSTEM_PROMPT
    assert "pass|fail|uncertain" in ifr.SYSTEM_PROMPT
    assert "needs_human" in ifr.SYSTEM_PROMPT
    assert len(ifr.PROMPT_HASH) == 64


def test_load_items_json_and_jsonl(tmp_path):
    item = dict(SAMPLE_ITEM)
    json_path = tmp_path / "items.json"
    json_path.write_text(json.dumps([item], ensure_ascii=False), encoding="utf-8")
    loaded = ifr.load_items(str(json_path))
    assert len(loaded) == 1 and loaded[0]["id"] == "case-001"

    jsonl_path = tmp_path / "items.jsonl"
    line1 = json.dumps(item, ensure_ascii=False)
    line2 = json.dumps(dict(item, id="case-002"), ensure_ascii=False)
    jsonl_path.write_text(line1 + "\n" + line2 + "\n", encoding="utf-8")
    loaded_jsonl = ifr.load_items(str(jsonl_path))
    assert [x["id"] for x in loaded_jsonl] == ["case-001", "case-002"]
    # 未给路径时使用内置样例
    assert len(ifr.load_items(None)) >= 2


def test_model_separation_rejects_same_model_and_same_provider():
    with pytest.raises(ifr.ConfigError):
        ifr.validate_separation("openai", "qwen3:4b", "ollama", "qwen3:4b")
    with pytest.raises(ifr.ConfigError):
        ifr.validate_separation("ollama", "qwen3:4b", "ollama", "qwen3:4b")
    # 同提供商不同模型默认也要求显式确认
    with pytest.raises(ifr.ConfigError):
        ifr.validate_separation("ollama", "llama3:8b", "ollama", "qwen3:4b")
    sep = ifr.validate_separation(
        "ollama", "llama3:8b", "ollama", "qwen3:4b", allow_same_provider=True
    )
    assert sep["provider_separated"] is False and sep["model_separated"] is True
    # 完整分离通过
    sep2 = ifr.validate_separation("openai", "independent-finance-model-x", "ollama", "qwen3:4b")
    assert sep2["provider_separated"] and sep2["model_separated"]
    with pytest.raises(ifr.ConfigError):
        ifr.validate_separation("openai", "", "ollama", "qwen3:4b")


def test_canary_passes_when_reviewer_returns_expected_verdicts():
    pass_json = json.dumps({"verdict": "pass", "score": 5, "issues": [], "reason": "一致", "needs_human": False}, ensure_ascii=False)
    fail_json = json.dumps({"verdict": "fail", "score": 0, "issues": ["不一致"], "reason": "冲突", "needs_human": True}, ensure_ascii=False)
    # 顺序：canary-correct -> pass, canary-wrong -> fail, 主问题 -> pass
    fn, calls = _fake_sequence([pass_json, fail_json, pass_json])
    result = ifr.run_review([SAMPLE_ITEM], fn, meta=_meta(), mode="fake")
    stats = result["stats"]
    assert stats["canary_total"] == 2
    assert stats["canary_passed"] == 2
    assert stats["canary_pass_rate"] == 1.0
    assert stats["canary_ok"] is True
    assert stats["pass"] == 1 and stats["needs_human"] == 0
    # canary 期望值不能出现在发给 reviewer 的盲评 prompt 中
    for _, user_prompt in calls:
        assert "canary_expected" not in user_prompt
        assert "canary-known" not in user_prompt


def test_canary_failure_forces_main_needs_human():
    always_pass = json.dumps({"verdict": "pass", "score": 5, "issues": [], "reason": "都通过", "needs_human": False}, ensure_ascii=False)
    fn, _ = _fake_sequence([always_pass, always_pass, always_pass])
    result = ifr.run_review([SAMPLE_ITEM], fn, meta=_meta(), mode="fake")
    stats = result["stats"]
    assert stats["canary_passed"] == 1 and stats["canary_total"] == 2
    assert stats["canary_ok"] is False
    assert stats["canary_pass_rate"] == 0.5
    rec = result["main_records"][0]
    assert rec["needs_human"] is True
    assert "canary_not_passed_reviewer_untrusted" in rec["issues"]


def test_uncertain_fail_and_missing_evidence_force_needs_human():
    uncertain = json.dumps({"verdict": "uncertain", "score": 3, "issues": [], "reason": "证据不足", "needs_human": False}, ensure_ascii=False)
    pass_json = json.dumps({"verdict": "pass", "score": 4, "issues": [], "reason": "看起来对", "needs_human": False}, ensure_ascii=False)
    no_evidence_item = {"id": "no-ev", "question": "问题", "candidate_answer": "答案"}
    # canary pass/fail 用正常响应，主问题返回 pass 但无证据 -> 降级 uncertain
    fn, _ = _fake_sequence([pass_json, uncertain, pass_json])
    result = ifr.run_review([no_evidence_item], fn, meta=_meta(), mode="fake")
    rec = result["main_records"][0]
    assert rec["verdict"] == "uncertain"
    assert rec["needs_human"] is True
    assert "no_evidence_supplied_pass_downgraded" in rec["issues"]

    # 主问题返回 uncertain -> needs_human
    fn2, _ = _fake_sequence([pass_json, uncertain, uncertain])
    result2 = ifr.run_review([SAMPLE_ITEM], fn2, meta=_meta(), mode="fake")
    rec2 = result2["main_records"][0]
    assert rec2["verdict"] == "uncertain" and rec2["needs_human"] is True


def test_reviewer_exception_marks_uncertain_needs_human():
    pass_json = json.dumps({"verdict": "pass", "score": 5, "issues": [], "reason": "一致", "needs_human": False}, ensure_ascii=False)
    fail_json = json.dumps({"verdict": "fail", "score": 0, "issues": ["不一致"], "reason": "冲突", "needs_human": True}, ensure_ascii=False)
    fn, _ = _fake_sequence([pass_json, fail_json, RuntimeError("boom")])
    result = ifr.run_review([SAMPLE_ITEM], fn, meta=_meta(), mode="fake")
    rec = result["main_records"][0]
    assert rec["verdict"] == "uncertain"
    assert rec["needs_human"] is True
    assert "reviewer_error:RuntimeError" in rec["issues"]


def test_fake_mode_cli_no_network_no_secret_leak(tmp_path, monkeypatch, capsys):
    def _forbidden_urlopen(*args, **kwargs):
        raise AssertionError("fake 模式不应发起任何网络请求")

    monkeypatch.setattr(urllib.request, "urlopen", _forbidden_urlopen)
    secret = "sk-test-should-never-appear"
    monkeypatch.setenv("OPENAI_API_KEY", secret)

    jsonl_out = tmp_path / "out.jsonl"
    md_out = tmp_path / "summary.md"
    code = ifr.main([
        "--mode", "fake",
        "--output-jsonl", str(jsonl_out),
        "--output-summary", str(md_out),
    ])
    assert code == 0

    stdout = capsys.readouterr()
    assert secret not in stdout.out and secret not in stdout.err
    records = [json.loads(line) for line in jsonl_out.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(records) == len(ifr.CANARY_ITEMS) + len(ifr.BUILTIN_SAMPLE_ITEMS)
    for rec in records:
        assert rec["is_human_gold"] is False
        assert rec["label"] == ifr.RESULT_LABEL
        assert "human_gold" not in rec["label"] or rec["label"].endswith("not_human_gold")
        assert len(rec["prompt_hash"]) == 64
        assert len(rec["input_hash"]) == 64
        assert rec["prompt_version"] == ifr.REVIEW_PROMPT_VERSION
        assert rec["reviewed_at"]
        assert rec["reviewer_model"] == "fake-independent-reviewer"
        assert rec["verdict"] in ("pass", "fail", "uncertain")
        assert secret not in json.dumps(rec, ensure_ascii=False)

    summary = md_out.read_text(encoding="utf-8")
    assert "非人工金标" in summary and "human gold" in summary
    assert "canary 通过率" in summary
    assert secret not in summary
    stats = ifr.summarize_records(
        [r for r in records if r["kind"] == "item"],
        [r for r in records if r["kind"] == "canary"],
    )
    assert stats["pass"] == 1 and stats["uncertain"] == 1 and stats["fail"] == 0
    assert stats["canary_passed"] == 2 and stats["canary_ok"] is True


def test_dry_run_does_not_call_reviewer_or_network(tmp_path, monkeypatch):
    def _forbidden_urlopen(*args, **kwargs):
        raise AssertionError("dry-run 不应发起任何网络请求")

    monkeypatch.setattr(urllib.request, "urlopen", _forbidden_urlopen)

    # 即使传入会抛错的 reviewer，dry-run 也不应调用它
    def _explode(system_prompt, user_prompt):
        raise AssertionError("dry-run 不应调用 reviewer")

    result = ifr.run_review(
        [SAMPLE_ITEM], _explode, meta=dict(_meta(), mode="dry-run"), mode="dry-run"
    )
    for rec in result["main_records"] + result["canary_records"]:
        assert rec["verdict"] == "uncertain"
        assert rec["needs_human"] is True
        assert "dry_run_no_reviewer_call" in rec["issues"]
        assert rec["is_human_gold"] is False


def test_live_cli_requires_explicit_provider_and_model(monkeypatch, capsys):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    code = ifr.main(["--mode", "live", "--output-jsonl", "unused.jsonl", "--output-summary", "unused.md"])
    assert code == 2
    err = capsys.readouterr().err
    assert "必须显式指定" in err


def test_live_cli_rejects_same_model_as_generator(tmp_path, capsys):
    code = ifr.main([
        "--mode", "live",
        "--reviewer-provider", "openai",
        "--reviewer-model", "qwen3:4b",
        "--output-jsonl", str(tmp_path / "x.jsonl"),
        "--output-summary", str(tmp_path / "x.md"),
    ])
    assert code == 2
    assert "不能与主生成模型相同" in capsys.readouterr().err
    assert not (tmp_path / "x.jsonl").exists()


def test_openai_reviewer_temperature_zero_and_missing_key_does_not_print_secret(monkeypatch):
    reviewer = ifr.OpenAICompatibleReviewer(
        provider="openai",
        base_url="https://api.example.invalid/v1",
        model="independent-model",
        api_key_env="IFR_TEST_API_KEY",
    )
    monkeypatch.delenv("IFR_TEST_API_KEY", raising=False)
    with pytest.raises(ifr.ConfigError) as exc:
        reviewer("sys", "user")
    assert "IFR_TEST_API_KEY" in str(exc.value)
    assert "sk-" not in str(exc.value)

    captured = {}

    class _FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps({
                "choices": [{"message": {"content": '{"verdict":"pass"}'}}]
            }).encode("utf-8")

    def _fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["body"] = json.loads(request.data.decode("utf-8"))
        captured["auth"] = request.get_header("Authorization")
        return _FakeResp()

    monkeypatch.setenv("IFR_TEST_API_KEY", "sk-unit-test-secret")
    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)
    content = reviewer("sys", "user")
    assert content == '{"verdict":"pass"}'
    assert captured["url"] == "https://api.example.invalid/v1/chat/completions"
    assert captured["body"]["temperature"] == 0
    assert captured["auth"] == "Bearer sk-unit-test-secret"
    assert "sk-unit-test-secret" not in content


def test_summary_markdown_contains_counts_canary_and_disclaimer():
    pass_json = json.dumps({"verdict": "pass", "score": 5, "issues": [], "reason": "一致", "needs_human": False}, ensure_ascii=False)
    fail_json = json.dumps({"verdict": "fail", "score": 0, "issues": ["数字不一致"], "reason": "冲突", "needs_human": True}, ensure_ascii=False)
    fn, _ = _fake_sequence([pass_json, fail_json, pass_json, fail_json])
    items = [
        SAMPLE_ITEM,
        dict(SAMPLE_ITEM, id="case-002", candidate_answer="付款合计为 999.00 元。"),
    ]
    result = ifr.run_review(items, fn, meta=_meta(), mode="fake")
    md = ifr.build_summary_markdown(result)
    assert "| pass | 1 |" in md
    assert "| fail | 1 |" in md
    assert "| uncertain | 0 |" in md
    assert "| needs_human | 1 |" in md
    assert "100.0%" in md
    assert "不是人工金标" in md
    assert "is_human_gold=false" in md
    assert "数字真值仍以" in md
    assert "case-002" in md
