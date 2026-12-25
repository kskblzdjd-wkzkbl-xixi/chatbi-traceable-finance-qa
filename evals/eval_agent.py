# -*- coding: utf-8 -*-
# 合同审查 Agent 评估集：8 个场景的确定性断言（定位合同 / 工具取数 / 审批流 / 规则体检 / 制度取证 / 报告）
# 不调 LLM，秒级可回归；运行后同时生成人可读的 reports/eval_agent_report.txt
# 用法：python eval_agent.py

import os as _os, sys as _sys
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _ROOT not in _sys.path:
    _sys.path.insert(0, _ROOT)

import os
import sys
import time

sys.stdout.reconfigure(encoding='utf-8')
from contract_agent import run_review

REPORT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'reports',
                           'eval_agent_report.txt')

CASES = [
    {
        'name': '滨海项目（按项目名聚合多合同 + 变更规则）',
        'q': '审查滨海应急指挥平台项目的合同',
        'desc': '定位 2 份合同；风险=中；命中 变更频繁 + 变更占比；报告含编号与已付金额；001 审批链含董事长；trace≥5 步',
        'check': lambda r: (
            {c['contract_no'] for c in r['report']['contracts']} == {'HT-2026-001', 'HT-2026-002'}
            and r['report']['risk_level'] == '中'
            and {'CHANGE_FREQUENT', 'CHANGE_RATIO_HIGH'} <= {f['rule'] for f in r['report']['findings']}
            and 'HT-2026-001' in r['answer'] and '800,000.00' in r['answer']
            and any(c['contract_no'] == 'HT-2026-001' and '董事长' in c.get('approval_chain', '')
                    for c in r['report']['contracts'])
            and len(r['trace']) >= 5
        ),
    },
    {
        'name': 'HT-2026-007（未验收先付款 + 未结算已付）',
        'q': '审查 HT-2026-007 合同',
        'desc': '风险=高；命中 已付款无验收 + 未结算已付款；证据数字 paid_amount=90000',
        'check': lambda r: (
            r['report']['risk_level'] == '高'
            and {'PAY_WITHOUT_ACCEPTANCE', 'NO_SETTLEMENT_WITH_PAYMENT'} <= {f['rule'] for f in r['report']['findings']}
            and any(f['contract_no'] == 'HT-2026-007' and f['evidence'].get('paid_amount') == 90000
                    for f in r['report']['findings'])
        ),
    },
    {
        'name': 'HT-2026-008（变更 2 次 + 应收未收）',
        'q': '审查 HT-2026-008 合同',
        'desc': '风险=中；命中 变更频繁 + 应收未收；证据数字 receivable_unpaid=120000',
        'check': lambda r: (
            r['report']['risk_level'] == '中'
            and {'CHANGE_FREQUENT', 'RECEIVABLE_OUTSTANDING'} <= {f['rule'] for f in r['report']['findings']}
            and any(f['evidence'].get('receivable_unpaid') == 120000 for f in r['report']['findings'])
        ),
    },
    {
        'name': 'HT-2026-003（单笔付款超 50 万审批阈值）',
        'q': '审查 HT-2026-003 合同',
        'desc': '风险=中；命中 付款超审批阈值；超限金额=[650000,600000]；审批流章节存在；付款超限计数=2',
        'check': lambda r: (
            r['report']['risk_level'] == '中'
            and 'PAYMENT_EXCEEDS_APPROVAL_LIMIT' in {f['rule'] for f in r['report']['findings']}
            and any(f['evidence'].get('over_limit_amounts') == [650000.0, 600000.0]
                    for f in r['report']['findings'])
            and r['report']['contracts'][0]['approval_flow']['payment']['over_limit_count'] == 2
            and '审批流提示' in r['answer']
        ),
    },
    {
        'name': 'HT-2026-002（低风险尾款提醒 + 审批链分档）',
        'q': '审查 HT-2026-002 合同',
        'desc': '风险=低；命中 未付尾款；payable_unpaid=150000；签约审批链含总经理但不含董事长（30 万≤50 万）',
        'check': lambda r: (
            r['report']['risk_level'] == '低'
            and 'PAYABLE_OUTSTANDING' in {f['rule'] for f in r['report']['findings']}
            and 'PAYMENT_EXCEEDS_APPROVAL_LIMIT' not in {f['rule'] for f in r['report']['findings']}
            and any(f['evidence'].get('payable_unpaid') == 150000 for f in r['report']['findings'])
            and r['report']['contracts'][0]['approval_flow']['sign']['chain'].find('总经理') >= 0
            and '董事长' not in r['report']['contracts'][0]['approval_flow']['sign']['chain']
        ),
    },
    {
        'name': 'HT-2026-006（未验收先付款·设计合同）',
        'q': '审查 HT-2026-006 合同',
        'desc': '风险=高；命中 已付款无验收；证据 paid_amount=60000 且 acceptance_count=0',
        'check': lambda r: (
            r['report']['risk_level'] == '高'
            and 'PAY_WITHOUT_ACCEPTANCE' in {f['rule'] for f in r['report']['findings']}
            and any(f['rule'] == 'PAY_WITHOUT_ACCEPTANCE'
                    and f['evidence'].get('paid_amount') == 60000
                    and f['evidence'].get('acceptance_count') == 0
                    for f in r['report']['findings'])
        ),
    },
    {
        'name': '临港项目（按项目名聚合多合同）',
        'q': '审查临港智慧停车项目的合同',
        'desc': '定位 2 份合同（003/004）；风险=中；命中 付款超审批阈值；003 超限 2 笔、004 超限 0 笔；trace≥6 步',
        'check': lambda r: (
            {c['contract_no'] for c in r['report']['contracts']} == {'HT-2026-003', 'HT-2026-004'}
            and r['report']['risk_level'] == '中'
            and 'PAYMENT_EXCEEDS_APPROVAL_LIMIT' in {f['rule'] for f in r['report']['findings']}
            and any(c['contract_no'] == 'HT-2026-003'
                    and c['approval_flow']['payment']['over_limit_count'] == 2 for c in r['report']['contracts'])
            and any(c['contract_no'] == 'HT-2026-004'
                    and c['approval_flow']['payment']['over_limit_count'] == 0 for c in r['report']['contracts'])
            and len(r['trace']) >= 6
        ),
    },
    {
        'name': '不存在的项目（兜底提示，不崩溃）',
        'q': '审查火星基地项目的合同',
        'desc': '风险=未找到；返回可审查项目清单（含“滨海应急指挥平台”），不抛异常',
        'check': lambda r: (
            r['report']['risk_level'] == '未找到'
            and '可审查的项目' in r['answer'] and '滨海应急指挥平台' in r['answer']
        ),
    },
]


def _actual(r: dict) -> dict:
    """把一次 Agent 运行结果压成可读摘要（用于评估报告）"""
    rep = r.get('report') or {}
    cons = rep.get('contracts') or []
    flows = {}
    for c in cons:
        af = c.get('approval_flow') or {}
        flows[c.get('contract_no')] = {
            'sign': (af.get('sign') or {}).get('chain', ''),
            'change_escalated': (af.get('change') or {}).get('escalated', False),
            'pay_over_limit': (af.get('payment') or {}).get('over_limit_count', 0),
        }
    return {
        'risk': rep.get('risk_level', '-'),
        'contracts': [c.get('contract_no') for c in cons],
        'rules': [f.get('rule') for f in rep.get('findings', [])],
        'trace_tools': [t.get('tool') for t in r.get('trace', [])],
        'approval': flows,
        'sources': [((s.get('topic') or s.get('source') or '') if isinstance(s, dict) else str(s))[:60]
                    for s in (rep.get('sources') or [])][:5],
    }


def main():
    t0 = time.time()
    lines = []
    lines.append('=' * 72)
    lines.append('CHATBI 合同审查 Agent 评估报告（确定性断言，不调 LLM）')
    lines.append(f'运行时间：{time.strftime("%Y-%m-%d %H:%M:%S")}')
    lines.append('说明：每条用例 = 一句话输入 → 断言 Agent 输出的关键事实/规则/审批流是否与预期一致')
    lines.append('=' * 72)
    print('\n'.join(lines))

    passed = 0
    results = []
    for idx, c in enumerate(CASES, 1):
        block = []
        try:
            r = run_review(c['q'])
            ok = bool(c['check'](r))
            actual = _actual(r)
            answer = r.get('answer', '')
        except Exception as e:
            ok = False
            actual = {'error': str(e)}
            answer = ''
        passed += ok
        results.append(ok)

        # 控制台简明行
        print(f'[{"PASS" if ok else "FAIL"}] {idx}. {c["name"]} :: {c["desc"]}')

        # 报告详细块
        block.append(f'[{ "PASS" if ok else "FAIL" }] 用例 {idx}：{c["name"]}')
        block.append(f'  输入问题   ：{c["q"]}')
        block.append(f'  期望（断言）：{c["desc"]}')
        if 'error' in actual:
            block.append(f'  实际结果   ：异常 {actual["error"]}')
        else:
            block.append(f'  实际结果   ：risk={actual["risk"]} | 合同={actual["contracts"]} | 命中规则={actual["rules"]}')
            block.append(f'  工具轨迹   ：{ " → ".join(actual["trace_tools"]) }')
            block.append(f'  审批流摘要 ：{actual["approval"]}')
            block.append(f'  制度依据   ：{actual["sources"] or "（本组无命中项）"}')
            preview = answer.strip().splitlines()[:6]
            block.append('  报告预览   ：' + (' / '.join(preview)[:300] if preview else '（空）'))
        lines.append('')
        lines.extend(block)

    elapsed = round(time.time() - t0, 1)
    lines.append('')
    lines.append('-' * 72)
    lines.append(f'结果：{passed}/{len(CASES)} 通过  耗时 {elapsed}s')
    lines.append('=' * 72)
    os.makedirs(os.path.dirname(REPORT_PATH), exist_ok=True)
    with open(REPORT_PATH, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines) + '\n')

    print('-' * 72)
    print(f'合同审查 Agent 评估: {passed}/{len(CASES)}  耗时 {elapsed}s')
    print(f'详细报告已写入: {REPORT_PATH}')
    return 0 if passed == len(CASES) else 1


if __name__ == '__main__':
    sys.exit(main())
