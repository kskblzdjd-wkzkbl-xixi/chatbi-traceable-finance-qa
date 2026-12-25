# -*- coding: utf-8 -*-
"""索引文件安全 I/O：原子写、写锁、FAISS 受限反序列化与完整性校验。

- 原子写：先写临时文件并 fsync，再 os.replace 切换；失败不破坏旧文件；
- 写锁：同一索引目录只允许一个构建/更新进程（锁文件记录 pid/owner，超时可查）；
- FAISS 加载：index.pkl 用受限 Unpickler（只允许 Document/InMemoryDocstore 等白名单类型），
  并校验 manifest.files 中记录的 index.faiss / index.pkl sha256（缺失时不强制，兼容旧索引）。
"""
from __future__ import annotations

import builtins
import hashlib
import json
import os
import pickle
import shutil
import socket
import time
import uuid
from typing import Any

MANIFEST_FILENAME = 'index_manifest.json'
META_FILENAME = 'index_meta.json'
INDEX_FILES = ('index.faiss', 'index.pkl', META_FILENAME, MANIFEST_FILENAME)


class IndexIntegrityError(RuntimeError):
    """索引完整性/反序列化安全校验失败。"""


class IndexLockError(RuntimeError):
    """索引写锁被占用或等待超时。"""


def sha256_file(path: str, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _fsync_file(path: str) -> None:
    try:
        with open(path, 'rb') as f:
            os.fsync(f.fileno())
    except OSError:
        pass


def atomic_write_json(path: str, data: Any, indent: int = 2) -> None:
    """原子写 JSON：临时文件 -> fsync -> os.replace；异常时清理临时文件。"""
    path = os.path.abspath(path)
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = f'{path}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}'
    try:
        with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
            json.dump(data, f, ensure_ascii=False, indent=indent)
            f.write('\n')
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def default_lock_timeout() -> float:
    raw = os.getenv('CHATBI_INDEX_LOCK_TIMEOUT_S', '').strip()
    if not raw:
        return 30.0
    try:
        val = float(raw)
        return val if val > 0 else 30.0
    except ValueError:
        return 30.0


class FileLock:
    """基于 O_CREAT|O_EXCL 的进程级写锁（跨平台）；超时可查持有者，支持过期锁回收。"""

    def __init__(self, path: str, timeout: float | None = None,
                 stale_after: float = 1800.0, poll: float = 0.1):
        self.path = os.path.abspath(path)
        self.timeout = default_lock_timeout() if timeout is None else float(timeout)
        self.stale_after = float(stale_after)
        self.poll = float(poll)
        self.token = uuid.uuid4().hex
        self._held = False

    def _holder(self) -> dict:
        try:
            with open(self.path, encoding='utf-8') as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def acquire(self) -> 'FileLock':
        parent = os.path.dirname(self.path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        deadline = time.monotonic() + self.timeout
        payload = {
            'pid': os.getpid(),
            'token': self.token,
            'owner': os.getenv('CHATBI_INDEX_LOCK_OWNER') or socket.gethostname(),
            'acquired_at': time.time(),
        }
        while True:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                try:
                    os.write(fd, json.dumps(payload, ensure_ascii=False).encode('utf-8'))
                    os.fsync(fd)
                finally:
                    os.close(fd)
                self._held = True
                return self
            except FileExistsError:
                holder = self._holder()
                acquired_at = 0.0
                try:
                    acquired_at = float(holder.get('acquired_at') or 0.0)
                except (TypeError, ValueError):
                    pass
                if acquired_at and (time.time() - acquired_at) > self.stale_after:
                    # 过期锁（持有进程疑似已崩溃）：清理后重试
                    try:
                        os.remove(self.path)
                    except OSError:
                        pass
                    continue
                if time.monotonic() >= deadline:
                    raise IndexLockError(
                        f'索引写锁被占用: {self.path} '
                        f'(pid={holder.get("pid")}, owner={holder.get("owner")}, '
                        f'acquired_at={holder.get("acquired_at")})')
                time.sleep(self.poll)

    def release(self) -> None:
        if not self._held:
            return
        self._held = False
        holder = self._holder()
        if holder.get('token') == self.token:
            try:
                os.remove(self.path)
            except OSError:
                pass

    def __enter__(self) -> 'FileLock':
        return self.acquire()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


# ---------------------------------------------------------------------------
# FAISS 安全加载 / 原子保存
# ---------------------------------------------------------------------------
_ALLOWED_PICKLE_CLASSES = frozenset({
    ('langchain_community.docstore.in_memory', 'InMemoryDocstore'),
    ('langchain_core.documents.base', 'Document'),
    ('langchain_core.documents', 'Document'),
    ('langchain_community.docstore.document', 'Document'),
})
_ALLOWED_BUILTINS = frozenset({
    'dict', 'list', 'tuple', 'set', 'frozenset', 'str', 'bytes', 'bytearray',
    'int', 'float', 'bool', 'complex', 'slice', 'NoneType',
})


class _RestrictedUnpickler(pickle.Unpickler):
    def find_class(self, module: str, name: str):
        if (module, name) in _ALLOWED_PICKLE_CLASSES:
            return super().find_class(module, name)
        if module == 'builtins' and name in _ALLOWED_BUILTINS:
            return getattr(builtins, name)
        if module == 'collections' and name == 'OrderedDict':
            return super().find_class(module, name)
        raise pickle.UnpicklingError(f'FAISS 索引 pickle 含不允许的类型: {module}.{name}')


def load_manifest_file(index_dir: str) -> dict | None:
    try:
        with open(os.path.join(index_dir, MANIFEST_FILENAME), encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def verify_faiss_files(index_dir: str, manifest: dict | None = None) -> dict:
    """按 manifest.files 校验 index.faiss / index.pkl 的 sha256；缺失 manifest.files 时返回 {}。"""
    manifest = manifest if isinstance(manifest, dict) else load_manifest_file(index_dir)
    files = (manifest or {}).get('files')
    if not isinstance(files, dict) or not files:
        return {}
    for name in ('index.faiss', 'index.pkl'):
        expected = files.get(name)
        if not expected:
            continue
        path = os.path.join(index_dir, name)
        if not os.path.isfile(path):
            raise IndexIntegrityError(f'索引文件缺失: {path}')
        actual = sha256_file(path)
        if actual.lower() != str(expected).lower():
            raise IndexIntegrityError(
                f'索引文件 sha256 校验失败: {name} 实际={actual} 期望={expected}')
    return files


def load_faiss(index_dir: str, embeddings, manifest: dict | None = None):
    """安全加载 FAISS：校验文件哈希 + 受限 Unpickler 反序列化 index.pkl。"""
    from langchain_community.vectorstores import FAISS
    from langchain_community.vectorstores.faiss import dependable_faiss_import

    verify_faiss_files(index_dir, manifest)
    faiss = dependable_faiss_import()
    index_path = os.path.join(index_dir, 'index.faiss')
    pkl_path = os.path.join(index_dir, 'index.pkl')
    if not os.path.isfile(index_path) or not os.path.isfile(pkl_path):
        raise FileNotFoundError(f'FAISS 索引不完整: {index_dir}')
    index = faiss.read_index(index_path)
    with open(pkl_path, 'rb') as f:
        try:
            docstore, index_to_docstore_id = _RestrictedUnpickler(f).load()
        except Exception as e:
            raise IndexIntegrityError(f'FAISS 索引 pickle 反序列化被拒绝: {e}') from e
    if not isinstance(index_to_docstore_id, dict):
        raise IndexIntegrityError('FAISS 索引 index_to_docstore_id 类型非法')
    if not hasattr(docstore, 'search'):
        raise IndexIntegrityError('FAISS 索引 docstore 类型非法')
    return FAISS(embeddings, index, docstore, index_to_docstore_id)


def _cleanup(path: str) -> None:
    try:
        if os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
        elif os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def save_faiss_atomic(store, index_dir: str, manifest: dict, index_meta: dict) -> dict:
    """原子保存 FAISS 索引：临时目录写全 -> 记录 sha256 -> 逐个替换（manifest 最后），失败回滚旧文件。"""
    index_dir = os.path.abspath(index_dir)
    parent = os.path.dirname(index_dir)
    if parent:
        os.makedirs(parent, exist_ok=True)
    os.makedirs(index_dir, exist_ok=True)
    tag = f'{os.getpid()}.{uuid.uuid4().hex[:8]}'
    stage = f'{index_dir}.stage.{tag}'
    backup = f'{index_dir}.old.{tag}'
    os.makedirs(stage, exist_ok=True)
    os.makedirs(backup, exist_ok=True)
    manifest = dict(manifest or {})
    moved_old: list[str] = []
    placed_new: list[str] = []
    try:
        store.save_local(stage)
        for name in ('index.faiss', 'index.pkl'):
            _fsync_file(os.path.join(stage, name))
        manifest['files'] = {
            'index.faiss': sha256_file(os.path.join(stage, 'index.faiss')),
            'index.pkl': sha256_file(os.path.join(stage, 'index.pkl')),
        }
        atomic_write_json(os.path.join(stage, META_FILENAME), index_meta)
        atomic_write_json(os.path.join(stage, MANIFEST_FILENAME), manifest)
        for name in INDEX_FILES:
            dst = os.path.join(index_dir, name)
            if os.path.exists(dst):
                os.replace(dst, os.path.join(backup, name))
                moved_old.append(name)
        for name in INDEX_FILES:
            os.replace(os.path.join(stage, name), os.path.join(index_dir, name))
            placed_new.append(name)
        return manifest
    except Exception:
        for name in placed_new:
            _cleanup(os.path.join(index_dir, name))
        for name in moved_old:
            src = os.path.join(backup, name)
            if os.path.exists(src):
                try:
                    os.replace(src, os.path.join(index_dir, name))
                except OSError:
                    pass
        raise
    finally:
        _cleanup(stage)
        _cleanup(backup)
