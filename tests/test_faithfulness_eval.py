# -*- coding: utf-8 -*-
"""语义忠实度评测测试：fake judge 解析/聚合/跳过路径/报告写出，全部离线不联网。"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import eval_faithfulness as ef  # noqa: E402


def _sample(**kw):
    base = {
        'id': 'fs-01',
        'question': '去西藏出差伙食补助是多少？',
        'answer': '去西藏出差伙食补助是每人每天 120 元。【参考来源】差旅报销',
        'sources': [{'text': '去西藏出差伙食补助标准为每人每天 120 元。',
                     'topic': '差旅报销', 'source': '制度.pdf'}],
    }
    base.update(kw)
    return base


def _fake_judge(claims=None, raw=None, exc=None):
    calls = []

    def judge(system_prompt, user_prompt):
        calls.append((system_prompt, user_prompt))
        if exc is not None:
            raise exc
        if raw is not None:
            return raw
        return json.dumps({'claims': claims or []}, ensure_ascii=False)

    return judge, calls


# ---------- judge 输出解析 ----------
def test_parse_judge_output_supported_unsupported_uncertain():
    raw = json.dumps({'claims': [
        {'claim': '补助是 120 元', 'label': 'supported', 'reason': '证据1'},
        {'claim': '需要部门审批', 'label': 'unsupported', 'reason': '证据未提'},
        {'claim': '可以报销住宿', 'label': 'uncertain', 'reason': '证据含糊'},
    ]}, ensure_ascii=False)
    sem = ef.parse_judge_output(raw)
    assert sem['parse_error'] is None
    assert sem['label_counts'] == {'supported': 1, 'unsupported': 1, 'uncertain': 1}
    assert sem['sample_verdict'] == 'unfaithful'
    assert sem['supported_rate'] == round(1 / 3, 4)
    assert [c['label'] for c in sem['claims']] == ['supported', 'unsupported', 'uncertain']


def test_parse_judge_output_aliases_fenced_and_unknown_label():
    raw = '```json\n' + json.dumps({'claims': [
        {'claim': 'A', 'label': '支持'},
        {'claim': 'B', 'label': 'not-supported'},
        {'claim': 'C', 'label': '无法确认'},
        {'claim': 'D', 'label': 'weird_label'},
    ]}, ensure_ascii=False) + '\n```'
    sem = ef.parse_judge_output(raw)
    assert sem['parse_error'] is None
    assert sem['label_counts'] == {'supported': 1, 'unsupported': 1, 'uncertain': 2}
    assert sem['unknown_labels'] == ['weird_label']


def test_parse_judge_output_parse_error_and_empty_claims():
    bad = ef.parse_judge_output('这不是 JSON，也没有大括号')
    assert bad['parse_error']
    assert bad['sample_verdict'] == 'parse_error'
    assert bad['total_claims'] == 0 and bad['supported_rate'] is None
    missing = ef.parse_judge_output('{"result": "ok"}')
    assert missing['parse_error'] == '缺少 claims 数组'
    empty = ef.parse_judge_output('{"claims": []}')
    assert empty['parse_error'] is None
    assert empty['sample_verdict'] == 'no_claims'
    assert empty['total_claims'] == 0
    verdicts = [
        ('{"claims":[{"claim":"a","label":"supported"}]}', 'faithful'),
        ('{"claims":[{"claim":"a","label":"uncertain"}]}', 'uncertain'),
        ('{"claims":[{"claim":"a","label":"unsupported"},{"claim":"b","label":"supported"}]}', 'unfaithful'),
    ]
    for raw, expected in verdicts:
        assert ef.parse_judge_output(raw)['sample_verdict'] == expected


# ---------- 逐条评测 ----------
def test_evaluate_sample_with_fake_judge_supported_and_prompt_independence():
    judge, calls = _fake_judge([
        {'claim': '补助 120 元', 'label': 'supported', 'reason': '证据1'},
    ])
    r = ef.evaluate_sample(_sample(), judge=judge)
    assert r['status'] == 'judged'
    assert r['semantic']['sample_verdict'] == 'faithful'
    assert r['semantic']['label_counts']['supported'] == 1
    assert r['semantic']['supported_rate'] == 1.0
    assert r['heuristic']['heuristic'] is True
    assert r['heuristic']['numeric_grounding_rate'] == 1.0
    assert len(calls) == 1
    system_prompt, user_prompt = calls[0]
    assert '独立' in system_prompt and '证据' in system_prompt
    assert 'external' not in system_prompt.lower() or '外部知识' in system_prompt
    assert '去西藏出差伙食补助是多少' in user_prompt
    assert '证据1' in user_prompt and '每人每天 120 元' in user_prompt
    # 来源尾注不作为 claim 交给 judge
    assert '【参考来源】' not in user_prompt


def test_evaluate_sample_with_fake_judge_mixed_verdicts():
    judge, _ = _fake_judge([
        {'claim': 'A', 'label': 'supported', 'reason': ''},
        {'claim': 'B', 'label': 'unsupported', 'reason': ''},
    ])
    r = ef.evaluate_sample(_sample(), judge=judge)
    assert r['status'] == 'judged'
    assert r['semantic']['sample_verdict'] == 'unfaithful'
    assert r['semantic']['supported_rate'] == 0.5

    judge2, _ = _fake_judge([{'claim': 'A', 'label': 'uncertain', 'reason': ''}])
    r2 = ef.evaluate_sample(_sample(), judge=judge2)
    assert r2['status'] == 'judged'
    assert r2['semantic']['sample_verdict'] == 'uncertain'


def test_evaluate_sample_skipped_without_judge_never_fakes_score():
    r = ef.evaluate_sample(_sample(), judge=None)
    assert r['status'] == 'skipped'
    assert '未执行语义 judge' in r['reason']
    assert r['semantic'] is None
    assert r['heuristic']['heuristic'] is True
    assert '不等价于语义' in r['heuristic']['note']


def test_evaluate_sample_judge_error_and_parse_error_and_no_claims():
    judge, _ = _fake_judge(exc=RuntimeError('network down'))
    r = ef.evaluate_sample(_sample(), judge=judge)
    assert r['status'] == 'judge_error'
    assert r['semantic'] is None and '调用失败' in r['reason']

    judge2, _ = _fake_judge(raw='not json')
    r2 = ef.evaluate_sample(_sample(), judge=judge2)
    assert r2['status'] == 'parse_error'
    assert r2['semantic']['parse_error']

    judge3, _ = _fake_judge(claims=[])
    r3 = ef.evaluate_sample(_sample(), judge=judge3)
    assert r3['status'] == 'no_claims'
    assert r3['semantic']['sample_verdict'] == 'no_claims'


# ---------- 启发式指标 ----------
def test_heuristic_metrics_sentence_overlap_and_numeric_grounding():
    s = _sample(answer='去西藏出差伙食补助是每人每天 120 元。另外还有 999 元补贴。')
    h = ef.heuristic_metrics(s)
    assert h['heuristic'] is True
    assert h['answer_numbers'] == ['120', '999']
    assert h['ungrounded_numbers'] == ['999']
    assert h['numeric_grounding_rate'] == 0.5
    assert 0.0 <= h['sentence_overlap_ratio'] <= 1.0
    assert h['sentence_overlap_ratio'] >= 0.5
    no_num = ef.heuristic_metrics(_sample(answer='按制度执行。'))
    assert no_num['numeric_grounding_rate'] is None
    assert no_num['ungrounded_numbers'] == []


# ---------- 聚合 ----------
def test_aggregate_results_judged_skipped_error_and_all_skipped():
    j_ok, _ = _fake_judge([{'claim': 'a', 'label': 'supported'},
                           {'claim': 'b', 'label': 'supported'}])
    j_mix, _ = _fake_judge([{'claim': 'a', 'label': 'supported'},
                            {'claim': 'b', 'label': 'unsupported'},
                            {'claim': 'c', 'label': 'uncertain'}])
    j_err, _ = _fake_judge(exc=RuntimeError('boom'))
    results = [
        ef.evaluate_sample(_sample(id='s1'), judge=j_ok),
        ef.evaluate_sample(_sample(id='s2'), judge=j_mix),
        ef.evaluate_sample(_sample(id='s3'), judge=None),
        ef.evaluate_sample(_sample(id='s4'), judge=j_err),
    ]
    agg = ef.aggregate_results(results)
    assert agg['status'] == 'evaluated'
    assert agg['total_samples'] == 4
    assert agg['judged_samples'] == 2
    assert agg['skipped_samples'] == 1
    assert agg['error_samples'] == 1
    assert agg['total_claims'] == 5
    assert agg['supported_claims'] == 3
    assert agg['unsupported_claims'] == 1
    assert agg['uncertain_claims'] == 1
    assert agg['semantic_faithfulness_score'] == 0.6
    assert agg['claim_support_rate'] == 0.6
    assert agg['faithful_samples'] == 1
    assert agg['sample_faithful_rate'] == 0.5

    skipped_agg = ef.aggregate_results([ef.evaluate_sample(_sample(), judge=None)])
    assert skipped_agg['status'] == 'skipped'
    assert skipped_agg['semantic_faithfulness_score'] is None
    assert '未执行语义 judge' in skipped_agg['notes']

    err_agg = ef.aggregate_results([ef.evaluate_sample(_sample(), judge=j_err)])
    assert err_agg['status'] == 'error'
    assert err_agg['semantic_faithfulness_score'] is None


# ---------- LLM judge 配置解析 ----------
def test_resolve_judge_skip_paths_and_model_separation():
    judge, meta = ef.resolve_judge(env={})
    assert judge is None
    assert 'FAITHFULNESS_JUDGE_MODEL' in meta['reason']
    assert '未执行语义 judge' in meta['reason']

    judge, meta = ef.resolve_judge(env={'FAITHFULNESS_JUDGE_MODEL': 'judge-x',
                                        'FAITHFULNESS_JUDGE_PROVIDER': 'openai'})
    assert judge is None
    assert 'API_KEY' in meta['reason'] and '未执行语义 judge' in meta['reason']

    judge, meta = ef.resolve_judge(env={'FAITHFULNESS_JUDGE_MODEL': 'judge-x',
                                        'FAITHFULNESS_JUDGE_PROVIDER': 'bad'})
    assert judge is None and 'provider' in meta['reason']

    judge, meta = ef.resolve_judge(env={
        'FAITHFULNESS_JUDGE_MODEL': 'judge-x',
        'FAITHFULNESS_JUDGE_PROVIDER': 'openai',
        'FAITHFULNESS_JUDGE_API_KEY': 'super-secret-key',
        'FAITHFULNESS_JUDGE_BASE_URL': 'http://judge.local/v1',
    })
    assert isinstance(judge, ef.HttpJudge)
    assert meta['model'] == 'judge-x' and 'reason' not in meta or meta.get('reason') == ''
    assert 'super-secret-key' not in json.dumps(meta, ensure_ascii=False)
    assert 'api_key' not in meta

    judge2, meta2 = ef.resolve_judge(env={'FAITHFULNESS_JUDGE_MODEL': 'qwen-judge',
                                          'FAITHFULNESS_JUDGE_PROVIDER': 'ollama'})
    assert isinstance(judge2, ef.HttpJudge)
    assert meta2['model'] == 'qwen-judge'


# ---------- 样本读取与报告写出 ----------
def test_load_samples_json_and_jsonl(tmp_path):
    arr = [
        {'id': 'a', 'question': 'Q1', 'answer': 'A1', 'sources': [{'text': 'S1'}]},
        {'question': 'Q2', 'answer': 'A2', 'evidence': 'S2'},
        {'query': 'Q3', 'response': 'A3', 'contexts': ['S3a', 'S3b']},
    ]
    p_json = tmp_path / 'samples.json'
    p_json.write_text(json.dumps(arr, ensure_ascii=False), encoding='utf-8')
    samples = ef.load_samples(str(p_json))
    assert len(samples) == 3
    assert samples[0]['sources'][0]['text'] == 'S1'
    assert samples[1]['sources'][0]['text'] == 'S2'
    assert [s['text'] for s in samples[2]['sources']] == ['S3a', 'S3b']
    assert samples[1]['id'] == 'faith-02'
    p_jsonl = tmp_path / 'samples.jsonl'
    p_jsonl.write_text('\n'.join(json.dumps(x, ensure_ascii=False) for x in arr), encoding='utf-8')
    assert len(ef.load_samples(str(p_jsonl))) == 3
    empty = tmp_path / 'empty.jsonl'
    empty.write_text('', encoding='utf-8')
    assert ef.load_samples(str(empty)) == []


def test_run_eval_writes_json_and_text_report_with_fake_judge(tmp_path):
    judge, _ = _fake_judge([
        {'claim': '补助 120 元', 'label': 'supported', 'reason': '证据1'},
        {'claim': '需要审批', 'label': 'unsupported', 'reason': '证据未提'},
    ])
    txt = tmp_path / 'report.txt'
    js = tmp_path / 'report.json'
    report, agg = ef.run_eval([_sample()], judge=judge,
                              judge_meta={'provider': 'fake', 'model': 'fake-judge', 'reason': ''},
                              txt_path=str(txt), json_path=str(js))
    assert agg['status'] == 'evaluated'
    assert agg['semantic_faithfulness_score'] == 0.5
    data = json.loads(js.read_text(encoding='utf-8'))
    assert data['module'] == 'eval_faithfulness'
    assert data['aggregate']['semantic_faithfulness_score'] == 0.5
    assert data['results'][0]['status'] == 'judged'
    assert data['results'][0]['heuristic']['heuristic'] is True
    text = txt.read_text(encoding='utf-8')
    assert '语义忠实度评测' in text
    assert 'supported=1' in text and 'unsupported=1' in text
    assert '启发式（非语义分数）' in text


def test_run_eval_skipped_report_explicitly_no_semantic_score(tmp_path):
    txt = tmp_path / 'skipped.txt'
    js = tmp_path / 'skipped.json'
    report, agg = ef.run_eval([_sample()], judge=None, judge_meta={
        'provider': 'openai', 'model': '', 'reason': '未配置 FAITHFULNESS_JUDGE_MODEL，未执行语义 judge'},
        txt_path=str(txt), json_path=str(js))
    assert agg['status'] == 'skipped'
    assert agg['semantic_faithfulness_score'] is None
    data = json.loads(js.read_text(encoding='utf-8'))
    assert data['aggregate']['status'] == 'skipped'
    assert data['aggregate']['semantic_faithfulness_score'] is None
    assert data['results'][0]['status'] == 'skipped'
    assert data['results'][0]['semantic'] is None
    text = txt.read_text(encoding='utf-8')
    assert '未执行语义 judge' in text
    assert '不伪造分数' in text


def test_main_cli_skip_path_writes_report(tmp_path, monkeypatch, capsys):
    for key in ('FAITHFULNESS_JUDGE_MODEL', 'FAITHFULNESS_JUDGE_PROVIDER',
                'FAITHFULNESS_JUDGE_API_KEY', 'FAITHFULNESS_JUDGE_BASE_URL',
                'OPENAI_API_KEY'):
        monkeypatch.delenv(key, raising=False)
    samples = tmp_path / 'samples.jsonl'
    samples.write_text(json.dumps(_sample(), ensure_ascii=False), encoding='utf-8')
    txt = tmp_path / 'out.txt'
    js = tmp_path / 'out.json'
    rc = ef.main(['--samples', str(samples), '--report', str(txt), '--json', str(js)])
    assert rc == 0
    data = json.loads(js.read_text(encoding='utf-8'))
    assert data['aggregate']['status'] == 'skipped'
    assert data['aggregate']['semantic_faithfulness_score'] is None
    assert '未执行语义 judge' in txt.read_text(encoding='utf-8')
    out = capsys.readouterr().out
    assert '语义分数=None' in out
