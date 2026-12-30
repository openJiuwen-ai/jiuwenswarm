# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared loader for the enterprise ``AGENT_EXTRA_TOOLS`` extension tools.

Both the single-agent adapter (``JiuWenSwarmDeepAdapter``) and the team-mode
``swarm.agent_extra_tools`` provider read extra tools through this module so
the two modes load the same modules, under the same process-level cache.

Env format (semicolon-separated module paths)::

    AGENT_EXTRA_TOOLS=path.to.module1;path.to.module2

Each module must expose a ``register_tools()`` function returning a Tool
instance or a list of them. Only honored under the enterprise edition.

Results are cached per module for the process lifetime: session-scoped adapters
and per-member team builds would otherwise call a factory that returns fresh
instances on every build, leaking a new stateless registration each time.
Failures are not cached, so a transient failure retries on the next build.
"""

from __future__ import annotations

import importlib
import logging
import os
import threading
from typing import Any

logger = logging.getLogger(__name__)

# Process-level cache keyed by module path. The lock spans cache lookup,
# import and factory call: concurrent builds must not race past a
# not-yet-written cache entry and invoke register_tools() twice.
EXTRA_TOOLS_CACHE: dict[str, list[Any]] = {}
EXTRA_TOOLS_CACHE_LOCK = threading.Lock()


def load_extra_tools_from_env() -> list[Any]:
    """Return the ``AGENT_EXTRA_TOOLS`` tool instances (enterprise only).

    Missing/blank env or non-enterprise edition returns ``[]``. One module
    without ``register_tools()`` or whose factory raises is logged and skipped
    without blocking the remaining modules.
    """
    from jiuwenswarm.enterprise import is_enterprise

    if not is_enterprise():
        return []
    env_value = os.getenv("AGENT_EXTRA_TOOLS", "").strip()
    if not env_value:
        return []

    extra_tools: list[Any] = []
    for module_path in [p.strip() for p in env_value.split(";") if p.strip()]:
        try:
            with EXTRA_TOOLS_CACHE_LOCK:
                cached = EXTRA_TOOLS_CACHE.get(module_path)
                if cached is None:
                    mod = importlib.import_module(module_path)
                    register_fn = getattr(mod, "register_tools", None)
                    if register_fn is None:
                        logger.warning(
                            "[extra_tools_env] Extra tool module '%s' has no register_tools(), skipping",
                            module_path,
                        )
                        continue
                    tools = register_fn()
                    if tools and not isinstance(tools, list):
                        tools = [tools]
                    cached = tools or []
                    EXTRA_TOOLS_CACHE[module_path] = cached
                    logger.info(
                        "[extra_tools_env] Loaded %d tool(s) from '%s'",
                        len(cached),
                        module_path,
                    )
            extra_tools.extend(cached)
        except Exception as exc:  # noqa: BLE001 — one bad module must not block the rest
            logger.warning(
                "[extra_tools_env] Failed to load extra tools from '%s': %s",
                module_path,
                exc,
            )
    return extra_tools


__all__ = [
    "EXTRA_TOOLS_CACHE",
    "EXTRA_TOOLS_CACHE_LOCK",
    "load_extra_tools_from_env",
]
