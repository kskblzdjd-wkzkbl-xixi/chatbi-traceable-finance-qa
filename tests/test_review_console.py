# -*- coding: utf-8 -*-
# 人工确认台（static/review.html）与多 Agent 冒烟脚本测试：不依赖网络/真实模型
import json
import sys
import time
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import server
import state_store

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import smoke_multi_agent as smoke  # noqa: E402


@pytest.fixture()
def client():
    with TestClient(server.app) as c:
        yield c


def _add_pending(meta=None, answer='123.45'):
    job_id = 'test-console-' + uuid.uuid4().hex[:10]
    rid = state_store.add_review_item(
        job_id, 's-console', '合同 HT-2026-001 付款合计多少',
        {'intent': 'sql', 'answer': answer, 'sql': 'SELECT SUM(pay_amount) FROM contract_pay_stage_tb'},
        meta or {'verdict': 'flag', 'consensus': 'flag', 'deterministic_pass': True,
                 'requires_human': True, 'human_confirmation': 'pending', 'reason': '模型分歧',
                 'reviewers': [{'model': 'ollama/qwen3:8b', 'verdict': 'pass', 'reasons': []},
                               {'model': 'ollama/qwen3:4b', 'verdict': 'flag', 'reasons': ['金额无依据']}]})
    return rid


# ---------------- 静态页面 ----------------

def test_review_page_served_by_existing_static_mount(client):
    r = client.get('/review.html')
    assert r.status_code == 200
    assert 'text/html' in r.headers.get('content-type', '')
    html = r.text
    # 调用人工确认列表与审批/驳回接口
    assert '/api/review' in html
    assert '/decision' in html
    assert 'X-Access-Token' in html
    assert 'approved' in html and 'rejected' in html
    assert 'requires_human' in html
    assert 'type="password"' in html
    # 不自动批准：只有显式点击按钮才提交审批
    assert '不会自动批准' in html
    assert 'data-action="approved"' in html and 'data-action="rejected"' in html
    assert 'addEventListener' in html
    # 纯静态：无外部 CDN / 构建依赖
    assert 'http://' not in html and 'https://' not in html
    assert '<script src=' not in html
    assert 'console.log' not in html


def test_review_page_token_not_leaked(client, monkeypatch):
    secret = 'review-secret-token-xyz-' + uuid.uuid4().hex[:6]
    monkeypatch.setattr(server, 'ACCESS_TOKEN', secret)
    r = client.get('/review.html')
    assert r.status_code == 200
    assert secret not in r.text
    # 页面把 token 放进请求头，而不是拼进 API URL
    assert 'headers[\'X-Access-Token\'] = token' in r.text
    assert '/api/review?token' not in r.text
    # 未带口令的 review 接口被拒；带头或查询参数可访问
    assert client.get('/api/review').status_code == 401
    assert client.get('/api/review', headers={'X-Access-Token': secret}).status_code == 200
    assert client.get(f'/api/review?token={secret}').status_code == 200


# ---------------- 人工确认闭环：不会自动批准 ----------------

def test_pending_item_stays_pending_until_explicit_decision(client):
    rid = _add_pending()
    for _ in range(3):
        data = client.get('/api/review?status=pending&limit=200').json()
        row = next(x for x in data['items'] if x['id'] == rid)
        assert row['status'] == 'pending'
        assert row['meta'].get('requires_human') is True
        assert row['meta'].get('human_confirmation') == 'pending'
        assert row['decided_ts'] is None
    approved = client.get('/api/review?status=approved&limit=200').json()
    assert not any(x['id'] == rid for x in approved['items'])
    # 仅显式 POST 才变更状态，并记录 reviewer/note
    d = client.post(f'/api/review/{rid}/decision',
                    json={'decision': 'approved', 'reviewer': 'finance', 'note': '已核对源表'})
    assert d.status_code == 200
    item = d.json()['item']
    assert item['status'] == 'approved' and item['reviewer'] == 'finance'
    assert item['decision_note'] == '已核对源表'
    # 驳回路径
    rid2 = _add_pending()
    d2 = client.post(f'/api/review/{rid2}/decision',
                     json={'decision': 'rejected', 'reviewer': 'auditor', 'note': '金额口径错误'})
    assert d2.status_code == 200 and d2.json()['item']['status'] == 'rejected'
    # 非法 decision 不改状态
    rid3 = _add_pending()
    assert client.post(f'/api/review/{rid3}/decision',
                       json={'decision': 'auto'}).status_code == 400
    row3 = next(x for x in client.get('/api/review?status=pending&limit=200').json()['items']
                if x['id'] == rid3)
    assert row3['status'] == 'pending'


# ---------------- smoke_multi_agent ----------------

def test_parse_reviewers():
    assert smoke.parse_reviewers('qwen3:8b') == [('ollama', 'qwen3:8b')]
    assert smoke.parse_reviewers('ollama/qwen3:8b, ollama/qwen3:4b') == [
        ('ollama', 'qwen3:8b'), ('ollama', 'qwen3:4b')]
    with pytest.raises(ValueError):
        smoke.parse_reviewers('')
    with pytest.raises(ValueError):
        smoke.parse_reviewers('bogus/model')
    with pytest.raises(ValueError):
        smoke.parse_reviewers('ollama/')


def test_run_mock_structured_and_saved(tmp_path):
    rec = smoke.run_mock('合同付款合计多少', 'ollama/qwen3:8b,ollama/qwen3:4b',
                         timeout=10, output_dir=tmp_path)
    assert rec['status'] == 'ok' and rec['mode'] == 'mock' and rec['mock'] is True
    assert rec['result']['intent'] == 'sql'
    meta = rec['multi_agent']
    assert meta['requires_human'] is True
    assert meta['human_confirmation'] == 'pending'
    assert len(meta['reviewers']) == 2
    assert all(r['verdict'] == 'pass' for r in meta['reviewers'])
    saved = Path(rec['output_file'])
    assert saved.exists() and saved.parent == tmp_path
    disk = json.loads(saved.read_text(encoding='utf-8'))
    assert disk['status'] == 'ok' and disk['question'] == '合同付款合计多少'


def test_main_mock_cli_and_arg_validation(tmp_path, capsys):
    rc = smoke.main(['--mode', 'mock', '--question', '测试问题', '--output-dir', str(tmp_path)])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out['status'] == 'ok' and out['mode'] == 'mock'

    assert smoke.main(['--mode', 'mock', '--timeout', '0']) == 3
    assert smoke.main(['--mode', 'mock', '--question', '  ']) == 3
    assert smoke.main(['--mode', 'mock', '--reviewers', 'bad/model']) == 3
    assert smoke.main(['--mode', 'live', '--provider', 'bogus']) == 3
    capsys.readouterr()


def test_parser_defaults_local_config():
    args = smoke.build_parser().parse_args([])
    assert args.mode == 'live'
    assert args.provider == 'ollama' and args.model == 'qwen3:8b'
    assert args.reviewers == 'ollama/qwen3:8b,ollama/qwen3:4b'
    assert args.timeout == smoke.DEFAULT_TIMEOUT


def test_live_reports_ollama_unavailable_without_fabricating(tmp_path, monkeypatch):
    monkeypatch.setattr(smoke, '_check_ollama', lambda timeout=3.0: (False, 'Connection refused'))

    def _boom(*a, **k):
        raise AssertionError('Ollama 不可用时应直接失败，不应再探测 MySQL')

    monkeypatch.setattr(smoke, '_check_mysql', _boom)
    rec = smoke.run_live('合同付款合计多少', timeout=5, output_dir=tmp_path)
    assert rec['status'] == 'error'
    assert 'Ollama 不可用' in rec['error']
    assert rec['result'] is None and rec['multi_agent'] is None
    assert Path(rec['output_file']).exists()


def test_live_reports_mysql_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(smoke, '_check_ollama', lambda timeout=3.0: (True, 'qwen3:8b,qwen3:4b'))
    monkeypatch.setattr(smoke, '_check_mysql', lambda timeout=3.0: (False, 'Access denied'))
    rec = smoke.run_live('合同付款合计多少', timeout=5, output_dir=tmp_path)
    assert rec['status'] == 'error' and 'MySQL 不可用' in rec['error']
    assert rec['result'] is None


def test_live_timeout_is_recorded(tmp_path, monkeypatch):
    monkeypatch.setattr(smoke, '_check_ollama', lambda timeout=3.0: (True, 'qwen3:8b,qwen3:4b'))
    monkeypatch.setattr(smoke, '_check_mysql', lambda timeout=3.0: (True, 'ok'))
    import graph
    monkeypatch.setattr(graph, 'build_graph', lambda: time.sleep(2) or object())
    rec = smoke.run_live('合同付款合计多少', timeout=0.3, output_dir=tmp_path)
    assert rec['status'] == 'timeout' and '超时' in rec['error']
    assert rec['result'] is None
    assert Path(rec['output_file']).exists()


def test_live_ok_with_stubbed_graph_and_models(tmp_path, monkeypatch):
    monkeypatch.setattr(smoke, '_check_ollama', lambda timeout=3.0: (True, 'qwen3:8b,qwen3:4b'))
    monkeypatch.setattr(smoke, '_check_mysql', lambda timeout=3.0: (True, 'ok'))
    import graph
    import multi_agent

    class _FakeGraph:
        def invoke(self, state, config):
            return {'intent': 'sql', 'answer': '123.45', 'source': 'SQL查询 1 行',
                    'sql': 'SELECT SUM(pay_amount) FROM contract_pay_stage_tb', 'sources': []}

    monkeypatch.setattr(graph, 'build_graph', lambda: _FakeGraph())
    monkeypatch.setattr(multi_agent, 'build_llm', lambda provider, model: smoke._StubLLM({
        'steps': [{'agent': 'sql_generator'}], 'required_checks': ['db_execution_truth'],
        'verdict': 'pass', 'numeric_issue': False, 'reasons': [],
    }))
    # 检查清单字段同时出现在规划/复核桩输出里，规划只保留允许值，复核按 verdict 解析
    rec = smoke.run_live('合同 HT-2026-001 付款合计多少', timeout=10, output_dir=tmp_path)
    assert rec['status'] == 'ok', rec['error']
    assert rec['result']['intent'] == 'sql'
    meta = rec['multi_agent']
    assert meta['requires_human'] is True and meta['human_confirmation'] == 'pending'
    assert len(meta['reviewers']) == 2
    assert rec['output_file'] and Path(rec['output_file']).exists()
