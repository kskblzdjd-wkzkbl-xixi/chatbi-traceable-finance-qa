#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""RAG 新知识块入库管线（只生成语料快照 + dry-run 计划，不改生产向量库）。

做什么：
  1. 扫描 knowledge_assets/ 下的真实知识资产（指标别名口径 / 数据切片质量报告 /
     可选公开 ADS 字典 / 显式 --input 传入的字典、模板、口径文档），生成新知识块：
     {id, text, source, topic, metadata{source, topic, domain, asset_type, version}}；
     文本全部取自资产真实字段，不编造；长文本按 rag_policy.MAX_CHUNK_CHARS 切块；
  2. 逐块用 rag_policy 校验（来源白名单 / 长度 / 原始明细拒绝），违规直接拒绝；
  3. 默认把新块追加到现有 rag_corpus.CORPUS（118 块）之后，写出可被
     scripts/update_kb.py --corpus-json 直接消费的语料快照（不丢原有 118 块）；
  4. 导入 update_kb 的 compute_plan / corpus_batch_id 计算增量吸收计划
     （added/unchanged/modified/deleted、受影响 topic 与检索评测题），
     不调用 embedding、不写生产索引；本脚本永不执行 apply。

用法：
  python scripts/build_knowledge_blocks.py                     # 生成快照 + 打印 dry-run 计划
  python scripts/build_knowledge_blocks.py --dry-run           # 只计算与校验，不写快照
  python scripts/build_knowledge_blocks.py --json              # JSON 报告
  python scripts/build_knowledge_blocks.py --output <path>     # 自定义快照路径
  python scripts/build_knowledge_blocks.py --input <path> [--source 知识资产·口径模板 --topic 主题]
  python scripts/build_knowledge_blocks.py --blocks-only       # 快照只含新块（不合并 118 基线）

生成后的增量入库（需人工确认，本脚本不执行）：
  python scripts/update_kb.py --corpus-json knowledge_assets/rag_blocks/corpus_knowledge_blocks_v1.json
  # 确认 plan 符合预期后再 --apply
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import rag_policy  # noqa: E402
from rag_corpus import CORPUS, domain_of  # noqa: E402

ASSETS_DIR = ROOT / 'knowledge_assets'
DEFAULT_OUTPUT = ASSETS_DIR / 'rag_blocks' / 'corpus_knowledge_blocks_v1.json'
SCHEMA_VERSION = 'knowledge-blocks-corpus-v1'

# 新增来源必须与 rag_policy.ALLOWED_SOURCES 一致，不允许绕过白名单
SOURCE_METRIC_ALIAS = '知识资产·指标口径'
SOURCE_DICTIONARY = '知识资产·数据字典'
SOURCE_TEMPLATE = '知识资产·口径模板'
SOURCE_QUALITY = '知识资产·质量报告'
SOURCE_PUBLIC_ADS = '外部素材·公开ADS字典'

# 默认扫描的约定路径：(路径, kind, 是否必需)；public_ads 为可选产物，不存在则跳过
DEFAULT_INPUTS = (
    ('knowledge_assets/dim_metric_alias.json', 'metric_alias', True),
    ('knowledge_assets/sql_slice/demo_slice_v1.json', 'quality_report', True),
    ('knowledge_assets/public_ads/ads_dictionary.json', 'ads_dictionary', False),
)

_SENT_SPLIT_RE = re.compile(r'(?<=[。；;！!？?])')
_PUNCT_TAIL = '。；;！!？?，,、：:）)】]'


# ---------------- 通用文本 / 知识块 ----------------
def normalize_text(text: str) -> str:
    return ' '.join((text or '').replace('\t', ' ').split())


def split_text(text: str, limit: int | None = None) -> list[str]:
    """按行/句切分并把超长片段硬切到 <= limit，保证单块不超 rag_policy 上限。"""
    limit = int(limit or rag_policy.MAX_CHUNK_CHARS)
    pieces: list[str] = []
    for line in (text or '').replace('\t', ' ').splitlines():
        line = normalize_text(line)
        if not line:
            continue
        for sent in _SENT_SPLIT_RE.split(line):
            sent = sent.strip()
            if not sent:
                continue
            while len(sent) > limit:
                pieces.append(sent[:limit].strip())
                sent = sent[limit:].strip()
            if sent:
                pieces.append(sent)
    return pieces


def pack_units(units: list[str], limit: int | None = None) -> list[str]:
    """把句子/字段行贪心合并到 <= limit 的知识块，不丢内容。"""
    limit = int(limit or rag_policy.MAX_CHUNK_CHARS)
    chunks: list[str] = []
    cur = ''
    for unit in units or []:
        unit = normalize_text(unit)
        if not unit:
            continue
        if len(unit) > limit:
            if cur:
                chunks.append(cur)
                cur = ''
            chunks.extend(split_text(unit, limit))
            continue
        if not cur:
            cur = unit
        elif len(cur) + 1 + len(unit) <= limit:
            cur = cur + ('' if cur[-1] in _PUNCT_TAIL else ' ') + unit
        else:
            chunks.append(cur)
            cur = unit
    if cur:
        chunks.append(cur)
    return chunks


def chunk_text(text: str, limit: int | None = None) -> list[str]:
    return pack_units(split_text(text, limit), limit)


def block_id_for(source: str, topic: str, text: str) -> str:
    raw = f'{source or ""}\x1f{topic or ""}\x1f{text or ""}'
    return 'kbblk_' + hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]


def make_block(text: str, source: str, topic: str, asset_type: str,
               version: str = 'v1') -> dict:
    text = normalize_text(text)
    return {
        'id': block_id_for(source, topic, text),
        'text': text,
        'source': source,
        'topic': topic,
        'metadata': {
            'source': source,
            'topic': topic,
            # 与 update_kb / incremental_index 的 domain_of 口径一致，避免索引元数据漂移
            'domain': domain_of({'source': source}),
            'asset_type': asset_type,
            'version': version,
        },
    }


# ---------------- 资产解析：指标别名口径 ----------------
def blocks_from_metric_alias(data: dict, version: str | None = None,
                             source: str = SOURCE_METRIC_ALIAS) -> list[dict]:
    if not isinstance(data, dict):
        raise ValueError('dim_metric_alias 资产必须是 JSON 对象')
    ver = str(version or data.get('schema_version') or 'v1')
    items = [it for it in (data.get('items') or []) if isinstance(it, dict)]
    mapped = [it for it in items
              if str(it.get('tag') or '').strip() and str(it.get('mapped_alias_cn') or '').strip()]
    topic = '指标别名'
    blocks: list[dict] = []

    meta_bits = []
    if data.get('schema_version'):
        meta_bits.append(f"schema {data['schema_version']}")
    if data.get('source_rules_version'):
        meta_bits.append(f"规则版本 {data['source_rules_version']}")
    head = '指标别名口径资产'
    if meta_bits:
        head += f"（{'，'.join(meta_bits)}）"
    head += (f"：候选标签 {data.get('total_candidates', len(items))} 个，"
             f"其中种子映射 {data.get('mapped_seed', len(mapped))} 个，"
             f"待人工复核 {data.get('candidate_manual_review', max(len(items) - len(mapped), 0))} 个。")
    note = normalize_text(str(data.get('note') or ''))
    if note:
        head += note if note.endswith('。') else note + '。'
    for chunk in chunk_text(head):
        blocks.append(make_block(chunk, source, topic, 'metric_alias', ver))

    units = []
    for it in mapped:
        bits = []
        if it.get('dataset'):
            bits.append(f"数据集 {it['dataset']}")
        if it.get('mapping_status'):
            bits.append(f"状态 {it['mapping_status']}")
        suffix = f"（{'，'.join(bits)}）" if bits else ''
        units.append(f"{str(it['tag']).strip()} → {str(it['mapped_alias_cn']).strip()}{suffix}。")
    prefix = '指标口径映射（英文标签 → 中文口径）：'
    body_limit = max(rag_policy.MAX_CHUNK_CHARS - len(prefix), rag_policy.MIN_CHUNK_CHARS)
    for body in pack_units(units, body_limit):
        blocks.append(make_block(prefix + body, source, topic, 'metric_alias', ver))
    return blocks


# ---------------- 资产解析：数据切片质量报告 ----------------
def blocks_from_quality_report(data: dict, version: str | None = None,
                               source: str = SOURCE_QUALITY) -> list[dict]:
    if not isinstance(data, dict):
        raise ValueError('质量报告资产必须是 JSON 对象')
    ver = str(version or data.get('rule_version') or data.get('schema_version') or 'v1')
    topic = '数据质量'
    parts = []
    bits = []
    for label, key in (('schema', 'schema_version'), ('批次', 'batch_id'),
                       ('规则版本', 'rule_version'), ('评测基线', 'eval_ref_version'),
                       ('数据截止', 'data_as_of')):
        if data.get(key):
            bits.append(f"{label} {data[key]}")
    head = '数据切片质量报告'
    if bits:
        head += f"（{'，'.join(bits)}）"
    parts.append(head + '。')
    if data.get('data_scope'):
        parts.append(f"数据范围：{normalize_text(str(data['data_scope']))}。")
    if data.get('online_mysql_policy'):
        parts.append(f"数据存放策略：{normalize_text(str(data['online_mysql_policy']))}。")
    row_counts = data.get('row_counts')
    if isinstance(row_counts, dict) and row_counts:
        parts.append('各表数据行数：' + '、'.join(f"{k} {v} 行" for k, v in row_counts.items()) + '。')
    if 'reconciliation_ok' in data:
        parts.append(f"对账校验结果：reconciliation_ok={data.get('reconciliation_ok')}。")
    text = ''.join(parts)
    return [make_block(chunk, source, topic, 'quality_report', ver)
            for chunk in chunk_text(text)]


# ---------------- 资产解析：数据字典（公开 ADS 字典 / 通用字典） ----------------
_FIELD_NAME_KEYS = ('field', 'name', 'column', 'column_name', 'field_name', 'tag', '字段')
_FIELD_TYPE_KEYS = ('type', 'data_type', 'dtype', 'dataType', '字段类型')
_FIELD_DESC_KEYS = ('description', 'desc', 'comment', 'remark', 'meaning', 'title',
                    'cn_name', 'label', '说明', '描述', '中文名')
_TABLE_NAME_KEYS = ('table', 'table_name', 'dataset', 'tableName', '表名')


def _first_value(rec: dict, keys: tuple) -> str:
    for k in keys:
        v = rec.get(k)
        if v is not None and str(v).strip():
            return str(v).strip()
    return ''


def _records_from_container(val):
    if isinstance(val, list):
        return val
    if isinstance(val, dict):
        for key in ('fields', 'columns', 'items', 'entries'):
            raw = val.get(key)
            if isinstance(raw, list):
                return raw
            if isinstance(raw, dict):
                # 兼容 {field_name: {cn/type/description...}} 形态（如公开 ADS 字典）
                recs = []
                for fname, rec in raw.items():
                    if isinstance(rec, dict):
                        item = dict(rec)
                        item.setdefault('name', str(fname))
                        recs.append(item)
                    elif rec is not None:
                        recs.append({'name': str(fname), 'description': str(rec)})
                return recs
    return None


def _extract_table_fields(data) -> dict:
    """把不同形态的字典资产归一化为 {table_name: [field_rec, ...]}（保持原顺序）。"""
    groups: dict[str, list] = {}

    def add(table, recs):
        for rec in recs or []:
            if not isinstance(rec, dict):
                continue
            t = table or _first_value(rec, _TABLE_NAME_KEYS)
            groups.setdefault(t, []).append(rec)

    if isinstance(data, list):
        add('', data)
    elif isinstance(data, dict):
        tables = data.get('tables')
        if isinstance(tables, list):
            for t in tables:
                if not isinstance(t, dict):
                    continue
                tname = _first_value(t, _TABLE_NAME_KEYS)
                recs = _records_from_container(t)
                if recs is not None:
                    add(tname, recs)
                elif _first_value(t, _FIELD_NAME_KEYS):
                    add('', [t])
        elif isinstance(tables, dict):
            for tname, val in tables.items():
                recs = _records_from_container(val)
                if recs is not None:
                    add(str(tname), recs)
                elif isinstance(val, dict) and _first_value(val, _FIELD_NAME_KEYS):
                    add(str(tname), [val])
        else:
            top_recs = _records_from_container(data)
            if top_recs is not None:
                add('', top_recs)
            else:
                for tname, val in data.items():
                    if isinstance(val, (list, dict)):
                        recs = _records_from_container(val)
                        if recs:
                            add(str(tname), recs)
    return groups


def _field_line(rec: dict) -> str:
    name = _first_value(rec, _FIELD_NAME_KEYS)
    if not name:
        return ''
    ftype = _first_value(rec, _FIELD_TYPE_KEYS)
    desc = _first_value(rec, _FIELD_DESC_KEYS)
    cn = str(rec.get('cn') or rec.get('中文名') or '').strip()
    line = name
    if cn:
        line += f"（{cn}）"
    if ftype:
        line += f" [{ftype}]"
    if desc:
        line += f"：{desc}"
    return line


def blocks_from_data_dictionary(data, version: str | None = None,
                                source: str = SOURCE_DICTIONARY,
                                asset_type: str = 'data_dictionary',
                                default_topic: str = '数据字典') -> list[dict]:
    ver = str(version or (data.get('version') or data.get('schema_version')
                          or data.get('dataset_version') if isinstance(data, dict) else '') or 'v1')
    groups = _extract_table_fields(data)
    blocks: list[dict] = []
    for table, recs in groups.items():
        lines = [ln for ln in (_field_line(r) for r in recs) if ln]
        if not lines:
            continue
        topic = normalize_text(table) or default_topic
        prefix = f"{topic} 数据字典字段："
        units = [ln + '；' for ln in lines]
        body_limit = max(rag_policy.MAX_CHUNK_CHARS - len(prefix), rag_policy.MIN_CHUNK_CHARS)
        for body in pack_units(units, body_limit):
            blocks.append(make_block(prefix + body, source, topic, asset_type, ver))
    return blocks


def blocks_from_text(text: str, source: str, topic: str,
                     asset_type: str = 'doc', version: str = 'v1') -> list[dict]:
    return [make_block(chunk, source, topic, asset_type, version)
            for chunk in chunk_text(text)]


# ---------------- 输入加载 / 汇总 ----------------
def classify_input(path: Path):
    suffix = path.suffix.lower()
    if suffix == '.json':
        data = json.loads(path.read_text(encoding='utf-8'))
        if isinstance(data, dict) and isinstance(data.get('items'), list):
            if any(isinstance(it, dict) and ('mapped_alias_cn' in it or 'mapping_status' in it)
                   for it in data['items']):
                return 'metric_alias', data
        if isinstance(data, dict) and any(k in data for k in ('row_counts', 'reconciliation_ok', 'data_scope')):
            return 'quality_report', data
        if 'ads_dictionary' in path.name.lower() or isinstance(data, list) or (
                isinstance(data, dict) and any(k in data for k in ('tables', 'fields', 'columns', 'dictionary'))):
            return 'ads_dictionary', data
        return 'generic_text', None
    return 'generic_text', None


def load_input_blocks(path: Path, kind: str | None = None, required: bool = True,
                      source: str | None = None, topic: str | None = None,
                      asset_type: str | None = None, version: str | None = None) -> list[dict]:
    if not path.exists():
        if required:
            raise FileNotFoundError(f'知识资产不存在: {path}')
        return []
    resolved_kind, data = classify_input(path) if kind in (None, 'auto') else (kind, None)
    if resolved_kind == 'metric_alias':
        data = data if data is not None else json.loads(path.read_text(encoding='utf-8'))
        return blocks_from_metric_alias(data, version=version, source=source or SOURCE_METRIC_ALIAS)
    if resolved_kind == 'quality_report':
        data = data if data is not None else json.loads(path.read_text(encoding='utf-8'))
        return blocks_from_quality_report(data, version=version, source=source or SOURCE_QUALITY)
    if resolved_kind == 'ads_dictionary':
        data = data if data is not None else json.loads(path.read_text(encoding='utf-8'))
        is_public_ads = 'public_ads' in path.as_posix().replace('\\', '/').lower()
        default_src = SOURCE_PUBLIC_ADS if is_public_ads else SOURCE_DICTIONARY
        return blocks_from_data_dictionary(
            data, version=version, source=source or default_src,
            asset_type=asset_type or 'data_dictionary',
            default_topic=topic or 'ADS数据字典')
    text = path.read_text(encoding='utf-8')
    return blocks_from_text(
        text, source=source or SOURCE_TEMPLATE,
        topic=topic or path.stem, asset_type=asset_type or 'doc',
        version=version or 'v1')


def _dedupe(blocks: list[dict]) -> list[dict]:
    seen, out = set(), []
    for b in blocks:
        key = (b.get('source', ''), b.get('topic', ''), b.get('text', ''))
        if key in seen:
            continue
        seen.add(key)
        out.append(b)
    return out


def build_blocks(inputs: list[tuple] | None = None, source: str | None = None,
                 topic: str | None = None, asset_type: str | None = None,
                 version: str | None = None) -> list[dict]:
    """按输入列表构建新知识块；inputs 元素为 (path, kind, required) 或 Path。"""
    specs = []
    for item in (inputs if inputs is not None else DEFAULT_INPUTS):
        if isinstance(item, (tuple, list)):
            p = Path(item[0])
            if not p.is_absolute():
                p = ROOT / p
            specs.append((p, item[1] if len(item) > 1 else 'auto',
                          bool(item[2]) if len(item) > 2 else True))
        else:
            p = Path(item)
            if not p.is_absolute():
                p = ROOT / p
            specs.append((p, 'auto', True))
    blocks: list[dict] = []
    for path, kind, required in specs:
        blocks.extend(load_input_blocks(path, kind=kind, required=required,
                                        source=source, topic=topic,
                                        asset_type=asset_type, version=version))
    return _dedupe(blocks)


def merge_corpus(blocks: list[dict], include_base: bool = True) -> list[dict]:
    base = list(CORPUS) if include_base else []
    return base + list(blocks)


def output_payload(blocks: list[dict], corpus: list[dict], policy_report: dict) -> dict:
    sources: dict[str, int] = {}
    asset_types: dict[str, int] = {}
    for b in blocks:
        sources[b['source']] = sources.get(b['source'], 0) + 1
        at = (b.get('metadata') or {}).get('asset_type', '')
        asset_types[at] = asset_types.get(at, 0) + 1
    return {
        'schema_version': SCHEMA_VERSION,
        'policy_version': rag_policy.POLICY_VERSION,
        'generated_by': 'scripts/build_knowledge_blocks.py',
        'base_corpus_count': len(corpus) - len(blocks),
        'knowledge_blocks_count': len(blocks),
        'total': len(corpus),
        'sources': sources,
        'asset_types': asset_types,
        'policy': policy_report,
        'knowledge_block_ids': [b['id'] for b in blocks],
        'corpus': corpus,
    }


def compute_update_plan(corpus: list[dict], backend: str = 'auto',
                        faiss_dir: str | None = None,
                        qdrant_dir: str | None = None,
                        update_kb_mod=None) -> dict:
    """复用 update_kb 的 compute_plan（只读 manifest，不调 embedding、不写盘）。"""
    import settings
    import vector_store
    if update_kb_mod is None:
        scripts_dir = str(ROOT / 'scripts')
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import update_kb as update_kb_mod
    faiss_dir = faiss_dir or settings.RAG_INDEX_DIR
    qdrant_dir = qdrant_dir or settings.QDRANT_DIR
    resolved = vector_store.resolve_backend(faiss_dir, qdrant_dir, backend=backend)
    plan = update_kb_mod.compute_plan(corpus, resolved, faiss_dir, qdrant_dir)
    plan['batch_id'] = update_kb_mod.corpus_batch_id(corpus)
    return plan


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='RAG 新知识块入库管线（默认生成快照 + dry-run 计划，不 apply）')
    parser.add_argument('--input', action='append', default=None,
                        help='资产路径（可多次传入；缺省扫描约定路径）')
    parser.add_argument('--source', default=None, help='覆盖 source（主要用于 --input 文档类资产）')
    parser.add_argument('--topic', default=None, help='覆盖 topic（文档/字典类资产）')
    parser.add_argument('--asset-type', default=None, help='覆盖 asset_type')
    parser.add_argument('--version', default=None, help='覆盖 version')
    parser.add_argument('--output', default=str(DEFAULT_OUTPUT), help='语料快照输出路径')
    parser.add_argument('--dry-run', action='store_true', help='只校验/算计划，不写快照')
    parser.add_argument('--blocks-only', action='store_true', help='快照只含新知识块（不合并 118 基线）')
    parser.add_argument('--no-plan', action='store_true', help='跳过 update_kb 增量计划')
    parser.add_argument('--backend', default='auto', choices=['auto', 'faiss', 'qdrant'])
    parser.add_argument('--faiss-dir', default=None)
    parser.add_argument('--qdrant-dir', default=None)
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)

    try:
        blocks = build_blocks(inputs=args.input, source=args.source, topic=args.topic,
                              asset_type=args.asset_type, version=args.version)
    except Exception as e:
        print(f'[build_knowledge_blocks] 构建失败: {e}', file=sys.stderr)
        return 2
    if not blocks:
        print('[build_knowledge_blocks] 没有生成任何知识块（检查资产路径/内容）', file=sys.stderr)
        return 2

    block_policy = rag_policy.validate_corpus(blocks)
    corpus = merge_corpus(blocks, include_base=not args.blocks_only)
    corpus_policy = block_policy if args.blocks_only else rag_policy.validate_corpus(corpus)

    report = {
        'knowledge_blocks_count': len(blocks),
        'base_corpus_count': len(corpus) - len(blocks),
        'total': len(corpus),
        'sources': output_payload(blocks, corpus, corpus_policy)['sources'],
        'asset_types': output_payload(blocks, corpus, corpus_policy)['asset_types'],
        'policy_ok': corpus_policy['ok'],
        'policy_violations': corpus_policy['violations'],
        'output': str(args.output),
        'written': False,
        'dry_run': bool(args.dry_run),
        'plan': None,
    }

    if not corpus_policy['ok']:
        report['status'] = 'policy_rejected'
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print(f"[build_knowledge_blocks] 拒绝：{len(corpus_policy['violations'])} 项不符合 rag_policy")
            for v in corpus_policy['violations'][:10]:
                print(f"  ! [{v['index']}] {v['source']} / {v['topic']}: {'; '.join(v['errors'])}")
        return 2

    payload = output_payload(blocks, corpus, corpus_policy)
    if not args.dry_run:
        out_path = Path(args.output)
        if not out_path.is_absolute():
            out_path = ROOT / out_path
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
        report['written'] = True
        report['output'] = str(out_path)

    if not args.no_plan:
        report['plan'] = compute_update_plan(
            corpus, backend=args.backend, faiss_dir=args.faiss_dir, qdrant_dir=args.qdrant_dir)
    report['status'] = 'dry_run' if args.dry_run else 'snapshot_written'

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"[build_knowledge_blocks] 新知识块 {len(blocks)} 个，"
              f"合并基线 {report['base_corpus_count']} 块，合计 {len(corpus)} 块")
        print(f"- 来源分布: {report['sources']}")
        print(f"- 资产类型: {report['asset_types']}")
        print(f"- policy: PASS ({len(blocks)} 新块全部合规)")
        if args.dry_run:
            print('- dry-run：未写快照（去掉 --dry-run 写出语料快照）')
        else:
            print(f"- 语料快照已写入: {report['output']}")
        plan = report['plan']
        if plan:
            print(f"- update_kb 计划: backend={plan['backend']} mode={plan['mode']} "
                  f"total={plan['total']} unchanged={plan['unchanged']} added={plan['added']} "
                  f"modified={plan['modified']} deleted={plan['deleted']}"
                  + (f" fallback={plan['fallback_reason']}" if plan.get('fallback_reason') else ''))
            print(f"- 受影响 topic: {plan['affected_topics']}")
            print(f"- 受影响检索评测题: {len(plan['affected_eval_cases'])} 道")
            print('- 未调用 embedding、未写生产索引（本脚本不执行 apply）')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
