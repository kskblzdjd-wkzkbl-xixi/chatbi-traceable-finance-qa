# -*- coding: utf-8 -*-
"""12A 独立答题模型评测测试：白名单输入、确定性判分、solver≠reviewer、可恢复 JSONL、统计与 CLI dry/fake。"""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts' / 'run_public_answer_eval.py'


def _load():
    spec = importlib.util.spec_from_file_location('run_public_answer_eval', SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


PAE = _load()


def _items():
    return PAE.rpe.load_jsonl(PAE.DEFAULT_EVAL)


def test_solver_payload_whitelist_never_leaks_truth_or_rubric():
    for it in _items():
        payload = PAE.build_solver_payload(it)
        assert set(payload) == set(PAE.SOLVER_ALLOWED_KEYS) == {'question', 'source_records'}
        prompt = PAE.build_solver_prompt(it)
        for marker in ('"truth"', '"rubric"', '"python_truth"', '"evidence"',
                       '"source_evidence"', '"source_record_sha256s"', '"traps"'):
            assert marker not in prompt, f"{it['id']} 泄露字段 {marker}"
    # 同一题输入哈希确定性；不同题输入哈希不同（全 51 题两两不同）
    hashes = [PAE.solver_input_hash(it) for it in _items()]
    assert len(set(hashes)) == len(hashes) == 51


def test_deterministic_scoring_rules():
    def mk(op, truth):
        return {'python_truth': {'op': op}, 'truth': truth}

    # 十进制：去尾零/千分位/货币符号可归一，但数值必须完全相等
    dec = mk('field_decimal', '2975000')
    for ok in ('2975000', '2975000.0', '2,975,000', '$2975000', ' 2975000 ', 2975000):
        assert PAE.score_candidate(dec, ok)['correct'] is True, ok
    for bad in ('2975000.0001', '2975001', 'abc', None):
        assert PAE.score_candidate(dec, bad)['correct'] is False, bad
    neg = mk('sum_decimal_filtered', '-32820.96')
    assert PAE.score_candidate(neg, '-32820.96')['correct'] is True
    assert PAE.score_candidate(neg, '-32820.960')['correct'] is True
    assert PAE.score_candidate(neg, '32820.96')['correct'] is False
    zero = mk('field_decimal', '0')
    assert PAE.score_candidate(zero, '0.0000')['correct'] is True
    assert PAE.score_candidate(zero, '-0')['correct'] is True
    assert PAE.score_candidate(zero, '0.01')['correct'] is False

    # 空值：只有 null/缺失语义算对，不能臆测为 0 或 N/A
    null_item = mk('field_or_null', None)
    for ok in (None, 'null', 'NULL', '缺失', '空', '空字符串', ''):
        assert PAE.score_candidate(null_item, ok)['correct'] is True, ok
    for bad in ('0', 'N/A', 'none-of-these'):
        assert PAE.score_candidate(null_item, bad)['correct'] is False, bad

    # 文本：去除首尾空白/引号后逐字符一致（区分大小写）
    text_item = mk('field_text', 'EUR')
    assert PAE.score_candidate(text_item, 'EUR')['correct'] is True
    assert PAE.score_candidate(text_item, ' EUR ')['correct'] is True
    assert PAE.score_candidate(text_item, '"EUR"')['correct'] is True
    assert PAE.score_candidate(text_item, 'eur')['correct'] is False
    assert PAE.score_candidate(text_item, 'USD')['correct'] is False

    # 计数（整数）
    int_item = mk('count_rows_filtered', 2)
    for ok in (2, '2', '2.0'):
        assert PAE.score_candidate(int_item, ok)['correct'] is True, ok
    for bad in ('2.5', '3', None):
        assert PAE.score_candidate(int_item, bad)['correct'] is False, bad

    # 比较（布尔）
    bool_item = mk('compare_two_values', True)
    for ok in (True, 'true', 'TRUE'):
        assert PAE.score_candidate(bool_item, ok)['correct'] is True, ok
    for bad in (False, 'false', '是', None):
        assert PAE.score_candidate(bool_item, bad)['correct'] is False, bad


def test_parse_solver_output_variants():
    assert PAE.parse_solver_output('{"answer": "2975000", "basis": "x"}')[0] == '2975000'
    assert PAE.parse_solver_output('true')[0] is True
    assert PAE.parse_solver_output('null')[0] is None
    assert PAE.parse_solver_output('  -32820.96  ')[0] == '-32820.96'
    assert PAE.parse_solver_output('') == (None, False, 'empty_output')
    val, ok, err = PAE.parse_solver_output('```json\n{"answer": 2}\n```')
    assert ok and val == 2


def test_validate_models_enforces_solver_reviewer_separation():
    with pytest.raises(PAE.ConfigError):
        PAE.validate_models('ollama', 'qwen3:4b', 'ollama', 'qwen3:4b')
    sep = PAE.validate_models('ollama', 'qwen3:4b', 'ollama', 'qwen3:8b')
    assert sep['model_separated'] is True and sep['same_model_override'] is False
    assert PAE.validate_models('ollama', 'qwen3:4b', 'ollama', 'qwen3:4b',
                               allow_same_model=True)['same_model_override'] is True


def _make_solver(answers_by_question, calls):
    def solver(system_prompt, user_prompt):
        calls.append(1)
        # 从 prompt 里取出白名单 payload 的 question（不依赖 truth 等任何字段）
        start = user_prompt.find('{')
        payload = json.loads(user_prompt[start:])
        assert set(payload) == {'question', 'source_records'}
        q = payload['question']
        return json.dumps({'answer': answers_by_question[q], 'basis': 'test'}, ensure_ascii=False)
    return solver


def test_run_pipeline_fake_solver_reviewer_resume_and_stats(tmp_path):
    items = _items()
    # 取 3 道不同类型：decimal / null / text（从真实固定集按 op 选）
    picks = []
    for op in ('field_decimal', 'field_or_null', 'field_text'):
        picks.append(next(it for it in items if (it.get('python_truth') or {}).get('op') == op))
    answers = {it['question']: (it['truth'] if it['truth'] is not None else 'null') for it in picks}
    calls = []
    solver = _make_solver(answers, calls)
    reviewer = PAE.ifr.FakeReviewer()
    out = tmp_path / 'ans.jsonl'
    md = tmp_path / 'ans.md'

    res = PAE.run_answer_eval(
        picks, solver, reviewer, mode='fake',
        solver_provider='fake-a', solver_model='solver-a',
        reviewer_provider='fake-b', reviewer_model='reviewer-b',
        output_jsonl=out, resume=True)
    assert res['stats']['total'] == 3
    assert res['stats']['correct'] == 3
    assert res['stats']['accuracy'] == 1.0
    assert res['stats']['solver_errors'] == 0
    assert res['stats']['canary_total'] == 2 and res['stats']['canary_ok'] is True
    assert res['meta']['model_separated'] is True
    assert res['meta']['is_real_model_score'] is False
    assert res['meta']['is_human_gold'] is False
    assert res['meta']['solver_provider'] == 'fake-a' and res['meta']['solver_model'] == 'solver-a'
    assert res['meta']['reviewer_provider'] == 'fake-b' and res['meta']['reviewer_model'] == 'reviewer-b'
    assert len(calls) == 3
    # 来源/题型/陷阱统计齐全
    assert sum(v['total'] for v in res['stats']['by_source'].values()) == 3
    assert sum(v['total'] for v in res['stats']['by_query_type'].values()) == 3
    assert res['stats']['by_trap'] and all('accuracy' in v for v in res['stats']['by_trap'].values())
    # 盲评（FakeReviewer）：db_result 出现在候选答案中 → pass
    assert res['stats']['reviewer_verdicts'].get('pass') == 3
    assert res['stats']['scorer_vs_reviewer']['scorer_correct_reviewer_pass'] == 3

    PAE.write_outputs(res, out, md, eval_info={'path': 'x', 'sha256': 'y', 'count': 3}, resume=True)
    lines = [json.loads(x) for x in out.read_text(encoding='utf-8').splitlines() if x.strip()]
    assert len(lines) == 2 + 3  # 2 canary + 3 answer
    md_text = md.read_text(encoding='utf-8')
    assert '独立答题模型评测' in md_text
    assert 'solver：fake-a / solver-a' in md_text and 'reviewer（独立盲评）：fake-b / reviewer-b' in md_text

    # 恢复：再跑同一输出，0 次新 solver 调用、不重复追加
    calls.clear()
    res2 = PAE.run_answer_eval(
        picks, solver, reviewer, mode='fake',
        solver_provider='fake-a', solver_model='solver-a',
        reviewer_provider='fake-b', reviewer_model='reviewer-b',
        output_jsonl=out, resume=True)
    assert calls == []
    assert res2['stats']['correct'] == 3
    lines2 = [json.loads(x) for x in out.read_text(encoding='utf-8').splitlines() if x.strip()]
    assert len(lines2) == 5

    # 答错时确定性判分与 reviewer 一致判 fail
    bad_answers = dict(answers)
    bad_answers[picks[0]['question']] = '999999999'
    calls.clear()
    res3 = PAE.run_answer_eval(
        picks, _make_solver(bad_answers, calls), reviewer, mode='fake',
        solver_provider='fake-a', solver_model='solver-a',
        reviewer_provider='fake-b', reviewer_model='reviewer-b',
        output_jsonl=tmp_path / 'bad.jsonl', resume=False)
    assert res3['stats']['correct'] == 2 and res3['stats']['wrong'] == 1
    assert res3['stats']['accuracy'] == round(2 / 3, 4)
    assert res3['stats']['reviewer_verdicts'].get('fail') == 1
    assert res3['stats']['scorer_vs_reviewer']['scorer_wrong_reviewer_fail_or_uncertain'] == 1


def test_solver_error_is_recorded_not_crashing(tmp_path):
    items = _items()[:2]

    def boom(system_prompt, user_prompt):
        raise RuntimeError('ollama down')

    res = PAE.run_answer_eval(
        items, boom, PAE.ifr.FakeReviewer(), mode='fake',
        solver_provider='fake-a', solver_model='solver-a',
        reviewer_provider='fake-b', reviewer_model='reviewer-b',
        output_jsonl=tmp_path / 'err.jsonl', resume=False, include_canary=False)
    assert res['stats']['total'] == 2
    assert res['stats']['solver_errors'] == 2
    assert res['stats']['correct'] == 0
    recs = [r for r in res['records'] if r['kind'] == 'answer']
    assert all(r['status'] == 'solver_error' for r in recs)
    assert all(r['review']['issues'] == ['solver_error_no_review'] for r in recs)


def test_cli_dry_run_and_fake_limit(tmp_path):
    out1, md1 = tmp_path / 'dry.jsonl', tmp_path / 'dry.md'
    r = subprocess.run([sys.executable, str(SCRIPT), '--mode', 'dry-run',
                        '--output-jsonl', str(out1), '--output-summary', str(md1)],
                       cwd=ROOT, capture_output=True, text=True, encoding='utf-8')
    assert r.returncode == 0, r.stdout + r.stderr
    recs = [json.loads(x) for x in out1.read_text(encoding='utf-8').splitlines() if x.strip()]
    answers = [x for x in recs if x.get('kind') == 'answer']
    assert len(answers) == 51
    assert all(x['status'] == 'dry_run' for x in answers)
    assert all('correct' in x['score'] and 'reason' in x['score'] for x in answers)
    text = md1.read_text(encoding='utf-8')
    assert '独立答题模型评测' in text and 'dry-run' in text and 'is_human_gold=false' in text

    out2, md2 = tmp_path / 'fake.jsonl', tmp_path / 'fake.md'
    r2 = subprocess.run([sys.executable, str(SCRIPT), '--mode', 'fake', '--limit', '2',
                         '--no-canary', '--output-jsonl', str(out2), '--output-summary', str(md2)],
                        cwd=ROOT, capture_output=True, text=True, encoding='utf-8')
    assert r2.returncode == 0, r2.stdout + r2.stderr
    recs2 = [json.loads(x) for x in out2.read_text(encoding='utf-8').splitlines() if x.strip()]
    assert len(recs2) == 2
    assert 'fake' in md2.read_text(encoding='utf-8')
