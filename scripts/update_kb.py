#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""向量知识库持续更新工作流（97 计划 08/09）。

能力：
  - 校验语料是否符合 rag_policy（来源白名单 / 原始明细拒绝 / 长度限制），不合规直接拒绝；
  - dry-run（默认）：只算 diff 与受影响 topic / 检索评测题，不调用 embedding、不写盘；
  - --apply：自动备份 → 增量更新（Qdrant 或 FAISS）→ 检索探针 → 失败自动回滚；
  - --rollback [latest|备份名]：恢复到指定备份；
  - --history：查看更新历史（index_dir/update_history.jsonl）；
  - 支持 `--corpus-json` 传入新一批语料（否则用 rag_corpus.CORPUS）；
  - 记录 batch_id（语料内容指纹）、backend、embed_model/embed_provider、统计与结果。

用法：
  python scripts/update_kb.py                          # dry-run（默认）
  python scripts/update_kb.py --apply --backend qdrant
  python scripts/update_kb.py --apply --no-probe
  python scripts/update_kb.py --rollback latest
  python scripts/update_kb.py --history
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import incremental_index  # noqa: E402
import qdrant_index  # noqa: E402
import rag_policy  # noqa: E402
import settings  # noqa: E402
import vector_store  # noqa: E402
from rag_corpus import domain_of  # noqa: E402

BACKUP_DIR_NAME = '_backups'
HISTORY_FILENAME = 'update_history.jsonl'
PROBE_QUERIES = [
    '对甲签证为什么要三方确认？',
    '付款流程是先票后付吗？',
    '项目健康度报告看哪些指标？',
]
EVAL_RETRIEVAL_PATH = ROOT / 'evals' / 'eval_retrieval.py'


# ---------------- 语料 / 计划 ----------------
def load_corpus(corpus_json: str = '') -> list[dict]:
    if corpus_json:
        data = json.loads(Path(corpus_json).read_text(encoding='utf-8'))
        if isinstance(data, dict):
            data = data.get('corpus', [])
        if not isinstance(data, list):
            raise ValueError('corpus-json 必须是知识块列表或 {"corpus": [...]}')
        return data
    from rag_corpus import CORPUS
    return list(CORPUS)


def corpus_batch_id(corpus: list[dict]) -> str:
    h = hashlib.sha256()
    for c in corpus or []:
        if not isinstance(c, dict):
            continue
        h.update((c.get('source', '') + '\x1f' + c.get('topic', '') + '\x1f'
                  + (c.get('text', '') or '')).encode('utf-8'))
    return 'kb-' + h.hexdigest()[:16]


def load_eval_cases(path: Path = EVAL_RETRIEVAL_PATH) -> list[tuple]:
    try:
        tree = ast.parse(path.read_text(encoding='utf-8'))
    except Exception:
        return []
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == 'CASES' for t in node.targets):
            try:
                return [(q, list(w)) for q, w in ast.literal_eval(node.value)]
            except Exception:
                return []
    return []


def _load_manifest(backend: str, faiss_dir: str, qdrant_dir: str):
    if backend == 'qdrant':
        return qdrant_index.load_manifest(qdrant_dir)
    return incremental_index.load_manifest(faiss_dir)


def compute_plan(corpus: list[dict], backend: str, faiss_dir: str, qdrant_dir: str) -> dict:
    records = incremental_index.build_chunk_records(corpus, domain_of)
    old = _load_manifest(backend, faiss_dir, qdrant_dir)
    plan = {
        'backend': backend,
        'mode': 'full',
        'fallback_reason': None,
        'total': len(records),
        'unchanged': 0, 'added': len(records), 'modified': 0, 'deleted': 0,
        'affected_topics': [], 'trigger_eval': True,
        'affected_eval_cases': [],
        'has_existing_index': old is not None,
    }
    old_chunks = (old or {}).get('chunks') or []
    if old is not None:
        # 与真实更新共用同一套「是否可增量」判断（model/provider/版本/集合一致性）
        if backend == 'qdrant':
            eligible, reason = qdrant_index._check_eligible(
                qdrant_dir, old, settings.EMBED_MODEL, settings.EMBED_PROVIDER,
                qdrant_index.CONFIG_VERSION)
        else:
            eligible, reason = incremental_index._check_incremental_eligible(
                faiss_dir, old, settings.EMBED_MODEL, settings.EMBED_PROVIDER,
                incremental_index.CONFIG_VERSION)
        old_snap = [{'text_hash': c['content_hash'], 'source': c.get('source', ''),
                     'topic': c.get('topic', '')} for c in old_chunks]
        td = rag_policy.diff_snapshots(old_snap, rag_policy.snapshot_corpus(corpus))
        plan['affected_topics'] = td['affected_topics']
        plan['trigger_eval'] = td['trigger_retrieval_eval']
        if not eligible:
            plan['mode'] = 'full'
            plan['fallback_reason'] = reason
        else:
            diff = incremental_index._classify_changes(records, old_chunks)
            plan.update({
                'mode': 'noop' if not diff['to_add'] and not diff['remove_ids'] else 'incremental',
                'unchanged': len(diff['unchanged']),
                'added': diff['added'], 'modified': diff['modified'], 'deleted': diff['deleted'],
            })
    else:
        plan['affected_topics'] = sorted({c.get('topic', '') for c in records if c.get('topic')})
    if plan['trigger_eval'] and plan['affected_topics']:
        matched = rag_policy.affected_eval_cases(plan['affected_topics'], load_eval_cases())
        plan['affected_eval_cases'] = [q for q, _ in matched]
    return plan


# ---------------- 备份 / 回滚 ----------------
def _backup_root(index_dir: str) -> str:
    return os.path.join(index_dir, BACKUP_DIR_NAME)


def _qdrant_server_mode() -> bool:
    return qdrant_index.is_server_mode()


def _create_server_snapshot(index_dir: str) -> dict:
    """Server 模式尝试创建 Qdrant 集合快照，结果写入 backup_meta.json 供人工恢复参考。"""
    try:
        manifest = qdrant_index.load_manifest(index_dir) or {}
    except Exception:
        manifest = {}
    collection = manifest.get('collection') or ''
    if not collection:
        return {'error': 'manifest 缺少 collection，未创建服务端快照'}
    client = None
    try:
        client = qdrant_index.open_client(index_dir)
        snap = client.create_snapshot(collection, wait=True)
        name = getattr(snap, 'name', None)
        if not name and isinstance(snap, dict):
            name = snap.get('name')
        return {'collection': collection, 'name': name}
    except Exception as e:
        return {'collection': collection, 'error': str(e)[:200]}
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass


def create_backup(index_dir: str, backend: str, reason: str = 'pre_update') -> str | None:
    manifest = os.path.join(index_dir, 'index_manifest.json')
    meta = os.path.join(index_dir, 'index_meta.json')
    server_mode = backend == 'qdrant' and _qdrant_server_mode()
    payload = {
        'ts': time.strftime('%Y-%m-%d %H:%M:%S'),
        'backend': backend,
        'reason': reason,
    }
    names = ['index_manifest.json', 'index_meta.json']
    if backend == 'qdrant':
        if server_mode:
            # Server 模式集合数据在远端：绝不把本地可能过期的 qdrant_data 当作服务端备份
            payload['server_mode'] = True
            payload['local_data_backed_up'] = False
        else:
            names.append(qdrant_index.QDRANT_SUBDIR)
    else:
        names += ['index.faiss', 'index.pkl']
    if not any(os.path.exists(os.path.join(index_dir, n)) for n in names):
        return None
    ts = time.strftime('%Y%m%d_%H%M%S')
    bdir = os.path.join(_backup_root(index_dir), f'{ts}_{backend}')
    suffix = 1
    while os.path.exists(bdir):
        suffix += 1
        bdir = os.path.join(_backup_root(index_dir), f'{ts}_{backend}_{suffix}')
    os.makedirs(bdir, exist_ok=False)
    for n in names:
        src = os.path.join(index_dir, n)
        dst = os.path.join(bdir, n)
        if os.path.isdir(src):
            # Qdrant 本地模式会锁住 qdrant_data/.lock；备份快照必须跳过锁文件
            shutil.copytree(src, dst, ignore=shutil.ignore_patterns('.lock'))
        elif os.path.exists(src):
            shutil.copy2(src, dst)
    if server_mode:
        payload['qdrant_snapshot'] = _create_server_snapshot(index_dir)
    with open(os.path.join(bdir, 'backup_meta.json'), 'w', encoding='utf-8') as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    return bdir


def _resolve_backup(index_dir: str, which: str = 'latest') -> str:
    root = _backup_root(index_dir)
    if not os.path.isdir(root):
        raise FileNotFoundError(f'没有备份目录: {root}')
    dirs = sorted([d for d in os.listdir(root) if os.path.isdir(os.path.join(root, d))])
    if not dirs:
        raise FileNotFoundError(f'没有可用备份: {root}')
    if which in ('latest', '', None):
        return os.path.join(root, dirs[-1])
    cand = os.path.join(root, which)
    if os.path.isdir(cand):
        return cand
    matches = [d for d in dirs if which in d]
    if len(matches) == 1:
        return os.path.join(root, matches[0])
    raise FileNotFoundError(f'找不到备份: {which}（现有: {dirs}）')


def restore_backup(index_dir: str, backup_dir: str) -> str:
    meta_path = os.path.join(backup_dir, 'backup_meta.json')
    meta = {}
    if os.path.exists(meta_path):
        try:
            with open(meta_path, encoding='utf-8') as f:
                meta = json.load(f) or {}
        except Exception:
            meta = {}
    backend = meta.get('backend', 'faiss')
    if backend == 'qdrant' and (meta.get('server_mode') or _qdrant_server_mode()):
        # 安全护栏：Server 模式绝不复制/覆盖本地 qdrant_data 来假装恢复远程集合
        raise RuntimeError(
            'Qdrant Server 模式不支持本地目录回滚：备份未包含远程集合数据（不会用本地 qdrant_data '
            '覆盖或假装恢复服务端）。请使用 Qdrant 服务端快照恢复（例如 POST '
            '/collections/<collection>/snapshots/recover 或 qdrant 服务端快照工具）；'
            'backup_meta.json 的 qdrant_snapshot 字段记录了备份时创建的快照名供参考。')
    # 清理当前索引文件（保留 _backups）
    for n in ['index.faiss', 'index.pkl', 'index_manifest.json', 'index_meta.json',
              qdrant_index.QDRANT_SUBDIR]:
        p = os.path.join(index_dir, n)
        if os.path.isdir(p):
            shutil.rmtree(p)
        elif os.path.exists(p):
            os.remove(p)
    for n in os.listdir(backup_dir):
        if n == 'backup_meta.json':
            continue
        src = os.path.join(backup_dir, n)
        dst = os.path.join(index_dir, n)
        if os.path.isdir(src):
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)
    return backend


def _try_rollback(index_dir: str, backup_dir: str) -> str | None:
    """执行回滚；失败时返回错误信息而不是抛出（Server 模式回滚会被显式拒绝）。"""
    try:
        restore_backup(index_dir, backup_dir)
        return None
    except Exception as e:
        return str(e)[:300]


# ---------------- 更新 / 探针 ----------------
def _apply_update(corpus, backend, faiss_dir, qdrant_dir, embeddings, full=False):
    domain_fn = domain_of
    if backend == 'qdrant':
        return qdrant_index.update_qdrant_index(
            qdrant_dir, corpus, embeddings,
            embed_model=settings.EMBED_MODEL, embed_provider=settings.EMBED_PROVIDER,
            domain_fn=domain_fn, full=full)
    return incremental_index.update_index(
        faiss_dir, corpus, embeddings,
        embed_model=settings.EMBED_MODEL, embed_provider=settings.EMBED_PROVIDER,
        domain_fn=domain_fn, full=full)


def run_probe(faiss_dir, qdrant_dir, backend, embeddings, queries=None) -> dict:
    queries = queries or PROBE_QUERIES
    store = vector_store.load_store(
        faiss_dir, embeddings, qdrant_dir=qdrant_dir, backend=backend)
    results = []
    ok = True
    try:
        for q in queries:
            try:
                docs = store.similarity_search(q, k=3)
                hit = bool(docs)
                results.append({'query': q, 'hits': len(docs),
                                'top_topic': (docs[0].metadata or {}).get('topic', '') if docs else ''})
                if not hit:
                    ok = False
            except Exception as e:
                ok = False
                results.append({'query': q, 'error': str(e)[:200]})
    finally:
        if hasattr(store, 'close'):
            store.close()
    return {'ok': ok, 'queries': results}


def append_history(index_dir: str, record: dict):
    os.makedirs(index_dir, exist_ok=True)
    with open(os.path.join(index_dir, HISTORY_FILENAME), 'a', encoding='utf-8') as f:
        f.write(json.dumps(record, ensure_ascii=False) + '\n')


def read_history(index_dir: str, limit: int = 20) -> list[dict]:
    path = os.path.join(index_dir, HISTORY_FILENAME)
    if not os.path.exists(path):
        return []
    out = []
    with open(path, encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except Exception:
                    pass
    return out[-limit:]


def main(argv=None, embeddings=None) -> int:
    parser = argparse.ArgumentParser(description='CHATBI 向量知识库持续更新工作流（默认 dry-run）')
    parser.add_argument('--apply', action='store_true', help='执行更新（先备份，失败自动回滚）')
    parser.add_argument('--dry-run', action='store_true', help='只算计划（默认）')
    parser.add_argument('--full', action='store_true', help='强制全量重建')
    parser.add_argument('--backend', default='auto', choices=['auto', 'faiss', 'qdrant'])
    parser.add_argument('--faiss-dir', default=settings.RAG_INDEX_DIR)
    parser.add_argument('--qdrant-dir', default=settings.QDRANT_DIR)
    parser.add_argument('--corpus-json', default='', help='新语料 JSON（默认 rag_corpus.CORPUS）')
    parser.add_argument('--probe', dest='probe', action='store_true', default=None,
                        help='更新后跑检索探针（--apply 默认开启）')
    parser.add_argument('--no-probe', dest='probe', action='store_false')
    parser.add_argument('--rollback', nargs='?', const='latest', default=None)
    parser.add_argument('--history', action='store_true', help='列出最近更新历史')
    parser.add_argument('--history-limit', type=int, default=20)
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)

    faiss_dir = args.faiss_dir
    qdrant_dir = args.qdrant_dir
    backend = vector_store.resolve_backend(faiss_dir, qdrant_dir, backend=args.backend)

    if args.history:
        hist = read_history(qdrant_dir if backend == 'qdrant' else faiss_dir, args.history_limit)
        if args.json:
            print(json.dumps({'history': hist}, ensure_ascii=False, indent=2))
        else:
            print(f'[update_kb] 历史 {len(hist)} 条')
            for h in hist:
                print(f"  - {h.get('ts')} {h.get('action')} backend={h.get('backend')} "
                      f"mode={h.get('mode')} added={h.get('added')} modified={h.get('modified')} "
                      f"deleted={h.get('deleted')} status={h.get('status')}")
        return 0

    if args.rollback is not None:
        index_dir = qdrant_dir if backend == 'qdrant' else faiss_dir
        try:
            bdir = _resolve_backup(index_dir, args.rollback)
            restored_backend = restore_backup(index_dir, bdir)
        except (FileNotFoundError, RuntimeError) as e:
            print(f'[update_kb] 回滚失败: {e}', file=sys.stderr)
            return 2
        rec = {
            'ts': time.strftime('%Y-%m-%d %H:%M:%S'),
            'action': 'rollback', 'backend': restored_backend,
            'mode': 'rollback', 'status': 'rolled_back',
            'backup': os.path.basename(bdir),
        }
        append_history(index_dir, rec)
        if args.json:
            print(json.dumps(rec, ensure_ascii=False, indent=2))
        else:
            print(f"[update_kb] 已回滚到备份 {os.path.basename(bdir)}（backend={restored_backend}）")
        return 0

    corpus = load_corpus(args.corpus_json)
    policy = rag_policy.validate_corpus(corpus)
    plan = compute_plan(corpus, backend, faiss_dir, qdrant_dir)
    batch_id = corpus_batch_id(corpus)
    index_dir = qdrant_dir if backend == 'qdrant' else faiss_dir

    base = {
        'ts': time.strftime('%Y-%m-%d %H:%M:%S'),
        'action': 'update' if args.apply else 'dry_run',
        'backend': backend,
        'index_dir': index_dir,
        'batch_id': batch_id,
        'embed_model': settings.EMBED_MODEL,
        'embed_provider': settings.EMBED_PROVIDER,
        'policy_ok': policy['ok'],
        'total': plan['total'], 'unchanged': plan['unchanged'],
        'added': plan['added'], 'modified': plan['modified'], 'deleted': plan['deleted'],
        'mode': plan['mode'],
        'affected_topics': plan['affected_topics'],
        'affected_eval_cases': plan['affected_eval_cases'],
    }

    if not policy['ok']:
        base['status'] = 'policy_rejected'
        if args.json:
            print(json.dumps({**base, 'policy_violations': policy['violations']},
                             ensure_ascii=False, indent=2))
        else:
            print(f"[update_kb] 拒绝：语料不符合 rag_policy，{len(policy['violations'])} 项违规")
            for v in policy['violations'][:10]:
                print(f"  ! [{v['index']}] {v['source']} / {v['topic']}: {'; '.join(v['errors'])}")
        return 2

    if not args.apply:
        if args.json:
            print(json.dumps({**base, 'status': 'dry_run',
                              'policy': {'count': policy['count'], 'per_domain': policy['per_domain']}},
                             ensure_ascii=False, indent=2))
        else:
            print(f'[update_kb] DRY-RUN backend={backend} index_dir={index_dir} batch_id={batch_id}')
            print(f"- 语料 policy PASS: chunks={plan['total']}")
            print(f"- 计划: mode={plan['mode']} unchanged={plan['unchanged']} "
                  f"added={plan['added']} modified={plan['modified']} deleted={plan['deleted']}"
                  + (f" fallback={plan['fallback_reason']}"
                     if plan.get('fallback_reason') else ""))
            print(f"- 受影响 topic: {plan['affected_topics']}")
            print(f"- 受影响检索评测题: {len(plan['affected_eval_cases'])} 道")
            print('- 未调用 embedding、未写盘（加 --apply 执行）')
        return 0

    # apply 流程
    if embeddings is None:
        embeddings = settings.make_embeddings()
    backup = None
    try:
        if plan['mode'] != 'noop' and plan['has_existing_index']:
            backup = create_backup(index_dir, backend, reason='pre_update')
        stats = _apply_update(corpus, backend, faiss_dir, qdrant_dir, embeddings, full=args.full)
    except Exception as e:
        rec = {**base, 'status': 'update_error', 'error': str(e)[:300]}
        if backup:
            rollback_err = _try_rollback(index_dir, backup)
            if rollback_err:
                rec['rollback_error'] = rollback_err
            else:
                rec['status'] = 'update_error_rolled_back'
                rec['backup'] = os.path.basename(backup)
        append_history(index_dir, rec)
        if args.json:
            print(json.dumps(rec, ensure_ascii=False, indent=2))
        else:
            print(f'[update_kb] 更新失败，已回滚={rec["status"] == "update_error_rolled_back"}: '
                  f'{str(e)[:200]}', file=sys.stderr)
            if rec.get('rollback_error'):
                print(f'[update_kb] 回滚失败: {rec["rollback_error"]}', file=sys.stderr)
        return 1

    probe_result = None
    do_probe = args.probe if args.probe is not None else True
    if do_probe:
        try:
            probe_result = run_probe(faiss_dir, qdrant_dir, backend, embeddings)
        except Exception as e:
            probe_result = {'ok': False, 'error': str(e)[:200], 'queries': []}
    probe_ok = None if probe_result is None else bool(probe_result.get('ok'))

    rec = {
        **base,
        'mode_stats': stats.get('mode'),
        'unchanged': stats.get('unchanged', plan['unchanged']),
        'added': stats.get('added', plan['added']),
        'modified': stats.get('modified', plan['modified']),
        'deleted': stats.get('deleted', plan['deleted']),
        'embedded': stats.get('embedded', 0),
        'embedding_calls': stats.get('embedding_calls', 0),
        'fallback_reason': stats.get('fallback_reason'),
        'batch_id': batch_id,
        'backup': os.path.basename(backup) if backup else None,
        'probe_ok': probe_ok,
        'status': 'updated',
    }
    if probe_ok is False:
        if backup:
            rollback_err = _try_rollback(index_dir, backup)
            if rollback_err:
                rec['status'] = 'probe_failed_rollback_unavailable'
                rec['rollback_error'] = rollback_err
            else:
                rec['status'] = 'probe_failed_rolled_back'
        else:
            rec['status'] = 'probe_failed'
        append_history(index_dir, rec)
        if args.json:
            print(json.dumps({**rec, 'probe': probe_result}, ensure_ascii=False, indent=2))
        else:
            print(f'[update_kb] 检索探针失败，已回滚={rec["status"] == "probe_failed_rolled_back"}',
                  file=sys.stderr)
            if rec.get('rollback_error'):
                print(f'[update_kb] 回滚失败: {rec["rollback_error"]}', file=sys.stderr)
        return 1

    append_history(index_dir, rec)
    if args.json:
        print(json.dumps({**rec, 'probe': probe_result, 'plan_mode': plan['mode']},
                         ensure_ascii=False, indent=2))
    else:
        print(f'[update_kb] 更新完成 backend={backend} mode={stats.get("mode")} '
              f'added={stats.get("added")} modified={stats.get("modified")} '
              f'deleted={stats.get("deleted")} embedded={stats.get("embedded")} '
              f'embedding_calls={stats.get("embedding_calls")}')
        if backup:
            if backend == 'qdrant' and _qdrant_server_mode():
                snap = {}
                try:
                    with open(os.path.join(backup, 'backup_meta.json'), encoding='utf-8') as f:
                        snap = json.load(f).get('qdrant_snapshot') or {}
                except Exception:
                    snap = {}
                print(f'- 更新前已备份元数据并记录 Qdrant 服务端快照: {os.path.basename(backup)}'
                      f"（snapshot={snap.get('name') or snap.get('error')}；"
                      '服务端回滚请使用 Qdrant 快照恢复）')
            else:
                print(f'- 更新前备份: {os.path.basename(backup)}（--rollback latest 可恢复）')
        print(f'- 检索探针: {"PASS" if probe_ok else "未运行"}')
        print(f'- 历史已写入: {os.path.join(index_dir, HISTORY_FILENAME)}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
