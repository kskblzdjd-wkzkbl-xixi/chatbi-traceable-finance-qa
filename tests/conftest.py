# -*- coding: utf-8 -*-
# pytest 公共配置：固定工作目录（graph.py 用相对路径加载 rag_index）、隔离状态库
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)
for _p in (str(ROOT), str(ROOT / 'evals')):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# 测试用独立 SQLite 状态库，不污染开发库
os.environ.setdefault('CHATBI_STATE_DB', os.path.join(tempfile.gettempdir(), 'chatbi_test_state.sqlite'))

import pytest  # noqa: E402
import settings  # noqa: E402


@pytest.fixture(autouse=True)
def _disable_live_multi_agent_by_default(monkeypatch):
    """本地 .env 可能开启 CHATBI_MULTI_AGENT=1；单测默认关闭真实多 Agent 外呼，
    需要验证多 Agent 入队的用例会自行 monkeypatch 开启。"""
    monkeypatch.setattr(settings, 'MULTI_AGENT_ENABLED', False)
