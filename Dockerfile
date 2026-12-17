# syntax=docker/dockerfile:1
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

RUN groupadd --system --gid 10001 lgd \
    && useradd --system --uid 10001 --gid lgd --no-create-home --shell /usr/sbin/nologin lgd

# 先装依赖，源码改动时可复用这一层缓存
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt

# 只复制运行所需文件；.dockerignore 负责挡住本机依赖、仓库历史与运行期记录
COPY main.py mcp_server.py models.py norms.py ./
COPY static ./static

RUN mkdir -p records && chown -R lgd:lgd /app

USER lgd

EXPOSE 8787
VOLUME ["/app/records"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import json, urllib.request; d=json.load(urllib.request.urlopen('http://127.0.0.1:8787/mcp/health', timeout=3)); raise SystemExit(0 if d.get('mounted') else 1)"]

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8787"]
