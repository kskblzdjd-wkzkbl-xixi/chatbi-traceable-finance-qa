# -*- coding: utf-8 -*-
"""P0-2 多 Agent 数据出网硬门禁：公网端点拒绝，本机/内网放行。"""
import settings
import server


def test_is_local_or_private_url():
    for url in (
        'http://127.0.0.1:11434',
        'http://localhost:8001/v1',
        'http://10.0.0.5:8001/v1',
        'http://192.168.1.20:8001/v1',
        'http://172.16.0.10:8001/v1',
        'http://[::1]:8001/v1',
    ):
        assert settings.is_local_or_private_url(url) is True, url
    for url in (
        '',
        'https://api.deepseek.com',
        'https://8.8.8.8/v1',
        'not-a-url',
        'ftp://127.0.0.1',
    ):
        assert settings.is_local_or_private_url(url) is False, url


def test_multi_agent_egress_allowed_by_provider(monkeypatch):
    monkeypatch.setattr(settings, 'MULTI_AGENT_ENABLED', False)
    monkeypatch.setattr(settings, 'OPENAI_BASE_URL', 'https://api.deepseek.com')
    assert settings.multi_agent_egress_allowed('openai', 'deepseek-flash') is True

    monkeypatch.setattr(settings, 'MULTI_AGENT_ENABLED', True)
    assert settings.multi_agent_egress_allowed('openai', 'deepseek-flash') is False
    assert settings.multi_agent_egress_allowed('ollama', 'qwen3:8b') is True

    monkeypatch.setattr(settings, 'OPENAI_BASE_URL', 'http://127.0.0.1:8001/v1')
    assert settings.multi_agent_egress_allowed('openai', 'deepseek-flash') is True

    monkeypatch.setattr(settings, 'VLLM_BASE_URL_8B', 'https://vllm.example.com/v1')
    monkeypatch.setattr(settings, 'VLLM_BASE_URL_4B', 'http://10.0.0.8:8002/v1')
    assert settings.multi_agent_egress_allowed('vllm', 'qwen3-8b') is False
    assert settings.multi_agent_egress_allowed('vllm', 'qwen3-4b') is True


def test_server_multi_agent_review_refuses_public_endpoint(monkeypatch):
    monkeypatch.setattr(settings, 'MULTI_AGENT_ENABLED', True)
    monkeypatch.setattr(settings, 'MULTI_AGENT_PLANNER_LLM', True)
    monkeypatch.setattr(settings, 'OPENAI_BASE_URL', 'https://api.deepseek.com')
    monkeypatch.setattr(settings, 'OPENAI_API_KEY', 'sk-test')
    import multi_agent

    def _should_not_build(*_a, **_kw):
        raise AssertionError('公网端点被拦截后不应构建 LLM 客户端')

    monkeypatch.setattr(multi_agent, 'build_llm', _should_not_build)
    out = server._multi_agent_review('问题', {'intent': 'sql', 'answer': '1', 'sql': 'SELECT 1'})
    assert out['verdict'] == 'refused'
    assert out['requires_human'] is True
    assert '出网' in out['reason']
    assert out['blocked_endpoints']
