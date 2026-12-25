# -*- coding: utf-8 -*-
# 检索级评估（对齐企业架构里的检索指标）：Hit@1 / Hit@3 / Hit@5 / MRR / Recall@5
# 评测对象：graph.retrieve（混合召回 RRF + 领域加权 + 轻量重排）→ 看命中的 topic 是否覆盖期望主题
# 用法：python eval_retrieval.py（不调 LLM，只嵌入查询，较快）

import os as _os, sys as _sys
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _ROOT not in _sys.path:
    _sys.path.insert(0, _ROOT)

import os
import sys
sys.stdout.reconfigure(encoding='utf-8')
from graph import retrieve

CASES = [
    ('对甲签证为什么要三方确认？', ['签证']),
    ('过程结算和最终结算有什么区别？', ['结算']),
    ('合同税金是怎么计算的？', ['税金']),
    ('为什么付款要先票后付？', ['发票', '付款']),
    ('部级干部住宿标准是多少？', ['差旅标准']),
    ('去西藏出差伙食补助是多少？', ['差旅标准']),
    ('经营性支出超过50万元需要谁审批？', ['审批流']),
    ('对公预付走什么单据？', ['报销单据']),
    ('合同台账有哪些子表？', ['合同台账']),
    ('担保管理有哪些关键字段？', ['担保']),
    ('项目立项分哪几类？', ['项目立项']),
    ('项目健康度报告看哪些指标？', ['项目健康度', '项目智能助理', '项目分析']),
    ('项目风险管理包括哪些环节？', ['项目风险']),
    ('智能项目周报能自动做什么？', ['项目智能助理']),
    ('全面预算和项目预算有什么区别？', ['项目预算']),
    ('项目收尾时服务类项目怎么验收？', ['项目收尾']),
    ('项目资源管理提供哪些资源？', ['项目资源']),
    ('项目工时填报有什么校验？', ['项目资源']),
    ('项目计划适用于哪些行业？', ['项目计划']),
    ('项目决算与结项有什么区别？', ['项目收尾']),
]


def run():
    n = len(CASES)
    hit1 = hit3 = hit5 = 0
    mrr = 0.0
    rec5 = 0.0
    for q, wants in CASES:
        hits = retrieve(q, k=5)
        topics = [(m or {}).get('topic', '') for _, m, _ in hits]
        first = 0
        for i, tp in enumerate(topics, 1):
            if tp in wants:
                first = i
                break
        hit1 += int(first == 1)
        hit3 += int(0 < first <= 3)
        hit5 += int(0 < first <= 5)
        mrr += (1.0 / first) if first else 0.0
        found = len({tp for tp in topics if tp in wants})
        rec5 += found / len(wants)
        flag = 'Y' if (0 < first <= 3) else 'N'
        print(f"[{flag}] {q} -> top5={topics} 期望={wants} rank={first or '-'}")

    print('\n===== 检索级指标 =====')
    print(f'Hit@1  = {hit1}/{n} = {hit1 / n * 100:.1f}%')
    print(f'Hit@3  = {hit3}/{n} = {hit3 / n * 100:.1f}%')
    print(f'Hit@5  = {hit5}/{n} = {hit5 / n * 100:.1f}%')
    print(f'MRR    = {mrr / n:.3f}')
    print(f'Recall@5 = {rec5 / n * 100:.1f}%')
    reports_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'reports')
    os.makedirs(reports_dir, exist_ok=True)
    with open(os.path.join(reports_dir, 'eval_retrieval_report.txt'), 'w', encoding='utf-8') as f:
        f.write(f'Hit@1={hit1}/{n} Hit@3={hit3}/{n} Hit@5={hit5}/{n} '
                f'MRR={mrr / n:.3f} Recall@5={rec5 / n * 100:.1f}%\n')
    return hit3 == n   # 判分口径为 Hit@3，未全过 → 退出码 1，供 eval_harness 判 PASS/FAIL


if __name__ == '__main__':
    sys.exit(0 if run() else 1)
