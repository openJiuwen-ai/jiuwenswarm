# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Verify modules that installed Gateway extension packages import at runtime."""

import logging
import sys
from importlib import import_module

# Installed packages are executed from their own directory, outside the frozen
# entry point's import graph, so PyInstaller cannot discover these imports.
PLUGIN_ONLY_MODULES = (
    "agent_gateway.extensions_v2.webui.ops",
)

# In-repo modules that are equally invisible to the frozen import graph:
# lazily imported by path-loaded extensions through PEP 420 namespace packages
# with no static reference anywhere in the source tree.
LAZY_NAMESPACE_MODULES = (
    # Lazily imported by the rea_setup extension's bind_web_channel;
    # jiuwenswarm.gateway is a namespace package invisible to the frozen graph.
    "jiuwenswarm.gateway.channel_manager.web.rea_setup_handlers",
)

# Every module the frozen bundle check must import successfully.
VERIFIED_MODULES = PLUGIN_ONLY_MODULES + LAZY_NAMESPACE_MODULES


def verify_gateway_extensions_bundle() -> None:
    """Fail if a plugin-only Gateway module was not frozen."""
    if not getattr(sys, "frozen", False):
        raise RuntimeError("Gateway extensions verification must run inside the frozen executable")
    for module_name in VERIFIED_MODULES:
        import_module(module_name)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    verify_gateway_extensions_bundle()
    logging.getLogger(__name__).info("Gateway extensions frozen bundle verification passed")
