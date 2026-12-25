# -*- coding: utf-8 -*-
"""bench-v2：RAG 要点判分原型 + 判分器自检（不改 v1 题目/锚点/闭卷判分）

设计（对应卡片 28 的测量系统债修复）：
  - 每题绑定证据段 evidence_chunk_ids；
  - must_facts 每个要点都要成立；any_of 接受同义表述（复用 eval_bench.anchor_hit 的数值归一化）；
  - forbid 拦住否定 / 错误内容；
  - 只迁移 `RAG制度` 30 题：开卷 23 为 v2 开发集；旧闭卷 7 仅保留迁移对照，
    不把旧闭卷当 v2 新留出集（避免测试集污染）；
  - 已知 v1 判分缺陷的开放题用 _OPEN_OVERRIDES 修正（rag-28 同义、rag-30 问“应用价值”却锚在“总体概述”）；
    闭卷题不根据闭卷结果改要点。

用法：
  python bench_v2.py --summary
  python bench_v2.py --selftest
"""
from __future__ import annotations


import os as _os, sys as _sys
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _ROOT not in _sys.path:
    _sys.path.insert(0, _ROOT)

import argparse
import sys

sys.stdout.reconfigure(encoding='utf-8')

from eval_bench import anchor_hit, forbid_hit, split_items
from rag_corpus import CORPUS


SPEC_VERSION = 'bench-v2.1-frozen-2026-12-20'

# v2 规格人工收窄：给证据段去掉“泛词误命中”的段，给否定陷阱补 forbid。
# 注意：闭卷题只按语料语义迁规格，不用旧闭卷结果调标准；旧闭卷 7 题不作 v2 留出集。
_SPEC_OVERRIDES = {
    'rag-03': {
        'must_facts': [{'any_of': ['40'], 'evidence_chunk_ids': [23]}],
        'forbid': ['40 万元', '40万元', '40 万'],
    },
    'rag-04': {
        'forbid': ['不可以坐飞机', '不能坐飞机', '不允许坐飞机',
                   '不可以乘坐飞机', '不能乘坐飞机'],
    },
    'rag-05': {
        'must_facts': [{'any_of': ['差旅费报销单'], 'evidence_chunk_ids': [27]}],
    },
    'rag-06': {
        'forbid': ['不可以分别配置', '不能分别配置', '不允许分别配置', '不可分别配置'],
    },
    'rag-11': {
        'must_facts': [{'any_of': ['项目收尾'], 'evidence_chunk_ids': [34]}],
    },
    'rag-12': {
        'must_facts': [
            {'any_of': ['进度'], 'evidence_chunk_ids': [35]},
            {'any_of': ['成本'], 'evidence_chunk_ids': [35]},
            {'any_of': ['质量'], 'evidence_chunk_ids': [35]},
        ],
    },
    'rag-13': {
        'must_facts': [{'any_of': ['风险识别'], 'evidence_chunk_ids': [36]}],
    },
    'rag-16': {
        'must_facts': [{'any_of': ['先票后付'], 'evidence_chunk_ids': [6]}],
        'forbid': ['不是先票后付', '并非先票后付'],
    },
    'rag-18': {
        'forbid': ['不会列为', '不会被列为', '不列为', '不会纳入'],
    },
    'rag-19': {
        'forbid': ['不是月度', '非月度', '不需要月度', '无需月度'],
    },
    'rag-20': {
        'forbid': ['不包括对甲签证确认', '不包含对甲签证确认',
                   '没有对甲签证确认', '不需要对甲签证确认'],
    },
    'rag-22': {
        'must_facts': [
            {'any_of': ['万元'], 'evidence_chunk_ids': [20]},
            {'any_of': ['本年累计'], 'evidence_chunk_ids': [20]},
        ],
    },
    'rag-27': {
        'must_facts': [
            {'any_of': ['实时'], 'evidence_chunk_ids': [94]},
            {'any_of': ['定时'], 'evidence_chunk_ids': [94]},
        ],
    },
    'rag-28': {
        'must_facts': [
            {'any_of': ['项目收入', '项目全部收入', '项目总收入'], 'evidence_chunk_ids': [68]},
            {'any_of': ['项目成本', '项目全部成本'], 'evidence_chunk_ids': [68]},
        ],
    },
    'rag-29': {
        'must_facts': [
            {'any_of': ['项目类型'], 'evidence_chunk_ids': [95]},
            {'any_of': ['汇报范围'], 'evidence_chunk_ids': [95]},
        ],
        'forbid': ['不能按项目类型', '不可按项目类型', '不支持按项目类型'],
    },
    'rag-30': {
        'must_facts': [
            {'any_of': ['确保信息一致性与准确性', '提高效率与生产力', '保障合规性与风险管理'],
             'evidence_chunk_ids': [86]},
        ],
    },
}


def _find_chunks(variants: list[str]) -> list[int]:
    """语料中包含任一表述的段落下标（证据段）"""
    return [i for i, c in enumerate(CORPUS)
            if any(anchor_hit(c.get('text', ''), v) for v in variants)]


def build_v2_items() -> list[dict]:
    items = []
    for it in split_items():
        if it['layer'] != 'RAG制度':
            continue
        ov = _SPEC_OVERRIDES.get(it['id'], {})
        if 'must_facts' in ov:
            facts = []
            for j, f in enumerate(ov['must_facts'], 1):
                variants = list(f['any_of'])
                chunks = list(f.get('evidence_chunk_ids') or _find_chunks(variants))
                facts.append({'id': f'f{j}', 'any_of': variants,
                              'evidence_chunk_ids': chunks})
        else:
            facts = [{'id': f'f{j}', 'any_of': [a], 'evidence_chunk_ids': _find_chunks([a])}
                     for j, a in enumerate(it['anchors'], 1)]
        evidence = sorted({i for f in facts for i in f['evidence_chunk_ids']})
        forbid = list(ov['forbid']) if 'forbid' in ov else list(it.get('forbid') or [])
        items.append({
            'id': it['id'],
            'split': it['split'],
            'question': it['question'],
            'evidence_chunk_ids': evidence,
            'must_facts': facts,
            'forbid': forbid,
        })
    return items


def judge_rag_v2(item: dict, answer: str) -> tuple[bool, str]:
    """要点判分：must_facts 全部成立 + 不含 forbid。返回 (ok, 明细)"""
    ans = str(answer or '')
    details = []
    ok = True
    for fact in item.get('must_facts') or []:
        hit = next((v for v in fact.get('any_of') or [] if anchor_hit(ans, v)), None)
        details.append(f"{fact['id']}={'OK' if hit else 'MISS'}")
        if not hit:
            ok = False
    f_ok = not forbid_hit(ans, item.get('forbid'))
    if not f_ok:
        ok = False
    details.append(f'forbid_ok={f_ok}')
    return ok, 'facts=' + ','.join(details)


def run_selftest() -> int:
    items = {it['id']: it for it in build_v2_items()}
    passed = failed = 0

    def check(cond: bool, name: str, detail: str = ''):
        nonlocal passed, failed
        if cond:
            passed += 1
            print(f'[PASS] {name}')
        else:
            failed += 1
            print(f'[FAIL] {name}' + (f' :: {detail}' if detail else ''))

    check(len(items) == 30, 'RAG制度 v2 题数 = 30', f'实际 {len(items)}')
    open_n = sum(1 for it in items.values() if it['split'] == 'open')
    check(open_n == 23, 'v2 开卷开发题 = 23', f'实际 {open_n}')
    max_ev = max(len(it['evidence_chunk_ids']) for it in items.values())
    check(max_ev <= 2, 'v2 证据段已收窄：单题证据段 ≤ 2', f'最宽 {max_ev}')
    forbid_n = sum(1 for it in items.values() if it['forbid'])
    check(forbid_n >= 8, 'v2 已补必要 forbid 的题数 ≥ 8', f'实际 {forbid_n}')
    check(items['rag-12']['evidence_chunk_ids'] == [35],
          'rag-12 泛词“进度”证据段收窄到 #35',
          f'实际 {items["rag-12"]["evidence_chunk_ids"]}')
    check(items['rag-27']['evidence_chunk_ids'] == [94],
          'rag-27 泛词“实时/定时”证据段收窄到 #94',
          f'实际 {items["rag-27"]["evidence_chunk_ids"]}')

    for iid, it in items.items():
        check(bool(it['must_facts']) and bool(it['evidence_chunk_ids']),
              f'{iid} 要点与证据段非空')
        bad_ev = [f['id'] for f in it['must_facts'] if not f['evidence_chunk_ids']]
        check(not bad_ev, f'{iid} 每个要点都能在语料找到证据段', f'缺证据: {bad_ev}')
        # 参考答案（每个要点取第一个表述）应通过
        ref = '；'.join(f['any_of'][0] for f in it['must_facts'])
        ok, why = judge_rag_v2(it, ref)
        check(ok, f'{iid} v2 参考命中通过', f'{why} :: {ref}')
        check(not judge_rag_v2(it, '')[0], f'{iid} 空答案失败')

    # 已知开放题：v2 应修正 v1 的字面 / 跨段误杀
    rag28 = items['rag-28']
    ans28 = '项目全部收入、项目成本、项目毛利'
    check(not __import__('eval_bench').anchors_hit(ans28, ['项目收入', '项目成本'], 'all'),
          'rag-28 v1 字面锚点确实误杀“项目全部收入”')
    check(judge_rag_v2(rag28, ans28)[0], 'rag-28 v2 要点判分接受“项目全部收入”')

    rag30 = items['rag-30']
    ans30 = '项目文档管理的应用价值包括确保信息一致性与准确性、提高效率与生产力'
    check(not __import__('eval_bench').anchors_hit(ans30, ['可追溯性'], 'all'),
          'rag-30 v1 锚点“可追溯性”不在应用价值回答里')
    check(judge_rag_v2(rag30, ans30)[0], 'rag-30 v2 要点判分接受应用价值回答')
    check(86 in rag30['evidence_chunk_ids'], 'rag-30 证据段绑定到应用价值段 #86',
          f'实际 {rag30["evidence_chunk_ids"]}')

    # 否定 / 错数字 / 漏要点 应被拒绝
    neg_item = {'must_facts': [{'id': 'f1', 'any_of': ['过程成果物验收']}],
                'forbid': ['不涉及']}
    ok_neg, why_neg = judge_rag_v2(neg_item, '本制度不涉及过程成果物验收')
    check(not ok_neg, '否定句：含关键词但 forbid 拦住', why_neg)
    num_item = {'must_facts': [{'id': 'f1', 'any_of': ['120']}], 'forbid': []}
    check(not judge_rag_v2(num_item, '补助标准是 100 元')[0], '错数字不命中 120')
    check(judge_rag_v2(num_item, '补助标准是 120 元')[0], '正确数字 120 命中')

    print('\n' + '=' * 56)
    print(f'bench-v2 判分器自检：PASS {passed}  FAIL {failed}')
    return 0 if failed == 0 else 1


def print_summary() -> int:
    items = build_v2_items()
    print(f'{SPEC_VERSION} RAG 要点规格：{len(items)} 题')
    print(f'开卷开发：{sum(1 for it in items if it["split"] == "open")}；'
          f'旧闭卷迁移对照：{sum(1 for it in items if it["split"] == "closed")}（不作 v2 新留出集）')
    print(f'要点总数：{sum(len(it["must_facts"]) for it in items)}；'
          f'带 forbid 题数：{sum(1 for it in items if it["forbid"])}')
    for it in items:
        facts = ' | '.join('/'.join(f['any_of']) for f in it['must_facts'])
        print(f'{it["id"]:<7} {it["split"]:<6} ev={it["evidence_chunk_ids"]} '
              f'{it["question"][:24]} :: {facts}')
    return 0


def check_holdout(module_name: str = 'bench_v2_holdout', expected_n: int = 10,
                  label: str = 'v2.1 新留出集', avoid_modules: tuple = ()) -> int:
    """只做新留出集结构校验（不跑模型、不用于调参）"""
    mod = __import__(module_name, fromlist=['HOLDOUT_ITEMS'])
    holdout_items = mod.HOLDOUT_ITEMS
    version = getattr(mod, 'HOLDOUT_VERSION', '')
    avoid_qs = {it['question'] for it in split_items()}
    for m in avoid_modules:
        mm = __import__(m, fromlist=['HOLDOUT_ITEMS'])
        avoid_qs |= {it['question'] for it in mm.HOLDOUT_ITEMS}
    passed = failed = 0

    def check(cond: bool, name: str, detail: str = ''):
        nonlocal passed, failed
        if cond:
            passed += 1
            print(f'[PASS] {name}')
        else:
            failed += 1
            print(f'[FAIL] {name}' + (f' :: {detail}' if detail else ''))

    if version:
        print(f'{label} 版本：{version}')
    check(len(holdout_items) == expected_n, f'{label} = {expected_n} 题',
          f'实际 {len(holdout_items)}')
    check(len({it['id'] for it in holdout_items}) == expected_n, '留出集 ID 唯一')
    check(all(it['question'] not in avoid_qs for it in holdout_items),
          '留出集问题不复用 v1 题库 / 已用留出集')
    for it in holdout_items:
        iid = it['id']
        check(bool(it.get('must_facts')) and bool(it.get('evidence_chunk_ids')),
              f'{iid} 要点与证据段非空')
        for fact in it['must_facts']:
            ev = fact.get('evidence_chunk_ids') or []
            check(bool(ev) and set(ev) <= set(it['evidence_chunk_ids']),
                  f'{iid}/{fact["id"]} 要点证据段属于题目证据段')
            supported = any(
                0 <= i < len(CORPUS) and
                any(anchor_hit(CORPUS[i].get('text', ''), v) for v in fact.get('any_of') or [])
                for i in ev)
            check(supported, f'{iid}/{fact["id"]} 要点能在冻结证据段找到依据')
        ref = '；'.join(f['any_of'][0] for f in it['must_facts'])
        check(judge_rag_v2(it, ref)[0], f'{iid} 参考命中通过')
        check(not judge_rag_v2(it, '')[0], f'{iid} 空答案失败')
    print('\n' + '=' * 56)
    print(f'{label} 结构校验：PASS {passed}  FAIL {failed}')
    return 0 if failed == 0 else 1


def check_holdout_sql(expected_n: int = 14) -> int:
    """校验 bench-v2.3 复杂 SQL 留出集结构（委托 bench_v2_holdout_sql；不跑模型/不连 DB）"""
    from bench_v2_holdout_sql import check_holdout_sql as _check
    return _check(expected_n)


def run_open_eval(report: str = None) -> int:
    """用 v1 与 v2 判分同时评同一批模型输出（仅 RAG制度 开卷开发集 23 题）"""
    import os
    import time
    import uuid

    import settings
    from eval_bench import _source_ok, anchors_hit, split_items
    from eval_set import _invoke_with_timeout
    from graph import build_graph

    v1_map = {it['id']: it for it in split_items() if it['layer'] == 'RAG制度'}
    items = [it for it in build_v2_items() if it['split'] == 'open']
    app = build_graph()
    run_id = uuid.uuid4().hex[:6]
    model_name = getattr(settings, 'OPENAI_MODEL', '') if settings.LLM_PROVIDER == 'openai' \
        else getattr(settings, 'LLM_MODEL', '')
    lines = [
        f'=== bench-v2 RAG 开卷开发集对照（{len(items)} 题） {time.strftime("%Y-%m-%d %H:%M:%S")} ===',
        f'provider={settings.LLM_PROVIDER} model={model_name}；同一答案分别跑 v1 字面锚点 / v2 要点判分；不碰闭卷',
        '',
    ]
    stat = {'v1': 0, 'v2': 0, 'changed_ok': [], 'v2_regressed': []}
    for i, it in enumerate(items, 1):
        v1 = v1_map[it['id']]
        out = _invoke_with_timeout(app, it['question'], f'benchv2-{it["id"]}-{run_id}')
        ans = str(out.get('answer', ''))
        src = str(out.get('source', ''))
        intent_ok = out.get('intent') == 'rag'
        src_ok = _source_ok('RAG', src)
        a1 = anchors_hit(ans, v1['anchors'], v1.get('anchor_mode', 'all'))
        a2, why2 = judge_rag_v2(it, ans)
        base_ok = intent_ok and src_ok
        ok1 = base_ok and a1
        ok2 = base_ok and a2
        stat['v1'] += int(ok1)
        stat['v2'] += int(ok2)
        if ok2 and not ok1:
            stat['changed_ok'].append(it['id'])
        if ok1 and not ok2:
            stat['v2_regressed'].append(it['id'])
        flag1 = 'OK' if ok1 else 'XX'
        flag2 = 'OK' if ok2 else 'XX'
        msg = (f'[{i:>2}/{len(items)}] v1={flag1} v2={flag2} {it["id"]:<7} '
               f'intent={intent_ok}({out.get("intent")}) src={src_ok}({src}) '
               f'v1_anchor={a1} | v2 {why2}')
        print(msg, flush=True)
        lines.append(f'\n[{it["id"]}] {it["question"]}')
        lines.append(f'  v1={flag1} v2={flag2} intent={out.get("intent")} source={src}')
        lines.append(f'  v1_anchor={a1} anchors={v1["anchors"]}')
        lines.append(f'  v2 {why2}')
        lines.append(f'  A: {ans[:400]}')

    lines.append('\n' + '=' * 60)
    summary = (f'v1 通过 {stat["v1"]}/{len(items)}；v2 通过 {stat["v2"]}/{len(items)}；'
               f'v1 失败→v2 通过: {stat["changed_ok"]}；v1 通过→v2 失败: {stat["v2_regressed"]}')
    lines.append(summary)
    out_path = report or os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                      'reports', 'bench_v2_open_eval_report.txt')
    if os.path.dirname(out_path):
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines) + '\n')
    print('\n' + '=' * 60)
    print(summary)
    print(f'报告: {out_path}')
    return 0


def run_holdout_eval(report: str = None, module_name: str = 'bench_v2_holdout',
                     label: str = '') -> int:
    """v2.1 / v2.2 新留出集验收（一次；结果出来后不据此调规格/调系统）"""
    import os
    import time
    import uuid

    import settings
    from eval_bench import _source_ok
    from eval_set import _invoke_with_timeout
    from graph import build_graph

    mod = __import__(module_name, fromlist=['HOLDOUT_ITEMS'])
    holdout_items = mod.HOLDOUT_ITEMS
    version = getattr(mod, 'HOLDOUT_VERSION', label or SPEC_VERSION)
    app = build_graph()
    run_id = uuid.uuid4().hex[:6]
    model_name = getattr(settings, 'OPENAI_MODEL', '') if settings.LLM_PROVIDER == 'openai' \
        else getattr(settings, 'LLM_MODEL', '')
    lines = [
        f'=== {SPEC_VERSION} / {version} 留出集正式验收（{len(holdout_items)} 题） {time.strftime("%Y-%m-%d %H:%M:%S")} ===',
        f'provider={settings.LLM_PROVIDER} model={model_name}；一次性验收，不据此调规格/调系统',
        '',
    ]
    passed = 0
    fails = []
    for i, it in enumerate(holdout_items, 1):
        out = _invoke_with_timeout(app, it['question'], f'benchv2-ho-{it["id"]}-{run_id}')
        ans = str(out.get('answer', ''))
        src = str(out.get('source', ''))
        intent_ok = out.get('intent') == 'rag'
        src_ok = _source_ok('RAG', src)
        facts_ok, why = judge_rag_v2(it, ans)
        ok = intent_ok and src_ok and facts_ok
        passed += int(ok)
        if not ok:
            fails.append(it['id'])
        flag = 'PASS' if ok else 'FAIL'
        print(f'[{i:>2}/{len(holdout_items)}] {flag} {it["id"]} '
              f'intent={intent_ok}({out.get("intent")}) src={src_ok}({src}) | {why}', flush=True)
        lines.append(f'\n[{it["id"]}] {it["question"]}')
        lines.append(f'  {flag} intent={out.get("intent")} source={src} | {why}')
        lines.append(f'  evidence={it["evidence_chunk_ids"]}')
        lines.append(f'  A: {ans[:500]}')

    lines.append('\n' + '=' * 60)
    summary = (f'{SPEC_VERSION} / {version} 留出集正式验收：通过 {passed}/{len(holdout_items)}'
               + (f'；失败: {fails}' if fails else '；全部通过'))
    lines.append(summary)
    default_report = ('bench_v2_holdout_v2_eval_report.txt'
                      if module_name == 'bench_v2_holdout_v2'
                      else 'bench_v2_holdout_eval_report.txt')
    out_path = report or os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                      'reports', default_report)
    if os.path.dirname(out_path):
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines) + '\n')
    print('\n' + '=' * 60)
    print(summary)
    print(f'报告: {out_path}')
    return 0


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--summary', action='store_true', help='打印 v2 题目/要点/证据段结构')
    ap.add_argument('--selftest', action='store_true', help='跑判分器自检')
    ap.add_argument('--holdout-check', action='store_true', help='校验 v2.1 新留出集结构（不跑模型）')
    ap.add_argument('--holdout-check-v2', action='store_true', help='校验 v2.2 30 题留出集结构（不跑模型）')
    ap.add_argument('--holdout-sql-check', action='store_true', help='校验 v2.3 复杂 SQL 留出集结构（不跑模型）')
    ap.add_argument('--run-open', action='store_true', help='在 23 道开卷开发题上对照 v1/v2 判分')
    ap.add_argument('--run-holdout', action='store_true', help='跑 v2.1 的 10 题留出集验收（历史 pilot）')
    ap.add_argument('--run-holdout-v2', action='store_true', help='跑 v2.2 的 30 题留出集正式验收（一次性）')
    ap.add_argument('--report', default=None, help='--run-open / --run-holdout* 报告路径')
    args = ap.parse_args()
    if args.selftest:
        sys.exit(run_selftest())
    if args.holdout_check:
        sys.exit(check_holdout())
    if args.holdout_check_v2:
        sys.exit(check_holdout('bench_v2_holdout_v2', 30, 'v2.2 30 题留出集',
                               avoid_modules=('bench_v2_holdout',)))
    if args.holdout_sql_check:
        sys.exit(check_holdout_sql())
    if args.run_open:
        sys.exit(run_open_eval(report=args.report))
    if args.run_holdout:
        sys.exit(run_holdout_eval(report=args.report))
    if args.run_holdout_v2:
        sys.exit(run_holdout_eval(report=args.report, module_name='bench_v2_holdout_v2'))
    sys.exit(print_summary())
