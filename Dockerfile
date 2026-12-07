# syntax=docker/dockerfile:1
FROM node:22-bookworm-slim AS node
FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    LCT_BIND_HOST=0.0.0.0 \
    LCT_PORT=18889 \
    LCT_DATA_DIR=/app/data \
    LCT_NO_BROWSER=1 \
    LCT_HOST_MODE=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends chromium ffmpeg fonts-noto-cjk postgresql-client \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 workbench \
    && useradd --uid 10001 --gid 10001 --create-home workbench \
    && install -d -o workbench -g workbench /app/data

COPY --from=node /usr/local/bin/node /usr/local/bin/node
RUN python -m pip install --no-cache-dir 'psycopg[binary]>=3.2,<4' 'Pillow>=11,<13'

WORKDIR /app
COPY server.py ./
COPY core/ core/
COPY collector/ collector/
COPY web/ web/
COPY tools/ tools/

USER workbench
EXPOSE 18889
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ['LCT_PORT'] + '/', timeout=3).close()"]
CMD ["python", "server.py"]
