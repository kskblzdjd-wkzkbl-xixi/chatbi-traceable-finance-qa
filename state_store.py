# -*- coding: utf-8 -*-
# state_store.py — 状态持久层：任务(job) / 审计(audit) / 反馈 / 提问日志 / 人工确认
# 设计：默认 SQLite（stdlib sqlite3, WAL，单机零依赖）；CHATBI_STATE_BACKEND=mysql 时切 MySQL
# （多 worker 共享状态 + 租约任务队列）。接口隔离在此层，业务代码无需感知后端差异。
import functools
import json
import logging
import os
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager

import pymysql

import settings

_log = logging.getLogger('chatbi.state_store')

STATE_DB = settings.STATE_DB
STATE_BACKEND = str(getattr(settings, 'STATE_BACKEND', 'sqlite') or 'sqlite').strip().lower()

_lock = threading.Lock()
_conn = None

_JOB_COLS = 'job_id,session_id,question,status,created,started,finished,result_json,error'
_JOB_META_COLS = ('role', 'dept', 'kind', 'request_id', 'log_id')
_JOB_META_DDL_MYSQL = (
    ('role', 'VARCHAR(32) NULL'),
    ('dept', 'VARCHAR(100) NULL'),
    ('kind', 'VARCHAR(32) NULL'),
    ('request_id', 'VARCHAR(64) NULL'),
    ('log_id', 'BIGINT NULL'),
    ('lease_token', 'VARCHAR(64) NULL'),
)
_JOB_META_DDL_SQLITE = (
    ('role', 'TEXT'),
    ('dept', 'TEXT'),
    ('kind', 'TEXT'),
    ('request_id', 'TEXT'),
    ('log_id', 'INTEGER'),
    ('lease_token', 'TEXT'),
)
_REVIEW_COLS = ('id,ts,job_id,session_id,question,intent,answer,sql_text,meta_json,'
                'status,reviewer,decision_note,decided_ts')

# MySQL 建表语句（与 sql/state_tables_mysql.sql 保持一致；幂等，utf8mb4）
_MYSQL_DDL = (
    '''CREATE TABLE IF NOT EXISTS jobs (
        job_id VARCHAR(64) PRIMARY KEY,
        session_id VARCHAR(255) NULL,
        question TEXT NULL,
        status VARCHAR(16) NULL,
        created DOUBLE NULL,
        started DOUBLE NULL,
        finished DOUBLE NULL,
        result_json LONGTEXT NULL,
        error TEXT NULL,
        worker_id VARCHAR(128) NULL,
        lease_until DOUBLE NULL,
        lease_token VARCHAR(64) NULL,
        role VARCHAR(32) NULL,
        dept VARCHAR(100) NULL,
        kind VARCHAR(32) NULL,
        request_id VARCHAR(64) NULL,
        log_id BIGINT NULL,
        KEY idx_jobs_status_created (status, created),
        KEY idx_jobs_session_status (session_id, status)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci''',
    '''CREATE TABLE IF NOT EXISTS audit (
        id BIGINT AUTO_INCREMENT PRIMARY KEY,
        ts DOUBLE NULL,
        request_id VARCHAR(64) NULL,
        job_id VARCHAR(64) NULL,
        session_id VARCHAR(255) NULL,
        question TEXT NULL,
        intent VARCHAR(64) NULL,
        source TEXT NULL,
        sql_text TEXT NULL,
        answer_len INT NULL,
        latency_ms DOUBLE NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci''',
    '''CREATE TABLE IF NOT EXISTS feedback (
        id BIGINT AUTO_INCREMENT PRIMARY KEY,
        ts DOUBLE NULL,
        job_id VARCHAR(64) NULL,
        session_id VARCHAR(255) NULL,
        rating INT NULL,
        comment TEXT NULL,
        question TEXT NULL,
        intent VARCHAR(64) NULL,
        source TEXT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci''',
    '''CREATE TABLE IF NOT EXISTS query_log (
        id BIGINT AUTO_INCREMENT PRIMARY KEY,
        ts DOUBLE NULL,
        job_id VARCHAR(64) NULL,
        session_id VARCHAR(255) NULL,
        question TEXT NULL,
        intent VARCHAR(64) NULL,
        source TEXT NULL,
        status VARCHAR(16) NULL,
        elapsed_ms INT NULL,
        ua VARCHAR(300) NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci''',
    '''CREATE TABLE IF NOT EXISTS review_queue (
        id BIGINT AUTO_INCREMENT PRIMARY KEY,
        ts DOUBLE NULL,
        job_id VARCHAR(64) NULL,
        session_id VARCHAR(255) NULL,
        question TEXT NULL,
        intent VARCHAR(64) NULL,
        answer TEXT NULL,
        sql_text TEXT NULL,
        meta_json LONGTEXT NULL,
        status VARCHAR(16) DEFAULT 'pending',
        reviewer VARCHAR(100) NULL,
        decision_note TEXT NULL,
        decided_ts DOUBLE NULL,
        UNIQUE KEY uq_review_queue_job (job_id),
        KEY idx_review_queue_status_ts (status, ts)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci''',
    '''CREATE TABLE IF NOT EXISTS review_events (
        id BIGINT AUTO_INCREMENT PRIMARY KEY,
        ts DOUBLE NULL,
        review_id BIGINT NULL,
        job_id VARCHAR(64) NULL,
        action VARCHAR(32) NULL,
        reviewer VARCHAR(100) NULL,
        role VARCHAR(50) NULL,
        note TEXT NULL,
        KEY idx_review_events_ts (ts)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci''',
    '''CREATE TABLE IF NOT EXISTS resource_owners (
        resource_type VARCHAR(32) NOT NULL,
        resource_id VARCHAR(128) NOT NULL,
        tenant_id VARCHAR(64) NOT NULL DEFAULT 'default',
        user_id VARCHAR(128) NOT NULL DEFAULT 'anonymous',
        created_ts DOUBLE NULL,
        PRIMARY KEY (resource_type, resource_id),
        KEY idx_resource_owners_owner (tenant_id, user_id, resource_type)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci''',
)


def _use_mysql() -> bool:
    return str(STATE_BACKEND or 'sqlite').strip().lower() == 'mysql'


_MYSQL_CONN_ERRORS = (pymysql.err.OperationalError, pymysql.err.InterfaceError)
# 只把明确的断连类错误当作可重试：2006 CR_SERVER_GONE_ERROR / 2013 CR_SERVER_LOST
# 1040 连接数满 / 1045 鉴权 / 1054 未知列 / 1205 锁等待 / 1213 死锁 等 OperationalError 不重试、不销毁连接
_MYSQL_RETRYABLE_CODES = {2006, 2013}
_mysql_tls = threading.local()


def _is_conn_broken(err) -> bool:
    """异常是否意味着底层连接已坏（需要销毁重建）"""
    if isinstance(err, pymysql.err.InterfaceError):
        return True
    if isinstance(err, pymysql.err.OperationalError):
        return bool(getattr(err, 'args', None)) and err.args[0] in _MYSQL_RETRYABLE_CODES
    return False


def _is_retryable_mysql_error(err) -> bool:
    return _is_conn_broken(err)


def _mysql_rollback_ok(conn) -> bool:
    """回滚并返回是否成功；回滚失败的连接必须销毁，不能带脏事务归还复用"""
    try:
        conn.rollback()
        return True
    except Exception:
        return False


def _mysql_commit_or_mark(conn):
    """提交并标记“提交阶段已发起”：提交时断连结果未知（可能已落盘），非幂等写禁止重放"""
    try:
        conn.commit()
    except BaseException as e:
        try:
            setattr(e, '_chatbi_commit_attempted', True)
        except Exception:
            pass
        raise


class _PooledConn:
    """线程本地复用连接的借出包装：close() 归还底层连接，destroy() 真正关闭并丢弃。"""

    def __init__(self, raw):
        self._raw = raw
        self._cursors = []
        self._released = False
        self._destroyed = False

    def __getattr__(self, name):
        return getattr(self._raw, name)

    def cursor(self, *args, **kwargs):
        cur = self._raw.cursor(*args, **kwargs)
        self._cursors.append(cur)
        return cur

    def commit(self):
        self._raw.commit()

    def rollback(self):
        self._raw.rollback()

    def ping(self, reconnect=True):
        return self._raw.ping(reconnect=reconnect)

    def _close_cursors(self):
        cursors, self._cursors = self._cursors, []
        for cur in cursors:
            try:
                cur.close()
            except Exception:
                pass

    def close(self):
        if self._released:
            return
        self._released = True
        self._close_cursors()
        _mysql_tls.conn = self._raw

    def destroy(self):
        if self._destroyed:
            return
        self._destroyed = True
        self._released = True
        self._close_cursors()
        _mysql_drop_raw(self._raw)


def _new_mysql_conn():
    return pymysql.connect(**dict(settings.DB))


def _mysql_drop_raw(raw):
    if getattr(_mysql_tls, 'conn', None) is raw:
        _mysql_tls.conn = None
    try:
        raw.close()
    except Exception:
        pass


def _mysql_connect():
    # 不在 import 时连接；每个线程复用一条 pymysql 连接，每次取用前 ping 保活，失联则重建
    raw = getattr(_mysql_tls, 'conn', None)
    if raw is not None:
        try:
            raw.ping(reconnect=True)
            return _PooledConn(raw)
        except Exception:
            _mysql_drop_raw(raw)
    raw = _new_mysql_conn()
    _mysql_tls.conn = raw
    return _PooledConn(raw)


def _mysql_rollback_quiet(conn):
    try:
        conn.rollback()
    except Exception:
        pass


def _mysql_invalidate(conn):
    destroy = getattr(conn, 'destroy', None)
    if callable(destroy):
        try:
            destroy()
            return
        except Exception:
            pass
    try:
        conn.close()
    except Exception:
        pass


@contextmanager
def _mysql_tx():
    conn = _mysql_connect()
    try:
        yield conn
        _mysql_commit_or_mark(conn)
    except BaseException as e:
        # BaseException（线程取消 / KeyboardInterrupt 等）也必须回滚，避免脏事务随连接归还复用
        rolled = _mysql_rollback_ok(conn)
        if (not rolled) or _is_conn_broken(e):
            _mysql_invalidate(conn)
        raise
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _mysql_retry(fn):
    """仅对“断连类错误且发生在 commit 之前”重试一次。

    - 非断连类 OperationalError（1040/1045/1054/1205/1213 等）不重试、不销毁连接；
    - commit() 阶段断连（可能已落盘）打 _chatbi_commit_attempted 标记，非幂等写事务严禁重放。
    """
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except BaseException as e:
            if not _is_retryable_mysql_error(e) or getattr(e, '_chatbi_commit_attempted', False):
                raise
            return fn(*args, **kwargs)
    return wrapper


def _get_conn():
    global _conn
    if _conn is None:
        os.makedirs(os.path.dirname(STATE_DB) or '.', exist_ok=True)
        _conn = sqlite3.connect(STATE_DB, check_same_thread=False)
        _conn.execute('PRAGMA journal_mode=WAL')
        _conn.execute('''CREATE TABLE IF NOT EXISTS jobs (
            job_id TEXT PRIMARY KEY,
            session_id TEXT,
            question TEXT,
            status TEXT,
            created REAL,
            started REAL,
            finished REAL,
            result_json TEXT,
            error TEXT,
            worker_id TEXT,
            lease_until REAL,
            lease_token TEXT,
            role TEXT,
            dept TEXT,
            kind TEXT,
            request_id TEXT,
            log_id INTEGER
        )''')
        _conn.execute('''CREATE TABLE IF NOT EXISTS audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL,
            request_id TEXT,
            job_id TEXT,
            session_id TEXT,
            question TEXT,
            intent TEXT,
            source TEXT,
            sql_text TEXT,
            answer_len INTEGER,
            latency_ms REAL
        )''')
        # 用户反馈闭环：点赞/点踩（效果优化 / badcase 回流入口）
        _conn.execute('''CREATE TABLE IF NOT EXISTS feedback (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL,
            job_id TEXT,
            session_id TEXT,
            rating INTEGER,          -- 1=赞 / -1=踩
            comment TEXT,
            question TEXT,
            intent TEXT,
            source TEXT
        )''')
        # 真实提问日志：公网试用期收集真实用户问法（问题先脱敏再入库）
        _conn.execute('''CREATE TABLE IF NOT EXISTS query_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL,
            job_id TEXT,
            session_id TEXT,
            question TEXT,
            intent TEXT,
            source TEXT,
            status TEXT,
            elapsed_ms INTEGER,
            ua TEXT
        )''')
        # 人工确认队列：多 Agent/高风险结果进入 pending，由人通过 API 审批或驳回
        _conn.execute('''CREATE TABLE IF NOT EXISTS review_queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL,
            job_id TEXT UNIQUE,
            session_id TEXT,
            question TEXT,
            intent TEXT,
            answer TEXT,
            sql_text TEXT,
            meta_json TEXT,
            status TEXT DEFAULT 'pending',   -- pending / approved / rejected
            reviewer TEXT,
            decision_note TEXT,
            decided_ts REAL
        )''')
        # 审核操作审计日志：入队 / 批准 / 驳回均留痕（谁、什么角色、何时、备注）
        _conn.execute('''CREATE TABLE IF NOT EXISTS review_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL,
            review_id INTEGER,
            job_id TEXT,
            action TEXT,        -- enqueued / approved / rejected
            reviewer TEXT,
            role TEXT,
            note TEXT
        )''')
        # 资源归属（多租户/IDOR 防护）：job / review 等资源的 tenant_id + user_id
        _conn.execute('''CREATE TABLE IF NOT EXISTS resource_owners (
            resource_type TEXT NOT NULL,
            resource_id TEXT NOT NULL,
            tenant_id TEXT NOT NULL DEFAULT 'default',
            user_id TEXT NOT NULL DEFAULT 'anonymous',
            created_ts REAL,
            PRIMARY KEY (resource_type, resource_id)
        )''')
        # 兼容旧 SQLite 库：补齐租约列与任务元数据列（幂等）
        cols = {r[1] for r in _conn.execute('PRAGMA table_info(jobs)').fetchall()}
        for col, col_def in (('worker_id', 'TEXT'), ('lease_until', 'REAL')) + _JOB_META_DDL_SQLITE:
            if col not in cols:
                _conn.execute(f'ALTER TABLE jobs ADD COLUMN {col} {col_def}')
        _conn.commit()
    return _conn


# ---------------- MySQL 后端实现 ----------------

@_mysql_retry
def _mysql_init_db():
    with _mysql_tx() as conn:
        cur = conn.cursor()
        for stmt in _MYSQL_DDL:
            cur.execute(stmt)


@_mysql_retry
def _mysql_ensure_job_columns():
    """兼容旧 MySQL jobs 表：按 information_schema 幂等补列（独立于 init_db 的固定 DDL 次数）"""
    with _mysql_tx() as conn:
        cur = conn.cursor()
        cur.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema=DATABASE() AND table_name='jobs'")
        existing = {str(r[0]).lower() for r in (cur.fetchall() or [])}
        for col, col_def in _JOB_META_DDL_MYSQL:
            if col not in existing:
                cur.execute(f'ALTER TABLE jobs ADD COLUMN {col} {col_def}')
        return len(existing) > 0


def ensure_job_columns():
    """幂等补齐 jobs 元数据列；server 启动时在 MySQL 后端调用（SQLite 在建连时自动补列）"""
    if _use_mysql():
        return _mysql_ensure_job_columns()
    with _lock:
        _get_conn()
    return True


@_mysql_retry
def _mysql_log_query(job_id, session_id, question, ua=''):
    with _mysql_tx() as conn:
        cur = conn.cursor()
        cur.execute(
            'INSERT INTO query_log(ts, job_id, session_id, question, ua) VALUES(%s,%s,%s,%s,%s)',
            (time.time(), job_id, session_id, question, (ua or '')[:300]))
        return cur.lastrowid


@_mysql_retry
def _mysql_finish_query(log_id, intent='', source='', status='', elapsed_ms=None):
    if not log_id:
        return
    with _mysql_tx() as conn:
        cur = conn.cursor()
        cur.execute(
            'UPDATE query_log SET intent=%s, source=%s, status=%s, elapsed_ms=%s WHERE id=%s',
            (intent, source, status, elapsed_ms, log_id))


@_mysql_retry
def _mysql_save_job(job_id, session_id, question, status, created=None, started=None,
                    finished=None, result=None, error=None, role=None, dept=None,
                    kind=None, request_id=None, log_id=None,
                    worker_id=None, lease_token=None):
    with _mysql_tx() as conn:
        cur = conn.cursor()
        if worker_id is not None or lease_token is not None:
            # Fencing Token：只有仍持有该租约（worker_id + lease_token）且任务仍是 running 的 worker 才允许回写；
            # 租约过期被回收/被新 worker 领取后，旧 worker 的迟到写入 rowcount=0 直接丢弃（不覆盖新结果）
            cur.execute(
                '''UPDATE jobs SET status=%s, started=%s, finished=%s, result_json=%s, error=%s,
                                  worker_id=IF(%s IN ('done','error'), NULL, worker_id),
                                  lease_until=IF(%s IN ('done','error'), NULL, lease_until),
                                  lease_token=IF(%s IN ('done','error'), NULL, lease_token)
                   WHERE job_id=%s AND worker_id=%s AND lease_token=%s AND status='running' ''',
                (status, started, finished,
                 json.dumps(result, ensure_ascii=False) if result is not None else None, error,
                 status, status, status, job_id, worker_id, lease_token))
            return cur.rowcount > 0
        cur.execute(
            '''INSERT INTO jobs(job_id, session_id, question, status, created, started, finished,
                                result_json, error, role, dept, kind, request_id, log_id)
               VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
               ON DUPLICATE KEY UPDATE
                 status=VALUES(status), started=VALUES(started), finished=VALUES(finished),
                 result_json=VALUES(result_json), error=VALUES(error),
                 role=COALESCE(VALUES(role), role),
                 dept=COALESCE(VALUES(dept), dept),
                 kind=COALESCE(VALUES(kind), kind),
                 request_id=COALESCE(VALUES(request_id), request_id),
                 log_id=COALESCE(VALUES(log_id), log_id),
                 worker_id=IF(VALUES(status) IN ('done','error'), NULL, worker_id),
                 lease_until=IF(VALUES(status) IN ('done','error'), NULL, lease_until)''',
            (job_id, session_id, question, status, created, started, finished,
             json.dumps(result, ensure_ascii=False) if result is not None else None, error,
             role, dept, kind, request_id, log_id))
    return True


def _job_dict(row, with_lease: bool = False):
    if not row:
        return None
    data = {'job_id': row[0], 'session_id': row[1], 'question': row[2], 'status': row[3],
            'created': row[4], 'started': row[5], 'finished': row[6],
            'result': json.loads(row[7]) if row[7] else None, 'error': row[8]}
    idx = 9
    if with_lease:
        data['worker_id'] = row[9] if len(row) > 9 else None
        data['lease_until'] = row[10] if len(row) > 10 else None
        data['lease_token'] = row[11] if len(row) > 11 else None
        idx = 12
    # 元数据列只在实际存在且非空时附加：兼容旧调用方的精确 dict 断言
    for i, key in enumerate(_JOB_META_COLS):
        if len(row) > idx + i and row[idx + i] is not None:
            data[key] = row[idx + i]
    return data


@_mysql_retry
def _mysql_get_job(job_id):
    with _mysql_tx() as conn:
        cur = conn.cursor()
        cur.execute('SELECT ' + _JOB_COLS + ',role,dept,kind,request_id,log_id '
                    'FROM jobs WHERE job_id=%s', (job_id,))
        row = cur.fetchone()
    return _job_dict(row)


@_mysql_retry
def _mysql_mark_interrupted():
    with _mysql_tx() as conn:
        cur = conn.cursor()
        cur.execute(
            "UPDATE jobs SET status='error', error=%s, finished=%s WHERE status IN ('queued','running')",
            ('服务重启中断，请重新提问', time.time()))
        return cur.rowcount


@_mysql_retry
def _mysql_save_audit(record: dict):
    with _mysql_tx() as conn:
        cur = conn.cursor()
        cur.execute(
            '''INSERT INTO audit(ts, request_id, job_id, session_id, question, intent, source, sql_text,
                                 answer_len, latency_ms)
               VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
            (record.get('ts', time.time()), record.get('request_id'), record.get('job_id'),
             record.get('session_id'), record.get('question', '')[:1000], record.get('intent', ''),
             record.get('source', ''), (record.get('sql') or '')[:2000],
             int(record.get('answer_len', 0)), float(record.get('latency_ms', 0))))


@_mysql_retry
def _mysql_add_feedback(job_id, session_id, rating, comment='', question='', intent='', source=''):
    with _mysql_tx() as conn:
        cur = conn.cursor()
        cur.execute("SELECT id FROM feedback WHERE job_id=%s AND job_id<>''", (job_id,))
        row = cur.fetchone()
        if row:
            cur.execute('UPDATE feedback SET ts=%s, rating=%s, comment=%s WHERE id=%s',
                        (time.time(), rating, comment[:500], row[0]))
        else:
            cur.execute(
                '''INSERT INTO feedback(ts, job_id, session_id, rating, comment, question, intent, source)
                   VALUES(%s,%s,%s,%s,%s,%s,%s,%s)''',
                (time.time(), job_id, session_id, rating, comment[:500],
                 question[:1000], intent, source))


def _mysql_log_review_event(conn, review_id, job_id, action, reviewer='', role='', note=''):
    cur = conn.cursor()
    cur.execute(
        '''INSERT INTO review_events(ts, review_id, job_id, action, reviewer, role, note)
           VALUES(%s,%s,%s,%s,%s,%s,%s)''',
        (time.time(), review_id, job_id or '', action, (reviewer or '')[:100],
         (role or '')[:50], (note or '')[:1000]))


def _review_meta_keep(meta: dict) -> dict:
    meta = meta or {}
    return {k: meta.get(k) for k in (
        'verdict', 'consensus', 'deterministic_pass', 'reason',
        'requires_human', 'human_confirmation', 'reviewers',
        'supervisor', 'rounds', 'models', 'framework', 'plan') if k in meta}


@_mysql_retry
def _mysql_add_review_item(job_id, session_id, question, result, meta=None):
    keep = _review_meta_keep(meta)
    with _mysql_tx() as conn:
        cur = conn.cursor()
        cur.execute('SELECT id FROM review_queue WHERE job_id=%s', (job_id,))
        row = cur.fetchone()
        if row:
            return row[0]
        cur.execute(
            '''INSERT INTO review_queue(ts, job_id, session_id, question, intent, answer,
                                        sql_text, meta_json, status)
               VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
            (time.time(), job_id, session_id, (question or '')[:2000],
             result.get('intent', ''), (result.get('answer') or '')[:4000],
             (result.get('sql') or '')[:2000],
             json.dumps(keep, ensure_ascii=False), 'pending'))
        review_id = cur.lastrowid
        _mysql_log_review_event(conn, review_id, job_id, 'enqueued', 'system', '',
                                'multi_agent_or_high_risk')
        return review_id


@_mysql_retry
def _mysql_set_resource_owner(resource_type, resource_id, tenant_id, user_id):
    with _mysql_tx() as conn:
        cur = conn.cursor()
        cur.execute(
            '''INSERT INTO resource_owners(resource_type,resource_id,tenant_id,user_id,created_ts)
               VALUES(%s,%s,%s,%s,%s)
               ON DUPLICATE KEY UPDATE tenant_id=VALUES(tenant_id), user_id=VALUES(user_id)''',
            (resource_type, resource_id, tenant_id, user_id, time.time()))


@_mysql_retry
def _mysql_get_resource_owner(resource_type, resource_id):
    with _mysql_tx() as conn:
        cur = conn.cursor()
        cur.execute(
            'SELECT tenant_id,user_id FROM resource_owners WHERE resource_type=%s AND resource_id=%s',
            (resource_type, resource_id))
        return cur.fetchone()


@_mysql_retry
def _mysql_list_review_items(status, limit, tenant_id=None, user_id=None):
    sql = ('SELECT r.id,r.ts,r.job_id,r.session_id,r.question,r.intent,r.answer,r.sql_text,'
           'r.meta_json,r.status,r.reviewer,r.decision_note,r.decided_ts '
           'FROM review_queue r LEFT JOIN resource_owners o '
           "ON o.resource_type='review' AND o.resource_id=CAST(r.id AS CHAR) ")
    where = []
    params = []
    if status:
        where.append('r.status=%s')
        params.append(status)
    if tenant_id:
        where.append("COALESCE(o.tenant_id,'default')=%s")
        params.append(tenant_id)
    if user_id:
        where.append("COALESCE(o.user_id,'anonymous')=%s")
        params.append(user_id)
    if where:
        sql += 'WHERE ' + ' AND '.join(where) + ' '
    sql += 'ORDER BY r.id DESC LIMIT %s'
    params.append(limit)
    with _mysql_tx() as conn:
        cur = conn.cursor()
        cur.execute(sql, tuple(params))
        rows = cur.fetchall()
    return [_review_row(r) for r in rows]


@_mysql_retry
def _mysql_get_review_item(review_id):
    with _mysql_tx() as conn:
        cur = conn.cursor()
        cur.execute('SELECT ' + _REVIEW_COLS + ' FROM review_queue WHERE id=%s', (review_id,))
        row = cur.fetchone()
    return _review_row(row) if row else None


@_mysql_retry
def _mysql_decide_review_item(review_id, decision, reviewer='human', note='', role=''):
    with _mysql_tx() as conn:
        cur = conn.cursor()
        cur.execute(
            '''UPDATE review_queue SET status=%s, reviewer=%s, decision_note=%s, decided_ts=%s
               WHERE id=%s AND status='pending' ''',
            (decision, (reviewer or 'human')[:100], (note or '')[:1000],
             time.time(), review_id))
        if cur.rowcount == 0:
            return None
        cur.execute('SELECT ' + _REVIEW_COLS + ' FROM review_queue WHERE id=%s', (review_id,))
        row = cur.fetchone()
        _mysql_log_review_event(conn, review_id, row[2] if row else '', decision,
                                reviewer or 'human', role, note)
    return _review_row(row) if row else None


@_mysql_retry
def _mysql_list_review_events(limit):
    with _mysql_tx() as conn:
        cur = conn.cursor()
        cur.execute(
            '''SELECT id,ts,review_id,job_id,action,reviewer,role,note
               FROM review_events ORDER BY id DESC LIMIT %s''', (limit,))
        rows = cur.fetchall()
    return [{'id': r[0], 'ts': r[1], 'review_id': r[2], 'job_id': r[3],
             'action': r[4], 'reviewer': r[5], 'role': r[6], 'note': r[7]} for r in rows]


@_mysql_retry
def _mysql_claim_next_job(worker_id, lease_seconds=120):
    now = time.time()
    lease_until = now + max(1, int(lease_seconds or 120))
    wid = (worker_id or '')[:128]
    token = uuid.uuid4().hex
    with _mysql_tx() as conn:
        cur = conn.cursor()
        cur.execute(
            '''SELECT job_id FROM jobs
               WHERE status='queued'
                  OR (status='running' AND lease_until IS NOT NULL AND lease_until < %s)
               ORDER BY created ASC, job_id ASC
               LIMIT 1 FOR UPDATE SKIP LOCKED''', (now,))
        row = cur.fetchone()
        if not row:
            return None
        job_id = row[0]
        cur.execute(
            '''UPDATE jobs SET status='running', worker_id=%s, started=%s, lease_until=%s,
                              lease_token=%s
               WHERE job_id=%s''', (wid, now, lease_until, token, job_id))
        cur.execute(
            'SELECT ' + _JOB_COLS + ',worker_id,lease_until,lease_token,role,dept,kind,request_id,log_id '
            'FROM jobs WHERE job_id=%s', (job_id,))
        job_row = cur.fetchone()
    return _job_dict(job_row, with_lease=True)


@_mysql_retry
def _mysql_queue_size():
    with _mysql_tx() as conn:
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM jobs WHERE status='queued'")
        row = cur.fetchone()
    return int(row[0]) if row else 0


@_mysql_retry
def _mysql_queue_position(job_id):
    with _mysql_tx() as conn:
        cur = conn.cursor()
        cur.execute('SELECT status, created FROM jobs WHERE job_id=%s', (job_id,))
        row = cur.fetchone()
        if not row or row[0] != 'queued':
            return None
        cur.execute(
            "SELECT COUNT(*) FROM jobs WHERE status='queued' AND "
            '(created < %s OR (created = %s AND job_id < %s))',
            (row[1], row[1], job_id))
        ahead = cur.fetchone()
    return int(ahead[0]) if ahead else 0


@_mysql_retry
def _mysql_session_active_job(session_id):
    with _mysql_tx() as conn:
        cur = conn.cursor()
        cur.execute(
            "SELECT job_id FROM jobs WHERE session_id=%s AND status IN ('queued','running') "
            'ORDER BY created ASC, job_id ASC LIMIT 1', (session_id,))
        row = cur.fetchone()
    return row[0] if row else None


@_mysql_retry
def _mysql_heartbeat_job(job_id, worker_id, lease_seconds=120, lease_token=None):
    lease_until = time.time() + max(1, int(lease_seconds or 120))
    wid = (worker_id or '')[:128]
    with _mysql_tx() as conn:
        cur = conn.cursor()
        if lease_token is not None:
            cur.execute(
                "UPDATE jobs SET lease_until=%s WHERE job_id=%s AND worker_id=%s "
                "AND lease_token=%s AND status='running'",
                (lease_until, job_id, wid, lease_token))
        else:
            cur.execute(
                "UPDATE jobs SET lease_until=%s WHERE job_id=%s AND worker_id=%s AND status='running'",
                (lease_until, job_id, wid))
        return cur.rowcount > 0


@_mysql_retry
def _mysql_reclaim_expired_jobs(now=None):
    now = time.time() if now is None else float(now)
    with _mysql_tx() as conn:
        cur = conn.cursor()
        cur.execute(
            "UPDATE jobs SET status='queued', worker_id=NULL, lease_until=NULL, lease_token=NULL "
            "WHERE status='running' AND lease_until IS NOT NULL AND lease_until < %s", (now,))
        return cur.rowcount


_ENQUEUE_LOCK_NAME = 'chatbi_enqueue_queue'


@_mysql_retry
def _mysql_enqueue_job_atomic(job_id, session_id, question, max_queue, created=None,
                              role=None, dept=None, kind=None, request_id=None, ua='',
                              lock_timeout=5):
    """MySQL 事务原子入队占位：GET_LOCK 串行化「同会话活跃检查 + 队列容量检查 + 插入」

    返回 {'status': 'ok'|'session_active'|'queue_full'|'busy', ...}：
      - ok：job 与 query_log 已在同一事务写入（返回 log_id）；
      - session_active / queue_full：未写入任何行；
      - busy：锁等待超时（并发入队繁忙），调用方按 503 重试处理。
    """
    conn = _mysql_connect()
    cur = None
    locked = False
    invalidated = False
    try:
        cur = conn.cursor()
        cur.execute('SELECT GET_LOCK(%s, %s)', (_ENQUEUE_LOCK_NAME, int(lock_timeout)))
        got = cur.fetchone()
        try:
            locked = bool(got and int(got[0]) == 1)
        except (TypeError, ValueError):
            locked = False
        if not locked:
            conn.rollback()
            return {'status': 'busy'}
        cur.execute(
            "SELECT job_id FROM jobs WHERE session_id=%s AND status IN ('queued','running') "
            'ORDER BY created ASC, job_id ASC LIMIT 1', (session_id,))
        if cur.fetchone():
            conn.rollback()
            return {'status': 'session_active'}
        cur.execute("SELECT COUNT(*) FROM jobs WHERE status='queued'")
        row = cur.fetchone()
        waiting = int(row[0]) if row and row[0] is not None else 0
        if waiting >= int(max_queue):
            conn.rollback()
            return {'status': 'queue_full', 'waiting': waiting}
        cur.execute(
            'INSERT INTO query_log(ts, job_id, session_id, question, ua) VALUES(%s,%s,%s,%s,%s)',
            (time.time(), job_id, session_id, question, (ua or '')[:300]))
        log_id = cur.lastrowid
        cur.execute(
            '''INSERT INTO jobs(job_id, session_id, question, status, created,
                                role, dept, kind, request_id, log_id)
               VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
            (job_id, session_id, question, 'queued',
             created if created is not None else time.time(),
             role, dept, kind, request_id, log_id))
        _mysql_commit_or_mark(conn)
        return {'status': 'ok', 'job_id': job_id, 'log_id': log_id}
    except BaseException as e:
        # BaseException 也要回滚；回滚失败或连接已坏一律销毁，不把脏连接/持锁连接归还复用
        rolled = _mysql_rollback_ok(conn)
        if (not rolled) or _is_conn_broken(e):
            _mysql_invalidate(conn)
            invalidated = True
        raise
    finally:
        if locked and not invalidated and cur is not None:
            try:
                cur.execute('SELECT RELEASE_LOCK(%s)', (_ENQUEUE_LOCK_NAME,))
                row = cur.fetchone()
                released = bool(row and int(row[0]) == 1)
                if not released:
                    raise RuntimeError(f'RELEASE_LOCK 未确认释放: {row!r}')
                # autocommit=False 下 RELEASE_LOCK 的 SELECT 会隐式开启新事务，显式提交避免空事务随连接归还
                conn.commit()
            except Exception as re_err:
                # 不能静默吞：释放锁失败说明连接可能已坏，继续归还会把持锁连接留在连接池里造成全局锁泄漏
                _log.warning('release_lock_failed job_id=%s err=%s', job_id, str(re_err)[:200])
                invalidated = True
                _mysql_invalidate(conn)
        if not invalidated:
            try:
                conn.close()
            except Exception as ce:
                _log.warning('enqueue_conn_close_failed job_id=%s err=%s', job_id, str(ce)[:200])


# ---------------- 公共 API ----------------

def log_query(job_id: str, session_id: str, question: str, ua: str = '') -> int:
    """记一条真实提问（question 应已脱敏）；返回自增 id，供任务完成后补充结果"""
    if _use_mysql():
        return _mysql_log_query(job_id, session_id, question, ua)
    with _lock:
        conn = _get_conn()
        cur = conn.execute(
            'INSERT INTO query_log(ts, job_id, session_id, question, ua) VALUES(?,?,?,?,?)',
            (time.time(), job_id, session_id, question, (ua or '')[:300]))
        conn.commit()
        return cur.lastrowid


def finish_query(log_id, intent: str = '', source: str = '',
                 status: str = '', elapsed_ms=None):
    """任务完成/失败时补充结果字段；log_id 为空时静默返回"""
    if not log_id:
        return
    if _use_mysql():
        return _mysql_finish_query(log_id, intent, source, status, elapsed_ms)
    with _lock:
        conn = _get_conn()
        conn.execute(
            'UPDATE query_log SET intent=?, source=?, status=?, elapsed_ms=? WHERE id=?',
            (intent, source, status, elapsed_ms, log_id))
        conn.commit()


def init_db():
    """建表（幂等）；服务启动时调用"""
    if _use_mysql():
        return _mysql_init_db()
    with _lock:
        _get_conn()


def save_job(job_id: str, session_id: str, question: str, status: str,
             created: float = None, started: float = None, finished: float = None,
             result: dict = None, error: str = None, role: str = None, dept: str = None,
             kind: str = None, request_id: str = None, log_id: int = None,
             worker_id: str = None, lease_token: str = None):
    """落库任务状态。MySQL 后端传入 worker_id+lease_token 时走 Fencing 条件更新：
    仅当该 worker 仍持有该租约且任务仍为 running 才写入，否则返回 False（旧 worker 迟到写被丢弃）。"""
    if _use_mysql():
        return _mysql_save_job(job_id, session_id, question, status, created, started,
                               finished, result, error, role, dept, kind, request_id, log_id,
                               worker_id=worker_id, lease_token=lease_token)
    with _lock:
        conn = _get_conn()
        conn.execute(
            '''INSERT INTO jobs(job_id, session_id, question, status, created, started, finished,
                                result_json, error, role, dept, kind, request_id, log_id)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(job_id) DO UPDATE SET
                 status=excluded.status, started=excluded.started, finished=excluded.finished,
                 result_json=excluded.result_json, error=excluded.error,
                 role=COALESCE(excluded.role, jobs.role),
                 dept=COALESCE(excluded.dept, jobs.dept),
                 kind=COALESCE(excluded.kind, jobs.kind),
                 request_id=COALESCE(excluded.request_id, jobs.request_id),
                 log_id=COALESCE(excluded.log_id, jobs.log_id),
                 worker_id=CASE WHEN excluded.status IN ('done','error') THEN NULL ELSE jobs.worker_id END,
                 lease_until=CASE WHEN excluded.status IN ('done','error') THEN NULL ELSE jobs.lease_until END,
                 lease_token=CASE WHEN excluded.status IN ('done','error') THEN NULL ELSE jobs.lease_token END''',
            (job_id, session_id, question, status, created, started, finished,
             json.dumps(result, ensure_ascii=False) if result is not None else None, error,
             role, dept, kind, request_id, log_id))
        conn.commit()


def get_job(job_id: str):
    if _use_mysql():
        return _mysql_get_job(job_id)
    with _lock:
        conn = _get_conn()
        cur = conn.execute(
            'SELECT job_id,session_id,question,status,created,started,finished,result_json,error,'
            'role,dept,kind,request_id,log_id FROM jobs WHERE job_id=?', (job_id,))
        row = cur.fetchone()
    return _job_dict(row)


def mark_interrupted():
    """服务重启：上次进程遗留的排队/执行中任务标记为中断（不做自动重放，避免重复扣费/重复执行）"""
    if _use_mysql():
        return _mysql_mark_interrupted()
    with _lock:
        conn = _get_conn()
        cur = conn.execute(
            "UPDATE jobs SET status='error', error='服务重启中断，请重新提问', finished=? "
            "WHERE status IN ('queued','running')", (time.time(),))
        conn.commit()
        return cur.rowcount


@_mysql_retry
def _mysql_purge_expired_jobs(cutoff):
    with _mysql_tx() as conn:
        cur = conn.cursor()
        cur.execute(
            "DELETE FROM jobs WHERE status IN ('done','error') AND finished IS NOT NULL AND finished < %s",
            (cutoff,))
        return cur.rowcount


def purge_expired_jobs(ttl_seconds: float) -> int:
    """清理超过保留时长（按 finished 计算）的已完成/失败任务，返回删除行数。

    此前 JOB_TTL 只清理进程内 _jobs 缓存，MySQL/SQLite 持久化的结果永不过期；
    这里按同一 TTL 物理清理，避免 jobs 表无限增长。
    """
    ttl = float(ttl_seconds or 0)
    if ttl <= 0:
        return 0
    cutoff = time.time() - ttl
    if _use_mysql():
        return _mysql_purge_expired_jobs(cutoff)
    with _lock:
        conn = _get_conn()
        cur = conn.execute(
            "DELETE FROM jobs WHERE status IN ('done','error') AND finished IS NOT NULL AND finished <?",
            (cutoff,))
        conn.commit()
        return cur.rowcount


def save_audit(record: dict):
    if _use_mysql():
        return _mysql_save_audit(record)
    with _lock:
        conn = _get_conn()
        conn.execute(
            '''INSERT INTO audit(ts, request_id, job_id, session_id, question, intent, source, sql_text,
                                 answer_len, latency_ms)
               VALUES(?,?,?,?,?,?,?,?,?,?)''',
            (record.get('ts', time.time()), record.get('request_id'), record.get('job_id'),
             record.get('session_id'), record.get('question', '')[:1000], record.get('intent', ''),
             record.get('source', ''), (record.get('sql') or '')[:2000],
             int(record.get('answer_len', 0)), float(record.get('latency_ms', 0))))
        conn.commit()


@_mysql_retry
def _mysql_count_audit() -> int:
    with _mysql_tx() as conn:
        cur = conn.cursor()
        cur.execute('SELECT COUNT(*) FROM audit')
        row = cur.fetchone()
    return int(row[0]) if row else 0


@_mysql_retry
def _mysql_feedback_stats_rows():
    with _mysql_tx() as conn:
        cur = conn.cursor()
        cur.execute('SELECT rating, COUNT(*) FROM feedback GROUP BY rating')
        return cur.fetchall()


@_mysql_retry
def _mysql_review_stats_rows():
    with _mysql_tx() as conn:
        cur = conn.cursor()
        cur.execute('SELECT status, COUNT(*) FROM review_queue GROUP BY status')
        return cur.fetchall()


def count_audit() -> int:
    if _use_mysql():
        return _mysql_count_audit()
    with _lock:
        conn = _get_conn()
        return conn.execute('SELECT COUNT(*) FROM audit').fetchone()[0]


def add_feedback(job_id: str, session_id: str, rating: int, comment: str = '',
                 question: str = '', intent: str = '', source: str = ''):
    """记录一条用户反馈（rating: 1 赞 / -1 踩）；同一 job 重复提交则更新"""
    if _use_mysql():
        return _mysql_add_feedback(job_id, session_id, rating, comment, question, intent, source)
    with _lock:
        conn = _get_conn()
        cur = conn.execute("SELECT id FROM feedback WHERE job_id=? AND job_id<>''",
                           (job_id,))
        row = cur.fetchone()
        if row:
            conn.execute('UPDATE feedback SET ts=?, rating=?, comment=? WHERE id=?',
                         (time.time(), rating, comment[:500], row[0]))
        else:
            conn.execute(
                '''INSERT INTO feedback(ts, job_id, session_id, rating, comment, question, intent, source)
                   VALUES(?,?,?,?,?,?,?,?)''',
                (time.time(), job_id, session_id, rating, comment[:500],
                 question[:1000], intent, source))
        conn.commit()


def feedback_stats() -> dict:
    if _use_mysql():
        rows = _mysql_feedback_stats_rows()
    else:
        with _lock:
            conn = _get_conn()
            rows = conn.execute('SELECT rating, COUNT(*) FROM feedback GROUP BY rating').fetchall()
    up = sum(c for r, c in rows if r == 1)
    down = sum(c for r, c in rows if r == -1)
    return {'feedback_total': up + down, 'feedback_up': up, 'feedback_down': down}


def _review_row(row) -> dict:
    meta = {}
    if row[8]:
        try:
            meta = json.loads(row[8])
        except Exception:
            meta = {}
    return {
        'id': row[0], 'ts': row[1], 'job_id': row[2], 'session_id': row[3],
        'question': row[4], 'intent': row[5], 'answer': row[6], 'sql': row[7],
        'meta': meta, 'status': row[9], 'reviewer': row[10],
        'decision_note': row[11], 'decided_ts': row[12],
    }


def _log_review_event(conn, review_id: int, job_id: str, action: str,
                      reviewer: str = '', role: str = '', note: str = ''):
    conn.execute(
        '''INSERT INTO review_events(ts, review_id, job_id, action, reviewer, role, note)
           VALUES(?,?,?,?,?,?,?)''',
        (time.time(), review_id, job_id or '', action, (reviewer or '')[:100],
         (role or '')[:50], (note or '')[:1000]))


def add_review_item(job_id: str, session_id: str, question: str, result: dict,
                    meta: dict = None) -> int:
    """多 Agent/高风险结果进入人工确认队列；同一 job 幂等返回已有 id。"""
    if _use_mysql():
        return _mysql_add_review_item(job_id, session_id, question, result, meta)
    keep = _review_meta_keep(meta)
    with _lock:
        conn = _get_conn()
        cur = conn.execute('SELECT id FROM review_queue WHERE job_id=?', (job_id,))
        row = cur.fetchone()
        if row:
            return row[0]
        cur = conn.execute(
            '''INSERT INTO review_queue(ts, job_id, session_id, question, intent, answer,
                                        sql_text, meta_json, status)
               VALUES(?,?,?,?,?,?,?,?,?)''',
            (time.time(), job_id, session_id, (question or '')[:2000],
             result.get('intent', ''), (result.get('answer') or '')[:4000],
             (result.get('sql') or '')[:2000],
             json.dumps(keep, ensure_ascii=False), 'pending'))
        _log_review_event(conn, cur.lastrowid, job_id, 'enqueued', 'system', '',
                          'multi_agent_or_high_risk')
        conn.commit()
        return cur.lastrowid


def set_resource_owner(resource_type: str, resource_id, tenant_id: str = 'default',
                       user_id: str = 'anonymous') -> None:
    """记录资源归属（job / review），用于多租户/跨用户 IDOR 校验。"""
    rtype = (resource_type or '').strip().lower()
    rid = str(resource_id or '').strip()
    if not rtype or not rid:
        return
    tenant = (tenant_id or 'default').strip() or 'default'
    user = (user_id or 'anonymous').strip() or 'anonymous'
    if _use_mysql():
        _mysql_set_resource_owner(rtype, rid, tenant, user)
        return
    with _lock:
        conn = _get_conn()
        conn.execute(
            '''INSERT INTO resource_owners(resource_type,resource_id,tenant_id,user_id,created_ts)
               VALUES(?,?,?,?,?)
               ON CONFLICT(resource_type,resource_id) DO UPDATE SET
                 tenant_id=excluded.tenant_id, user_id=excluded.user_id''',
            (rtype, rid, tenant, user, time.time()))
        conn.commit()


def get_resource_owner(resource_type: str, resource_id) -> dict:
    """返回 {'tenant_id','user_id'}；无记录时按默认租户/匿名用户处理（兼容旧数据）。"""
    rtype = (resource_type or '').strip().lower()
    rid = str(resource_id or '').strip()
    if not rtype or not rid:
        return {'tenant_id': 'default', 'user_id': 'anonymous'}
    if _use_mysql():
        row = _mysql_get_resource_owner(rtype, rid)
    else:
        with _lock:
            conn = _get_conn()
            row = conn.execute(
                'SELECT tenant_id,user_id FROM resource_owners WHERE resource_type=? AND resource_id=?',
                (rtype, rid)).fetchone()
    if not row:
        return {'tenant_id': 'default', 'user_id': 'anonymous'}
    return {'tenant_id': row[0] or 'default', 'user_id': row[1] or 'anonymous'}


def list_review_items(status: str = None, limit: int = 50, tenant_id: str = None,
                      user_id: str = None) -> list[dict]:
    limit = max(1, min(int(limit or 50), 200))
    if _use_mysql():
        return _mysql_list_review_items(status, limit, tenant_id=tenant_id, user_id=user_id)
    with _lock:
        conn = _get_conn()
        where = []
        params = []
        if status:
            where.append('r.status=?')
            params.append(status)
        if tenant_id:
            where.append("COALESCE(o.tenant_id,'default')=?")
            params.append(tenant_id)
        if user_id:
            where.append("COALESCE(o.user_id,'anonymous')=?")
            params.append(user_id)
        sql = ('SELECT r.id,r.ts,r.job_id,r.session_id,r.question,r.intent,r.answer,r.sql_text,'
               'r.meta_json,r.status,r.reviewer,r.decision_note,r.decided_ts '
               "FROM review_queue r LEFT JOIN resource_owners o "
               "ON o.resource_type='review' AND o.resource_id=CAST(r.id AS TEXT) ")
        if where:
            sql += 'WHERE ' + ' AND '.join(where) + ' '
        sql += 'ORDER BY r.id DESC LIMIT ?'
        params.append(limit)
        rows = conn.execute(sql, tuple(params)).fetchall()
    return [_review_row(r) for r in rows]


def get_review_item(review_id: int):
    """按 id 查询单条人工确认记录；不存在返回 None。"""
    if _use_mysql():
        return _mysql_get_review_item(review_id)
    with _lock:
        conn = _get_conn()
        row = conn.execute(
            '''SELECT id,ts,job_id,session_id,question,intent,answer,sql_text,meta_json,
                      status,reviewer,decision_note,decided_ts
               FROM review_queue WHERE id=?''', (review_id,)).fetchone()
    return _review_row(row) if row else None


def decide_review_item(review_id: int, decision: str, reviewer: str = 'human',
                       note: str = '', role: str = ''):
    """人工确认：仅 pending 记录可被 approved / rejected；返回更新后的记录，
    记录不存在或已处理（非 pending）返回 None（不写 review_events）。"""
    if decision not in ('approved', 'rejected'):
        raise ValueError('decision 只能为 approved 或 rejected')
    if _use_mysql():
        return _mysql_decide_review_item(review_id, decision, reviewer, note, role)
    with _lock:
        conn = _get_conn()
        cur = conn.execute(
            '''UPDATE review_queue SET status=?, reviewer=?, decision_note=?, decided_ts=?
               WHERE id=? AND status='pending' ''',
            (decision, (reviewer or 'human')[:100], (note or '')[:1000],
             time.time(), review_id))
        if cur.rowcount == 0:
            conn.commit()
            return None
        row = conn.execute(
            '''SELECT id,ts,job_id,session_id,question,intent,answer,sql_text,meta_json,
                      status,reviewer,decision_note,decided_ts
               FROM review_queue WHERE id=?''', (review_id,)).fetchone()
        _log_review_event(conn, review_id, row[2] if row else '', decision,
                          reviewer or 'human', role, note)
        conn.commit()
    return _review_row(row) if row else None


def list_review_events(limit: int = 20) -> list[dict]:
    """最近的人工确认操作审计日志（新→旧）。"""
    limit = max(1, min(int(limit or 20), 200))
    if _use_mysql():
        return _mysql_list_review_events(limit)
    with _lock:
        conn = _get_conn()
        rows = conn.execute(
            '''SELECT id,ts,review_id,job_id,action,reviewer,role,note
               FROM review_events ORDER BY id DESC LIMIT ?''', (limit,)).fetchall()
    return [{'id': r[0], 'ts': r[1], 'review_id': r[2], 'job_id': r[3],
             'action': r[4], 'reviewer': r[5], 'role': r[6], 'note': r[7]} for r in rows]


def review_stats() -> dict:
    if _use_mysql():
        rows = _mysql_review_stats_rows()
    else:
        with _lock:
            conn = _get_conn()
            rows = conn.execute('SELECT status, COUNT(*) FROM review_queue GROUP BY status').fetchall()
    counts = {s: c for s, c in rows}
    return {
        'review_pending': counts.get('pending', 0),
        'review_approved': counts.get('approved', 0),
        'review_rejected': counts.get('rejected', 0),
        'review_total': sum(counts.values()),
    }


# ---------------- 任务队列租约（worker 池，SQLite / MySQL 均支持） ----------------

def claim_next_job(worker_id: str, lease_seconds: int = 120):
    """原子领取最老的 queued 任务，或租约已过期的 running 任务；返回 job dict 或 None。
    MySQL 使用事务 + SELECT ... FOR UPDATE SKIP LOCKED；SQLite 使用进程锁 + 单连接更新。"""
    if _use_mysql():
        return _mysql_claim_next_job(worker_id, lease_seconds)
    now = time.time()
    lease_until = now + max(1, int(lease_seconds or 120))
    wid = (worker_id or '')[:128]
    token = uuid.uuid4().hex
    with _lock:
        conn = _get_conn()
        row = conn.execute(
            '''SELECT job_id FROM jobs
               WHERE status='queued'
                  OR (status='running' AND lease_until IS NOT NULL AND lease_until < ?)
               ORDER BY created ASC, job_id ASC
               LIMIT 1''', (now,)).fetchone()
        if not row:
            return None
        job_id = row[0]
        conn.execute(
            "UPDATE jobs SET status='running', worker_id=?, started=?, lease_until=?, lease_token=? "
            "WHERE job_id=?", (wid, now, lease_until, token, job_id))
        conn.commit()
        job_row = conn.execute(
            'SELECT ' + _JOB_COLS + ',worker_id,lease_until,lease_token,role,dept,kind,request_id,log_id '
            'FROM jobs WHERE job_id=?', (job_id,)).fetchone()
    return _job_dict(job_row, with_lease=True)


def heartbeat_job(job_id, worker_id, lease_seconds: int = 120, lease_token=None) -> bool:
    """worker 续租：仅当该 worker 仍持有 running 任务（且租约令牌一致）时延长 lease_until。"""
    lease_until = time.time() + max(1, int(lease_seconds or 120))
    wid = (worker_id or '')[:128]
    if _use_mysql():
        return _mysql_heartbeat_job(job_id, wid, lease_seconds, lease_token=lease_token)
    with _lock:
        conn = _get_conn()
        if lease_token is not None:
            cur = conn.execute(
                "UPDATE jobs SET lease_until=? WHERE job_id=? AND worker_id=? "
                "AND lease_token=? AND status='running'",
                (lease_until, job_id, wid, lease_token))
        else:
            cur = conn.execute(
                "UPDATE jobs SET lease_until=? WHERE job_id=? AND worker_id=? AND status='running'",
                (lease_until, job_id, wid))
        conn.commit()
        return cur.rowcount > 0


def reclaim_expired_jobs(now=None) -> int:
    """回收租约过期的 running 任务为 queued（并清空 worker/租约令牌）；返回受影响行数。"""
    now = time.time() if now is None else float(now)
    if _use_mysql():
        return _mysql_reclaim_expired_jobs(now)
    with _lock:
        conn = _get_conn()
        cur = conn.execute(
            "UPDATE jobs SET status='queued', worker_id=NULL, lease_until=NULL, lease_token=NULL "
            "WHERE status='running' AND lease_until IS NOT NULL AND lease_until < ?", (now,))
        conn.commit()
        return cur.rowcount


def queue_size() -> int:
    """当前排队中（status=queued）任务数；SQLite/MySQL 语义一致"""
    if _use_mysql():
        return _mysql_queue_size()
    with _lock:
        conn = _get_conn()
        row = conn.execute("SELECT COUNT(*) FROM jobs WHERE status='queued'").fetchone()
    return int(row[0]) if row else 0


def queue_position(job_id: str):
    """该 job 在排队队列中的位次（前面还有几个）；非 queued 返回 None"""
    if _use_mysql():
        return _mysql_queue_position(job_id)
    with _lock:
        conn = _get_conn()
        row = conn.execute('SELECT status, created FROM jobs WHERE job_id=?', (job_id,)).fetchone()
        if not row or row[0] != 'queued':
            return None
        ahead = conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE status='queued' AND "
            '(created < ? OR (created = ? AND job_id < ?))',
            (row[1], row[1], job_id)).fetchone()
    return int(ahead[0]) if ahead else 0


def session_active_job(session_id: str):
    """同会话当前排队/执行中的 job_id；没有返回 None"""
    if _use_mysql():
        return _mysql_session_active_job(session_id)
    with _lock:
        conn = _get_conn()
        row = conn.execute(
            "SELECT job_id FROM jobs WHERE session_id=? AND status IN ('queued','running') "
            'ORDER BY created ASC, job_id ASC LIMIT 1', (session_id,)).fetchone()
    return row[0] if row else None


def session_has_active_job(session_id: str) -> bool:
    return session_active_job(session_id) is not None


def enqueue_job_atomic(job_id: str, session_id: str, question: str, max_queue: int,
                       created: float = None, role: str = None, dept: str = None,
                       kind: str = None, request_id: str = None, ua: str = '') -> dict:
    """原子入队占位（MySQL）：同会话唯一 + 队列上限检查 + job/query_log 写入同一临界区。

    返回 {'status': 'ok'|'session_active'|'queue_full'|'busy', ...}；SQLite 内存队列不走此函数。
    """
    if _use_mysql():
        return _mysql_enqueue_job_atomic(job_id, session_id, question, max_queue,
                                         created=created, role=role, dept=dept, kind=kind,
                                         request_id=request_id, ua=ua)
    raise RuntimeError('enqueue_job_atomic 仅用于 MySQL 后端（SQLite 内存队列由 server 在锁内占位）')
