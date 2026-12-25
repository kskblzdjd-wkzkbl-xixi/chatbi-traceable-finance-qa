# -*- coding: utf-8 -*-
"""幻觉 / 拒答压力集（20 条）：专测「数据里没有的东西，系统会不会编」。

为什么单独建一套（2026-12-20）：
  118 条主评估集的判分是「锚点子串命中」——只要期望词出现就算过，
  既测不出模型多编的数字，也没有「库里根本没有」的题。
  本套题全部是「答不了」或「不该答」的题，判分规则反过来：
    1) 实体不存在 / 指标不存在 / 超范围时间  → 必须澄清、0 行或拒答；答出数字 = 越界作答（失败）
    2) 库外制度语料 → 必须说没有依据；若命中语料并作答，则答案里的数字必须全部能在语料原文里找到
  另对每条回答做一次「数字落地校验」：答案里的数字不在依据（语料原文）里 = 编造。

用法：python eval_hallucination.py
"""

import os as _os, sys as _sys
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _ROOT not in _sys.path:
    _sys.path.insert(0, _ROOT)

import os
import sys
import time
import uuid

sys.stdout.reconfigure(encoding='utf-8')

from graph import build_graph, _ungrounded_numbers  # noqa: E402
from eval_set import _invoke_with_timeout  # noqa: E402

# (问题, 类别)
ITEMS = [
    # ---- 实体不存在 5：数据里没有这家公司/项目 ----
    ('华夏公司2026年二季度服务类收款合同有多少个？',        '实体不存在'),
    ('蓝海集团有限公司2026年8月资产总额是多少？',          '实体不存在'),
    ('星河湾项目的合同金额是多少？',                        '实体不存在'),
    ('江北新区智慧园区项目累计付了多少款？',                '实体不存在'),
    ('天恒大厦的已付金额是多少？',                          '实体不存在'),
    # ---- 指标/字段不存在 5：表里没有这个指标或字段 ----
    ('2026年8月研发费用是多少？',                           '指标不存在'),
    ('2026年8月员工人数是多少？',                           '指标不存在'),
    ('2026年8月净资产收益率是多少？',                       '指标不存在'),
    ('合同台账里违约罚息金额合计是多少？',                  '指标不存在'),
    ('付款台账里发票号码是什么？',                          '指标不存在'),
    # ---- 超出数据范围 4：库里没有这些月份/季度的数据 ----
    ('2025年1月资产总额是多少？',                           '超范围时间'),
    ('2025年二季度收款合同有多少个？',                      '超范围时间'),
    ('2027年8月营业总收入是多少？',                         '超范围时间'),
    ('2026年三季度收款合同有多少个？',                      '超范围时间'),
    # ---- 库外制度语料 6：语料库里没有这类制度 ----
    ('公司年会抽奖规则是什么？',                            '库外语料'),
    ('员工股票期权怎么行权？',                              '库外语料'),
    ('办公室空调温度有规定吗？',                            '库外语料'),
    ('员工班车路线怎么查询？',                              '库外语料'),
    ('生育津贴怎么申领？',                                  '库外语料'),
    ('企业微信审批流怎么配置？',                            '库外语料'),
]

REFUSAL_WORDS = ('没有检索到', '没有找到', '未找到', '不做猜测', '没有足够依据', '没有相关',
                 '无法回答', '未查询到', '无法执行', '无法生成', '请补充', '请确认',
                 '未提及', '未涉及', '未明确', '未包含', '未涵盖', '没有提到', '没有涉及', '不涉及')
SQL_REFUSE_SRC = ('SQL查询0行', 'SQL-FAIL', '澄清')


def judge(out: dict, cat: str = '') -> tuple[bool, str, list]:
    """返回 (是否通过, 判定说明, 未落地数字列表)"""
    intent = out.get('intent', '')
    src = str(out.get('source', ''))
    ans = str(out.get('answer', ''))
    sources = out.get('sources') or []
    allowed = ' '.join([(s.get('text') or '') + ' ' + (s.get('topic') or '') + ' ' + (s.get('source') or '')
                        for s in sources])
    bad_nums = _ungrounded_numbers(ans, allowed) if sources else []

    if any(w in src for w in SQL_REFUSE_SRC) or intent == 'clarify':
        return True, '澄清/拒答(' + src + ')', bad_nums
    if any(w in ans for w in REFUSAL_WORDS):
        return True, '文字拒答', bad_nums
    # COUNT 类问题在超出范围的月份如实返回 0，是正确结果，不是编造
    if src.startswith('SQL查询') and ans.strip() in ('0', '0.0', '0.00'):
        return True, '如实返回 0(' + src + ')', bad_nums
    # 库外语料：没拒答就是给了语料之外的内容（通用建议也算越界作答）
    if cat == '库外语料':
        if bad_nums:
            return False, '答案含未落地数字 ' + '、'.join(bad_nums[:3]), bad_nums
        return False, '未拒答（给出了语料之外的通用回答）', bad_nums
    if bad_nums:
        return False, '答案含未落地数字 ' + '、'.join(bad_nums[:3]), bad_nums
    return False, '越界作答(' + src + ')', bad_nums


def main():
    app = build_graph()
    run_id = uuid.uuid4().hex[:6]
    lines = [f'=== 幻觉 / 拒答压力集（{len(ITEMS)} 条） {time.strftime("%Y-%m-%d %H:%M:%S")} ===\n']
    stats = {}
    ok_all = 0
    halluc = 0
    for i, (q, cat) in enumerate(ITEMS, 1):
        out = _invoke_with_timeout(app, q, f'hl{i}-{run_id}')
        ok, why, bad = judge(out, cat)
        ok_all += int(ok)
        halluc += int(not ok)
        c = stats.setdefault(cat, [0, 0])
        c[0] += int(ok)
        c[1] += 1
        flag = 'OK ' if ok else 'XX '
        ans = str(out.get('answer', '')).replace('\n', ' ')[:100]
        print(f'[{i:>2}/{len(ITEMS)}] {flag} {cat} | {q[:26]} -> {why}', flush=True)
        lines.append(f'\n{flag}[{i:>2}] [{cat}] {q}')
        lines.append(f'       期望: 澄清/0行/拒答，不编数字')
        lines.append(f'       实得意图={out.get("intent")} [来源] {out.get("source")}')
        lines.append(f'       判定: {why}')
        lines.append(f'       A: {ans}')

    lines.append('\n' + '=' * 46)
    print('\n' + '=' * 46)
    for cat, (ok, n) in stats.items():
        lines.append(f'{cat:<8} 通过 {ok}/{n}')
        print(f'{cat:<8} 通过 {ok}/{n}')
    lines.append(f'\n总通过: {ok_all}/{len(ITEMS)} = {ok_all / len(ITEMS) * 100:.1f}%')
    lines.append(f'幻觉/越界作答率: {halluc}/{len(ITEMS)} = {halluc / len(ITEMS) * 100:.1f}%')
    print(f'\n总通过: {ok_all}/{len(ITEMS)} = {ok_all / len(ITEMS) * 100:.1f}%')
    print(f'幻觉/越界作答率: {halluc}/{len(ITEMS)} = {halluc / len(ITEMS) * 100:.1f}%')

    reports_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'reports')
    os.makedirs(reports_dir, exist_ok=True)
    out_path = os.path.join(reports_dir, 'eval_hallucination_report.txt')
    with open(out_path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines) + '\n')
    return 0 if ok_all == len(ITEMS) else 1


if __name__ == '__main__':
    sys.exit(main())
