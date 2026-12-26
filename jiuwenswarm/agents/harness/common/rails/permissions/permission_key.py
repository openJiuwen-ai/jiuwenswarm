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
    "employee_permission_key",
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


def employee_permission_key(session_id: str | None = None) -> str:
    """Return the manager key for a one-shot employee execution rail.

    员工执行 rail（jiuwenmate）与普通会话 rail 都可能携带同一个会话 id，但
    两者的发布/回收生命周期彼此独立：员工装配结束即 ``remove_config``，而
    会话 rail 仍被后续工具判定使用。独立的 ``employee:`` 段保证两边互不
    覆盖、互不注销（否则就是 S4 串写回归的变体）。

    Args:
        session_id: 承载员工执行的会话身份；空值退化为 ``default/employee``。

    Returns:
        ``default/employee`` 或 ``default/employee:<id>``。
    """
    sid = str(session_id or "").strip()
    if not sid:
        return f"{DEFAULT_KEY}/employee"
    return f"{DEFAULT_KEY}/employee:{sid}"
