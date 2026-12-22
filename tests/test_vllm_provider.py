# -*- coding: utf-8 -*-
# vLLM 模型适配单测（全部使用 fake 客户端，不发起任何网络请求）
import pytest

import graph
import multi_agent
import preflight
import server
import settings


class _FakeChatOpenAI:
    """记录构造参数，替代 langchain_openai.ChatOpenAI。"""

    last_kwargs = None

    def __init__(self, **kwargs):
        type(self).last_kwargs = kwargs


class _FakeChatOllama:
    """记录构造参数，替代 langchain_ollama.ChatOllama。"""

    last_kwargs = None

    def __init__(self, **kwargs):
        type(self).last_kwargs = kwargs


# ---------------- graph._build_llm ----------------

def test_graph_build_llm_vllm_uses_vllm_settings(monkeypatch):
    import langchain_openai

    monkeypatch.setattr(langchain_openai, "ChatOpenAI", _FakeChatOpenAI)
    monkeypatch.setattr(settings, "LLM_PROVIDER", "vllm")
    monkeypatch.setattr(settings, "VLLM_BASE_URL", "http://vllm:8001/v1")
    monkeypatch.setattr(settings, "VLLM_API_KEY", "vllm-key")
    monkeypatch.setattr(settings, "LLM_MODEL", "qwen3-8b")

    llm = graph._build_llm()

    assert isinstance(llm, _FakeChatOpenAI)
    assert _FakeChatOpenAI.last_kwargs == {
        "model": "qwen3-8b",
        "base_url": "http://vllm:8001/v1",
        "api_key": "vllm-key",
        "temperature": 0.1,
        "timeout": 180.0,
        "extra_body": {"chat_template_kwargs": {"enable_thinking": False}},
    }


def test_graph_build_llm_openai_branch_unchanged(monkeypatch):
    import langchain_openai

    monkeypatch.setattr(langchain_openai, "ChatOpenAI", _FakeChatOpenAI)
    monkeypatch.setattr(settings, "LLM_PROVIDER", "openai")
    monkeypatch.setattr(settings, "OPENAI_BASE_URL", "https://api.deepseek.com")
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "sk-test")
    monkeypatch.setattr(settings, "OPENAI_MODEL", "deepseek-flash")

    llm = graph._build_llm()

    assert isinstance(llm, _FakeChatOpenAI)
    assert _FakeChatOpenAI.last_kwargs == {
        "model": "deepseek-flash",
        "base_url": "https://api.deepseek.com",
        "api_key": "sk-test",
        "temperature": 0.1,
        "timeout": 180.0,
    }


def test_graph_build_llm_ollama_branch_unchanged(monkeypatch):
    monkeypatch.setattr(graph, "ChatOllama", _FakeChatOllama)
    monkeypatch.setattr(settings, "LLM_PROVIDER", "ollama")

    llm = graph._build_llm()

    assert isinstance(llm, _FakeChatOllama)
    assert _FakeChatOllama.last_kwargs["model"] == graph.MODEL
    assert _FakeChatOllama.last_kwargs["base_url"] == graph.OLLAMA
    assert _FakeChatOllama.last_kwargs["temperature"] == 0.1


# ---------------- multi_agent.build_llm / parse_model_spec ----------------

def test_multi_agent_build_llm_vllm_picks_base_url_by_model_size(monkeypatch):
    import langchain_openai

    monkeypatch.setattr(langchain_openai, "ChatOpenAI", _FakeChatOpenAI)
    monkeypatch.setattr(settings, "VLLM_API_KEY", "vllm-key")
    monkeypatch.setattr(settings, "VLLM_BASE_URL_4B", "http://vllm:8002/v1")
    monkeypatch.setattr(settings, "VLLM_BASE_URL_8B", "http://vllm:8001/v1")

    llm_4b = multi_agent.build_llm("vllm", "qwen3-4b")
    assert isinstance(llm_4b, _FakeChatOpenAI)
    assert _FakeChatOpenAI.last_kwargs["base_url"] == "http://vllm:8002/v1"
    assert _FakeChatOpenAI.last_kwargs["api_key"] == "vllm-key"
    assert _FakeChatOpenAI.last_kwargs["model"] == "qwen3-4b"

    llm_8b = multi_agent.build_llm("vllm", "qwen3-8b")
    assert isinstance(llm_8b, _FakeChatOpenAI)
    assert _FakeChatOpenAI.last_kwargs["base_url"] == "http://vllm:8001/v1"
    assert _FakeChatOpenAI.last_kwargs["api_key"] == "vllm-key"
    assert _FakeChatOpenAI.last_kwargs["model"] == "qwen3-8b"

    # 大小写不敏感
    multi_agent.build_llm("vllm", "Qwen3-4B")
    assert _FakeChatOpenAI.last_kwargs["base_url"] == "http://vllm:8002/v1"


def test_multi_agent_build_llm_openai_and_ollama_still_work(monkeypatch):
    import langchain_ollama
    import langchain_openai

    monkeypatch.setattr(langchain_openai, "ChatOpenAI", _FakeChatOpenAI)
    monkeypatch.setattr(langchain_ollama, "ChatOllama", _FakeChatOllama)
    monkeypatch.setattr(settings, "OPENAI_BASE_URL", "https://api.deepseek.com")
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "sk-test")
    monkeypatch.setattr(settings, "OLLAMA_URL", "http://127.0.0.1:11434")
    monkeypatch.setattr(settings, "LLM_MODEL", "qwen3:8b")

    openai_llm = multi_agent.build_llm("openai", "deepseek-flash")
    assert isinstance(openai_llm, _FakeChatOpenAI)
    assert _FakeChatOpenAI.last_kwargs["model"] == "deepseek-flash"
    assert _FakeChatOpenAI.last_kwargs["base_url"] == "https://api.deepseek.com"
    assert _FakeChatOpenAI.last_kwargs["api_key"] == "sk-test"

    ollama_llm = multi_agent.build_llm("ollama", "qwen3:8b")
    assert isinstance(ollama_llm, _FakeChatOllama)
    assert _FakeChatOllama.last_kwargs["model"] == "qwen3:8b"
    assert _FakeChatOllama.last_kwargs["base_url"] == "http://127.0.0.1:11434"


def test_parse_model_spec_accepts_vllm_specs(monkeypatch):
    assert multi_agent.parse_model_spec("vllm/qwen3-8b") == ("vllm", "qwen3-8b")
    assert multi_agent.parse_model_spec("vllm/qwen3-4b") == ("vllm", "qwen3-4b")
    assert multi_agent.parse_model_spec("ollama/qwen3:8b") == ("ollama", "qwen3:8b")
    assert multi_agent.parse_model_spec("qwen3:8b") == ("ollama", "qwen3:8b")
    with pytest.raises(ValueError):
        multi_agent.parse_model_spec("unknown/qwen3-8b")

    monkeypatch.setenv("MULTI_AGENT_EXECUTORS", "vllm/qwen3-8b,vllm/qwen3-4b")
    assert multi_agent.executor_specs() == [("vllm", "qwen3-8b"), ("vllm", "qwen3-4b")]


# ---------------- 健康检查 / preflight ----------------

def test_server_ping_llm_vllm_uses_openai_compatible_ping(monkeypatch):
    calls = []
    monkeypatch.setattr(server, "LLM_PROVIDER", "vllm")
    monkeypatch.setattr(server, "VLLM_BASE_URL", "http://vllm:8001/v1")
    monkeypatch.setattr(server, "VLLM_API_KEY", "vllm-key")
    monkeypatch.setattr(server, "_ping_openai_compatible",
                        lambda base_url, api_key="": calls.append((base_url, api_key)) or True)

    assert server._ping_llm() is True
    assert calls == [("http://vllm:8001/v1", "vllm-key")]


def test_preflight_check_llm_vllm_pings_models(monkeypatch):
    calls = []

    def fake_openai_models(base_url, api_key=""):
        calls.append((base_url, api_key))
        return {"data": []}

    monkeypatch.setattr(preflight, "RESULTS", [])
    monkeypatch.setattr(preflight, "LLM_PROVIDER", "vllm")
    monkeypatch.setattr(preflight, "VLLM_BASE_URL", "http://vllm:8001/v1")
    monkeypatch.setattr(preflight, "VLLM_API_KEY", "vllm-key")
    monkeypatch.setattr(preflight, "LLM_MODEL", "qwen3-8b")
    monkeypatch.setattr(preflight, "_openai_models", fake_openai_models)
    monkeypatch.setattr(preflight, "ok", lambda name, msg: preflight.RESULTS.append(("PASS", name, msg)))
    monkeypatch.setattr(preflight, "fail", lambda name, msg: preflight.RESULTS.append(("FAIL", name, msg)))

    preflight.check_llm()

    assert calls == [("http://vllm:8001/v1", "vllm-key")]
    assert preflight.RESULTS and preflight.RESULTS[0][0] == "PASS"
