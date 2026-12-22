# -*- coding: utf-8 -*-
"""CHATBI MySQL 最小权限账号初始化与验证工具（幂等）。

权限模型（按实际库对象逐个授权，不授予库级 ALL）：
  - 业务表 / ADS / schema 表 / 视图：仅 SELECT；
  - 状态表 jobs / audit / feedback / query_log / review_queue / review_events
    （以及已存在的 MySQL 检查点表 checkpoints / checkpoint_writes）：
    SELECT, INSERT, UPDATE, DELETE；
  - CREATE ON <db>.* ：仅用于兼容 server 启动时 state_store.init_db() 的
    `CREATE TABLE IF NOT EXISTS`。实测 MySQL 8.4 即使表已存在也会检查 CREATE 权限，
    若运行时账号没有 CREATE，MySQL 状态后端启动会在 init_db() 失败。
    该权限不允许 DROP/ALTER 既有业务表（未授予 DROP/ALTER/INDEX/TRIGGER/GRANT OPTION）；
    ensure_job_columns() 只是查询 information_schema，列已齐时不会执行 ALTER，
    旧库补列/建表等 DDL 统一由管理员账号在迁移窗口完成。可用 --no-create 关闭。
  - 可选 --with-show-view：额外授予 SHOW VIEW ON <db>.*，供只读备份账号读取视图定义
    （应用查询视图本身只需要 SELECT，不需要 SHOW VIEW）。

安全约定：
  - 不硬编码 root 空密码；管理员账号/密码从参数或 CHATBI_DB_ADMIN_USER /
    CHATBI_DB_ADMIN_PASSWORD 读取，本地未设置时才回退 settings.DB（本机开发库）。
  - 应用账号密码优先取环境变量 CHATBI_APP_DB_PASSWORD 或 --password-file；
    可用 --generate-password 生成随机密码并写入 --password-file（不打印到 stdout/日志）；
    --rotate-password 强制轮换密码。
  - 所有输出 JSON / dry-run SQL 均不含密码明文。
  - apply 默认先 `REVOKE ALL PRIVILEGES, GRANT OPTION` 再按当前库对象重建授权，保证幂等收敛；
    数据库新增业务表/视图后重跑 apply 即可补授权。

用法示例：
  python scripts/db_least_privilege.py apply --app-user chatbi_app \\
      --password-file /secure/chatbi_app.pass --generate-password --json-out apply.json
  python scripts/db_least_privilege.py verify --app-user chatbi_app \\
      --password-file /secure/chatbi_app.pass --json-out verify.json

退出码：0 成功；1 校验/运行失败；2 参数或安全护栏拒绝。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sys
import time
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

DB_NAME_RE = re.compile(r'^[A-Za-z0-9_]{1,64}$')
USER_RE = re.compile(r'^[A-Za-z0-9_]{1,32}$')
HOST_RE = re.compile(r'^[A-Za-z0-9_%.\-:]{1,255}$')

# 应用运行时必须存在的状态表（CHATBI_STATE_BACKEND=mysql）
STATE_TABLES = ('jobs', 'audit', 'feedback', 'query_log', 'review_queue', 'review_events')
# 可选：启用 CHATBI_CHECKPOINT_BACKEND=mysql 时由管理员预建后自动识别授权
CHECKPOINT_TABLES = ('checkpoints', 'checkpoint_writes')
DML_PRIVS = 'SELECT, INSERT, UPDATE, DELETE'

# 验证阶段的事务性 DML 测试模板（全部 ROLLBACK，不保留任何测试数据）
_STATE_DML_SPECS = {
    'jobs': (
        'INSERT INTO {t} (job_id, session_id, question, status, created) VALUES (%s,%s,%s,%s,%s)',
        'UPDATE {t} SET status=%s WHERE job_id=%s',
        lambda p: (p['job_id'], p['session_id'], 'least_privilege_probe', 'queued', time.time()),
        lambda p: ('probe_updated', p['job_id']),
    ),
    'audit': (
        'INSERT INTO {t} (ts, job_id, session_id, question) VALUES (%s,%s,%s,%s)',
        'UPDATE {t} SET intent=%s WHERE job_id=%s',
        lambda p: (time.time(), p['job_id'], p['session_id'], 'least_privilege_probe'),
        lambda p: ('probe', p['job_id']),
    ),
    'feedback': (
        'INSERT INTO {t} (ts, job_id, rating, question) VALUES (%s,%s,%s,%s)',
        'UPDATE {t} SET rating=%s WHERE job_id=%s',
        lambda p: (time.time(), p['job_id'], 1, 'least_privilege_probe'),
        lambda p: (-1, p['job_id']),
    ),
    'query_log': (
        'INSERT INTO {t} (ts, job_id, session_id, question) VALUES (%s,%s,%s,%s)',
        'UPDATE {t} SET status=%s WHERE job_id=%s',
        lambda p: (time.time(), p['job_id'], p['session_id'], 'least_privilege_probe'),
        lambda p: ('probe', p['job_id']),
    ),
    'review_queue': (
        'INSERT INTO {t} (ts, job_id, session_id, question, status) VALUES (%s,%s,%s,%s,%s)',
        'UPDATE {t} SET status=%s WHERE job_id=%s',
        lambda p: (time.time(), p['job_id'], p['session_id'], 'least_privilege_probe', 'pending'),
        lambda p: ('approved', p['job_id']),
    ),
    'review_events': (
        'INSERT INTO {t} (ts, job_id, action, note) VALUES (%s,%s,%s,%s)',
        'UPDATE {t} SET action=%s WHERE job_id=%s',
        lambda p: (time.time(), p['job_id'], 'probe', 'least_privilege_probe'),
        lambda p: ('probe_updated', p['job_id']),
    ),
    'checkpoints': (
        'INSERT INTO {t} (thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id, `type`, `checkpoint`, `metadata`) '
        'VALUES (%s,%s,%s,%s,%s,%s,%s)',
        'UPDATE {t} SET parent_checkpoint_id=%s WHERE thread_id=%s',
        lambda p: (p['job_id'], '', 'probe', None, 'json', b'{}', b'{}'),
        lambda p: ('probe_parent', p['job_id']),
    ),
    'checkpoint_writes': (
        'INSERT INTO {t} (thread_id, checkpoint_ns, checkpoint_id, task_id, task_path, idx, channel, `type`, `value`) '
        'VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)',
        'UPDATE {t} SET task_path=%s WHERE thread_id=%s',
        lambda p: (p['job_id'], '', 'probe', 'task', '', 0, 'ch', 'json', b'{}'),
        lambda p: ('probe_path', p['job_id']),
    ),
}


class PrivilegeError(RuntimeError):
    """运行期或护栏错误（退出码 1/2 由调用方区分）。"""


class GuardError(PrivilegeError):
    """参数/安全护栏拒绝（退出码 2）。"""


def _q_ident(name: str) -> str:
    return '`' + str(name).replace('`', '``') + '`'


def _sql_str(value: str) -> str:
    escaped = (str(value).replace('\\', '\\\\').replace("'", "\\'").replace('\x00', '\\0')
               .replace('\n', '\\n').replace('\r', '\\r').replace('\x1a', '\\Z'))
    return "'" + escaped + "'"


def _write_json(path: str | None, data) -> None:
    if not path:
        return
    path = os.path.abspath(path)
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = f'{path}.tmp.{os.getpid()}'
    with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write('\n')
    os.replace(tmp, path)


def _load_settings():
    try:
        import settings
        return settings
    except Exception:
        return None


def _connect(host: str, port: int, user: str, password: str, database: str | None,
             autocommit: bool = True):
    try:
        import pymysql
    except ImportError as e:
        raise PrivilegeError('缺少 pymysql 依赖') from e
    try:
        return pymysql.connect(
            host=host, port=int(port), user=user, password=password or '',
            database=database, charset='utf8mb4', autocommit=autocommit,
            connect_timeout=10, read_timeout=120, write_timeout=120,
        )
    except Exception as e:
        raise PrivilegeError(f'MySQL 连接失败 ({host}:{port}, user={user}): {e}') from e


def _validate(db: str, app_user: str, app_host: str) -> None:
    if not DB_NAME_RE.match(db or ''):
        raise GuardError(f'数据库名不合法: {db!r}')
    if db.lower() in ('mysql', 'information_schema', 'performance_schema', 'sys'):
        raise GuardError(f'拒绝操作系统库: {db}')
    if not USER_RE.match(app_user or ''):
        raise GuardError(f'应用账号名不合法（仅允许字母/数字/下划线）: {app_user!r}')
    if not HOST_RE.match(app_host or ''):
        raise GuardError(f'应用账号 host 不合法: {app_host!r}')


def _account(app_user: str, app_host: str) -> str:
    return f'{_sql_str(app_user)}@{_sql_str(app_host)}'


def _resolve_admin(args) -> dict:
    st = _load_settings()
    db = dict(getattr(st, 'DB', {}) or {}) if st is not None else {}
    admin_user = (args.admin_user or os.getenv('CHATBI_DB_ADMIN_USER')
                  or db.get('user') or 'root')
    if args.admin_password is not None:
        admin_password = args.admin_password
    elif os.getenv('CHATBI_DB_ADMIN_PASSWORD') is not None:
        admin_password = os.getenv('CHATBI_DB_ADMIN_PASSWORD', '')
    elif admin_user == db.get('user'):
        admin_password = db.get('password', '')
    else:
        admin_password = ''
    return {
        'host': args.admin_host or os.getenv('CHATBI_DB_ADMIN_HOST') or db.get('host', '127.0.0.1'),
        'port': int(args.admin_port or os.getenv('CHATBI_DB_ADMIN_PORT') or db.get('port', 3306)),
        'user': admin_user,
        'password': admin_password,
    }


def _resolve_app_password(args) -> tuple[str, str]:
    """返回 (password, source_desc)；密码不以明文输出。"""
    if getattr(args, 'app_password', None):
        return args.app_password, 'arg'
    env_pw = os.getenv('CHATBI_APP_DB_PASSWORD')
    if env_pw:
        return env_pw, 'env:CHATBI_APP_DB_PASSWORD'
    pfile = getattr(args, 'password_file', None)
    rotate = bool(getattr(args, 'rotate_password', False))
    gen = bool(getattr(args, 'generate_password', False))
    if pfile:
        pfile = os.path.abspath(pfile)
        if os.path.exists(pfile) and not rotate:
            with open(pfile, encoding='utf-8') as f:
                pw = f.read().strip()
            if pw:
                return pw, f'file:{pfile}'
        if gen or rotate:
            pw = secrets.token_urlsafe(24)
            parent = os.path.dirname(pfile)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(pfile, 'w', encoding='utf-8', newline='\n') as f:
                f.write(pw + '\n')
            try:
                os.chmod(pfile, 0o600)
            except OSError:
                pass
            return pw, f'generated->file:{pfile}'
        if os.path.exists(pfile):
            with open(pfile, encoding='utf-8') as f:
                pw = f.read().strip()
            if pw:
                return pw, f'file:{pfile}'
    raise GuardError(
        '缺少应用账号密码：请设置环境变量 CHATBI_APP_DB_PASSWORD，或提供 --password-file '
        '（配合 --generate-password / --rotate-password 生成随机密码，不会打印到输出）')


def _resolve_db(args) -> str:
    if args.database:
        return args.database
    if os.getenv('DB_NAME'):
        return os.getenv('DB_NAME')
    st = _load_settings()
    db = dict(getattr(st, 'DB', {}) or {}) if st is not None else {}
    return db.get('database') or 'finance_chatbi'


def _default_app_user() -> str:
    return os.getenv('CHATBI_APP_DB_USER') or 'chatbi_app'


def _collect_objects(conn, database: str) -> tuple[list, list]:
    with conn.cursor() as cur:
        cur.execute(
            'SELECT TABLE_NAME, TABLE_TYPE FROM information_schema.TABLES '
            'WHERE TABLE_SCHEMA=%s ORDER BY TABLE_NAME', (database,))
        entries = [(str(r[0]), 'VIEW' if str(r[1]).upper() == 'VIEW' else 'BASE TABLE')
                   for r in cur.fetchall()]
    if not entries:
        raise PrivilegeError(f'数据库不存在或没有任何表: {database}')
    state_names = set(STATE_TABLES) | set(CHECKPOINT_TABLES)
    state_tables = [n for n, t in entries if t == 'BASE TABLE' and n in state_names]
    readonly = [(n, t) for n, t in entries if not (t == 'BASE TABLE' and n in state_names)]
    missing = [t for t in STATE_TABLES if t not in state_tables]
    if missing:
        raise GuardError(
            f'缺少状态表 {missing}；请先由管理员执行 sql/state_tables_mysql.sql 建表'
            '（以及启用 MySQL 检查点时的 sql/checkpoint_tables_mysql.sql）')
    return state_tables, readonly


def build_grant_statements(database: str, app_user: str, app_host: str,
                           state_tables: list, readonly: list,
                           with_create: bool = True, with_show_view: bool = False) -> list:
    acct = _account(app_user, app_host)
    qdb = _q_ident(database)
    statements = [f'REVOKE ALL PRIVILEGES, GRANT OPTION FROM {acct}']
    for t in state_tables:
        statements.append(
            f'GRANT {DML_PRIVS} ON {qdb}.{_q_ident(t)} TO {acct}')
    for name, _ttype in readonly:
        statements.append(f'GRANT SELECT ON {qdb}.{_q_ident(name)} TO {acct}')
    if with_create:
        statements.append(f'GRANT CREATE ON {qdb}.* TO {acct}')
    if with_show_view:
        statements.append(f'GRANT SHOW VIEW ON {qdb}.* TO {acct}')
    return statements


def cmd_apply(args) -> dict:
    database = _resolve_db(args)
    app_user = args.app_user or _default_app_user()
    app_host = args.app_host or 'localhost'
    _validate(database, app_user, app_host)
    app_pw, pw_source = _resolve_app_password(args)
    admin = _resolve_admin(args)
    acct = _account(app_user, app_host)

    conn = _connect(admin['host'], admin['port'], admin['user'], admin['password'], database=None)
    try:
        state_tables, readonly = _collect_objects(conn, database)
        grants = build_grant_statements(
            database, app_user, app_host, state_tables, readonly,
            with_create=not args.no_create, with_show_view=args.with_show_view)
        create_user_sql = f'CREATE USER IF NOT EXISTS {acct} IDENTIFIED BY %s'
        alter_user_sql = f'ALTER USER {acct} IDENTIFIED BY %s'
        planned = [create_user_sql.replace('%s', "'<redacted>'"),
                   alter_user_sql.replace('%s', "'<redacted>'")] + grants
        base = {
            'ok': True,
            'action': 'apply',
            'database': database,
            'app_account': f'{app_user}@{app_host}',
            'admin_account': f"{admin['user']}@{admin['host']}:{admin['port']}",
            'password_source': pw_source,
            'with_create': not args.no_create,
            'with_show_view': bool(args.with_show_view),
            'state_tables': state_tables,
            'readonly_tables': [n for n, t in readonly if t == 'BASE TABLE'],
            'readonly_views': [n for n, t in readonly if t == 'VIEW'],
            'readonly_object_count': len(readonly),
            'grants': grants,
        }
        if args.dry_run:
            base['dry_run'] = True
            base['planned_sql'] = planned
            return base
        with conn.cursor() as cur:
            cur.execute(create_user_sql, (app_pw,))
            cur.execute(alter_user_sql, (app_pw,))
            for stmt in grants:
                cur.execute(stmt)
            cur.execute(f'SHOW GRANTS FOR {acct}')
            actual_grants = [str(r[0]) for r in cur.fetchall()]
        base['applied_grants'] = actual_grants
        return base
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _expect_denied(conn, label: str, sql: str, params=None) -> dict:
    """执行预期被拒绝的语句；仅返回错误信息，不泄露密码。"""
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            try:
                cur.fetchall()
            except Exception:
                pass
        return {'check': label, 'denied': False, 'error': None,
                'unexpected': '语句意外执行成功'}
    except Exception as e:
        errno = e.args[0] if getattr(e, 'args', None) else None
        denied = errno in (1044, 1142, 1227, 1045) or 'denied' in str(e).lower()
        return {'check': label, 'denied': bool(denied), 'errno': errno,
                'error': str(e)[:300]}


def _verify_readonly(conn, database: str, readonly: list) -> dict:
    qdb = _q_ident(database)
    ok_objects, failures = [], []
    with conn.cursor() as cur:
        for name, ttype in readonly:
            try:
                cur.execute(f'SELECT 1 FROM {qdb}.{_q_ident(name)} LIMIT 1')
                cur.fetchall()
                ok_objects.append({'name': name, 'type': ttype})
            except Exception as e:
                failures.append({'name': name, 'type': ttype, 'error': str(e)[:200]})
    return {'ok': not failures, 'selected_objects': len(ok_objects),
            'expected_objects': len(readonly), 'failures': failures}


def _verify_state_dml(conn, database: str, state_tables: list) -> dict:
    qdb = _q_ident(database)
    results = []
    all_ok = True
    with conn.cursor() as cur:
        for table in state_tables:
            spec = _STATE_DML_SPECS.get(table)
            if not spec:
                results.append({'table': table, 'ok': False, 'error': '无 DML 验证模板'})
                all_ok = False
                continue
            insert_tpl, update_tpl, insert_params, update_params = spec
            probe = {'job_id': '__priv_probe_' + uuid.uuid4().hex[:16],
                     'session_id': '__priv_probe_session'}
            qt = f'{qdb}.{_q_ident(table)}'
            qt_only = _q_ident(table)
            entry = {'table': table, 'ok': False}
            try:
                cur.execute(f'SELECT COUNT(*) FROM {qt}')
                before = int(cur.fetchone()[0])
                cur.execute('START TRANSACTION')
                cur.execute(insert_tpl.format(t=qt), insert_params(probe))
                inserted = cur.rowcount
                cur.execute(update_tpl.format(t=qt), update_params(probe))
                updated = cur.rowcount
                cur.execute(f'DELETE FROM {qt} WHERE job_id=%s', (probe['job_id'],))
                deleted = cur.rowcount
                cur.execute('ROLLBACK')
                cur.execute(f'SELECT COUNT(*) FROM {qt}')
                after = int(cur.fetchone()[0])
                cur.execute(f'SELECT COUNT(*) FROM {qt} WHERE job_id=%s', (probe['job_id'],))
                leftover = int(cur.fetchone()[0])
                entry.update({
                    'ok': inserted == 1 and updated == 1 and deleted == 1
                          and before == after and leftover == 0,
                    'inserted': inserted, 'updated': updated, 'deleted': deleted,
                    'rows_before': before, 'rows_after_rollback': after,
                    'probe_leftover_rows': leftover,
                    'rolled_back': True,
                })
                if not entry['ok']:
                    all_ok = False
            except Exception as e:
                try:
                    cur.execute('ROLLBACK')
                except Exception:
                    pass
                entry['error'] = str(e)[:300]
                all_ok = False
            results.append(entry)
    return {'ok': all_ok, 'tables': results}


def _verify_negative(conn, database: str, readonly: list) -> dict:
    qdb = _q_ident(database)
    checks = []
    nonexistent = f'{qdb}.`chatbi_priv_nonexistent_probe`'
    checks.append(_expect_denied(conn, 'drop_table_denied',
                                 f'DROP TABLE {nonexistent}'))
    checks.append(_expect_denied(conn, 'alter_table_denied',
                                 f'ALTER TABLE {nonexistent} ADD COLUMN x INT'))
    checks.append(_expect_denied(conn, 'truncate_table_denied',
                                 f'TRUNCATE TABLE {nonexistent}'))
    checks.append(_expect_denied(conn, 'create_user_denied',
                                 "CREATE USER 'chatbi_priv_probe_denied'@'localhost' IDENTIFIED BY 'x'"))
    checks.append(_expect_denied(conn, 'grant_privilege_denied',
                                 f"GRANT SELECT ON {qdb}.* TO 'chatbi_priv_probe_denied'@'localhost'"))
    # 业务表写入拒绝：WHERE 1=0 / SELECT ... WHERE 1=0 即使意外被授权也不会改动数据
    base_readonly = [(n, t) for n, t in readonly if t == 'BASE TABLE']
    if base_readonly:
        names = [n for n, _t in base_readonly]
        table = 'contract_tb' if 'contract_tb' in names else names[0]
        qt = f'{qdb}.{_q_ident(table)}'
        with conn.cursor() as cur:
            cur.execute(
                'SELECT COLUMN_NAME FROM information_schema.COLUMNS '
                'WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s ORDER BY ORDINAL_POSITION',
                (database, table))
            cols = [str(r[0]) for r in cur.fetchall()]
        if cols:
            qc = _q_ident(cols[0])
            checks.append(_expect_denied(conn, 'business_update_denied',
                                         f'UPDATE {qt} SET {qc} = {qc} WHERE 1=0'))
            checks.append(_expect_denied(conn, 'business_delete_denied',
                                         f'DELETE FROM {qt} WHERE 1=0'))
            checks.append(_expect_denied(conn, 'business_insert_denied',
                                         f'INSERT INTO {qt} SELECT * FROM {qt} WHERE 1=0'))
    return {'ok': all(c['denied'] for c in checks), 'checks': checks}


def _check_grants(grants: list) -> dict:
    text = '\n'.join(grants)
    forbidden = ('DROP', 'ALTER', 'INDEX', 'TRIGGER', 'EVENT', 'REFERENCES',
                 'ALL PRIVILEGES', 'GRANT OPTION', 'CREATE VIEW', 'CREATE USER',
                 'FILE', 'SUPER', 'PROCESS', 'RELOAD', 'SHUTDOWN')
    found = []
    for tok in forbidden:
        if re.search(r'\b' + re.escape(tok) + r'\b', text, re.IGNORECASE):
            found.append(tok)
    return {'ok': not found, 'forbidden_tokens_found': found,
            'has_create_on_database': bool(re.search(r'GRANT CREATE ON [^ ]+\.\*', text, re.I)),
            'has_show_view': bool(re.search(r'SHOW VIEW', text, re.I))}


def cmd_verify(args) -> dict:
    database = _resolve_db(args)
    app_user = args.app_user or _default_app_user()
    app_host = args.app_host or 'localhost'
    _validate(database, app_user, app_host)
    app_pw, pw_source = _resolve_app_password(args)
    st = _load_settings()
    db_cfg = dict(getattr(st, 'DB', {}) or {}) if st is not None else {}
    connect_host = (args.admin_host or os.getenv('DB_HOST')
                    or db_cfg.get('host') or '127.0.0.1')
    connect_port = int(args.app_port or os.getenv('DB_PORT')
                       or db_cfg.get('port') or 3306)
    conn = _connect(connect_host, connect_port, app_user, app_pw,
                    database=database, autocommit=True)
    try:
        with conn.cursor() as cur:
            cur.execute('SELECT CURRENT_USER(), DATABASE(), VERSION()')
            current_user, current_db, server_version = cur.fetchone()
            cur.execute('SHOW GRANTS')
            grants = [str(r[0]) for r in cur.fetchall()]
        with conn.cursor() as cur:
            cur.execute(
                'SELECT TABLE_NAME, TABLE_TYPE FROM information_schema.TABLES '
                'WHERE TABLE_SCHEMA=%s ORDER BY TABLE_NAME', (database,))
            entries = [(str(r[0]), 'VIEW' if str(r[1]).upper() == 'VIEW' else 'BASE TABLE')
                       for r in cur.fetchall()]
        if not entries:
            raise PrivilegeError(f'应用账号看不到库内对象或库不存在: {database}')
        state_names = set(STATE_TABLES) | set(CHECKPOINT_TABLES)
        state_tables = [n for n, t in entries if t == 'BASE TABLE' and n in state_names]
        readonly = [(n, t) for n, t in entries if not (t == 'BASE TABLE' and n in state_names)]

        grants_check = _check_grants(grants)
        readonly_check = _verify_readonly(conn, database, readonly)
        dml_check = _verify_state_dml(conn, database, state_tables)
        negative_check = _verify_negative(conn, database, readonly)
        # 兼容性：state_store.init_db() 启动会执行 CREATE TABLE IF NOT EXISTS
        create_if_exists = {'check': 'create_if_not_exists_state_table_noop'}
        try:
            with conn.cursor() as cur:
                cur.execute(
                    'CREATE TABLE IF NOT EXISTS `%s`.`jobs` (job_id VARCHAR(64) PRIMARY KEY)' % database)
            create_if_exists['ok'] = True
        except Exception as e:
            create_if_exists['ok'] = False
            create_if_exists['error'] = str(e)[:300]

        ok = (grants_check['ok'] and readonly_check['ok'] and dml_check['ok']
              and negative_check['ok'] and create_if_exists['ok'])
        return {
            'ok': ok,
            'action': 'verify',
            'database': database,
            'app_account': f'{app_user}@{app_host}',
            'current_user': str(current_user),
            'server_version': server_version,
            'password_source': pw_source,
            'grants': grants,
            'grants_check': grants_check,
            'readonly_select': readonly_check,
            'state_dml_rollback': dml_check,
            'negative_checks': negative_check,
            'create_if_not_exists_compat': create_if_exists,
        }
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _add_common_args(p) -> None:
    p.add_argument('--database', default=None, help='目标库（默认 DB_NAME / settings.DB.database）')
    p.add_argument('--app-user', default=None, help='应用账号名（默认 env CHATBI_APP_DB_USER / chatbi_app）')
    p.add_argument('--app-host', default='localhost', help="应用账号 host（默认 localhost；容器内网可用 '%%' 或网段）")
    p.add_argument('--app-password', default=None, help='应用账号密码（不推荐命令行；优先 env CHATBI_APP_DB_PASSWORD / --password-file）')
    p.add_argument('--password-file', default=None, help='从文件读取/生成应用密码（文件权限建议 600，勿入库）')
    p.add_argument('--generate-password', action='store_true', help='password-file 不存在时生成随机密码写入')
    p.add_argument('--rotate-password', action='store_true', help='强制生成新密码覆盖 password-file')
    p.add_argument('--admin-user', default=None, help='管理员账号（默认 env CHATBI_DB_ADMIN_USER / settings.DB.user / root）')
    p.add_argument('--admin-password', default=None, help='管理员密码（默认 env CHATBI_DB_ADMIN_PASSWORD / settings.DB.password）')
    p.add_argument('--admin-host', default=None, help='管理员连接 host（默认 env CHATBI_DB_ADMIN_HOST / settings.DB.host）')
    p.add_argument('--admin-port', type=int, default=None, help='管理员连接 port（默认 env CHATBI_DB_ADMIN_PORT / settings.DB.port）')
    p.add_argument('--app-port', type=int, default=None, help='verify 连接端口（默认 env DB_PORT / 3306）')
    p.add_argument('--json-out', default=None, help='把结果摘要写入 JSON 文件（不含密码）')


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description='CHATBI MySQL 最小权限账号初始化与验证')
    sub = parser.add_subparsers(dest='command', required=True)
    p_apply = sub.add_parser('apply', help='幂等创建/重置应用账号并授予最小权限')
    _add_common_args(p_apply)
    p_apply.add_argument('--dry-run', action='store_true', help='只输出计划 SQL（密码已脱敏），不执行')
    p_apply.add_argument('--no-create', action='store_true',
                         help='不授予库级 CREATE（严格只读+DML；MySQL 状态后端 init_db 启动会失败，需管理员预初始化并改代码/跳过）')
    p_apply.add_argument('--with-show-view', action='store_true',
                         help='额外授予 SHOW VIEW ON <db>.*（供只读备份账号读取视图定义）')
    p_verify = sub.add_parser('verify', help='用应用账号验证 SELECT/DML 与越权拒绝')
    _add_common_args(p_verify)
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        result = cmd_apply(args) if args.command == 'apply' else cmd_verify(args)
    except GuardError as e:
        print(f'ERROR(guard): {e}', file=sys.stderr)
        return 2
    except PrivilegeError as e:
        print(f'ERROR: {e}', file=sys.stderr)
        return 1
    try:
        _write_json(getattr(args, 'json_out', None), result)
    except OSError as e:
        print(f'ERROR: 写入 --json-out 失败: {e}', file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get('ok', True) else 1


if __name__ == '__main__':
    sys.exit(main())
