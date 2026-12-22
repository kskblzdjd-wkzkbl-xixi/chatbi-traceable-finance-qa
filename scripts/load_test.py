#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CHATBI 并发压测脚本：提交 /api/chat 任务 + 轮询 /api/job/{id}，输出结构化统计。

特点：
- 仅用标准库（urllib + concurrent.futures），不新增依赖；
- 每个任务使用唯一 session_id，避免同会话并发触发 429；
- 提交被 429/503 拒绝视为受控拒绝（rejected），不盲目重试、不崩溃；
- 统计提交延迟、排队等待估算（submitted→首次观测 running/终态）、端到端 P50/P95/P99；
- 默认输出紧凑 JSON 到 stdout，可选写文件；默认即使存在 HTTP 拒绝/任务失败也退出 0，
  仅脚本自身异常返回非零；加 --fail-on-error 时有失败任务则返回 1。

用法示例：
  python scripts/load_test.py --dry-run
  python scripts/load_test.py --base-url http://127.0.0.1:8000 --concurrency 20 --total 20 \
      --output eval_reports/deploy_acceptance/run-1/load-20-ma0.json --label load-20-ma0
  python scripts/load_test.py --concurrency 50 --total 50 --timeout 600 --fail-on-error
  python scripts/load_test.py --questions my_questions.json --token "$CHATBI_ACCESS_TOKEN"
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
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

DEFAULT_BASE_URL = 'http://127.0.0.1:8000'
DEFAULT_CONCURRENCY = 20
DEFAULT_TIMEOUT = 300.0
DEFAULT_POLL_INTERVAL = 0.5
DEFAULT_LABEL = 'run'
SCHEMA = 'chatbi.load_test.v1'
ERROR_SAMPLE_LIMIT = 10

# 默认使用通用问法（SQL / RAG 制度 / 公开 ADS 各一条），避免写死依赖特定演示实体
DEFAULT_QUESTIONS = [
    {'question': '2026年二季度服务类收款合同税额合计多少？', 'category': 'sql'},
    {'question': '对甲签证为什么要三方确认？', 'category': 'rag'},
    {'question': '2024财年联邦合同金额最高的授予机构是谁？', 'category': 'public_ads'},
]


def _auth_headers(token: str, json_body: bool = False) -> dict:
    headers = {'Accept': 'application/json', 'User-Agent': 'chatbi-load-test/1.0'}
    if json_body:
        headers['Content-Type'] = 'application/json'
    if token:
        # 兼容 Bearer 约定与 CHATBI server 实际校验的 X-Access-Token
        headers['Authorization'] = f'Bearer {token}'
        headers['X-Access-Token'] = token
    return headers


def _http_json(method: str, url: str, payload=None, headers=None, timeout: float = 30.0):
    """发一次 HTTP 请求，返回 (status_code, body, error)。

    - status_code=0 表示网络/传输错误，error 为错误描述；
    - HTTP 非 2xx（含 429/503）不抛异常，返回真实状态码与解析后的 body；
    - body 优先解析为 JSON，否则返回原始文本。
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
    except Exception as e:  # noqa: BLE001 — 网络/超时错误统一结构化返回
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


def load_questions(raw) -> list[dict]:
    """解析问题列表：None=内置；JSON 文件路径 / JSON 列表字符串 / list。"""
    if raw is None:
        return [dict(q) for q in DEFAULT_QUESTIONS]
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            raise ValueError('questions 不能为空')
        if text.startswith('[') or text.startswith('{'):
            try:
                data = json.loads(text)
            except ValueError as e:
                raise ValueError(f'questions JSON 解析失败：{e}') from e
        else:
            path = Path(text)
            if not path.exists():
                raise ValueError(f'questions 文件不存在：{text}')
            try:
                data = json.loads(path.read_text(encoding='utf-8'))
            except ValueError as e:
                raise ValueError(f'questions 文件 JSON 解析失败：{e}') from e
    elif isinstance(raw, (list, tuple)):
        data = list(raw)
    elif isinstance(raw, dict):
        data = raw
    else:
        raise ValueError('questions 必须是 JSON 文件路径、JSON 列表字符串或列表')

    if isinstance(data, dict):
        data = data.get('questions')
    if not isinstance(data, list) or not data:
        raise ValueError('questions 必须是非空 JSON 列表')

    out: list[dict] = []
    for idx, item in enumerate(data):
        if isinstance(item, str):
            question = item.strip()
            category = ''
        elif isinstance(item, dict):
            question = str(item.get('question') or item.get('q') or '').strip()
            category = str(item.get('category') or item.get('label') or item.get('type') or '').strip()
        else:
            raise ValueError(f'questions[{idx}] 必须是字符串或对象')
        if not question:
            raise ValueError(f'questions[{idx}] 缺少 question')
        out.append({'question': question, 'category': category})
    return out


def percentile(values, pct: float):
    """线性插值分位数（pct 取 0~100）；空序列返回 None。"""
    pct = float(pct)
    if pct < 0 or pct > 100:
        raise ValueError('pct 必须在 0~100 之间')
    vals = sorted(float(v) for v in values)
    if not vals:
        return None
    if len(vals) == 1:
        return vals[0]
    rank = (len(vals) - 1) * (pct / 100.0)
    lo = int(rank)
    hi = min(lo + 1, len(vals) - 1)
    if lo == hi:
        return vals[lo]
    frac = rank - lo
    return vals[lo] + (vals[hi] - vals[lo]) * frac


def summarize_latencies(values) -> dict:
    vals = [float(v) for v in values if v is not None]
    if not vals:
        return {'count': 0, 'min': None, 'p50': None, 'p95': None, 'p99': None,
                'max': None, 'mean': None}
    return {
        'count': len(vals),
        'min': round(min(vals), 3),
        'p50': round(percentile(vals, 50), 3),
        'p95': round(percentile(vals, 95), 3),
        'p99': round(percentile(vals, 99), 3),
        'max': round(max(vals), 3),
        'mean': round(sum(vals) / len(vals), 3),
    }


def _run_one_job(index: int, qitem: dict, cfg: dict) -> dict:
    """提交一个任务并轮询至 done/error/timeout；失败如实记录，不抛异常。"""
    base = cfg['base_url']
    timeout = cfg['timeout']
    poll_interval = cfg['poll_interval']
    token = cfg.get('token') or ''
    run_id = cfg['run_id']
    question = qitem['question']
    category = qitem.get('category') or ''
    session_id = f'load-{run_id}-{index}-{uuid.uuid4().hex[:10]}'

    rec = {
        'index': index,
        'question': question,
        'category': category,
        'session_id': session_id,
        'submit_http_status': 0,
        'submit_ok': False,
        'submit_latency_s': None,
        'job_id': '',
        'queue_position': None,
        'status': '',
        'error': '',
        'queue_wait_s': None,
        'queue_wait_estimated': False,
        'saw_running': False,
        'e2e_s': None,
        'poll_count': 0,
        'poll_http_status': None,
        'intent': '',
        'source': '',
        'answer_len': None,
        'sql_present': None,
        'sources_count': None,
        'multi_agent_enabled': None,
    }

    http_timeout = max(1.0, min(30.0, timeout))
    t_submit_start = time.perf_counter()
    status, body, err = _http_json(
        'POST', base + '/api/chat',
        {'question': question, 'session_id': session_id},
        _auth_headers(token, json_body=True), http_timeout)
    t_after_submit = time.perf_counter()
    submit_latency = t_after_submit - t_submit_start
    rec['submit_http_status'] = status
    rec['submit_latency_s'] = round(submit_latency, 4)

    if status == 0 or status < 200 or status >= 300:
        rec['status'] = 'rejected' if status in (429, 503) else 'submit_error'
        rec['error'] = _error_detail(body, err)
        return rec

    if not isinstance(body, dict) or not body.get('job_id'):
        rec['status'] = 'submit_error'
        rec['error'] = 'submit 响应缺少 job_id: ' + _error_detail(body, err)
        return rec

    job_id = str(body['job_id'])
    rec['submit_ok'] = True
    rec['job_id'] = job_id
    rec['queue_position'] = body.get('queue_position')
    poll_headers = _auth_headers(token, json_body=False)
    deadline = t_after_submit + timeout
    last_status = 'queued'
    consecutive_poll_failures = 0

    while True:
        remaining = deadline - time.perf_counter()
        if remaining <= 0:
            rec['status'] = 'timeout'
            rec['error'] = f'job 未在 {timeout}s 内完成（最后状态={last_status}）'
            return rec

        rec['poll_count'] += 1
        p_status, p_body, p_err = _http_json(
            'GET', f'{base}/api/job/{job_id}', None, poll_headers,
            max(0.5, min(30.0, remaining)))
        rec['poll_http_status'] = p_status

        if p_status == 0 or p_status >= 500:
            consecutive_poll_failures += 1
            if consecutive_poll_failures >= 3:
                rec['status'] = 'poll_error'
                rec['error'] = f'轮询连续失败 {consecutive_poll_failures} 次：{_error_detail(p_body, p_err)}'
                return rec
            remain = deadline - time.perf_counter()
            if remain <= 0:
                continue
            time.sleep(min(max(poll_interval, 0.01), remain))
            continue
        if p_status != 200:
            rec['status'] = 'poll_error'
            rec['error'] = f'poll HTTP {p_status}: {_error_detail(p_body, p_err)}'
            return rec
        consecutive_poll_failures = 0

        jb = p_body if isinstance(p_body, dict) else {}
        jstatus = str(jb.get('status') or '').strip()
        if jstatus in ('queued', 'running'):
            last_status = jstatus
            if jstatus == 'running' and not rec['saw_running']:
                rec['saw_running'] = True
                rec['queue_wait_s'] = round(max(0.0, time.perf_counter() - t_after_submit), 4)
            remain = deadline - time.perf_counter()
            if remain <= 0:
                continue
            if poll_interval > 0:
                time.sleep(min(poll_interval, remain))
            else:
                time.sleep(0)
            continue

        if jstatus in ('done', 'error'):
            t_terminal = time.perf_counter()
            if not rec['saw_running'] and jstatus == 'done':
                # 轮询粒度未捕捉到 running，用终态观测时间作为排队+执行上界估算
                rec['queue_wait_s'] = round(max(0.0, t_terminal - t_after_submit), 4)
                rec['queue_wait_estimated'] = True
            rec['e2e_s'] = round(t_terminal - t_submit_start, 4)
            if jstatus == 'error':
                rec['status'] = 'error'
                rec['error'] = str(jb.get('error') or '未知错误')[:300]
                return rec
            result = jb.get('result')
            if not isinstance(result, dict):
                result = {}
            rec['status'] = 'done'
            rec['intent'] = str(result.get('intent') or '')
            rec['source'] = str(result.get('source') or '')
            answer = result.get('answer')
            rec['answer_len'] = len(answer) if isinstance(answer, str) else (
                len(str(answer)) if answer is not None else 0)
            rec['sql_present'] = bool(str(result.get('sql') or '').strip())
            sources = result.get('sources')
            rec['sources_count'] = len(sources) if isinstance(sources, list) else 0
            ma = result.get('multi_agent')
            rec['multi_agent_enabled'] = bool(ma.get('enabled')) if isinstance(ma, dict) else None
            return rec

        rec['status'] = 'poll_error'
        rec['error'] = f'未知 job 状态：{jstatus!r}'
        return rec


def aggregate_records(records, meta: dict) -> dict:
    """把逐任务记录聚合为紧凑 JSON 报告（纯函数，便于离线单测）。"""
    records = list(records)
    submit_ok = [r for r in records if r.get('submit_ok')]
    done = [r for r in records if r.get('status') == 'done']
    rejected = [r for r in records if r.get('status') == 'rejected']
    submit_errors = [r for r in records if r.get('status') == 'submit_error']
    job_errors = [r for r in records if r.get('status') == 'error']
    timeouts = [r for r in records if r.get('status') == 'timeout']
    poll_errors = [r for r in records if r.get('status') == 'poll_error']
    internal_errors = [r for r in records if r.get('status') == 'internal_error']

    submit_status_counts: dict[str, int] = {}
    for r in records:
        key = str(r.get('submit_http_status'))
        submit_status_counts[key] = submit_status_counts.get(key, 0) + 1

    rejected_by_status: dict[str, int] = {}
    for r in rejected:
        key = str(r.get('submit_http_status'))
        rejected_by_status[key] = rejected_by_status.get(key, 0) + 1

    job_status_counts: dict[str, int] = {}
    for r in submit_ok:
        key = str(r.get('status') or 'unknown')
        job_status_counts[key] = job_status_counts.get(key, 0) + 1

    submit_latencies = [r.get('submit_latency_s') for r in records
                        if r.get('submit_latency_s') is not None]
    queue_waits = [r.get('queue_wait_s') for r in submit_ok
                   if r.get('queue_wait_s') is not None]
    e2e_done = [r.get('e2e_s') for r in done if r.get('e2e_s') is not None]

    samples = []
    failed_statuses = ('rejected', 'submit_error', 'error', 'timeout', 'poll_error', 'internal_error')
    for r in records:
        if r.get('status') in failed_statuses:
            if len(samples) >= ERROR_SAMPLE_LIMIT:
                break
            is_submit = r.get('status') in ('rejected', 'submit_error', 'internal_error')
            samples.append({
                'index': r.get('index'),
                'kind': r.get('status'),
                'http_status': r.get('submit_http_status') if is_submit else r.get('poll_http_status'),
                'question': r.get('question'),
                'category': r.get('category'),
                'error': str(r.get('error') or '')[:300],
            })

    questions_meta = meta.get('questions') or []
    qkeys: list[str] = []
    for item in questions_meta:
        qtext = item.get('question') if isinstance(item, dict) else str(item)
        if qtext and qtext not in qkeys:
            qkeys.append(qtext)
    for r in records:
        if r.get('question') and r.get('question') not in qkeys:
            qkeys.append(r['question'])

    per_question = []
    for qtext in qkeys:
        rs = [r for r in records if r.get('question') == qtext]
        if not rs:
            continue
        category = next((r.get('category') for r in rs if r.get('category')), '')
        per_question.append({
            'question': qtext,
            'category': category,
            'attempted': len(rs),
            'accepted': sum(1 for r in rs if r.get('submit_ok')),
            'done': sum(1 for r in rs if r.get('status') == 'done'),
            'rejected': sum(1 for r in rs if r.get('status') == 'rejected'),
            'submit_error': sum(1 for r in rs if r.get('status') == 'submit_error'),
            'job_error': sum(1 for r in rs if r.get('status') == 'error'),
            'timeout': sum(1 for r in rs if r.get('status') == 'timeout'),
            'poll_error': sum(1 for r in rs if r.get('status') == 'poll_error'),
            'submit': summarize_latencies([r.get('submit_latency_s') for r in rs]),
            'e2e': summarize_latencies([r.get('e2e_s') for r in rs if r.get('status') == 'done']),
        })

    intent_counts: dict[str, int] = {}
    for r in done:
        key = r.get('intent') or '(empty)'
        intent_counts[key] = intent_counts.get(key, 0) + 1

    ma_present = sum(1 for r in done if r.get('multi_agent_enabled') is not None)
    ma_enabled = sum(1 for r in done if r.get('multi_agent_enabled') is True)

    total = len(records)
    return {
        'schema': SCHEMA,
        'label': meta.get('label'),
        'base_url': meta.get('base_url'),
        'started_at': meta.get('started_at'),
        'finished_at': meta.get('finished_at'),
        'duration_s': meta.get('duration_s'),
        'config': meta.get('config'),
        'questions': questions_meta,
        'counts': {
            'total': total,
            'submit_accepted': len(submit_ok),
            'submit_rejected': len(rejected),
            'submit_error': len(submit_errors),
            'done': len(done),
            'job_error': len(job_errors),
            'timeout': len(timeouts),
            'poll_error': len(poll_errors),
            'internal_error': len(internal_errors),
            'success': len(done),
            'failed': total - len(done),
        },
        'submit_http_status_counts': submit_status_counts,
        'rejected_by_status': rejected_by_status,
        'job_status_counts': job_status_counts,
        'success_rate': round(len(done) / total, 4) if total else None,
        'latency_s': {
            'submit': summarize_latencies(submit_latencies),
            'queue_wait': summarize_latencies(queue_waits),
            'e2e': summarize_latencies(e2e_done),
        },
        'intent_counts': intent_counts,
        'multi_agent': {'present': ma_present, 'enabled': ma_enabled},
        'per_question': per_question,
        'error_samples': samples,
        'notes': [
            'queue_wait 为提交成功到首次观测到 running（或直接观测到 done）的估算，精度受 poll-interval 影响',
            'e2e 仅统计 status=done 的任务，从提交请求开始到轮询观测到终态',
            '429/503 记为 rejected（受控拒绝），不自动重试；未加 --fail-on-error 时不影响退出码',
        ],
    }


def run_load_test(config: dict) -> dict:
    base_url = normalize_base_url(config.get('base_url') or DEFAULT_BASE_URL)
    concurrency = int(config.get('concurrency') or DEFAULT_CONCURRENCY)
    total_arg = config.get('total')
    total = concurrency if total_arg is None else int(total_arg)
    timeout = float(DEFAULT_TIMEOUT if config.get('timeout') is None else config.get('timeout'))
    poll_arg = config.get('poll_interval')
    poll_interval = float(DEFAULT_POLL_INTERVAL if poll_arg is None else poll_arg)
    if concurrency < 1:
        raise ValueError('concurrency 必须 >= 1')
    if total < 1:
        raise ValueError('total 必须 >= 1')
    if timeout <= 0:
        raise ValueError('timeout 必须 > 0')
    if poll_interval < 0:
        raise ValueError('poll-interval 必须 >= 0')
    questions = load_questions(config.get('questions'))
    token = config.get('token') or ''
    label = str(config.get('label') or DEFAULT_LABEL)

    run_id = uuid.uuid4().hex[:8]
    started_at = datetime.now().isoformat(timespec='seconds')
    t0 = time.perf_counter()
    cfg = {'base_url': base_url, 'timeout': timeout,
           'poll_interval': poll_interval, 'token': token, 'run_id': run_id}

    records: list = [None] * total
    with ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix='chatbi-load') as pool:
        future_map = {}
        for i in range(total):
            qitem = questions[i % len(questions)]
            future_map[pool.submit(_run_one_job, i, qitem, cfg)] = i
        for fut in as_completed(future_map):
            i = future_map[fut]
            try:
                records[i] = fut.result()
            except Exception as e:  # noqa: BLE001 — 单任务异常记入报告，不拖垮整轮
                qitem = questions[i % len(questions)]
                records[i] = {
                    'index': i, 'question': qitem['question'],
                    'category': qitem.get('category') or '', 'session_id': '',
                    'submit_http_status': 0, 'submit_ok': False,
                    'submit_latency_s': None, 'job_id': '', 'queue_position': None,
                    'status': 'internal_error', 'error': f'{type(e).__name__}: {str(e)[:300]}',
                    'queue_wait_s': None, 'queue_wait_estimated': False,
                    'saw_running': False, 'e2e_s': None, 'poll_count': 0,
                    'poll_http_status': None, 'intent': '', 'source': '',
                    'answer_len': None, 'sql_present': None, 'sources_count': None,
                    'multi_agent_enabled': None,
                }

    duration_s = round(time.perf_counter() - t0, 3)
    finished_at = datetime.now().isoformat(timespec='seconds')
    meta = {
        'label': label,
        'base_url': base_url,
        'started_at': started_at,
        'finished_at': finished_at,
        'duration_s': duration_s,
        'config': {
            'concurrency': concurrency,
            'total': total,
            'timeout_s': timeout,
            'poll_interval_s': poll_interval,
        },
        'questions': questions,
    }
    return aggregate_records(records, meta)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description='CHATBI 并发压测：提交 /api/chat 并轮询 /api/job/{id}，输出统计 JSON')
    p.add_argument('--base-url', default=DEFAULT_BASE_URL, help='服务地址（默认 %(default)s）')
    p.add_argument('--concurrency', type=int, default=DEFAULT_CONCURRENCY,
                   help='并发 worker 数（默认 %(default)s）')
    p.add_argument('--total', type=int, default=None,
                   help='任务总数（默认与 --concurrency 相同）')
    p.add_argument('--timeout', type=float, default=DEFAULT_TIMEOUT,
                   help='单任务提交后等待终态的超时秒数（默认 %(default)s）')
    p.add_argument('--token', default=None,
                   help='访问口令（默认读取环境变量 CHATBI_ACCESS_TOKEN）')
    p.add_argument('--questions', default=None,
                   help='问题列表：JSON 文件路径或 JSON 列表字符串（默认内置 3 条通用问题）')
    p.add_argument('--output', default=None, help='结果 JSON 写入路径（可选）')
    p.add_argument('--poll-interval', type=float, default=DEFAULT_POLL_INTERVAL,
                   help='轮询 /api/job 的间隔秒数（默认 %(default)s）')
    p.add_argument('--label', default=DEFAULT_LABEL, help='本次压测标签（默认 %(default)s）')
    p.add_argument('--dry-run', action='store_true',
                   help='只打印配置与计划，不发任何 HTTP 请求')
    p.add_argument('--fail-on-error', action='store_true',
                   help='存在拒绝/失败/超时任务时返回非零退出码')
    return p


def _config_from_args(args) -> dict:
    questions = load_questions(args.questions)
    concurrency = int(args.concurrency)
    total = concurrency if args.total is None else int(args.total)
    timeout = float(args.timeout)
    poll_interval = float(args.poll_interval)
    if concurrency < 1:
        raise ValueError('concurrency 必须 >= 1')
    if total < 1:
        raise ValueError('total 必须 >= 1')
    if timeout <= 0:
        raise ValueError('timeout 必须 > 0')
    if poll_interval < 0:
        raise ValueError('poll-interval 必须 >= 0')
    token = args.token if args.token is not None else os.environ.get('CHATBI_ACCESS_TOKEN', '')
    return {
        'base_url': normalize_base_url(args.base_url),
        'concurrency': concurrency,
        'total': total,
        'timeout': timeout,
        'poll_interval': poll_interval,
        'token': token,
        'label': str(args.label or DEFAULT_LABEL),
        'questions': questions,
        'output': args.output,
        'fail_on_error': bool(args.fail_on_error),
    }


def dry_run_report(config: dict) -> dict:
    questions = config['questions']
    distribution = []
    for i in range(config['total']):
        q = questions[i % len(questions)]
        key = (q['question'], q.get('category') or '')
        hit = next((d for d in distribution if (d['question'], d['category']) == key), None)
        if hit is None:
            distribution.append({'question': q['question'],
                                 'category': q.get('category') or '', 'jobs': 1})
        else:
            hit['jobs'] += 1
    return {
        'schema': SCHEMA,
        'dry_run': True,
        'label': config['label'],
        'base_url': config['base_url'],
        'concurrency': config['concurrency'],
        'total': config['total'],
        'timeout_s': config['timeout'],
        'poll_interval_s': config['poll_interval'],
        'token_set': bool(config.get('token')),
        'fail_on_error': bool(config.get('fail_on_error')),
        'output': config.get('output') or None,
        'questions': questions,
        'question_distribution': distribution,
        'endpoints': {'submit': 'POST /api/chat', 'poll': 'GET /api/job/{job_id}'},
        'notes': ['dry-run 仅打印配置与计划，不发送 HTTP 请求'],
    }


def _write_output(report: dict, path) -> None:
    if not path:
        return
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        config = _config_from_args(args)
    except (ValueError, OSError) as e:
        print(f'load_test: {e}', file=sys.stderr)
        return 2

    if args.dry_run:
        report = dry_run_report(config)
        print(json.dumps(report, ensure_ascii=False))
        _write_output(report, args.output)
        return 0

    try:
        report = run_load_test(config)
    except Exception as e:  # noqa: BLE001 — 脚本级异常返回非零
        print(f'load_test: unexpected error: {type(e).__name__}: {e}', file=sys.stderr)
        return 1

    print(json.dumps(report, ensure_ascii=False))
    _write_output(report, args.output)
    if args.fail_on_error and report['counts']['failed'] > 0:
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
