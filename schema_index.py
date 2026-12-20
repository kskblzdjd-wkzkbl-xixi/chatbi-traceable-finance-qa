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

# 子表：命中时权重更高，因为"变更/验收/付款阶段/收款阶段"这些词本身就指向子表
_SUBTABLES = {
    'contract_change_tb', 'contract_party_tb', 'contract_acceptance_tb',
    'contract_pay_stage_tb', 'contract_receive_stage_tb',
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
        'strong': ['收款合同', '收款台账', '印花税', '税率', '税额', '天晟'],
        'weak': ['合同', '季度', '合同类型'],
    },
    'payment_tb': {
        'title': '付款合同台账（物业板块）',
        'columns': ['company', 'project_name', 'contract_no', 'contract_name', 'party_a', 'party_b',
                    'cat1', 'cat2', 'sign_date', 'dept', 'contract_amount', 'net_amount',
                    'tax_amount', 'paid_amount', 'unpaid_amount'],
        'strong': ['付款合同', '付款台账', '物业板块', '付了多少钱', '目前付了', '累计付了',
                   '未付金额', '应付未付'],
        'weak': ['付款', '项目'],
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
    },
    'contract_change_tb': {
        'title': '合同变更阶段子表',
        'columns': ['contract_no', 'change_no', 'change_date', 'changed', 'reason',
                    'change_amount', 'new_amount'],
        'strong': ['变更后', '变更金额', '变更次数', '变更记录', '变更原因'],
        'weak': ['变更'],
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


def _score(q_low: str, name: str, doc: dict) -> float:
    s = 0.0
    if name in q_low:
        s += 8                       # 问题里直接点了表名
    w = 4 if name in _SUBTABLES else 3
    s += sum(w for kw in doc.get('strong', []) if kw in q_low)
    s += sum(1 for kw in doc.get('weak', []) if kw in q_low)
    return s


def select_tables(question: str, top_k: int = 3) -> list[str]:
    """返回候选表（按相关度降序）。无强信号时退回默认表，至少返回 1 张。"""
    q = (question or '').strip().lower()
    if not q:
        return _DEFAULT_TABLES[:top_k]
    scored = sorted(((_score(q, n, d), n) for n, d in TABLE_DOCS.items()),
                    key=lambda x: (-x[0], x[1]))
    strong_hits = [n for s, n in scored if s >= 3][:top_k]
    if strong_hits:
        return strong_hits
    weak_hits = [n for s, n in scored if s > 0][:2]
    return weak_hits or _DEFAULT_TABLES[:top_k]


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
