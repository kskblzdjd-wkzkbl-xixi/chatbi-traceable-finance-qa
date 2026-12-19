# -*- coding: utf-8 -*-
# CHATBI 服务层：FastAPI 网关 + 单 worker 任务队列 + SQLite 状态持久化
# 运行：python server.py → http://127.0.0.1:8000（配置见 settings.py / .env）
# 前置：MySQL 在跑、Ollama 在跑（bge-m3 + qwen3:8b）
#
# 多用户并发设计（本地 Ollama 单实例，算力有限）：
#   1) 提交 /api/chat 立即返回 job_id —— HTTP 不再长等 30s+，避免穿透/网关 ~100s 超时断连；
#   2) 后台单 worker 串行执行 LangGraph —— 请求排队而不是一起抢 Ollama，防队列雪崩；
#   3) 同会话同时只允许一个排队/执行中的任务（防连点刷屏）、全局队列有上限（满了 503）；
#   4) 前端轮询 /api/job/{id} 拿结果并显示排队位次。
# 工程化（P0）：
#   - 持久化：任务(job)/审计(audit) 落 SQLite（state_store.py），会话检查点 SqliteSaver（graph.py）
#   - 可观测：结构化 JSON 日志（含 request_id）、/api/health、/api/metrics
#   - 重启策略：上次中断的排队/执行中任务标记为 error（不自动重放，避免重复执行）
import json
import os
import queue
import sys
import threading
import time
import uuid
from pathlib import Path

sys.stdout.reconfigure(encoding='utf-8')

import pymysql
import urllib.request
from fastapi import FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import state_store
import security
import contract_agent
from settings import (DB, OLLAMA_URL, HOST, PORT, MAX_QUEUE, MAX_SESSIONS,
                      ACCESS_TOKEN, JOB_TTL_SECONDS, LOG_LEVEL)
from graph import build_graph   # ← 同目录导入项目主图（graph.py 顶部会加载 FAISS 索引）

VERSION = '2.0.0'
START_TIME = time.time()

# ↓ 模块级只 build 一次：图里的 checkpointer 是 SqliteSaver（持久化），thread_id 区分会话实现多轮记忆
app_graph = build_graph()

app = FastAPI(title='CHATBI 财务智能检索演示', version=VERSION)

_jobs = {}                # job_id -> {status, session_id, question, result, error, ...}（活跃任务的内存索引）
_jobs_lock = threading.Lock()
_job_q = queue.Queue()
_last_seen = {}           # session_id -> 最近活跃时间（MemorySaver 回退时的会话淘汰依据）
_counters = {'requests': 0, 'jobs_submitted': 0, 'jobs_done': 0, 'jobs_error': 0}
_latencies = []           # 最近 20 个完成任务的端到端耗时（秒），用于排队预计等待时间


def _avg_latency() -> float:
    with _jobs_lock:
        return round(sum(_latencies) / len(_latencies), 1) if _latencies else 20.0

_LEVELS = {'DEBUG': 10, 'INFO': 20, 'WARNING': 30, 'ERROR': 40}
_MIN_LEVEL = _LEVELS.get(LOG_LEVEL, 20)


def _log(level: str, msg: str, **fields):
    # 结构化日志：一行一条 JSON，便于采集/检索（request_id 由中间件注入）
    if _LEVELS.get(level, 20) < _MIN_LEVEL:
        return
    rec = {'ts': round(time.time(), 3), 'level': level, 'msg': msg, **fields}
    print(json.dumps(rec, ensure_ascii=False), flush=True)


@app.middleware('http')
async def request_context(request: Request, call_next):
    rid = request.headers.get('X-Request-Id') or uuid.uuid4().hex[:8]
    request.state.request_id = rid
    t0 = time.time()
    response = await call_next(request)
    dt_ms = round((time.time() - t0) * 1000, 1)
    response.headers['X-Request-Id'] = rid
    # 基础安全响应头：防 MIME 嗅探/点击劫持/来源泄露；API 响应不缓存（避免代理缓存任务/问答数据）
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('X-Frame-Options', 'DENY')
    response.headers.setdefault('Referrer-Policy', 'no-referrer')
    if request.url.path.startswith('/api/'):
        response.headers.setdefault('Cache-Control', 'no-store')
    _counters['requests'] += 1
    # 健康检查/静态资源刷日志太吵，只记 /api 业务请求
    if request.url.path.startswith('/api/') and request.url.path not in ('/api/health', '/api/metrics', '/api/stats'):
        _log('INFO', 'http', req=rid, method=request.method, path=request.url.path,
             status=response.status_code, ms=dt_ms)
    return response


@app.on_event('startup')
def _on_startup():
    state_store.init_db()
    interrupted = state_store.mark_interrupted()
    _log('INFO', 'startup', version=VERSION, state_db=state_store.STATE_DB,
         interrupted_jobs=interrupted, max_queue=MAX_QUEUE)


def _check_token(request: Request):
    # 访问口令：未配置 CHATBI_ACCESS_TOKEN 时什么都不做（默认开放，便于演示）
    if ACCESS_TOKEN and request.headers.get('X-Access-Token') != ACCESS_TOKEN \
            and request.query_params.get('token') != ACCESS_TOKEN:
        raise HTTPException(status_code=401, detail='需要访问口令（X-Access-Token 或 ?token=）')


def _cleanup_jobs():
    now = time.time()
    with _jobs_lock:
        dead = [k for k, v in _jobs.items()
                if v['status'] in ('done', 'error') and now - v.get('finished', now) > JOB_TTL_SECONDS]
        for k in dead:
            _jobs.pop(k, None)


def _queue_pos(job_id: str):
    # 该 job 在等待队列里的真实位次（前面还有几个）；不在队列里（正在执行/已取走）返回 None
    try:
        with _job_q.mutex:
            return max(0, list(_job_q.queue).index(job_id))
    except ValueError:
        return None


def _evict_sessions():
    # MemorySaver（回退模式）每个 session 永久留一份 state → 超过上限淘汰最久未用的
    cp = getattr(app_graph, 'checkpointer', None)
    storage = getattr(cp, 'storage', None) if cp is not None else None
    if not isinstance(storage, dict) or len(storage) <= MAX_SESSIONS:
        return
    with _jobs_lock:
        active = {j['session_id'] for j in _jobs.values() if j['status'] in ('queued', 'running')}
        victims = [k for k in storage.keys() if k not in active]
        victims.sort(key=lambda k: _last_seen.get(k, 0))
        victims = victims[:len(storage) - MAX_SESSIONS]
    for sid in victims:
        try:
            cp.delete_thread(sid)
        except Exception:
            try:
                storage.pop(sid, None)
            except Exception:
                pass
        _last_seen.pop(sid, None)


def _worker():
    # 唯一执行线程：串行调 LangGraph，保证本地 Ollama 不被并发请求打爆（多用户 = 排队不是崩）
    while True:
        job_id = _job_q.get()
        job = None
        sid = ''
        try:
            with _jobs_lock:
                job = _jobs.get(job_id)
                if job is None:
                    continue
                job['status'] = 'running'
                job['started'] = time.time()
                sid = job['session_id']
            state_store.save_job(job_id, sid, job['question'], 'running',
                                 created=job.get('created'), started=job['started'])
            t0 = time.time()
            if job.get('kind') == 'agent':
                # 合同审查 Agent：有界多步工具编排（定位合同 → 拉数据 → 规则体检 → 制度取证 → 报告）
                out = contract_agent.run_review(
                    job['question'], use_llm=(os.getenv('CHATBI_AGENT_LLM', '0') == '1'))
                result = {
                    'answer': security.sanitize_output(out.get('answer', '')),
                    'source': out.get('source', '合同审查Agent'),
                    'intent': out.get('intent', 'agent'),
                    'sql': '',
                    'report': out.get('report', {}),
                    'trace': out.get('trace', []),
                }
            else:
                out = app_graph.invoke(
                    {'question': job['question']},
                    {'configurable': {'thread_id': sid}},
                )
                intent = out.get('intent', '')
                result = {
                    'answer': security.sanitize_output(out.get('answer', '')),   # 输出安全过滤 + PII 脱敏
                    'source': out.get('source', ''),
                    'intent': intent,
                    'sql': (out.get('sql') or '') if intent == 'sql' else '',   # 只有 sql 路才回 SQL
                }
            finished = time.time()
            with _jobs_lock:
                job['result'] = result
                job['status'] = 'done'
                job['finished'] = finished
                _latencies.append(finished - t0)
                del _latencies[:-20]
            _counters['jobs_done'] += 1
            state_store.save_job(job_id, sid, job['question'], 'done',
                                 created=job.get('created'), started=job['started'],
                                 finished=finished, result=result)
            state_store.save_audit({
                'job_id': job_id, 'session_id': sid, 'question': security.redact_pii(job['question']),
                'intent': result['intent'], 'source': result['source'], 'sql': result['sql'],
                'answer_len': len(result['answer']), 'latency_ms': (finished - t0) * 1000,
                'request_id': job.get('request_id'),
            })
            _log('INFO', 'job_done', job=job_id, session=sid, intent=result['intent'],
                 source=result['source'], answer_len=len(result['answer']),
                 ms=round((finished - t0) * 1000, 1))
        except Exception as e:
            finished = time.time()
            _counters['jobs_error'] += 1
            if job is not None:
                with _jobs_lock:
                    job['error'] = f'服务异常：{e}'
                    job['status'] = 'error'
                    job['finished'] = finished
                state_store.save_job(job_id, sid, job['question'], 'error',
                                     created=job.get('created'), started=job.get('started'),
                                     finished=finished, error=job['error'])
            _log('ERROR', 'job_error', job=job_id, session=sid, err=str(e)[:200])
        finally:
            if sid:
                _last_seen[sid] = time.time()
            _job_q.task_done()
            _evict_sessions()


threading.Thread(target=_worker, daemon=True).start()


class ChatRequest(BaseModel):
    question: str
    session_id: str = 'demo'   # 前端生成；同 session 连续提问走同一记忆


def _enqueue(question: str, session_id: str, request: Request, kind: str = 'chat'):
    q = (question or '').strip()
    if not q:
        raise HTTPException(status_code=400, detail='问题不能为空')
    if len(q) > 2000:
        raise HTTPException(status_code=400, detail='问题过长（最多 2000 字），请精简后重试')
    _cleanup_jobs()
    with _jobs_lock:
        # 同会话只允许一个问题在排队/执行中（防连点刷屏）
        for j in _jobs.values():
            if j['session_id'] == session_id and j['status'] in ('queued', 'running'):
                raise HTTPException(status_code=429, headers={'Retry-After': '5'},
                                    detail='这个会话还有问题在排队，等它答完再问')
        waiting = _job_q.qsize()
        if waiting >= MAX_QUEUE:
            raise HTTPException(status_code=503, headers={'Retry-After': '5'},
                                detail=f'当前排队人数较多（{waiting} 个问题在等），请稍后再试')
        job_id = uuid.uuid4().hex[:12]
        created = time.time()
        _jobs[job_id] = {'status': 'queued', 'session_id': session_id,
                         'question': q, 'created': created, 'kind': kind,
                         'request_id': getattr(request.state, 'request_id', None)}
        _job_q.put(job_id)
    _counters['jobs_submitted'] += 1
    state_store.save_job(job_id, session_id, q, 'queued', created=created)
    pos = _queue_pos(job_id)
    _log('INFO', 'job_enqueued', job=job_id, session=session_id, kind=kind,
         queue_pos=pos if pos is not None else 0)
    return {'job_id': job_id, 'status': 'queued', 'queue_position': pos if pos is not None else 0}


@app.post('/api/chat')
def submit_chat(req: ChatRequest, request: Request):
    _check_token(request)
    return _enqueue(req.question, req.session_id, request, kind='chat')


@app.post('/api/agent/review')
def submit_agent_review(req: ChatRequest, request: Request):
    # 合同审查 Agent 入口：复用同一任务队列/限流/轮询，worker 里按 kind 分发
    _check_token(request)
    return _enqueue(req.question, req.session_id, request, kind='agent')


@app.get('/api/job/{job_id}')
def job_status(job_id: str, request: Request):
    _check_token(request)
    with _jobs_lock:
        job = _jobs.get(job_id)
        snap = dict(job) if job else None
    if snap is None:
        # 内存里没有（已过期/服务重启过）→ 查持久化记录：已完成的结果重启后依然可查
        row = state_store.get_job(job_id)
        if row is None:
            raise HTTPException(status_code=404, detail='job 不存在或已过期')
        if row['status'] == 'done':
            return {'status': 'done', 'result': row.get('result') or {}}
        if row['status'] == 'error':
            return {'status': 'error', 'error': row.get('error') or '未知错误'}
        # 持久化显示 queued/running 但内存里没有：只可能是上次进程遗留被中断
        return {'status': 'error', 'error': '服务重启中断，请重新提问'}
    resp = {'status': snap['status']}
    if snap['status'] == 'queued':
        pos = _queue_pos(job_id)
        pos = pos if pos is not None else 0
        resp['queue_position'] = pos
        resp['eta_s'] = round((pos + 1) * _avg_latency())
    elif snap['status'] == 'done':
        resp['result'] = snap.get('result', {})
    elif snap['status'] == 'error':
        resp['error'] = snap.get('error', '未知错误')
    return resp


class FeedbackRequest(BaseModel):
    job_id: str = ''
    session_id: str = 'demo'
    rating: int            # 1=赞 / -1=踩
    comment: str = ''


@app.post('/api/feedback')
def submit_feedback(req: FeedbackRequest, request: Request):
    # 用户反馈闭环：点赞/点踩 → 落 SQLite feedback 表 → /api/metrics 出好评率
    _check_token(request)
    if req.rating not in (1, -1):
        raise HTTPException(status_code=400, detail='rating 只能为 1(赞) 或 -1(踩)')
    row = state_store.get_job(req.job_id) if req.job_id else None
    res = (row or {}).get('result') or {}
    state_store.add_feedback(
        req.job_id, req.session_id, req.rating, (req.comment or '').strip(),
        question=(row or {}).get('question', ''), intent=res.get('intent', ''),
        source=res.get('source', ''))
    _log('INFO', 'feedback', job=req.job_id, session=req.session_id, rating=req.rating)
    return {'ok': True, **state_store.feedback_stats()}


@app.get('/api/stats')
def stats(request: Request):
    _check_token(request)
    with _jobs_lock:
        active = sum(1 for j in _jobs.values() if j['status'] in ('queued', 'running'))
        sessions = len({j['session_id'] for j in _jobs.values()})
    return {'queue_len': _job_q.qsize(), 'active_jobs': active,
            'jobs_total': len(_jobs), 'sessions': sessions, 'max_queue': MAX_QUEUE}


def _ping_mysql() -> bool:
    try:
        conn = pymysql.connect(connect_timeout=2, read_timeout=2, **DB)
        conn.close()
        return True
    except Exception:
        return False


def _ping_ollama() -> bool:
    try:
        with urllib.request.urlopen(OLLAMA_URL.rstrip('/') + '/api/tags', timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


@app.get('/api/health')
def health():
    # 健康检查：依赖探活（短超时），给监控/容器编排用
    mysql_ok = _ping_mysql()
    ollama_ok = _ping_ollama()
    return {'status': 'ok' if (mysql_ok and ollama_ok) else 'degraded',
            'version': VERSION, 'uptime_s': round(time.time() - START_TIME, 1),
            'checks': {'mysql': 'ok' if mysql_ok else 'down',
                       'ollama': 'ok' if ollama_ok else 'down'},
            'queue_len': _job_q.qsize()}


@app.get('/api/metrics')
def metrics(request: Request):
    _check_token(request)
    with _jobs_lock:
        active = sum(1 for j in _jobs.values() if j['status'] in ('queued', 'running'))
    return {**_counters, **state_store.feedback_stats(),
            'queue_len': _job_q.qsize(), 'active_jobs': active, 'max_queue': MAX_QUEUE,
            'avg_latency_s': _avg_latency(),
            'uptime_s': round(time.time() - START_TIME, 1),
            'audit_rows': state_store.count_audit()}


# ↓ 静态页面托管：index.html 与 /api 同源，无跨域问题
BASE = Path(__file__).resolve().parent
app.mount('/', StaticFiles(directory=BASE / 'static', html=True), name='static')

if __name__ == '__main__':
    import uvicorn
    _log('INFO', 'boot', host=HOST, port=PORT, model=os.getenv('LLM_MODEL', 'qwen3:8b'))
    uvicorn.run(app, host=HOST, port=PORT)
