# -*- coding: utf-8 -*-
"""schema 检索层（schema linking）：生成 SQL 前把候选表缩到 top-k

为什么需要这层（2026-12-20 用户指出的根因）
------------------------------------------------
过去每有一道题选错表，就往 prompt 里加一条"某类问题必须用某表"的规则。
规则从 1 条堆到第 13 条，甚至出现两条都编号 13。这是打补丁。

真正的根因是：9 张表全部塞进上下文，模型在同构表之间自由选择时随机漂移。
最典型的是 payment_tb（付款合同台账）与 contract_main_tb（合同台账主表）：
两者都覆盖"临港智慧停车项目"，但 contract_amount 口径不同（185 万 vs 193 万），
同一句"合同金额合计"两次运行可能给出两个数。

治根做法
--------
1) 生成 SQL 前：用确定性关键词检索，把候选表缩到 3 张以内（无强信号时退回 top-2）；
2) 生成 SQL 后：校验 SQL 用到的表是否在候选表里，不在则带提示重试；
3) prompt 里那几条"某类问题必须用某表"的补丁规则随之删除。

关键词分两级：
  strong（专有短语，命中即说明该表是主角，权重 3；子表 4）
  weak（泛词，只能同分时有帮助，不单独入选）
"""
from __future__ import annotations

import re

# 子表：命中时权重更高，因为"变更/验收/付款阶段/收款阶段"这些词本身就指向子表
_SUBTABLES = {
    'contract_change_tb', 'contract_party_tb', 'contract_acceptance_tb',
    'contract_pay_stage_tb', 'contract_receive_stage_tb',
}

# 业务事件词形（不是某道题的短语）：用于 schema 选表和意图路由的证据。
# 例：收到款项 / 收款 / 回款 / 到账都指向收款阶段子表。
_EVENT_PATTERNS = {
    'contract_receive_stage_tb': re.compile(r'(收.{0,2}款|回款|到账)'),
    'contract_pay_stage_tb': re.compile(r'(付.{0,2}款|支付)'),
    'contract_acceptance_tb': re.compile(r'验收'),
    'contract_change_tb': re.compile(r'变更'),
    'contract_party_tb': re.compile(r'(相对方|乙方|甲方|对方单位)'),
}
_EVENT_WEIGHT = {
    'contract_receive_stage_tb': 4,
    'contract_pay_stage_tb': 2,
    'contract_acceptance_tb': 4,
    'contract_change_tb': 2,
    'contract_party_tb': 3,
}

TABLE_DOCS = {
    'fin_report_tb': {
        'title': '财务报表指标',
        'columns': ['item', 'row_no', 'month_amount', 'ytd_amount', 'prev_ytd_amount', 'report_month'],
        'strong': ['资产总额', '负债总额', '营业收入', '所得税', '税费', '本年累计',
                   '上年同期', '财务报表', '报表指标', '利润总额'],
        'weak': ['报表', '指标', '月份'],
    },
    'contract_tb': {
        'title': '收款合同台账',
        'columns': ['contract_no', 'contract_name', 'contract_amount', 'net_amount',
                    'contract_type', 'tax_rate', 'tax_amount', 'remark', 'source_month'],
        'strong': ['收款合同', '收款台账', '印花税', '税率', '税额'],
        'weak': ['合同', '季度', '合同类型', '天晟'],   # '天晟' 只是公司名（该表全表都是天晟），不能当选表强信号
    },
    'payment_tb': {
        'title': '付款合同台账（物业板块）',
        'columns': ['company', 'project_name', 'contract_no', 'contract_name', 'party_a', 'party_b',
                    'cat1', 'cat2', 'sign_date', 'dept', 'contract_amount', 'net_amount',
                    'tax_amount', 'paid_amount', 'unpaid_amount'],
        'strong': ['付款合同', '付款台账', '物业板块', '付了多少钱', '目前付了', '累计付了',
                   '未付金额', '应付未付'],
        'weak': ['付款', '项目'],
        'notes': [
            'cat1 取值: 施工类/服务类/软件类/采购类；cat2 取值: 工程施工/系统开发/网络服务/设备采购/软件采购/运维服务',
        ],
    },
    'contract_main_tb': {
        'title': '合同台账主表',
        'columns': ['contract_no', 'contract_name', 'project_name', 'company', 'contract_type',
                    'contract_amount', 'sign_date', 'settlement_amount', 'paid_amount',
                    'payable_unpaid', 'received_amount', 'receivable_unpaid', 'handler', 'dept',
                    'change_count'],
        'strong': ['合同台账', '合同金额', '合同额', '签订金额', '经办部门', '已付金额',
                   '合同编号', '变更次数', '结算金额', '应收未收'],
        'weak': ['合同', '项目', '金额'],
        'notes': ['contract_type 取值: 施工/服务/租赁/购销'],
    },
    'contract_change_tb': {
        'title': '合同变更阶段子表',
        'columns': ['contract_no', 'change_no', 'change_date', 'changed', 'reason',
                    'change_amount', 'new_amount'],
        'strong': ['变更后', '变更金额', '变更次数', '变更记录', '变更原因'],
        'weak': ['变更'],
        'notes': [
            'changed 取值: 是/否（是否变更）；reason 是变更原因（取值示例: 工程量增加/设计变更/服务范围增加/增加附属设施/设计内容调整/租赁面积调整/租期调整）；问“变更原因/为什么变更”用 reason，不要把原因写进 changed',
            'change_amount 是变更金额（本次增减额）；new_amount 是变更后合同金额，两者不要混用',
        ],
    },
    'contract_party_tb': {
        'title': '合同相对方子表',
        'columns': ['contract_no', 'party_name', 'party_role'],
        'strong': ['相对方', '乙方', '甲方是谁', '对方单位'],
        'weak': [],
    },
    'contract_acceptance_tb': {
        'title': '合同验收阶段子表',
        'columns': ['contract_no', 'acceptance_unit', 'acceptor', 'acceptance_date'],
        'strong': ['验收单位', '验收人', '验收日期', '验收阶段'],
        'weak': ['验收'],
    },
    'contract_pay_stage_tb': {
        'title': '合同付款阶段子表',
        'columns': ['contract_no', 'pay_date', 'pay_amount', 'pay_doc_no'],
        'strong': ['付款阶段', '付款几笔', '付款记录'],
        'weak': ['付款'],
    },
    'contract_receive_stage_tb': {
        'title': '合同收款阶段子表',
        'columns': ['contract_no', 'receive_date', 'receive_amount', 'receive_doc_no'],
        'strong': ['收款阶段', '收款几笔', '收款记录'],
        'weak': ['收款'],
    },
}

_DEFAULT_TABLES = ['contract_main_tb', 'fin_report_tb']


def _mentioned_values(q_low: str) -> set[str]:
    """问题里出现的、字典中登记过的业务值（项目名 / 部门名）"""
    known = set()
    for cov in COVERAGE.values():
        for values in cov.values():
            known |= set(values)
    return {v for v in known if v in q_low}


def _coverage_boost(q_low: str, table: str) -> float:
    """数据字典加权：解决"同名列不同口径"的选表冲突

    例：'应付未付' 同时是 payment_tb 与 contract_main_tb 的强信号，
    但'智慧园区综合管理平台'只有 contract_main_tb 覆盖 —— 字典知道这件事，
    所以覆盖该值的表 +5，声明了同类字段却不覆盖的表 -4。
    这是用元数据消歧，不是再加一条选表规则。
    """
    mentioned = _mentioned_values(q_low)
    if not mentioned:
        return 0.0
    own = set()
    for values in COVERAGE.get(table, {}).values():
        own |= set(values)
    if mentioned & own:
        return 5.0
    if table in COVERAGE:          # 该表声明了覆盖范围，但不含问题里的值
        return -4.0
    return 0.0


def _score(q_low: str, name: str, doc: dict) -> float:
    s = 0.0
    if name in q_low:
        s += 8                       # 问题里直接点了表名
    w = 4 if name in _SUBTABLES else 3
    strong_hit = any(kw in q_low for kw in doc.get('strong', []))
    s += sum(w for kw in doc.get('strong', []) if kw in q_low)
    s += sum(1 for kw in doc.get('weak', []) if kw in q_low)
    ev = _EVENT_PATTERNS.get(name)
    if not strong_hit and ev and ev.search(q_low):
        s += _EVENT_WEIGHT.get(name, 2)
    s += _coverage_boost(q_low, name)
    return s


def _with_parent(tables: list[str]) -> list[str]:
    """子表命中时带出主表 contract_main_tb：JOIN 需要主表字段（项目/合同金额等）。
    这是数据模型的父子关系，不是某道题的规则。"""
    out = []
    for t in tables:
        if t in _SUBTABLES and 'contract_main_tb' not in out:
            out.append('contract_main_tb')
        if t not in out:
            out.append(t)
    return out[:3]


def select_tables(question: str, top_k: int = 3) -> list[str]:
    """返回候选表（按相关度降序）。无强信号时退回默认表，至少返回 1 张。"""
    q = (question or '').strip().lower()
    if not q:
        return _DEFAULT_TABLES[:top_k]
    scored = sorted(((_score(q, n, d), n) for n, d in TABLE_DOCS.items()),
                    key=lambda x: (-x[0], x[1]))
    strong_hits = [n for s, n in scored if s >= 3][:top_k]
    if strong_hits:
        # 分差 ≥2 时只留最相关的一张：候选越少，模型选表越确定
        # （等分/接近时才保留多张，因为那通常是真需要多表 JOIN 的场景）
        if len(strong_hits) > 1 and (scored[0][0] - scored[1][0]) >= 2:
            return _with_parent([strong_hits[0]])
        return _with_parent(strong_hits)
    weak_hits = [n for s, n in scored if s > 0][:2]
    return _with_parent(weak_hits) if weak_hits else _DEFAULT_TABLES[:top_k]


def routing_evidence(question: str) -> dict:
    """结构化路由证据：强表命中 / 字段中文名命中 / 业务事件命中。

    只依赖数据字典与事件词形，不依赖某道题的完整措辞。
    """
    q_low = (question or '').strip().lower()
    if not q_low:
        return {'strong_tables': [], 'field_hits': [], 'event_tables': []}
    scored = sorted(((_score(q_low, n, d), n) for n, d in TABLE_DOCS.items()),
                    key=lambda x: (-x[0], x[1]))
    strong_tables = [n for s, n in scored if s >= 3]
    field_hits = [cn for cn in set(FIELD_CN.values()) if cn and cn in q_low]
    event_tables = [n for n, pat in _EVENT_PATTERNS.items() if pat.search(q_low)]
    return {'strong_tables': strong_tables, 'field_hits': field_hits,
            'event_tables': event_tables}


def tables_block(tables: list[str]) -> str:
    """把候选表的 schema 渲染成 prompt 片段（只渲染被选中的表）"""
    parts = []
    for t in tables:
        d = TABLE_DOCS[t]
        head = f"{t}({d['title']}): 列[{', '.join(d['columns'])}]"
        notes = d.get('notes') or []
        parts.append(head + ''.join('\n  - ' + n for n in notes))
    return '\n'.join(parts)


def used_tables(sql: str) -> set[str]:
    """从 SQL 里提取实际用到的表（按 _tb 后缀匹配）"""
    import re
    return set(re.findall(r'\b([a-z_][a-z0-9_]*_tb)\b', (sql or '').lower()))


# ---- 覆盖范围：哪张表覆盖哪些业务值（数据字典核心，替代 prompt 里的散文和代码里的硬编码）----
COVERAGE = {
    'payment_tb': {
        'project_name': ['滨海智慧园区视频监控项目', '临港智慧停车项目',
                         '滨海应急指挥平台', '社区宽带接入项目'],
        'dept': ['工程管理部', '技术研发部', '采购部', '运营部'],
    },
    'contract_main_tb': {
        'project_name': ['滨海应急指挥平台', '临港智慧停车项目', '国资大厦弱电改造项目',
                         '智慧园区综合管理平台', '天晟大楼租赁'],
        'dept': ['工程部', '采购部', '设计部', '信息部', '资产部'],
    },
}

# ---- 字段中文名：供属性查询路由 + 可追溯卡片展示，新字段只需在这里加一行 ----
FIELD_CN = {
    'contract_no': '合同编号', 'contract_name': '合同名称', 'contract_amount': '合同金额',
    'project_name': '项目名称', 'company': '公司', 'contract_type': '合同类型',
    'sign_date': '签约日期', 'settlement_amount': '结算金额', 'paid_amount': '已付金额',
    'payable_unpaid': '应付未付', 'received_amount': '已收金额', 'receivable_unpaid': '应收未收',
    'handler': '经办人', 'dept': '经办部门', 'change_count': '变更次数',
    'unpaid_amount': '未付款金额', 'party_a': '甲方', 'party_b': '相对方乙方',
    'tax_rate': '税率', 'tax_amount': '税额', 'net_amount': '不含税金额',
    'acceptance_unit': '验收单位', 'acceptor': '验收人', 'acceptance_date': '验收日期',
    'pay_amount': '付款金额', 'pay_date': '付款日期',
    'receive_amount': '收款金额', 'receive_date': '收款日期',
    'change_amount': '变更金额', 'new_amount': '变更后金额', 'change_date': '变更日期',
    'changed': '是否变更', 'reason': '变更原因',
    'party_name': '相对方名称', 'party_role': '相对方角色',
    'ytd_amount': '本年累计', 'month_amount': '本月数', 'item': '指标名称',
}


def field_cn_names() -> list[str]:
    """所有字段中文名，按长度降序（正则里最长优先匹配，避免"金额"抢在"合同金额"前面）"""
    return sorted(set(FIELD_CN.values()), key=len, reverse=True)


def tables_with_column(column: str) -> list[str]:
    """哪些表含指定列——用于同构表换表（替代硬编码的两表互换映射）"""
    return [t for t, d in TABLE_DOCS.items() if column in d['columns']]


def columns_only_in(table: str, other: str) -> set[str]:
    """某表独有列——换表前检查：SQL 引用了独有列就不能换，否则语义会变"""
    return set(TABLE_DOCS[table]['columns']) - set(TABLE_DOCS[other]['columns'])


def tables_covering(column: str, value: str) -> list[str]:
    """哪些表覆盖某个业务值（如'临港智慧停车项目'落在哪几张表）"""
    return [t for t, cov in COVERAGE.items() if value in cov.get(column, [])]


if __name__ == '__main__':
    cases = [
        '临港智慧停车项目合同金额合计是多少？',
        '临港智慧停车项目目前付了多少钱？',
        'HT-2026-001 合同在付款阶段一共付了多少钱？',
        '临港智慧停车项目变更后合同金额最高是多少？',
        '2026年8月资产总额是多少？',
        'HT-2026-004 合同的相对方乙方是谁？',
        '2026年二季度一共签了多少份收款合同？',
    ]
    for c in cases:
        print(c, '→', select_tables(c))
