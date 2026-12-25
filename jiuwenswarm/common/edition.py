# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.
"""Product edition detection, safe to import during early startup."""

from __future__ import annotations

import os
from collections.abc import Callable

_TENANT_KEY_PROVIDER: dict[str, Callable[[], str | None] | None] = {"getter": None}


def is_enterprise() -> bool:
    """Return whether JIUWENSWARM_EDITION selects the enterprise edition."""
    return os.getenv("JIUWENSWARM_EDITION", "").strip().lower() == "enterprise"


def register_tenant_key_provider(
    getter: Callable[[], str | None] | None,
) -> None:
    """Register a callback returning the active request-scoped tenant key."""
    _TENANT_KEY_PROVIDER["getter"] = getter


def current_tenant_key() -> str | None:
    """Return the active enterprise tenant key if a provider is registered."""
    getter = _TENANT_KEY_PROVIDER["getter"]
    if getter is None:
        return None
    return getter()
