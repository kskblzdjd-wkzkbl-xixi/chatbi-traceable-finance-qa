#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CHATBI 备份恢复与回滚演练工具（MySQL / SQLite / Qdrant）。

子命令：
  backup-mysql     备份 MySQL 库（优先 mysqldump，否则 pymysql 导出结构+数据）
  restore-mysql    把备份恢复到一个新库（默认强制目标库 != 源库，避免误覆盖生产）
  backup-sqlite    用 sqlite3 backup API 在线备份状态库（只读源连接，不阻塞写入）
  restore-sqlite   把 SQLite 备份恢复到目标路径（临时文件暂存 -> integrity_check -> 行数校验 -> 原子替换）
  snapshot-qdrant  对 Qdrant collection 创建并下载快照，记录点数/维度/抽样 payload/sha256
  restore-qdrant   把快照上传恢复到目标 Qdrant，核对点数/维度/抽样 payload

设计要点：
  - MySQL 备份输出纯 SQL（表结构+数据+视图定义），不包含 CREATE DATABASE/USE，可恢复到任意目标库；
  - 每份备份默认写 sidecar `<backup>.meta.json`（行数、内容摘要、sha256、源库名、字符集/排序规则）；
  - restore 前校验备份 sha256；restore 后逐表对比行数与内容摘要（摘要按行哈希异或，与物理行序无关）；
  - 护栏：拒绝恢复到系统库；拒绝恢复到与 --source-db 同名库（除非 --allow-same-db）；
    目标库/目标文件已存在时默认拒绝（MySQL 需 --recreate，SQLite 需 --overwrite）；
    SQLite 默认拒绝覆盖生产状态库路径（除非 --allow-overwrite-prod）；
  - 不打印密码，不把密码放进命令行参数（MySQL 客户端用 MYSQL_PWD 环境变量传递）。

退出码：0 成功；1 运行/校验失败；2 参数或安全护栏拒绝。
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import struct
import subprocess
import sys
import time
import uuid
from datetime import date, datetime, time as dt_time, timedelta
from decimal import Decimal
from pathlib import Path
from urllib import error as urlerror
from urllib import parse as urlparse
from urllib import request as urlrequest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO_STATE_DB = os.path.join(ROOT, 'data', 'chatbi.sqlite')
REPO_QDRANT_MANIFEST = os.path.join(ROOT, 'rag_index_qdrant', 'index_manifest.json')

SCHEMA_BACKUP_MYSQL = 'chatbi.backup.mysql.v1'
SCHEMA_RESTORE_MYSQL = 'chatbi.restore.mysql.v1'
SCHEMA_BACKUP_SQLITE = 'chatbi.backup.sqlite.v1'
SCHEMA_RESTORE_SQLITE = 'chatbi.restore.sqlite.v1'
SCHEMA_QDRANT_SNAPSHOT = 'chatbi.qdrant.snapshot.v1'
SCHEMA_QDRANT_RESTORE = 'chatbi.qdrant.restore.v1'

SYSTEM_DBS = frozenset({'mysql', 'information_schema', 'performance_schema', 'sys'})
DB_NAME_RE = re.compile(r'^[A-Za-z0-9_]{1,64}$')
CHARSET_RE = re.compile(r'^[A-Za-z0-9_]{1,64}$')
QDRANT_COLLECTION_RE = re.compile(r'^[A-Za-z0-9_-]{1,255}$')
SQLITE_ROURI_SAFE = True


class BackupError(RuntimeError):
    """运行期错误（I/O、数据库、校验失败等），CLI 退出码 1。"""


class GuardError(BackupError):
    """安全护栏拒绝（目标库保护、覆盖保护、参数非法等），CLI 退出码 2。"""


# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------
def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec='seconds')


def compact_ts() -> str:
    return datetime.now().strftime('%Y%m%d_%H%M%S')


def sha256_file(path: str, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def file_info(path: str) -> dict:
    return {
        'path': os.path.abspath(path),
        'name': os.path.basename(path),
        'size_bytes': os.path.getsize(path),
        'sha256': sha256_file(path),
    }


def sidecar_meta_path(path: str) -> str:
    return os.path.abspath(path) + '.meta.json'


def _norm_path(path: str) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(path)))


def same_path(a: str, b: str) -> bool:
    return _norm_path(a) == _norm_path(b)


def _ensure_parent(path: str) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)


def _remove_quiet(path: str) -> None:
    try:
        if os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def _write_json(path: str, data) -> None:
    path = os.path.abspath(path)
    _ensure_parent(path)
    tmp = f'{path}.tmp.{os.getpid()}'
    with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write('\n')
    os.replace(tmp, path)


def _read_json(path: str):
    with open(path, encoding='utf-8') as f:
        return json.load(f)


def _load_settings():
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    try:
        import settings  # noqa: WPS433 — 延迟导入，允许离线单测无 settings 时用内置默认值
        return settings
    except Exception:
        return None


def _defaults() -> dict:
    st = _load_settings()
    db = {'host': '127.0.0.1', 'port': 3306, 'user': 'root', 'password': '',
          'database': 'finance_chatbi'}
    state_db = REPO_STATE_DB
    if st is not None:
        try:
            db.update(dict(st.DB))
        except Exception:
            pass
        state_db = getattr(st, 'STATE_DB', REPO_STATE_DB) or REPO_STATE_DB
    return {'db': db, 'state_db': state_db}


def _resolve_mysql_conn(args) -> dict:
    d = _defaults()['db']
    return {
        'host': args.host if getattr(args, 'host', None) is not None else d.get('host', '127.0.0.1'),
        'port': int(args.port if getattr(args, 'port', None) is not None else d.get('port', 3306)),
        'user': args.user if getattr(args, 'user', None) is not None else d.get('user', 'root'),
        'password': args.password if getattr(args, 'password', None) is not None else d.get('password', ''),
    }


def _sqlite_ro_uri(path: str) -> str:
    # Path.as_uri() 生成 file:///C:/... 并对空格/中文做百分号编码，sqlite3 uri 模式可识别
    return Path(os.path.abspath(path)).as_uri() + '?mode=ro'


def _sqlite_quote_ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def _mysql_quote_ident(name: str) -> str:
    return '`' + str(name).replace('`', '``') + '`'


# ---------------------------------------------------------------------------
# 离线可测的纯函数
# ---------------------------------------------------------------------------
def validate_target_db_name(target_db: str) -> str:
    if not isinstance(target_db, str) or not target_db:
        raise GuardError('目标库名不能为空')
    if not DB_NAME_RE.match(target_db):
        raise GuardError(f'目标库名不合法（只允许字母/数字/下划线，1-64 字符）: {target_db!r}')
    if target_db.lower() in SYSTEM_DBS:
        raise GuardError(f'拒绝恢复到系统库: {target_db}')
    return target_db


def check_mysql_restore_target(source_db: str, target_db: str,
                                allow_same_db: bool = False,
                                meta_source_db: str | None = None) -> dict:
    """MySQL 恢复目标库护栏（纯函数，不连接数据库）。

    返回 {'same_as_source': bool, 'same_as_meta_source': bool}；违反护栏抛 GuardError。
    """
    validate_target_db_name(target_db)
    if not source_db:
        raise GuardError('必须显式提供 --source-db（用于同名生产库保护）')
    same_src = target_db.lower() == str(source_db).lower()
    same_meta = bool(meta_source_db) and target_db.lower() == str(meta_source_db).lower()
    if (same_src or same_meta) and not allow_same_db:
        culprit = source_db if same_src else meta_source_db
        raise GuardError(
            f'拒绝恢复到与源库同名的数据库 {target_db}（源库={culprit}）；'
            f'如确认要在原库回滚，请显式追加 --allow-same-db --recreate')
    return {'same_as_source': same_src, 'same_as_meta_source': same_meta}


def compare_table_counts(expected: dict | None, actual: dict) -> dict:
    """逐表行数对比。expected=None 表示无参照，只报告实测值。"""
    actual = actual or {}
    rows = []
    if expected is None:
        for name in sorted(actual):
            rows.append({'table': name, 'expected_rows': None, 'restored_rows': int(actual[name]),
                         'rows_match': None, 'status': 'unverified', 'match': True})
        return {'verified': False, 'ok': True, 'rows': rows, 'missing_tables': [],
                'extra_tables': [], 'mismatched_tables': []}
    expected = expected or {}
    missing, extra, mismatched = [], [], []
    for name in sorted(set(expected) | set(actual)):
        exp = expected.get(name)
        act = actual.get(name)
        if name not in actual:
            missing.append(name)
            rows.append({'table': name, 'expected_rows': int(exp), 'restored_rows': None,
                         'rows_match': False, 'status': 'missing', 'match': False})
            continue
        if name not in expected:
            extra.append(name)
            rows.append({'table': name, 'expected_rows': None, 'restored_rows': int(act),
                         'rows_match': None, 'status': 'extra', 'match': False})
            continue
        exp_i, act_i = int(exp), int(act)
        match = exp_i == act_i
        if not match:
            mismatched.append(name)
        rows.append({'table': name, 'expected_rows': exp_i, 'restored_rows': act_i,
                     'rows_match': match, 'status': 'ok' if match else 'row_mismatch',
                     'match': match})
    return {'verified': True, 'ok': not missing and not extra and not mismatched,
            'rows': rows, 'missing_tables': missing, 'extra_tables': extra,
            'mismatched_tables': mismatched}


def compare_mysql_metadata(expected: dict | None, actual: dict) -> dict:
    """逐表对比 MySQL 元数据：类型、行数、内容摘要。"""
    actual = actual or {}
    if expected is None:
        rows = []
        for name in sorted(actual):
            item = actual[name]
            rows.append({
                'table': name, 'type': item.get('type'), 'expected_type': None,
                'expected_rows': None, 'restored_rows': item.get('rows'),
                'expected_content_digest': None, 'restored_content_digest': item.get('content_digest'),
                'rows_match': None, 'digest_match': None,
                'status': 'unverified', 'match': True,
            })
        return {'verified': False, 'ok': True, 'rows': rows, 'missing_tables': [],
                'extra_tables': [], 'mismatched_tables': []}
    expected = expected or {}
    missing, extra, mismatched = [], [], []
    rows = []
    for name in sorted(set(expected) | set(actual)):
        exp = expected.get(name)
        act = actual.get(name)
        if name not in actual:
            missing.append(name)
            rows.append({'table': name, 'type': None, 'expected_type': exp.get('type'),
                         'expected_rows': exp.get('rows'), 'restored_rows': None,
                         'expected_content_digest': exp.get('content_digest'),
                         'restored_content_digest': None,
                         'rows_match': False, 'digest_match': False,
                         'status': 'missing', 'match': False})
            continue
        if name not in expected:
            extra.append(name)
            rows.append({'table': name, 'type': act.get('type'), 'expected_type': None,
                         'expected_rows': None, 'restored_rows': act.get('rows'),
                         'expected_content_digest': None,
                         'restored_content_digest': act.get('content_digest'),
                         'rows_match': None, 'digest_match': None,
                         'status': 'extra', 'match': False})
            continue
        type_match = exp.get('type') == act.get('type')
        rows_match = exp.get('rows') == act.get('rows')
        exp_digest = exp.get('content_digest')
        act_digest = act.get('content_digest')
        if exp_digest:
            digest_match = bool(act_digest) and exp_digest == act_digest
        else:
            digest_match = None
        match = bool(type_match and rows_match and digest_match is not False)
        if match:
            status = 'ok'
        else:
            mismatched.append(name)
            if not type_match:
                status = 'type_mismatch'
            elif not rows_match:
                status = 'row_mismatch'
            else:
                status = 'digest_mismatch'
        rows.append({'table': name, 'type': act.get('type'), 'expected_type': exp.get('type'),
                     'expected_rows': exp.get('rows'), 'restored_rows': act.get('rows'),
                     'expected_content_digest': exp_digest,
                     'restored_content_digest': act_digest,
                     'rows_match': rows_match, 'digest_match': digest_match,
                     'status': status, 'match': match})
    return {'verified': True, 'ok': not missing and not extra and not mismatched,
            'rows': rows, 'missing_tables': missing, 'extra_tables': extra,
            'mismatched_tables': mismatched}


# ---------------------------------------------------------------------------
# SQLite 备份 / 恢复
# ---------------------------------------------------------------------------
def sqlite_integrity_check(conn: sqlite3.Connection) -> dict:
    rows = conn.execute('PRAGMA integrity_check').fetchall()
    messages = [str(r[0]) for r in rows]
    return {'ok': messages == ['ok'], 'messages': messages[:50]}


def sqlite_table_counts(conn: sqlite3.Connection) -> dict:
    names = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()]
    counts = {}
    for name in names:
        row = conn.execute(f'SELECT COUNT(*) FROM {_sqlite_quote_ident(name)}').fetchone()
        counts[name] = int(row[0])
    return counts


def default_protected_sqlite_paths() -> list:
    paths = [REPO_STATE_DB]
    state_db = _defaults()['state_db']
    if state_db:
        paths.append(state_db)
    return paths


def backup_sqlite(source: str, output: str, meta_out: str | None = None,
                  overwrite: bool = False) -> dict:
    source_abs = os.path.abspath(source)
    output_abs = os.path.abspath(output)
    if not os.path.isfile(source_abs):
        raise BackupError(f'SQLite 源文件不存在: {source_abs}')
    if same_path(source_abs, output_abs):
        raise GuardError('备份输出路径不能与源库相同')
    if os.path.exists(output_abs) and not overwrite:
        raise GuardError(f'备份输出文件已存在: {output_abs}（使用 --overwrite 覆盖）')
    _ensure_parent(output_abs)

    started_at = now_iso()
    t0 = time.perf_counter()
    stage = f'{output_abs}.tmp.{os.getpid()}'
    _remove_quiet(stage)
    try:
        src_conn = sqlite3.connect(_sqlite_ro_uri(source_abs), uri=True, timeout=30)
        try:
            dst_conn = sqlite3.connect(stage)
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
        finally:
            src_conn.close()

        check_conn = sqlite3.connect(_sqlite_ro_uri(stage), uri=True, timeout=30)
        try:
            integrity = sqlite_integrity_check(check_conn)
            counts = sqlite_table_counts(check_conn)
        finally:
            check_conn.close()
        if not integrity['ok']:
            raise BackupError(f'SQLite 备份文件 integrity_check 失败: {integrity["messages"]}')
        os.replace(stage, output_abs)
    except sqlite3.Error as e:
        raise BackupError(f'SQLite 备份失败: {e}') from e
    finally:
        _remove_quiet(stage)

    info = file_info(output_abs)
    duration = round(time.perf_counter() - t0, 3)
    summary = {
        'schema': SCHEMA_BACKUP_SQLITE,
        'kind': 'sqlite_backup',
        'ok': True,
        'created_at': started_at,
        'source': source_abs,
        'source_size_bytes': os.path.getsize(source_abs),
        'backup_file': {'path': info['path'], 'name': info['name'],
                        'size_bytes': info['size_bytes'], 'sha256': info['sha256']},
        'tables': counts,
        'table_count': len(counts),
        'rows_total': int(sum(counts.values())),
        'integrity_check': integrity['messages'],
        'sqlite_version': sqlite3.sqlite_version,
        'method': 'sqlite3.Connection.backup (source mode=ro)',
        'duration_seconds': duration,
    }
    meta_path = os.path.abspath(meta_out) if meta_out else sidecar_meta_path(output_abs)
    _write_json(meta_path, summary)
    summary['meta_path'] = meta_path
    return summary


def restore_sqlite(backup: str, target: str, meta_path: str | None = None,
                   overwrite: bool = False, allow_prod_overwrite: bool = False,
                   protected_paths: list | None = None) -> dict:
    backup_abs = os.path.abspath(backup)
    target_abs = os.path.abspath(target)
    if not os.path.isfile(backup_abs):
        raise BackupError(f'备份文件不存在: {backup_abs}')
    if os.path.getsize(backup_abs) <= 0:
        raise BackupError(f'备份文件为空: {backup_abs}')
    if same_path(backup_abs, target_abs):
        raise GuardError('恢复目标路径不能与备份文件相同')

    protected = [os.path.abspath(p) for p in (protected_paths if protected_paths is not None
                                              else default_protected_sqlite_paths()) if p]
    if any(same_path(target_abs, p) for p in protected) and not allow_prod_overwrite:
        raise GuardError(
            f'拒绝覆盖生产状态库路径: {target_abs}；如确认停止服务后在原路径回滚，'
            f'请显式追加 --allow-overwrite-prod（并可配合 --overwrite）')
    target_existed = os.path.exists(target_abs)
    if target_existed and not overwrite:
        raise GuardError(f'目标文件已存在: {target_abs}（使用 --overwrite 覆盖）')
    if os.path.isdir(target_abs):
        raise GuardError(f'恢复目标不能是目录: {target_abs}')

    meta_used = os.path.abspath(meta_path) if meta_path else sidecar_meta_path(backup_abs)
    meta = None
    if os.path.isfile(meta_used):
        try:
            meta = _read_json(meta_used)
        except (OSError, ValueError) as e:
            raise BackupError(f'读取备份元数据失败 {meta_used}: {e}') from e
        if not isinstance(meta, dict):
            raise BackupError(f'备份元数据格式非法: {meta_used}')
    else:
        meta_used = None

    backup_info = file_info(backup_abs)
    sha_verified = None
    expected_counts = None
    if meta is not None:
        exp_sha = (meta.get('backup_file') or {}).get('sha256')
        if exp_sha:
            if exp_sha.lower() != backup_info['sha256'].lower():
                raise BackupError(
                    f'备份文件 sha256 校验失败: 实际 {backup_info["sha256"]} != 元数据 {exp_sha}')
            sha_verified = True
        if isinstance(meta.get('tables'), dict):
            expected_counts = {str(k): int(v) for k, v in meta['tables'].items()}

    _ensure_parent(target_abs)
    started_at = now_iso()
    t0 = time.perf_counter()
    stage = f'{target_abs}.restore_tmp.{os.getpid()}'
    _remove_quiet(stage)
    integrity_ok = False
    counts_verified = None
    try:
        try:
            src_conn = sqlite3.connect(_sqlite_ro_uri(backup_abs), uri=True, timeout=30)
            try:
                dst_conn = sqlite3.connect(stage)
                try:
                    src_conn.backup(dst_conn)
                finally:
                    dst_conn.close()
            finally:
                src_conn.close()
            chk = sqlite3.connect(_sqlite_ro_uri(stage), uri=True, timeout=30)
            try:
                integrity = sqlite_integrity_check(chk)
                actual_counts = sqlite_table_counts(chk)
            finally:
                chk.close()
        except sqlite3.Error as e:
            raise BackupError(f'SQLite 恢复/校验失败: {e}') from e
        integrity_ok = integrity['ok']
        comparison = compare_table_counts(expected_counts, actual_counts)
        counts_verified = comparison['verified']
        ok = bool(integrity_ok and comparison['ok'])
        target_updated = False
        if ok:
            os.replace(stage, target_abs)
            target_updated = True
        result = {
            'schema': SCHEMA_RESTORE_SQLITE,
            'kind': 'sqlite_restore',
            'ok': ok,
            'created_at': started_at,
            'backup_file': {'path': backup_info['path'], 'name': backup_info['name'],
                            'size_bytes': backup_info['size_bytes'], 'sha256': backup_info['sha256']},
            'sha256_verified': sha_verified,
            'meta_path': meta_used,
            'target': target_abs,
            'target_existed': target_existed,
            'target_updated': target_updated,
            'integrity_check': integrity['messages'],
            'counts_verified': counts_verified,
            'tables_expected': len(expected_counts) if expected_counts is not None else None,
            'tables_restored': len(actual_counts),
            'rows_expected_total': int(sum(expected_counts.values())) if expected_counts is not None else None,
            'rows_restored_total': int(sum(actual_counts.values())),
            'missing_tables': comparison['missing_tables'],
            'extra_tables': comparison['extra_tables'],
            'mismatched_tables': comparison['mismatched_tables'],
            'table_verification': comparison['rows'],
            'restored_sha256': sha256_file(target_abs) if target_updated else None,
            'duration_seconds': round(time.perf_counter() - t0, 3),
        }
        return result
    finally:
        _remove_quiet(stage)


# ---------------------------------------------------------------------------
# MySQL 备份 / 恢复
# ---------------------------------------------------------------------------
def find_mysql_client(name: str, explicit: str | None = None) -> str | None:
    """查找 mysql / mysqldump 可执行文件：显式路径 > PATH > Program Files 下的 MySQL Server。"""
    if explicit:
        if os.path.isfile(explicit):
            return os.path.abspath(explicit)
        found = shutil.which(explicit)
        if found:
            return found
        raise BackupError(f'指定的 {name} 可执行文件不存在: {explicit}')
    found = shutil.which(name)
    if found:
        return found
    patterns = [
        f'C:/Program Files/MySQL/MySQL Server */bin/{name}.exe',
        f'C:/Program Files/MySQL/MySQL Server */bin/{name}',
        f'/usr/bin/{name}',
        f'/usr/local/bin/{name}',
    ]
    matches = []
    for pat in patterns:
        matches.extend(glob.glob(pat))
    if matches:
        return sorted(set(matches))[-1]
    return None


def build_client_env(password: str | None, base: dict | None = None) -> dict:
    env = dict(base if base is not None else os.environ)
    if password:
        env['MYSQL_PWD'] = str(password)
    else:
        env.pop('MYSQL_PWD', None)
    return env


def build_mysqldump_command(mysqldump: str, host: str, port: int, user: str,
                            database: str) -> list:
    return [
        mysqldump,
        f'--host={host}',
        f'--port={int(port)}',
        f'--user={user}',
        '--default-character-set=utf8mb4',
        '--single-transaction',
        '--quick',
        '--hex-blob',
        '--triggers',
        '--no-tablespaces',
        '--skip-column-statistics',
        '--set-gtid-purged=OFF',
        database,
    ]


def build_mysql_import_command(mysql_client: str, host: str, port: int, user: str,
                               target_db: str) -> list:
    return [
        mysql_client,
        f'--host={host}',
        f'--port={int(port)}',
        f'--user={user}',
        '--default-character-set=utf8mb4',
        target_db,
    ]


def _tool_version(exe: str | None) -> str:
    if not exe:
        return ''
    try:
        proc = subprocess.run([exe, '--version'], stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=15)
        return proc.stdout.decode('utf-8', 'replace').strip().splitlines()[0][:200]
    except Exception:
        return ''


def _decode(data) -> str:
    if not data:
        return ''
    if isinstance(data, bytes):
        return data.decode('utf-8', 'replace')
    return str(data)


def mysql_connect(host: str, port: int, user: str, password: str,
                  database: str | None = None, timeout: int = 180):
    try:
        import pymysql
    except ImportError as e:
        raise BackupError('缺少 pymysql 依赖，无法连接 MySQL') from e
    kwargs = {
        'host': host,
        'port': int(port),
        'user': user,
        'password': password or '',
        'charset': 'utf8mb4',
        'autocommit': False,
        'connect_timeout': 10,
        'read_timeout': max(30, int(timeout)),
        'write_timeout': max(30, int(timeout)),
    }
    if database:
        kwargs['database'] = database
    try:
        return pymysql.connect(**kwargs)
    except Exception as e:
        raise BackupError(f'MySQL 连接失败 ({host}:{port}, database={database}): {e}') from e


def _digest_update(h, v) -> None:
    if v is None:
        h.update(b'N;')
    elif isinstance(v, bool):
        h.update(b'I:1;' if v else b'I:0;')
    elif isinstance(v, int):
        h.update(b'I:')
        h.update(str(v).encode('ascii'))
        h.update(b';')
    elif isinstance(v, Decimal):
        h.update(b'D:')
        h.update(str(v).encode('ascii'))
        h.update(b';')
    elif isinstance(v, float):
        h.update(b'F:')
        h.update(struct.pack('>d', 0.0 if math.isnan(v) else v))
        h.update(b';')
    elif isinstance(v, (bytes, bytearray, memoryview)):
        b = bytes(v)
        h.update(b'B:')
        h.update(str(len(b)).encode('ascii'))
        h.update(b':')
        h.update(b)
        h.update(b';')
    elif isinstance(v, datetime):
        s = v.isoformat(sep=' ').encode('ascii')
        h.update(b'T:')
        h.update(str(len(s)).encode('ascii'))
        h.update(b':')
        h.update(s)
        h.update(b';')
    elif isinstance(v, date):
        _digest_update(h, str(v))
    elif isinstance(v, dt_time):
        _digest_update(h, v.isoformat())
    elif isinstance(v, timedelta):
        _digest_update(h, _format_timedelta(v))
    else:
        b = str(v).encode('utf-8')
        h.update(b'S:')
        h.update(str(len(b)).encode('ascii'))
        h.update(b':')
        h.update(b)
        h.update(b';')


def _format_timedelta(td: timedelta) -> str:
    total_us = (td.days * 86400 + td.seconds) * 1_000_000 + td.microseconds
    sign = '-' if total_us < 0 else ''
    total_us = abs(total_us)
    secs, us = divmod(total_us, 1_000_000)
    hours, rem = divmod(secs, 3600)
    minutes, seconds = divmod(rem, 60)
    out = f'{hours:02d}:{minutes:02d}:{seconds:02d}'
    if us:
        out += f'.{us:06d}'
    return sign + out


def mysql_table_metadata(conn, database: str, table: str, digest: bool = True) -> dict:
    """单表行数 + 行序无关内容摘要（同一连接/事务内读取，保证一致性）。"""
    import pymysql
    ident = f'{_mysql_quote_ident(database)}.{_mysql_quote_ident(table)}'
    if not digest:
        cur = conn.cursor()
        try:
            cur.execute(f'SELECT COUNT(*) FROM {ident}')
            return {'rows': int(cur.fetchone()[0]), 'content_digest': None}
        finally:
            cur.close()
    cur = conn.cursor(pymysql.cursors.SSCursor)
    acc = 0
    n = 0
    try:
        cur.execute(f'SELECT * FROM {ident}')
        while True:
            rows = cur.fetchmany(2000)
            if not rows:
                break
            for row in rows:
                h = hashlib.sha256()
                for v in row:
                    _digest_update(h, v)
                acc ^= int.from_bytes(h.digest(), 'big')
                n += 1
    finally:
        cur.close()
    payload = f'chatbi-table-digest-v1|{n}|{acc:064x}'.encode('ascii')
    return {'rows': n, 'content_digest': hashlib.sha256(payload).hexdigest()}


def mysql_collect_metadata(conn, database: str, digest: bool = True) -> dict:
    cur = conn.cursor()
    try:
        cur.execute(
            'SELECT DEFAULT_CHARACTER_SET_NAME, DEFAULT_COLLATION_NAME '
            'FROM information_schema.SCHEMATA WHERE SCHEMA_NAME=%s', (database,))
        schema_row = cur.fetchone()
        if not schema_row:
            raise BackupError(f'MySQL 库不存在: {database}')
        charset, collation = schema_row[0], schema_row[1]
        cur.execute(
            'SELECT TABLE_NAME, TABLE_TYPE FROM information_schema.TABLES '
            'WHERE TABLE_SCHEMA=%s ORDER BY TABLE_NAME', (database,))
        entries = [(r[0], 'VIEW' if str(r[1]).upper() == 'VIEW' else 'BASE TABLE')
                   for r in cur.fetchall()]
        cur.execute('SELECT VERSION()')
        server_version = str(cur.fetchone()[0])
    finally:
        cur.close()
    tables = {}
    for name, ttype in entries:
        meta = mysql_table_metadata(conn, database, name, digest=digest)
        tables[name] = {'type': ttype, 'rows': meta['rows'],
                        'content_digest': meta['content_digest']}
    return {
        'database_charset': charset,
        'database_collation': collation,
        'server_version': server_version,
        'tables': tables,
    }


def _sql_quote(value: str) -> str:
    escaped = (value.replace('\\', '\\\\').replace("'", "\\'").replace('\x00', '\\0')
               .replace('\n', '\\n').replace('\r', '\\r').replace('\x1a', '\\Z')
               .replace('"', '\\"'))
    return "'" + escaped + "'"


def sql_literal(v) -> str:
    """把 Python 值转成 MySQL INSERT 字面量（供 pymysql 导出回退路径使用）。"""
    if v is None:
        return 'NULL'
    if isinstance(v, bool):
        return '1' if v else '0'
    if isinstance(v, int):
        return str(v)
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return 'NULL'
        return repr(v)
    if isinstance(v, (bytes, bytearray, memoryview)):
        b = bytes(v)
        return '0x' + b.hex() if b else "''"
    if isinstance(v, datetime):
        text = v.strftime('%Y-%m-%d %H:%M:%S')
        if v.microsecond:
            text += f'.{v.microsecond:06d}'
        return _sql_quote(text)
    if isinstance(v, date):
        return _sql_quote(v.strftime('%Y-%m-%d'))
    if isinstance(v, dt_time):
        text = v.strftime('%H:%M:%S')
        if v.microsecond:
            text += f'.{v.microsecond:06d}'
        return _sql_quote(text)
    if isinstance(v, timedelta):
        return _sql_quote(_format_timedelta(v))
    return _sql_quote(str(v))


def order_views_by_dependency(views: list, definitions: dict) -> list:
    """按视图依赖排序（被依赖的视图先建）；按 `view` 在 VIEW_DEFINITION 中出现判定依赖。"""
    remaining = set(views)
    deps = {}
    for v in views:
        definition = definitions.get(v) or ''
        deps[v] = {other for other in views if other != v and f'`{other}`' in definition}
    ordered = []
    while remaining:
        ready = sorted(v for v in remaining if not (deps[v] & remaining))
        if not ready:
            # 循环依赖/无法判定时按名称兜底，避免死循环
            ready = sorted(remaining)
        ordered.extend(ready)
        remaining -= set(ready)
    return ordered


def dump_mysql_python(conn, database: str, fp) -> None:
    """pymysql 回退导出：结构（表+视图）+ 数据；不依赖 mysqldump。"""
    import pymysql
    cur = conn.cursor()
    try:
        cur.execute(
            'SELECT TABLE_NAME, TABLE_TYPE FROM information_schema.TABLES '
            'WHERE TABLE_SCHEMA=%s ORDER BY TABLE_NAME', (database,))
        entries = [(r[0], 'VIEW' if str(r[1]).upper() == 'VIEW' else 'BASE TABLE')
                   for r in cur.fetchall()]
    finally:
        cur.close()
    base_tables = [n for n, t in entries if t == 'BASE TABLE']
    views = [n for n, t in entries if t == 'VIEW']

    fp.write('-- CHATBI MySQL logical backup (pymysql fallback)\n')
    fp.write(f'-- Database: {database}\n')
    fp.write(f'-- Created: {now_iso()}\n')
    fp.write('SET NAMES utf8mb4;\n')
    fp.write('SET FOREIGN_KEY_CHECKS=0;\n')
    fp.write('SET UNIQUE_CHECKS=0;\n')
    fp.write("SET SQL_MODE='NO_AUTO_VALUE_ON_ZERO';\n\n")

    for table in base_tables:
        cur = conn.cursor()
        try:
            cur.execute(f'SHOW CREATE TABLE {_mysql_quote_ident(database)}.{_mysql_quote_ident(table)}')
            row = cur.fetchone()
            ddl = row[1] if row and len(row) > 1 else ''
        finally:
            cur.close()
        if not ddl:
            raise BackupError(f'无法读取表结构: {database}.{table}')
        fp.write(f'-- Table structure for `{table}`\n')
        fp.write(f'DROP TABLE IF EXISTS {_mysql_quote_ident(table)};\n')
        fp.write(ddl + ';\n\n')

        stream = conn.cursor(pymysql.cursors.SSCursor)
        try:
            stream.execute(f'SELECT * FROM {_mysql_quote_ident(database)}.{_mysql_quote_ident(table)}')
            cols = [d[0] for d in (stream.description or [])]
            if not cols:
                continue
            col_sql = '(' + ','.join(_mysql_quote_ident(c) for c in cols) + ')'
            while True:
                rows = stream.fetchmany(200)
                if not rows:
                    break
                values = ['(' + ','.join(sql_literal(v) for v in row) + ')' for row in rows]
                fp.write(f'INSERT INTO {_mysql_quote_ident(table)} {col_sql} VALUES\n')
                fp.write(',\n'.join(values))
                fp.write(';\n')
        finally:
            stream.close()
        fp.write('\n')

    view_defs = {}
    if views:
        vcur = conn.cursor()
        try:
            vcur.execute('SELECT TABLE_NAME, VIEW_DEFINITION FROM information_schema.VIEWS '
                         'WHERE TABLE_SCHEMA=%s', (database,))
            for name, definition in vcur.fetchall():
                view_defs[name] = definition or ''
        finally:
            vcur.close()
    for view in order_views_by_dependency(views, view_defs):
        cur = conn.cursor()
        try:
            cur.execute(f'SHOW CREATE VIEW {_mysql_quote_ident(database)}.{_mysql_quote_ident(view)}')
            row = cur.fetchone()
            ddl = row[1] if row and len(row) > 1 else ''
        finally:
            cur.close()
        if not ddl:
            raise BackupError(f'无法读取视图结构: {database}.{view}')
        # 去掉 DEFINER（避免目标环境缺少原账号）和源库限定（避免视图跨库指向生产库）
        ddl = re.sub(r'DEFINER=`[^`]*`@`[^`]*`\s*', '', ddl)
        ddl = ddl.replace(f'`{database}`.', '')
        fp.write(f'-- View structure for `{view}`\n')
        fp.write(f'DROP VIEW IF EXISTS {_mysql_quote_ident(view)};\n')
        fp.write(ddl + ';\n\n')

    fp.write('SET UNIQUE_CHECKS=1;\n')
    fp.write('SET FOREIGN_KEY_CHECKS=1;\n')


def backup_mysql(*, source_db: str | None = None, output: str, host: str = '127.0.0.1',
                 port: int = 3306, user: str = 'root', password: str = '',
                 method: str = 'auto', mysqldump_path: str | None = None,
                 meta_out: str | None = None, overwrite: bool = False,
                 digest: bool = True, timeout: int = 1800) -> dict:
    db = source_db or _defaults()['db'].get('database') or 'finance_chatbi'
    if not DB_NAME_RE.match(db):
        raise GuardError(f'源库名不合法: {db!r}')
    output_abs = os.path.abspath(output)
    if os.path.exists(output_abs) and not overwrite:
        raise GuardError(f'备份输出文件已存在: {output_abs}（使用 --overwrite 覆盖）')
    _ensure_parent(output_abs)

    started_at = now_iso()
    t0 = time.perf_counter()
    conn = mysql_connect(host, port, user, password, database=db, timeout=timeout)
    stage = f'{output_abs}.tmp.{os.getpid()}'
    _remove_quiet(stage)
    try:
        cur = conn.cursor()
        cur.execute('SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ')
        cur.execute('START TRANSACTION WITH CONSISTENT SNAPSHOT')
        cur.close()
        meta = mysql_collect_metadata(conn, db, digest=digest)

        chosen = method
        mysqldump = None
        if method in ('auto', 'mysqldump'):
            mysqldump = find_mysql_client('mysqldump',
                                          mysqldump_path if method == 'mysqldump' else None)
            if mysqldump:
                chosen = 'mysqldump'
            elif method == 'mysqldump':
                raise BackupError('未找到 mysqldump 可执行文件；请用 --mysqldump 指定路径或使用 --method python')
            else:
                chosen = 'python'
        if chosen == 'mysqldump':
            cmd = build_mysqldump_command(mysqldump, host, port, user, db)
            env = build_client_env(password)
            with open(stage, 'wb') as f:
                proc = subprocess.run(cmd, stdout=f, stderr=subprocess.PIPE,
                                      env=env, timeout=timeout)
            stderr_text = _decode(proc.stderr).strip()
            if proc.returncode != 0:
                raise BackupError(
                    f'mysqldump 失败（exit={proc.returncode}）: {stderr_text[-800:]}')
            tool = _tool_version(mysqldump) or 'mysqldump'
        else:
            with open(stage, 'w', encoding='utf-8', newline='\n') as f:
                dump_mysql_python(conn, db, f)
            stderr_text = ''
            try:
                import pymysql
                tool = f'python-pymysql {getattr(pymysql, "__version__", "")}'.strip()
            except Exception:
                tool = 'python-pymysql'
        conn.commit()
        if os.path.getsize(stage) <= 0:
            raise BackupError('备份文件为空（0 字节）')
        os.replace(stage, output_abs)
    except subprocess.TimeoutExpired as e:
        raise BackupError(f'MySQL 备份超时（>{timeout}s）') from e
    finally:
        _remove_quiet(stage)
        try:
            conn.close()
        except Exception:
            pass

    info = file_info(output_abs)
    tables = meta['tables']
    totals = {
        'tables': sum(1 for v in tables.values() if v['type'] == 'BASE TABLE'),
        'views': sum(1 for v in tables.values() if v['type'] == 'VIEW'),
        'rows': int(sum(int(v['rows']) for v in tables.values())),
    }
    duration = round(time.perf_counter() - t0, 3)
    summary = {
        'schema': SCHEMA_BACKUP_MYSQL,
        'kind': 'mysql_backup',
        'ok': True,
        'created_at': started_at,
        'source_db': db,
        'host': host,
        'port': int(port),
        'method': chosen,
        'tool': tool,
        'server_version': meta['server_version'],
        'database_charset': meta['database_charset'],
        'database_collation': meta['database_collation'],
        'backup_file': {'path': info['path'], 'name': info['name'],
                        'size_bytes': info['size_bytes'], 'sha256': info['sha256']},
        'tables': tables,
        'totals': totals,
        'digest_enabled': bool(digest),
        'duration_seconds': duration,
        'stderr': stderr_text[-800:] if stderr_text else '',
    }
    meta_path = os.path.abspath(meta_out) if meta_out else sidecar_meta_path(output_abs)
    _write_json(meta_path, summary)
    summary['meta_path'] = meta_path
    return summary


def _iter_sql_statements(text: str):
    """按分号切分 SQL 文本，正确处理引号、反引号、行注释与 DELIMITER。"""
    delimiter = ';'
    buf = []
    i = 0
    n = len(text)
    in_single = in_double = in_backtick = False
    line_comment = False
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ''
        if line_comment:
            if ch == '\n':
                line_comment = False
                buf.append(ch)
            i += 1
            continue
        if not (in_single or in_double or in_backtick):
            # DELIMITER 指令只在行首生效
            if (ch in 'Dd' and (i == 0 or text[i - 1] == '\n')
                    and text[i:i + 10].upper() == 'DELIMITER '):
                stmt = ''.join(buf).strip()
                if stmt:
                    yield stmt
                buf = []
                j = i + 10
                while j < n and text[j] in ' \t':
                    j += 1
                k = j
                while k < n and text[k] not in '\r\n':
                    k += 1
                delimiter = text[j:k].strip() or ';'
                i = k
                continue
            if ch in '-' and nxt == '-' and (i + 2 >= n or text[i + 2] in ' \t\r\n'):
                line_comment = True
                i += 2
                continue
            if ch == '#':
                line_comment = True
                i += 1
                continue
            if ch == delimiter[0] and text.startswith(delimiter, i):
                stmt = ''.join(buf).strip()
                if stmt:
                    yield stmt
                buf = []
                i += len(delimiter)
                continue
        if ch == '\\' and (in_single or in_double) and nxt:
            buf.append(ch)
            buf.append(nxt)
            i += 2
            continue
        if ch == "'" and not (in_double or in_backtick):
            in_single = not in_single
        elif ch == '"' and not (in_single or in_backtick):
            in_double = not in_double
        elif ch == '`' and not (in_single or in_double):
            in_backtick = not in_backtick
        buf.append(ch)
        i += 1
    stmt = ''.join(buf).strip()
    if stmt:
        yield stmt


def import_mysql_python(conn, dump_path: str, timeout: int = 1800) -> int:
    """pymysql 逐语句导入（回退路径）；返回执行语句数。"""
    with open(dump_path, encoding='utf-8') as f:
        text = f.read()
    count = 0
    for stmt in _iter_sql_statements(text):
        if not stmt or stmt in (';',):
            continue
        cur = conn.cursor()
        try:
            # 不传 args，避免 pymysql 把 DDL/注释里的 % 当作格式化占位符
            cur.execute(stmt)
        except Exception as e:
            snippet = re.sub(r'\s+', ' ', stmt)[:160]
            raise BackupError(f'pymysql 导入失败（第 {count + 1} 条语句）: {e} | {snippet}') from e
        finally:
            cur.close()
        count += 1
    return count


def restore_mysql(*, backup: str, target_db: str, source_db: str, host: str = '127.0.0.1',
                  port: int = 3306, user: str = 'root', password: str = '',
                  allow_same_db: bool = False, recreate: bool = False,
                  meta_path: str | None = None, method: str = 'auto',
                  mysql_client: str | None = None, timeout: int = 1800) -> dict:
    # 1) 先做目标库名与同名生产库护栏（不连接数据库，失败时不读取/修改任何库）
    target_guard = check_mysql_restore_target(source_db, target_db, allow_same_db=allow_same_db)
    restoring_source_itself = bool(target_guard['same_as_source'] or target_guard['same_as_meta_source'])

    backup_abs = os.path.abspath(backup)
    if not os.path.isfile(backup_abs):
        raise BackupError(f'备份文件不存在: {backup_abs}')
    if os.path.getsize(backup_abs) <= 0:
        raise BackupError(f'备份文件为空: {backup_abs}')

    # 2) 读取 sidecar 元数据，二次校验内嵌源库名 + sha256
    meta_used = os.path.abspath(meta_path) if meta_path else sidecar_meta_path(backup_abs)
    meta = None
    if os.path.isfile(meta_used):
        try:
            meta = _read_json(meta_used)
        except (OSError, ValueError) as e:
            raise BackupError(f'读取备份元数据失败 {meta_used}: {e}') from e
        if isinstance(meta, dict) and meta.get('kind') == 'mysql_backup':
            # 复用同名护栏：元数据里的源库名也不能在未授权时被覆盖
            check_mysql_restore_target(source_db, target_db, allow_same_db=allow_same_db,
                                       meta_source_db=meta.get('source_db'))
    else:
        meta_used = None
    if meta is not None and not isinstance(meta, dict):
        raise BackupError(f'备份元数据格式非法: {meta_used}')

    started_at = now_iso()
    t0 = time.perf_counter()
    backup_info = file_info(backup_abs)
    sha_verified = None
    if meta is not None:
        exp_sha = (meta.get('backup_file') or {}).get('sha256')
        if exp_sha:
            if exp_sha.lower() != backup_info['sha256'].lower():
                raise BackupError(
                    f'备份文件 sha256 校验失败: 实际 {backup_info["sha256"]} != 元数据 {exp_sha}')
            sha_verified = True

    # 3) 建目标库（已存在时默认拒绝；--recreate 才会 DROP 后重建）
    admin_conn = mysql_connect(host, port, user, password, database=None, timeout=timeout)
    recreated = False
    try:
        cur = admin_conn.cursor()
        try:
            cur.execute('SELECT SCHEMA_NAME FROM information_schema.SCHEMATA WHERE SCHEMA_NAME=%s',
                        (target_db,))
            exists = cur.fetchone() is not None
            if exists and not recreate:
                raise GuardError(
                    f'目标库 {target_db} 已存在；为避免覆盖已有数据，需显式追加 --recreate'
                    f'（将 DROP DATABASE 后按备份重建）')
            if exists and recreate:
                cur.execute(f'DROP DATABASE {_mysql_quote_ident(target_db)}')
                recreated = True
            charset = str((meta or {}).get('database_charset') or 'utf8mb4')
            collation = str((meta or {}).get('database_collation') or 'utf8mb4_unicode_ci')
            if not CHARSET_RE.match(charset):
                charset = 'utf8mb4'
            if not CHARSET_RE.match(collation):
                collation = 'utf8mb4_unicode_ci'
            cur.execute(f'CREATE DATABASE {_mysql_quote_ident(target_db)} '
                        f'CHARACTER SET {charset} COLLATE {collation}')
        finally:
            cur.close()
    finally:
        try:
            admin_conn.close()
        except Exception:
            pass

    # 4) 导入
    chosen = method
    if method in ('auto', 'mysql'):
        client = find_mysql_client('mysql', mysql_client if method == 'mysql' else None)
        if client:
            chosen = 'mysql'
        elif method == 'mysql':
            raise BackupError('未找到 mysql 客户端；请用 --mysql-client 指定路径或使用 --method python')
        else:
            chosen = 'python'
    if chosen == 'mysql':
        cmd = build_mysql_import_command(client, host, port, user, target_db)
        env = build_client_env(password)
        with open(backup_abs, 'rb') as f:
            proc = subprocess.run(cmd, stdin=f, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, env=env, timeout=timeout)
        if proc.returncode != 0:
            err = _decode(proc.stderr).strip()
            # 清理刚建好的空/半成品目标库，避免留下脏库；若是在源库原地回滚则保留现场
            if not restoring_source_itself:
                _drop_database_quiet(host, port, user, password, target_db, timeout=timeout)
            raise BackupError(f'mysql 导入失败（exit={proc.returncode}）: {err[-800:]}')
        import_stdout = _decode(proc.stdout).strip()[-500:]
    else:
        conn = mysql_connect(host, port, user, password, database=target_db, timeout=timeout)
        try:
            conn.autocommit(True)
            import_mysql_python(conn, backup_abs, timeout=timeout)
        except Exception as e:
            try:
                conn.close()
            except Exception:
                pass
            if not restoring_source_itself:
                _drop_database_quiet(host, port, user, password, target_db, timeout=timeout)
            if isinstance(e, BackupError):
                raise
            raise BackupError(f'pymysql 导入失败: {e}') from e
        finally:
            try:
                conn.close()
            except Exception:
                pass
        import_stdout = ''

    # 5) 恢复后逐表校验（行数 + 内容摘要）
    expected_tables = None
    if meta is not None and isinstance(meta.get('tables'), dict):
        expected_tables = meta['tables']
    need_digest = bool(expected_tables and any(
        isinstance(v, dict) and v.get('content_digest') for v in expected_tables.values()))
    verify_conn = mysql_connect(host, port, user, password, database=None, timeout=timeout)
    try:
        actual_meta = mysql_collect_metadata(verify_conn, target_db, digest=need_digest)
    finally:
        try:
            verify_conn.close()
        except Exception:
            pass
    actual_tables = actual_meta['tables']
    comparison = compare_mysql_metadata(expected_tables, actual_tables)
    duration = round(time.perf_counter() - t0, 3)
    expected_rows_total = None
    if expected_tables is not None:
        expected_rows_total = int(sum(int(v.get('rows') or 0) for v in expected_tables.values()))
    return {
        'schema': SCHEMA_RESTORE_MYSQL,
        'kind': 'mysql_restore',
        'ok': bool(comparison['ok']),
        'created_at': started_at,
        'source_db': source_db,
        'target_db': target_db,
        'allow_same_db': bool(allow_same_db),
        'recreate_requested': bool(recreate),
        'recreated': recreated,
        'backup_file': {'path': backup_info['path'], 'name': backup_info['name'],
                        'size_bytes': backup_info['size_bytes'], 'sha256': backup_info['sha256']},
        'sha256_verified': sha_verified,
        'meta_path': meta_used,
        'method': chosen,
        'database_charset': actual_meta['database_charset'],
        'database_collation': actual_meta['database_collation'],
        'tables_expected': len(expected_tables) if expected_tables is not None else None,
        'tables_restored': len(actual_tables),
        'rows_expected_total': expected_rows_total,
        'rows_restored_total': int(sum(int(v['rows']) for v in actual_tables.values())),
        'digest_verified': bool(comparison['verified'] and need_digest),
        'missing_tables': comparison['missing_tables'],
        'extra_tables': comparison['extra_tables'],
        'mismatched_tables': comparison['mismatched_tables'],
        'table_verification': comparison['rows'],
        'import_stdout': import_stdout,
        'duration_seconds': duration,
    }


def _drop_database_quiet(host: str, port: int, user: str, password: str,
                         database: str, timeout: int = 60) -> None:
    try:
        validate_target_db_name(database)
    except GuardError:
        return
    try:
        conn = mysql_connect(host, port, user, password, database=None, timeout=timeout)
        try:
            cur = conn.cursor()
            cur.execute(f'DROP DATABASE IF EXISTS {_mysql_quote_ident(database)}')
        finally:
            conn.close()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Qdrant 快照 / 恢复
# ---------------------------------------------------------------------------
def _qdrant_headers(api_key: str | None) -> dict:
    headers = {'Accept': 'application/json'}
    if api_key:
        headers['api-key'] = api_key
    return headers


def _qdrant_raw(url: str, method: str, path: str, data: bytes | None = None,
                headers: dict | None = None, timeout: int = 120) -> bytes:
    full = url.rstrip('/') + path
    req = urlrequest.Request(full, data=data, headers=dict(headers or {}), method=method)
    try:
        with urlrequest.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except urlerror.HTTPError as e:
        detail = ''
        try:
            detail = e.read().decode('utf-8', 'replace')[:800]
        except Exception:
            pass
        raise BackupError(f'Qdrant HTTP {e.code} {method} {path}: {detail}') from e
    except Exception as e:
        raise BackupError(f'Qdrant 请求失败 {method} {path}: {e}') from e


def _qdrant_json(url: str, method: str, path: str, body=None, api_key: str | None = None,
                 timeout: int = 120):
    headers = _qdrant_headers(api_key)
    data = None
    if body is not None:
        headers['Content-Type'] = 'application/json'
        data = json.dumps(body, ensure_ascii=False).encode('utf-8')
    raw = _qdrant_raw(url, method, path, data=data, headers=headers, timeout=timeout)
    if not raw:
        return None
    try:
        parsed = json.loads(raw.decode('utf-8'))
    except ValueError:
        return raw.decode('utf-8', 'replace')
    if isinstance(parsed, dict) and 'result' in parsed:
        return parsed['result']
    return parsed


def _qdrant_collection_names(url: str, api_key: str | None, timeout: int = 120) -> list:
    res = _qdrant_json(url, 'GET', '/collections', api_key=api_key, timeout=timeout)
    if not isinstance(res, dict):
        return []
    return [c.get('name') for c in (res.get('collections') or []) if isinstance(c, dict)]


def _qdrant_collection_info(url: str, collection: str, api_key: str | None,
                            timeout: int = 120) -> dict:
    info = _qdrant_json(url, 'GET',
                        f'/collections/{urlparse.quote(collection, safe="")}',
                        api_key=api_key, timeout=timeout)
    if not isinstance(info, dict):
        raise BackupError(f'Qdrant collection 信息格式异常: {collection}')
    return info


def _vector_params(info: dict) -> tuple:
    vectors = (((info.get('config') or {}).get('params') or {}).get('vectors'))
    if isinstance(vectors, dict):
        return vectors.get('size'), vectors.get('distance')
    return None, None


def _qdrant_scroll_payloads(url: str, collection: str, api_key: str | None,
                            limit: int = 256, timeout: int = 120) -> list:
    res = _qdrant_json(url, 'POST',
                       f'/collections/{urlparse.quote(collection, safe="")}/points/scroll',
                       body={'limit': int(limit), 'with_payload': True, 'with_vector': False},
                       api_key=api_key, timeout=timeout)
    points = (res or {}).get('points') or [] if isinstance(res, dict) else []
    out = []
    for p in points:
        out.append({'id': p.get('id'), 'payload': p.get('payload') or {}})
    return out


def _qdrant_retrieve_points(url: str, collection: str, ids: list, api_key: str | None,
                            with_vector: bool = False, timeout: int = 120) -> list:
    res = _qdrant_json(url, 'POST',
                       f'/collections/{urlparse.quote(collection, safe="")}/points',
                       body={'ids': ids, 'with_payload': True, 'with_vector': bool(with_vector)},
                       api_key=api_key, timeout=timeout)
    if isinstance(res, list):
        return res
    if isinstance(res, dict) and isinstance(res.get('points'), list):
        return res['points']
    return []


def _manifest_collection() -> str | None:
    try:
        with open(REPO_QDRANT_MANIFEST, encoding='utf-8') as f:
            data = json.load(f)
        if isinstance(data, dict) and data.get('collection'):
            return str(data['collection'])
    except (OSError, ValueError):
        pass
    return None


def snapshot_qdrant(*, url: str, output: str, collection: str | None = None,
                    meta_out: str | None = None, api_key: str | None = None,
                    overwrite: bool = False, timeout: int = 120,
                    sample_size: int = 5) -> dict:
    if not url:
        raise GuardError('必须提供 --url（Qdrant 服务地址，如 http://127.0.0.1:16333）')
    collection = collection or _manifest_collection()
    if not collection:
        raise GuardError('必须提供 --collection（未能从 rag_index_qdrant/index_manifest.json 读取）')
    if not QDRANT_COLLECTION_RE.match(collection):
        raise GuardError(f'Qdrant collection 名不合法: {collection!r}')
    output_abs = os.path.abspath(output)
    if os.path.exists(output_abs) and not overwrite:
        raise GuardError(f'快照输出文件已存在: {output_abs}（使用 --overwrite 覆盖）')
    _ensure_parent(output_abs)

    started_at = now_iso()
    t0 = time.perf_counter()
    info = _qdrant_collection_info(url, collection, api_key, timeout=timeout)
    points_count = info.get('points_count')
    dim, distance = _vector_params(info)
    points = _qdrant_scroll_payloads(url, collection, api_key, limit=max(256, sample_size),
                                     timeout=timeout)
    points_sorted = sorted(points, key=lambda p: str(p['id']))[:max(1, int(sample_size))]
    sample_points = [{'id': p['id'], 'payload': p['payload']} for p in points_sorted]

    c_q = urlparse.quote(collection, safe='')
    snap = _qdrant_json(url, 'POST', f'/collections/{c_q}/snapshots?wait=true',
                        api_key=api_key, timeout=max(timeout, 300))
    if not isinstance(snap, dict) or not snap.get('name'):
        raise BackupError(f'Qdrant 创建快照响应异常: {snap}')
    snap_name = str(snap['name'])
    raw = _qdrant_raw(url, 'GET',
                      f'/collections/{c_q}/snapshots/{urlparse.quote(snap_name, safe="")}',
                      headers=_qdrant_headers(api_key), timeout=max(timeout, 300))
    if not raw:
        raise BackupError(f'Qdrant 快照下载为空: {snap_name}')
    stage = f'{output_abs}.tmp.{os.getpid()}'
    try:
        with open(stage, 'wb') as f:
            f.write(raw)
        os.replace(stage, output_abs)
    finally:
        _remove_quiet(stage)

    out_info = file_info(output_abs)
    duration = round(time.perf_counter() - t0, 3)
    summary = {
        'schema': SCHEMA_QDRANT_SNAPSHOT,
        'kind': 'qdrant_snapshot',
        'ok': True,
        'created_at': started_at,
        'qdrant_url': url.rstrip('/'),
        'collection': collection,
        'snapshot_name': snap_name,
        'snapshot_creation_time': snap.get('creation_time'),
        'snapshot_size_from_server': snap.get('size'),
        'snapshot_checksum_from_server': snap.get('checksum'),
        'points_count': points_count,
        'vector_dim': dim,
        'distance': distance,
        'collection_status': info.get('status'),
        'sample_points': sample_points,
        'snapshot_file': {'path': out_info['path'], 'name': out_info['name'],
                          'size_bytes': out_info['size_bytes'], 'sha256': out_info['sha256']},
        'duration_seconds': duration,
    }
    meta_path = os.path.abspath(meta_out) if meta_out else sidecar_meta_path(output_abs)
    _write_json(meta_path, summary)
    summary['meta_path'] = meta_path
    return summary


def _qdrant_upload_snapshot(url: str, collection: str, snapshot_abs: str,
                            api_key: str | None, priority: str = 'snapshot',
                            timeout: int = 300) -> object:
    boundary = '----chatbi' + uuid.uuid4().hex
    filename = os.path.basename(snapshot_abs)
    with open(snapshot_abs, 'rb') as f:
        payload = f.read()
    head = (f'--{boundary}\r\n'
            f'Content-Disposition: form-data; name="snapshot"; filename="{filename}"\r\n'
            f'Content-Type: application/octet-stream\r\n\r\n').encode('utf-8')
    tail = f'\r\n--{boundary}--\r\n'.encode('utf-8')
    body = head + payload + tail
    headers = _qdrant_headers(api_key)
    headers['Content-Type'] = f'multipart/form-data; boundary={boundary}'
    headers['Content-Length'] = str(len(body))
    c_q = urlparse.quote(collection, safe='')
    path = (f'/collections/{c_q}/snapshots/upload'
            f'?priority={urlparse.quote(priority, safe="")}&wait=true')
    raw = _qdrant_raw(url, 'POST', path, data=body, headers=headers, timeout=timeout)
    if not raw:
        return None
    try:
        parsed = json.loads(raw.decode('utf-8'))
        return parsed.get('result', parsed) if isinstance(parsed, dict) else parsed
    except ValueError:
        return raw.decode('utf-8', 'replace')


def restore_qdrant(*, url: str, snapshot: str, collection: str | None = None,
                   meta_path: str | None = None, api_key: str | None = None,
                   overwrite: bool = False, priority: str = 'snapshot',
                   timeout: int = 300) -> dict:
    if not url:
        raise GuardError('必须提供 --url（目标 Qdrant 服务地址）')
    snapshot_abs = os.path.abspath(snapshot)
    if not os.path.isfile(snapshot_abs):
        raise BackupError(f'快照文件不存在: {snapshot_abs}')
    if os.path.getsize(snapshot_abs) <= 0:
        raise BackupError(f'快照文件为空: {snapshot_abs}')

    meta_used = os.path.abspath(meta_path) if meta_path else sidecar_meta_path(snapshot_abs)
    meta = None
    if os.path.isfile(meta_used):
        try:
            meta = _read_json(meta_used)
        except (OSError, ValueError) as e:
            raise BackupError(f'读取快照元数据失败 {meta_used}: {e}') from e
    else:
        meta_used = None

    if meta is not None and isinstance(meta, dict):
        exp_sha = (meta.get('snapshot_file') or {}).get('sha256')
        actual_sha = sha256_file(snapshot_abs)
        if exp_sha and exp_sha.lower() != actual_sha.lower():
            raise BackupError(
                f'快照文件 sha256 校验失败: 实际 {actual_sha} != 元数据 {exp_sha}')
        sha_verified = bool(exp_sha)
    else:
        sha_verified = None

    collection = collection or (meta or {}).get('collection') or _manifest_collection()
    if not collection:
        raise GuardError('必须提供 --collection（快照元数据中也没有 collection）')
    if not QDRANT_COLLECTION_RE.match(collection):
        raise GuardError(f'Qdrant collection 名不合法: {collection!r}')

    started_at = now_iso()
    t0 = time.perf_counter()
    names = _qdrant_collection_names(url, api_key, timeout=timeout)
    existed = collection in names
    if existed and not overwrite:
        raise GuardError(
            f'目标 Qdrant 已存在 collection {collection}；为避免覆盖需显式追加 --overwrite')
    if existed and overwrite:
        _qdrant_json(url, 'DELETE',
                     f'/collections/{urlparse.quote(collection, safe="")}?wait=true',
                     api_key=api_key, timeout=timeout)
    upload_result = _qdrant_upload_snapshot(url, collection, snapshot_abs, api_key,
                                            priority=priority, timeout=timeout)

    # 轮询直到 collection 可读（wait=true 一般已就绪；留出索引/恢复收尾时间）
    deadline = time.time() + max(30, int(timeout))
    info, last_err = None, None
    while time.time() < deadline:
        try:
            info = _qdrant_collection_info(url, collection, api_key, timeout=min(60, timeout))
            if info.get('points_count') is not None and info.get('status') in ('green', None):
                break
        except BackupError as e:
            last_err = str(e)
        time.sleep(1.0)
    if info is None:
        raise BackupError(f'恢复后无法读取 collection {collection}: {last_err}')

    points_count = info.get('points_count')
    dim, distance = _vector_params(info)
    expected_points = (meta or {}).get('points_count')
    expected_dim = (meta or {}).get('vector_dim')
    expected_distance = (meta or {}).get('distance')
    checks = {
        'points_count_match': None if expected_points is None else points_count == expected_points,
        'vector_dim_match': None if expected_dim is None else dim == expected_dim,
        'distance_match': None if expected_distance is None else distance == expected_distance,
    }
    sample_verification = []
    sample_ok = True
    samples = (meta or {}).get('sample_points') or []
    if samples:
        ids = [s['id'] for s in samples]
        got = _qdrant_retrieve_points(url, collection, ids, api_key, with_vector=True,
                                      timeout=timeout)
        got_by_id = {str(p.get('id')): p for p in got}
        for s in samples:
            p = got_by_id.get(str(s['id']))
            if p is None:
                sample_verification.append({'id': s['id'], 'present': False,
                                            'payload_match': False, 'vector_dim': None,
                                            'match': False})
                sample_ok = False
                continue
            payload = p.get('payload') or {}
            exp_payload = s.get('payload') or {}
            payload_match = payload == exp_payload
            vec = p.get('vector')
            vec_dim = len(vec) if isinstance(vec, list) else None
            vec_match = None if expected_dim is None else vec_dim == expected_dim
            match = bool(payload_match and vec_match is not False)
            if not match:
                sample_ok = False
            sample_verification.append({
                'id': s['id'], 'present': True,
                'chunk_id': payload.get('chunk_id'),
                'topic': payload.get('topic'),
                'source': payload.get('source'),
                'payload_match': payload_match,
                'vector_dim': vec_dim, 'vector_dim_match': vec_match,
                'match': match,
            })
    ok = all(v is not False for v in checks.values()) and sample_ok
    return {
        'schema': SCHEMA_QDRANT_RESTORE,
        'kind': 'qdrant_restore',
        'ok': bool(ok),
        'created_at': started_at,
        'qdrant_url': url.rstrip('/'),
        'collection': collection,
        'snapshot_file': {'path': snapshot_abs, 'name': os.path.basename(snapshot_abs),
                          'size_bytes': os.path.getsize(snapshot_abs),
                          'sha256': sha256_file(snapshot_abs)},
        'sha256_verified': sha_verified,
        'meta_path': meta_used,
        'priority': priority,
        'overwritten': bool(existed and overwrite),
        'upload_result': upload_result,
        'points_count': points_count,
        'expected_points_count': expected_points,
        'vector_dim': dim,
        'expected_vector_dim': expected_dim,
        'distance': distance,
        'expected_distance': expected_distance,
        'collection_status': info.get('status'),
        'checks': checks,
        'sample_verification': sample_verification,
        'duration_seconds': round(time.perf_counter() - t0, 3),
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _add_json_out(parser) -> None:
    parser.add_argument('--json-out', default=None, help='把结果摘要 JSON 额外写入该文件（UTF-8）')


def _add_mysql_conn_args(parser) -> None:
    parser.add_argument('--host', default=None, help='MySQL 主机（默认 settings.DB.host / 127.0.0.1）')
    parser.add_argument('--port', type=int, default=None, help='MySQL 端口（默认 3306）')
    parser.add_argument('--user', default=None, help='MySQL 用户（默认 root）')
    parser.add_argument('--password', default=None,
                        help='MySQL 密码（默认取 settings.DB.password；不会打印到日志）')


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='backup_restore.py',
        description='CHATBI 备份恢复与回滚演练工具（MySQL / SQLite / Qdrant）',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            '示例：\n'
            '  python scripts/backup_restore.py backup-mysql --output data/backups/mysql/finance.sql\n'
            '  python scripts/backup_restore.py restore-mysql --backup data/backups/mysql/finance.sql \\\n'
            '      --source-db finance_chatbi --target-db chatbi_restore_drill_20261222\n'
            '  python scripts/backup_restore.py backup-sqlite --source data/chatbi.sqlite --output data/backups/sqlite/chatbi.sqlite\n'
            '  python scripts/backup_restore.py restore-sqlite --backup data/backups/sqlite/chatbi.sqlite \\\n'
            '      --target data/backups/sqlite/chatbi_restore_check.sqlite\n'
            '  python scripts/backup_restore.py snapshot-qdrant --url http://127.0.0.1:16333 \\\n'
            '      --collection chatbi_kb_475fc34f --output data/backups/qdrant/kb.snapshot\n'
            '  python scripts/backup_restore.py restore-qdrant --url http://127.0.0.1:16333 \\\n'
            '      --snapshot data/backups/qdrant/kb.snapshot\n'
        ),
    )
    sub = parser.add_subparsers(dest='command', required=True)

    p = sub.add_parser('backup-mysql', help='备份 MySQL（结构+数据，输出 SQL + sidecar meta）')
    _add_mysql_conn_args(p)
    p.add_argument('--source-db', default=None, help='源库名（默认 settings.DB.database）')
    p.add_argument('--output', default=None, help='输出 SQL 文件路径（默认 data/backups/mysql/<db>_<ts>.sql）')
    p.add_argument('--method', choices=('auto', 'mysqldump', 'python'), default='auto',
                   help='备份方式：auto（优先 mysqldump，否则 pymysql）')
    p.add_argument('--mysqldump', default=None, help='mysqldump 可执行文件路径')
    p.add_argument('--meta-out', default=None, help='元数据 sidecar 路径（默认 <output>.meta.json）')
    p.add_argument('--overwrite', action='store_true', help='允许覆盖已存在的输出文件')
    p.add_argument('--no-digest', action='store_true', help='跳过逐表内容摘要（仅统计行数）')
    p.add_argument('--timeout', type=int, default=1800, help='子进程超时秒数（默认 1800）')
    _add_json_out(p)

    p = sub.add_parser('restore-mysql', help='把 MySQL 备份恢复到指定库（拒绝同名源库，除非 --allow-same-db）')
    _add_mysql_conn_args(p)
    p.add_argument('--backup', required=True, help='备份 SQL 文件路径')
    p.add_argument('--source-db', required=True, help='备份的源库名（用于同名生产库保护）')
    p.add_argument('--target-db', required=True, help='恢复目标库名（建议临时库，如 chatbi_restore_drill_<ts>）')
    p.add_argument('--allow-same-db', action='store_true',
                   help='显式允许恢复到与源库同名的库（危险，需配合 --recreate）')
    p.add_argument('--recreate', action='store_true',
                   help='目标库已存在时 DROP DATABASE 后按备份重建（默认拒绝已存在的目标库）')
    p.add_argument('--meta', default=None, help='元数据 sidecar 路径（默认 <backup>.meta.json）')
    p.add_argument('--method', choices=('auto', 'mysql', 'python'), default='auto',
                   help='导入方式：auto（优先 mysql 客户端，否则 pymysql）')
    p.add_argument('--mysql-client', default=None, help='mysql 客户端可执行文件路径')
    p.add_argument('--timeout', type=int, default=1800, help='子进程/连接超时秒数（默认 1800）')
    _add_json_out(p)

    p = sub.add_parser('backup-sqlite', help='在线备份 SQLite 状态库（sqlite3 backup API，只读源连接）')
    p.add_argument('--source', default=None, help='源 SQLite 路径（默认 settings.STATE_DB）')
    p.add_argument('--output', default=None, help='输出文件路径（默认 data/backups/sqlite/<name>_<ts>.sqlite）')
    p.add_argument('--overwrite', action='store_true', help='允许覆盖已存在的输出文件')
    p.add_argument('--meta-out', default=None, help='元数据 sidecar 路径（默认 <output>.meta.json）')
    _add_json_out(p)

    p = sub.add_parser('restore-sqlite', help='把 SQLite 备份恢复到目标路径并做完整性/行数校验')
    p.add_argument('--backup', required=True, help='SQLite 备份文件路径')
    p.add_argument('--target', required=True, help='恢复目标路径（建议临时文件；生产路径需 --allow-overwrite-prod）')
    p.add_argument('--meta', default=None, help='元数据 sidecar 路径（默认 <backup>.meta.json）')
    p.add_argument('--overwrite', action='store_true', help='允许覆盖已存在的目标文件')
    p.add_argument('--allow-overwrite-prod', action='store_true',
                   help='显式允许覆盖生产状态库路径（危险）')
    _add_json_out(p)

    p = sub.add_parser('snapshot-qdrant', help='创建并下载 Qdrant collection 快照')
    p.add_argument('--url', required=True, help='Qdrant 服务地址（如 http://127.0.0.1:16333）')
    p.add_argument('--collection', default=None, help='collection 名（默认读取 rag_index_qdrant/index_manifest.json）')
    p.add_argument('--output', default=None, help='快照输出路径（默认 data/backups/qdrant/<collection>_<ts>.snapshot）')
    p.add_argument('--meta-out', default=None, help='元数据 sidecar 路径（默认 <output>.meta.json）')
    p.add_argument('--api-key', default=None, help='Qdrant API Key（可选）')
    p.add_argument('--overwrite', action='store_true', help='允许覆盖已存在的快照文件')
    p.add_argument('--timeout', type=int, default=120, help='HTTP 超时秒数（默认 120）')
    _add_json_out(p)

    p = sub.add_parser('restore-qdrant', help='上传快照恢复到 Qdrant 并核对点数/维度/抽样 payload')
    p.add_argument('--url', required=True, help='目标 Qdrant 服务地址')
    p.add_argument('--snapshot', required=True, help='快照文件路径')
    p.add_argument('--collection', default=None, help='目标 collection 名（默认取快照元数据）')
    p.add_argument('--meta', default=None, help='快照元数据 sidecar 路径（默认 <snapshot>.meta.json）')
    p.add_argument('--api-key', default=None, help='Qdrant API Key（可选）')
    p.add_argument('--overwrite', action='store_true', help='目标 collection 已存在时允许覆盖（先删除）')
    p.add_argument('--priority', default='snapshot', choices=('snapshot', 'replica', 'no_sync'),
                   help='恢复优先级（默认 snapshot）')
    p.add_argument('--timeout', type=int, default=300, help='上传/轮询超时秒数（默认 300）')
    _add_json_out(p)
    return parser


def _cmd_backup_mysql(args) -> dict:
    conn_args = _resolve_mysql_conn(args)
    db = args.source_db or _defaults()['db'].get('database') or 'finance_chatbi'
    output = args.output or os.path.join(ROOT, 'data', 'backups', 'mysql', f'{db}_{compact_ts()}.sql')
    return backup_mysql(source_db=db, output=output, host=conn_args['host'], port=conn_args['port'],
                        user=conn_args['user'], password=conn_args['password'],
                        method=args.method, mysqldump_path=args.mysqldump,
                        meta_out=args.meta_out, overwrite=args.overwrite,
                        digest=not args.no_digest, timeout=args.timeout)


def _cmd_restore_mysql(args) -> dict:
    conn_args = _resolve_mysql_conn(args)
    return restore_mysql(backup=args.backup, target_db=args.target_db, source_db=args.source_db,
                         host=conn_args['host'], port=conn_args['port'], user=conn_args['user'],
                         password=conn_args['password'], allow_same_db=args.allow_same_db,
                         recreate=args.recreate, meta_path=args.meta, method=args.method,
                         mysql_client=args.mysql_client, timeout=args.timeout)


def _cmd_backup_sqlite(args) -> dict:
    source = args.source or _defaults()['state_db']
    output = args.output or os.path.join(
        ROOT, 'data', 'backups', 'sqlite', f'{Path(source).stem}_{compact_ts()}.sqlite')
    return backup_sqlite(source, output, meta_out=args.meta_out, overwrite=args.overwrite)


def _cmd_restore_sqlite(args) -> dict:
    return restore_sqlite(args.backup, args.target, meta_path=args.meta,
                          overwrite=args.overwrite,
                          allow_prod_overwrite=args.allow_overwrite_prod)


def _cmd_snapshot_qdrant(args) -> dict:
    collection = args.collection or _manifest_collection()
    output = args.output
    if not output:
        name = collection or 'qdrant'
        output = os.path.join(ROOT, 'data', 'backups', 'qdrant', f'{name}_{compact_ts()}.snapshot')
    return snapshot_qdrant(url=args.url, output=output, collection=collection,
                           meta_out=args.meta_out, api_key=args.api_key,
                           overwrite=args.overwrite, timeout=args.timeout)


def _cmd_restore_qdrant(args) -> dict:
    return restore_qdrant(url=args.url, snapshot=args.snapshot, collection=args.collection,
                          meta_path=args.meta, api_key=args.api_key, overwrite=args.overwrite,
                          priority=args.priority, timeout=args.timeout)


_HANDLERS = {
    'backup-mysql': _cmd_backup_mysql,
    'restore-mysql': _cmd_restore_mysql,
    'backup-sqlite': _cmd_backup_sqlite,
    'restore-sqlite': _cmd_restore_sqlite,
    'snapshot-qdrant': _cmd_snapshot_qdrant,
    'restore-qdrant': _cmd_restore_qdrant,
}


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        result = _HANDLERS[args.command](args)
    except GuardError as e:
        print(f'ERROR(guard): {e}', file=sys.stderr)
        return 2
    except BackupError as e:
        print(f'ERROR: {e}', file=sys.stderr)
        return 1
    except subprocess.TimeoutExpired as e:
        print(f'ERROR: 命令超时: {e}', file=sys.stderr)
        return 1
    json_out = getattr(args, 'json_out', None)
    if json_out:
        try:
            _write_json(json_out, result)
        except OSError as e:
            print(f'ERROR: 写入 --json-out 失败: {e}', file=sys.stderr)
            return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get('ok', True) else 1


if __name__ == '__main__':
    sys.exit(main())
