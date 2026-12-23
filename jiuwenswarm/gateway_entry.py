# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

"""Standalone ``jiuwenswarm-gateway`` entry point.

Thin wrapper around ``agent_gateway.app_gateway`` that keeps the existing
Gateway startup semantics but injects a resolved download-token secret when
the on-disk file holds an ``sg://`` vault reference.
"""

from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)


def main() -> None:
    from agent_gateway.dotenv_early import parse_dotenv_early

    parse_dotenv_early()

    try:
        from jiuwenswarm.common.file_download_token import inject_file_download_secret_env

        inject_file_download_secret_env(os.environ)
    except Exception:  # noqa: BLE001 - never block Gateway startup
        logger.warning("failed to resolve file download secret for gateway", exc_info=True)

    from agent_gateway.app_gateway import main as gateway_main

    gateway_main()


if __name__ == "__main__":
    main()
