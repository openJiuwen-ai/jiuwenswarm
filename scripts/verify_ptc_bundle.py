# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Verify that a frozen desktop build contains a loadable PTC native module."""

from __future__ import annotations

import importlib
import logging
from pathlib import Path
import sys


LOGGER = logging.getLogger(__name__)


def verify_ptc_bundle() -> Path:
    """Import and instantiate the bundled PTC extension inside the frozen app."""
    if not getattr(sys, "frozen", False):
        raise RuntimeError("PTC bundle verification must run inside the frozen executable")

    bundle_root = getattr(sys, "_MEIPASS", None)
    if not bundle_root:
        raise RuntimeError("Frozen PTC bundle root is unavailable")

    try:
        module = importlib.import_module("jiuwenswarm_ptc_v8")
        native_module = importlib.import_module("jiuwenswarm_ptc_v8.jiuwenswarm_ptc_v8")
    except Exception as exc:  # noqa: BLE001 - report the frozen import failure clearly
        raise RuntimeError("Bundled jiuwenswarm_ptc_v8 could not be imported") from exc

    origin = Path(getattr(native_module, "__file__", ""))
    if not origin.is_file():
        raise RuntimeError(f"Bundled PTC native extension is missing: {origin}")

    session = module.NativeV8Session(memory_limit_mb=16, oom_headroom_mb=4)
    close = getattr(session, "close", None)
    try:
        if not callable(getattr(session, "start", None)) or not callable(close):
            raise RuntimeError("Bundled PTC native extension has an incompatible API")
    finally:
        if callable(close):
            close()
    return origin


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    native_path = verify_ptc_bundle()
    LOGGER.info("PTC native frozen bundle verification passed: %s", native_path)
