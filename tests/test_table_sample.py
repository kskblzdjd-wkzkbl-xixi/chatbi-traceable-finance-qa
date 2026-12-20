# -*- coding: utf-8 -*-
# /api/table_sample 单测：白名单、行数上限、Decimal 转字符串（不连真实 MySQL）
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

import server


class _FakeCursor:
    def __init__(self):
        self.description = [('contract_no',), ('contract_amount',)]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, args=None):
        self._agg = 'COUNT(*)' in sql

    def fetchone(self):
        return (12,)

    def fetchall(self):
        if getattr(self, '_agg', False):
            return [(12,)]
        return [('HT-2024-001', Decimal('1930000.00')), ('HT-2024-002', Decimal('880000.00'))]

    def close(self):
        pass


class _FakeConn:
    def cursor(self):
        return _FakeCursor()

    def close(self):
        pass


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(server.pymysql, 'connect', lambda **kw: _FakeConn())
    with TestClient(server.app) as c:
        yield c


def test_table_sample_ok(client):
    r = client.get('/api/table_sample', params={'table': 'contract_tb', 'limit': 10})
    assert r.status_code == 200
    d = r.json()
    assert d['table'] == 'contract_tb'
    assert d['total'] == 12
    assert d['columns'] == ['contract_no', 'contract_amount']
    assert d['rows'][0] == ['HT-2024-001', '1930000.00']   # Decimal 统一转字符串


def test_table_sample_rejects_unknown_table(client):
    r = client.get('/api/table_sample', params={'table': 'users'})
    assert r.status_code == 400


def test_table_sample_limit_capped(client):
    r = client.get('/api/table_sample', params={'table': 'contract_tb', 'limit': 999})
    assert r.status_code == 200
    assert r.json()['limit'] == 50
