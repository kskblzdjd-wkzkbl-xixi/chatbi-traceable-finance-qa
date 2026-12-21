# CHATBI 服务镜像：FastAPI + 静态前端 + SQLite 状态库（任务/审计/会话检查点）
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

ENV CHATBI_HOST=0.0.0.0
EXPOSE 8000

# 容器健康检查：只用 Python 标准库探活 /api/health（不依赖 curl）；/api/health 内部依赖探活各自 2s 超时
HEALTHCHECK --interval=30s --timeout=15s --start-period=60s --retries=5 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=10)" || exit 1

CMD ["python", "server.py"]
