# -*- coding: utf-8 -*-
"""备份恢复工具 scripts/backup_restore.py 离线单测（不依赖真实 MySQL / Docker / 网络）。

覆盖：
  - 纯函数：sha256/file_info、SQL 字面量转义、SQL 语句切分、行数/元数据对比、MySQL 目标库护栏；
  - SQLite：在线备份（含 WAL 活跃连接、带空格/中文路径）、恢复临时文件、integrity_check、行数校验、
    覆盖保护、生产路径保护、sha256 篡改、元数据不匹配、CLI 退出码与 --json-out；
  - MySQL 离线部分：目标库同名保护/系统库拒绝、备份文件 sha256 校验、客户端命令不含密码；
  - Qdrant 离线部分：参数/文件名/元数据 sha256 护栏（不发起真实请求）。
"""
import hashlib
import json
import sqlite3
import sys
from datetime import date, datetime, time as dt_time, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import backup_restore as br  # noqa: E402


# ---------------------------------------------------------------------------
# 测试夹具 / 辅助
# ---------------------------------------------------------------------------
def _make_state_db(path: Path) -> Path:
    con = sqlite3.connect(str(path))
    con.execute('PRAGMA journal_mode=WAL')
    con.execute('CREATE TABLE jobs (job_id TEXT PRIMARY KEY, status TEXT, payload TEXT)')
    con.execute('CREATE TABLE audit (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, note TEXT)')
    con.execute('CREATE TABLE empty_t (x INTEGER)')
    con.execute('CREATE INDEX idx_jobs_status ON jobs(status)')
    con.executemany('INSERT INTO jobs VALUES (?,?,?)', [
        ('j1', 'done', '中文 payload'),
        ('j2', 'queued', 'hello'),
        ('j3', 'done', "quote ' and \\ backslash"),
    ])
    con.executemany('INSERT INTO audit(ts, note) VALUES (?,?)',
                    [(1.5, 'a'), (2.5, 'b'), (3.5, 'c'), (4.5, 'd')])
    con.commit()
    con.close()
    return path


def _tamper_meta_sha(backup: Path, meta: Path, new_sha: str = '0' * 64) -> None:
    data = json.loads(meta.read_text(encoding='utf-8'))
    data['backup_file']['sha256'] = new_sha
    meta.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


# ---------------------------------------------------------------------------
# 通用纯函数
# ---------------------------------------------------------------------------
def test_sha256_file_info_and_sidecar(tmp_path):
    p = tmp_path / 'abc.bin'
    p.write_bytes(b'abc')
    assert br.sha256_file(str(p)) == hashlib.sha256(b'abc').hexdigest()
    info = br.file_info(str(p))
    assert info['size_bytes'] == 3
    assert info['sha256'] == 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad'
    assert info['name'] == 'abc.bin'
    assert info['path'] == str(p)
    assert br.sidecar_meta_path(str(p)) == str(p) + '.meta.json'
    assert br.same_path(str(p), str(tmp_path / '.' / 'abc.bin')) is True
    assert br.same_path(str(p), str(tmp_path / 'other.bin')) is False


def test_sql_literal_and_quote():
    assert br.sql_literal(None) == 'NULL'
    assert br.sql_literal(True) == '1'
    assert br.sql_literal(False) == '0'
    assert br.sql_literal(42) == '42'
    assert br.sql_literal(Decimal('12.30')) == '12.30'
    assert br.sql_literal(1.5) == '1.5'
    assert br.sql_literal(b'\x00\xff') == '0x00ff'
    assert br.sql_literal(b'') == "''"
    assert br.sql_literal("O'Reilly") == "'O\\'Reilly'"
    assert br.sql_literal('a\\b') == "'a\\\\b'"
    assert br.sql_literal('line1\nline2') == "'line1\\nline2'"
    assert br.sql_literal(datetime(2026, 1, 2, 3, 4, 5)) == "'2026-01-02 03:04:05'"
    assert br.sql_literal(datetime(2026, 1, 2, 3, 4, 5, 509380)) == "'2026-01-02 03:04:05.509380'"
    assert br.sql_literal(date(2026, 1, 2)) == "'2026-01-02'"
    assert br.sql_literal(dt_time(3, 4, 5)) == "'03:04:05'"
    assert br.sql_literal(dt_time(3, 4, 5, 7)) == "'03:04:05.000007'"
    assert br.sql_literal(timedelta(hours=25)) == "'25:00:00'"
    assert br.sql_literal(timedelta(minutes=-1, seconds=-2, microseconds=-500)) == "'-00:01:02.000500'"
    assert br._sql_quote('a\x00b\x1a') == "'a\\0b\\Z'"


def test_iter_sql_statements_handles_quotes_comments_and_delimiter():
    sql = (
        "SET NAMES utf8mb4;\n"
        "-- comment; with semicolon\n"
        "INSERT INTO t VALUES ('a;b', 'it\\'s', \"x;y\", `weird;col`);\n"
        "/*!40101 SET FOREIGN_KEY_CHECKS=0 */;\n"
        "# hash comment ; here\n"
        "DELIMITER $$\n"
        "CREATE PROCEDURE p() BEGIN SELECT 1; SELECT 2; END$$\n"
        "DELIMITER ;\n"
        "SELECT 1;\n"
    )
    stmts = list(br._iter_sql_statements(sql))
    assert any(s.startswith('SET NAMES utf8mb4') for s in stmts)
    insert = [s for s in stmts if s.startswith('INSERT INTO t')]
    assert len(insert) == 1
    assert "'a;b'" in insert[0] and '"x;y"' in insert[0] and '`weird;col`' in insert[0]
    assert any(s.startswith('/*!40101 SET FOREIGN_KEY_CHECKS=0') for s in stmts)
    procs = [s for s in stmts if s.startswith('CREATE PROCEDURE')]
    assert len(procs) == 1 and 'SELECT 1; SELECT 2;' in procs[0]
    assert stmts[-1] == 'SELECT 1'


def test_order_views_by_dependency():
    defs = {
        'v_contract_balance': 'select ... from `v_contract_payment_summary` `s` left join ...',
        'v_contract_payment_summary': 'select ... from `contract_tb`',
        'v_contract_txn_summary': 'select ... from `contract_txn_tb`',
    }
    ordered = br.order_views_by_dependency(list(defs), defs)
    assert ordered.index('v_contract_payment_summary') < ordered.index('v_contract_balance')
    assert set(ordered) == set(defs)
    # 循环依赖兜底不丢视图
    cyc = {'a': 'select * from `b`', 'b': 'select * from `a`'}
    assert sorted(br.order_views_by_dependency(list(cyc), cyc)) == ['a', 'b']


def test_compare_table_counts():
    expected = {'a': 2, 'b': 0, 'c': 5}
    same = br.compare_table_counts(expected, {'c': 5, 'a': 2, 'b': 0})
    assert same['ok'] is True and same['verified'] is True
    assert same['missing_tables'] == [] and same['extra_tables'] == [] and same['mismatched_tables'] == []
    assert all(r['status'] == 'ok' and r['match'] for r in same['rows'])

    bad = br.compare_table_counts(expected, {'a': 1, 'c': 5, 'd': 9})
    assert bad['ok'] is False
    assert bad['missing_tables'] == ['b']
    assert bad['extra_tables'] == ['d']
    assert bad['mismatched_tables'] == ['a']
    by_name = {r['table']: r for r in bad['rows']}
    assert by_name['a']['status'] == 'row_mismatch'
    assert by_name['b']['status'] == 'missing'
    assert by_name['d']['status'] == 'extra'

    unverified = br.compare_table_counts(None, {'x': 3})
    assert unverified['ok'] is True and unverified['verified'] is False
    assert unverified['rows'] == [{'table': 'x', 'expected_rows': None, 'restored_rows': 3,
                                   'rows_match': None, 'status': 'unverified', 'match': True}]


def test_compare_mysql_metadata():
    expected = {
        'contract_tb': {'type': 'BASE TABLE', 'rows': 100, 'content_digest': 'd1'},
        'v_contract_balance': {'type': 'VIEW', 'rows': 20, 'content_digest': 'd2'},
    }
    actual_same = json.loads(json.dumps(expected))
    ok = br.compare_mysql_metadata(expected, actual_same)
    assert ok['ok'] is True and ok['verified'] is True and ok['mismatched_tables'] == []

    actual_bad = {
        'contract_tb': {'type': 'BASE TABLE', 'rows': 100, 'content_digest': 'DIFFERENT'},
        'v_contract_balance': {'type': 'BASE TABLE', 'rows': 20, 'content_digest': 'd2'},
        'extra_tb': {'type': 'BASE TABLE', 'rows': 1, 'content_digest': 'x'},
    }
    bad = br.compare_mysql_metadata(expected, actual_bad)
    assert bad['ok'] is False
    assert bad['extra_tables'] == ['extra_tb']
    assert set(bad['mismatched_tables']) == {'contract_tb', 'v_contract_balance'}
    by_name = {r['table']: r for r in bad['rows']}
    assert by_name['contract_tb']['status'] == 'digest_mismatch'
    assert by_name['v_contract_balance']['status'] == 'type_mismatch'
    assert by_name['extra_tb']['status'] == 'extra'

    missing = br.compare_mysql_metadata(expected, {'contract_tb': expected['contract_tb']})
    assert missing['missing_tables'] == ['v_contract_balance']
    unverified = br.compare_mysql_metadata(None, {'t': {'type': 'BASE TABLE', 'rows': 1,
                                                        'content_digest': 'z'}})
    assert unverified['ok'] is True and unverified['verified'] is False


# ---------------------------------------------------------------------------
# MySQL 离线护栏 / 命令构造
# ---------------------------------------------------------------------------
def test_validate_target_db_name():
    assert br.validate_target_db_name('chatbi_restore_drill_20261222') == 'chatbi_restore_drill_20261222'
    for bad in ('', 'mysql', 'information_schema', 'performance_schema', 'sys',
                'MYSQL', 'bad-name', 'bad;dROP', 'a b', 'x' * 65, None):
        with pytest.raises(br.GuardError):
            br.validate_target_db_name(bad)


def test_check_mysql_restore_target():
    assert br.check_mysql_restore_target('finance_chatbi', 'chatbi_restore_drill_1') == {
        'same_as_source': False, 'same_as_meta_source': False}
    with pytest.raises(br.GuardError) as exc:
        br.check_mysql_restore_target('finance_chatbi', 'finance_chatbi')
    assert '--allow-same-db' in str(exc.value)
    # 大小写不敏感的同名保护
    with pytest.raises(br.GuardError):
        br.check_mysql_restore_target('Finance_ChatBI', 'finance_chatbi')
    # 显式允许同库
    res = br.check_mysql_restore_target('finance_chatbi', 'finance_chatbi', allow_same_db=True)
    assert res['same_as_source'] is True
    # 元数据内嵌源库名同样受保护（即使命令行 --source-db 写错）
    with pytest.raises(br.GuardError):
        br.check_mysql_restore_target('other_db', 'finance_chatbi', meta_source_db='finance_chatbi')
    # 缺少 --source-db 直接拒绝
    with pytest.raises(br.GuardError):
        br.check_mysql_restore_target('', 'some_new_db')


def test_mysql_commands_do_not_expose_password_and_env(monkeypatch):
    dump_cmd = br.build_mysqldump_command('C:/mysql/bin/mysqldump.exe', '127.0.0.1', 3306,
                                          'root', 'finance_chatbi')
    assert dump_cmd[0].endswith('mysqldump.exe')
    assert 'finance_chatbi' == dump_cmd[-1]
    assert '--single-transaction' in dump_cmd
    assert '--set-gtid-purged=OFF' in dump_cmd
    assert not any('password' in str(x).lower() or 'secret' in str(x) for x in dump_cmd)

    imp_cmd = br.build_mysql_import_command('C:/mysql/bin/mysql.exe', '127.0.0.1', 3306,
                                            'root', 'chatbi_restore_drill_x')
    assert imp_cmd[0].endswith('mysql.exe') and imp_cmd[-1] == 'chatbi_restore_drill_x'
    assert not any('password' in str(x).lower() or 'secret' in str(x) for x in imp_cmd)

    env_set = br.build_client_env('s3cret', base={'PATH': 'x'})
    assert env_set['MYSQL_PWD'] == 's3cret' and env_set['PATH'] == 'x'
    env_removed = br.build_client_env('', base={'MYSQL_PWD': 'old', 'PATH': 'x'})
    assert 'MYSQL_PWD' not in env_removed and env_removed['PATH'] == 'x'
    env_none = br.build_client_env(None, base={'MYSQL_PWD': 'old'})
    assert 'MYSQL_PWD' not in env_none


def test_find_mysql_client_explicit(tmp_path, monkeypatch):
    fake = tmp_path / 'mysqldump.exe'
    fake.write_bytes(b'fake')
    assert br.find_mysql_client('mysqldump', explicit=str(fake)) == str(fake.resolve())
    with pytest.raises(br.BackupError):
        br.find_mysql_client('mysqldump', explicit=str(tmp_path / 'missing.exe'))
    # 名字足够冷门，不应在 PATH/Program Files 命中
    assert br.find_mysql_client('chatbi-definitely-not-a-real-mysql-client') is None


def test_cli_restore_mysql_same_db_guard_offline(tmp_path, capsys):
    dump = tmp_path / 'finance.sql'
    dump.write_text('-- fake dump\n', encoding='utf-8')
    rc = br.main(['restore-mysql', '--backup', str(dump),
                  '--source-db', 'finance_chatbi', '--target-db', 'finance_chatbi'])
    assert rc == 2
    err = capsys.readouterr().err
    assert '拒绝恢复到与源库同名' in err and '--allow-same-db' in err

    rc = br.main(['restore-mysql', '--backup', str(dump),
                  '--source-db', 'finance_chatbi', '--target-db', 'mysql'])
    assert rc == 2
    assert '系统库' in capsys.readouterr().err


def test_cli_restore_mysql_meta_source_guard_and_sha_offline(tmp_path, capsys):
    dump = tmp_path / 'finance.sql'
    dump.write_text('-- fake dump\n', encoding='utf-8')
    meta = {'kind': 'mysql_backup', 'source_db': 'finance_chatbi',
            'backup_file': {'sha256': br.sha256_file(str(dump))}, 'tables': {}}
    meta_path = br.sidecar_meta_path(str(dump))
    Path(meta_path).write_text(json.dumps(meta), encoding='utf-8')

    # 命令行 source-db 写别的库，但元数据记录源库为 finance_chatbi，仍应拒绝同名目标
    rc = br.main(['restore-mysql', '--backup', str(dump),
                  '--source-db', 'some_other_db', '--target-db', 'finance_chatbi'])
    assert rc == 2
    assert '--allow-same-db' in capsys.readouterr().err

    # sha256 不一致：在连接数据库前就失败（退出码 1）
    _tamper_meta_sha(dump, Path(meta_path))
    rc = br.main(['restore-mysql', '--backup', str(dump),
                  '--source-db', 'finance_chatbi', '--target-db', 'chatbi_restore_drill_tmp'])
    assert rc == 1
    assert 'sha256 校验失败' in capsys.readouterr().err


# ---------------------------------------------------------------------------
# SQLite 备份 / 恢复
# ---------------------------------------------------------------------------
def test_backup_sqlite_and_restore_roundtrip(tmp_path):
    db = _make_state_db(tmp_path / 'state.sqlite')
    out = tmp_path / 'backup' / 'state_backup.sqlite'
    result = br.backup_sqlite(str(db), str(out))
    assert result['ok'] is True
    assert out.is_file() and out.stat().st_size > 0
    assert result['backup_file']['sha256'] == br.sha256_file(str(out))
    assert result['backup_file']['size_bytes'] == out.stat().st_size
    assert result['integrity_check'] == ['ok']
    assert result['tables'] == {'audit': 4, 'empty_t': 0, 'jobs': 3}
    assert result['rows_total'] == 7 and result['table_count'] == 3
    assert result['duration_seconds'] >= 0
    meta_path = out.with_name(out.name + '.meta.json')
    assert Path(result['meta_path']) == meta_path and meta_path.is_file()
    meta = json.loads(meta_path.read_text(encoding='utf-8'))
    assert meta['tables'] == result['tables']
    assert meta['backup_file']['sha256'] == result['backup_file']['sha256']

    target = tmp_path / 'restore' / 'restored.sqlite'
    restored = br.restore_sqlite(str(out), str(target), protected_paths=[])
    assert restored['ok'] is True
    assert restored['target_updated'] is True and restored['target_existed'] is False
    assert restored['integrity_check'] == ['ok']
    assert restored['counts_verified'] is True and restored['sha256_verified'] is True
    assert restored['missing_tables'] == [] and restored['extra_tables'] == []
    assert restored['mismatched_tables'] == []
    assert restored['rows_expected_total'] == restored['rows_restored_total'] == 7
    assert all(r['match'] and r['status'] == 'ok' for r in restored['table_verification'])
    assert target.is_file()

    con = sqlite3.connect(str(target))
    try:
        assert con.execute("SELECT payload FROM jobs WHERE job_id='j1'").fetchone()[0] == '中文 payload'
        assert con.execute('SELECT COUNT(*) FROM audit').fetchone()[0] == 4
    finally:
        con.close()
    # 源库仍可正常读取
    con = sqlite3.connect(str(db))
    try:
        assert con.execute('SELECT COUNT(*) FROM jobs').fetchone()[0] == 3
    finally:
        con.close()


def test_backup_sqlite_with_live_wal_writer_and_unicode_path(tmp_path):
    folder = tmp_path / '中文 目录 with space'
    folder.mkdir()
    db = _make_state_db(folder / 'chatbi state.sqlite')
    live = sqlite3.connect(str(db))
    try:
        live.execute('PRAGMA journal_mode=WAL')
        live.execute("INSERT INTO jobs VALUES ('j4', 'running', 'live row')")
        live.commit()
        out = folder / '备份 state.sqlite'
        result = br.backup_sqlite(str(db), str(out))
        assert result['integrity_check'] == ['ok']
        assert result['tables']['jobs'] == 4
        # 在线备份不应影响正在写入的连接
        live.execute("INSERT INTO jobs VALUES ('j5', 'done', 'after backup')")
        live.commit()
        assert live.execute('SELECT COUNT(*) FROM jobs').fetchone()[0] == 5
    finally:
        live.close()
    restored = br.restore_sqlite(str(out), str(folder / '恢复 state.sqlite'), protected_paths=[])
    assert restored['ok'] is True and restored['rows_restored_total'] == 8


def test_backup_sqlite_guards_and_overwrite(tmp_path):
    db = _make_state_db(tmp_path / 'state.sqlite')
    with pytest.raises(br.BackupError):
        br.backup_sqlite(str(tmp_path / 'missing.sqlite'), str(tmp_path / 'out.sqlite'))
    with pytest.raises(br.GuardError):
        br.backup_sqlite(str(db), str(db))
    out = tmp_path / 'out.sqlite'
    first = br.backup_sqlite(str(db), str(out))
    with pytest.raises(br.GuardError):
        br.backup_sqlite(str(db), str(out))
    second = br.backup_sqlite(str(db), str(out), overwrite=True)
    assert second['ok'] is True
    # 覆盖后 sidecar 与文件保持一致
    meta = json.loads(Path(br.sidecar_meta_path(str(out))).read_text(encoding='utf-8'))
    assert meta['backup_file']['sha256'] == br.sha256_file(str(out)) == second['backup_file']['sha256']
    assert first['backup_file']['sha256'] != '' and second['backup_file']['sha256'] != ''


def test_restore_sqlite_guards(tmp_path):
    db = _make_state_db(tmp_path / 'state.sqlite')
    out = tmp_path / 'state_backup.sqlite'
    br.backup_sqlite(str(db), str(out))

    # 目标不能等于备份文件
    with pytest.raises(br.GuardError):
        br.restore_sqlite(str(out), str(out), protected_paths=[])
    # 目标已存在默认拒绝
    existing = tmp_path / 'existing.sqlite'
    existing.write_bytes(b'old')
    with pytest.raises(br.GuardError) as exc:
        br.restore_sqlite(str(out), str(existing), protected_paths=[])
    assert '--overwrite' in str(exc.value)
    # 受保护的生产路径默认拒绝（即使目标不存在）
    protected_target = tmp_path / 'prod_state.sqlite'
    with pytest.raises(br.GuardError) as exc:
        br.restore_sqlite(str(out), str(protected_target), protected_paths=[str(protected_target)])
    assert '--allow-overwrite-prod' in str(exc.value)
    # 显式放行后可恢复
    res = br.restore_sqlite(str(out), str(protected_target), protected_paths=[str(protected_target)],
                            allow_prod_overwrite=True)
    assert res['ok'] is True and protected_target.is_file()
    # 备份不存在
    with pytest.raises(br.BackupError):
        br.restore_sqlite(str(tmp_path / 'nope.sqlite'), str(tmp_path / 't.sqlite'), protected_paths=[])


def test_restore_sqlite_overwrite_and_tamper(tmp_path):
    db = _make_state_db(tmp_path / 'state.sqlite')
    out = tmp_path / 'state_backup.sqlite'
    br.backup_sqlite(str(db), str(out))

    target = tmp_path / 'restored.sqlite'
    target.write_bytes(b'stale content')
    res = br.restore_sqlite(str(out), str(target), overwrite=True, protected_paths=[])
    assert res['ok'] is True and res['target_existed'] is True and res['target_updated'] is True
    con = sqlite3.connect(str(target))
    try:
        assert con.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        assert con.execute('SELECT COUNT(*) FROM jobs').fetchone()[0] == 3
    finally:
        con.close()

    # sidecar sha256 被篡改 -> 拒绝恢复，目标不被修改
    meta_path = Path(br.sidecar_meta_path(str(out)))
    original_meta = meta_path.read_text(encoding='utf-8')
    _tamper_meta_sha(out, meta_path)
    target2 = tmp_path / 'restored2.sqlite'
    with pytest.raises(br.BackupError) as exc:
        br.restore_sqlite(str(out), str(target2), protected_paths=[])
    assert 'sha256 校验失败' in str(exc.value)
    assert not target2.exists()
    meta_path.write_text(original_meta, encoding='utf-8')

    # 元数据行数与备份不一致 -> 校验失败，不产出目标文件
    meta = json.loads(original_meta)
    meta['tables']['jobs'] = 999
    meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding='utf-8')
    target3 = tmp_path / 'restored3.sqlite'
    bad = br.restore_sqlite(str(out), str(target3), protected_paths=[])
    assert bad['ok'] is False and bad['target_updated'] is False and bad['target_existed'] is False
    assert 'jobs' in bad['mismatched_tables']
    assert not target3.exists()
    meta_path.write_text(original_meta, encoding='utf-8')

    # 备份文件损坏 -> BackupError
    corrupt = tmp_path / 'corrupt.sqlite'
    corrupt.write_bytes(b'not a sqlite database at all')
    with pytest.raises(br.BackupError):
        br.restore_sqlite(str(corrupt), str(tmp_path / 'restored4.sqlite'), protected_paths=[])


def test_cli_sqlite_roundtrip_and_guards(tmp_path, capsys):
    db = _make_state_db(tmp_path / 'state.sqlite')
    out = tmp_path / 'cli_backup.sqlite'
    json1 = tmp_path / 'backup_result.json'
    rc = br.main(['backup-sqlite', '--source', str(db), '--output', str(out),
                  '--json-out', str(json1)])
    assert rc == 0
    printed = json.loads(capsys.readouterr().out)
    saved = json.loads(json1.read_text(encoding='utf-8'))
    assert printed['kind'] == 'sqlite_backup' and saved['ok'] is True
    assert saved['backup_file']['sha256'] == printed['backup_file']['sha256']

    target = tmp_path / 'cli_restored.sqlite'
    json2 = tmp_path / 'restore_result.json'
    rc = br.main(['restore-sqlite', '--backup', str(out), '--target', str(target),
                  '--json-out', str(json2)])
    assert rc == 0
    printed2 = json.loads(capsys.readouterr().out)
    saved2 = json.loads(json2.read_text(encoding='utf-8'))
    assert printed2['ok'] is True and saved2['target_updated'] is True
    assert saved2['integrity_check'] == ['ok'] and saved2['counts_verified'] is True

    # 目标已存在且未加 --overwrite -> 护栏拒绝，退出码 2
    rc = br.main(['restore-sqlite', '--backup', str(out), '--target', str(target)])
    assert rc == 2
    assert '--overwrite' in capsys.readouterr().err

    # 缺少必填参数 -> argparse 退出码 2
    with pytest.raises(SystemExit) as exc:
        br.main(['restore-sqlite', '--backup', str(out)])
    assert exc.value.code == 2


# ---------------------------------------------------------------------------
# Qdrant 离线部分（不发起真实请求）
# ---------------------------------------------------------------------------
def test_qdrant_offline_guards_and_manifest(tmp_path, monkeypatch):
    # 生产 rag_index_qdrant/ 不入库（CI 不存在），用临时 manifest 验证读取逻辑
    manifest = tmp_path / 'index_manifest.json'
    manifest.write_text(json.dumps({'collection': 'chatbi_kb_475fc34f'}), encoding='utf-8')
    monkeypatch.setattr(br, 'REPO_QDRANT_MANIFEST', str(manifest))
    assert br._manifest_collection() == 'chatbi_kb_475fc34f'
    monkeypatch.setattr(br, 'REPO_QDRANT_MANIFEST', str(tmp_path / 'missing.json'))
    assert br._manifest_collection() is None

    info = {'config': {'params': {'vectors': {'size': 1024, 'distance': 'Euclid'}}}}
    assert br._vector_params(info) == (1024, 'Euclid')
    assert br._vector_params({}) == (None, None)

    with pytest.raises(br.GuardError):
        br.snapshot_qdrant(url='', output=str(tmp_path / 'x.snapshot'))
    with pytest.raises(br.GuardError):
        br.snapshot_qdrant(url='http://127.0.0.1:9', collection='bad name',
                           output=str(tmp_path / 'x.snapshot'))

    with pytest.raises(br.BackupError):
        br.restore_qdrant(url='http://127.0.0.1:9', snapshot=str(tmp_path / 'missing.snapshot'))

    # 元数据 sha256 不一致在发起网络请求前失败
    snap = tmp_path / 'fake.snapshot'
    snap.write_bytes(b'fake-snapshot-bytes')
    meta = {'kind': 'qdrant_snapshot', 'collection': 'chatbi_kb_475fc34f',
            'snapshot_file': {'sha256': '0' * 64}}
    Path(br.sidecar_meta_path(str(snap))).write_text(json.dumps(meta), encoding='utf-8')
    with pytest.raises(br.BackupError) as exc:
        br.restore_qdrant(url='http://127.0.0.1:9', snapshot=str(snap))
    assert 'sha256 校验失败' in str(exc.value)

    # 元数据 collection 非法也在联网前被护栏拒绝
    meta['snapshot_file']['sha256'] = br.sha256_file(str(snap))
    meta['collection'] = 'bad collection'
    Path(br.sidecar_meta_path(str(snap))).write_text(json.dumps(meta), encoding='utf-8')
    with pytest.raises(br.GuardError):
        br.restore_qdrant(url='http://127.0.0.1:9', snapshot=str(snap))
