# -*- coding: utf-8 -*-
import uuid

import pytest
from fastapi.testclient import TestClient

import metric_alias
import server


def test_alias_stats_and_filters():
    st = metric_alias.stats()
    assert st['total_candidates'] == 100
    assert st['mapped_seed'] == 41
    assert st['candidate_manual_review'] == 59
    assert st['manual_confirmed'] == 0
    assert len(metric_alias.list_items('mapped')) == 41
    assert len(metric_alias.list_items('candidate')) == 59
    with pytest.raises(ValueError):
        metric_alias.list_items('bad')


def test_resolve_alias_only_official_seed():
    assert metric_alias.resolve_alias('NetIncomeLoss') == '净利润'
    assert metric_alias.resolve_alias('Revenues') == '营业收入'
    cand = 'StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest'
    assert metric_alias.lookup(cand)['mapping_status'] == 'candidate_manual_review'
    assert metric_alias.resolve_alias(cand) == ''
    assert metric_alias.resolve_alias('不存在的科目') == ''


def test_alias_api_requires_token_and_filters(monkeypatch):
    with TestClient(server.app) as client:
        monkeypatch.setattr(server, 'ACCESS_TOKEN', 'tok')
        assert client.get('/api/metric-aliases').status_code == 401
        r = client.get('/api/metric-aliases?status=candidate', headers={'X-Access-Token': 'tok'})
        assert r.status_code == 200
        body = r.json()
        assert body['stats']['total_candidates'] == 100
        assert all(x['mapping_status'] == 'candidate_manual_review' for x in body['items'])
        assert client.get('/api/metric-aliases?status=bad',
                          headers={'X-Access-Token': 'tok'}).status_code == 400
