# syntax=docker/dockerfile:1
# Build from the repository root with scripts/build-linux-deb.sh, which passes
# ELECTRON_VERSION from jiuwenswarm/channels/desktop/electron/package.json:
# docker build --platform linux/arm64 --build-arg ELECTRON_VERSION=<version> \
#     -f scripts/electron-linux.Dockerfile --output type=local,dest=<dir> .
FROM node:22.16.0-bullseye AS node
FROM ghcr.io/astral-sh/uv:0.12.24 AS uv
FROM debian:buster AS build
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
COPY --from=uv /uv /usr/local/bin/uv
COPY --from=node /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
RUN printf '%s\n' 'deb https://archive.debian.org/debian buster main' \
        'deb https://archive.debian.org/debian-security buster/updates main' > /etc/apt/sources.list && \
    apt-get -o Acquire::Check-Valid-Until=false update && \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        ca-certificates curl git build-essential pkg-config libffi-dev libssl-dev \
        libxml2-dev libxslt1-dev zlib1g-dev libjpeg-dev libpq-dev unzip xz-utils file && \
    ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm && \
    ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx
# The interpreter is independent of the sources, so it stays in a cached layer.
RUN uv python install 3.11
WORKDIR /work
ARG ELECTRON_VERSION
RUN test -n "$ELECTRON_VERSION" || { echo 'Pass --build-arg ELECTRON_VERSION=<version>' >&2; exit 1; }
COPY build/linux-downloads/electron-v${ELECTRON_VERSION}-linux-arm64.zip /work/build-cache/
COPY jiuwenswarm/channels/web/frontend/dist/ /work/build-cache/frontend-dist/
ENV PREBUILT_FRONTEND=/work/build-cache/frontend-dist \
    ELECTRON_ZIP=/work/build-cache/electron-v${ELECTRON_VERSION}-linux-arm64.zip \
    UV_LINK_MODE=copy
COPY pyproject.toml uv.lock setup.py MANIFEST.in LICENSE README.md OPEN_SOURCE_SOFTWARE_NOTICE.md ./
COPY scripts/ scripts/
COPY jiuwenswarm/ jiuwenswarm/
COPY packages/ packages/
COPY sdks/ sdks/
COPY jiuwenbox/ jiuwenbox/
COPY connectors/ connectors/
COPY third_party/ third_party/
ARG DEB_REVISION
ENV DEB_REVISION=$DEB_REVISION
# Any source change reruns this step; the download caches survive it, so a
# rebuild reinstalls Python and npm dependencies without fetching them again.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=cache,target=/root/.npm \
    bash scripts/build-electron-linux.sh

FROM scratch
COPY --from=build /work/dist/*.deb /
