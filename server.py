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
import asyncio
import inspect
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
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import alerting
import auth
import metrics as metric_catalog
import state_store
import security
import contract_agent
import settings
from settings import (DB, OLLAMA_URL, HOST, PORT, MAX_QUEUE, MAX_SESSIONS,
                      ACCESS_TOKEN, JOB_TTL_SECONDS, LOG_LEVEL,
                      RBAC_ENABLED, OLLAMA_POOL_SIZE,
                      ENABLE_SCHEDULER, SCHEDULE_INTERVAL_SECONDS,
                      LLM_PROVIDER, OPENAI_BASE_URL, OPENAI_API_KEY,
                      VLLM_BASE_URL, VLLM_API_KEY,
                      EMBED_PROVIDER, EMBED_BASE_URL, EMBED_API_KEY)
from graph import build_graph, run_sql as graph_run_sql   # 同目录导入项目主图（LLM/向量库按需懒加载）

VERSION = '3.5'
START_TIME = time.time()

# ↓ 模块级只 build 一次：图里的 checkpointer 是 SqliteSaver（持久化），thread_id 区分会话实现多轮记忆
app_graph = build_graph()

app = FastAPI(title='CHATBI 可追溯的财务问答系统', version=VERSION)

_jobs = {}                # job_id -> {status, session_id, question, result, error, ...}（活跃任务的内存索引）
_jobs_lock = threading.Lock()
_job_q = queue.Queue()
_last_seen = {}           # session_id -> 最近活跃时间（MemorySaver 回退时的会话淘汰依据）
# ↓ 进程级指标计数器：/api/metrics（JSON）与 /metrics（Prometheus 文本）共用同一份数据
_counters = {'requests': 0, 'jobs_submitted': 0, 'jobs_done': 0, 'jobs_error': 0,
             'llm_calls': 0, 'sql_rejected': 0}
_latencies = []           # 最近 20 个完成任务的端到端耗时（秒），用于排队预计等待时间
_durations = {'sum': 0.0, 'count': 0}   # 累计耗时（秒）/ 次数：Prometheus summary 的 _sum 与 _count
_max_request_s = 0.0                    # 历史最慢单请求耗时（秒）：慢请求告警的依据
_scheduler = None                        # 定时调度器（ENABLE_SCHEDULER=1 时启动）
_mysql_workers = []                      # MySQL 后端后台消费线程
_mysql_workers_lock = threading.Lock()
_mysql_workers_stop = threading.Event()


def _state_backend_name() -> str:
    """当前状态/队列后端：mysql 或 sqlite（state_store / settings 任一为 mysql 即启用）"""
    for mod in (state_store, settings):
        if str(getattr(mod, 'STATE_BACKEND', '') or '').strip().lower() == 'mysql':
            return 'mysql'
    return 'sqlite'


def _use_mysql_backend() -> bool:
    return _state_backend_name() == 'mysql'


def _queue_depth() -> int:
    """排队深度：MySQL 从 DB 统计 queued；SQLite 沿用内存队列 qsize"""
    if _use_mysql_backend():
        try:
            return int(state_store.queue_size())
        except Exception as e:
            _log('ERROR', 'queue_size_failed', err=str(e)[:200])
            return 0
    return _job_q.qsize()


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


# ---- Ollama 并发限流池：asyncio.Semaphore 控并发，配额不足时排队（不占线程、不抢算力）----
_pool_loop: asyncio.AbstractEventLoop | None = None
_pool_sem: asyncio.Semaphore | None = None
_pool_lock = threading.Lock()


def _ensure_pool():
    """懒启动调用池：独立事件循环线程 + OLLAMA_POOL_SIZE 个并发许可"""
    global _pool_loop, _pool_sem
    with _pool_lock:
        if _pool_loop is not None:
            return
        _pool_sem = asyncio.Semaphore(max(1, OLLAMA_POOL_SIZE))
        _pool_loop = asyncio.new_event_loop()
        threading.Thread(target=_pool_loop.run_forever, name='ollama-pool', daemon=True).start()


async def _bounded_call(fn, *args, **kwargs):
    # 许可不足时在 async with 处排队等待；拿到许可后交给线程池执行（不阻塞事件循环）
    async with _pool_sem:
        return await asyncio.to_thread(fn, *args, **kwargs)


def _run_pooled(fn, *args, **kwargs):
    """把一次 LLM/图调用投进限流池执行并同步等结果（worker 线程视角仍是串行）"""
    _ensure_pool()
    return asyncio.run_coroutine_threadsafe(_bounded_call(fn, *args, **kwargs), _pool_loop).result()


def _record_duration(seconds: float):
    """记录单请求耗时：prometheus summary（_sum/_count）+ 慢请求告警用的最大值"""
    global _max_request_s
    _durations['sum'] += seconds
    _durations['count'] += 1
    if seconds > _max_request_s:
        _max_request_s = seconds


def _alert_state() -> dict:
    """告警规则入参快照（alerting.check_alerts 的输入）"""
    return {'queue_depth': _queue_depth(), 'max_request_seconds': _max_request_s,
            'jobs_total': _counters['jobs_submitted'], 'jobs_failed': _counters['jobs_error']}


def _with_row_scope(out: dict, job: dict) -> dict:
    """RBAC 行级隔离：按请求 role/dept 收窄 SQL 后再出结果（RBAC_ENABLED=false 时原样返回）

    为不改动 graph.py 主图与路由，这里复用 graph.run_sql 这个节点函数执行收窄后的 SQL；
    角色无权访问的表/未知角色由 security.apply_row_scope 抛 PermissionError → worker 记为任务失败。
    """
    role = str(job.get('role') or '').strip().lower()
    if not RBAC_ENABLED or not role or out.get('intent') != 'sql':
        return out
    sql = out.get('sql') or ''
    if not sql:
        return out
    scoped = security.apply_row_scope(sql, role, job.get('dept') or None)
    if scoped == sql:
        return out
    rerun = graph_run_sql({'sql': scoped, 'question': job.get('question', '')})
    fixed = dict(out)
    fixed['sql'] = scoped
    for k in ('answer', 'source', 'sql_rows', 'sql_columns', 'sql_row_count'):
        if rerun.get(k) is not None:
            fixed[k] = rerun[k]
    _log('INFO', 'rbac_scope_applied', job=job.get('job_id'), role=role,
         dept=job.get('dept') or '', scoped=int(scoped != sql))
    return fixed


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
    mysql = _use_mysql_backend()
    workers = 0
    reclaimed = 0
    interrupted = 0
    if mysql:
        # MySQL 多 worker 共享队列：补列 + 只回收过期租约，绝不清掉其他实例正在跑的任务
        try:
            state_store.ensure_job_columns()
        except Exception as e:
            _log('ERROR', 'job_columns_migrate_failed', err=str(e)[:200])
        reclaimed = state_store.reclaim_expired_jobs()
        workers = _start_mysql_workers()
    else:
        interrupted = state_store.mark_interrupted()
    started = _start_scheduler()
    _log('INFO', 'startup', version=VERSION, state_backend=_state_backend_name(),
         state_db=state_store.STATE_DB, interrupted_jobs=interrupted,
         reclaimed_jobs=reclaimed, workers=workers, max_queue=MAX_QUEUE,
         rbac=RBAC_ENABLED, ollama_pool=OLLAMA_POOL_SIZE, scheduler=bool(started))


def _start_mysql_workers() -> int:
    """启动 settings.WORKER_CONCURRENCY 个 MySQL 队列消费线程（幂等；daemon）"""
    global _mysql_workers_stop
    with _mysql_workers_lock:
        if _mysql_workers:
            return len(_mysql_workers)
        _mysql_workers_stop = threading.Event()
        stop_event = _mysql_workers_stop
        n = max(1, int(getattr(settings, 'WORKER_CONCURRENCY', 1) or 1))
        for i in range(n):
            worker_id = f'{os.getpid()}-{uuid.uuid4().hex[:8]}-w{i}'
            t = threading.Thread(target=_mysql_worker_loop, args=(worker_id, stop_event),
                                 name=f'chatbi-mysql-worker-{i}', daemon=True)
            _mysql_workers.append(t)
            t.start()
        return len(_mysql_workers)


def _stop_mysql_workers(timeout: float = 2.0):
    """请求 MySQL 消费线程退出并等待（测试/优雅停机用）"""
    with _mysql_workers_lock:
        _mysql_workers_stop.set()
        workers = list(_mysql_workers)
        _mysql_workers.clear()
    for t in workers:
        t.join(timeout=timeout)


def _start_scheduler():
    """定时调度（默认关闭）：ENABLE_SCHEDULER=1 时按 SCHEDULE_INTERVAL_SECONDS 跑 Spark 离线分析

    失败不崩：scheduler.IntervalScheduler 内部吞异常并累加 failures，仅记日志。
    """
    global _scheduler
    if not ENABLE_SCHEDULER or _scheduler is not None:
        return _scheduler
    import scheduler as scheduler_mod
    import spark_analytics
    _scheduler = scheduler_mod.start(spark_analytics.run, SCHEDULE_INTERVAL_SECONDS,
                                     name='spark_offline', logger=_log)
    return _scheduler


def _check_token(request: Request):
    """身份/口令校验，并把解析结果挂到 request.state.identity

    - CHATBI_AUTH_ENABLED=1：只信任 auth.resolve_identity（角色令牌/反代头/签名令牌），失败 401；
    - 认证关闭：保留旧 CHATBI_ACCESS_TOKEN 口令行为（X-Access-Token 或 ?token=）。
    """
    auth_on = auth.auth_enabled()
    if auth_on:
        ident = auth.resolve_identity(request.headers)
        if not ident.get('ok'):
            raise HTTPException(status_code=401, detail=ident.get('error') or '身份认证失败')
    else:
        # 访问口令：未配置 CHATBI_ACCESS_TOKEN 时什么都不做（默认开放，便于演示）
        if ACCESS_TOKEN and request.headers.get('X-Access-Token') != ACCESS_TOKEN \
                and request.query_params.get('token') != ACCESS_TOKEN:
            raise HTTPException(status_code=401, detail='需要访问口令（X-Access-Token 或 ?token=）')
        ident = {'ok': True, 'user': 'anonymous', 'role': '', 'dept': '', 'tenant': 'default',
                 'method': 'dev', 'error': ''}
    request.state.identity = ident
    request.state.auth_enabled = auth_on
    return ident


def _identity_role_dept(request: Request, body_role: str, body_dept: str):
    """认证开启时角色/部门只取自身份（忽略请求体）；关闭时沿用请求体（向后兼容）"""
    if getattr(request.state, 'auth_enabled', False):
        ident = getattr(request.state, 'identity', None) or {}
        return ident.get('role', ''), ident.get('dept', '')
    return body_role, body_dept


def _identity_owner(request: Request) -> tuple[str, str]:
    """当前请求的 (tenant_id, user_id)；认证关闭时为 default/anonymous。"""
    if getattr(request.state, 'auth_enabled', False):
        ident = getattr(request.state, 'identity', None) or {}
        return (ident.get('tenant') or 'default'), (ident.get('user') or 'anonymous')
    return 'default', 'anonymous'


def _get_owner(resource_type: str, resource_id) -> dict:
    fn = getattr(state_store, 'get_resource_owner', None)
    if not callable(fn):
        return {'tenant_id': 'default', 'user_id': 'anonymous'}
    try:
        return fn(resource_type, resource_id)
    except Exception:
        return {'tenant_id': 'default', 'user_id': 'anonymous'}


def _set_owner(resource_type: str, resource_id, tenant: str, user: str) -> None:
    fn = getattr(state_store, 'set_resource_owner', None)
    if callable(fn):
        try:
            fn(resource_type, resource_id, tenant, user)
        except Exception as e:
            _log('WARNING', 'resource_owner_persist_failed', resource_type=resource_type,
                 resource_id=str(resource_id), err=str(e)[:120])


def _owner_allowed(request: Request, resource_type: str, resource_id) -> bool:
    """多租户/IDOR 校验：认证开启时仅资源归属人或 admin 可访问；admin 跨租户访问记日志。"""
    if not getattr(request.state, 'auth_enabled', False):
        return True
    ident = getattr(request.state, 'identity', None) or {}
    tenant, user = _identity_owner(request)
    owner = _get_owner(resource_type, resource_id)
    if ident.get('role') == 'admin':
        if (owner.get('tenant_id'), owner.get('user_id')) != (tenant, user):
            _log('INFO', 'cross_tenant_access', resource_type=resource_type,
                 resource_id=str(resource_id), tenant=tenant, user=user,
                 owner_tenant=owner.get('tenant_id'), owner_user=owner.get('user_id'))
        return True
    return owner.get('tenant_id') == tenant and owner.get('user_id') == user


def _review_owner_allowed(request: Request, review_id) -> bool:
    """人工确认项归属：admin 可跨租户（记日志）；finance 可处理本租户；其他角色仅本人资源。"""
    if not getattr(request.state, 'auth_enabled', False):
        return True
    ident = getattr(request.state, 'identity', None) or {}
    tenant, user = _identity_owner(request)
    owner = _get_owner('review', review_id)
    if ident.get('role') == 'admin':
        if (owner.get('tenant_id'), owner.get('user_id')) != (tenant, user):
            _log('INFO', 'cross_tenant_access', resource_type='review',
                 resource_id=str(review_id), tenant=tenant, user=user,
                 owner_tenant=owner.get('tenant_id'), owner_user=owner.get('user_id'))
        return True
    if ident.get('role') == 'finance':
        return owner.get('tenant_id') == tenant
    return owner.get('tenant_id') == tenant and owner.get('user_id') == user


def _require_rbac_identity(role: str, dept: str):
    """RBAC 开启时的身份强校验（fail-closed）：空/未知角色拒绝；按部门收窄的角色必须带部门"""
    if not RBAC_ENABLED:
        return
    r = (role or '').strip().lower()
    if not r or r not in security.ROLE_DEFS:
        raise HTTPException(status_code=403, detail='RBAC 开启时必须提供有效角色（role）')
    if security.ROLE_DEFS[r].get('dept_scope') == 'dept' and not (dept or '').strip():
        raise HTTPException(status_code=403, detail=f'角色 {r} 必须提供部门（dept）')


_last_purge_ts = 0.0


def _cleanup_jobs():
    global _last_purge_ts
    now = time.time()
    with _jobs_lock:
        dead = [k for k, v in _jobs.items()
                if v['status'] in ('done', 'error') and now - v.get('finished', now) > JOB_TTL_SECONDS]
        for k in dead:
            _jobs.pop(k, None)
    # 持久化记录也按同一 TTL 清理（此前只清内存，MySQL/SQLite 结果永不过期）；最多每 60s 清一次
    if now - _last_purge_ts > 60:
        _last_purge_ts = now
        purge = getattr(state_store, 'purge_expired_jobs', None)
        if callable(purge):
            try:
                purge(JOB_TTL_SECONDS)
            except Exception:
                pass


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


def _multi_agent_review(question: str, result: dict) -> dict:
    """多 Agent 监督复核（查数 / 审批 / 合同 Agent 均走同一入口）：

    - Planner/Reviewer：默认 openai/deepseek-flash（DeepSeek Flash 1214）；
    - Executors：默认 ollama/qwen3:8b + ollama/qwen3:4b；
    - 规划 → 执行交叉复核 → 确定性检查 → Supervisor 终审 → 分歧/失败进人工确认；不改主回答。
    """
    if not settings.MULTI_AGENT_ENABLED:
        return {'enabled': False}
    try:
        import multi_agent

        planner_spec = multi_agent.planner_spec()
        exec_specs = multi_agent.executor_specs()
        sup_spec = multi_agent.supervisor_spec()
        # P0-2 数据出网硬门禁：多 Agent 开启时，外部模型端点必须是本机或内网地址；
        # 公网 DeepSeek / 公网 vLLM 一律拒绝执行（fail-closed），防止 db_rows / SQL 出网。
        all_specs = ([planner_spec] if settings.MULTI_AGENT_PLANNER_LLM else []) + list(exec_specs) + [sup_spec]
        blocked = [(p, m) for p, m in all_specs if not settings.multi_agent_egress_allowed(p, m)]
        if blocked:
            _log('ERROR', 'multi_agent_egress_blocked',
                 endpoints=[f'{p}/{m}' for p, m in blocked])
            return {
                'enabled': True, 'verdict': 'refused', 'requires_human': True,
                'human_confirmation': 'pending',
                'reason': '多 Agent 数据出网被拒：外部模型端点必须为本机或内网地址；请改用本地 Ollama / 内网 vLLM',
                'blocked_endpoints': [f'{p}/{m}' for p, m in blocked],
            }
        planner_llm = (
            multi_agent.build_llm(*planner_spec)
            if settings.MULTI_AGENT_PLANNER_LLM else None
        )
        executor_llms = [
            (f'{p}/{m}', multi_agent.build_llm(p, m))
            for p, m in exec_specs
        ]
        supervisor_llm = (
            f'{sup_spec[0]}/{sup_spec[1]}', multi_agent.build_llm(*sup_spec)
        )
        model_info = {
            'planner': f'{planner_spec[0]}/{planner_spec[1]}' if planner_llm else '',
            'executors': [f'{p}/{m}' for p, m in exec_specs],
            'supervisor': f'{sup_spec[0]}/{sup_spec[1]}',
        }
        return multi_agent.evaluate_result(
            question, result, planner_llm=planner_llm,
            reviewer_llms=executor_llms, supervisor_llm=supervisor_llm,
            model_info=model_info,
        )
    except Exception as e:
        return {
            'enabled': True, 'verdict': 'degraded', 'requires_human': True,
            'human_confirmation': 'pending', 'reason': f'多 Agent 复核失败: {str(e)[:200]}',
        }


def _persist_job(job: dict, status: str, started=None, finished=None, result=None, error=None):
    """任务落 state_store（含 role/dept/kind/request_id/log_id 元数据）

    MySQL worker 领取任务时带 worker_id + lease_token，落库走 Fencing 条件更新；
    若租约已被回收/被新 worker 接管，旧 worker 的迟到写入会被拒绝（返回 False）并记审计日志。
    """
    written = state_store.save_job(
        job['job_id'], job.get('session_id') or '', job.get('question') or '', status,
        created=job.get('created'),
        started=started if started is not None else job.get('started'),
        finished=finished, result=result, error=error,
        role=job.get('role') or None, dept=job.get('dept') or None,
        kind=job.get('kind') or None, request_id=job.get('request_id') or None,
        log_id=job.get('log_id'),
        worker_id=job.get('worker_id'), lease_token=job.get('lease_token'))
    if written is False:
        _log('WARNING', 'job_fenced_stale_write', job=job['job_id'], status=status,
             worker=job.get('worker_id') or '')
    return written


def _execute_job(job: dict):
    """执行单个任务（SQLite 内存队列 worker 与 MySQL DB 队列 worker 共用同一路径）"""
    job_id = job['job_id']
    sid = job.get('session_id') or ''
    if not job.get('started'):
        job['started'] = time.time()
    job['status'] = 'running'
    with _jobs_lock:
        mem = _jobs.get(job_id)
        if mem is not None and mem is not job:
            mem['status'] = 'running'
            mem['started'] = job['started']
    t0 = time.time()
    try:
        _persist_job(job, 'running', started=job.get('started'))
        if job.get('kind') == 'agent':
            # 合同审查 Agent：有界多步工具编排（定位合同 → 拉数据 → 规则体检 → 制度取证 → 报告）
            out = _run_pooled(contract_agent.run_review,
                              job['question'], use_llm=(os.getenv('CHATBI_AGENT_LLM', '0') == '1'),
                              role=job.get('role') or '', dept=job.get('dept') or '')
            result = {
                'answer': security.sanitize_output(out.get('answer', '')),
                'source': out.get('source', '合同审查Agent'),
                'intent': out.get('intent', 'agent'),
                'sql': '',
                'report': out.get('report', {}),
                'trace': out.get('trace', []),
                'provenance': {
                    'metric': '', 'definition': '', 'formula': '',
                    'source_table': 'contract_main_tb / contract_change_tb / contract_acceptance_tb / contract_pay_stage_tb',
                    'data_as_of': metric_catalog.DATA_AS_OF,
                    'data_batch': metric_catalog.DATA_BATCH,
                },
            }
        else:
            # RBAC 角色/部门随状态传入：validate/run_sql 在执行前就收窄 SQL，检查点只落隔离后的结果
            out = _run_pooled(app_graph.invoke,
                              {'question': job['question'],
                               'role': job.get('role') or '', 'dept': job.get('dept') or ''},
                              {'configurable': {'thread_id': sid}})
            out = _with_row_scope(out, job)      # 兜底：图内已收窄时为幂等 no-op（关闭 RBAC 原样返回）
            intent = out.get('intent', '')
            # 指标近似统计（不侵入 graph.py）：走 LLM 的三条路各计 1 次调用；SQL 校验未通过计一次拒绝
            if intent in ('sql', 'rag', 'chat'):
                _counters['llm_calls'] += 1
            if intent == 'sql' and out.get('validation') not in ('ok', None):
                _counters['sql_rejected'] += 1
            result = {
                'answer': security.sanitize_output(out.get('answer', '')),   # 输出安全过滤 + PII 脱敏
                'source': out.get('source', ''),
                'intent': intent,
                'sql': (out.get('sql') or '') if intent == 'sql' else '',   # 只有 sql 路才回 SQL
                'provenance': metric_catalog.trace_for(job['question'],
                                                (out.get('sql') or '') if intent == 'sql' else ''),
                'sources': (out.get('sources') or []) if intent == 'rag' else [],
                # SQL 执行结果行预览（JSON-safe，最多 20 行）→ 作为多 Agent 复核的数字真值证据
                'db_rows': (out.get('sql_rows') or []) if intent == 'sql' else [],
                'db_columns': (out.get('sql_columns') or []) if intent == 'sql' else [],
                'db_row_count': int(out.get('sql_row_count') or 0) if intent == 'sql' else 0,
                'history': out.get('history') or [],   # 多轮历史：供多 Agent 复核理解“它/这两份”等指代
                'retry_count': int(out.get('retry_count') or 0),
                'fallback': out.get('fallback') or '',
                'validation': out.get('validation') or '',
            }
        if settings.MULTI_AGENT_ENABLED:
            ma = _multi_agent_review(job['question'], result)
            if ma.get('requires_human'):
                try:
                    ma['review_id'] = state_store.add_review_item(
                        job_id, sid, job['question'], result, ma)
                    _owner = _get_owner('job', job_id)
                    _set_owner('review', ma['review_id'], _owner.get('tenant_id'), _owner.get('user_id'))
                except Exception as e:
                    _log('ERROR', 'review_enqueue_failed', job=job_id, err=str(e)[:200])
            result['multi_agent'] = ma
        finished = time.time()
        _record_duration(finished - t0)
        job['result'] = result
        job['status'] = 'done'
        job['finished'] = finished
        with _jobs_lock:
            mem = _jobs.get(job_id)
            if mem is not None:
                mem['result'] = result
                mem['status'] = 'done'
                mem['finished'] = finished
            _latencies.append(finished - t0)
            del _latencies[:-20]
        _counters['jobs_done'] += 1
        _persist_job(job, 'done', started=job.get('started'), finished=finished, result=result)
        state_store.finish_query(job.get('log_id'), result['intent'], result['source'],
                                 'done', int((finished - t0) * 1000))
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
        job['error'] = f'服务异常：{e}'
        job['status'] = 'error'
        job['finished'] = finished
        with _jobs_lock:
            mem = _jobs.get(job_id)
            if mem is not None:
                mem['error'] = job['error']
                mem['status'] = 'error'
                mem['finished'] = finished
        try:
            _persist_job(job, 'error', started=job.get('started'), finished=finished,
                         error=job['error'])
            state_store.finish_query(job.get('log_id'), '', '', 'error', None)
        except Exception as pe:
            _log('ERROR', 'job_error_persist_failed', job=job_id, err=str(pe)[:200])
        _log('ERROR', 'job_error', job=job_id, session=sid, err=str(e)[:200])
    finally:
        if sid:
            _last_seen[sid] = time.time()
        _evict_sessions()


def _worker():
    # SQLite 后端唯一执行线程：串行调 LangGraph，保证本地 Ollama 不被并发请求打爆
    while True:
        job_id = _job_q.get()
        job = None
        try:
            with _jobs_lock:
                job = _jobs.get(job_id)
                if job is None:
                    continue
                job['status'] = 'running'
                job['started'] = time.time()
            _execute_job(job)
        except Exception as e:
            _log('ERROR', 'worker_error', job=job_id, err=str(e)[:200])
        finally:
            _job_q.task_done()
            _evict_sessions()


def _mysql_worker_loop(worker_id: str, stop_event: threading.Event):
    """MySQL 后端消费线程：claim_next_job 原子领取 → 执行 → 落库；执行期间心跳续租"""
    lease = max(1, int(getattr(settings, 'JOB_LEASE_SECONDS', 120) or 120))
    poll_interval = 0.5
    while not stop_event.is_set():
        try:
            job = state_store.claim_next_job(worker_id, lease_seconds=lease)
        except Exception as e:
            _log('ERROR', 'job_claim_failed', worker=worker_id, err=str(e)[:200])
            stop_event.wait(poll_interval)
            continue
        if not job:
            stop_event.wait(poll_interval)
            continue
        job = dict(job)
        job_id = job.get('job_id')
        job.setdefault('question', '')
        job.setdefault('session_id', '')
        job.setdefault('created', None)
        job.setdefault('started', time.time())
        job.setdefault('kind', 'chat')
        job.setdefault('role', '')
        job.setdefault('dept', '')
        job.setdefault('request_id', None)
        job.setdefault('log_id', None)
        _log('INFO', 'job_claimed', job=job_id, worker=worker_id, kind=job.get('kind'))
        stop_hb = threading.Event()
        hb_interval = max(0.2, min(30.0, lease / 3.0))

        def _heartbeat_loop(_job_id=job_id, _wid=worker_id, _lease=lease,
                            _interval=hb_interval, _stop=stop_hb,
                            _token=job.get('lease_token')):
            while not _stop.wait(_interval):
                try:
                    state_store.heartbeat_job(_job_id, _wid, _lease, lease_token=_token)
                except Exception as he:
                    _log('ERROR', 'job_heartbeat_failed', job=_job_id,
                         worker=_wid, err=str(he)[:200])

        hb_thread = threading.Thread(target=_heartbeat_loop, daemon=True,
                                     name=f'chatbi-heartbeat-{job_id}')
        hb_thread.start()
        try:
            _execute_job(job)
        except Exception as e:
            _log('ERROR', 'job_execute_crashed', job=job_id, worker=worker_id, err=str(e)[:200])
        finally:
            stop_hb.set()


if not _use_mysql_backend():
    threading.Thread(target=_worker, daemon=True).start()


class ChatRequest(BaseModel):
    question: str
    session_id: str = 'demo'   # 前端生成；同 session 连续提问走同一记忆
    role: str = ''             # 可选：RBAC 角色（admin/finance/auditor），不传=沿用旧行为
    dept: str = ''             # 可选：部门（finance 角色按此做行级过滤）


def _state_store_atomic_ready() -> bool:
    """真实 state_store 后端支持事务原子入队（GET_LOCK + 事务占位）；
    测试/嵌入注入的内存假 store（公开函数被替换为绑定方法）沿用分步检查路径。"""
    return not inspect.ismethod(getattr(state_store, 'save_job', None))


def _enqueue(question: str, session_id: str, request: Request, kind: str = 'chat',
             role: str = '', dept: str = ''):
    q = (question or '').strip()
    if not q:
        raise HTTPException(status_code=400, detail='问题不能为空')
    if len(q) > 2000:
        raise HTTPException(status_code=400, detail='问题过长（最多 2000 字），请精简后重试')
    _cleanup_jobs()
    request_id = getattr(request.state, 'request_id', None)
    role_meta = role or None
    dept_meta = dept or None
    tenant, user = _identity_owner(request)
    # 认证开启时按 tenant/user 隔离会话键与检查点 thread_id，防止猜到 session_id 后跨用户续写/读取历史
    auth_on = bool(getattr(request.state, 'auth_enabled', False))
    effective_session = f'{tenant}:{user}:{session_id}' if auth_on else session_id
    if _use_mysql_backend():
        # MySQL 后端：DB 是队列唯一事实源，不依赖进程内 _job_q/_jobs
        job_id = uuid.uuid4().hex[:12]
        created = time.time()
        if _state_store_atomic_ready():
            # 原子入队占位：同会话唯一 + 队列上限检查 + job/query_log 写入同一临界区（防并发 TOCTOU）
            try:
                res = state_store.enqueue_job_atomic(
                    job_id, effective_session, q, MAX_QUEUE, created=created,
                    role=role_meta, dept=dept_meta, kind=kind, request_id=request_id,
                    ua=request.headers.get('user-agent', ''))
            except Exception as e:
                _log('ERROR', 'job_enqueue_failed', job=job_id, err=str(e)[:200])
                raise HTTPException(status_code=503, headers={'Retry-After': '5'},
                                    detail='任务队列暂不可用，请稍后重试')
            st = (res or {}).get('status')
            if st == 'session_active':
                raise HTTPException(status_code=429, headers={'Retry-After': '5'},
                                    detail='这个会话还有问题在排队，等它答完再问')
            if st == 'queue_full':
                waiting = (res or {}).get('waiting', MAX_QUEUE)
                raise HTTPException(status_code=503, headers={'Retry-After': '5'},
                                    detail=f'当前排队人数较多（{waiting} 个问题在等），请稍后再试')
            if st != 'ok':
                raise HTTPException(status_code=503, headers={'Retry-After': '5'},
                                    detail='任务队列繁忙，请稍后重试')
            try:
                _set_owner('job', job_id, tenant, user)
            except Exception as e:
                _log('ERROR', 'job_owner_persist_failed', job=job_id, err=str(e)[:120])
            _counters['jobs_submitted'] += 1
            try:
                pos = state_store.queue_position(job_id)
            except Exception:
                pos = None
            pos = pos if pos is not None else 0
            _log('INFO', 'job_enqueued', job=job_id, session=effective_session, kind=kind,
                 queue_pos=pos, backend='mysql')
            return {'job_id': job_id, 'status': 'queued', 'queue_position': pos}
        # 内存假 store（测试注入）/不支持原子入队：保留分步检查路径
        try:
            active = state_store.session_has_active_job(effective_session)
            waiting = int(state_store.queue_size())
        except Exception as e:
            _log('ERROR', 'queue_check_failed', err=str(e)[:200])
            raise HTTPException(status_code=503, headers={'Retry-After': '5'},
                                detail='任务队列暂不可用，请稍后重试')
        if active:
            raise HTTPException(status_code=429, headers={'Retry-After': '5'},
                                detail='这个会话还有问题在排队，等它答完再问')
        if waiting >= MAX_QUEUE:
            raise HTTPException(status_code=503, headers={'Retry-After': '5'},
                                detail=f'当前排队人数较多（{waiting} 个问题在等），请稍后再试')
        # 真实提问日志（脱敏后入库），任务完成时再补 intent/source/status
        try:
            log_id = state_store.log_query(job_id, effective_session, security.redact_pii(q),
                                           ua=request.headers.get('user-agent', ''))
        except Exception:
            log_id = None
        try:
            state_store.save_job(job_id, effective_session, q, 'queued', created=created,
                                 role=role_meta, dept=dept_meta, kind=kind,
                                 request_id=request_id, log_id=log_id)
            _set_owner('job', job_id, tenant, user)
        except Exception as e:
            _log('ERROR', 'job_persist_failed', job=job_id, err=str(e)[:200])
            raise HTTPException(status_code=503, headers={'Retry-After': '5'},
                                detail='任务队列暂不可用，请稍后重试')
        _counters['jobs_submitted'] += 1
        try:
            pos = state_store.queue_position(job_id)
        except Exception:
            pos = None
        pos = pos if pos is not None else 0
        _log('INFO', 'job_enqueued', job=job_id, session=effective_session, kind=kind,
             queue_pos=pos, backend='mysql')
        return {'job_id': job_id, 'status': 'queued', 'queue_position': pos}
    with _jobs_lock:
        # 同会话只允许一个问题在排队/执行中（防连点刷屏）
        for j in _jobs.values():
            if j['session_id'] == effective_session and j['status'] in ('queued', 'running'):
                raise HTTPException(status_code=429, headers={'Retry-After': '5'},
                                    detail='这个会话还有问题在排队，等它答完再问')
        # 队列槽位 = 排队中 + 执行中的任务：在锁内检查并创建 queued 占位（防并发请求同时看到空队列）
        active = sum(1 for j in _jobs.values() if j['status'] in ('queued', 'running'))
        if active >= MAX_QUEUE:
            raise HTTPException(status_code=503, headers={'Retry-After': '5'},
                                detail=f'当前排队人数较多（{active} 个问题在等），请稍后再试')
        job_id = uuid.uuid4().hex[:12]
        created = time.time()
        _jobs[job_id] = {'status': 'queued', 'session_id': effective_session,
                         'question': q, 'created': created, 'kind': kind,
                         'job_id': job_id, 'role': role, 'dept': dept,
                         'tenant_id': tenant, 'user_id': user,
                         'request_id': request_id, 'log_id': None}
    try:
        # 真实提问日志（脱敏后入库），任务完成时再补 intent/source/status
        try:
            log_id = state_store.log_query(job_id, effective_session, security.redact_pii(q),
                                           ua=request.headers.get('user-agent', ''))
        except Exception:
            log_id = None
        with _jobs_lock:
            if job_id in _jobs:
                _jobs[job_id]['log_id'] = log_id
        state_store.save_job(job_id, effective_session, q, 'queued', created=created,
                             role=role_meta, dept=dept_meta, kind=kind,
                             request_id=request_id, log_id=log_id)
        _set_owner('job', job_id, tenant, user)
        _counters['jobs_submitted'] += 1
    except Exception as e:
        # 入队失败：释放锁内占位，避免内存 job/队列槽位泄漏
        with _jobs_lock:
            _jobs.pop(job_id, None)
        _log('ERROR', 'job_persist_failed', job=job_id, err=str(e)[:200])
        raise HTTPException(status_code=503, headers={'Retry-After': '5'},
                            detail='任务队列暂不可用，请稍后重试')
    _job_q.put(job_id)
    pos = _queue_pos(job_id)
    _log('INFO', 'job_enqueued', job=job_id, session=effective_session, kind=kind,
         queue_pos=pos if pos is not None else 0)
    return {'job_id': job_id, 'status': 'queued', 'queue_position': pos if pos is not None else 0}


@app.post('/api/chat')
def submit_chat(req: ChatRequest, request: Request):
    _check_token(request)
    role, dept = _identity_role_dept(request, req.role, req.dept)
    _require_rbac_identity(role, dept)
    return _enqueue(req.question, req.session_id, request, kind='chat', role=role, dept=dept)


@app.post('/api/agent/review')
def submit_agent_review(req: ChatRequest, request: Request):
    # 合同审查 Agent 入口：复用同一任务队列/限流/轮询，worker 里按 kind 分发
    _check_token(request)
    role, dept = _identity_role_dept(request, req.role, req.dept)
    _require_rbac_identity(role, dept)
    return _enqueue(req.question, req.session_id, request, kind='agent', role=role, dept=dept)


@app.get('/api/job/{job_id}')
def job_status(job_id: str, request: Request):
    _check_token(request)
    if not _owner_allowed(request, 'job', job_id):
        raise HTTPException(status_code=404, detail='job 不存在或已过期')
    if _use_mysql_backend():
        # MySQL 后端：任务状态/结果/排队位次一律以 DB 为准（不依赖本进程内存）
        try:
            row = state_store.get_job(job_id)
        except Exception as e:
            _log('ERROR', 'job_status_failed', job=job_id, err=str(e)[:200])
            raise HTTPException(status_code=503, detail='任务状态暂不可用，请稍后重试')
        if row is None:
            raise HTTPException(status_code=404, detail='job 不存在或已过期')
        st = row.get('status')
        _fin = row.get('finished')
        if st in ('done', 'error') and _fin and time.time() - _fin > JOB_TTL_SECONDS:
            raise HTTPException(status_code=404, detail='job 不存在或已过期')
        if st == 'done':
            return {'status': 'done', 'result': row.get('result') or {}}
        if st == 'error':
            return {'status': 'error', 'error': row.get('error') or '未知错误'}
        if st == 'queued':
            try:
                pos = state_store.queue_position(job_id)
            except Exception:
                pos = None
            pos = pos if pos is not None else 0
            return {'status': 'queued', 'queue_position': pos,
                    'eta_s': round((pos + 1) * _avg_latency())}
        if st == 'running':
            return {'status': 'running'}
        return {'status': st or 'error', 'error': row.get('error') or '未知任务状态'}
    with _jobs_lock:
        job = _jobs.get(job_id)
        snap = dict(job) if job else None
    if snap is None:
        # 内存里没有（已过期/服务重启过）→ 查持久化记录：已完成的结果重启后依然可查
        row = state_store.get_job(job_id)
        if row is None:
            raise HTTPException(status_code=404, detail='job 不存在或已过期')
        _fin = row.get('finished')
        if row['status'] in ('done', 'error') and _fin and time.time() - _fin > JOB_TTL_SECONDS:
            raise HTTPException(status_code=404, detail='job 不存在或已过期')
        if row['status'] == 'done':
            return {'status': 'done', 'result': row.get('result') or {}}
        if row['status'] == 'error':
            return {'status': 'error', 'error': row.get('error') or '未知错误'}
        # 持久化显示 queued/running 但内存里没有：只可能是上次进程遗留被中断
        return {'status': 'error', 'error': '服务重启中断，请重新提问'}
    if snap['status'] in ('done', 'error') and snap.get('finished') \
            and time.time() - snap['finished'] > JOB_TTL_SECONDS:
        raise HTTPException(status_code=404, detail='job 不存在或已过期')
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


class ReviewDecisionRequest(BaseModel):
    decision: str          # approved / rejected
    reviewer: str = ''
    note: str = ''
    role: str = ''         # 可选：RBAC 开启时人工确认角色（admin/finance 可决定；auditor 只读）


# RBAC 开启时允许执行人工确认决定的角色（auditor 只读，不能做审批决定）
REVIEW_DECISION_ROLES = {'admin', 'finance'}


@app.get('/api/review')
def list_reviews(request: Request, status: str = 'pending', limit: int = 50):
    # 人工确认队列：多 Agent/高风险结果落 SQLite；默认看 pending
    _check_token(request)
    st = (status or 'pending').strip().lower()
    if st not in ('pending', 'approved', 'rejected', 'all'):
        raise HTTPException(status_code=400, detail='status 只能为 pending/approved/rejected/all')
    tenant_f, user_f = None, None
    if getattr(request.state, 'auth_enabled', False):
        ident = getattr(request.state, 'identity', None) or {}
        tenant, user = _identity_owner(request)
        if ident.get('role') == 'admin':
            tenant_f, user_f = None, None
        elif ident.get('role') == 'finance':
            tenant_f, user_f = tenant, None
        else:
            tenant_f, user_f = tenant, user
    items = state_store.list_review_items(None if st == 'all' else st, limit,
                                          tenant_id=tenant_f, user_id=user_f)
    return {'status': st, 'items': items,
            'events': state_store.list_review_events(20), **state_store.review_stats()}


@app.post('/api/review/{review_id}/decision')
def decide_review(review_id: int, req: ReviewDecisionRequest, request: Request):
    # 关键位置人工确认：只有人通过该接口批准/驳回，记录 reviewer/note/时间
    ident = _check_token(request)
    auth_on = bool(getattr(request.state, 'auth_enabled', False))
    if auth_on:
        # 认证开启：角色/审批人只取自身份，忽略请求体 role/reviewer，防提权
        role = (ident.get('role') or '').strip().lower()
        reviewer = (ident.get('user') or '').strip() or 'human'
    else:
        role = (req.role or '').strip().lower()
        reviewer = (req.reviewer or '').strip() or 'human'
    if (auth_on or RBAC_ENABLED) and not auth.require_role(role, REVIEW_DECISION_ROLES):
        detail = ('认证开启时只有 admin/finance 可执行人工确认决定（auditor/user 只读）'
                  if auth_on else
                  'RBAC 开启时只有 admin/finance 可执行人工确认决定（auditor 只读）')
        raise HTTPException(status_code=403, detail=detail)
    decision = (req.decision or '').strip().lower()
    if decision not in ('approved', 'rejected'):
        raise HTTPException(status_code=400, detail='decision 只能为 approved 或 rejected')
    if not _review_owner_allowed(request, review_id):
        raise HTTPException(status_code=404, detail='人工确认记录不存在')
    row = state_store.decide_review_item(
        review_id, decision, reviewer, (req.note or '').strip(), role)
    if row is None:
        if state_store.get_review_item(review_id) is None:
            raise HTTPException(status_code=404, detail='人工确认记录不存在')
        raise HTTPException(status_code=409, detail='该审核项已处理，不能重复决定')
    _log('INFO', 'review_decided', review_id=review_id, decision=decision,
         reviewer=row.get('reviewer', ''))
    return {'ok': True, 'item': row, **state_store.review_stats()}


@app.get('/api/metric-aliases')
def list_metric_aliases(request: Request, status: str = 'all'):
    # 口径别名维度：mapped/candidate/confirmed/all；候选未人工确认不得自动并入正式口径
    _check_token(request)
    import metric_alias
    st = (status or 'all').strip().lower()
    if st not in ('all', 'mapped', 'candidate', 'confirmed'):
        raise HTTPException(status_code=400, detail='status 只能为 all/mapped/candidate/confirmed')
    return {'status': st, 'stats': metric_alias.stats(), 'items': metric_alias.list_items(st)}


@app.post('/api/feedback')
def submit_feedback(req: FeedbackRequest, request: Request):
    # 用户反馈闭环：点赞/点踩 → 落 SQLite feedback 表 → /api/metrics 出好评率
    _check_token(request)
    if req.rating not in (1, -1):
        raise HTTPException(status_code=400, detail='rating 只能为 1(赞) 或 -1(踩)')
    if req.job_id and not _owner_allowed(request, 'job', req.job_id):
        raise HTTPException(status_code=404, detail='job 不存在或已过期')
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
    return {'queue_len': _queue_depth(), 'active_jobs': active,
            'jobs_total': len(_jobs), 'sessions': sessions, 'max_queue': MAX_QUEUE,
            'state_backend': _state_backend_name()}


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


def _ping_openai_compatible(base_url: str, api_key: str = '') -> bool:
    base = (base_url or '').rstrip('/')
    if not base:
        return False
    headers = {'Authorization': f'Bearer {api_key}'} if api_key else {}
    urls = [base + '/models']
    if not base.endswith('/v1'):
        urls.append(base + '/v1/models')
    for url in urls:
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=2) as r:
                if r.status == 200:
                    return True
        except Exception:
            continue
    return False


def _ping_llm() -> bool:
    if LLM_PROVIDER == 'openai':
        return _ping_openai_compatible(OPENAI_BASE_URL, OPENAI_API_KEY)
    if LLM_PROVIDER == 'vllm':
        return _ping_openai_compatible(VLLM_BASE_URL, VLLM_API_KEY)
    return _ping_ollama()


def _ping_external_llm():
    """多 Agent 外部审查模型（OpenAI 兼容/DeepSeek）探活：未开启多 Agent 或未配置地址/Key 时返回 None（不探活）"""
    if not getattr(settings, 'MULTI_AGENT_ENABLED', False):
        return None
    base = (OPENAI_BASE_URL or '').strip()
    key = (OPENAI_API_KEY or '').strip()
    if not base or not key:
        return None
    return _ping_openai_compatible(base, key)


def _ping_embedding() -> bool:
    if EMBED_PROVIDER == 'ollama':
        return _ping_ollama()
    base = EMBED_BASE_URL or ('http://127.0.0.1:9997/v1' if EMBED_PROVIDER == 'xinference' else '')
    key = EMBED_API_KEY or (OPENAI_API_KEY if EMBED_PROVIDER == 'openai' else 'local')
    return _ping_openai_compatible(base, key)


@app.get('/api/health')
def health():
    # 健康检查：依赖探活（短超时），给监控/容器编排用
    mysql_ok = _ping_mysql()
    llm_ok = _ping_llm()
    embed_ok = _ping_embedding()
    external_ok = _ping_external_llm()
    if LLM_PROVIDER == 'ollama' and EMBED_PROVIDER == 'ollama':
        checks = {'mysql': 'ok' if mysql_ok else 'down',
                  'ollama': 'ok' if (llm_ok and embed_ok) else 'down'}
    else:
        checks = {'mysql': 'ok' if mysql_ok else 'down',
                  'llm': 'ok' if llm_ok else 'down',
                  'embedding': 'ok' if embed_ok else 'down'}
    if external_ok is not None:
        checks['external_llm'] = 'ok' if external_ok else 'down'
    healthy = mysql_ok and llm_ok and embed_ok and (external_ok is None or external_ok)
    return {'status': 'ok' if healthy else 'degraded',
            'version': VERSION, 'uptime_s': round(time.time() - START_TIME, 1),
            'checks': checks,
            'queue_len': _queue_depth(),
            'state_backend': _state_backend_name()}


@app.get('/api/metrics')
def metrics(request: Request):
    _check_token(request)
    with _jobs_lock:
        active = sum(1 for j in _jobs.values() if j['status'] in ('queued', 'running'))
    return {**_counters, **state_store.feedback_stats(), **state_store.review_stats(),
            'queue_len': _queue_depth(), 'active_jobs': active, 'max_queue': MAX_QUEUE,
            'state_backend': _state_backend_name(),
            'avg_latency_s': _avg_latency(),
            'max_latency_s': round(_max_request_s, 3),
            'uptime_s': round(time.time() - START_TIME, 1),
            'audit_rows': state_store.count_audit(),
            'rbac_enabled': RBAC_ENABLED, 'ollama_pool_size': max(1, OLLAMA_POOL_SIZE),
            'alerts': alerting.check_alerts(_alert_state())}


def _extract_where_cond(sql: str) -> str:
    """从 apply_row_scope 改写后的单表 SELECT 中取出 WHERE 条件（AST 解析，无 WHERE 返回空串）

    不再用正则切 WHERE：与 query_rows 一样，改写与取条件都基于同一棵 sqlglot AST，避免解析器差异。
    """
    try:
        import sqlglot
        from sqlglot import exp
        ast = sqlglot.parse_one(sql or '', read='mysql')
        where = ast.args.get('where') if isinstance(ast, exp.Select) else None
        return where.this.sql(dialect='mysql') if where is not None else ''
    except Exception:
        return ''


def _where_clause(*conds) -> str:
    """把多个过滤条件以 AND 组合成 WHERE 子句（空条件忽略；无条件返回空串）"""
    parts = [str(c).strip() for c in conds if c and str(c).strip()]
    if not parts:
        return ''
    return ' WHERE ' + ' AND '.join(f'({p})' for p in parts)


def _rbac_table_scope(table: str, role: str, dept: str) -> str:
    """RBAC 表级权限校验 + 部门行级条件生成（返回应追加到 WHERE 的条件；无行级限制返回空串）"""
    role = (role or '').strip().lower()
    dept = (dept or '').strip()
    if not role:
        raise HTTPException(status_code=403, detail='RBAC 开启时必须提供角色（role）')
    if role not in security.ROLE_DEFS:
        raise HTTPException(status_code=403, detail=f'未知角色：{role}')
    if not security.can_access_table(table, role):
        raise HTTPException(status_code=403, detail=f'角色 {role} 无权访问表：{table}')
    try:
        scoped = security.apply_row_scope(f'SELECT * FROM {table}', role, dept or None)
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    return _extract_where_cond(scoped)


@app.get('/api/table_sample')
def table_sample(request: Request, table: str, limit: int = 10, offset: int = 0, negative: int = 0,
                 role: str = '', dept: str = ''):
    """源表样本：可追溯卡片的「查看样本」——让人点开来源表看原始记录，自己验算答案

    安全：表名走 graph.SAFE_TABLES 白名单（防注入），行数上限 50，只读查询。
    参数：offset 分页翻完全表；negative=1 只看负值行（红字冲销），用于核对"合计为什么对不上"。
    RBAC 开启时按 role/dept 做表级权限校验 + 部门行级过滤（认证开启时身份取自令牌/反代头）。
    """
    _check_token(request)
    role, dept = _identity_role_dept(request, role, dept)
    _require_rbac_identity(role, dept)
    from graph import SAFE_TABLES
    if table not in SAFE_TABLES:
        raise HTTPException(status_code=400, detail=f'表名不在白名单：{table}')
    scope_cond = _rbac_table_scope(table, role, dept) if RBAC_ENABLED else ''
    limit = max(1, min(int(limit or 10), 50))
    offset = max(0, int(offset or 0))
    only_neg = str(negative) in ('1', 'true', 'True')
    try:
        conn = pymysql.connect(**DB)
        try:
            with conn.cursor() as cur:
                cur.execute(f'SELECT COUNT(*) FROM {table}{_where_clause(scope_cond)}')
                total = int(cur.fetchone()[0])
                # 负值行（红字冲销/退货冲销）会让"样本手加"与"全表合计"对不上，
                # 因此把负值行数一并返回，前端据此提示"合计为净额"，并可只看负值行核对
                cur.execute(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema=DATABASE() AND table_name=%s "
                    "AND data_type IN ('decimal','numeric','int','bigint','smallint','tinyint','double','float')",
                    (table,))
                num_cols = [r[0] for r in cur.fetchall()]
                neg_cond = ''
                negative_rows = 0
                if num_cols:
                    neg_cond = '(' + ' OR '.join(f'`{c}` < 0' for c in num_cols) + ')'
                    cur.execute(f'SELECT COUNT(*) FROM {table}{_where_clause(neg_cond, scope_cond)}')
                    negative_rows = int(cur.fetchone()[0])
                # 负值过滤与部门行级条件同时保留（AND）；仅看负值行时两者都要生效
                scope = _where_clause(neg_cond, scope_cond) if (only_neg and neg_cond) \
                    else _where_clause(scope_cond)
                cur.execute(f'SELECT COUNT(*) FROM {table}{scope}')
                matched = int(cur.fetchone()[0])
                cur.execute(f'SELECT * FROM {table}{scope} LIMIT %s OFFSET %s', (limit, offset))
                columns = [d[0] for d in (cur.description or [])]
                rows = cur.fetchall()
        finally:
            conn.close()
    except Exception as e:
        _log('ERROR', 'table_sample_failed', table=table, err=str(e))
        raise HTTPException(status_code=500, detail='样本查询失败')
    # 统一成 JSON 友好形态：Decimal/date/bytes 一律转字符串（原值语义不变）
    rows = [[v if isinstance(v, (int, float)) or v is None else str(v) for v in r] for r in rows]
    _log('INFO', 'table_sample', table=table, rows=len(rows), total=total,
         offset=offset, negative=only_neg, role=role, dept=dept)
    return {'table': table, 'total': total, 'matched': matched, 'limit': limit, 'offset': offset,
            'negative_only': only_neg, 'columns': columns, 'rows': rows,
            'negative_rows': negative_rows}


def _rows_sql_from(sql: str):
    """把执行过的 SQL 还原成「本次查询命中的明细行」查询（同一棵 AST 上改写，不再正则切片）。

    只支持单表 SELECT（无 JOIN / GROUP BY / HAVING / 窗口函数）：返回 (table, alias, where_sql, ast)；
    含 JOIN 等复杂查询返回 None，由前端回退到整表样本。表名/条件全部来自已解析的 AST，
    不做二次字符串切片，避免「校验用 AST、执行用正则」的解析器差异。
    """
    from sqlglot import exp
    try:
        ast = security._parse_single_query(sql)   # 单条只读查询（fail-closed）
    except PermissionError:
        raise
    if not isinstance(ast, exp.Select):
        return None
    if ast.args.get('joins') or ast.args.get('group') or ast.args.get('having'):
        return None
    if any(isinstance(n, exp.Window) for n in ast.walk()):
        return None
    from_ = ast.args.get('from_')
    if not isinstance(from_, exp.From) or not isinstance(from_.this, exp.Table):
        return None
    tbl = from_.this
    if tbl.db or tbl.catalog:
        return None
    table = str(tbl.name or '').strip()
    if not table:
        return None
    alias_sql = ''
    alias = tbl.args.get('alias')
    if alias is not None and alias.name:
        alias_sql = f' AS `{alias.name}`'
    where = ast.args.get('where')
    cond_sql = where.this.sql(dialect='mysql') if where is not None else ''
    return table, alias_sql, cond_sql


@app.get('/api/query_rows')
def query_rows(request: Request, sql: str, limit: int = 50, role: str = '', dept: str = ''):
    """本次查询命中行：把答案所用 SQL 的 WHERE 条件还原成明细行，让人看到「答案用到的到底是哪几行」。

    安全：原 SQL 过白名单校验 + 单条只读 AST；仅允许单表 SELECT；只读；行数上限 50。
    RBAC 开启时按 role/dept 强制表级权限 + 部门行级范围（dept 用 %s 参数化绑定，不拼进 SQL）。
    """
    _check_token(request)
    role, dept = _identity_role_dept(request, role, dept)
    role = (role or '').strip().lower()
    dept = (dept or '').strip()
    from graph import SAFE_TABLES, check_sql_whitelist, find_block_keyword
    sql = (sql or '').strip()
    if not sql:
        raise HTTPException(status_code=400, detail='缺少 sql 参数')
    if find_block_keyword(sql):
        raise HTTPException(status_code=400, detail='只允许只读查询')
    why = check_sql_whitelist(sql)
    if why != 'ok':
        raise HTTPException(status_code=400, detail=why)
    _require_rbac_identity(role, dept)
    if RBAC_ENABLED:
        try:
            security.assert_table_access(sql, role)   # 表级越权/跨库/未知角色 → 403
        except PermissionError as e:
            raise HTTPException(status_code=403, detail=str(e))
    try:
        parsed = _rows_sql_from(sql)   # 校验与改写用同一棵 AST
    except PermissionError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not parsed:
        return {'fallback': True, 'table': '', 'matched': 0, 'columns': [], 'rows': [], 'limit': limit}
    table, alias_sql, cond_sql = parsed
    if table.lower() not in {t.lower() for t in SAFE_TABLES}:
        raise HTTPException(status_code=400, detail=f'表名不在白名单：{table}')
    params: list = []
    dept_cond = ''
    if RBAC_ENABLED:
        if not security.can_access_table(table, role):
            raise HTTPException(status_code=403, detail=f'角色 {role} 无权访问表：{table}')
        # 部门行级强制：即使原 SQL 自带 dept 条件（如 WHERE dept='其他部门'）也叠加本部门范围；
        # 部门值走参数化绑定（%s），引号/反斜杠/通配符/注释符都不会改变 SQL 语义
        role_def = security.ROLE_DEFS.get(role) or {}
        dept_col = security.TABLE_DEPT_COLUMNS.get(table.lower())
        if role_def.get('dept_scope') == 'dept' and dept and dept_col:
            dept_cond = f'`{dept_col}` = %s'
            params.append(dept)
    conds = [f'({c})' for c in (cond_sql, dept_cond) if c]
    where_sql = (' WHERE ' + ' AND '.join(conds)) if conds else ''
    scope = f'{alias_sql}{where_sql}'
    limit = max(1, min(int(limit or 50), 50))
    try:
        conn = pymysql.connect(**DB)
        try:
            with conn.cursor() as cur:
                cur.execute(f'SELECT COUNT(*) FROM `{table}`{scope}', tuple(params))
                matched = int(cur.fetchone()[0])
                cur.execute(f'SELECT * FROM `{table}`{scope} LIMIT %s',
                            tuple(params) + (limit,))
                columns = [d[0] for d in (cur.description or [])]
                rows = cur.fetchall()
        finally:
            conn.close()
    except Exception as e:
        _log('ERROR', 'query_rows_failed', err=str(e))
        raise HTTPException(status_code=500, detail='命中行查询失败')
    rows = [[v if isinstance(v, (int, float)) or v is None else str(v) for v in r] for r in rows]
    _log('INFO', 'query_rows', table=table, matched=matched, rows=len(rows), role=role, dept=dept)
    return {'fallback': False, 'table': table, 'where': where_sql.strip(), 'matched': matched,
            'columns': columns, 'rows': rows, 'limit': limit}


def _render_prometheus() -> str:
    """手写 Prometheus 文本格式（不引入 prometheus_client 依赖）

    指标：任务总量/失败量、队列深度、单请求耗时 summary(count+sum)、LLM 调用数、SQL 拒绝数，
    另附运行时长与当前告警数（gauge），便于 Grafana 直接画面板。
    """
    alerts = alerting.check_alerts(_alert_state())
    lines = [
        '# HELP chatbi_jobs_total 提交的任务总数（排队/执行/完成/失败合计）',
        '# TYPE chatbi_jobs_total counter',
        f'chatbi_jobs_total {_counters["jobs_submitted"]}',
        '# HELP chatbi_jobs_failed_total 失败任务总数（worker 执行异常）',
        '# TYPE chatbi_jobs_failed_total counter',
        f'chatbi_jobs_failed_total {_counters["jobs_error"]}',
        '# HELP chatbi_queue_depth 当前等待队列深度',
        '# TYPE chatbi_queue_depth gauge',
        f'chatbi_queue_depth {_queue_depth()}',
        '# HELP chatbi_request_duration_seconds 单任务端到端耗时（秒）',
        '# TYPE chatbi_request_duration_seconds summary',
        f'chatbi_request_duration_seconds_count {_durations["count"]}',
        f'chatbi_request_duration_seconds_sum {round(_durations["sum"], 3)}',
        '# HELP chatbi_llm_calls_total 走 LLM 的任务数（近似统计，不侵入 graph.py）',
        '# TYPE chatbi_llm_calls_total counter',
        f'chatbi_llm_calls_total {_counters["llm_calls"]}',
        '# HELP chatbi_sql_rejected_total SQL 校验/反思未通过被拒绝的次数',
        '# TYPE chatbi_sql_rejected_total counter',
        f'chatbi_sql_rejected_total {_counters["sql_rejected"]}',
        '# HELP chatbi_uptime_seconds 进程运行时长（秒）',
        '# TYPE chatbi_uptime_seconds gauge',
        f'chatbi_uptime_seconds {round(time.time() - START_TIME, 1)}',
        '# HELP chatbi_alerts_active 当前命中的告警条数',
        '# TYPE chatbi_alerts_active gauge',
        f'chatbi_alerts_active {len(alerts)}',
    ]
    return '\n'.join(lines) + '\n'


@app.get('/metrics')
def prometheus_metrics(request: Request):
    # Prometheus 抓取端点：文本格式（默认口令校验同 /api，未配 CHATBI_ACCESS_TOKEN 时开放）
    _check_token(request)
    return PlainTextResponse(_render_prometheus(),
                             media_type='text/plain; version=0.0.4; charset=utf-8')


# ↓ 静态页面托管：index.html 与 /api 同源，无跨域问题
BASE = Path(__file__).resolve().parent
app.mount('/', StaticFiles(directory=BASE / 'static', html=True), name='static')

if __name__ == '__main__':
    import uvicorn
    _log('INFO', 'boot', host=HOST, port=PORT, model=os.getenv('LLM_MODEL', 'qwen3:8b'))
    uvicorn.run(app, host=HOST, port=PORT)
