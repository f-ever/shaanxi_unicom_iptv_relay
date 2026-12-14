# 多阶段构建：先用 PyInstaller 打出自带 Python 运行时的二进制，
# 再只把二进制复制进精简镜像 —— 运行层不需要安装 Python。

# ---- 构建阶段 ----
# 构建层与运行层必须同为 Debian 12（bookworm，glibc 2.36）：
# 若构建层用更新的基础镜像（如 python:3.14-slim 默认基于 trixie/glibc 2.41），
# 产出的 libpython 会要求 GLIBC_2.38+，在 bookworm 运行层直接加载失败。
FROM python:3.14-slim-bookworm AS build

WORKDIR /src
ENV DEBIAN_FRONTEND=noninteractive \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# PyInstaller 在 Linux 上需要 objdump 分析二进制依赖（binutils 提供）
RUN apt-get update \
    && apt-get install -y --no-install-recommends binutils \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt requirements-build.txt ./
RUN pip install -r requirements.txt -r requirements-build.txt

COPY app ./app
COPY run.py build.py ./
RUN python build.py

# ---- 运行阶段 ----
FROM debian:bookworm-slim

# 非交互安装，并让 tzdata 直接按此时区配置
ENV DEBIAN_FRONTEND=noninteractive \
    TZ=Asia/Shanghai

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates curl tzdata \
        libssl3 zlib1g libsqlite3-0 libffi8 \
    && rm -rf /var/lib/apt/lists/*

ENV LANG=C.UTF-8 \
    PORT=23456 \
    IPTV_DB=/data/iptv.db

WORKDIR /app
COPY --from=build /src/dist/iptv-relay/ /app/

VOLUME ["/data"]
EXPOSE 23456

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -fsS "http://127.0.0.1:${PORT}/healthz" || exit 1

ENTRYPOINT ["/app/iptv-relay"]
