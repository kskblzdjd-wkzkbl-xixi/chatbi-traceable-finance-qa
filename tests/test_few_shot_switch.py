# -*- coding: utf-8 -*-
"""T2-B0 few-shot 开关：默认开启，CHATBI_FEW_SHOT=0 关闭，无 few-shot prompt 不含示例。"""
import graph


def test_few_shot_enabled_default(monkeypatch):
    monkeypatch.delenv('CHATBI_FEW_SHOT', raising=False)
    assert graph.few_shot_enabled() is True


def test_few_shot_disabled_values(monkeypatch):
    for value in ('0', 'false', 'False', 'off', 'no'):
        monkeypatch.setenv('CHATBI_FEW_SHOT', value)
        assert graph.few_shot_enabled() is False, value


def test_few_shot_enabled_values(monkeypatch):
    for value in ('1', 'true', 'on', ''):
        monkeypatch.setenv('CHATBI_FEW_SHOT', value)
        assert graph.few_shot_enabled() is True, value


def test_prompt_with_and_without_few_shot():
    # 默认 prompt：system + few-shot 块 + human；零 few-shot prompt：system + human
    assert len(graph.gen_sql_prompt.messages) == 3
    assert len(graph.gen_sql_prompt_no_fewshot.messages) == 2
    few_shot_questions = [e['q'] for e in graph.sql_examples]
    default_text = str(graph.gen_sql_prompt.messages)
    no_few_shot_text = str(graph.gen_sql_prompt_no_fewshot.messages)
    assert few_shot_questions[0] in default_text
    assert few_shot_questions[0] not in no_few_shot_text
