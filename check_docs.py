# -*- coding: utf-8 -*-
"""文档数字自检（不调 LLM / 不连 MySQL）：从代码实测关键数字，比对 README / 评审材料 / eval_harness 注释。

实测来源：
  - pytest 用例数：运行 `pytest --collect-only` 统计参数化展开后的真实收集数（避免 AST 漏算 parametrize）
  - eval_*.py 文件数：glob 实测
  - eval_harness STEPS 步数：AST 解析 STEPS 列表长度
  - contract_agent.check_rules 规则数：AST 统计 check_rules 内 add(...) 调用数
  - graph.FinanceState 字段数：AST 统计类体注解字段数
  - server.py API 端点数：AST 统计 @app.get/post/... 装饰的函数数
  - metrics.METRICS 条数 / rag_corpus.CORPUS 段数：import 实测

用法：python check_docs.py（全部一致退出码 0；有不一致打印明细并退出码 1）
"""
from __future__ import annotations

import ast
import glob
import os
import re
import subprocess
import sys

sys.stdout.reconfigure(encoding='utf-8')
HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

README = 'README.md'
REVIEW = os.path.join('docs', '给老师的项目评审材料.md')


def _read(rel: str) -> str:
    with open(os.path.join(HERE, rel), encoding='utf-8') as f:
        return f.read()


def _parse(rel: str):
    return ast.parse(_read(rel), filename=rel)


# ---------------------------------------------------------------------------
# 代码实测
# ---------------------------------------------------------------------------
def pytest_count() -> int:
    proc = subprocess.run(
        [sys.executable, '-m', 'pytest', '--collect-only', '-q', '-p', 'no:warnings',
         '-o', 'addopts='],
        cwd=HERE, capture_output=True, text=True, encoding='utf-8', errors='replace',
    )
    m = re.search(r'(\d+)\s+tests?\s+collected', proc.stdout + '\n' + proc.stderr)
    if not m:
        raise RuntimeError(f'pytest 收集数解析失败（exit={proc.returncode}）: '
                           f'{(proc.stdout + proc.stderr)[-400:]}')
    return int(m.group(1))


def eval_file_count() -> int:
    return len(glob.glob(os.path.join(HERE, 'eval_*.py')))


def harness_steps() -> int:
    for node in _parse('eval_harness.py').body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == 'STEPS' for t in node.targets):
            return len(node.value.elts)
    raise RuntimeError('eval_harness.py 中找不到 STEPS')


def check_rules_count() -> int:
    for node in ast.walk(_parse('contract_agent.py')):
        if isinstance(node, ast.FunctionDef) and node.name == 'check_rules':
            return sum(1 for sub in ast.walk(node)
                       if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name)
                       and sub.func.id == 'add')
    raise RuntimeError('contract_agent.py 中找不到 check_rules')


def finance_state_fields() -> int:
    for node in ast.walk(_parse('graph.py')):
        if isinstance(node, ast.ClassDef) and node.name == 'FinanceState':
            return sum(1 for stmt in node.body if isinstance(stmt, ast.AnnAssign))
    raise RuntimeError('graph.py 中找不到 FinanceState')


def api_endpoints() -> int:
    n = 0
    for node in ast.walk(_parse('server.py')):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in node.decorator_list:
                if (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute)
                        and isinstance(dec.func.value, ast.Name) and dec.func.value.id == 'app'
                        and dec.func.attr in ('get', 'post', 'put', 'delete', 'patch')):
                    n += 1
    return n


def metrics_count() -> int:
    import metrics
    return len(metrics.METRICS)


def corpus_count() -> int:
    from rag_corpus import CORPUS
    return len(CORPUS)


# ---------------------------------------------------------------------------
# 文档比对
# ---------------------------------------------------------------------------
def _doc_values(rel: str, pattern: str, kind: str) -> list[int]:
    found = re.findall(pattern, _read(rel))
    if kind == 'count':
        return [len(found)]
    return [int(x) for x in found]


def build_checks() -> list:
    steps = harness_steps()
    return [
        ('pytest 用例数', pytest_count(), [
            (README, r'pytest 单测 \*\*(\d+) 项\*\*', 'num'),
            (README, r'单测 (\d+) 项', 'num'),
            (README, r'pytest 单测 \| (\d+) 项', 'num'),
            (REVIEW, r'(\d+) 个单元测试', 'num'),
            (REVIEW, r'\*\*(\d+) 项（本机实测', 'num'),
            (REVIEW, r'(\d+) 个单测', 'num'),
        ]),
        ('eval_*.py 文件数', eval_file_count(), [
            (README, r'(\d+) 个 `eval_\*\.py` 评估脚本', 'num'),
            (REVIEW, r'(\d+) 个评估脚本', 'num'),
            (REVIEW, r'(\d+) 套评估', 'num'),
        ]),
        ('eval_harness STEPS 步数', steps, [
            ('eval_harness.py', r'共 (\d+) 步', 'num'),
            (README, r'共 (\d+) 步', 'num'),
        ]),
        ('eval_harness 非 pytest 步骤数', steps - 1, [
            ('eval_harness.py', r'pytest \+ (\d+) 个评估', 'num'),
            (README, r'pytest \+ (\d+) 个评估', 'num'),
        ]),
        ('contract_agent.check_rules 规则数', check_rules_count(), [
            (README, r'规则体检（(\d+) 条', 'num'),
            (README, r'(\d+) 条规则体检', 'num'),
            (README, r'(\d+) 条确定性规则', 'num'),
            (REVIEW, r'(\d+) 条确定性规则', 'num'),
        ]),
        ('graph.FinanceState 字段数', finance_state_fields(), [
            (README, r'FinanceState`（(\d+) 个字段）', 'num'),
        ]),
        ('server.py API 端点数', api_endpoints(), [
            (README, r'(?m)^\| (?:GET|POST) \| `', 'count'),
        ]),
        ('metrics.METRICS 条数', metrics_count(), [
            (README, r'(\d+) 个核心指标', 'num'),
            (REVIEW, r'(\d+) 个核心指标', 'num'),
        ]),
        ('rag_corpus.CORPUS 段数', corpus_count(), [
            (README, r'知识语料共 \*\*(\d+) 段\*\*', 'num'),
            (README, r'制度语料（共 (\d+) 段）', 'num'),
            (REVIEW, r'(\d+) 段语料', 'num'),
        ]),
    ]


def main() -> int:
    bad = 0
    for name, actual, specs in build_checks():
        print(f'实测 {name}: {actual}')
        for rel, pattern, kind in specs:
            vals = _doc_values(rel, pattern, kind)
            if not vals:
                bad += 1
                print(f'  [FAIL] {rel} 未找到表述: {pattern}')
                continue
            wrong = [v for v in vals if v != actual]
            if wrong:
                bad += 1
                print(f'  [FAIL] {rel} 数字不一致: 文档={vals} 代码={actual} | {pattern}')
            else:
                print(f'  [PASS] {rel}: {vals}')
    print('\n' + '=' * 56)
    if bad:
        print(f'文档数字自检：{bad} 处不一致')
        return 1
    print('文档数字自检：全部一致')
    return 0


if __name__ == '__main__':
    sys.exit(main())
