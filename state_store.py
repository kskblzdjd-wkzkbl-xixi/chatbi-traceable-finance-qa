# -*- coding: utf-8 -*-
# state_store.py — SQLite 持久层：任务(job) / 审计(audit)
# 设计取舍：零外部依赖（stdlib sqlite3, WAL），单机足够；接口隔离，未来换 Postgres/Redis 只改这一层
import json
import os
import sqlite3
import threading
import time

from settings import STATE_DB

_lock = threading.Lock()
_conn = None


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
            error TEXT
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
        _conn.commit()
    return _conn


def log_query(job_id: str, session_id: str, question: str, ua: str = '') -> int:
    """记一条真实提问（question 应已脱敏）；返回自增 id，供任务完成后补充结果"""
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
    with _lock:
        conn = _get_conn()
        conn.execute(
            'UPDATE query_log SET intent=?, source=?, status=?, elapsed_ms=? WHERE id=?',
            (intent, source, status, elapsed_ms, log_id))
        conn.commit()


def init_db():
    """建表（幂等）；服务启动时调用"""
    with _lock:
        _get_conn()


def save_job(job_id: str, session_id: str, question: str, status: str,
             created: float = None, started: float = None, finished: float = None,
             result: dict = None, error: str = None):
    with _lock:
        conn = _get_conn()
        conn.execute(
            '''INSERT INTO jobs(job_id, session_id, question, status, created, started, finished, result_json, error)
               VALUES(?,?,?,?,?,?,?,?,?)
               ON CONFLICT(job_id) DO UPDATE SET
                 status=excluded.status, started=excluded.started, finished=excluded.finished,
                 result_json=excluded.result_json, error=excluded.error''',
            (job_id, session_id, question, status, created, started, finished,
             json.dumps(result, ensure_ascii=False) if result is not None else None, error))
        conn.commit()


def get_job(job_id: str):
    with _lock:
        conn = _get_conn()
        cur = conn.execute(
            'SELECT job_id,session_id,question,status,created,started,finished,result_json,error '
            'FROM jobs WHERE job_id=?', (job_id,))
        row = cur.fetchone()
    if not row:
        return None
    return {'job_id': row[0], 'session_id': row[1], 'question': row[2], 'status': row[3],
            'created': row[4], 'started': row[5], 'finished': row[6],
            'result': json.loads(row[7]) if row[7] else None, 'error': row[8]}


def mark_interrupted():
    """服务重启：上次进程遗留的排队/执行中任务标记为中断（不做自动重放，避免重复扣费/重复执行）"""
    with _lock:
        conn = _get_conn()
        cur = conn.execute(
            "UPDATE jobs SET status='error', error='服务重启中断，请重新提问', finished=? "
            "WHERE status IN ('queued','running')", (time.time(),))
        conn.commit()
        return cur.rowcount


def save_audit(record: dict):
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


def count_audit() -> int:
    with _lock:
        conn = _get_conn()
        return conn.execute('SELECT COUNT(*) FROM audit').fetchone()[0]


def add_feedback(job_id: str, session_id: str, rating: int, comment: str = '',
                 question: str = '', intent: str = '', source: str = ''):
    """记录一条用户反馈（rating: 1 赞 / -1 踩）；同一 job 重复提交则更新"""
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
    meta = meta or {}
    keep = {k: meta.get(k) for k in (
        'verdict', 'consensus', 'deterministic_pass', 'reason',
        'requires_human', 'human_confirmation', 'reviewers',
        'supervisor', 'rounds', 'models', 'framework', 'plan') if k in meta}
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


def list_review_items(status: str = None, limit: int = 50) -> list[dict]:
    limit = max(1, min(int(limit or 50), 200))
    with _lock:
        conn = _get_conn()
        if status:
            rows = conn.execute(
                '''SELECT id,ts,job_id,session_id,question,intent,answer,sql_text,meta_json,
                          status,reviewer,decision_note,decided_ts
                   FROM review_queue WHERE status=? ORDER BY id DESC LIMIT ?''',
                (status, limit)).fetchall()
        else:
            rows = conn.execute(
                '''SELECT id,ts,job_id,session_id,question,intent,answer,sql_text,meta_json,
                          status,reviewer,decision_note,decided_ts
                   FROM review_queue ORDER BY id DESC LIMIT ?''',
                (limit,)).fetchall()
    return [_review_row(r) for r in rows]


def decide_review_item(review_id: int, decision: str, reviewer: str = 'human',
                       note: str = '', role: str = ''):
    """人工确认：approved / rejected；返回更新后的记录，不存在返回 None。"""
    if decision not in ('approved', 'rejected'):
        raise ValueError('decision 只能为 approved 或 rejected')
    with _lock:
        conn = _get_conn()
        cur = conn.execute(
            '''UPDATE review_queue SET status=?, reviewer=?, decision_note=?, decided_ts=?
               WHERE id=?''',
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
    with _lock:
        conn = _get_conn()
        rows = conn.execute(
            '''SELECT id,ts,review_id,job_id,action,reviewer,role,note
               FROM review_events ORDER BY id DESC LIMIT ?''', (limit,)).fetchall()
    return [{'id': r[0], 'ts': r[1], 'review_id': r[2], 'job_id': r[3],
             'action': r[4], 'reviewer': r[5], 'role': r[6], 'note': r[7]} for r in rows]


def review_stats() -> dict:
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
