# -*- coding: utf-8 -*-
# 审批流规则引擎（确定性规则，不靠 LLM 编）
# 规则来源：集团费控/资金/报销审批流资料（脱敏抽象为通用口径；单位以「单位A」等匿名表示）
import re

# 1) 经营性支出：≤50万元 分管领导→总经理；>50万元 加签董事长
OPERATING_LIMIT = 500000
# 2) 投资性/融资性支出：分管领导→总经理→董事长（融资性中的还本付息到总经理）
# 3) 通用费用报销链：申请部门负责人→财务部门负责人→分管领导→总经理；超授权额度加签董事长
GENERAL_EXPENSE_CHAIN = ['申请部门负责人', '财务部门负责人', '分管领导', '总经理']
# 部分单位按更低金额阈值分档（脱敏示例：单位A 授权额度 40 万元）
UNIT_LIMITS = {'单位A': 400000}


def _parse_amount(q: str):
    """解析问题中的金额（'60万元'/'50万'/'300000元' → 元）；无金额返回 None"""
    m = re.search(r'(\d+(?:\.\d+)?)\s*万(?:元)?', q)
    if m:
        return int(float(m.group(1)) * 10000)
    m = re.search(r'(\d+(?:\.\d+)?)\s*(?:元|块)', q)
    if m:
        return int(float(m.group(1)))
    return None


def parse_approval_question(q: str):
    """识别审批类问题并抽取槽位；非审批类/信息不足返回 None（交回 RAG 答制度）"""
    if not any(k in q for k in ('审批', '谁批', '批到', '谁签字', '谁签批', '审批链', '谁来批')):
        return None
    info = {'amount': _parse_amount(q), 'unit': None, 'expense_type': None,
            'doc_type': None, 'over': ('超过' in q or '以上' in q)}
    for t in ('经营性', '投资性', '融资性'):
        if t in q:
            info['expense_type'] = t
            break
    if info['expense_type'] is None:
        if '还本付息' in q:
            info['expense_type'] = '融资性(还本付息)'
        elif '差旅' in q:
            info['doc_type'] = '差旅费报销单'
        elif '报销' in q:
            info['doc_type'] = '费用报销单'
    for u in UNIT_LIMITS:
        if u in q:
            info['unit'] = u
    if info['expense_type'] is None and info['doc_type'] is None:
        return None
    return info


def _fmt_limit(v: int) -> str:
    return f'{v / 10000:g}万元'


def _above_limit(amount: int, over: bool, limit: int) -> bool:
    # '超过50万元'/'50万元以上' 语义即 > 阈值（即便写的是阈值本身）
    return amount > limit or (amount == limit and over)


def resolve_approval(info: dict) -> str:
    """基于结构化槽位按规则输出审批链 + 依据（纯确定性文本）"""
    et = info.get('expense_type') or ''
    amount = info.get('amount')
    limit = UNIT_LIMITS.get(info.get('unit') or '', None)
    lines = []

    if et and ('投资性' in et or '融资性' in et):
        if '还本付息' in et:
            chain = ['分管领导', '总经理']
            basis = '融资性支出中的还本付息支出审批至总经理'
        else:
            chain = ['分管领导', '总经理', '董事长']
            basis = f'{et}支出须走：分管领导 → 总经理 → 董事长'
        lines.append(f'审批链：{" → ".join(chain)}')
        lines.append(f'依据：{basis}。')
    elif et == '经营性':
        lim = limit or OPERATING_LIMIT
        extra = '（该单位按分档额度）' if limit else ''
        if amount is None:
            lines.append(f'经营性支出审批规则{extra}：')
            lines.append(f'- 金额 ≤ {_fmt_limit(lim)}：分管领导 → 总经理')
            lines.append(f'- 金额 > {_fmt_limit(lim)}：分管领导 → 总经理 → 董事长')
            lines.append('请补充具体金额，可给出确定审批链。')
            return '\n'.join(lines)
        if _above_limit(amount, info.get('over', False), lim):
            chain = ['分管领导', '总经理', '董事长']
            lines.append(f'审批链：{" → ".join(chain)}')
            lines.append(f'依据：经营性支出 {amount} 元 > {_fmt_limit(lim)}{extra}，须在分管领导、总经理之后加签董事长。')
        else:
            chain = ['分管领导', '总经理']
            lines.append(f'审批链：{" → ".join(chain)}')
            lines.append(f'依据：经营性支出 {amount} 元 ≤ {_fmt_limit(lim)}{extra}，审批至总经理即可。')
    else:
        # 费用报销 / 差旅费报销单
        chain = list(GENERAL_EXPENSE_CHAIN)
        doc = info.get('doc_type') or '报销单据'
        lim = OPERATING_LIMIT
        if amount is None:
            lines.append(f'{doc}通用审批链：{" → ".join(chain)}；超过授权额度时加签董事长（执行董事）。')
            lines.append('部分单位差旅费报销单与费用报销单审批链可分别配置、按金额阈值分档。')
            return '\n'.join(lines)
        if _above_limit(amount, info.get('over', False), lim):
            chain.append('董事长')
            lines.append(f'审批链：{" → ".join(chain)}')
            lines.append(f'依据：{doc} {amount} 元 超过通用授权额度 {_fmt_limit(lim)}，加签董事长。')
        else:
            lines.append(f'审批链：{" → ".join(chain)}')
            lines.append(f'依据：{doc} {amount} 元 未超通用授权额度 {_fmt_limit(lim)}。')
    lines.append('说明：以上为集团通用口径（脱敏）；具体单位分档阈值以该单位审批流配置为准。')
    return '\n'.join(lines)
