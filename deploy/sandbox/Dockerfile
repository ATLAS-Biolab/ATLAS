# ATLAS CPU research sandbox image (Python 3.13 + Node.js 22).
#
# Built from official upstream images and PyPI packages locked in
# `deploy/sandbox/requirements.lock` (single source of truth:
# `config/runtime-python-packages.yaml`), with the official Node.js 22 binary
# included so Feishu / ima connector scripts can run inside isolated containers.
# Runs as non-root UID/GID 10001 with headless Matplotlib (Agg).

FROM node:22-bookworm-slim AS node-bin

FROM python:3.13-slim-bookworm

ARG USE_CN_MIRROR=0
ARG PIP_INDEX_URL=""

LABEL org.opencontainers.image.title="atlas-sandbox" \
      org.opencontainers.image.description="ATLAS CPU research sandbox (Python + Node.js)"

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MPLBACKEND=Agg \
    MATPLOTLIBRC=/etc/matplotlib/matplotlibrc \
    MPLCONFIGDIR=/tmp/mpl \
    XDG_CACHE_HOME=/tmp/xdg-cache

RUN set -eux; \
    if [ "$USE_CN_MIRROR" = "1" ] && [ -f /etc/apt/sources.list.d/debian.sources ]; then \
      sed -i 's|deb.debian.org|mirrors.tuna.tsinghua.edu.cn|g; s|security.debian.org|mirrors.tuna.tsinghua.edu.cn|g' \
        /etc/apt/sources.list.d/debian.sources; \
    fi; \
    apt-get -o Acquire::Retries=3 -o Acquire::http::Timeout=15 update \
    && apt-get -o Acquire::Retries=3 -o Acquire::http::Timeout=15 install -y --no-install-recommends libgomp1 libstdc++6 libatomic1 ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 atlas \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin atlas \
    && mkdir -p /opt/atlas/bin /etc/matplotlib /workspace /data /public /shared /skills /opt/atlas-conda/envs /opt/atlas-conda/pkgs \
    && chown 10001:10001 /workspace /data

COPY --from=node-bin /usr/local/bin/node /usr/local/bin/node
RUN chmod 0755 /usr/local/bin/node && node --version

COPY deploy/sandbox/requirements.lock /tmp/requirements.lock
RUN set -eux; \
    INDEX_URL="$PIP_INDEX_URL"; \
    if [ -z "$INDEX_URL" ] && [ "$USE_CN_MIRROR" = "1" ]; then \
      INDEX_URL="https://pypi.tuna.tsinghua.edu.cn/simple"; \
    fi; \
    if [ -n "$INDEX_URL" ]; then \
      pip install --no-cache-dir --no-deps --only-binary=:all: -i "$INDEX_URL" -r /tmp/requirements.lock; \
    else \
      pip install --no-cache-dir --no-deps --only-binary=:all: -r /tmp/requirements.lock; \
    fi; \
    rm -f /tmp/requirements.lock

COPY deploy/sandbox/atlas_fs.py /opt/atlas/bin/atlas_fs.py
COPY deploy/sandbox/matplotlibrc /etc/matplotlib/matplotlibrc
RUN chmod 0755 /opt/atlas/bin/atlas_fs.py \
    && chmod 0644 /etc/matplotlib/matplotlibrc \
    && ln -sf /usr/local/bin/python3 /usr/local/bin/python

USER 10001:10001
WORKDIR /workspace
