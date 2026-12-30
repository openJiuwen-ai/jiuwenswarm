# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get -o Acquire::Retries=3 update \
    && apt-get -o Acquire::Retries=3 install -y --no-install-recommends git build-essential ca-certificates libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir uv==0.12.0
# Keep guest mappings canonical under Docker's arm64 QEMU; ignored on native amd64.
ENV PYTHONUNBUFFERED=1 UV_LINK_MODE=copy QEMU_GUEST_BASE=0x800000000000
# runner.sh passes the digest of this file, which evidence records and CI compares.
ARG UT_DOCKERFILE_SHA256
ENV UT_DOCKERFILE_SHA256=${UT_DOCKERFILE_SHA256}
WORKDIR /workspace
