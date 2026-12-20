# Multi-stage Dockerfile for ATLAS web API and Vue 3 web workbench.
#
# Build with Docker Compose (recommended):
#   docker compose up -d --build
#
# Optional mirrors / Ketcher 2D editor:
#   USE_CN_MIRROR=1 docker compose up -d --build
#   FETCH_KETCHER=1 docker compose up -d --build

ARG USE_CN_MIRROR=0
ARG PIP_INDEX_URL=""

FROM node:22-alpine AS web-build
ARG USE_CN_MIRROR=0
ARG FETCH_KETCHER=0
ARG KETCHER_DIST_URL=""
ENV NODE_OPTIONS="--max-old-space-size=4096"
WORKDIR /app/web
COPY web/package.json web/package-lock.json* ./
RUN if [ "$USE_CN_MIRROR" = "1" ]; then \
      npm config set registry https://registry.npmmirror.com; \
    fi \
    && npm ci
COPY scripts/fetch-ketcher.sh /app/scripts/fetch-ketcher.sh
RUN if [ "$FETCH_KETCHER" = "1" ]; then \
      if [ "$USE_CN_MIRROR" = "1" ]; then \
        sed -i 's|dl-cdn.alpinelinux.org|mirrors.tuna.tsinghua.edu.cn|g' /etc/apk/repositories; \
      fi \
      && apk add --no-cache curl unzip \
      && KETCHER_DIST_URL="$KETCHER_DIST_URL" sh /app/scripts/fetch-ketcher.sh /tmp/ketcher-vendor; \
    fi
COPY web/ ./
RUN if [ -d /tmp/ketcher-vendor ]; then \
      mkdir -p /app/web/public/vendor \
      && rm -rf /app/web/public/vendor/ketcher \
      && mv /tmp/ketcher-vendor /app/web/public/vendor/ketcher; \
    fi \
    && npm run build

# API image: thin BFF + orchestration (scientific packages live in atlas-sandbox).
FROM python:3.12-slim-bookworm AS api
ARG USE_CN_MIRROR=0
ARG PIP_INDEX_URL=""
WORKDIR /app
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN set -eux; \
    if [ "$USE_CN_MIRROR" = "1" ] && [ -f /etc/apt/sources.list.d/debian.sources ]; then \
      sed -i 's|deb.debian.org|mirrors.tuna.tsinghua.edu.cn|g; s|security.debian.org|mirrors.tuna.tsinghua.edu.cn|g' \
        /etc/apt/sources.list.d/debian.sources; \
    fi; \
    apt-get -o Acquire::Retries=3 -o Acquire::http::Timeout=15 update \
    && apt-get -o Acquire::Retries=3 -o Acquire::http::Timeout=15 install -y --no-install-recommends curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Dependency manifest layer — survives everyday core/apps edits.
COPY pyproject.toml README.md LICENSE ./
RUN mkdir -p core apps \
    && touch core/__init__.py apps/__init__.py

RUN set -eux; \
    INDEX_URL="$PIP_INDEX_URL"; \
    if [ -z "$INDEX_URL" ] && [ "$USE_CN_MIRROR" = "1" ]; then \
      INDEX_URL="https://pypi.tuna.tsinghua.edu.cn/simple"; \
    fi; \
    if [ -n "$INDEX_URL" ]; then \
      export PIP_INDEX_URL="$INDEX_URL"; \
    fi; \
    pip install --no-cache-dir \
      "setuptools>=68" "wheel" "hatchling" "editables" \
      -e ".[web-api,postgres,mcp]"

# Application code layer.
COPY core/ core/
COPY apps/ apps/
COPY config/ config/
COPY contracts/ contracts/
COPY plugins/official-connectors/ plugins/official-connectors/
COPY scripts/ensure_admin.py scripts/ensure_admin.py
COPY scripts/reencrypt_secrets.py scripts/reencrypt_secrets.py
COPY deploy/docker-entrypoint.sh /entrypoint.sh

RUN pip install --no-cache-dir --no-deps --no-build-isolation -e . \
    && chmod +x /entrypoint.sh

ENV ATLAS_LOAD_DOTENV=0 \
    ATLAS_DATABASE_URL=sqlite+aiosqlite:////app/data/atlas.db \
    ATLAS_STORAGE_ROOT=/app/data/workspace \
    FORWARDED_ALLOW_IPS="127.0.0.1,::1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"

VOLUME ["/app/data"]
EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --retries=5 \
    CMD curl -fsS http://127.0.0.1:8000/api/health || exit 1

ENTRYPOINT ["/entrypoint.sh"]
CMD ["python", "-m", "uvicorn", "apps.web_api.app_factory:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]

FROM nginx:1.27-alpine AS web
COPY deploy/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=web-build /app/web/dist /usr/share/nginx/html
EXPOSE 80
