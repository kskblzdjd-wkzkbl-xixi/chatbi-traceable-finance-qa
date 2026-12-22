# -*- coding: utf-8 -*-
"""向量库持续更新工作流（09）：dry-run 校验、策略拦截、增量 apply、历史、回滚、探针失败自动回滚。"""
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest
from langchain_core.embeddings import Embeddings

ROOT = Path(__file__).resolve().parents[1]


def _load_script():
    spec = importlib.util.spec_from_file_location('update_kb_script', ROOT / 'scripts' / 'update_kb.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


UKB = _load_script()

CORPUS_V1 = [
    {'text': '对甲签证采用三方确认：甲方、乙方、监理方共同确认合同外工程量增减。', 'source': '57号口径', 'topic': '签证'},
    {'text': '付款核心原则是先票后付；借款、水电费可预付。', 'source': '50号调研', 'topic': '付款'},
    {'text': '发票管理须合规，业务应与票据一致，以防范税务风险。', 'source': '57号口径', 'topic': '发票'},
]
NEW_CHUNK = {'text': '新增语料：项目周报须按里程碑汇报健康度。', 'source': '外部素材·项目云手册', 'topic': '项目周报'}


class CountingEmbeddings(Embeddings):
    def __init__(self, dim=8, seed=0, fail_query=False):
        self.dim, self.seed = dim, seed
        self.fail_query = fail_query
        self.doc_calls = 0
        self.query_calls = 0

    def reset(self):
        self.doc_calls = 0
        self.query_calls = 0

    def _vec(self, text):
        return [int.from_bytes(hashlib.sha256(f'{self.seed}:{i}:{text}'.encode()).digest()[:4], 'big') / 2**32
                for i in range(self.dim)]

    def embed_documents(self, texts):
        texts = list(texts)
        self.doc_calls += 1
        return [self._vec(t) for t in texts]

    def embed_query(self, text):
        if self.fail_query:
            raise RuntimeError('query embedding unavailable')
        self.query_calls += 1
        return self._vec(text)


def _write_corpus(tmp_path, name, corpus):
    p = tmp_path / name
    p.write_text(json.dumps(corpus, ensure_ascii=False), encoding='utf-8')
    return str(p)


def _run(argv, emb):
    return UKB.main(argv, embeddings=emb)


def _manifest(qdir):
    return json.loads((qdir / 'index_manifest.json').read_text(encoding='utf-8'))


def _history(qdir):
    p = qdir / 'update_history.jsonl'
    if not p.exists():
        return []
    return [json.loads(x) for x in p.read_text(encoding='utf-8').splitlines() if x.strip()]


def test_dry_run_default_and_policy_reject(tmp_path, capsys):
    fdir, qdir = tmp_path / 'faiss', tmp_path / 'qdrant'
    emb = CountingEmbeddings()
    cf = _write_corpus(tmp_path, 'c1.json', CORPUS_V1)

    rc = _run(['--backend', 'qdrant', '--corpus-json', cf,
               '--faiss-dir', str(fdir), '--qdrant-dir', str(qdir)], emb)
    assert rc == 0
    out = capsys.readouterr().out
    assert 'DRY-RUN' in out and 'policy PASS' in out and '未调用 embedding' in out
    assert emb.doc_calls == 0 and emb.query_calls == 0
    assert not qdir.exists()

    # 违规语料（原始数据来源）必须被拒绝，不写盘
    bad = CORPUS_V1 + [{'text': 'sec_fsds_clean 原始行数据 12345', 'source': 'sec_fsds_clean', 'topic': 'revenue'}]
    cf_bad = _write_corpus(tmp_path, 'bad.json', bad)
    rc2 = _run(['--backend', 'qdrant', '--corpus-json', cf_bad, '--json',
                '--faiss-dir', str(fdir), '--qdrant-dir', str(qdir)], emb)
    assert rc2 == 2
    rep = json.loads(capsys.readouterr().out)
    assert rep['status'] == 'policy_rejected'
    assert rep['policy_violations']
    assert not (qdir / 'index_manifest.json').exists()


def test_apply_noop_incremental_history_and_rollback(tmp_path, capsys):
    fdir, qdir = tmp_path / 'faiss', tmp_path / 'qdrant'
    emb = CountingEmbeddings()
    cf1 = _write_corpus(tmp_path, 'v1.json', CORPUS_V1)
    base = ['--backend', 'qdrant', '--faiss-dir', str(fdir), '--qdrant-dir', str(qdir)]

    # 首次 apply：全量 + 探针（默认开）通过
    rc = _run(base + ['--apply', '--corpus-json', cf1], emb)
    assert rc == 0, capsys.readouterr().out
    assert emb.doc_calls == 1
    m = _manifest(qdir)
    assert m['count'] == 3 and m['collection']
    hist = _history(qdir)
    assert hist[-1]['action'] == 'update' and hist[-1]['status'] == 'updated'
    assert hist[-1]['probe_ok'] is True and hist[-1]['mode'] == 'full'
    assert hist[-1]['batch_id'].startswith('kb-')
    # 首次无备份（之前没有索引）
    assert not (qdir / '_backups').exists() or not any((qdir / '_backups').iterdir())

    # 第二次同语料：noop，0 次文档 embedding，历史追加
    emb.reset()
    rc2 = _run(base + ['--apply', '--no-probe', '--corpus-json', cf1], emb)
    assert rc2 == 0
    assert emb.doc_calls == 0
    hist = _history(qdir)
    assert len(hist) == 2 and hist[-1]['mode'] == 'noop'

    # 追加一块：增量 + 更新前备份
    emb.reset()
    cf2 = _write_corpus(tmp_path, 'v2.json', CORPUS_V1 + [NEW_CHUNK])
    rc3 = _run(base + ['--apply', '--no-probe', '--corpus-json', cf2], emb)
    assert rc3 == 0
    assert emb.doc_calls == 1
    assert _manifest(qdir)['count'] == 4
    hist = _history(qdir)
    assert hist[-1]['mode'] == 'incremental' and hist[-1]['added'] == 1
    assert hist[-1]['backup']
    backups = list((qdir / '_backups').iterdir())
    assert len(backups) == 1

    # 回滚 latest → manifest 回到 3 块
    rc4 = _run(base + ['--rollback', 'latest'], emb)
    assert rc4 == 0
    assert _manifest(qdir)['count'] == 3
    hist = _history(qdir)
    assert hist[-1]['action'] == 'rollback' and hist[-1]['status'] == 'rolled_back'

    # 回滚后再 apply 新语料：仍能增量恢复
    emb.reset()
    rc5 = _run(base + ['--apply', '--no-probe', '--corpus-json', cf2], emb)
    assert rc5 == 0 and _manifest(qdir)['count'] == 4


def test_probe_failure_auto_rollback(tmp_path, capsys):
    fdir, qdir = tmp_path / 'faiss', tmp_path / 'qdrant'
    emb = CountingEmbeddings()
    cf1 = _write_corpus(tmp_path, 'v1.json', CORPUS_V1)
    cf2 = _write_corpus(tmp_path, 'v2.json', CORPUS_V1 + [NEW_CHUNK])
    base = ['--backend', 'qdrant', '--faiss-dir', str(fdir), '--qdrant-dir', str(qdir)]

    assert _run(base + ['--apply', '--no-probe', '--corpus-json', cf1], emb) == 0
    assert _manifest(qdir)['count'] == 3

    # 第二次 apply：embedding 新增成功，但探针 embed_query 失败 → 自动回滚到 3 块
    bad_emb = CountingEmbeddings(fail_query=True)
    rc = _run(base + ['--apply', '--corpus-json', cf2], bad_emb)
    assert rc == 1
    assert bad_emb.doc_calls == 1  # 增量写入确实发生了
    assert _manifest(qdir)['count'] == 3  # 已回滚
    hist = _history(qdir)
    assert hist[-1]['status'] == 'probe_failed_rolled_back'
    assert hist[-1]['probe_ok'] is False


def test_faiss_backend_apply_and_history(tmp_path, capsys):
    fdir, qdir = tmp_path / 'faiss', tmp_path / 'qdrant'
    emb = CountingEmbeddings()
    cf = _write_corpus(tmp_path, 'v1.json', CORPUS_V1)
    rc = _run(['--backend', 'faiss', '--apply', '--no-probe', '--corpus-json', cf,
               '--faiss-dir', str(fdir), '--qdrant-dir', str(qdir)], emb)
    assert rc == 0
    assert (fdir / 'index.faiss').exists() and (fdir / 'index_manifest.json').exists()
    assert _manifest(fdir)['count'] == 3
    assert _history(fdir)[-1]['backend'] == 'faiss'
    # --history 输出
    capsys.readouterr()
    rc_h = _run(['--backend', 'faiss', '--history',
                 '--faiss-dir', str(fdir), '--qdrant-dir', str(qdir)], emb)
    assert rc_h == 0
    assert '历史' in capsys.readouterr().out


def test_backup_skips_qdrant_lock_file(tmp_path):
    idx = tmp_path / 'qdrant_idx'
    qd = idx / 'qdrant_data' / 'collection'
    qd.mkdir(parents=True)
    (qd / 'data.bin').write_bytes(b'x')
    (idx / 'qdrant_data' / '.lock').write_text('lock')
    (idx / 'index_manifest.json').write_text('{}', encoding='utf-8')
    bdir = UKB.create_backup(str(idx), 'qdrant', reason='test')
    assert bdir and (Path(bdir) / 'qdrant_data' / 'collection' / 'data.bin').exists()
    assert not (Path(bdir) / 'qdrant_data' / '.lock').exists()
