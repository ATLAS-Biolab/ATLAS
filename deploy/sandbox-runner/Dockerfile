# Thin sandbox sidecar: HTTP scheduler + static Docker CLI.
# Only this service mounts /var/run/docker.sock; web_api never touches Docker directly.

ARG USE_CN_MIRROR=0
ARG PIP_INDEX_URL=""
ARG DOCKER_STATIC_VERSION=27.5.1

FROM python:3.12-slim-bookworm

ARG USE_CN_MIRROR=0
ARG PIP_INDEX_URL=""
ARG DOCKER_STATIC_VERSION=27.5.1
ARG TARGETARCH
WORKDIR /app

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN set -eux; \
    case "${TARGETARCH:-amd64}" in \
      amd64) DOCKER_ARCH=x86_64 ;; \
      arm64) DOCKER_ARCH=aarch64 ;; \
      *) echo "unsupported TARGETARCH=${TARGETARCH}" >&2; exit 1 ;; \
    esac; \
    if [ "$USE_CN_MIRROR" = "1" ] && [ -f /etc/apt/sources.list.d/debian.sources ]; then \
      sed -i 's|deb.debian.org|mirrors.tuna.tsinghua.edu.cn|g; s|security.debian.org|mirrors.tuna.tsinghua.edu.cn|g' \
        /etc/apt/sources.list.d/debian.sources; \
    fi; \
    apt-get -o Acquire::Retries=3 -o Acquire::http::Timeout=15 update \
    && apt-get -o Acquire::Retries=3 -o Acquire::http::Timeout=15 install -y --no-install-recommends curl ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && if [ "$USE_CN_MIRROR" = "1" ]; then \
      curl -fsSL \
        "https://mirrors.tuna.tsinghua.edu.cn/docker-ce/linux/static/stable/${DOCKER_ARCH}/docker-${DOCKER_STATIC_VERSION}.tgz" \
        -o /tmp/docker.tgz; \
    else \
      curl -fsSL \
        "https://download.docker.com/linux/static/stable/${DOCKER_ARCH}/docker-${DOCKER_STATIC_VERSION}.tgz" \
        -o /tmp/docker.tgz; \
    fi \
    && tar -xzf /tmp/docker.tgz -C /tmp \
    && install -m 0755 /tmp/docker/docker /usr/local/bin/docker \
    && rm -rf /tmp/docker /tmp/docker.tgz \
    && docker --version

COPY pyproject.toml README.md LICENSE ./
RUN mkdir -p core apps/sandbox_runner apps/egress_proxy \
    && touch core/__init__.py apps/__init__.py apps/sandbox_runner/__init__.py apps/egress_proxy/__init__.py \
    && groupadd --gid 10001 atlas \
    && useradd --uid 10001 --gid atlas --no-create-home --shell /usr/sbin/nologin atlas

RUN set -eux; \
    INDEX_URL="$PIP_INDEX_URL"; \
    if [ -z "$INDEX_URL" ] && [ "$USE_CN_MIRROR" = "1" ]; then \
      INDEX_URL="https://pypi.tuna.tsinghua.edu.cn/simple"; \
    fi; \
    if [ -n "$INDEX_URL" ]; then \
      export PIP_INDEX_URL="$INDEX_URL"; \
    fi; \
    pip install --no-cache-dir \
      "hatchling" "editables" \
      "fastapi>=0.115,<0.142" \
      "uvicorn[standard]>=0.32" \
      "httpx>=0.28.1" \
      "pyyaml>=6.0" \
      "cryptography>=49.0.0" \
      "h11>=0.16.0"; \
    pip install --no-cache-dir --no-deps --no-build-isolation -e .

COPY core/ core/
COPY contracts/plugins/ contracts/plugins/
COPY apps/sandbox_runner/ apps/sandbox_runner/
COPY apps/egress_proxy/ apps/egress_proxy/
COPY config/atlas.default.yaml config/atlas.default.yaml

EXPOSE 8010

HEALTHCHECK --interval=15s --timeout=5s --retries=5 \
    CMD curl -fsS http://127.0.0.1:8010/health || exit 1

CMD ["python", "-m", "uvicorn", "apps.sandbox_runner.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8010"]
