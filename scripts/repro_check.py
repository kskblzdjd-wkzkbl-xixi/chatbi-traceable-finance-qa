# -*- coding: utf-8 -*-
"""干净环境复现门禁：检查依赖导入 + 跑 pytest + check_docs（不调 LLM / 不连 MySQL）。

用法：
  python scripts/repro_check.py              # 依赖检查 + pytest + check_docs
  python scripts/repro_check.py --with-bench # 额外跑 verify_bench.py（需要 MySQL）
"""
from __future__ import annotations

import argparse
import importlib
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

REQUIRED_MODULES = [
    'fastapi', 'uvicorn', 'pydantic', 'pymysql', 'sqlglot', 'pytest',
    'langchain', 'langchain_core', 'langchain_community', 'langchain_ollama',
    'langchain_openai', 'langgraph', 'qdrant_client', 'faiss',
]


def check_imports() -> bool:
    print(f'Python: {sys.version.split()[0]}')
    missing = []
    for name in REQUIRED_MODULES:
        try:
            importlib.import_module(name)
        except Exception as exc:
            missing.append((name, str(exc)[:120]))
    if missing:
        print('[FAIL] 依赖导入失败：')
        for name, err in missing:
            print(f'  - {name}: {err}')
        print('请先执行：pip install -r requirements-dev.txt（建议 Python 3.11–3.13；'
              'Windows 若 faiss-cpu 安装失败，先升级 pip 或改用 Python 3.11/3.12）')
        return False
    print(f'[PASS] 依赖导入正常（{len(REQUIRED_MODULES)} 个模块）')
    return True


def run_step(name: str, cmd: list[str]) -> bool:
    print(f'\n>>> {name}')
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True,
                          encoding='utf-8', errors='replace')
    tail = [l for l in (proc.stdout or '').splitlines() if l.strip()][-4:]
    for line in tail:
        print('   ', line)
    ok = proc.returncode == 0
    print(f'[{ "PASS" if ok else "FAIL" }] {name}')
    return ok


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--with-bench', action='store_true', help='额外跑 verify_bench.py（需要 MySQL）')
    args = ap.parse_args()

    if not check_imports():
        return 1
    ok = True
    ok &= run_step('pytest（532 项）',
                   [sys.executable, '-m', 'pytest', '-q', '-p', 'no:warnings', '-o', 'addopts='])
    ok &= run_step('check_docs（文档数字自检）', [sys.executable, 'check_docs.py'])
    if args.with_bench:
        ok &= run_step('verify_bench（200 题结构与锚点，需要 MySQL）', [sys.executable, 'verify_bench.py'])
    print('\n复现门禁：' + ('PASS' if ok else 'FAIL'))
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
