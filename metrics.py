# -*- coding: utf-8 -*-
"""metrics.py — 指标口径字典（可追溯四件套的数据源）

设计动机（来自 CFO 访谈）：
  - 帆软 CFO 濮丹丹：财务端负责定义数据应用口径，IT 端负责底层数据治理
  - 复旦张新教授：AI 在复杂会计逻辑、长链路计算、严格法条引用上会翻车
  - 前程无忧 CFO 张丹：数据治理不到位，AI 幻觉会被急剧放大

所以本系统不让模型直接编数字，而是：
  模型生成 SQL → 五层护栏校验 → 数据库执行 → 带回「口径 / 来源表 / 数据截止 / SQL」

本文件就是「口径」的定义处：财务端在这里写口径，系统自动带出。
DATA_AS_OF 为演示数据截止日期，可用环境变量 CHATBI_DATA_AS_OF 覆盖。
"""
import json
import os
import re

DATA_AS_OF = os.getenv('CHATBI_DATA_AS_OF', '2026-08-31')


def _load_data_batch() -> str:
    """演示切片数据批次：取 sql_slice 导入 manifest 的 batch_id；没有则为空。"""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        'knowledge_assets', 'sql_slice', 'demo_slice_v1.json')
    try:
        with open(path, encoding='utf-8') as f:
            return str(json.load(f).get('batch_id') or '')
    except Exception:
        return ''


# 数据批次可由环境变量覆盖，否则读 manifest；回答的「可追溯信息」会展示它
DATA_BATCH = os.getenv('CHATBI_DATA_BATCH') or _load_data_batch()

# 每个指标：name / keywords（问句关键词）/ definition（口径）/ formula（公式）/ source（来源表）
METRICS = [
    {
        'name': '合同金额',
        'keywords': ['合同金额', '合同总额', '合同额'],
        'definition': '合同签订金额（含税）。全量合同取 contract_tb.contract_amount；合同台账主表取 contract_main_tb.contract_amount（两表覆盖范围不同，以实际查询表为准）',
        'formula': 'SUM(contract_main_tb.contract_amount)',
        'source': 'contract_main_tb',
        'owner': '财务部',
        'updated': '2026-12-19',
    },
    {
        'name': '已付金额',
        'keywords': ['已付金额', '已付款金额', '已付', '付款金额', '付了多少', '付了多少钱', '累计付', '累计付款'],
        'definition': '累计已付款金额。合同台账取 contract_main_tb.paid_amount；付款台账取 payment_tb.paid_amount（两表覆盖项目不同，以实际查询表为准）',
        'formula': 'SUM(contract_main_tb.paid_amount) 或 SUM(payment_tb.paid_amount)',
        'source': 'contract_main_tb',
        'owner': '财务部',
        'updated': '2026-12-19',
    },
    {
        'name': '未付金额',
        'keywords': ['未付金额', '应付未付', '未付款', '未付'],
        'definition': '应付未付金额（合同/结算金额 - 已付），合同台账取 contract_main_tb.payable_unpaid；付款台账取 payment_tb.unpaid_amount',
        'formula': 'SUM(contract_main_tb.payable_unpaid)',
        'source': 'contract_main_tb',
        'owner': '财务部',
        'updated': '2026-12-19',
    },
    {
        'name': '已收金额',
        'keywords': ['已收金额', '已收款', '已收', '收了多少', '累计收'],
        'definition': '累计已收款金额，取自合同台账主表 contract_main_tb.received_amount',
        'formula': 'SUM(contract_main_tb.received_amount)',
        'source': 'contract_main_tb',
        'owner': '财务部',
        'updated': '2026-12-19',
    },
    {
        'name': '未收金额',
        'keywords': ['未收金额', '应收未收', '未收款', '未收'],
        'definition': '应收未收金额，取自合同台账主表 contract_main_tb.receivable_unpaid',
        'formula': 'SUM(contract_main_tb.receivable_unpaid)',
        'source': 'contract_main_tb',
        'owner': '财务部',
        'updated': '2026-12-19',
    },
    {
        'name': '结算金额',
        'keywords': ['结算金额', '结算额'],
        'definition': '合同最终结算金额，取自合同台账主表 contract_main_tb.settlement_amount',
        'formula': 'SUM(contract_main_tb.settlement_amount)',
        'source': 'contract_main_tb',
        'owner': '财务部',
        'updated': '2026-12-19',
    },
    {
        'name': '变更后合同金额',
        'keywords': ['变更后合同金额', '变更后金额', '变更后'],
        'definition': '每次合同变更后的累计金额（contract_change_tb.new_amount 是累计值，不是增量）；合计时必须每份合同取最新一条变更记录再求和，不能直接 SUM 全部变更',
        'formula': '每合同按 change_date 取最新一条 new_amount 后 SUM',
        'source': 'contract_change_tb',
        'owner': '财务部',
        'updated': '2026-12-19',
    },
    {
        'name': '合同变更金额',
        'keywords': ['变更金额', '变更额'],
        'definition': '单次合同变更的增减金额，取自 contract_change_tb.change_amount',
        'formula': 'SUM(contract_change_tb.change_amount)',
        'source': 'contract_change_tb',
        'owner': '财务部',
        'updated': '2026-12-19',
    },
    {
        'name': '变更次数',
        'keywords': ['变更次数', '变更了几次', '变更几次'],
        'definition': '合同变更次数，取自合同台账主表 contract_main_tb.change_count',
        'formula': 'SUM(contract_main_tb.change_count)',
        'source': 'contract_main_tb',
        'owner': '财务部',
        'updated': '2026-12-19',
    },
    {
        'name': '印花税率',
        'keywords': ['印花税率', '税率'],
        'definition': '合同适用的印花税率（小数表示，如 0.0010 = 0.1%），取自 contract_tb.tax_rate',
        'formula': 'contract_tb.tax_rate',
        'source': 'contract_tb',
        'owner': '税务',
        'updated': '2026-12-19',
    },
    {
        'name': '税额',
        'keywords': ['税额', '税金'],
        'definition': '合同税额（含税金额 × 税率），取自 contract_tb.tax_amount',
        'formula': 'SUM(contract_tb.tax_amount)',
        'source': 'contract_tb',
        'owner': '税务',
        'updated': '2026-12-19',
    },
    {
        'name': '不含税金额',
        'keywords': ['不含税金额', '不含税', '净额'],
        'definition': '不含税金额，取自 contract_tb.net_amount',
        'formula': 'SUM(contract_tb.net_amount)',
        'source': 'contract_tb',
        'owner': '财务部',
        'updated': '2026-12-19',
    },
    {
        'name': '营业总收入',
        'keywords': ['营业总收入', '营业收入', '收入'],
        'definition': '利润表指标；本年累计取 fin_report_tb.ytd_amount，当月取 fin_report_tb.month_amount',
        'formula': 'fin_report_tb.ytd_amount / month_amount',
        'source': 'fin_report_tb',
        'owner': '财务部',
        'updated': '2026-12-19',
    },
    {
        'name': '资产总额',
        'keywords': ['资产总额', '总资产', '资产合计'],
        'definition': '资产负债表指标，取自 fin_report_tb.ytd_amount',
        'formula': 'fin_report_tb.ytd_amount',
        'source': 'fin_report_tb',
        'owner': '财务部',
        'updated': '2026-12-19',
    },
    {
        'name': '应交所得税',
        'keywords': ['应交所得税', '所得税'],
        'definition': '资产负债表/利润表应交所得税指标，取自 fin_report_tb.ytd_amount',
        'formula': 'fin_report_tb.ytd_amount',
        'source': 'fin_report_tb',
        'owner': '税务',
        'updated': '2026-12-19',
    },
    {
        'name': '现金及现金等价物',
        'keywords': ['现金及现金等价物', '现金'],
        'definition': '资产负债表现金类指标，取自 fin_report_tb.month_amount',
        'formula': 'fin_report_tb.month_amount',
        'source': 'fin_report_tb',
        'owner': '财务部',
        'updated': '2026-12-19',
    },
    {
        'name': '付款阶段付款金额',
        'keywords': ['付款阶段', '付款记录', '每笔付款'],
        'definition': '合同付款阶段明细金额，取自 contract_pay_stage_tb.pay_amount',
        'formula': 'SUM(contract_pay_stage_tb.pay_amount)',
        'source': 'contract_pay_stage_tb',
        'owner': '财务部',
        'updated': '2026-12-19',
    },
    {
        'name': '收款阶段收款金额',
        'keywords': ['收款阶段', '收款记录', '每笔收款'],
        'definition': '合同收款阶段明细金额，取自 contract_receive_stage_tb.receive_amount',
        'formula': 'SUM(contract_receive_stage_tb.receive_amount)',
        'source': 'contract_receive_stage_tb',
        'owner': '财务部',
        'updated': '2026-12-19',
    },
    {
        'name': '验收记录',
        'keywords': ['验收'],
        'definition': '合同验收记录，取自 contract_acceptance_tb（contract_no / acceptance_date / acceptor）',
        'formula': 'COUNT(contract_acceptance_tb.id)',
        'source': 'contract_acceptance_tb',
        'owner': '项目/财务部',
        'updated': '2026-12-19',
    },
    {
        'name': '经营性支出审批阈值',
        'keywords': ['审批阈值', '审批金额', '多少需要审批', '审批链', '超过多少', '谁审批', '需要谁审批', '审批'],
        'definition': '经营性支出 ≤50 万元：分管领导 → 总经理；>50 万元：加签董事长。部分单位按更低额度分档（单位A 40 万元）',
        'formula': 'approval_rules.OPERATING_LIMIT = 500000',
        'source': 'approval_rules（规则引擎）',
        'owner': '财务部',
        'updated': '2026-12-19',
    },
]

# 按关键词长度倒序，保证「变更后合同金额」优先于「合同金额」命中
_METRICS_BY_LEN = sorted(
    METRICS,
    key=lambda m: max(len(k) for k in m['keywords']),
    reverse=True,
)


def match_metric(question: str):
    """按最长关键词匹配指标；没命中返回 None"""
    q = (question or '').strip()
    if not q:
        return None
    for m in _METRICS_BY_LEN:
        if any(k in q for k in m['keywords']):
            return m
    return None


def trace_for(question: str, sql: str = '') -> dict:
    """生成「可信四件套」的元信息：口径 / 来源表 / 数据截止（SQL 由调用方另行给出）

    来源表优先取实际执行的 SQL 中出现的表名；没有 SQL 时用指标字典里的来源表。
    """
    m = match_metric(question)
    tables = re.findall(r'\b([a-z_][a-z0-9_]*_tb)\b', (sql or '').lower())
    source_table = tables[0] if tables else (m['source'] if m else '')
    return {
        'metric': m['name'] if m else '',
        'definition': m['definition'] if m else '',
        'formula': m['formula'] if m else '',
        'source_table': source_table,
        'owner': m['owner'] if m else '',
        'updated': m['updated'] if m else '',
        'data_as_of': DATA_AS_OF,
        'data_batch': DATA_BATCH,
    }
