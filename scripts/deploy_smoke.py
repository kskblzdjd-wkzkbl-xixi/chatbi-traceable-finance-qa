#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CHATBI 部署后冒烟脚本：健康检查 + SQL/RAG/公开 ADS 三条链路 + 审核队列 + 指标。

模式：
- quick（默认）：健康 200 且 status=ok；3 条 smoke 问题轮询到 done；/api/review 返回 200；
  /api/metrics 可访问时检查 200；pending 审核队列为空不算失败，只报告。
- full：在 quick 基础上严格校验 intent 与证据字段（SQL 非空/来源/provenance/RAG sources），
  要求 pending 审核队列至少有 1 条待确认项，并检查 /metrics Prometheus 文本与 /api/review/stats
  （不存在则跳过）。

只依赖标准库；请求均带超时与轮询上限；不输出大段答案/结果，仅收集紧凑摘要。
退出码：全部必需检查通过返回 0，否则返回 1；参数错误返回 2。

用法示例：
  python scripts/deploy_smoke.py --dry-run
  python scripts/deploy_smoke.py --base-url http://127.0.0.1:8000 --mode quick --json
  python scripts/deploy_smoke.py --base-url https://chatbi.example.com --mode full \
      --token "$CHATBI_ACCESS_TOKEN" --timeout 60
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime

DEFAULT_BASE_URL = 'http://127.0.0.1:8000'
DEFAULT_TIMEOUT = 30.0
DEFAULT_MODE = 'quick'
SMOKE_POLL_INTERVAL = 0.5
SCHEMA = 'chatbi.deploy_smoke.v1'

SMOKE_QUESTIONS = [
    {'name': 'chat_sql', 'label': 'sql', 'expected_intent': 'sql',
     'question': '天晟2026年二季度服务类收款合同税额合计多少？'},
    {'name': 'chat_rag', 'label': 'rag', 'expected_intent': 'rag',
     'question': '对甲签证为什么要三方确认？'},
    {'name': 'chat_public_ads', 'label': 'public_ads', 'expected_intent': 'sql',
     'question': '2024 财年联邦合同金额最高的授予机构是谁？'},
]


def _auth_headers(token: str, json_body: bool = False) -> dict:
    headers = {'Accept': 'application/json', 'User-Agent': 'chatbi-deploy-smoke/1.0'}
    if json_body:
        headers['Content-Type'] = 'application/json'
    if token:
        # 兼容 Bearer 约定与 CHATBI server 实际校验的 X-Access-Token
        headers['Authorization'] = f'Bearer {token}'
        headers['X-Access-Token'] = token
    return headers


def _http_json(method: str, url: str, payload=None, headers=None, timeout: float = 30.0):
    """发一次 HTTP 请求，返回 (status_code, body, error)。

    status_code=0 表示传输错误；非 2xx 返回真实状态码与解析后的 body；不抛异常。
    """
    hdrs = dict(headers or {})
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        hdrs.setdefault('Content-Type', 'application/json')
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = int(getattr(resp, 'status', 200) or 200)
            raw = resp.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as e:
        status = int(e.code)
        try:
            raw = e.read().decode('utf-8', 'replace')
        except Exception:
            raw = ''
    except Exception as e:  # noqa: BLE001 — 网络/超时统一结构化返回
        return 0, None, f'{type(e).__name__}: {str(e)[:300]}'
    body = raw
    if raw:
        try:
            body = json.loads(raw)
        except (ValueError, TypeError):
            body = raw
    return status, body, None


def _error_detail(body, error) -> str:
    if error:
        return str(error)[:300]
    if isinstance(body, dict):
        for key in ('detail', 'error', 'message'):
            if body.get(key):
                return str(body[key])[:300]
        return json.dumps(body, ensure_ascii=False)[:300]
    if isinstance(body, str):
        return body.strip()[:300]
    return str(body)[:300]


def normalize_base_url(url: str) -> str:
    base = (url or '').strip().rstrip('/')
    if not base:
        raise ValueError('base_url 不能为空')
    if '://' not in base:
        base = 'http://' + base
    return base


def _check(name: str, required: bool, status: str, detail: str, data=None, **extra) -> dict:
    item = {'name': name, 'required': bool(required), 'status': status,
            'detail': detail, 'data': data if data is not None else {}}
    item.update(extra)
    return item


def summarize_result(result: dict) -> dict:
    """把 /api/job 的 result 压成紧凑摘要：不落完整答案、不落大段 sources。"""
    result = result if isinstance(result, dict) else {}
    answer = result.get('answer')
    answer_text = answer if isinstance(answer, str) else ('' if answer is None else str(answer))
    sql_text = str(result.get('sql') or '')
    sources = result.get('sources')
    sources_list = sources if isinstance(sources, list) else []

    source_items = []
    for s in sources_list[:3]:
        if isinstance(s, dict):
            preview = s.get('text') or s.get('content') or s.get('snippet') or s.get('source') or ''
            title = s.get('title') or s.get('name') or s.get('source_name') or ''
            source_items.append({'title': str(title)[:100], 'preview': str(preview)[:160]})
        else:
            source_items.append({'title': '', 'preview': str(s)[:160]})

    prov = result.get('provenance')
    if isinstance(prov, dict) and prov:
        provenance = {
            'present': True,
            'metric': str(prov.get('metric') or '')[:80],
            'source_table': str(prov.get('source_table') or '')[:100],
            'data_as_of': str(prov.get('data_as_of') or '')[:40],
            'data_batch': str(prov.get('data_batch') or '')[:80],
            'scope': str(prov.get('scope') or '')[:40],
            'keys': sorted(str(k) for k in prov.keys())[:30],
        }
    else:
        provenance = {'present': bool(prov), 'keys': []}

    ma = result.get('multi_agent')
    if isinstance(ma, dict) and ma:
        multi_agent = {'present': True, 'enabled': bool(ma.get('enabled'))}
        for key in ('verdict', 'requires_human', 'human_confirmation', 'review_id',
                    'degraded', 'human_review'):
            if key in ma:
                val = ma.get(key)
                multi_agent[key] = val if isinstance(val, (bool, int, float, type(None))) else str(val)[:120]
        if 'reason' in ma and ma.get('reason'):
            multi_agent['reason'] = str(ma.get('reason'))[:200]
        if isinstance(ma.get('plan'), dict):
            steps = ma['plan'].get('steps')
            multi_agent['plan_steps'] = len(steps) if isinstance(steps, list) else None
        if isinstance(ma.get('reviewers'), list):
            multi_agent['reviewers_count'] = len(ma['reviewers'])
        consensus = ma.get('consensus')
        if isinstance(consensus, dict):
            multi_agent['consensus'] = {
                k: consensus[k] for k in ('verdict', 'agree', 'score', 'status')
                if k in consensus and isinstance(consensus[k], (bool, int, float, str, type(None)))
            }
        if isinstance(ma.get('deterministic_checks'), dict):
            multi_agent['deterministic_checks'] = {
                str(k): v for k, v in ma['deterministic_checks'].items()
                if isinstance(v, (bool, int, float, str, type(None)))
            }
    elif ma is not None:
        multi_agent = {'present': True, 'enabled': bool(ma) if isinstance(ma, bool) else None}
    else:
        multi_agent = None

    return {
        'intent': str(result.get('intent') or ''),
        'source': str(result.get('source') or '')[:120],
        'answer_len': len(answer_text),
        'answer_preview': answer_text[:120],
        'sql_present': bool(sql_text.strip()),
        'sql_len': len(sql_text),
        'sql': sql_text[:500] + ('…' if len(sql_text) > 500 else ''),
        'sources': {'count': len(sources_list), 'items': source_items},
        'provenance': provenance,
        'multi_agent': multi_agent,
    }


def check_health(base_url: str, token: str, timeout: float) -> dict:
    status, body, err = _http_json(
        'GET', base_url + '/api/health', None, _auth_headers(token),
        max(1.0, min(timeout, 30.0)))
    if status == 0:
        return _check('health', True, 'FAIL', f'请求失败：{err}', {'http_status': 0})
    if status != 200 or not isinstance(body, dict):
        return _check('health', True, 'FAIL',
                      f'HTTP {status}: {_error_detail(body, err)}', {'http_status': status})
    hstatus = body.get('status')
    checks = body.get('checks') if isinstance(body.get('checks'), dict) else {}
    data = {'http_status': status, 'status': hstatus, 'version': body.get('version'),
            'checks': checks, 'queue_len': body.get('queue_len')}
    if hstatus == 'ok':
        return _check('health', True, 'PASS',
                      f"HTTP 200 status=ok checks={checks} version={body.get('version')}", data)
    return _check('health', True, 'FAIL',
                  f"HTTP 200 但 status={hstatus} checks={checks}", data)


def check_readiness(base_url: str, token: str, timeout: float) -> dict:
    """可选就绪端点：不存在（404/405）记 SKIP，不算失败。"""
    status, body, err = _http_json(
        'GET', base_url + '/api/ready', None, _auth_headers(token),
        max(1.0, min(timeout, 30.0)))
    if status in (404, 405):
        return _check('readiness', False, 'SKIP', f'端点不存在（HTTP {status}），跳过',
                      {'http_status': status})
    if status == 200:
        return _check('readiness', True, 'PASS', 'HTTP 200 /api/ready',
                      {'http_status': status, 'body': body if isinstance(body, (dict, list)) else str(body)[:200]})
    if status == 0:
        return _check('readiness', True, 'FAIL', f'请求失败：{err}', {'http_status': 0})
    return _check('readiness', True, 'FAIL',
                  f'HTTP {status}: {_error_detail(body, err)}', {'http_status': status})


def check_question(base_url: str, spec: dict, token: str, timeout: float, mode: str) -> dict:
    name = spec['name']
    question = spec['question']
    expected_intent = spec.get('expected_intent') or ''
    label = spec.get('label') or name
    headers = _auth_headers(token, json_body=True)
    session_id = f'smoke-{label}-{uuid.uuid4().hex[:8]}'
    t0 = time.perf_counter()
    http_timeout = max(1.0, min(timeout, 30.0))

    status, body, err = _http_json(
        'POST', base_url + '/api/chat',
        {'question': question, 'session_id': session_id}, headers, http_timeout)
    if status == 0 or status < 200 or status >= 300:
        detail = f'submit HTTP {status}: {_error_detail(body, err)}' if status else f'submit 失败：{err}'
        return _check(name, True, 'FAIL', detail,
                      {'phase': 'submit', 'http_status': status, 'label': label,
                       'question': question, 'error': _error_detail(body, err)},
                      label=label, question=question, expected_intent=expected_intent)
    if not isinstance(body, dict) or not body.get('job_id'):
        return _check(name, True, 'FAIL', 'submit 响应缺少 job_id',
                      {'phase': 'submit', 'http_status': status, 'label': label,
                       'question': question},
                      label=label, question=question, expected_intent=expected_intent)

    job_id = str(body['job_id'])
    deadline = t0 + timeout
    poll_headers = _auth_headers(token, json_body=False)
    last_status = str(body.get('status') or 'queued')
    terminal = None
    poll_failures = 0
    polls = 0

    while True:
        remaining = deadline - time.perf_counter()
        if remaining <= 0:
            break
        polls += 1
        p_status, p_body, p_err = _http_json(
            'GET', f'{base_url}/api/job/{job_id}', None, poll_headers,
            max(0.5, min(http_timeout, remaining)))
        if p_status == 0 or p_status >= 500:
            poll_failures += 1
            if poll_failures >= 3:
                detail = f'轮询连续失败：{_error_detail(p_body, p_err)}'
                return _check(name, True, 'FAIL', detail,
                              {'phase': 'poll', 'job_id': job_id, 'label': label,
                               'question': question, 'polls': polls},
                              label=label, question=question, expected_intent=expected_intent)
            remain = deadline - time.perf_counter()
            if remain <= 0:
                break
            time.sleep(min(SMOKE_POLL_INTERVAL, remain))
            continue
        poll_failures = 0
        if p_status != 200:
            detail = f'poll HTTP {p_status}: {_error_detail(p_body, p_err)}'
            return _check(name, True, 'FAIL', detail,
                          {'phase': 'poll', 'job_id': job_id, 'http_status': p_status,
                           'label': label, 'question': question, 'polls': polls},
                          label=label, question=question, expected_intent=expected_intent)
        jb = p_body if isinstance(p_body, dict) else {}
        jstatus = str(jb.get('status') or '')
        if jstatus in ('queued', 'running'):
            last_status = jstatus
            remain = deadline - time.perf_counter()
            if remain <= 0:
                break
            time.sleep(min(SMOKE_POLL_INTERVAL, remain))
            continue
        if jstatus in ('done', 'error'):
            terminal = (jstatus, jb)
            break
        detail = f'未知 job 状态：{jstatus!r}'
        return _check(name, True, 'FAIL', detail,
                      {'phase': 'poll', 'job_id': job_id, 'label': label, 'question': question,
                       'polls': polls},
                      label=label, question=question, expected_intent=expected_intent)

    duration_s = round(time.perf_counter() - t0, 3)
    if terminal is None:
        detail = f'超时 {timeout}s（最后状态={last_status}）'
        return _check(name, True, 'FAIL', detail,
                      {'phase': 'poll', 'job_id': job_id, 'label': label, 'question': question,
                       'duration_s': duration_s, 'last_status': last_status, 'polls': polls},
                      label=label, question=question, expected_intent=expected_intent)

    jstatus, jb = terminal
    if jstatus == 'error':
        jerr = str(jb.get('error') or '未知错误')[:300]
        return _check(name, True, 'FAIL', f'job error: {jerr}',
                      {'phase': 'job', 'job_id': job_id, 'label': label, 'question': question,
                       'final_job_status': 'error', 'duration_s': duration_s, 'error': jerr},
                      label=label, question=question, expected_intent=expected_intent)

    result = jb.get('result') if isinstance(jb.get('result'), dict) else {}
    summary = summarize_result(result)
    intent_match = (not expected_intent) or (summary['intent'] == expected_intent)
    data = {
        'job_id': job_id,
        'label': label,
        'question': question,
        'final_job_status': 'done',
        'duration_s': duration_s,
        'polls': polls,
        'intent_expected': expected_intent,
        'intent_match': intent_match,
        **summary,
    }
    warnings = []
    if not intent_match:
        warnings.append(f"intent={summary['intent']} 期望 {expected_intent}")
    if expected_intent == 'sql':
        if not summary['sql_present']:
            warnings.append('sql 为空')
        if not summary['provenance'].get('present'):
            warnings.append('provenance 为空')
    if expected_intent == 'rag' and summary['sources']['count'] == 0:
        warnings.append('sources 为空')

    detail_bits = [
        f"done in {duration_s}s",
        f"intent={summary['intent'] or '-'}",
        f"source={summary['source'] or '-'}",
        f"sql={'yes' if summary['sql_present'] else 'no'}",
        f"sources={summary['sources']['count']}",
        f"provenance={'yes' if summary['provenance'].get('present') else 'no'}",
        f"multi_agent={'none' if summary['multi_agent'] is None else ('on' if summary['multi_agent'].get('enabled') else 'off')}",
    ]
    if mode == 'full':
        if warnings:
            return _check(name, True, 'FAIL',
                          f"{'; '.join(detail_bits)}; 严格校验失败: {'; '.join(warnings)}",
                          data, label=label, question=question,
                          expected_intent=expected_intent, warnings=warnings)
        return _check(name, True, 'PASS', '; '.join(detail_bits), data,
                      label=label, question=question, expected_intent=expected_intent,
                      warnings=[])
    if warnings:
        detail_bits.append('warnings=' + '; '.join(warnings))
    return _check(name, True, 'PASS', '; '.join(detail_bits), data,
                  label=label, question=question, expected_intent=expected_intent,
                  warnings=warnings)


def check_review(base_url: str, token: str, timeout: float, mode: str) -> dict:
    url = base_url + '/api/review?status=pending&limit=1'
    status, body, err = _http_json('GET', url, None, _auth_headers(token),
                                   max(1.0, min(timeout, 30.0)))
    if status == 0:
        return _check('review_pending', True, 'FAIL', f'请求失败：{err}', {'http_status': 0})
    if status != 200 or not isinstance(body, dict):
        return _check('review_pending', True, 'FAIL',
                      f'HTTP {status}: {_error_detail(body, err)}', {'http_status': status})
    items = body.get('items') if isinstance(body.get('items'), list) else []
    data = {
        'http_status': status,
        'status_filter': body.get('status'),
        'pending_items': len(items),
        'review_pending': body.get('review_pending'),
        'review_total': body.get('review_total'),
        'events_count': len(body.get('events') or []) if isinstance(body.get('events'), list) else None,
    }
    detail = (f"HTTP 200 返回 {len(items)} 条 pending（review_pending={data['review_pending']}, "
              f"review_total={data['review_total']}）")
    if mode == 'full' and not items:
        return _check('review_pending', True, 'FAIL',
                      detail + '；full 模式要求存在待人工确认项', data)
    return _check('review_pending', True, 'PASS', detail, data)


def check_metrics(base_url: str, token: str, timeout: float) -> dict:
    status, body, err = _http_json('GET', base_url + '/api/metrics', None,
                                   _auth_headers(token), max(1.0, min(timeout, 30.0)))
    if status in (401, 403):
        hint = '检查 --token / CHATBI_ACCESS_TOKEN' if token else '服务端可能开启了 CHATBI_ACCESS_TOKEN'
        return _check('metrics', False, 'SKIP',
                      f'HTTP {status} 不可访问（{hint}）', {'http_status': status})
    if status in (404, 405):
        return _check('metrics', False, 'SKIP', f'端点不存在（HTTP {status}）',
                      {'http_status': status})
    if status == 0:
        return _check('metrics', True, 'FAIL', f'请求失败：{err}', {'http_status': 0})
    if status != 200 or not isinstance(body, dict):
        return _check('metrics', True, 'FAIL',
                      f'HTTP {status}: {_error_detail(body, err)}', {'http_status': status})
    alerts = body.get('alerts')
    data = {
        'http_status': status,
        'keys_count': len(body),
        'queue_len': body.get('queue_len'),
        'jobs_submitted': body.get('jobs_submitted'),
        'jobs_done': body.get('jobs_done'),
        'jobs_error': body.get('jobs_error'),
        'review_pending': body.get('review_pending'),
        'alerts_count': len(alerts) if isinstance(alerts, list) else None,
    }
    return _check('metrics', True, 'PASS',
                  f"HTTP 200 keys={len(body)} queue_len={data['queue_len']} "
                  f"jobs_submitted={data['jobs_submitted']} alerts={data['alerts_count']}", data)


def check_prometheus(base_url: str, token: str, timeout: float) -> dict:
    status, body, err = _http_json('GET', base_url + '/metrics', None,
                                   _auth_headers(token), max(1.0, min(timeout, 30.0)))
    if status in (401, 403, 404, 405):
        return _check('prometheus_metrics', False, 'SKIP',
                      f'HTTP {status} 不可访问/不存在', {'http_status': status})
    if status == 0:
        return _check('prometheus_metrics', True, 'FAIL', f'请求失败：{err}', {'http_status': 0})
    text = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
    if status != 200:
        return _check('prometheus_metrics', True, 'FAIL',
                      f'HTTP {status}: {_error_detail(body, err)}', {'http_status': status})
    has_metric = 'chatbi_jobs_total' in text
    data = {'http_status': status, 'text_len': len(text), 'has_chatbi_jobs_total': has_metric}
    if not has_metric:
        return _check('prometheus_metrics', True, 'FAIL',
                      'HTTP 200 但未找到 chatbi_jobs_total 指标', data)
    return _check('prometheus_metrics', True, 'PASS',
                  f'HTTP 200 含 chatbi_jobs_total（{len(text)} 字节）', data)


def check_review_stats(base_url: str, token: str, timeout: float) -> dict:
    status, body, err = _http_json('GET', base_url + '/api/review/stats', None,
                                   _auth_headers(token), max(1.0, min(timeout, 30.0)))
    if status in (404, 405):
        return _check('review_stats', False, 'SKIP', f'端点不存在（HTTP {status}）',
                      {'http_status': status})
    if status in (401, 403):
        return _check('review_stats', False, 'SKIP', f'HTTP {status} 不可访问',
                      {'http_status': status})
    if status == 0:
        return _check('review_stats', False, 'FAIL', f'请求失败：{err}', {'http_status': 0})
    if status != 200 or not isinstance(body, dict):
        return _check('review_stats', False, 'FAIL',
                      f'HTTP {status}: {_error_detail(body, err)}', {'http_status': status})
    data = {k: body.get(k) for k in ('review_pending', 'review_approved', 'review_rejected',
                                     'review_total', 'status') if k in body}
    data['http_status'] = status
    return _check('review_stats', False, 'PASS', f'HTTP 200 {data}', data)


def build_plan(mode: str) -> list[dict]:
    plan = [
        {'name': 'health', 'method': 'GET', 'path': '/api/health', 'required': True,
         'description': '健康检查：HTTP 200 且 status=ok'},
        {'name': 'readiness', 'method': 'GET', 'path': '/api/ready', 'required': False,
         'description': '可选就绪端点：404/405 跳过'},
    ]
    for spec in SMOKE_QUESTIONS:
        plan.append({
            'name': spec['name'], 'method': 'POST', 'path': '/api/chat',
            'poll': 'GET /api/job/{job_id}', 'required': True,
            'label': spec['label'], 'question': spec['question'],
            'expected_intent': spec['expected_intent'],
            'description': f"提交 {spec['label']} 冒烟问题并轮询到 done"
                          + ('，严格校验 intent/证据' if mode == 'full' else ''),
        })
    plan.append({
        'name': 'review_pending', 'method': 'GET',
        'path': '/api/review?status=pending&limit=1', 'required': True,
        'description': '人工确认队列接口可用'
                       + ('；full 模式要求至少 1 条 pending' if mode == 'full'
                          else '；quick 模式允许 pending 为空'),
    })
    plan.append({'name': 'metrics', 'method': 'GET', 'path': '/api/metrics', 'required': True,
                 'description': '指标 JSON：200 通过，401/403/404 跳过'})
    if mode == 'full':
        plan.append({'name': 'review_stats', 'method': 'GET', 'path': '/api/review/stats',
                     'required': False, 'description': '审核统计端点（不存在则跳过）'})
        plan.append({'name': 'prometheus_metrics', 'method': 'GET', 'path': '/metrics',
                     'required': True, 'description': 'Prometheus 文本含 chatbi_jobs_total'})
    return plan


def dry_run_report(mode: str, base_url: str, token_set: bool, timeout: float) -> dict:
    return {
        'schema': SCHEMA,
        'dry_run': True,
        'mode': mode,
        'base_url': base_url,
        'token_set': bool(token_set),
        'timeout_s': timeout,
        'checks': build_plan(mode),
        'notes': ['dry-run 仅列出检查项，不发送 HTTP 请求'],
    }


def run_smoke(base_url: str, token: str = '', mode: str = DEFAULT_MODE,
              timeout: float = DEFAULT_TIMEOUT) -> dict:
    base_url = normalize_base_url(base_url)
    if mode not in ('quick', 'full'):
        raise ValueError('mode 只能是 quick 或 full')
    timeout = float(timeout)
    if timeout <= 0:
        raise ValueError('timeout 必须 > 0')

    started_at = datetime.now().isoformat(timespec='seconds')
    t0 = time.perf_counter()
    checks: list[dict] = []
    checks.append(check_health(base_url, token, timeout))
    checks.append(check_readiness(base_url, token, timeout))
    for spec in SMOKE_QUESTIONS:
        checks.append(check_question(base_url, spec, token, timeout, mode))
    checks.append(check_review(base_url, token, timeout, mode))
    checks.append(check_metrics(base_url, token, timeout))
    if mode == 'full':
        checks.append(check_review_stats(base_url, token, timeout))
        checks.append(check_prometheus(base_url, token, timeout))

    duration_s = round(time.perf_counter() - t0, 3)
    finished_at = datetime.now().isoformat(timespec='seconds')
    passed = sum(1 for c in checks if c['status'] == 'PASS')
    failed = sum(1 for c in checks if c['status'] == 'FAIL')
    skipped = sum(1 for c in checks if c['status'] == 'SKIP')
    warned = sum(1 for c in checks if c['status'] == 'WARN')
    required_failed = sum(1 for c in checks
                          if c['required'] and c['status'] not in ('PASS', 'SKIP'))
    ok = required_failed == 0
    return {
        'schema': SCHEMA,
        'dry_run': False,
        'mode': mode,
        'base_url': base_url,
        'started_at': started_at,
        'finished_at': finished_at,
        'duration_s': duration_s,
        'token_set': bool(token),
        'summary': {
            'total': len(checks),
            'passed': passed,
            'failed': failed,
            'skipped': skipped,
            'warned': warned,
            'required_total': sum(1 for c in checks if c['required']),
            'required_failed': required_failed,
            'ok': ok,
            'overall': 'PASS' if ok else 'FAIL',
        },
        'checks': checks,
        'overall': 'PASS' if ok else 'FAIL',
        'ok': ok,
    }


def _print_human(report: dict) -> None:
    if report.get('dry_run'):
        print(f"DRY-RUN mode={report['mode']} base_url={report['base_url']} "
              f"timeout={report['timeout_s']}s token_set={report['token_set']}")
        for c in report['checks']:
            target = c.get('path', '')
            if c.get('poll'):
                target += f" -> {c['poll']}"
            print(f"[PLAN] {c['name']} ({'required' if c['required'] else 'optional'}): "
                  f"{c['method']} {target} — {c.get('description', '')}")
        return
    for c in report['checks']:
        print(f"[{c['status']}] {c['name']}: {c['detail']}")
    s = report['summary']
    print(f"Summary: {report['overall']} mode={report['mode']} passed={s['passed']} "
          f"failed={s['failed']} skipped={s['skipped']} required_failed={s['required_failed']} "
          f"duration={report['duration_s']}s")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description='CHATBI 部署后冒烟：健康、SQL/RAG/公开 ADS 问答、审核队列与指标')
    p.add_argument('--base-url', default=DEFAULT_BASE_URL, help='服务地址（默认 %(default)s）')
    p.add_argument('--token', default=None,
                   help='访问口令（默认读取环境变量 CHATBI_ACCESS_TOKEN）')
    p.add_argument('--mode', choices=('quick', 'full'), default=DEFAULT_MODE,
                   help='quick=基础冒烟；full=严格校验+审核项+Prometheus 指标（默认 %(default)s）')
    p.add_argument('--timeout', type=float, default=DEFAULT_TIMEOUT,
                   help='单条问题等待终态/单请求超时秒数（默认 %(default)s）')
    p.add_argument('--json', action='store_true', help='以 JSON 输出完整报告')
    p.add_argument('--dry-run', action='store_true', help='只列出检查项，不发 HTTP 请求')
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        base_url = normalize_base_url(args.base_url)
        if args.timeout <= 0:
            raise ValueError('timeout 必须 > 0')
        token = args.token if args.token is not None else os.environ.get('CHATBI_ACCESS_TOKEN', '')
    except (ValueError, OSError) as e:
        print(f'deploy_smoke: {e}', file=sys.stderr)
        return 2

    if args.dry_run:
        report = dry_run_report(args.mode, base_url, bool(token), float(args.timeout))
    else:
        try:
            report = run_smoke(base_url, token, args.mode, float(args.timeout))
        except Exception as e:  # noqa: BLE001 — 脚本级异常返回非零
            print(f'deploy_smoke: unexpected error: {type(e).__name__}: {e}', file=sys.stderr)
            return 1

    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        _print_human(report)
    return 0 if report.get('ok', True) else 1


if __name__ == '__main__':
    raise SystemExit(main())
