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
        'notes': [
            'report_month 是 YYYYMM 字符串（如 202608，不要写成 2026-08 或 2026年8月）；'
            '本月数=month_amount，本年累计=ytd_amount，上年同期=prev_ytd_amount；'
            '本库 month_amount 多数为空（NULL），问某月金额且未明确说“本月数”时默认取 ytd_amount',
        ],
    },
    'contract_tb': {
        'title': '收款合同台账',
        'columns': ['contract_no', 'contract_name', 'contract_amount', 'net_amount',
                    'contract_type', 'tax_rate', 'tax_amount', 'remark', 'source_month'],
        'strong': ['收款合同', '收款台账', '印花税', '税率', '税额'],
        'weak': ['合同', '季度', '合同类型', '天晟'],   # '天晟' 只是公司名（该表全表都是天晟），不能当选表强信号
        'notes': [
            'remark 是收付款标记（当前库内取值均为“收款合同”；问“收款合同”时追加 remark 过滤与不过滤结果一致，不要因此判口径错误）；'
            'contract_type 是业务类型（取值：施工/服务/租赁/购销/承揽/借款/融资），两者不要混用',
        ],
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
            '未付金额用 SUM(unpaid_amount)、已付金额用 SUM(paid_amount)（本表口径）；'
            'contract_main_tb.payable_unpaid 是主表口径，问“付款台账”的未付金额时不要混用',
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
            'change_no 是变更单编号（形如 BG-2026-007），contract_no 是合同编号（形如 HT-2026-001）；问“变更单编号”必须用 change_no',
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
        'notes': [
            '问“由某单位验收/验收单位/验收方”的合同，用 contract_acceptance_tb.acceptance_unit 过滤'
            '（如“天晟集团工程部”），不要用 contract_main_tb.dept 近似代替',
        ],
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
    'v_contract_balance': {
        'title': '合同余额对账视图（只读，按合同汇总）',
        'columns': ['contract_no', 'txn_count', 'obligation_base_amount', 'reversal_base_amount',
                    'net_txn_base_amount', 'payment_amount', 'payment_base_amount', 'receipt_amount',
                    'receipt_base_amount', 'payment_allocated_amount', 'payment_allocated_base_amount',
                    'balance_base_amount'],
        'strong': ['v_contract_balance', '视图', '剩余金额', 'balance_base_amount', '合同余额'],
        'weak': ['余额', '对账'],
        'notes': [
            'balance_base_amount = net_txn_base_amount - payment_allocated_base_amount（剩余金额）；'
            'net_txn_base_amount 是交易净额，payment_allocated_base_amount 是已分配付款金额；'
            '问“剩余金额/合同余额”用 balance_base_amount，不要用合同金额近似',
        ],
    },
    # ---- 公开数据 ADS 问答小表（USAspending / SEC EDGAR；金额单位与样本边界见 notes）----
    'pub_contract_agency_year_tb': {
        'title': '公开合同-授标机构-财年汇总（USAspending，金额 USD）',
        'columns': ['awarding_agency_code', 'awarding_agency_name', 'fiscal_year',
                    'transaction_count', 'award_count', 'recipient_count',
                    'obligation_sum', 'obligation_avg', 'obligation_max'],
        'strong': ['财年', '授标机构', '授予机构', 'awarding_agency', '国防部', '联邦合同',
                   '公开合同', 'usa spending', 'usaspending', '合同交易数'],
        'weak': ['公开', '机构', '合同额', '合同金额'],
        'notes': [
            '公开数据 ADS（scope=full，dataset_version=public_ads_v1，batch_id=pubads-v1-08577c4cab32），来源 USAspending Contracts Delta 20261216；金额单位 USD（federal_action_obligation），按美国联邦财年 fiscal_year（整数，如 2024）汇总',
            '一行 = 一个授标机构（awarding_agency_code + awarding_agency_name）× 一个财年；常见中文机构名映射：国防部=Department of Defense、能源部=Department of Energy、NASA=National Aeronautics and Space Administration',
            '示例：2024 财年合同金额最高的授予机构是谁？ → SELECT awarding_agency_name, obligation_sum FROM pub_contract_agency_year_tb WHERE fiscal_year=2024 ORDER BY obligation_sum DESC LIMIT 1',
            '示例：2024 财年国防部合同交易数和合同额是多少？ → SELECT awarding_agency_name, transaction_count, obligation_sum FROM pub_contract_agency_year_tb WHERE fiscal_year=2024 AND awarding_agency_name=\'Department of Defense\'',
        ],
    },
    'pub_contract_naics_year_tb': {
        'title': '公开合同-NAICS 行业-财年汇总（USAspending，金额 USD，10000 行截断小表）',
        'columns': ['naics_code', 'naics_description', 'fiscal_year',
                    'transaction_count', 'award_count', 'obligation_sum'],
        'strong': ['财年', 'naics', '行业代码', '行业描述', '行业汇总', '北美行业分类'],
        'weak': ['公开', '行业', '合同额', '合同金额'],
        'notes': [
            '公开数据 ADS（scope=full；DWS 12,451 行按 obligation_sum desc 截断为 10,000 行问答小表，非全量），金额单位 USD，按财年 fiscal_year 汇总',
            '示例：2024 财年 NAICS 336411 的合同额是多少？ → SELECT naics_code, naics_description, obligation_sum FROM pub_contract_naics_year_tb WHERE fiscal_year=2024 AND naics_code=\'336411\'',
        ],
    },
    'pub_contract_state_year_tb': {
        'title': '公开合同-受援州-财年汇总（USAspending，金额 USD）',
        'columns': ['recipient_state_code', 'fiscal_year', 'transaction_count',
                    'recipient_count', 'obligation_sum'],
        'strong': ['财年', '受援州', 'recipient_state', '各州', '州合同', '州别', '地区代码', 'state_code'],
        'weak': ['公开', '州', '合同额', '合同金额'],
        'notes': [
            '公开数据 ADS（scope=full，全量 1,689 行），金额单位 USD；recipient_state_code 为两位英文州/地区代码（如 VA/CA/TX），缺失归入 \'(missing)\'',
            '示例：2024 财年各州合同额最高的是哪个州？ → SELECT recipient_state_code, obligation_sum FROM pub_contract_state_year_tb WHERE fiscal_year=2024 ORDER BY obligation_sum DESC LIMIT 1',
        ],
    },
    'pub_fsds_tag_year_tb': {
        'title': 'SEC EDGAR FSDS 科目-财年汇总（8-ZIP 抽样，10000 行截断小表）',
        'columns': ['tag', 'fiscal_year', 'uom', 'company_count', 'fact_count',
                    'value_sum', 'value_avg'],
        'strong': ['财年', 'xbrl', 'fsds', 'sec', 'tag', '计量单位', 'uom', '上市公司', '科目汇总'],
        'weak': ['公开', '科目', '数值'],
        'notes': [
            '公开数据 ADS（scope=sample_8zips：既有 Spark 8-ZIP 抽样产物，非 71 个季度全量；DWS 58,338 行按 fact_count desc, value_sum desc 截断为 10,000 行）',
            '一行 = tag × fiscal_year × uom；value_sum/value_avg 单位由 uom 决定，仅 uom=\'USD\' 是美元，不可跨 uom 加总；问金额/数值合计必须带 uom 过滤',
            '常见 tag 种子中文别名（mapped_seed，规则预选，未人工确认，非人工金标）：Revenues=营业收入、NetIncomeLoss=净利润、Assets=资产、Liabilities=负债、StockholdersEquity=所有者权益、CashAndCashEquivalentsAtCarryingValue=现金及现金等价物、OperatingIncomeLoss=营业利润、IncomeTaxExpenseBenefit=所得税费用',
            '示例：2024 财年 SEC tag Revenues 的数值合计是多少？ → SELECT SUM(value_sum) FROM pub_fsds_tag_year_tb WHERE fiscal_year=2024 AND tag=\'Revenues\' AND uom=\'USD\'',
        ],
    },
    'pub_assistance_agency_year_tb': {
        'title': '公开援助-援助机构-财年汇总（clean 抽样，金额 USD）',
        'columns': ['awarding_agency_name', 'fiscal_year', 'transaction_count',
                    'recipient_count', 'obligation_sum'],
        'strong': ['财年', '援助机构', 'assistance', '对外援助', '援助金额', '援助义务', '受援机构'],
        'weak': ['公开', '援助'],
        'notes': [
            '公开数据 ADS（scope=clean_sample_81163：clean 抽样中 usaspending_assistance 5,504 条，非全量援助数据；共 122 行），obligation_sum 为联邦援助义务金额（USD），不是合同额',
            '示例：2024 财年援助机构中援助金额最高的是哪家？ → SELECT awarding_agency_name, obligation_sum FROM pub_assistance_agency_year_tb WHERE fiscal_year=2024 ORDER BY obligation_sum DESC LIMIT 1',
        ],
    },
    # ---- schema v2 增量核心表（只新增，不替代旧 9 表；旧问法仍优先旧表）----
    'party_tb': {
        'title': '相对方主数据（schema v2）',
        'columns': ['id', 'party_id', 'party_name', 'party_name_norm', 'party_type', 'tax_no',
                    'bank_account', 'uei', 'duns', 'country_code', 'parent_party_id', 'status',
                    'human_verified', 'verified_by', 'verified_at', 'version_no', 'source_batch',
                    'source_dataset'],
        'strong': ['相对方主数据', 'party_tb', 'party_name', '统一社会信用代码', 'duns', 'uei', '主体主数据', '人工校验'],
        'weak': ['相对方', 'party', '供应商', '客户'],
        'notes': [
            'schema v2 增量表；party_type 取值 customer/supplier/other；status 取值 active/inactive/merged；human_verified 默认 0（规则导入未人工校验，不代表已人工确认）',
        ],
    },
    'contract_txn_tb': {
        'title': '合同交易流水（schema v2）',
        'columns': ['id', 'txn_no', 'contract_no', 'award_key', 'txn_type', 'txn_date', 'effective_date',
                    'amount', 'amount_type', 'currency', 'exchange_rate', 'base_amount', 'period_type',
                    'fiscal_year', 'fiscal_period', 'correction_delete_ind', 'is_deleted',
                    'reversal_of_txn_no', 'version_no', 'valid_from', 'last_modified'],
        'strong': ['交易流水', 'contract_txn_tb', 'txn_type', 'txn_no', 'deobligation', '冲销', 'award_key', '交易流水号'],
        'weak': ['流水', '交易', 'txn'],
        'notes': [
            'schema v2 增量表；txn_type 取值 award/change/obligation/deobligation/payment/reversal；查询净额/有效交易需过滤 is_deleted=0，correction_delete_ind 取值 N/A/C/D（D 为作废）；amount=原币金额，base_amount=本位币金额；award_count 口径为 COUNT(DISTINCT award_key)',
        ],
    },
    'contract_payment_plan_tb': {
        'title': '合同付款计划（schema v2）',
        'columns': ['id', 'plan_no', 'contract_no', 'installment_no', 'due_date', 'portion_pct',
                    'planned_amount', 'amount_type', 'currency', 'exchange_rate', 'base_amount',
                    'fiscal_year', 'fiscal_period', 'status', 'version_no', 'amended_from_plan_no'],
        'strong': ['付款计划', 'contract_payment_plan_tb', 'planned_amount', '计划到期日', 'installment_no', '付款计划金额'],
        'weak': ['计划', '分期', '付款'],
        'notes': [
            'schema v2 增量表；status 取值 pending/partial/paid/overdue/cancelled；planned_amount=计划金额（原币），base_amount=本位币；已付/未付由付款流水与核销分配汇总，不在本表手工维护',
        ],
    },
    'contract_payment_tb': {
        'title': '付款单主表（schema v2）',
        'columns': ['id', 'payment_no', 'contract_no', 'plan_id', 'payment_date', 'amount',
                    'amount_type', 'currency', 'exchange_rate', 'base_amount', 'fiscal_year',
                    'fiscal_period', 'payment_method', 'bank_account', 'payer_party_id',
                    'payee_party_id', 'status', 'voucher_no', 'external_ref',
                    'reversal_of_payment_no', 'version_no'],
        'strong': ['付款单', '付款单金额', 'contract_payment_tb', 'payment_no', '付款单号', '付款日期', '付款方式', 'voucher_no'],
        'weak': ['付款', 'payment'],
        'notes': [
            'schema v2 增量表；status 取值 draft/submitted/confirmed/cancelled/reversed；有效付款口径为 status=\'confirmed\' 且 reversal_of_payment_no IS NULL；amount=原币金额，base_amount=本位币金额',
        ],
    },
    'contract_receipt_tb': {
        'title': '收款单主表（schema v2）',
        'columns': ['id', 'receipt_no', 'contract_no', 'plan_id', 'receipt_date', 'amount',
                    'amount_type', 'currency', 'exchange_rate', 'base_amount', 'fiscal_year',
                    'fiscal_period', 'receipt_method', 'bank_account', 'payer_party_id',
                    'payee_party_id', 'status', 'voucher_no', 'external_ref',
                    'reversal_of_receipt_no', 'version_no'],
        'strong': ['收款单', '收款单金额', 'contract_receipt_tb', 'receipt_no', '收款单号', '收款日期'],
        'weak': ['收款', 'receipt'],
        'notes': [
            'schema v2 增量表；status 取值 draft/submitted/confirmed/cancelled/reversed；有效收款口径为 status=\'confirmed\' 且 reversal_of_receipt_no IS NULL；与付款单对称',
        ],
    },
    'payment_allocation_tb': {
        'title': '收付款核销分配（schema v2）',
        'columns': ['id', 'allocation_no', 'payment_no', 'receipt_no', 'invoice_no', 'contract_no',
                    'plan_id', 'allocated_amount', 'amount_type', 'currency', 'exchange_rate',
                    'base_amount', 'fiscal_year', 'fiscal_period', 'allocation_date',
                    'difference_amount', 'status', 'reversal_of_allocation_no', 'version_no'],
        'strong': ['核销', '核销分配', 'payment_allocation_tb', 'allocated_amount', 'allocation_no', '核销金额', '核销分配金额'],
        'weak': ['分配', 'allocation'],
        'notes': [
            'schema v2 增量表；payment_no 与 receipt_no 至少一个非空；status 取值 draft/posted/reversed；有效核销口径为 status=\'posted\' 且 reversal_of_allocation_no IS NULL',
        ],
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
    # 词边界匹配：问题里直接点了表名才加分（contract_party_tb 不能命中 party_tb）
    if re.search(rf'(?<![a-z0-9_]){re.escape(name)}(?![a-z0-9_])', q_low):
        s += 8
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


def allowed_tables(question: str) -> set[str]:
    """SQL 选表校验的允许集合：候选表 + 主表带出的子表（JOIN 变更/验收/付款阶段等子表属正常口径）"""
    allowed = set(select_tables(question))
    if 'contract_main_tb' in allowed:
        allowed |= set(_SUBTABLES)
    return allowed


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
    field_hits = [cn for cn in all_field_cn_names() if cn and cn in q_low]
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
    """从 SQL 里提取实际用到的真实表（AST 解析，跳过 CTE 名与字面量；解析失败回退词边界正则）"""
    try:
        import security
        return {t.lower() for t in security.referenced_tables(sql or '')}
    except Exception:
        return set(re.findall(r'(?<![a-z0-9_])([a-z_][a-z0-9_]*_tb)(?![a-z0-9_])',
                              (sql or '').lower()))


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
    # 公开 ADS 与 schema v2 新增表不覆盖客户合成业务值（空字典 = 不覆盖这些项目/部门值，
    # 问题里点到客户项目/部门时不会误选这些表）
    'pub_contract_agency_year_tb': {},
    'pub_contract_naics_year_tb': {},
    'pub_contract_state_year_tb': {},
    'pub_fsds_tag_year_tb': {},
    'pub_assistance_agency_year_tb': {},
    'party_tb': {},
    'contract_txn_tb': {},
    'contract_payment_plan_tb': {},
    'contract_payment_tb': {},
    'contract_receipt_tb': {},
    'payment_allocation_tb': {},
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
    'ytd_amount': '本年累计', 'month_amount': '本月数', 'prev_ytd_amount': '上年同期',
    'item': '指标名称', 'balance_base_amount': '剩余金额',
    # ---- 公开数据 ADS 字段 ----
    'awarding_agency_code': '授标机构代码', 'awarding_agency_name': '授标机构名称',
    'fiscal_year': '财年', 'transaction_count': '交易笔数', 'award_count': '合同/奖励数',
    'recipient_count': '受援方数', 'obligation_sum': '联邦义务金额合计',
    'obligation_avg': '单笔联邦义务金额均值', 'obligation_max': '单笔联邦义务金额最大值',
    'naics_code': 'NAICS 行业代码', 'naics_description': 'NAICS 行业描述',
    'recipient_state_code': '受援州代码', 'tag': 'XBRL 科目 tag', 'uom': '计量单位',
    'company_count': '公司数', 'fact_count': '事实条数', 'value_sum': '数值合计', 'value_avg': '数值均值',
    # ---- schema v2 核心新表字段 ----
    'party_id': '相对方业务主键', 'party_type': '相对方类型', 'tax_no': '统一社会信用代码',
    'uei': 'SAM UEI', 'duns': 'DUNS 编号', 'human_verified': '是否人工校验',
    'parent_party_id': '上级主体', 'verified_by': '人工校验人',
    'txn_no': '交易流水号', 'award_key': 'award_key', 'txn_type': '交易类型',
    'txn_date': '交易日期', 'effective_date': '生效日期', 'amount': '交易金额',
    'amount_type': '金额口径', 'base_amount': '本位币金额', 'currency': '原币币种',
    'exchange_rate': '汇率', 'fiscal_period': '财期', 'correction_delete_ind': '更正删除标记',
    'is_deleted': '逻辑删除标记', 'reversal_of_txn_no': '冲销原交易流水号',
    'plan_no': '付款计划编号', 'installment_no': '期次', 'due_date': '计划到期日',
    'portion_pct': '付款比例', 'planned_amount': '计划金额', 'amended_from_plan_no': '修订来源计划编号',
    'payment_no': '付款单号', 'plan_id': '关联计划ID', 'payment_date': '付款日期',
    'payment_method': '付款方式', 'payer_party_id': '付款方', 'payee_party_id': '收款方',
    'voucher_no': '记账凭证号', 'external_ref': '外部流水参考号',
    'reversal_of_payment_no': '冲销原付款单号', 'receipt_no': '收款单号',
    'receipt_date': '收款日期', 'receipt_method': '收款方式', 'reversal_of_receipt_no': '冲销原收款单号',
    'allocation_no': '核销分配编号', 'allocated_amount': '核销分配金额',
    'allocation_date': '核销日期', 'difference_amount': '差异金额',
    'reversal_of_allocation_no': '冲销原核销分配编号',
}


# ---- 字段/指标中文别名：同一列在业务问法里的自然说法（与 FIELD_CN 同源维护，供指标校验/路由使用）----
FIELD_CN_ALIASES = {
    'pay_amount': ['支付金额'],
    'allocated_amount': ['分配金额'],
    'ytd_amount': ['本年累计金额', '累计金额'],
    'month_amount': ['本月金额', '当月金额'],
    'prev_ytd_amount': ['上年同期金额', '同期金额'],
    'unpaid_amount': ['未付金额'],
}


def all_field_cn_names() -> list[str]:
    """字段中文名 + 别名（长度降序，最长优先匹配）"""
    vals = set(FIELD_CN.values())
    for names in FIELD_CN_ALIASES.values():
        vals |= set(names)
    return sorted(vals, key=len, reverse=True)


# ---- 04 模板 / canonical 最小接入：公开指标场景与别名种子（规则预选，不声称人工确认）----
import json as _json
import os as _os

_ASSETS_DIR = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), 'knowledge_assets')
_ALIAS_FILE = _os.path.join(_ASSETS_DIR, 'dim_metric_alias.json')


def _load_alias_seed() -> list[dict]:
    """只读取 mapped_seed 种子映射；候选项（candidate_manual_review）不进入正式公开别名。"""
    try:
        with open(_ALIAS_FILE, encoding='utf-8') as f:
            payload = _json.load(f)
    except Exception:
        return []
    out = []
    for item in payload.get('items', []):
        if item.get('mapping_status') != 'mapped_seed':
            continue
        alias = str(item.get('mapped_alias_cn') or '').strip()
        if not alias:
            continue
        out.append({
            'tag': item.get('tag', ''),
            'dataset': item.get('dataset', ''),
            'alias_cn': alias,
            'mapping_status': 'mapped_seed',
            'source': item.get('source', 'rule_preselected_from_full_audit'),
            'human_reviewed': False,
            'human_confirmed': False,
            'is_human_gold': False,
            'note': '规则预选种子映射；未人工确认，不得当作人工金标',
        })
    return out


# 公开 SEC tag 种子别名（全量 mapped_seed，未人工确认）
PUBLIC_ALIAS_SEED = _load_alias_seed()
SEC_TAG_SEED_ALIASES = {
    x['tag']: x['alias_cn'] for x in PUBLIC_ALIAS_SEED
    if x.get('dataset') == 'sec_fsds' and x.get('tag')
}

# 公开数据 5 类 canonical 场景模板（与 ADS 表/字段/字典口径一致；非人工金标）
PUBLIC_SCENARIOS = [
    {
        'id': 'pub_agency_year_topn',
        'table': 'pub_contract_agency_year_tb',
        'metric': '联邦义务金额合计（USD）',
        'question': '2024 财年合同金额最高的授予机构是谁？',
        'sql_template': ('SELECT awarding_agency_name, obligation_sum FROM pub_contract_agency_year_tb '
                         'WHERE fiscal_year=2024 ORDER BY obligation_sum DESC LIMIT 1'),
        'canonical': {
            'grain': ['awarding_agency_code', 'awarding_agency_name', 'fiscal_year'],
            'amount_field': 'obligation_sum', 'amount_unit': 'USD', 'period_field': 'fiscal_year',
            'period_type': 'fiscal_year', 'amount_type': 'federal_action_obligation',
        },
        'source': 'USAspending Contracts Delta 20261216',
        'scope': 'full', 'dataset_version': 'public_ads_v1',
        'human_confirmed': False, 'is_human_gold': False,
    },
    {
        'id': 'pub_naics_year',
        'table': 'pub_contract_naics_year_tb',
        'metric': '联邦义务金额合计（USD）',
        'question': '2024 财年 NAICS 336411 的合同额是多少？',
        'sql_template': ("SELECT naics_code, naics_description, obligation_sum FROM pub_contract_naics_year_tb "
                         "WHERE fiscal_year=2024 AND naics_code='336411'"),
        'canonical': {
            'grain': ['naics_code', 'fiscal_year'], 'amount_field': 'obligation_sum',
            'amount_unit': 'USD', 'period_field': 'fiscal_year', 'period_type': 'fiscal_year',
            'amount_type': 'federal_action_obligation',
        },
        'source': 'USAspending Contracts Delta 20261216',
        'scope': 'full', 'dataset_version': 'public_ads_v1',
        'human_confirmed': False, 'is_human_gold': False,
    },
    {
        'id': 'pub_state_year',
        'table': 'pub_contract_state_year_tb',
        'metric': '联邦义务金额合计（USD）',
        'question': '2024 财年各州合同额最高的是哪个州？',
        'sql_template': ('SELECT recipient_state_code, obligation_sum FROM pub_contract_state_year_tb '
                         'WHERE fiscal_year=2024 ORDER BY obligation_sum DESC LIMIT 1'),
        'canonical': {
            'grain': ['recipient_state_code', 'fiscal_year'], 'amount_field': 'obligation_sum',
            'amount_unit': 'USD', 'period_field': 'fiscal_year', 'period_type': 'fiscal_year',
            'amount_type': 'federal_action_obligation',
        },
        'source': 'USAspending Contracts Delta 20261216',
        'scope': 'full', 'dataset_version': 'public_ads_v1',
        'human_confirmed': False, 'is_human_gold': False,
    },
    {
        'id': 'pub_fsds_tag_year',
        'table': 'pub_fsds_tag_year_tb',
        'metric': 'SEC FSDS 科目数值汇总（单位随 uom）',
        'question': '2024 财年 SEC tag Revenues 的数值合计是多少？',
        'sql_template': ("SELECT SUM(value_sum) FROM pub_fsds_tag_year_tb "
                         "WHERE fiscal_year=2024 AND tag='Revenues' AND uom='USD'"),
        'canonical': {
            'grain': ['tag', 'fiscal_year', 'uom'], 'amount_field': 'value_sum',
            'amount_unit': '由 uom 决定（仅 USD 行是美元）', 'period_field': 'fiscal_year',
            'period_type': 'fiscal_year', 'amount_type': 'xbrl_value',
        },
        'source': 'SEC EDGAR Financial Statement Data Sets（8-ZIP 抽样）',
        'scope': 'sample_8zips', 'dataset_version': 'public_ads_v1',
        'human_confirmed': False, 'is_human_gold': False,
    },
    {
        'id': 'pub_assistance_agency_year',
        'table': 'pub_assistance_agency_year_tb',
        'metric': '联邦援助义务金额合计（USD，抽样）',
        'question': '2024 财年援助机构中援助金额最高的是哪家？',
        'sql_template': ('SELECT awarding_agency_name, obligation_sum FROM pub_assistance_agency_year_tb '
                         'WHERE fiscal_year=2024 ORDER BY obligation_sum DESC LIMIT 1'),
        'canonical': {
            'grain': ['awarding_agency_name', 'fiscal_year'], 'amount_field': 'obligation_sum',
            'amount_unit': 'USD', 'period_field': 'fiscal_year', 'period_type': 'fiscal_year',
            'amount_type': 'federal_action_obligation',
        },
        'source': 'USAspending assistance clean 抽样',
        'scope': 'clean_sample_81163', 'dataset_version': 'public_ads_v1',
        'human_confirmed': False, 'is_human_gold': False,
    },
]


def public_scenario_for(question: str) -> dict | None:
    """按 schema 检索层选出的表匹配公开场景模板（仅用于提示/测试，不改变路由）"""
    if not (question or '').strip():
        return None
    for t in select_tables(question, top_k=3):
        for sc in PUBLIC_SCENARIOS:
            if sc['table'] == t:
                return sc
    return None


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
