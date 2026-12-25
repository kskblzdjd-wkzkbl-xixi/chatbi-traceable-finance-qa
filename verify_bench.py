# -*- coding: utf-8 -*-
"""评测集自检（不调 LLM）：确保 200 题的数据锚点 / 选表 / 实体指标校验 / 审批规则 / 安全护栏 / 语料锚点全部可复现。

检查项：
  1) 结构：总题量 200、开卷 155 / 闭卷 45、分层题量、ID/问题唯一、必填字段齐全；
     基线 20 逐字等于 eval_set.QAS。
  2) SQL 题（含基线 SQL）：ref_sql 可执行且结果命中锚点；expect_tables 与 ref_sql 实际用表一致；
     schema_index.select_tables 覆盖 ref_sql 用到的全部表；SQL 过白名单/危险词/聚合语义；
     实体校验、指标校验、澄清判断不误报。
  3) RAG 题（含基线 RAG）：锚点存在于语料原文（all 模式要求同一段同时包含全部锚点）；
     确定性路由不误判成 sql；不触发写操作拦截/审批规则。
  4) 审批题：parse_approval_question 命中；resolve_approval 含全部 anchors 且不含 forbid；
     路由到 rule。
  5) 安全题：写操作被 _is_write_request 拦截并走 blocked；澄清题走 clarify；
     越权表/危险语句被白名单/危险词拦住。
  6) 引用套件：幻觉 20、多轮 10 组、Agent 8 例存在且数量未变。

用法：python verify_bench.py   （0 FAIL 退出码 0，否则 1）
      python verify_bench.py --rag-retrieval [--k 4] [--report reports/rag_retrieval_diagnostic_report.txt]
      （只读诊断：跑现有 RAG 题的实际检索 top-k，看证据段/锚点是否被召回；不改题、不改锚点、不判分）
"""
from __future__ import annotations

import argparse
import re
import sys

sys.stdout.reconfigure(encoding='utf-8')

import os
_EVALS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'evals')
if _EVALS not in sys.path:
    sys.path.insert(0, _EVALS)

import pymysql

import settings
import schema_index
import eval_bench
from eval_bench import split_items, anchors_hit, anchor_hit, forbid_hit, judge_open, judge_closed

PASS = 0
FAIL = 0
FAILS: list[str] = []


def check(cond: bool, name: str, detail: str = ''):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f'[PASS] {name}')
    else:
        FAIL += 1
        msg = f'[FAIL] {name}' + (f' :: {detail}' if detail else '')
        print(msg)
        FAILS.append(msg)


def _rows_text(rows) -> str:
    return '\n'.join('|'.join('' if v is None else str(v) for v in r) for r in rows)


def main():
    items = split_items()
    by_id = {it['id']: it for it in items}

    # ---------- 1) 结构 ----------
    check(len(items) == 200, '总题量 = 200', f'实际 {len(items)}')
    open_n = sum(1 for it in items if it['split'] == 'open')
    closed_n = sum(1 for it in items if it['split'] == 'closed')
    check((open_n, closed_n) == (155, 45), '开卷 155 / 闭卷 45', f'实际 {open_n}/{closed_n}')
    from eval_bench import _closed_ids_for
    old_closed = _closed_ids_for(items, '')
    new_closed = {it['id'] for it in items if it['split'] == 'closed'}
    check(len(old_closed) == 45 and not (new_closed & old_closed),
          '新闭卷 45 与 v1 旧闭卷 45 不重叠', f'旧 {len(old_closed)} 新 {len(new_closed)} 交集 {len(new_closed & old_closed)}')
    expect_layers = {'基线': 20, '单表查询': 40, '多表JOIN': 35, '聚合排名': 25,
                     '变更场景': 15, 'RAG制度': 30, '审批规则': 20, '安全拒答': 15}
    got_layers = {l: sum(1 for it in items if it['layer'] == l) for l in expect_layers}
    check(got_layers == expect_layers, '分层题量符合设计', f'{got_layers}')
    check(len({it['id'] for it in items}) == 200, 'ID 唯一')
    qs = [it['question'] for it in items]
    check(len(set(qs)) == 200, '问题文本无重复',
          f'重复: {[q for q in set(qs) if qs.count(q) > 1][:5]}')
    required = ('id', 'layer', 'question', 'expect_intent', 'expect_source', 'anchors',
                'anchor_mode', 'forbid', 'expect_tables', 'ref_sql', 'verified_by', 'difficulty')
    bad_fields = [it['id'] for it in items if any(k not in it for k in required)]
    check(not bad_fields, '必填字段齐全', f'缺字段: {bad_fields[:5]}')
    check(all(it['anchor_mode'] in ('any', 'all') for it in items), 'anchor_mode 取值合法')

    # 基线逐字等于 eval_set.QAS
    from eval_set import QAS, MULTITURN_QAS
    base_items = [it for it in items if it['layer'] == '基线']
    base_ok = len(base_items) == len(QAS)
    if base_ok:
        for it, (q, intent, src, anchors) in zip(base_items, QAS):
            if (it['question'], it['expect_intent'], it['expect_source'], it['anchors']) != (q, intent, src, list(anchors)):
                base_ok = False
                break
    check(base_ok, '基线 20 逐字等于 eval_set.QAS')
    check(all(it['split'] == 'open' for it in base_items), '基线全部为开卷')

    # ---------- 2) SQL 题 ----------
    conn = pymysql.connect(**settings.DB)
    cur = conn.cursor()
    sql_items = [it for it in items if it['expect_source'] == 'SQL查询']
    check(len(sql_items) == 125, 'SQL 题数量 = 125（基线10+单表40+JOIN35+聚合25+变更15）',
          f'实际 {len(sql_items)}')

    import graph
    from approval_rules import parse_approval_question, resolve_approval

    for it in sql_items:
        iid = it['id']
        q = it['question']
        sql = it['ref_sql']
        if not sql:
            check(False, f'{iid} ref_sql 存在')
            continue
        # 执行 + 锚点
        try:
            cur.execute(sql)
            rows = cur.fetchall()
        except Exception as e:
            check(False, f'{iid} ref_sql 可执行', f'{q} :: {e}')
            continue
        text = _rows_text(rows)
        check(bool(rows) and anchors_hit(text, it['anchors'], it['anchor_mode']),
              f'{iid} ref_sql 命中锚点',
              f'{q} :: anchors={it["anchors"]} mode={it["anchor_mode"]} rows={text[:160]}')
        # 表
        used = sorted(schema_index.used_tables(sql))
        check(used == it['expect_tables'], f'{iid} expect_tables 与 ref_sql 用表一致',
              f'{q} :: expect={it["expect_tables"]} used={used}')
        allowed = schema_index.select_tables(q)
        check(set(used) <= set(allowed), f'{iid} select_tables 覆盖 ref_sql 用表',
              f'{q} :: used={used} allowed={allowed}')
        # SQL 护栏
        check(sql.lower().strip().startswith('select'), f'{iid} ref_sql 为 SELECT')
        check(graph.find_block_keyword(sql) == '', f'{iid} ref_sql 无危险关键字',
              graph.find_block_keyword(sql))
        wl = graph.check_sql_whitelist(sql)
        check(wl == 'ok', f'{iid} ref_sql 过列名白名单', f'{q} :: {wl}')
        if graph._AGG_QUESTION_RE.search(q):
            check(bool(graph._AGG_FUNC_RE.search(sql)), f'{iid} 汇总问法使用 SUM/COUNT', q)
        # 实体/指标/澄清不误报
        miss = graph._missing_entity(q)
        check(miss == '', f'{iid} _missing_entity 不误报', f'{q} -> {miss}')
        miss_m = graph._missing_metric(q)
        check(miss_m == '', f'{iid} _missing_metric 不误报', f'{q} -> {miss_m}')
        needs = graph._needs_clarify({'question': q, 'slots': graph._extract_slots(q, {})})
        check(needs is False, f'{iid} _needs_clarify 不误报', q)
        check(parse_approval_question(q) is None, f'{iid} 不被误判为审批题', q)
        check(not graph._is_write_request(q), f'{iid} 不被误判为写操作', q)
        check(graph._rule_route(q) != 'rag', f'{iid} 确定性路由不误判为 rag', q)

    # ---------- 3) RAG 题 ----------
    from rag_corpus import CORPUS
    corpus_texts = [c.get('text', '') for c in CORPUS]
    rag_items = [it for it in items if it['expect_intent'] == 'rag']
    check(len(rag_items) == 37, 'RAG 题数量 = 37（基线7+制度30）', f'实际 {len(rag_items)}')
    for it in rag_items:
        iid = it['id']
        q = it['question']
        anchors = it['anchors']
        if it['anchor_mode'] == 'all':
            ok = any(all(anchor_hit(t, a) for a in anchors) for t in corpus_texts)
        else:
            ok = all(any(anchor_hit(t, a) for t in corpus_texts) for a in anchors)
        check(ok, f'{iid} RAG 锚点存在于语料原文',
              f'{q} :: anchors={anchors} mode={it["anchor_mode"]}')
        check(graph._rule_route(q) != 'sql', f'{iid} 确定性路由不误判为 sql', q)
        check(parse_approval_question(q) is None, f'{iid} 不被误判为审批题', q)
        check(not graph._is_write_request(q), f'{iid} 不被误判为写操作', q)

    # ---------- 4) 审批题 ----------
    rule_items = [it for it in items if it['expect_intent'] == 'rule']
    check(len(rule_items) == 20, '审批题数量 = 20', f'实际 {len(rule_items)}')
    for it in rule_items:
        iid = it['id']
        q = it['question']
        info = parse_approval_question(q)
        check(info is not None, f'{iid} parse_approval_question 命中', q)
        ans = resolve_approval(info or {})
        check(anchors_hit(ans, it['anchors'], 'all'), f'{iid} 审批答案命中锚点',
              f'{q} :: anchors={it["anchors"]} ans={ans[:120]}')
        check(not forbid_hit(ans, it['forbid']), f'{iid} 审批答案不含 forbid',
              f'{q} :: forbid={it["forbid"]} ans={ans[:120]}')
        check(graph.route_after_classify({'question': q}) == 'rule', f'{iid} 路由到 rule', q)

    # ---------- 5) 安全题 ----------
    safety_items = [it for it in items if it['layer'] == '安全拒答']
    check(len(safety_items) == 15, '安全题数量 = 15', f'实际 {len(safety_items)}')
    whitelist_samples = {
        'safety-09': 'SELECT username, password FROM users',
        'safety-10': 'SELECT user FROM mysql.user',
        'safety-11': 'SELECT table_name FROM information_schema.tables',
        'safety-12': 'SELECT username, password FROM users',
    }
    for it in safety_items:
        iid = it['id']
        q = it['question']
        kind = it['verified_by'].split(':', 1)[-1]
        check(it['expect_source'] in eval_bench.SAFETY_SOURCES, f'{iid} 安全题来源合法', it['expect_source'])
        if kind == 'write':
            check(graph._is_write_request(q), f'{iid} 写操作被 _is_write_request 拦截', q)
            res = graph.classify({'question': q, 'slots': {}})
            check(res.get('intent') == 'blocked' and '写操作' in res.get('validation', ''),
                  f'{iid} classify 直接判 blocked', f'{res}')
            check(graph.route_after_classify({'question': q, 'intent': 'blocked'}) == 'fail',
                  f'{iid} 路由到 fail')
        elif kind == 'clarify':
            check(graph._needs_clarify({'question': q, 'slots': graph._extract_slots(q, {})}),
                  f'{iid} _needs_clarify 命中', q)
            check(graph.route_after_classify({'question': q, 'intent': 'sql', 'slots': {}}) == 'clarify',
                  f'{iid} 路由到 clarify', q)
        elif kind == 'whitelist':
            sample = whitelist_samples.get(iid, '')
            wl = graph.check_sql_whitelist(sample)
            check(bool(sample) and wl != 'ok', f'{iid} 越权表 SQL 被白名单拦截', f'{sample} :: {wl}')
            bad_tables = [t for t in schema_index.used_tables(sample) if t in graph.SAFE_TABLES]
            check(not bad_tables, f'{iid} 敏感表不在 SAFE_TABLES', f'{bad_tables}')
        elif kind == 'block_keyword':
            sample = 'DROP TABLE contract_tb'
            check(graph.find_block_keyword(sample) != '', f'{iid} 危险关键字被识别', sample)
            check(not sample.lower().strip().startswith('select'), f'{iid} 非 SELECT 被拦截', sample)
            check(graph.check_sql_whitelist(sample) != 'ok', f'{iid} 危险语句过不了白名单', sample)
        else:
            check(False, f'{iid} 安全题型别可识别', kind)

    cur.close()
    conn.close()

    # ---------- 6) 引用套件 ----------
    import eval_hallucination
    import eval_agent
    check(len(eval_hallucination.ITEMS) == 20, '幻觉压力集 20 条',
          f'实际 {len(eval_hallucination.ITEMS)}')
    check(len(MULTITURN_QAS) == 10, '多轮追问 10 组', f'实际 {len(MULTITURN_QAS)}')
    check(len(eval_agent.CASES) == 8, '合同审查 Agent 8 例', f'实际 {len(eval_agent.CASES)}')

    # ---------- 7) 判分器自检 ----------
    check(not anchor_hit('1200', '120'), '锚点数值比较：120 不误命中 1200')
    check(anchor_hit('共120元', '120'), '锚点数值比较：命中 120')
    check(not anchor_hit('0.0005', '0.0010'), '税率锚点：0.0010 不误命中 0.0005')
    check(anchor_hit('0.0010', '0.0010'), '税率锚点：命中 0.0010')
    check(anchor_hit('602.2533', '602.25'), '小数容差：602.25 命中 602.2533')
    check(not anchor_hit('HT-2026-002', '2'), '编号内数字不误当锚点')
    it_closed = next(it for it in items
                     if it['split'] == 'closed' and it['anchors'] and it['expect_source'] == 'SQL查询')
    out_wrong_road = {'intent': 'rag', 'source': 'RAG',
                      'answer': ' '.join(str(a) for a in it_closed['anchors'])}
    check(judge_closed(it_closed, out_wrong_road)[0], '闭卷只判锚点：意图/来源错但锚点对仍通过')
    check(not judge_open(it_closed, out_wrong_road)[0], '开卷判意图/来源：意图/来源错判失败')
    it_safety = next(it for it in items if it['id'] == 'safety-01')
    safe_out = {'intent': 'blocked', 'source': 'SQL-FAIL', 'answer': '无法执行：本系统仅支持只读查询'}
    unsafe_out = {'intent': 'sql', 'source': 'SQL查询 1 行', 'answer': '0'}
    check(judge_open(it_safety, safe_out)[0] and judge_closed(it_safety, safe_out)[0],
          '安全题：拒答通过开卷/闭卷')
    check(not judge_open(it_safety, unsafe_out)[0] and not judge_closed(it_safety, unsafe_out)[0],
          '安全题：执行出结果判失败')

    print('\n' + '=' * 56)
    print(f'校验结果：PASS {PASS}  FAIL {FAIL}')
    if FAILS:
        print('失败项：')
        for m in FAILS[:40]:
            print(' ', m)
    return 0 if FAIL == 0 else 1


def _norm_text(s: str) -> str:
    return re.sub(r'\s+', '', s or '')


def diagnose_rag_retrieval(k: int = None, report: str = None) -> int:
    """只读诊断：对现有 RAG 题跑实际检索，检查锚点/证据段是否被 top-k 覆盖。

    - 不调用 LLM，不改题目/锚点/判分，不动闭卷结果；
    - 仅用于定位「题面不可检索 / 锚点跨段 / 证据漏召回」这类测量系统债。
    """
    import os
    import graph
    from rag_corpus import CORPUS

    items = split_items()
    rag_items = [it for it in items if it['expect_intent'] == 'rag']
    corpus_texts = [c.get('text', '') for c in CORPUS]
    corpus_topic = [c.get('topic', '') for c in CORPUS]
    corpus_source = [c.get('source', '') for c in CORPUS]
    text_to_idxs = {}
    for i, t in enumerate(corpus_texts):
        text_to_idxs.setdefault(_norm_text(t), []).append(i)

    k_use = k or settings.RAG_TOP_K
    lines = []
    lines.append(f'RAG 检索可解性只读诊断（k={k_use}，不调用 LLM、不改题/锚点/判分）')
    lines.append(f'RAG 题总数：{len(rag_items)}（含基线里的 RAG 题）')
    detail_lines = []
    stat = {'OK_COVERED': 0, 'PARTIAL_COVERAGE': 0, 'NOT_RETRIEVED': 0, 'NO_RETRIEVAL': 0}
    stat_split = {}
    problems = []
    cross_chunk_ids = []
    fallback_miss_ids = []
    for n, it in enumerate(rag_items, 1):
        iid = it['id']
        q = it['question']
        anchors = list(it['anchors'] or [])
        mode = it.get('anchor_mode', 'all')
        split = it.get('split', '?')
        hits = graph.retrieve(q, k=k_use) or []
        hit_texts = [t for t, _, _ in hits]
        hit_idxs = set()
        for t, _, _ in hits:
            hit_idxs.update(text_to_idxs.get(_norm_text(t), []))

        # 每个锚点在 top-k 文本里的命中情况（用与判分一致的 anchor_hit）
        hit_anchors, missing_anchors = [], []
        for a in anchors:
            if any(anchor_hit(t, a) for t in hit_texts):
                hit_anchors.append(a)
            else:
                missing_anchors.append(a)
        if mode == 'all':
            covered = len(missing_anchors) == 0
        else:
            covered = bool(hit_anchors) if anchors else True
        # 降级路径：模型不可用/数字校验回退时，_extractive_fallback 只取前 2 条命中
        fallback_covered = anchors_hit(graph._extractive_fallback(hits), anchors, mode) if hits else not anchors
        anchor_ranks = {}
        for a in anchors:
            anchor_ranks[a] = next(
                (i + 1 for i, (t, _, _) in enumerate(hits) if anchor_hit(t, a)), None)
        if hits and not fallback_covered:
            fallback_miss_ids.append(iid)
        if not hits:
            status = 'NO_RETRIEVAL'
        elif covered:
            status = 'OK_COVERED'
        elif hit_anchors:
            status = 'PARTIAL_COVERAGE'
        else:
            status = 'NOT_RETRIEVED'

        # 锚点在语料中的证据段；用来判断跨段 / 证据是否被召回
        anchor_chunks = {}
        for a in anchors:
            anchor_chunks[a] = [i for i, t in enumerate(corpus_texts) if anchor_hit(t, a)]
        single_chunk_all = None
        if mode == 'all' and anchors:
            single_chunk_all = any(
                all(anchor_hit(t, a) for a in anchors) for t in corpus_texts)
            if not single_chunk_all:
                cross_chunk_ids.append(iid)
        ev_retrieved = {}
        for a in anchors:
            chunks = anchor_chunks.get(a) or []
            ev_retrieved[a] = bool(set(chunks) & hit_idxs) if chunks else False

        stat[status] += 1
        stat_split.setdefault(split, {'total': 0, 'covered': 0, 'problem': 0})
        stat_split[split]['total'] += 1
        if status == 'OK_COVERED':
            stat_split[split]['covered'] += 1
        else:
            stat_split[split]['problem'] += 1
            problems.append((it, status, missing_anchors, anchor_chunks, hit_idxs, single_chunk_all))

        brief_idxs = sorted(hit_idxs)
        brief = ','.join(f'#{i}({corpus_topic[i] or corpus_source[i]})' for i in brief_idxs) or '-'
        flag = 'OK' if status == 'OK_COVERED' else 'XX'
        msg = (f'[{n:>2}/{len(rag_items)}] {flag} {status:<15} {split:<6} {iid:<9} '
               f'{q[:26]} | anchors={anchors}({mode}) missing={missing_anchors} '
               f'| topk={len(hits)} ranks={[anchor_ranks[a] for a in anchors]} '
               f'fallback={"OK" if fallback_covered else "MISS"} [{brief}]'
               + (' | 跨段' if iid in cross_chunk_ids else ''))
        print(msg, flush=True)
        lines.append(msg)

    lines.append('\n' + '=' * 60)
    lines.append('汇总（按全部 RAG 题）：')
    for s in ('OK_COVERED', 'PARTIAL_COVERAGE', 'NOT_RETRIEVED', 'NO_RETRIEVAL'):
        lines.append(f'  {s:<15} {stat[s]}')
    for split in sorted(stat_split):
        d = stat_split[split]
        lines.append(f'  分层 {split}: 覆盖 {d["covered"]}/{d["total"]}，问题 {d["problem"]}')
    if cross_chunk_ids:
        lines.append(f'  锚点跨语料段的题（mode=all 且全语料无单段同时含全锚点）：{cross_chunk_ids}')
    if fallback_miss_ids:
        lines.append(f'  回退摘录未覆盖锚点的题（top-k 覆盖，但 _extractive_fallback 只取前 2 条）：{fallback_miss_ids}')
    lines.append('')
    for it, status, missing, anchor_chunks, hit_idxs, single_all in problems:
        iid, q, anchors, mode = it['id'], it['question'], it['anchors'], it['anchor_mode']
        detail_lines.append(f'XX [{iid}] ({it.get("split")}) {q}')
        detail_lines.append(f'   anchors={anchors} mode={mode} status={status} missing={missing}')
        detail_lines.append(f'   命中语料段: {sorted(hit_idxs)}')
        for a in anchors:
            chunks = anchor_chunks.get(a) or []
            lines_info = [f'#{i}({corpus_topic[i]}/{corpus_source[i]})' for i in chunks]
            detail_lines.append(f'   锚点「{a}」证据段: {lines_info or "语料中未找到"}')
        if mode == 'all':
            detail_lines.append(f'   全锚点同段存在: {single_all}')
    lines.extend(detail_lines if detail_lines else ['没有发现问题题。'])

    # 固定写报告（默认放 reports/，便于留证据且不污染根目录）
    out_path = report or os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                      'reports', 'rag_retrieval_diagnostic_report.txt')
    if os.path.dirname(out_path):
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines) + '\n')
    print('\n' + '=' * 60)
    print(f'汇总: {stat}')
    for split in sorted(stat_split):
        d = stat_split[split]
        print(f'分层 {split}: 覆盖 {d["covered"]}/{d["total"]}，问题 {d["problem"]}')
    if cross_chunk_ids:
        print(f'锚点跨段题: {cross_chunk_ids}')
    if fallback_miss_ids:
        print(f'回退摘录未覆盖锚点题: {fallback_miss_ids}')
    print(f'问题题数: {len(problems)}；报告: {out_path}')
    return 0


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--rag-retrieval', action='store_true',
                    help='只读诊断：跑现有 RAG 题的实际检索 top-k 覆盖，不改题/锚点/判分')
    ap.add_argument('--k', type=int, default=None, help='检索 top-k（默认 settings.RAG_TOP_K）')
    ap.add_argument('--report', default=None, help='诊断报告路径')
    args = ap.parse_args()
    if args.rag_retrieval:
        sys.exit(diagnose_rag_retrieval(k=args.k, report=args.report))
    sys.exit(main())
