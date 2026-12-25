# -*- coding: utf-8 -*-
# 一键回归（P3）：顺序执行 pytest + 15 个评估/自检步骤（共 16 步），汇总为 reports/eval_summary.txt
# 用法：python eval_harness.py（需要本机 MySQL + Ollama 在跑；单测部分离线可跑）

import os as _os, sys as _sys
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _ROOT not in _sys.path:
    _sys.path.insert(0, _ROOT)

import os
import subprocess
import sys
import time

sys.stdout.reconfigure(encoding='utf-8')
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def _cmd(name, *args):
    return [sys.executable, os.path.join('evals', name), *args]


STEPS = [
    ('unit(pytest)', [sys.executable, '-m', 'pytest', '-q', '-p', 'no:warnings']),
    ('eval_set(20题基线)', _cmd('eval_set.py', '--baseline')),
    ('eval_trace(可追溯四件套)', _cmd('eval_trace.py')),
    ('eval_hallucination(幻觉/拒答压力集)', _cmd('eval_hallucination.py')),
    ('eval_rag_v2(双版本对比)', _cmd('eval_rag_v2.py')),
    ('probe_rag_v2(探针)', _cmd('probe_rag_v2.py')),
    ('eval_ext(扩展语料抽查)', _cmd('eval_ext.py')),
    ('eval_pdf(PDF语料抽查)', _cmd('eval_pdf.py')),
    ('eval_join(多表JOIN)', _cmd('eval_join.py')),
    ('eval_retrieval(检索级指标)', _cmd('eval_retrieval.py')),
    ('eval_approval(审批规则引擎)', _cmd('eval_approval.py')),
    ('eval_safety(安全层)', _cmd('eval_safety.py')),
    ('eval_multiturn(多轮追问)', _cmd('eval_multiturn.py')),
    ('eval_agent(合同审查Agent)', _cmd('eval_agent.py')),
    ('eval_spark(Spark离线分析)', _cmd('eval_spark.py')),
    ('verify_bench(评测集自检)', [sys.executable, 'verify_bench.py']),
]

lines = [f'=== CHATBI 一键回归 {time.strftime("%Y-%m-%d %H:%M:%S")} ===']
failed = 0
for name, cmd in STEPS:
    t0 = time.time()
    print(f'\n>>> {name} ...', flush=True)
    p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding='utf-8', errors='replace')
    dt = round(time.time() - t0, 1)
    tail = [l for l in (p.stdout or '').strip().splitlines() if l.strip()][-4:]
    status = 'PASS' if p.returncode == 0 else 'FAIL'
    failed += (p.returncode != 0)
    lines.append(f'\n[{status}] {name}  ({dt}s)')
    lines.extend('    ' + l for l in tail)
    print(f'    {status} ({dt}s)')

lines.append(f'\n总计: {len(STEPS) - failed}/{len(STEPS)} 通过')
out = '\n'.join(lines)
reports_dir = os.path.join(ROOT, 'reports')
os.makedirs(reports_dir, exist_ok=True)
with open(os.path.join(reports_dir, 'eval_summary.txt'), 'w', encoding='utf-8') as f:
    f.write(out + '\n')
print('\n' + out)
sys.exit(1 if failed else 0)
