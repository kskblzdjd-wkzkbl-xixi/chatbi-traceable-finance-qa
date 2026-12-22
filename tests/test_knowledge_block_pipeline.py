# -*- coding: utf-8 -*-
"""新知识块入库管线（10 号任务）：真实资产生成、policy 边界、update_kb dry-run 计划、118 基线保护。"""
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest
from langchain_core.embeddings import Embeddings

import rag_policy
from rag_corpus import CORPUS

ROOT = Path(__file__).resolve().parents[1]


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


BLK = _load('build_knowledge_blocks_script', Path('scripts') / 'build_knowledge_blocks.py')
UKB = _load('update_kb_script_for_blocks', Path('scripts') / 'update_kb.py')


class CountingEmbeddings(Embeddings):
    def __init__(self, dim=8):
        self.dim = dim
        self.doc_calls = 0
        self.query_calls = 0

    def _vec(self, text):
        return [int.from_bytes(hashlib.sha256(f'{i}:{text}'.encode()).digest()[:4], 'big') / 2**32
                for i in range(self.dim)]

    def embed_documents(self, texts):
        texts = list(texts)
        self.doc_calls += 1
        return [self._vec(t) for t in texts]

    def embed_query(self, text):
        self.query_calls += 1
        return self._vec(text)


class FailingEmbeddings(Embeddings):
    """dry-run 若误调 embedding 立即失败。"""

    def embed_documents(self, texts):
        raise AssertionError('dry-run 不应调用 embed_documents')

    def embed_query(self, text):
        raise AssertionError('dry-run 不应调用 embed_query')


def _prod_manifest_state():
    p = ROOT / 'rag_index_qdrant' / 'index_manifest.json'
    if not p.exists():
        return None
    return p.read_bytes()


def test_real_assets_generate_blocks_with_metadata():
    blocks = BLK.build_blocks()
    assert len(blocks) >= 2
    seen_types = set()
    seen_ids = set()
    for b in blocks:
        assert set(('id', 'text', 'source', 'topic', 'metadata')).issubset(b)
        assert b['id'].startswith('kbblk_') and b['id'] not in seen_ids
        seen_ids.add(b['id'])
        meta = b['metadata']
        for key in ('source', 'topic', 'domain', 'asset_type', 'version'):
            assert isinstance(meta.get(key), str) and meta[key]
        assert meta['source'] == b['source'] and meta['topic'] == b['topic']
        assert meta['source'] in rag_policy.ALLOWED_SOURCES
        assert rag_policy.validate_chunk(b) == []
        assert rag_policy.MIN_CHUNK_CHARS <= len(b['text']) <= rag_policy.MAX_CHUNK_CHARS
        assert '\t' not in b['text']
        seen_types.add(meta['asset_type'])
    assert {'metric_alias', 'quality_report'}.issubset(seen_types)
    all_text = ' '.join(b['text'] for b in blocks)
    # 文本来自真实资产内容（dim_metric_alias.json / demo_slice_v1.json）
    assert '所有者权益' in all_text and 'NetIncomeLoss' in all_text
    assert 'reconciliation_ok=True' in all_text and 'sql-slice-v1' in all_text
    # 未人工确认的候选不得作为正式口径写入
    assert 'StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest' not in all_text


def test_policy_rejects_invalid_long_and_raw_blocks():
    for src in (BLK.SOURCE_METRIC_ALIAS, BLK.SOURCE_DICTIONARY, BLK.SOURCE_TEMPLATE,
                BLK.SOURCE_QUALITY, BLK.SOURCE_PUBLIC_ADS):
        assert src in rag_policy.ALLOWED_SOURCES

    ok = BLK.make_block('指标口径说明：NetIncomeLoss 对应中文口径净利润。',
                        BLK.SOURCE_METRIC_ALIAS, '指标别名', 'metric_alias', 'v1')
    assert rag_policy.validate_chunk(ok) == []

    cases = []
    overlong = dict(ok, text='长' * (rag_policy.MAX_CHUNK_CHARS + 1))
    cases.append(overlong)
    cases.append(BLK.make_block('一段正常的知识文本内容用于校验。', '自造来源', '背景', 'doc', 'v1'))
    cases.append(BLK.make_block('sec_fsds_clean 原始明细行内容 12345', 'sec_fsds_clean', 'revenue', 'raw', 'v1'))
    cases.append(dict(ok, text='a\tb\tc\t这是一行制表符分隔的原始明细数据'))
    cases.append(dict(ok, source_row_hash='a' * 64))
    for bad in cases:
        assert rag_policy.validate_chunk(bad), f'policy 未拦截非法块: {bad}'

    report = rag_policy.validate_corpus([ok] + cases)
    assert report['ok'] is False and len(report['violations']) == len(cases)

    # 超长真实文本由管线自动切块后应全部合规
    long_text = '指标口径与质量约束说明：数据切片仅用于演示，验收口径以规则版本为准。' * 40
    chunks = BLK.chunk_text(long_text)
    assert len(chunks) >= 2
    assert all(rag_policy.MIN_CHUNK_CHARS <= len(c) <= rag_policy.MAX_CHUNK_CHARS for c in chunks)


def test_output_corpus_drives_update_kb_dry_run_without_writing(tmp_path, capsys):
    prod_before = _prod_manifest_state()
    fdir, qdir = tmp_path / 'faiss', tmp_path / 'qdrant'
    base_cf = tmp_path / 'base_corpus.json'
    base_cf.write_text(json.dumps(list(CORPUS), ensure_ascii=False), encoding='utf-8')

    # 临时目录里建一份 118 块基线索引（不触碰生产索引）
    emb = CountingEmbeddings()
    rc0 = UKB.main(['--backend', 'qdrant', '--apply', '--no-probe', '--corpus-json', str(base_cf),
                    '--faiss-dir', str(fdir), '--qdrant-dir', str(qdir)], embeddings=emb)
    assert rc0 == 0, capsys.readouterr().out
    capsys.readouterr()
    manifest_path = qdir / 'index_manifest.json'
    manifest_before = manifest_path.read_bytes()
    hist_path = qdir / 'update_history.jsonl'
    hist_before = hist_path.read_bytes()

    # 构建脚本生成快照 + 复用 update_kb 计算增量计划（不调 embedding、不写索引）
    snap = tmp_path / 'corpus_knowledge_blocks_v1.json'
    rc = BLK.main(['--output', str(snap), '--backend', 'qdrant',
                   '--faiss-dir', str(fdir), '--qdrant-dir', str(qdir), '--json'])
    assert rc == 0, capsys.readouterr().out
    report = json.loads(capsys.readouterr().out)
    n_new = report['knowledge_blocks_count']
    assert n_new >= 2 and report['base_corpus_count'] == 118
    assert report['policy_ok'] is True
    assert snap.exists()
    payload = json.loads(snap.read_text(encoding='utf-8'))
    assert payload['corpus'][:118] == list(CORPUS)  # 原有 118 块原样保留
    assert payload['knowledge_blocks_count'] == n_new
    plan = report['plan']
    assert plan['mode'] == 'incremental'
    assert (plan['added'], plan['unchanged'], plan['modified'], plan['deleted']) == (n_new, 118, 0, 0)
    assert {'指标别名', '数据质量'}.issubset(set(plan['affected_topics']))
    assert manifest_path.read_bytes() == manifest_before

    # dry-run 不写快照
    dry_snap = tmp_path / 'dry_only.json'
    rc_dry = BLK.main(['--dry-run', '--output', str(dry_snap), '--backend', 'qdrant',
                       '--faiss-dir', str(fdir), '--qdrant-dir', str(qdir), '--json'])
    assert rc_dry == 0 and not dry_snap.exists()
    capsys.readouterr()

    # update_kb --corpus-json <快照> dry-run：不写盘、不调 embedding、计划为增量新增 n_new
    rc2 = UKB.main(['--backend', 'qdrant', '--corpus-json', str(snap), '--json',
                    '--faiss-dir', str(fdir), '--qdrant-dir', str(qdir)],
                   embeddings=FailingEmbeddings())
    assert rc2 == 0, capsys.readouterr().out
    rep2 = json.loads(capsys.readouterr().out)
    assert rep2['status'] == 'dry_run' and rep2['policy_ok'] is True
    assert (rep2['added'], rep2['unchanged'], rep2['modified'], rep2['deleted']) == (n_new, 118, 0, 0)
    assert rep2['mode'] == 'incremental'
    assert manifest_path.read_bytes() == manifest_before
    assert hist_path.read_bytes() == hist_before
    assert not (qdir / '_backups').exists()

    # 不破坏现有 118 块（语料与生产 manifest 均未变）
    assert len(CORPUS) == 118
    assert rag_policy.validate_corpus(CORPUS)['count'] == 118
    assert _prod_manifest_state() == prod_before


def test_optional_public_ads_dictionary_and_required_fields(tmp_path):
    ads = {
        'schema_version': 'ads_dictionary_v1',
        'tables': [
            {
                'table': 'ads_project_summary',
                'fields': [
                    {'field': 'project_code', 'type': 'string', 'description': '项目编码'},
                    {'field': 'contract_amount', 'type': 'decimal', 'description': '合同金额'},
                ],
            }
        ],
    }
    ads_path = tmp_path / 'public_ads' / 'ads_dictionary.json'
    ads_path.parent.mkdir(parents=True)
    ads_path.write_text(json.dumps(ads, ensure_ascii=False), encoding='utf-8')

    blocks = BLK.build_blocks(inputs=[(str(ads_path), 'auto', True)])
    assert len(blocks) == 1
    b = blocks[0]
    assert b['source'] == BLK.SOURCE_PUBLIC_ADS
    assert b['topic'] == 'ads_project_summary'
    assert b['metadata']['asset_type'] == 'data_dictionary'
    assert b['metadata']['version'] == 'ads_dictionary_v1'
    assert 'project_code' in b['text'] and '项目编码' in b['text'] and '合同金额' in b['text']
    assert rag_policy.validate_chunk(b) == []

    # 默认扫描在 public_ads 缺失时仍正常（真实仓库当前无该可选资产）
    default_blocks = BLK.build_blocks()
    assert all(x['metadata']['asset_type'] != 'data_dictionary' or
               x['metadata']['source'] == BLK.SOURCE_PUBLIC_ADS for x in default_blocks)


def test_custom_long_document_chunked_and_bad_source_rejected(tmp_path, capsys):
    doc = tmp_path / 'template_notes.md'
    lines = [f'第{i}条口径模板说明：项目预算与成本归集需按规则版本留痕，便于复核与追溯。' for i in range(1, 31)]
    doc.write_text('\n'.join(lines), encoding='utf-8')

    blocks = BLK.build_blocks(inputs=[(str(doc), 'auto', True)],
                              source=BLK.SOURCE_TEMPLATE, topic='口径模板', version='v1')
    assert len(blocks) >= 2
    for b in blocks:
        assert b['source'] == BLK.SOURCE_TEMPLATE and b['topic'] == '口径模板'
        assert b['metadata']['asset_type'] == 'doc' and b['metadata']['version'] == 'v1'
        assert rag_policy.MIN_CHUNK_CHARS <= len(b['text']) <= rag_policy.MAX_CHUNK_CHARS
        assert rag_policy.validate_chunk(b) == []

    # 非白名单来源即使走管线 CLI 也被 policy 拒绝，不写快照
    out = tmp_path / 'bad_snapshot.json'
    rc = BLK.main(['--input', str(doc), '--source', '自造来源', '--dry-run', '--no-plan',
                   '--output', str(out), '--json'])
    assert rc == 2
    rep = json.loads(capsys.readouterr().out)
    assert rep['status'] == 'policy_rejected' and rep['policy_violations']
    assert not out.exists()
