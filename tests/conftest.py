# -*- coding: utf-8 -*-
# pytest 公共配置：固定工作目录（graph.py 用相对路径加载 rag_index）、隔离状态库
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 测试用独立 SQLite 状态库，不污染开发库
os.environ.setdefault('CHATBI_STATE_DB', os.path.join(tempfile.gettempdir(), 'chatbi_test_state.sqlite'))
