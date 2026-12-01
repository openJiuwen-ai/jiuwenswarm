# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Ephemeral HTTP credentials for enterprise Agent Memory requests."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext


MEMORY_KEY_HEADER = "x-memory-token"


@dataclass(slots=True)
class _MemoryCredential:
    key: str | None = field(repr=False)
    subject: tuple[str, str]


_credential: ContextVar[_MemoryCredential | None] = ContextVar("memory_request_credential", default=None)


def current_memory_subject() -> tuple[str, str] | None:
    """Return the explicit routing subject accompanying the active request key."""
    credential = _credential.get()
    return credential.subject if credential is not None and credential.key else None


def _bound_subject() -> tuple[str, str]:
    group, _, user = TenantContext.current_triple()
    return group, user


def current_memory_key() -> str | None:
    """Return the key while its originating request is active."""
    credential = _credential.get()
    if credential is None or credential.subject != _bound_subject() or not all(credential.subject):
        return None
    return credential.key


@contextmanager
def bind_memory_key(key: str | None, *, subject: tuple[str, str] | None = None) -> Iterator[None]:
    """Bind a key and invalidate inherited task contexts when the request ends."""
    credential = _MemoryCredential(key, subject if subject is not None else _bound_subject())
    token = _credential.set(credential)
    try:
        yield
    finally:
        credential.key = None
        _credential.reset(token)


def memory_http_text(message_id: str, **params: object) -> str:
    """Render a safe Agent Memory error using this Work request's preferred language."""
    from jiuwenswarm.common.i18n import t
    from jiuwenswarm.enterprise.config.preferred_language import resolve_preferred_language

    return t(message_id, language=resolve_preferred_language(), **params)
