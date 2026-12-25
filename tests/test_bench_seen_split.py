# -*- coding: utf-8 -*-
"""T1 seen/unseen 分栏：seen 判定与 few-shot 一致、不删题不改拆分、统计可复现。"""
import difflib

import eval_bench
import graph


def test_seen_ids_match_few_shot_similarity():
    items = eval_bench.build_items()
    examples = [e['q'] for e in graph.sql_examples]
    computed = {
        it['id'] for it in items
        if max((difflib.SequenceMatcher(None, it['question'], q).ratio() for q in examples), default=0)
        >= eval_bench.SEEN_SIM_THRESHOLD
    }
    assert computed == set(eval_bench.SEEN_IDS)
    assert len(eval_bench.SEEN_IDS) == 21
    exact = {
        it['id'] for it in items
        if any(it['question'] == q for q in examples)
    }
    assert exact == {'base-03', 'base-05', 'base-07', 'base-08', 'base-10', 'change-01'}


def test_split_items_marks_seen_without_changing_split():
    items = eval_bench.split_items()
    assert len(items) == 200
    assert sum(1 for it in items if it['seen']) == 21
    assert sum(1 for it in items if it['split'] == 'open') == 155
    assert sum(1 for it in items if it['split'] == 'closed') == 45
    # 开卷 18 道 seen、闭卷 3 道 seen
    assert sum(1 for it in items if it['seen'] and it['split'] == 'open') == 18
    assert sum(1 for it in items if it['seen'] and it['split'] == 'closed') == 3
    # 题量、锚点、拆分都不因 seen 标记改变
    ids = {it['id'] for it in items}
    assert len(ids) == 200


def test_bench_stats_reports_seen_unseen():
    st = eval_bench.bench_stats()
    assert st['total'] == 200
    assert st['seen'] == 21
    assert st['unseen'] == 179


def test_list_output_contains_seen_unseen(capsys):
    eval_bench._print_stats(eval_bench.split_items())
    out = capsys.readouterr().out
    assert 'seen' in out and 'unseen' in out
