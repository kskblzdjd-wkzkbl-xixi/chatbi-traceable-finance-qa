# -*- coding: utf-8 -*-
"""CHATBI MySQL 自动定时备份脚本（复用 scripts/backup_restore.py 的备份接口）。

特性：
  - 调用 backup_restore.backup_mysql() 完成结构+数据+视图逻辑备份，自动生成 sidecar meta
    （行数、内容摘要、sha256），进程内调用，不把密码放进命令行/子进程参数；
  - 参数可配：--interval 间隔秒数、--output-dir 输出目录、--keep 保留份数（0=不清理）、
    --method auto/mysqldump/python、--no-digest 等，也可用环境变量；
  - --once：立即备份一次后退出（推荐配合 cron / Windows 任务计划 / K8s CronJob）；
  - 不带 --once：常驻循环进程，启动即备份一次，之后每 --interval 秒执行；SIGINT/SIGTERM
    优雅退出（等待间隔可被信号立即唤醒）；单次失败只记录日志并在下个周期重试；
  - 备份文件命名 <db>_auto_<YYYYmmdd_HHMMSS>.sql，保留清理只删除同库旧 auto 备份及其 meta；
  - 凭证不硬编码：命令行 > CHATBI_BACKUP_DB_* 环境变量 > settings.DB（DB_*）；
    密码不会写入日志/输出摘要。

启动示例：
  Linux cron（每 30 分钟一次）：
    */30 * * * * cd /opt/CHATBI && /usr/bin/python3 scripts/auto_backup.py --once \\
        --output-dir /var/backups/chatbi --keep 48 >> /var/log/chatbi_backup.log 2>&1
  Windows 任务计划（每天 02:30，一次性模式）：
    schtasks /Create /TN "CHATBI Auto Backup" /SC DAILY /ST 02:30 ^
        /TR "python C:\\CHATBI\\scripts\\auto_backup.py --once --output-dir D:\\backups\\chatbi --keep 14"
  容器 sidecar（同应用镜像，仅内网，不暴露端口）：
    services:
      backup:
        image: chatbi-app
        restart: unless-stopped
        command: ["python", "scripts/auto_backup.py", "--interval", "86400",
                  "--output-dir", "/backups", "--keep", "14"]
        environment:
          DB_HOST: mysql
          DB_NAME: finance_chatbi
          CHATBI_BACKUP_DB_USER: chatbi_app        # 建议只读/最小权限备份账号
          CHATBI_BACKUP_DB_PASSWORD: ${CHATBI_APP_DB_PASSWORD}
        volumes: ["chatbi_backups:/backups"]
        depends_on: {mysql: {condition: service_healthy}}
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import threading
import time
import traceback
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import backup_restore as br  # noqa: E402

DEFAULT_INTERVAL_SECONDS = 86400
DEFAULT_KEEP = 7
DEFAULT_TIMEOUT = 1800


class Config(object):
    def __init__(self, **kw):
        self.__dict__.update(kw)

    def public(self) -> dict:
        """可安全打印/落日志的配置（不含密码）。"""
        return {
            'database': self.database,
            'host': self.host,
            'port': self.port,
            'user': self.user,
            'output_dir': self.output_dir,
            'interval': self.interval,
            'keep': self.keep,
            'method': self.method,
            'digest': self.digest,
            'timeout': self.timeout,
            'log_file': self.log_file,
        }


def _env_int(name: str, default: int) -> int:
    val = os.getenv(name)
    if val is None or str(val).strip() == '':
        return default
    try:
        return int(str(val).strip())
    except ValueError:
        return default


def resolve_config(args) -> Config:
    defaults = br._defaults()
    db = dict(defaults.get('db') or {})
    env_pw = os.getenv('CHATBI_BACKUP_DB_PASSWORD')
    password = args.password
    if password is None:
        password = env_pw if env_pw is not None else db.get('password', '')
    output_dir = args.output_dir or os.getenv('AUTO_BACKUP_DIR') or os.path.join(
        ROOT, 'data', 'backups', 'auto')
    log_file = args.log_file if args.log_file is not None else (
        os.getenv('AUTO_BACKUP_LOG') or os.path.join(output_dir, 'auto_backup.log'))
    return Config(
        database=args.source_db or os.getenv('CHATBI_BACKUP_DB_NAME')
        or db.get('database') or 'finance_chatbi',
        host=args.host or os.getenv('CHATBI_BACKUP_DB_HOST') or db.get('host', '127.0.0.1'),
        port=int(args.port or os.getenv('CHATBI_BACKUP_DB_PORT') or db.get('port', 3306)),
        user=args.user or os.getenv('CHATBI_BACKUP_DB_USER') or db.get('user', 'root'),
        password=password or '',
        output_dir=os.path.abspath(output_dir),
        interval=float(args.interval if args.interval is not None
                       else _env_int('AUTO_BACKUP_INTERVAL', DEFAULT_INTERVAL_SECONDS)),
        keep=int(args.keep if args.keep is not None
                 else _env_int('AUTO_BACKUP_KEEP', DEFAULT_KEEP)),
        method=args.method or os.getenv('AUTO_BACKUP_METHOD') or 'auto',
        mysqldump_path=args.mysqldump,
        digest=not args.no_digest,
        timeout=int(args.timeout),
        log_file=os.path.abspath(log_file) if log_file else None,
        json_out=args.json_out,
        once=bool(args.once),
    )


def setup_logger(log_file: str | None, console: bool) -> logging.Logger:
    logger = logging.getLogger('chatbi.auto_backup')
    logger.setLevel(logging.INFO)
    logger.handlers = []
    logger.propagate = False
    fmt = logging.Formatter('%(asctime)s %(levelname)s %(message)s')
    if log_file:
        parent = os.path.dirname(os.path.abspath(log_file))
        if parent:
            os.makedirs(parent, exist_ok=True)
        fh = logging.FileHandler(log_file, encoding='utf-8')
        fh.setFormatter(fmt)
        logger.addHandler(fh)
    sh = logging.StreamHandler(sys.stderr)
    sh.setFormatter(fmt)
    sh.setLevel(logging.INFO if console else logging.WARNING)
    logger.addHandler(sh)
    return logger


def prune_backups(output_dir: str, database: str, keep: int) -> list:
    """只保留同库最近 keep 份 auto 备份（.sql + .meta.json）；keep<=0 表示不清理。"""
    if keep <= 0 or not os.path.isdir(output_dir):
        return []
    prefix = f'{database}_auto_'
    candidates = []
    for name in os.listdir(output_dir):
        if not (name.startswith(prefix) and name.endswith('.sql')):
            continue
        full = os.path.join(output_dir, name)
        if os.path.isfile(full):
            candidates.append(full)
    candidates.sort(key=lambda p: (os.path.getmtime(p), os.path.basename(p)), reverse=True)
    removed = []
    for path in candidates[keep:]:
        for target in (path, path + '.meta.json'):
            try:
                if os.path.isfile(target):
                    os.remove(target)
                    removed.append(os.path.basename(target))
            except OSError:
                pass
    return removed


def run_backup_once(cfg: Config, logger: logging.Logger) -> dict:
    started_at = br.now_iso()
    t0 = time.perf_counter()
    os.makedirs(cfg.output_dir, exist_ok=True)
    ts = datetime.now().strftime('%Y%m%d_%H%M%S')
    output = os.path.join(cfg.output_dir, f'{cfg.database}_auto_{ts}.sql')
    if os.path.exists(output):
        # 同一秒内并发/重试：附加毫秒防碰撞
        output = os.path.join(
            cfg.output_dir, f'{cfg.database}_auto_{ts}_{int(time.time() * 1000) % 1000:03d}.sql')
    result = br.backup_mysql(
        source_db=cfg.database,
        output=output,
        host=cfg.host,
        port=cfg.port,
        user=cfg.user,
        password=cfg.password,
        method=cfg.method,
        mysqldump_path=cfg.mysqldump_path,
        overwrite=False,
        digest=cfg.digest,
        timeout=cfg.timeout,
    )
    if not result.get('ok'):
        raise RuntimeError(f"备份结果 ok=false: {result.get('error') or result}")
    if not os.path.isfile(output) or os.path.getsize(output) <= 0:
        raise RuntimeError(f'备份文件不存在或为空: {output}')
    meta_path = result.get('meta_path') or br.sidecar_meta_path(output)
    if not os.path.isfile(meta_path):
        raise RuntimeError(f'缺少备份元数据 sidecar: {meta_path}')
    pruned = prune_backups(cfg.output_dir, cfg.database, cfg.keep)
    return {
        'ok': True,
        'started_at': started_at,
        'finished_at': br.now_iso(),
        'duration_seconds': round(time.perf_counter() - t0, 3),
        'source_db': cfg.database,
        'host': cfg.host,
        'port': cfg.port,
        'user': cfg.user,
        'method': result.get('method'),
        'tool': result.get('tool'),
        'backup_file': result.get('backup_file'),
        'meta_path': meta_path,
        'totals': result.get('totals'),
        'keep': cfg.keep,
        'pruned_files': pruned,
    }


def run_forever(cfg: Config, logger: logging.Logger) -> int:
    stop = threading.Event()

    def _handle(signum, _frame):
        try:
            logger.info(json.dumps({
                'event': 'signal', 'signal': signum, 'action': 'graceful_shutdown_requested'},
                ensure_ascii=False))
        finally:
            stop.set()

    try:
        signal.signal(signal.SIGINT, _handle)
        if hasattr(signal, 'SIGTERM'):
            signal.signal(signal.SIGTERM, _handle)
        if hasattr(signal, 'SIGBREAK'):
            signal.signal(signal.SIGBREAK, _handle)
    except (ValueError, OSError):
        pass
    logger.info(json.dumps({'event': 'service_start', 'config': cfg.public()},
                           ensure_ascii=False))
    while not stop.is_set():
        try:
            summary = run_backup_once(cfg, logger)
            logger.info(json.dumps({'event': 'backup_ok', **summary}, ensure_ascii=False))
        except Exception as e:
            logger.error(json.dumps({
                'event': 'backup_failed', 'source_db': cfg.database,
                'host': cfg.host, 'error': str(e)[:500]}, ensure_ascii=False))
            logger.error(traceback.format_exc())
        next_at = time.time() + cfg.interval
        logger.info(json.dumps({
            'event': 'sleep', 'interval_seconds': cfg.interval,
            'next_run_at': datetime.fromtimestamp(next_at).isoformat(timespec='seconds')},
            ensure_ascii=False))
        if stop.wait(cfg.interval):
            break
    logger.info(json.dumps({'event': 'service_stop', 'source_db': cfg.database},
                           ensure_ascii=False))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description='CHATBI MySQL 自动定时备份（复用 backup_restore.backup_mysql）')
    p.add_argument('--once', action='store_true', help='立即备份一次后退出（适合 cron / 任务计划）')
    p.add_argument('--interval', type=float, default=None,
                   help=f'常驻模式备份间隔秒数（默认 env AUTO_BACKUP_INTERVAL / {DEFAULT_INTERVAL_SECONDS}）')
    p.add_argument('--output-dir', default=None,
                   help='备份输出目录（默认 env AUTO_BACKUP_DIR / data/backups/auto）')
    p.add_argument('--keep', type=int, default=None,
                   help=f'保留最近 N 份备份（默认 env AUTO_BACKUP_KEEP / {DEFAULT_KEEP}；0=不清理）')
    p.add_argument('--source-db', default=None,
                   help='源库名（默认 env CHATBI_BACKUP_DB_NAME / settings.DB.database）')
    p.add_argument('--host', default=None, help='MySQL host（默认 env CHATBI_BACKUP_DB_HOST / settings.DB.host）')
    p.add_argument('--port', type=int, default=None, help='MySQL port（默认 env CHATBI_BACKUP_DB_PORT / settings.DB.port）')
    p.add_argument('--user', default=None, help='MySQL user（默认 env CHATBI_BACKUP_DB_USER / settings.DB.user）')
    p.add_argument('--password', default=None,
                   help='MySQL password（默认 env CHATBI_BACKUP_DB_PASSWORD / settings.DB.password；不打印）')
    p.add_argument('--method', choices=('auto', 'mysqldump', 'python'), default=None,
                   help='备份方式（默认 env AUTO_BACKUP_METHOD / auto）')
    p.add_argument('--mysqldump', default=None, help='mysqldump 可执行文件路径（可选）')
    p.add_argument('--no-digest', action='store_true', help='跳过逐表内容摘要（仅统计行数）')
    p.add_argument('--timeout', type=int, default=DEFAULT_TIMEOUT, help='备份超时秒数（默认 1800）')
    p.add_argument('--log-file', default=None,
                   help='日志文件（默认 env AUTO_BACKUP_LOG / <output-dir>/auto_backup.log）')
    p.add_argument('--json-out', default=None, help='--once 成功时把结果摘要 JSON 额外写入该文件')
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    cfg = resolve_config(args)
    if not br.DB_NAME_RE.match(cfg.database or ''):
        print(f'ERROR: 源库名不合法: {cfg.database!r}', file=sys.stderr)
        return 2
    if cfg.keep < 0:
        print('ERROR: --keep 不能为负数', file=sys.stderr)
        return 2
    if not cfg.once and cfg.interval <= 0:
        print('ERROR: --interval 必须大于 0', file=sys.stderr)
        return 2
    logger = setup_logger(cfg.log_file, console=not cfg.once)
    if cfg.once:
        try:
            summary = run_backup_once(cfg, logger)
        except Exception as e:
            logger.error(json.dumps({
                'event': 'backup_failed', 'source_db': cfg.database,
                'host': cfg.host, 'error': str(e)[:500]}, ensure_ascii=False))
            logger.error(traceback.format_exc())
            print(f'ERROR: 自动备份失败: {e}', file=sys.stderr)
            return 1
        logger.info(json.dumps({'event': 'backup_ok', **summary}, ensure_ascii=False))
        if cfg.json_out:
            try:
                br._write_json(cfg.json_out, summary)
            except OSError as e:
                print(f'ERROR: 写入 --json-out 失败: {e}', file=sys.stderr)
                return 1
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    return run_forever(cfg, logger)


if __name__ == '__main__':
    sys.exit(main())
