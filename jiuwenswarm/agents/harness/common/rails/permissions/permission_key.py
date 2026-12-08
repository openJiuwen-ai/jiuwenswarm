# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Resolve the permission-manager key for a swarm rail (multi-session isolation).

The manager addresses configs by opaque key; one process hosts many concurrent
session rails whose effective policies differ, so each rail publishes under its
own key. Key derivation follows ``openjiuwen.harness.security.permission_key``
segment style (``name:value`` joined by ``/``): the identity portion mirrors the
dev-stable ``resolve_permission_key`` usage (``default`` for the personal
edition), and a live session appends a ``session:<id>`` segment so concurrent
sessions never share a registration (a shared key would let one session's
``update_config`` overwrite another's and one session's ``remove_config`` clear
another's — the S4 regression this file prevents).
"""

from __future__ import annotations

from openjiuwen.harness.security.permission_key import DEFAULT_KEY

__all__ = [
    "DEFAULT_KEY",
    "session_permission_key",
]


def session_permission_key(session_id: str | None = None) -> str:
    """Return the manager key for a rail bound to ``session_id``.

    Args:
        session_id: Live session identity; blank/None yields the identity-only
            key (``default``), used by rails without a session (root router).

    Returns:
        ``default`` without a session, ``default/session:<id>`` with one.
    """
    sid = str(session_id or "").strip()
    if not sid:
        return DEFAULT_KEY
    return f"{DEFAULT_KEY}/session:{sid}"
