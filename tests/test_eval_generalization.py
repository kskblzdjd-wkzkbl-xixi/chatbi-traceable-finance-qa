# -*- coding: utf-8 -*-
"""T2-B1 泛化集结构校验：题面零重复、全部 SQL 口径、ref_sql 过白名单、锚点非空。"""
import eval_generalization as eg
from graph import check_sql_whitelist


def test_generalization_items_structure_and_no_overlap():
    items = eg.build_items()
    assert len(items) == 20
    assert len({it['id'] for it in items}) == 20
    existing = eg._existing_questions()
    for it in items:
        assert it['question'] not in existing, it['id']
        assert it['expect_intent'] == 'sql'
        assert it['expect_source'] == 'SQL查询'
        assert it['anchors'], it['id']
        assert it['ref_sql'], it['id']
        assert check_sql_whitelist(it['ref_sql']) == 'ok', it['id']
