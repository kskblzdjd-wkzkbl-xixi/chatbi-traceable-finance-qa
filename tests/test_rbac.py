# -*- coding: utf-8 -*-
# RBAC 部门级数据隔离单测：角色表级权限 + 部门行级注入 + 越权拒绝 + server 集成（不依赖 MySQL）
import time

import pytest
from fastapi.testclient import TestClient

import security
import server


def _wait_job(client, job_id, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        j = client.get(f'/api/job/{job_id}').json()
        if j['status'] in ('done', 'error'):
            return j
        time.sleep(0.03)
    raise AssertionError(f'job {job_id} timeout')


def test_role_defs_cover_three_roles():
    assert {'admin', 'finance', 'auditor'} <= set(security.ROLE_DEFS)
    for r in ('admin', 'finance', 'auditor'):
        assert security.ROLE_DEFS[r]['allowed_tables']
        assert security.ROLE_DEFS[r]['dept_scope'] in ('all', 'dept')


def test_can_access_table_by_role():
    assert security.can_access_table('fin_report_tb', 'admin')
    assert security.can_access_table('payment_tb', 'finance')
    assert security.can_access_table('contract_main_tb', 'auditor')
    # 审计不含财务月报原始指标
    assert security.can_access_table('fin_report_tb', 'auditor') is False
    # 未知角色/未知表一律拒绝
    assert security.can_access_table('payment_tb', 'guest') is False
    assert security.can_access_table('mysql_user', 'admin') is False


def test_apply_row_scope_rejects_unknown_role():
    with pytest.raises(PermissionError):
        security.apply_row_scope('SELECT SUM(paid_amount) FROM payment_tb', 'guest', '工程部')


def test_apply_row_scope_rejects_forbidden_table():
    with pytest.raises(PermissionError):
        security.apply_row_scope(
            'SELECT ytd_amount FROM fin_report_tb WHERE report_month=\'202608\'', 'auditor')


def test_apply_row_scope_injects_dept_before_tail_clauses():
    sql = ('SELECT SUM(paid_amount) FROM payment_tb WHERE project_name=\'滨海应急指挥平台\' '
           'ORDER BY paid_amount DESC LIMIT 3')
    out = security.apply_row_scope(sql, 'finance', '工程部')
    assert "payment_tb.dept = '工程部'" in out
    assert ' AND (payment_tb.dept' in out            # 已有 WHERE → 用 AND 连接
    assert out.index('dept =') < out.index('ORDER BY')   # 条件在 ORDER BY 之前，SQL 仍合法
    assert out.rstrip().endswith('LIMIT 3')


def test_apply_row_scope_uses_where_when_missing():
    out = security.apply_row_scope('SELECT SUM(pay_amount) FROM contract_pay_stage_tb LIMIT 50',
                                   'finance', '工程部')
    assert out == 'SELECT SUM(pay_amount) FROM contract_pay_stage_tb LIMIT 50'   # 该表无 dept 字段

    out2 = security.apply_row_scope('SELECT SUM(paid_amount) FROM payment_tb', 'finance', '工程部')
    assert out2 == "SELECT SUM(paid_amount) FROM payment_tb WHERE (payment_tb.dept = '工程部')"


def test_apply_row_scope_all_scope_and_no_dept_unchanged():
    sql = 'SELECT SUM(paid_amount) FROM payment_tb'
    assert security.apply_row_scope(sql, 'admin', '工程部') == sql        # admin 全部门
    assert security.apply_row_scope(sql, 'auditor', '工程部') == sql      # 审计全部门只读
    assert security.apply_row_scope(sql, 'finance', None) == sql          # 未传部门不收窄
    # 即使原 SQL 自带 dept 条件（哪怕是其他部门），也必须强制追加当前部门条件收窄
    own = "SELECT SUM(paid_amount) FROM payment_tb WHERE dept='采购部'"
    out = security.apply_row_scope(own, 'finance', '工程部')
    assert "dept = '采购部'" in out                     # 原过滤保留
    assert "(payment_tb.dept = '工程部')" in out         # 仍强制追加工程部条件
    assert " AND (payment_tb.dept = '工程部')" in out


def test_apply_row_scope_escapes_quote():
    out = security.apply_row_scope('SELECT COUNT(*) FROM payment_tb', 'finance', "工程'部")
    assert "工程''部" in out and "'工程'部'" not in out


def test_server_rbac_disabled_keeps_sql(monkeypatch):
    # 默认 RBAC 关闭：即使传 role/dept，SQL 也不改（向后兼容）
    monkeypatch.setattr(server, 'RBAC_ENABLED', False)
    monkeypatch.setattr(server.app_graph, 'invoke',
                        lambda state, config: {'intent': 'sql', 'sql': 'SELECT SUM(paid_amount) FROM payment_tb',
                                               'answer': '2930000', 'source': 'SQL查询 1 行'})
    with TestClient(server.app) as client:
        job_id = client.post('/api/chat', json={'question': '付款合计多少？', 'session_id': 't-rbac-off',
                                                'role': 'finance', 'dept': '工程部'}).json()['job_id']
        j = _wait_job(client, job_id)
    assert j['status'] == 'done'
    assert 'dept' not in j['result']['sql']


def test_server_rbac_enabled_scopes_sql(monkeypatch):
    # 开启 RBAC：finance 角色 + 部门 → SQL 追加部门条件，并用收窄后的 SQL 重跑结果
    monkeypatch.setattr(server, 'RBAC_ENABLED', True)
    monkeypatch.setattr(server.app_graph, 'invoke',
                        lambda state, config: {'intent': 'sql', 'sql': 'SELECT SUM(paid_amount) FROM payment_tb',
                                               'answer': '不限部门合计', 'source': 'SQL查询 1 行'})
    captured = {}

    def fake_run_sql(state):
        captured['sql'] = state['sql']
        return {'answer': '1500000', 'source': 'SQL查询 1 行', 'sql': state['sql']}

    monkeypatch.setattr(server, 'graph_run_sql', fake_run_sql)
    with TestClient(server.app) as client:
        job_id = client.post('/api/chat', json={'question': '我们部门付款合计多少？', 'session_id': 't-rbac-on',
                                                'role': 'finance', 'dept': '工程部'}).json()['job_id']
        j = _wait_job(client, job_id)
    assert j['status'] == 'done'
    assert captured['sql'] == "SELECT SUM(paid_amount) FROM payment_tb WHERE (payment_tb.dept = '工程部')"
    assert j['result']['sql'] == captured['sql']
    assert j['result']['answer'] == '1500000'


def test_server_rbac_forbidden_table_marks_job_error(monkeypatch):
    # 开启 RBAC：auditor 查财务月报 → 越权拒绝，任务标记失败且不返回数据
    monkeypatch.setattr(server, 'RBAC_ENABLED', True)
    monkeypatch.setattr(server.app_graph, 'invoke',
                        lambda state, config: {'intent': 'sql',
                                               'sql': "SELECT ytd_amount FROM fin_report_tb WHERE report_month='202608'",
                                               'answer': '289978', 'source': 'SQL查询 1 行'})
    with TestClient(server.app) as client:
        job_id = client.post('/api/chat', json={'question': '8月资产总额是多少？', 'session_id': 't-rbac-deny',
                                                'role': 'auditor'}).json()['job_id']
        j = _wait_job(client, job_id)
    assert j['status'] == 'error'
    assert '无权访问' in j['error']


# ---------------- A2 审计整改：RBAC fail-closed（空 role / 空 dept / 合同 Agent 越权 / 执行前收窄） ----------------

def test_server_rbac_enabled_rejects_empty_role_and_empty_dept(monkeypatch):
    # RBAC 开启：空角色、未知角色、finance 不带部门一律 403（不再 fail-open 跳过隔离）
    monkeypatch.setattr(server, 'RBAC_ENABLED', True)
    with TestClient(server.app) as client:
        assert client.post('/api/chat', json={'question': '你好', 'session_id': 'a2-norole'}).status_code == 403
        assert client.post('/api/chat', json={'question': '你好', 'session_id': 'a2-guest',
                                              'role': 'guest'}).status_code == 403
        assert client.post('/api/chat', json={'question': '你好', 'session_id': 'a2-nodept',
                                              'role': 'finance'}).status_code == 403
        # 合同审查 Agent 入口同一套校验
        assert client.post('/api/agent/review',
                           json={'question': '审查 HT-2026-001', 'session_id': 'a2-agent-norole'}).status_code == 403
        assert client.post('/api/agent/review',
                           json={'question': '审查 HT-2026-001', 'session_id': 'a2-agent-nodept',
                                 'role': 'finance'}).status_code == 403


def test_agent_review_respects_dept_scope(monkeypatch):
    import contract_agent
    rows = [
        {'contract_no': 'HT-2026-001', 'project_name': '工程部项目', 'contract_name': '工程合同',
         'dept': '工程部'},
        {'contract_no': 'HT-2026-002', 'project_name': '采购部项目', 'contract_name': '采购合同',
         'dept': '采购部'},
    ]
    monkeypatch.setattr(contract_agent, '_q', lambda sql, args=(): rows)
    # finance + 工程部：跨部门合同编号查不到，只能定位本部门合同
    assert contract_agent.resolve_targets('审查 HT-2026-002', role='finance', dept='工程部') == []
    got = contract_agent.resolve_targets('审查 HT-2026-001', role='finance', dept='工程部')
    assert [r['contract_no'] for r in got] == ['HT-2026-001']
    # admin 不受部门限制
    assert len(contract_agent.resolve_targets('审查 HT-2026-002', role='admin', dept='工程部')) == 1


def test_agent_review_no_target_does_not_leak_other_dept_projects(monkeypatch):
    import contract_agent
    rows = [
        {'contract_no': 'HT-2026-001', 'project_name': '工程部项目', 'contract_name': '工程合同',
         'dept': '工程部'},
        {'contract_no': 'HT-2026-002', 'project_name': '采购部项目', 'contract_name': '采购合同',
         'dept': '采购部'},
    ]
    monkeypatch.setattr(contract_agent, '_q', lambda sql, args=(): rows)
    out = contract_agent.run_review('审查不存在的合同', role='finance', dept='工程部')
    assert '工程部项目' in out['answer']
    assert '采购部项目' not in out['answer']    # 不枚举全公司项目名


def test_apply_row_scope_is_idempotent():
    sql = 'SELECT SUM(paid_amount) FROM payment_tb'
    once = security.apply_row_scope(sql, 'finance', '工程部')
    twice = security.apply_row_scope(once, 'finance', '工程部')
    assert twice == once          # 已注入过同部门条件不再重复追加


def test_graph_run_sql_scopes_before_execution(monkeypatch):
    import graph
    import settings as st

    executed = []

    class _Cur:
        description = [('total',)]

        def execute(self, sql, *a, **kw):
            executed.append(sql)

        def fetchall(self):
            return [(1500000,)]

    from contextlib import contextmanager

    @contextmanager
    def fake_cursor():
        yield None, _Cur()

    monkeypatch.setattr(graph, '_db_cursor', fake_cursor)
    monkeypatch.setattr(st, 'RBAC_ENABLED', True)
    graph._SQL_CACHE.clear()
    out = graph.run_sql({'sql': 'SELECT SUM(paid_amount) FROM payment_tb',
                         'question': '付款合计', 'role': 'finance', 'dept': '工程部'})
    assert executed and all("payment_tb.dept = '工程部'" in s for s in executed if 'SELECT' in s)
    assert out['source'].startswith('SQL查询')
    # auditor 查 fin_report_tb：执行前就被拒绝，不落任何查询
    executed.clear()
    out2 = graph.run_sql({'sql': "SELECT ytd_amount FROM fin_report_tb WHERE report_month='202608'",
                          'question': '8月资产总额', 'role': 'auditor'})
    assert out2['source'] == 'SQL-FAIL' and '无权访问' in out2['answer']
    assert not [s for s in executed if 'fin_report_tb' in s]
