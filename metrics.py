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


# ---- 公开数据 ADS（USAspending / SEC EDGAR）：来源/scope/batch/dataset_version 元数据 ----
_PUBLIC_ADS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               'knowledge_assets', 'public_ads')


def _read_json(path: str) -> dict:
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _load_public_ads_meta() -> dict:
    """读取 ads_manifest.json（权威 scope/batch/dataset_version）与 ads_dictionary.json（口径/来源/单位）。"""
    manifest = _read_json(os.path.join(_PUBLIC_ADS_DIR, 'ads_manifest.json'))
    dictionary = _read_json(os.path.join(_PUBLIC_ADS_DIR, 'ads_dictionary.json'))
    dict_tables = dictionary.get('tables') or {}
    tables = {}
    for item in manifest.get('tables', []) or []:
        name = item.get('table')
        if not name:
            continue
        d = dict_tables.get(name) or {}
        tables[name] = {
            'table': name,
            'cn_name': item.get('cn_name') or d.get('cn_name') or '',
            'scope': item.get('scope') or d.get('scope') or '',
            'batch_id': item.get('batch_id') or manifest.get('batch_id') or d.get('batch_id') or '',
            'dataset_version': item.get('dataset_version') or manifest.get('dataset_version') or d.get('dataset_version') or '',
            'rule_version': item.get('rule_version') or manifest.get('rule_version') or d.get('rule_version') or '',
            'dataset_source': d.get('source') or item.get('source') or '',
            'source_dataset': d.get('source_dataset') or '',
            'amount_unit': d.get('amount_unit') or '',
            'boundary': d.get('boundary') or '',
            'truncated': bool(item.get('truncated', d.get('truncated', False))),
            'row_count': item.get('row_count', d.get('row_count')),
            'dws_row_count': item.get('dws_row_count', d.get('dws_row_count')),
            'selection': item.get('selection') or d.get('selection') or '',
            'generated_at': item.get('generated_at') or manifest.get('generated_at') or '',
        }
    return {
        'batch_id': manifest.get('batch_id') or dictionary.get('batch_id') or '',
        'dataset_version': manifest.get('dataset_version') or dictionary.get('dataset_version') or '',
        'rule_version': manifest.get('rule_version') or dictionary.get('rule_version') or '',
        'generated_at': manifest.get('generated_at') or dictionary.get('generated_at') or '',
        'tables': tables,
    }


PUBLIC_ADS_META = _load_public_ads_meta()
PUBLIC_ADS_TABLES = set(PUBLIC_ADS_META.get('tables', {}))


def public_table_meta(table: str) -> dict:
    """某张 pub_*_tb 的公开元数据（不存在返回空 dict）。"""
    return dict((PUBLIC_ADS_META.get('tables') or {}).get(table) or {})


# 公开指标口径（不并入旧 METRICS，避免影响合成库指标计数与匹配；仅在 SQL 查公开表时使用）
PUBLIC_METRICS = [
    {
        'name': '公开合同联邦义务金额（USD）',
        'keywords': ['联邦义务金额', '义务金额', 'obligation_sum', '公开合同金额', '联邦合同金额',
                     '合同金额', '合同额', '合同交易数'],
        'tables': ['pub_contract_agency_year_tb', 'pub_contract_naics_year_tb',
                   'pub_contract_state_year_tb'],
        'definition': '公开合同 ADS：obligation_sum = federal_action_obligation 合计（单位 USD，含负值冲销/降义务），按美国联邦财年 fiscal_year 汇总；授标机构/NAICS/受援州三表口径一致，以实际查询表为准（NAICS 表为 10,000 行截断小表）',
        'formula': 'SUM(obligation_sum)',
        'owner': '公开数据（USAspending）',
        'updated': '2026-12-22',
        'human_confirmed': False,
    },
    {
        'name': '公开援助义务金额（USD，抽样）',
        'keywords': ['援助义务金额', '援助金额', '援助机构金额', '援助支出', '援助'],
        'tables': ['pub_assistance_agency_year_tb'],
        'definition': '公开援助抽样 ADS：obligation_sum 为联邦援助义务金额（单位 USD，不是合同额）；scope=clean_sample_81163（clean 抽样中 usaspending_assistance 5,504 条，非全量援助数据）',
        'formula': 'SUM(obligation_sum)',
        'owner': '公开数据（USAspending）',
        'updated': '2026-12-22',
        'human_confirmed': False,
    },
    {
        'name': 'SEC FSDS 科目数值汇总（单位随 uom）',
        'keywords': ['数值合计', '数值均值', 'value_sum', 'value_avg', 'xbrl', 'sec', 'tag', '科目'],
        'tables': ['pub_fsds_tag_year_tb'],
        'definition': 'SEC EDGAR FSDS ADS：value_sum/value_avg 按 tag × fiscal_year × uom 汇总；单位由 uom 决定（仅 uom=\'USD\' 是美元，不可跨 uom 加总）；scope=sample_8zips（8-ZIP 抽样，非全量）',
        'formula': 'SUM(value_sum)（同一 uom 内）',
        'owner': '公开数据（SEC EDGAR）',
        'updated': '2026-12-22',
        'human_confirmed': False,
    },
]


def _match_public_metric(question: str, tables: list[str]):
    """公开指标匹配：仅在问题/ SQL 涉及对应公开表时使用，按关键词最长优先。"""
    q = (question or '').strip()
    if not q:
        return None
    tset = set(tables or [])
    cands = [m for m in PUBLIC_METRICS if set(m.get('tables', [])) & tset]
    cands.sort(key=lambda m: max((len(k) for k in m.get('keywords', [])), default=0), reverse=True)
    for m in cands:
        if any(k and k in q for k in m.get('keywords', [])):
            return m
    return None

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
        'keywords': ['未付款金额', '未付金额', '应付未付', '未付款', '未付'],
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

# 按「关键词」长度全局倒序（不是按指标的最长关键词）：保证「未付款金额」优先于「付款金额」、
# 「变更后合同金额」优先于「合同金额」命中；同长度时取在问题里更靠前出现的（如“未付金额”胜过其子串“付款金额”）
_METRICS_BY_LEN = sorted(
    METRICS,
    key=lambda m: max(len(k) for k in m['keywords']),
    reverse=True,
)


def match_metric(question: str):
    """按最长关键词匹配指标（同长度取最先出现的）；没命中返回 None"""
    q = (question or '').strip()
    if not q:
        return None
    best = None          # (cand=(-len, pos), metric)
    for m in METRICS:
        for k in m['keywords']:
            pos = q.find(k)
            if pos < 0:
                continue
            cand = (-len(k), pos)
            if best is None or cand < best[0]:
                best = (cand, m)
    return best[1] if best else None


def trace_for(question: str, sql: str = '') -> dict:
    """生成「可信四件套」的元信息：口径 / 来源表 / 数据截止（SQL 由调用方另行给出）

    来源表优先取实际执行的 SQL 中出现的表名；没有 SQL 时用指标字典里的来源表。
    当 SQL 查询公开 pub_*_tb 表时，额外带出公开数据集的来源、scope、batch_id/dataset_version，
    保留原有合成演示库 data_batch（synthetic_data_batch 字段也保留一份）。
    """
    m = match_metric(question)
    tables = re.findall(r'\b([a-z_][a-z0-9_]*_tb)\b', (sql or '').lower())
    source_table = tables[0] if tables else (m['source'] if m else '')
    out = {
        'metric': m['name'] if m else '',
        'definition': m['definition'] if m else '',
        'formula': m['formula'] if m else '',
        'source_table': source_table,
        'owner': m['owner'] if m else '',
        'updated': m['updated'] if m else '',
        'data_as_of': DATA_AS_OF,
        'data_batch': DATA_BATCH,
    }
    public_tables = [t for t in tables if t in PUBLIC_ADS_TABLES]
    if not public_tables:
        return out
    pt = public_tables[0]
    info = public_table_meta(pt)
    pm = _match_public_metric(question, public_tables)
    public_batch = info.get('batch_id') or PUBLIC_ADS_META.get('batch_id') or ''
    out.update({
        'metric': (pm['name'] if pm else info.get('cn_name') or ''),
        'definition': (pm['definition'] if pm else (info.get('boundary') or '公开数据 ADS 问答小表')
                       + '（金额/单位/样本边界见 ads_dictionary.json）'),
        'formula': pm['formula'] if pm else '',
        'source_table': pt,
        'owner': pm['owner'] if pm else '公开数据',
        'updated': (pm['updated'] if pm else (info.get('generated_at') or '')[:10]),
        'data_as_of': DATA_AS_OF,
        'data_batch': public_batch,
        'synthetic_data_batch': DATA_BATCH,
        'batch_id': public_batch,
        'dataset_version': info.get('dataset_version') or PUBLIC_ADS_META.get('dataset_version', ''),
        'rule_version': info.get('rule_version') or PUBLIC_ADS_META.get('rule_version', ''),
        'scope': info.get('scope', ''),
        'dataset_source': info.get('dataset_source', ''),
        'source_dataset': info.get('source_dataset', ''),
        'amount_unit': info.get('amount_unit', ''),
        'truncated': info.get('truncated', False),
        'public_data': True,
    })
    return out
