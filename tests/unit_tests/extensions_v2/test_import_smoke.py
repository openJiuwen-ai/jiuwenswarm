# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Smoke-test the package initializers and core import paths of Extensions V2."""

from __future__ import annotations

MODULE_NAMES = (
    "jiuwenswarm.extensions_v2",
    "jiuwenswarm.extensions_v2.assembly",
    "jiuwenswarm.extensions_v2.bootstrap",
    "jiuwenswarm.extensions_v2.compat",
    "jiuwenswarm.extensions_v2.event_handlers",
    "jiuwenswarm.extensions_v2.event_types",
    "jiuwenswarm.extensions_v2.handler_ops",
    "jiuwenswarm.extensions_v2.management",
    "jiuwenswarm.extensions_v2.session_authorization",
    "jiuwenswarm.extensions_v2.session_compaction",
    "jiuwenswarm.runtime.session",
)


def test_extension_package_imports() -> None:
    for name in MODULE_NAMES:
        __import__(name)
