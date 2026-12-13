# 与 Mac 上已验证的 Python 小版本一致，使用官方 Debian slim 镜像。
FROM python:3.13.18-slim-bookworm

# 日志实时输出给 Docker，运行时不在源码目录写 pyc。
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

# 先复制依赖清单再安装。以后只改业务代码时，可以复用依赖层。
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && python -m pip check

# 应用容器用专用普通用户运行。
RUN groupadd --gid 10001 appuser \
    && useradd --uid 10001 --gid appuser --create-home appuser

# 三个 FastAPI 入口都在 app 目录中，由 Compose 决定启动哪一个。
COPY --chown=appuser:appuser app ./app

USER appuser

# 约定应用在容器内监听 8000。Mac 上的端口映射由 Compose 指定。
EXPOSE 8000

CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]