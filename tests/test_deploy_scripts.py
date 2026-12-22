# -*- coding: utf-8 -*-
"""部署运维脚本单测：scripts/load_test.py 与 scripts/deploy_smoke.py（全离线，用假 HTTP 响应）。"""
import json
import sys
import threading
from pathlib import Path
from urllib.parse import urlparse

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import deploy_smoke  # noqa: E402
import load_test  # noqa: E402

FAKE_BASE = 'http://fake.local'


def _path(url: str) -> str:
    return urlparse(url).path


# ---------------------------------------------------------------------------
# load_test 纯函数 / 参数解析 / dry-run
# ---------------------------------------------------------------------------
def test_percentile_and_summarize_latencies():
    assert load_test.percentile([], 50) is None
    assert load_test.percentile([2.5], 95) == 2.5
    vals = list(range(1, 101))
    assert load_test.percentile(vals, 0) == 1.0
    assert load_test.percentile(vals, 50) == pytest.approx(50.5)
    assert load_test.percentile(vals, 95) == pytest.approx(95.05)
    assert load_test.percentile(vals, 99) == pytest.approx(99.01)
    assert load_test.percentile(vals, 100) == 100.0
    assert load_test.percentile([30, 10, 20], 50) == pytest.approx(20.0)
    with pytest.raises(ValueError):
        load_test.percentile([1, 2], 101)

    empty = load_test.summarize_latencies([])
    assert empty == {'count': 0, 'min': None, 'p50': None, 'p95': None,
                     'p99': None, 'max': None, 'mean': None}
    s = load_test.summarize_latencies([1, 2, 3, 4, 100])
    assert s['count'] == 5
    assert s['min'] == 1.0 and s['max'] == 100.0
    assert s['mean'] == 22.0
    assert s['p50'] == 3.0
    assert s['p95'] == pytest.approx(80.8, abs=0.01)


def test_load_questions_parsing(tmp_path):
    default = load_test.load_questions(None)
    assert len(default) == 3
    assert {q['category'] for q in default} == {'sql', 'rag', 'public_ads'}
    assert '2026年二季度服务类收款合同税额合计多少？' in [q['question'] for q in default]
    assert '对甲签证为什么要三方确认？' in [q['question'] for q in default]
    assert '2024财年联邦合同金额最高的授予机构是谁？' in [q['question'] for q in default]

    qfile = tmp_path / 'qs.json'
    qfile.write_text(json.dumps([
        '问题一',
        {'question': '问题二', 'category': 'sql'},
        {'question': '问题三', 'label': 'rag'},
    ], ensure_ascii=False), encoding='utf-8')
    parsed = load_test.load_questions(str(qfile))
    assert [q['question'] for q in parsed] == ['问题一', '问题二', '问题三']
    assert parsed[1]['category'] == 'sql'
    assert parsed[2]['category'] == 'rag'

    inline = load_test.load_questions('["a", {"question": "b", "type": "c"}]')
    assert inline == [{'question': 'a', 'category': ''}, {'question': 'b', 'category': 'c'}]
    wrapped = load_test.load_questions({'questions': ['x']})
    assert wrapped == [{'question': 'x', 'category': ''}]

    for bad in ('', [], '[]', '[not json', str(tmp_path / 'missing.json'),
                [' '], [123]):
        with pytest.raises(ValueError):
            load_test.load_questions(bad)


def test_load_parser_defaults_and_config(monkeypatch):
    args = load_test.build_parser().parse_args([])
    assert args.base_url == load_test.DEFAULT_BASE_URL == 'http://127.0.0.1:8000'
    assert args.concurrency == 20
    assert args.total is None
    assert args.timeout == 300
    assert args.poll_interval == 0.5
    assert args.label == 'run'
    assert args.token is None

    monkeypatch.setenv('CHATBI_ACCESS_TOKEN', 'env-token')
    args = load_test.build_parser().parse_args(['--base-url', 'http://x:9000/'])
    cfg = load_test._config_from_args(args)
    assert cfg['base_url'] == 'http://x:9000'
    assert cfg['total'] == cfg['concurrency'] == 20
    assert cfg['token'] == 'env-token'
    assert args.dry_run is False and args.fail_on_error is False


def test_load_dry_run_no_http(monkeypatch, capsys):
    def _boom(*a, **k):
        raise AssertionError('dry-run 不应发 HTTP 请求')

    monkeypatch.setattr(load_test, '_http_json', _boom)
    rc = load_test.main(['--dry-run', '--concurrency', '2', '--total', '5',
                         '--label', 'demo', '--token', 'secret-token'])
    assert rc == 0
    report = json.loads(capsys.readouterr().out)
    assert report['dry_run'] is True
    assert report['label'] == 'demo'
    assert report['concurrency'] == 2 and report['total'] == 5
    assert report['token_set'] is True
    assert 'secret-token' not in json.dumps(report, ensure_ascii=False)
    assert sum(d['jobs'] for d in report['question_distribution']) == 5
    assert report['endpoints']['submit'] == 'POST /api/chat'


def test_load_bad_questions_returns_2(tmp_path, capsys):
    rc = load_test.main(['--questions', str(tmp_path / 'nope.json')])
    assert rc == 2
    assert 'load_test' in capsys.readouterr().err


# ---------------------------------------------------------------------------
# load_test 假 HTTP 行为测试
# ---------------------------------------------------------------------------
class FakeLoadHTTP:
    """按 question 内容决定提交/轮询行为的假 HTTP 服务（线程安全）。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.calls = []
        self.job_questions = {}
        self.poll_counts = {}
        self.job_seq = 0

    def __call__(self, method, url, payload=None, headers=None, timeout=30.0):
        with self.lock:
            self.calls.append({'method': method, 'url': url, 'payload': payload,
                               'headers': dict(headers or {}), 'timeout': timeout})
        if method == 'POST' and url == FAKE_BASE + '/api/chat':
            q = (payload or {}).get('question', '')
            if q == 'q-429':
                return 429, {'detail': '这个会话还有问题在排队'}, None
            if q == 'q-503':
                return 503, {'detail': '当前排队人数较多'}, None
            if q == 'q-500':
                return 500, {'detail': 'boom'}, None
            if q == 'q-net':
                return 0, None, 'TimeoutError: timed out'
            with self.lock:
                self.job_seq += 1
                job_id = f'job{self.job_seq}'
                self.job_questions[job_id] = q
            return 200, {'job_id': job_id, 'status': 'queued', 'queue_position': 0}, None
        if method == 'GET' and url.startswith(FAKE_BASE + '/api/job/'):
            job_id = url.rsplit('/', 1)[-1]
            q = self.job_questions.get(job_id, '')
            with self.lock:
                count = self.poll_counts.get(job_id, 0) + 1
                self.poll_counts[job_id] = count
            if q == 'q-joberror':
                return 200, {'status': 'error', 'error': 'worker 异常'}, None
            if q == 'q-timeout':
                return 200, {'status': 'queued', 'queue_position': 1}, None
            if count == 1:
                return 200, {'status': 'queued', 'queue_position': 0}, None
            if count == 2:
                return 200, {'status': 'running'}, None
            return 200, {'status': 'done', 'result': {
                'intent': 'sql', 'source': 'SQL查询 1 行', 'answer': '2402.49',
                'sql': 'SELECT SUM(tax_amount) FROM contract_tb',
                'sources': [], 'provenance': {'metric': '合同税额合计'},
                'multi_agent': {'enabled': False},
            }}, None
        raise AssertionError(f'unexpected request: {method} {url}')


def test_load_run_success_with_fake_http(monkeypatch, tmp_path, capsys):
    fake = FakeLoadHTTP()
    monkeypatch.setattr(load_test, '_http_json', fake)
    out_file = tmp_path / 'out' / 'load.json'
    rc = load_test.main(['--base-url', FAKE_BASE, '--concurrency', '2', '--total', '4',
                         '--poll-interval', '0', '--token', 'tok-123',
                         '--output', str(out_file)])
    assert rc == 0
    report = json.loads(capsys.readouterr().out)
    assert report['schema'] == load_test.SCHEMA
    assert report['counts']['total'] == 4
    assert report['counts']['submit_accepted'] == 4
    assert report['counts']['done'] == 4
    assert report['counts']['failed'] == 0
    assert report['success_rate'] == 1.0
    assert report['submit_http_status_counts'] == {'200': 4}
    assert report['intent_counts'] == {'sql': 4}
    assert report['latency_s']['submit']['count'] == 4
    assert report['latency_s']['queue_wait']['count'] == 4
    assert report['latency_s']['e2e']['count'] == 4
    assert report['latency_s']['e2e']['p50'] is not None
    assert report['error_samples'] == []
    assert len(report['per_question']) == 3
    assert report['config'] == {'concurrency': 2, 'total': 4, 'timeout_s': 300.0,
                                'poll_interval_s': 0.0}
    assert report['finished_at'] and report['duration_s'] >= 0
    assert out_file.exists()
    assert json.loads(out_file.read_text(encoding='utf-8')) == report

    submits = [c for c in fake.calls if c['method'] == 'POST']
    assert len(submits) == 4
    sids = {c['payload']['session_id'] for c in submits}
    assert len(sids) == 4  # 唯一 session_id，避免同会话 429
    assert all(c['headers']['Authorization'] == 'Bearer tok-123' for c in submits)
    assert all(c['headers']['X-Access-Token'] == 'tok-123' for c in submits)
    polls = [c for c in fake.calls if c['method'] == 'GET']
    assert polls and all('Authorization' in c['headers'] for c in polls)


def test_load_run_rejections_errors_timeout_and_fail_on_error(monkeypatch, tmp_path, capsys):
    qfile = tmp_path / 'qs.json'
    questions = ['q-ok', 'q-429', 'q-503', 'q-500', 'q-joberror', 'q-timeout']
    qfile.write_text(json.dumps([{'question': q, 'category': 'c'} for q in questions]),
                     encoding='utf-8')

    def _run(extra):
        fake = FakeLoadHTTP()
        monkeypatch.setattr(load_test, '_http_json', fake)
        argv = ['--base-url', FAKE_BASE, '--questions', str(qfile),
                '--concurrency', '6', '--total', '6', '--timeout', '0.08',
                '--poll-interval', '0.01'] + extra
        rc = load_test.main(argv)
        out = capsys.readouterr().out
        return rc, json.loads(out)

    rc, report = _run([])
    assert rc == 0  # 有拒绝/失败默认仍退出 0
    c = report['counts']
    assert c['total'] == 6
    assert c['done'] == 1
    assert c['submit_accepted'] == 3  # ok + joberror + timeout
    assert c['submit_rejected'] == 2
    assert c['submit_error'] == 1
    assert c['job_error'] == 1
    assert c['timeout'] == 1
    assert c['failed'] == 5
    assert report['rejected_by_status'] == {'429': 1, '503': 1}
    assert report['submit_http_status_counts'] == {'200': 3, '429': 1, '503': 1, '500': 1}
    assert report['job_status_counts'] == {'done': 1, 'error': 1, 'timeout': 1}
    kinds = {s['kind'] for s in report['error_samples']}
    assert {'rejected', 'submit_error', 'error', 'timeout'} <= kinds
    assert all('error' in s and s['question'] in questions for s in report['error_samples'])
    # 被拒绝的任务不进入轮询
    assert report['latency_s']['e2e']['count'] == 1

    rc2, _ = _run(['--fail-on-error'])
    assert rc2 == 1


def test_load_internal_error_and_net_error_aggregation():
    records = [
        {'index': 0, 'question': 'q', 'category': 'sql', 'submit_ok': True,
         'submit_http_status': 200, 'submit_latency_s': 0.1, 'status': 'done',
         'e2e_s': 2.0, 'queue_wait_s': 0.5, 'intent': 'sql', 'multi_agent_enabled': True},
        {'index': 1, 'question': 'q', 'category': 'sql', 'submit_ok': False,
         'submit_http_status': 0, 'submit_latency_s': 0.2, 'status': 'submit_error',
         'error': 'TimeoutError: timed out'},
        {'index': 2, 'question': 'q', 'category': 'sql', 'submit_ok': False,
         'submit_http_status': 0, 'submit_latency_s': None, 'status': 'internal_error',
         'error': 'RuntimeError: x'},
    ]
    meta = {'label': 'x', 'base_url': FAKE_BASE, 'started_at': 't0', 'finished_at': 't1',
            'duration_s': 1.0, 'config': {}, 'questions': [{'question': 'q', 'category': 'sql'}]}
    rep = load_test.aggregate_records(records, meta)
    assert rep['counts']['internal_error'] == 1
    assert rep['counts']['submit_error'] == 1
    assert rep['counts']['done'] == 1
    assert rep['multi_agent'] == {'present': 1, 'enabled': 1}
    assert rep['submit_http_status_counts'] == {'200': 1, '0': 2}
    assert rep['per_question'][0]['done'] == 1
    assert len(rep['error_samples']) == 2


# ---------------------------------------------------------------------------
# deploy_smoke 假 HTTP 行为测试
# ---------------------------------------------------------------------------
class FakeSmokeHTTP:
    """模拟 CHATBI server 的各端点，可按需覆盖状态/结果。"""

    def __init__(self, *, health_status=200, health_body=None, ready_status=404,
                 review_items=None, review_status=200, metrics_status=200,
                 review_stats_status=404, prometheus_status=200,
                 prometheus_text='# TYPE chatbi_jobs_total counter\nchatbi_jobs_total 3\n',
                 job_outcomes=None):
        self.calls = []
        self.jobs = {}
        self.seq = 0
        self.health_status = health_status
        self.health_body = health_body
        self.ready_status = ready_status
        self.review_items = review_items
        self.review_status = review_status
        self.metrics_status = metrics_status
        self.review_stats_status = review_stats_status
        self.prometheus_status = prometheus_status
        self.prometheus_text = prometheus_text
        self.job_outcomes = job_outcomes or {}

    def __call__(self, method, url, payload=None, headers=None, timeout=30.0):
        self.calls.append({'method': method, 'url': url, 'payload': payload,
                           'headers': dict(headers or {}), 'timeout': timeout})
        path = _path(url)
        if method == 'GET' and path == '/api/health':
            if self.health_status == 0:
                return 0, None, 'URLError: connection refused'
            body = self.health_body if self.health_body is not None else {
                'status': 'ok', 'version': '2.0.0', 'uptime_s': 1.0,
                'checks': {'mysql': 'ok', 'ollama': 'ok'}, 'queue_len': 0}
            return self.health_status, body, None
        if method == 'GET' and path == '/api/ready':
            if self.ready_status == 200:
                return 200, {'status': 'ready'}, None
            return self.ready_status, {'detail': 'Not Found'}, None
        if method == 'POST' and path == '/api/chat':
            q = (payload or {}).get('question', '')
            outcome = self.job_outcomes.get(q, 'done')
            if outcome == 'submit429':
                return 429, {'detail': '这个会话还有问题在排队'}, None
            if outcome == 'submit401':
                return 401, {'detail': '需要访问口令'}, None
            self.seq += 1
            job_id = f'j{self.seq}'
            self.jobs[job_id] = q
            return 200, {'job_id': job_id, 'status': 'queued', 'queue_position': 0}, None
        if method == 'GET' and path.startswith('/api/job/'):
            job_id = path.rsplit('/', 1)[-1]
            q = self.jobs.get(job_id, '')
            outcome = self.job_outcomes.get(q, 'done')
            if outcome == 'error':
                return 200, {'status': 'error', 'error': 'worker boom'}, None
            if outcome == 'queued':
                return 200, {'status': 'queued', 'queue_position': 1}, None
            if outcome == 'poll404':
                return 404, {'detail': 'job 不存在或已过期'}, None
            if '对甲签证' in q:
                result = {
                    'answer': '对甲签证需要三方确认【参考来源】', 'intent': 'rag',
                    'source': 'RAG混合检索(向量+BM25)', 'sql': '',
                    'sources': [{'title': '签证管理制度', 'snippet': '三方确认要求原文' * 20}],
                    'provenance': {},
                }
            elif '联邦合同' in q:
                result = {
                    'answer': 'Department of Defense 193428602003.20 USD', 'intent': 'sql',
                    'source': 'SQL查询 1 行',
                    'sql': ('SELECT awarding_agency_name, obligation_sum '
                            'FROM pub_contract_agency_year_tb WHERE fiscal_year=2024 '
                            'ORDER BY obligation_sum DESC LIMIT 1'),
                    'sources': [],
                    'provenance': {'metric': '公开合同-授标机构-财年汇总',
                                   'source_table': 'pub_contract_agency_year_tb',
                                   'scope': 'full', 'data_as_of': '2026-12-22',
                                   'data_batch': 'pubads-v1-x'},
                    'multi_agent': {'enabled': False},
                }
            else:
                result = {
                    'answer': '2402.49', 'intent': 'sql', 'source': 'SQL查询 1 行',
                    'sql': 'SELECT SUM(tax_amount) FROM contract_tb',
                    'sources': [],
                    'provenance': {'metric': '合同税额合计', 'source_table': 'contract_tb',
                                   'data_as_of': '2026-12-22', 'data_batch': 'demo'},
                    'multi_agent': {'enabled': False},
                }
            return 200, {'status': 'done', 'result': result}, None
        if method == 'GET' and path == '/api/review':
            if self.review_status != 200:
                return self.review_status, {'detail': 'unauthorized'}, None
            items = self.review_items or []
            return 200, {'status': 'pending', 'items': items, 'events': [],
                         'review_pending': len(items), 'review_total': len(items)}, None
        if method == 'GET' and path == '/api/metrics':
            if self.metrics_status != 200:
                return self.metrics_status, {'detail': 'unauthorized'}, None
            return 200, {'queue_len': 0, 'jobs_submitted': 3, 'jobs_done': 3,
                         'jobs_error': 0, 'review_pending': 0, 'alerts': []}, None
        if method == 'GET' and path == '/api/review/stats':
            if self.review_stats_status != 200:
                return self.review_stats_status, {'detail': 'Not Found'}, None
            return 200, {'review_pending': 1, 'review_approved': 0,
                         'review_rejected': 0, 'review_total': 1}, None
        if method == 'GET' and path == '/metrics':
            if self.prometheus_status != 200:
                return self.prometheus_status, {'detail': 'forbidden'}, None
            return 200, self.prometheus_text, None
        raise AssertionError(f'unexpected request: {method} {url}')


def _checks_by_name(report):
    return {c['name']: c for c in report['checks']}


def test_deploy_parser_defaults_and_validation(monkeypatch):
    args = deploy_smoke.build_parser().parse_args([])
    assert args.base_url == deploy_smoke.DEFAULT_BASE_URL
    assert args.mode == 'quick'
    assert args.timeout == 30
    assert args.json is False and args.dry_run is False
    with pytest.raises(SystemExit):
        deploy_smoke.build_parser().parse_args(['--mode', 'bogus'])

    monkeypatch.setenv('CHATBI_ACCESS_TOKEN', 'env-tok')
    args = deploy_smoke.build_parser().parse_args(['--base-url', 'http://x/'])
    token = args.token if args.token is not None else \
        __import__('os').environ.get('CHATBI_ACCESS_TOKEN', '')
    assert token == 'env-tok'
    assert deploy_smoke.normalize_base_url(args.base_url) == 'http://x'


def test_deploy_dry_run_no_http(monkeypatch, capsys):
    def _boom(*a, **k):
        raise AssertionError('dry-run 不应发 HTTP 请求')

    monkeypatch.setattr(deploy_smoke, '_http_json', _boom)
    rc = deploy_smoke.main(['--dry-run', '--json', '--mode', 'quick', '--token', 'secret'])
    assert rc == 0
    report = json.loads(capsys.readouterr().out)
    assert report['dry_run'] is True and report['mode'] == 'quick'
    assert report['token_set'] is True
    assert 'secret' not in json.dumps(report, ensure_ascii=False)
    names = [c['name'] for c in report['checks']]
    assert names[:2] == ['health', 'readiness']
    assert {'chat_sql', 'chat_rag', 'chat_public_ads', 'review_pending', 'metrics'} <= set(names)
    assert 'prometheus_metrics' not in names and 'review_stats' not in names

    rc2 = deploy_smoke.main(['--dry-run', '--json', '--mode', 'full'])
    assert rc2 == 0
    full = json.loads(capsys.readouterr().out)
    full_names = [c['name'] for c in full['checks']]
    assert {'review_stats', 'prometheus_metrics'} <= set(full_names)
    assert set(names) <= set(full_names)

    rc3 = deploy_smoke.main(['--dry-run'])
    assert rc3 == 0
    human = capsys.readouterr().out
    assert '[PLAN] health' in human and 'chat_sql' in human


def test_deploy_quick_success_empty_pending_not_failure(monkeypatch, capsys):
    fake = FakeSmokeHTTP(review_items=[])
    monkeypatch.setattr(deploy_smoke, '_http_json', fake)
    rc = deploy_smoke.main(['--base-url', FAKE_BASE, '--mode', 'quick', '--json',
                            '--timeout', '2', '--token', 'tok'])
    assert rc == 0
    report = json.loads(capsys.readouterr().out)
    assert report['ok'] is True and report['overall'] == 'PASS'
    assert report['summary']['required_failed'] == 0
    checks = _checks_by_name(report)
    assert checks['health']['status'] == 'PASS'
    assert checks['readiness']['status'] == 'SKIP'
    assert checks['readiness']['required'] is False
    for name in ('chat_sql', 'chat_rag', 'chat_public_ads'):
        assert checks[name]['status'] == 'PASS', checks[name]
        assert checks[name]['data']['final_job_status'] == 'done'
    assert checks['chat_sql']['data']['intent'] == 'sql'
    assert checks['chat_sql']['data']['sql_present'] is True
    assert checks['chat_rag']['data']['intent'] == 'rag'
    assert checks['chat_rag']['data']['sources']['count'] == 1
    assert checks['chat_public_ads']['data']['provenance']['source_table'] == \
        'pub_contract_agency_year_tb'
    # quick 模式 pending 为空仍 PASS 并如实报告
    assert checks['review_pending']['status'] == 'PASS'
    assert checks['review_pending']['data']['pending_items'] == 0
    assert checks['metrics']['status'] == 'PASS'
    assert checks['metrics']['data']['jobs_submitted'] == 3

    # token 同时进 Authorization 与 X-Access-Token；session_id 唯一
    chat_calls = [c for c in fake.calls if c['method'] == 'POST']
    assert len(chat_calls) == 3
    assert all(c['headers']['Authorization'] == 'Bearer tok' for c in chat_calls)
    assert all(c['headers']['X-Access-Token'] == 'tok' for c in chat_calls)
    assert len({c['payload']['session_id'] for c in chat_calls}) == 3


def test_deploy_full_empty_pending_fails_but_full_success_passes(monkeypatch, capsys):
    fake = FakeSmokeHTTP(review_items=[])
    monkeypatch.setattr(deploy_smoke, '_http_json', fake)
    rc = deploy_smoke.main(['--base-url', FAKE_BASE, '--mode', 'full', '--json',
                            '--timeout', '2'])
    assert rc == 1
    report = json.loads(capsys.readouterr().out)
    assert report['overall'] == 'FAIL'
    checks = _checks_by_name(report)
    assert checks['review_pending']['status'] == 'FAIL'
    assert checks['prometheus_metrics']['status'] == 'PASS'
    assert checks['review_stats']['status'] == 'SKIP'
    assert checks['review_stats']['required'] is False
    assert checks['health']['status'] == 'PASS'

    fake2 = FakeSmokeHTTP(review_items=[{'id': 7, 'question': '某问题'}],
                          review_stats_status=200)
    monkeypatch.setattr(deploy_smoke, '_http_json', fake2)
    rc2 = deploy_smoke.main(['--base-url', FAKE_BASE, '--mode', 'full', '--json',
                             '--timeout', '2'])
    assert rc2 == 0
    report2 = json.loads(capsys.readouterr().out)
    assert report2['overall'] == 'PASS'
    checks2 = _checks_by_name(report2)
    assert checks2['review_pending']['data']['pending_items'] == 1
    assert checks2['review_stats']['status'] == 'PASS'
    assert checks2['chat_sql']['warnings'] == []
    assert checks2['chat_public_ads']['warnings'] == []


def test_deploy_health_degraded_or_unreachable_fails(monkeypatch, capsys):
    fake = FakeSmokeHTTP(health_body={'status': 'degraded', 'version': '2.0.0',
                                      'checks': {'mysql': 'down', 'ollama': 'ok'}})
    monkeypatch.setattr(deploy_smoke, '_http_json', fake)
    rc = deploy_smoke.main(['--base-url', FAKE_BASE, '--mode', 'quick', '--json',
                            '--timeout', '2'])
    assert rc == 1
    rep = json.loads(capsys.readouterr().out)
    checks = _checks_by_name(rep)
    assert checks['health']['status'] == 'FAIL'
    assert 'degraded' in checks['health']['detail']
    assert rep['summary']['required_failed'] >= 1

    fake_unreach = FakeSmokeHTTP(health_status=0)
    monkeypatch.setattr(deploy_smoke, '_http_json', fake_unreach)
    rc2 = deploy_smoke.main(['--base-url', FAKE_BASE, '--mode', 'quick', '--json',
                             '--timeout', '2'])
    assert rc2 == 1
    rep2 = json.loads(capsys.readouterr().out)
    assert _checks_by_name(rep2)['health']['status'] == 'FAIL'


def test_deploy_question_error_rejection_timeout_and_poll_error(monkeypatch, capsys):
    sql_q = deploy_smoke.SMOKE_QUESTIONS[0]['question']
    rag_q = deploy_smoke.SMOKE_QUESTIONS[1]['question']
    ads_q = deploy_smoke.SMOKE_QUESTIONS[2]['question']

    fake = FakeSmokeHTTP(job_outcomes={sql_q: 'error', rag_q: 'submit429', ads_q: 'poll404'})
    monkeypatch.setattr(deploy_smoke, '_http_json', fake)
    rc = deploy_smoke.main(['--base-url', FAKE_BASE, '--json', '--timeout', '2'])
    assert rc == 1
    rep = json.loads(capsys.readouterr().out)
    checks = _checks_by_name(rep)
    assert checks['chat_sql']['status'] == 'FAIL'
    assert 'worker boom' in checks['chat_sql']['detail']
    assert checks['chat_rag']['status'] == 'FAIL'
    assert '429' in checks['chat_rag']['detail']
    assert checks['chat_public_ads']['status'] == 'FAIL'
    assert '404' in checks['chat_public_ads']['detail']

    # 超时路径：job 一直 queued
    fake_timeout = FakeSmokeHTTP(job_outcomes={sql_q: 'queued', rag_q: 'queued', ads_q: 'queued'})
    monkeypatch.setattr(deploy_smoke, '_http_json', fake_timeout)
    monkeypatch.setattr(deploy_smoke, 'SMOKE_POLL_INTERVAL', 0.01)
    rc2 = deploy_smoke.main(['--base-url', FAKE_BASE, '--json', '--timeout', '0.06'])
    assert rc2 == 1
    rep2 = json.loads(capsys.readouterr().out)
    checks2 = _checks_by_name(rep2)
    for name in ('chat_sql', 'chat_rag', 'chat_public_ads'):
        assert checks2[name]['status'] == 'FAIL'
        assert '超时' in checks2[name]['detail']


def test_deploy_metrics_unauthorized_skipped_not_failure(monkeypatch, capsys):
    fake = FakeSmokeHTTP(metrics_status=401)
    monkeypatch.setattr(deploy_smoke, '_http_json', fake)
    rc = deploy_smoke.main(['--base-url', FAKE_BASE, '--json', '--timeout', '2'])
    assert rc == 0
    rep = json.loads(capsys.readouterr().out)
    checks = _checks_by_name(rep)
    assert checks['metrics']['status'] == 'SKIP'
    assert checks['metrics']['required'] is False
    assert rep['overall'] == 'PASS'


def test_deploy_full_strict_question_fails_on_intent_mismatch(monkeypatch, capsys):
    # RAG 题返回 intent=sql 且无 sources → quick 仅告警 PASS；full 严格校验 FAIL
    fake = FakeSmokeHTTP()
    orig_call = fake.__call__

    def _patched(method, url, payload=None, headers=None, timeout=30.0):
        path = _path(url)
        if method == 'GET' and path.startswith('/api/job/'):
            job_id = path.rsplit('/', 1)[-1]
            q = fake.jobs.get(job_id, '')
            if '对甲签证' in q:
                return 200, {'status': 'done', 'result': {
                    'answer': '答', 'intent': 'sql', 'source': 'SQL查询',
                    'sql': '', 'sources': [], 'provenance': {}}}, None
        return orig_call(method, url, payload, headers, timeout)

    monkeypatch.setattr(deploy_smoke, '_http_json', _patched)
    rc = deploy_smoke.main(['--base-url', FAKE_BASE, '--mode', 'quick', '--json',
                            '--timeout', '2'])
    assert rc == 0
    quick = json.loads(capsys.readouterr().out)
    rag_check = _checks_by_name(quick)['chat_rag']
    assert rag_check['status'] == 'PASS'
    assert rag_check['warnings']

    rc2 = deploy_smoke.main(['--base-url', FAKE_BASE, '--mode', 'full', '--json',
                             '--timeout', '2'])
    assert rc2 == 1
    full = json.loads(capsys.readouterr().out)
    assert _checks_by_name(full)['chat_rag']['status'] == 'FAIL'


def test_summarize_result_is_compact_and_truncates():
    long_answer = '答案' * 300
    long_src = '原文内容' * 200
    result = {
        'intent': 'rag', 'source': 'RAG混合检索(向量+BM25)', 'answer': long_answer,
        'sql': 'SELECT ' + 'x' * 900,
        'sources': [{'title': '制度A', 'text': long_src}] * 5,
        'provenance': {'metric': 'm', 'source_table': 'contract_tb',
                       'data_as_of': '2026-12-22', 'data_batch': 'b',
                       'scope': 'full', 'extra_field': 'x'},
        'multi_agent': {
            'enabled': True, 'verdict': 'flag', 'requires_human': True,
            'human_confirmation': 'pending', 'review_id': 12,
            'plan': {'steps': [1, 2, 3]}, 'reviewers': [{'model': 'a'}, {'model': 'b'}],
            'consensus': {'verdict': 'warn', 'detail': 'x' * 999},
            'deterministic_checks': {'db_execution_truth': True},
            'reason': 'r' * 999,
        },
        'db_rows': [['huge'] * 100],
    }
    s = deploy_smoke.summarize_result(result)
    assert s['intent'] == 'rag'
    assert s['answer_len'] == len(long_answer)
    assert len(s['answer_preview']) == 120
    assert s['sql_present'] is True and len(s['sql']) <= 501
    assert s['sources']['count'] == 5 and len(s['sources']['items']) == 3
    assert len(s['sources']['items'][0]['preview']) == 160
    assert s['provenance']['present'] is True
    assert s['provenance']['source_table'] == 'contract_tb'
    assert 'extra_field' in s['provenance']['keys']
    ma = s['multi_agent']
    assert ma['present'] is True and ma['enabled'] is True
    assert ma['requires_human'] is True and ma['review_id'] == 12
    assert ma['plan_steps'] == 3 and ma['reviewers_count'] == 2
    assert ma['consensus'] == {'verdict': 'warn'}
    assert ma['deterministic_checks'] == {'db_execution_truth': True}
    assert len(ma['reason']) == 200
    dumped = json.dumps(s, ensure_ascii=False)
    assert 'db_rows' not in dumped
    assert len(dumped) < 4000  # 没有把完整答案/结果大段塞入摘要

    disabled = deploy_smoke.summarize_result({'answer': 'x', 'multi_agent': {'enabled': False}})
    assert disabled['multi_agent'] == {'present': True, 'enabled': False}
    assert disabled['provenance'] == {'present': False, 'keys': []}
    assert deploy_smoke.summarize_result({})['multi_agent'] is None
