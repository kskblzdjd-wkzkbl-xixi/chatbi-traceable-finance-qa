# -*- coding: utf-8 -*-
# contract_agent.py — 合同台账审查 Agent（有界工具编排：定位合同 → 拉数据 → 规则体检 → 制度取证 → 审查报告）
# 设计取舍（面试可讲）：
#   1) 工具层全部确定性（SQL 只读 + 规则判断），不靠 LLM 猜数字/猜风险；
#   2) 有界步骤（最多 5 类工具），避免自由 ReAct 无限循环与本地小模型工具调用不稳定；
#   3) 每步产出 trace，报告带证据 + 制度来源，可审计、可评测。
import re
import time
from decimal import Decimal

import pymysql

from settings import DB
from approval_rules import OPERATING_LIMIT, resolve_approval
import security

_CONTRACT_NO_RE = re.compile(r'HT-\d{4}-\d{3}')


def _clean(v):
    if isinstance(v, Decimal):
        return float(v)
    if hasattr(v, 'isoformat'):
        return v.isoformat()[:10]
    return v


def _q(sql, args=()):
    conn = pymysql.connect(**DB)
    try:
        cur = conn.cursor(pymysql.cursors.DictCursor)
        cur.execute(sql, args)
        rows = cur.fetchall()
        cur.close()
        return [{k: _clean(v) for k, v in r.items()} for r in rows]
    finally:
        conn.close()


def _q_optional(sql, args=()):
    """读取可选结果表（如 Spark 离线分析表）：表不存在/未生成时返回 []，不影响主流程"""
    try:
        return _q(sql, args)
    except Exception:
        return []


def _step(trace, tool, inp, out):
    trace.append({'step': len(trace) + 1, 'tool': tool, 'input': inp, 'output': out})


# ---------------- 工具层（纯数据函数，可单测） ----------------

def _is_dept_scoped(role: str, dept: str) -> bool:
    """该角色是否按部门收窄（finance 且带 dept）"""
    r = (role or '').strip().lower()
    d = (dept or '').strip()
    return bool(r and d and (security.ROLE_DEFS.get(r) or {}).get('dept_scope') == 'dept')


def _dept_scoped_rows(rows: list, role: str, dept: str) -> list:
    """RBAC 行级收窄：按部门收窄的角色只返回本部门合同（其他角色/未传部门原样返回）"""
    if not _is_dept_scoped(role, dept):
        return rows
    d = (dept or '').strip()
    return [x for x in rows if (x.get('dept') or '') == d]


def resolve_targets(question: str, role: str = '', dept: str = '') -> list:
    """定位要审查的合同：优先合同编号，其次项目名/合同名（支持省略「项目」后缀）

    role/dept 为部门收窄角色时，只在本部门合同里定位（跨部门合同编号也查不到）。
    """
    q = question or ''
    rows = _dept_scoped_rows(_q('SELECT * FROM contract_main_tb'), role, dept)
    m = _CONTRACT_NO_RE.search(q)
    if m:
        no = m.group(0).upper()
        return [r for r in rows if (r.get('contract_no') or '').upper() == no]
    by_project, by_name = [], []
    for r in rows:
        pn = r.get('project_name') or ''
        cn = r.get('contract_name') or ''
        if pn and (pn in q or pn.replace('项目', '') in q):
            by_project.append(r)
        elif cn and cn in q:
            by_name.append(r)
    return by_project or by_name


def get_contract_facts(contract_no: str) -> dict:
    """拉取单份合同的全景事实：主表 + 相对方 + 变更 + 验收 + 付款阶段 + 收款阶段"""
    main = _q('SELECT * FROM contract_main_tb WHERE contract_no=%s', (contract_no,))
    if not main:
        return {}
    parties = _q('SELECT * FROM contract_party_tb WHERE contract_no=%s', (contract_no,))
    changes = _q('SELECT * FROM contract_change_tb WHERE contract_no=%s ORDER BY change_date', (contract_no,))
    acc = _q('SELECT * FROM contract_acceptance_tb WHERE contract_no=%s ORDER BY acceptance_date', (contract_no,))
    pay = _q('SELECT * FROM contract_pay_stage_tb WHERE contract_no=%s ORDER BY pay_date', (contract_no,))
    rec = _q('SELECT * FROM contract_receive_stage_tb WHERE contract_no=%s ORDER BY receive_date', (contract_no,))
    # 可选：读取 Spark SQL 离线预计算指标（表未生成时自动忽略，回退明细层）
    spark_rows = _q_optional('SELECT * FROM spark_contract_metrics WHERE contract_no=%s', (contract_no,))
    return {
        'contract': main[0],
        'parties': parties,
        'changes': changes,
        'acceptances': acc,
        'pay_stages': pay,
        'receive_stages': rec,
        'pay_sum': sum(float(x.get('pay_amount') or 0) for x in pay),
        'rec_sum': sum(float(x.get('receive_amount') or 0) for x in rec),
        'change_sum': sum(float(x.get('change_amount') or 0) for x in changes),
        'spark_metrics': spark_rows[0] if spark_rows else None,
    }


def check_rules(facts: dict) -> list:
    """规则体检（确定性）：返回 findings 列表；level ∈ 高/中/低"""
    c = facts.get('contract') or {}
    changes = facts.get('changes') or []
    acc = facts.get('acceptances') or []
    paid = float(c.get('paid_amount') or 0)
    received = float(c.get('received_amount') or 0)
    settlement = float(c.get('settlement_amount') or 0)
    contract_amt = float(c.get('contract_amount') or 0)
    payable = float(c.get('payable_unpaid') or 0)
    receivable = float(c.get('receivable_unpaid') or 0)
    pay_sum = float(facts.get('pay_sum') or 0)
    rec_sum = float(facts.get('rec_sum') or 0)
    change_sum = float(facts.get('change_sum') or 0)
    change_count = max(int(c.get('change_count') or 0), len(changes))
    cno = c.get('contract_no', '')
    findings = []

    def add(rule, level, title, detail, evidence, policy_query):
        findings.append({'contract_no': cno, 'rule': rule, 'level': level, 'title': title,
                         'detail': detail, 'evidence': evidence, 'policy_query': policy_query})

    if (paid > 0 or pay_sum > 0) and not acc:
        add('PAY_WITHOUT_ACCEPTANCE', '高', '已付款但无验收记录',
            f'已付款 {paid:,.2f} 元（付款阶段合计 {pay_sum:,.2f} 元），但验收阶段无任何记录，'
            '存在未验收先付款 / 验收资料缺失风险。',
            {'paid_amount': paid, 'pay_stage_sum': pay_sum, 'acceptance_count': 0},
            '项目验收 付款条件 先验收后付款')
    if settlement > 0 and paid > settlement + 0.01:
        add('PAID_EXCEEDS_SETTLEMENT', '高', '累计付款超过结算金额',
            f'累计已付 {paid:,.2f} 元，超过结算金额 {settlement:,.2f} 元（超付 {paid - settlement:,.2f} 元）。',
            {'paid_amount': paid, 'settlement_amount': settlement},
            '合同付款 结算 超付 风险')
    if change_count >= 2:
        reasons = '；'.join(str(x.get('reason') or '').strip() for x in changes if x.get('reason'))
        add('CHANGE_FREQUENT', '中', f'合同变更较频繁（{change_count} 次）',
            f'合同累计变更 {change_count} 次，变更金额合计 {change_sum:,.2f} 元' +
            (f'，原因：{reasons}。' if reasons else '。'),
            {'change_count': change_count, 'change_sum': change_sum},
            '合同变更 审批 流程 变更管理')
    if contract_amt > 0 and change_sum > 0 and change_sum / contract_amt >= 0.10:
        ratio = change_sum / contract_amt * 100
        add('CHANGE_RATIO_HIGH', '中', f'变更金额占合同额 {ratio:.1f}%',
            f'变更金额 {change_sum:,.2f} 元，占原合同金额 {contract_amt:,.2f} 元的 {ratio:.1f}%，'
            '达到 10% 关注线，建议复核变更审批权限。',
            {'change_sum': change_sum, 'contract_amount': contract_amt, 'ratio_pct': round(ratio, 1)},
            '合同变更 金额 审批 权限')
    if settlement <= 0 and paid > 0:
        add('NO_SETTLEMENT_WITH_PAYMENT', '中', '已付款但尚未结算',
            f'已付款 {paid:,.2f} 元，但结算金额为空（0），需确认是否尚未办理结算或漏登记。',
            {'paid_amount': paid, 'settlement_amount': settlement},
            '合同结算 付款 竣工结算 管理')
    if paid > 0 and pay_sum > 0 and abs(paid - pay_sum) > 0.01:
        add('MAIN_SUB_PAYMENT_MISMATCH', '中', '主表已付与付款阶段子表不一致',
            f'主表已付金额 {paid:,.2f} 元 ≠ 付款阶段子表合计 {pay_sum:,.2f} 元，台账一致性存疑。',
            {'paid_amount': paid, 'pay_stage_sum': pay_sum},
            '合同台账 对账 一致性 付款 核对')
    if received > 0 and rec_sum > 0 and abs(received - rec_sum) > 0.01:
        add('MAIN_SUB_RECEIPT_MISMATCH', '中', '主表已收与收款阶段子表不一致',
            f'主表已收金额 {received:,.2f} 元 ≠ 收款阶段子表合计 {rec_sum:,.2f} 元，台账一致性存疑。',
            {'received_amount': received, 'receive_stage_sum': rec_sum},
            '合同台账 对账 一致性 收款 核对')
    if receivable > 0:
        add('RECEIVABLE_OUTSTANDING', '中', '存在应收未收款项',
            f'已收 {received:,.2f} 元，尚有应收未收 {receivable:,.2f} 元，需跟踪催收。',
            {'received_amount': received, 'receivable_unpaid': receivable},
            '应收账款 催收 收款管理')
    if payable > 0:
        add('PAYABLE_OUTSTANDING', '低', '尚有未付尾款',
            f'应付未付 {payable:,.2f} 元，关注付款进度与结算尾款条件。',
            {'paid_amount': paid, 'payable_unpaid': payable},
            '合同付款 进度款 尾款 支付管理')
    # ---- 审批流相关规则（复用 approval_rules 经营性支出 50 万元阈值口径）----
    change_after = contract_amt + change_sum
    if changes and contract_amt > 0 and contract_amt <= OPERATING_LIMIT < change_after:
        add('APPROVAL_ESCALATION_ON_CHANGE', '中', '变更后金额跨过审批阈值',
            f'原合同额 {contract_amt:,.2f} 元未超 {OPERATING_LIMIT:,.0f} 元阈值，'
            f'变更后 {change_after:,.2f} 元超过阈值，需按加签董事长权限复核变更审批。',
            {'contract_amount': contract_amt, 'new_amount': change_after},
            '合同变更 审批 权限 阈值 董事长')
    pay_rows = facts.get('pay_stages') or []
    over_pays = sorted([float(p.get('pay_amount') or 0) for p in pay_rows
                        if float(p.get('pay_amount') or 0) > OPERATING_LIMIT], reverse=True)
    if over_pays:
        add('PAYMENT_EXCEEDS_APPROVAL_LIMIT', '中', f'{len(over_pays)} 笔付款单笔超审批阈值',
            f'付款阶段有 {len(over_pays)} 笔单笔超过 {OPERATING_LIMIT:,.0f} 元的付款（最大 {over_pays[0]:,.2f} 元），'
            '按经营性支出口径需确认是否已加签董事长。',
            {'over_limit_amounts': over_pays, 'max_single': over_pays[0]},
            '付款审批 权限 董事长 大额付款')
    return findings


def approval_chain_for_amount(amount: float) -> str:
    """复用审批规则引擎（approval_rules）：按金额（视同经营性支出）推定审批链，仅作合规提示"""
    try:
        info = {'amount': int(round(float(amount or 0))), 'unit': None, 'expense_type': '经营性',
                'doc_type': None, 'over': False}
        for line in resolve_approval(info).splitlines():
            if line.startswith('审批链：'):
                return line.replace('审批链：', '').strip()
    except Exception:
        pass
    return ''


def build_approval_flow(facts: dict) -> dict:
    """审批流推导（确定性）：签约审批 / 变更后审批 / 单笔付款审批，三阶段复用同一阈值口径"""
    c = facts.get('contract') or {}
    amount = float(c.get('contract_amount') or 0)
    changes = facts.get('changes') or []
    change_sum = float(facts.get('change_sum') or 0)
    new_amount = amount + change_sum
    pay_rows = facts.get('pay_stages') or []
    pay_amounts = [float(p.get('pay_amount') or 0) for p in pay_rows]
    over_pays = sorted([a for a in pay_amounts if a > OPERATING_LIMIT], reverse=True)
    max_pay = max(pay_amounts) if pay_amounts else 0.0
    return {
        'sign': {'amount': amount, 'chain': approval_chain_for_amount(amount)},
        'change': {
            'count': len(changes), 'change_sum': change_sum, 'new_amount': new_amount,
            'chain': approval_chain_for_amount(new_amount) if changes else '',
            'escalated': bool(changes and amount > 0 and amount <= OPERATING_LIMIT < new_amount),
        },
        'payment': {
            'count': len(pay_rows), 'max_single': max_pay,
            'over_limit_count': len(over_pays), 'over_limit_amounts': over_pays,
            'chain': approval_chain_for_amount(max_pay) if pay_rows else '',
        },
    }


def risk_level_of(findings: list) -> str:
    levels = {f.get('level') for f in findings or []}
    for lv in ('高', '中', '低'):
        if lv in levels:
            return lv
    return '无风险'


def _policy_lookup(queries: list) -> dict:
    """制度取证：复用现有混合检索+重排，给每条 finding 配制度依据（检索失败不影响主流程）"""
    out = {}
    try:
        from graph import retrieve
    except Exception:
        return out
    for q in queries:
        try:
            hits = retrieve(q, k=2)
            items = []
            for text, meta, _score in hits or []:
                items.append({
                    'topic': meta.get('topic') or meta.get('source') or '',
                    'source': meta.get('source') or '',
                    'snippet': (text or '').strip().replace('\n', ' ')[:90],
                })
            out[q] = items
        except Exception:
            out[q] = []
    return out


def _summary_row(facts: dict) -> dict:
    c = facts['contract']
    return {
        'contract_no': c.get('contract_no', ''),
        'contract_name': c.get('contract_name', ''),
        'project_name': c.get('project_name', ''),
        'contract_type': c.get('contract_type', ''),
        'contract_amount': float(c.get('contract_amount') or 0),
        'settlement_amount': float(c.get('settlement_amount') or 0),
        'paid_amount': float(c.get('paid_amount') or 0),
        'payable_unpaid': float(c.get('payable_unpaid') or 0),
        'received_amount': float(c.get('received_amount') or 0),
        'receivable_unpaid': float(c.get('receivable_unpaid') or 0),
        'change_count': max(int(c.get('change_count') or 0), len(facts.get('changes') or [])),
        'change_sum': float(facts.get('change_sum') or 0),
        'acceptance_count': len(facts.get('acceptances') or []),
        'acceptance_date': (facts.get('acceptances') or [{}])[-1].get('acceptance_date', '') if facts.get('acceptances') else '',
        'pay_stage_sum': float(facts.get('pay_sum') or 0),
        'receive_stage_sum': float(facts.get('rec_sum') or 0),
        'parties': [f"{p.get('party_role', '')}:{p.get('party_name', '')}" for p in facts.get('parties') or []],
        'approval_chain': approval_chain_for_amount(float(c.get('contract_amount') or 0)),
        'approval_flow': build_approval_flow(facts),
        'spark_metrics': facts.get('spark_metrics'),
    }


def _llm_comment(summaries, findings, overall) -> str:
    """可选第 6 步：LLM 基于工具事实写 2-3 句综合评语（禁止引入新数字/新事实；失败静默跳过）"""
    try:
        from graph import llm
        from langchain_core.prompts import ChatPromptTemplate
        from langchain_core.output_parsers import StrOutputParser
    except Exception:
        return ''
    facts_lines = []
    for s in summaries:
        facts_lines.append(
            f"{s['contract_no']}《{s['contract_name']}》合同额{s['contract_amount']:.0f} "
            f"已付{s['paid_amount']:.0f} 未付{s['payable_unpaid']:.0f} 变更{s['change_count']}次")
    for f in findings:
        facts_lines.append(f"[{f['level']}] {f['contract_no']} {f['title']}：{f['detail']}")
    facts = '\n'.join(facts_lines)[:1800]
    try:
        prompt = ChatPromptTemplate.from_messages([
            ('system', '你是企业财务合同审查专家。只能基于给定事实写 2-3 句综合评语，'
                       '禁止出现事实之外的新数字、新合同名或新风险结论，不要重复罗列全部数字。'),
            ('human', '综合风险等级：{overall}\n事实与发现：\n{facts}\n\n请给出简洁的审查意见：'),
        ])
        out = (prompt | llm | StrOutputParser()).invoke({'overall': overall, 'facts': facts})
        out = re.sub(r'<think>.*?</think>', '', out or '', flags=re.S).strip()
        return out[:400]
    except Exception:
        return ''


def _build_report(question, summaries, findings, overall, trace, llm_comment: str = '',
                  project_summary: list = None) -> str:
    lines = ['【合同台账审查报告】']
    lines.append(f'审查对象：{question}')
    lines.append(f'审查合同：{len(summaries)} 份；综合风险等级：{overall}')
    lines.append('')
    lines.append('一、合同概况')
    for s in summaries:
        lines.append(
            f"- {s['contract_no']}《{s['contract_name']}》（{s['project_name']} / {s['contract_type']}）"
            f" 合同额 {s['contract_amount']:,.2f}，结算额 {s['settlement_amount']:,.2f}，"
            f"已付 {s['paid_amount']:,.2f}，未付 {s['payable_unpaid']:,.2f}，"
            f"已收 {s['received_amount']:,.2f}，未收 {s['receivable_unpaid']:,.2f}，"
            f"变更 {s['change_count']} 次（金额 {s['change_sum']:,.2f}），"
            f"验收记录 {s['acceptance_count']} 条{('（' + s['acceptance_date'] + '）') if s['acceptance_date'] else ''}"
            + (f"，参考审批链：{s['approval_chain']}" if s.get('approval_chain') else ''))
    if project_summary:
        lines.append('')
        lines.append('（项目汇总来自 Spark SQL 离线预计算结果 spark_project_summary）')
        for p in project_summary:
            lines.append(
                f"- {p.get('project_name', '')}：合同 {p.get('contract_count', 0)} 份，"
                f"合同额 {float(p.get('contract_sum') or 0):,.2f}，已付 {float(p.get('paid_sum') or 0):,.2f}，"
                f"应付未付 {float(p.get('payable_sum') or 0):,.2f}，未收 {float(p.get('receivable_sum') or 0):,.2f}，"
                f"离线标记：未验收已付 {p.get('acceptance_missing_cnt', 0)} / 付款超限 {p.get('payment_over_limit_cnt', 0)}")
    lines.append('')
    lines.append('二、审批流提示（按经营性支出 50 万元阈值口径，仅作参考）')
    for s in summaries:
        af = s.get('approval_flow') or {}
        sign = af.get('sign') or {}
        chg = af.get('change') or {}
        pay = af.get('payment') or {}
        seg = [f"签约审批：{sign.get('chain') or '-'}（合同额 {sign.get('amount', 0):,.2f}）"]
        if chg.get('count'):
            seg.append(f"变更后审批：{chg.get('chain') or '-'}（变更 {chg.get('count')} 次后金额 {chg.get('new_amount', 0):,.2f}"
                       + ('，跨过阈值需复核权限' if chg.get('escalated') else '') + '）')
        else:
            seg.append('变更：无')
        if pay.get('count'):
            seg.append(f"付款 {pay.get('count')} 笔，单笔超 50 万 {pay.get('over_limit_count', 0)} 笔"
                       f"（最大 {pay.get('max_single', 0):,.2f}，参考审批：{pay.get('chain') or '-'}）")
        else:
            seg.append('付款阶段：无记录')
        lines.append(f"- {s['contract_no']}：" + '；'.join(seg))
    lines.append('')
    lines.append('三、风险与关注项')
    if not findings:
        lines.append('未发现规则命中的风险项（未验收先付款 / 超结算付款 / 变更频繁 / 台账不一致等均未命中）。')
    for i, f in enumerate(findings, 1):
        lines.append(f"{i}. [{f['level']}] {f['title']}（{f['contract_no']}）")
        lines.append(f"   规则编号：{f.get('rule', '-')}")
        lines.append(f"   {f['detail']}")
        ev = f.get('evidence') or {}
        if ev:
            ev_text = '；'.join(f'{k}={v}' for k, v in ev.items())
            lines.append(f'   数据依据：{ev_text}')
        pol = f.get('policy') or []
        if pol:
            src = '；'.join(f"{p['topic']}：{p['snippet']}" for p in pol[:2])
            lines.append(f'   制度依据：{src}')
    lines.append('')
    lines.append('四、下一步建议')
    if overall == '高':
        lines.append('存在高风险项：建议立即补齐验收/结算资料并暂停后续付款，报财务负责人复核。')
    elif overall == '中':
        lines.append('存在中风险项：建议复核变更审批链与台账登记，补齐缺失依据后再走后续付款/收款。')
    elif overall == '低':
        lines.append('仅有低风险关注项：按正常流程跟踪尾款支付与结算进度即可。')
    else:
        lines.append('本组合同规则体检未发现异常，按正常台账管理。')
    if llm_comment:
        lines.append('')
        lines.append('五、AI 综合评语（模型仅基于上方工具事实归纳，不新增数字）')
        lines.append(llm_comment)
    lines.append('')
    lines.append('附：工具调用轨迹 ' + ' → '.join(t['tool'] for t in trace))
    return '\n'.join(lines)


def run_review(question: str, use_llm: bool = False, role: str = '', dept: str = '') -> dict:
    """合同审查 Agent 入口：返回 {answer, source, intent, sql, report, trace}

    role/dept：RBAC 部门收窄角色只审查本部门合同；找不到时不枚举全公司项目名。
    """
    trace = []
    t0 = time.time()
    _step(trace, 'resolve_contract', question[:80], '...')
    targets = resolve_targets(question, role=role, dept=dept)
    trace[-1]['output'] = ', '.join(r.get('contract_no', '') for r in targets) or '未找到匹配合同'
    trace[-1]['ms'] = round((time.time() - t0) * 1000, 1)

    if not targets:
        rows = _dept_scoped_rows(_q('SELECT DISTINCT project_name FROM contract_main_tb '
                                    'ORDER BY project_name'), role, dept)
        projects = ' / '.join(r['project_name'] for r in rows) or '无'
        if _is_dept_scoped(role, dept):
            # 部门收窄角色找不到时只列本部门项目，不枚举全公司项目名
            ans = (f'未找到你所在部门（{dept}）可审查的合同。本部门项目：' + projects +
                   '；也可以直接给出本部门合同编号（如 HT-2026-001）。')
        else:
            ans = ('未找到匹配的合同/项目。可审查的项目：' + projects +
                   '；也可以直接给出合同编号（如 HT-2026-001）。')
        return {'answer': ans, 'source': '合同审查Agent', 'intent': 'agent', 'sql': '',
                'report': {'risk_level': '未找到', 'contracts': [], 'findings': [], 'sources': []},
                'trace': trace}

    summaries, findings_all, facts_all = [], [], []
    for row in targets:
        cno = row['contract_no']
        ts = time.time()
        facts = get_contract_facts(cno)
        if not facts:
            continue
        # 动态工具选择：有变更才查变更规则、有收付款才查对应子表一致性（数据已在 facts 里）
        got = []
        got.append(f"已付{float(facts['contract'].get('paid_amount') or 0):,.2f}")
        got.append(f"变更{len(facts.get('changes') or [])}条")
        got.append(f"验收{len(facts.get('acceptances') or [])}条")
        got.append(f"付款阶段合计{facts.get('pay_sum', 0):,.2f}")
        got.append(f"收款阶段合计{facts.get('rec_sum', 0):,.2f}")
        sm = facts.get('spark_metrics')
        if sm:
            got.append(f"Spark离线宽表(批次{sm.get('etl_batch', '-')})")
        _step(trace, f'get_contract_facts({cno})', cno, ' / '.join(got))
        trace[-1]['ms'] = round((time.time() - ts) * 1000, 1)
        summaries.append(_summary_row(facts))
        facts_all.append(facts)

    ts = time.time()
    projects = []
    for s in summaries:
        pn = s.get('project_name')
        if pn and pn not in projects:
            projects.append(pn)
    project_summary = []
    if projects:
        ph = ','.join(['%s'] * len(projects))
        project_summary = _q_optional(
            f'SELECT * FROM spark_project_summary WHERE project_name IN ({ph}) ORDER BY project_name',
            tuple(projects))
    hit_metrics = sum(1 for s in summaries if s.get('spark_metrics'))
    batch = next((s['spark_metrics'].get('etl_batch') for s in summaries if s.get('spark_metrics')), '')
    _step(trace, 'spark_offline_metrics', f'{len(summaries)} 份合同 / {len(projects)} 个项目',
          f'离线宽表命中 {hit_metrics}/{len(summaries)} 行，项目汇总 {len(project_summary)} 行（批次 {batch or "-"}）'
          if hit_metrics else '离线分析结果未就绪（回退明细层）')
    trace[-1]['ms'] = round((time.time() - ts) * 1000, 1)

    ts = time.time()
    hints = []
    for s in summaries:
        af = s.get('approval_flow') or {}
        hints.append(f"{s['contract_no']}:签约[{af.get('sign', {}).get('chain', '')}]"
                     f"/变更[{af.get('change', {}).get('chain', '') or '无'}]"
                     f"/付款超限{af.get('payment', {}).get('over_limit_count', 0)}笔")
    _step(trace, 'approval_flow', f'{len(summaries)} 份合同（签约/变更/付款三阶段）',
          ' | '.join(hints) or '无')
    trace[-1]['ms'] = round((time.time() - ts) * 1000, 1)

    ts = time.time()
    for facts in facts_all:
        findings_all.extend(check_rules(facts))
    overall = risk_level_of(findings_all)
    _step(trace, 'rule_check', f'{len(summaries)} 份合同',
          f"命中 {len(findings_all)} 项，综合风险={overall}")
    trace[-1]['ms'] = round((time.time() - ts) * 1000, 1)

    ts = time.time()
    queries = []
    for f in findings_all:
        if f['policy_query'] not in queries:
            queries.append(f['policy_query'])
    policies = _policy_lookup(queries) if queries else {}
    for f in findings_all:
        f['policy'] = policies.get(f['policy_query'], [])
    sources = []
    for f in findings_all:
        for p in f.get('policy') or []:
            if p.get('topic') and p['topic'] not in sources:
                sources.append(p['topic'])
    _step(trace, 'policy_retrieve', f'{len(queries)} 条制度查询',
          ' / '.join(sources[:4]) or '未命中制度片段')
    trace[-1]['ms'] = round((time.time() - ts) * 1000, 1)

    llm_comment = ''
    if use_llm:
        ts = time.time()
        llm_comment = _llm_comment(summaries, findings_all, overall)
        _step(trace, 'llm_comment', '工具事实 + 风险等级',
              f'评语 {len(llm_comment)} 字' if llm_comment else '跳过/失败（回退确定性报告）')
        trace[-1]['ms'] = round((time.time() - ts) * 1000, 1)

    ts = time.time()
    report = _build_report(question, summaries, findings_all, overall, trace, llm_comment, project_summary)
    _step(trace, 'compose_report', f'{len(findings_all)} 项发现', f'报告 {len(report)} 字')
    trace[-1]['ms'] = round((time.time() - ts) * 1000, 1)

    return {
        'answer': report,
        'source': '合同审查Agent',
        'intent': 'agent',
        'sql': '',
        'report': {'risk_level': overall, 'contracts': summaries,
                   'findings': findings_all, 'sources': sources,
                   'llm_comment': llm_comment,
                   'spark': {'batch': batch, 'contract_metrics_hits': hit_metrics,
                             'project_summary': project_summary}},
        'trace': trace,
    }
