# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Session-affinity header helpers.

Every model request that has a product-session identity carries an opaque
``x-workswarm-session-id`` header. A gateway with session affinity uses that
header to pin all requests of one conversation to the same deployment. The
header follows the common ``x-<vendor>-session-id`` convention, so gateways
that implement it need no provider-specific code.

The header value is a stable SHA-256 digest of the product-session scope. The
digest matches the ``^[A-Za-z0-9_-]{8,}$`` value rule even when the raw
session id contains characters such as ``:``, and a whole conversation tree
shares one value because the scope comes from the product session, not a
per-agent child session.

A request without a product-session identity is left untouched: a shared
placeholder would pin unrelated conversations to one deployment.
"""

from __future__ import annotations

import hashlib
from collections import OrderedDict
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from agent_gateway.common.model_selection import (
    ResolvedModel,
    ResolvedModelGroup,
)

SESSION_AFFINITY_HEADER = "x-workswarm-session-id"
UNSCOPED_SESSION = "session:unscoped"

_SESSION_AFFINITY_PREFIX = "jiuwenswarm:session:"

# Values this process generated itself, newest last. The raw HTTP transport
# rebuilds headers from the model configuration, so it has to tell a value we
# wrote from one the caller configured explicitly: ours must follow the current
# request scope, the caller's must win.
_AUTO_VALUE_LIMIT = 65536
_AUTO_VALUES: OrderedDict[str, None] = OrderedDict()

# The scope of the agent request currently running in this task. Model
# instances are shared across sessions, so the conversation identity has to be
# read per call instead of being frozen into the model configuration.
_REQUEST_SCOPE: ContextVar[str] = ContextVar(
    "workswarm_session_affinity_scope", default=UNSCOPED_SESSION
)

# Domain-separate this digest from other values derived from the same session
# id, such as provider-specific cache keys.


def resolve_session_scope(session_id: str | None) -> str:
    """Build the stable product-session scope used for the affinity header.

    Args:
        session_id: The product session id, possibly empty.

    Returns:
        ``session:<id>`` or the fixed ``session:unscoped`` fallback.
    """
    normalized = str(session_id or "").strip()
    if not normalized:
        return UNSCOPED_SESSION
    return f"session:{normalized}"


def resolve_owner_session_scope(owner: Any) -> str:
    """Resolve the product-session scope from one adapter-like owner.

    The deep adapter exposes ``_session_affinity_scope``; older and test
    doubles may only expose the OpenCode Go scope helper, which uses the same
    product-session identity. Owners with neither are treated as unscoped.
    """
    for name in ("_session_affinity_scope", "_opencode_go_scope"):
        getter = getattr(owner, name, None)
        if callable(getter):
            return str(getter() or "")
    return UNSCOPED_SESSION


def derive_session_affinity_value(scope: str) -> str:
    """Derive a gateway-compatible opaque value for one session scope.

    Args:
        scope: Stable scope string, for example ``session:<id>``.

    Returns:
        The first 32 lowercase hex characters of the SHA-256 digest.
    """
    digest = hashlib.sha256(
        f"{_SESSION_AFFINITY_PREFIX}{scope}".encode("utf-8")
    ).hexdigest()
    return digest[:32]


def _affinity_header_key(headers: Mapping[str, Any]) -> str | None:
    """Return the key the caller used for the affinity header, if present."""
    for key in headers:
        if str(key).strip().lower() == SESSION_AFFINITY_HEADER:
            return key
    return None


def _remember_auto_value(value: str) -> str:
    _AUTO_VALUES[value] = None
    _AUTO_VALUES.move_to_end(value)
    while len(_AUTO_VALUES) > _AUTO_VALUE_LIMIT:
        _AUTO_VALUES.popitem(last=False)
    return value


def _is_auto_value(value: Any) -> bool:
    return isinstance(value, str) and value in _AUTO_VALUES


def inject_session_affinity_into_headers(
    headers: dict[str, Any],
    scope: str | None = None,
    *,
    replace_auto: bool = False,
) -> dict[str, Any]:
    """Add the affinity header to one already-built header mapping.

    Args:
        headers: Headers for a single model request.
        scope: Scope to use; defaults to the scope bound to the current task.
        replace_auto: Refresh a value this process generated earlier instead of
            keeping it. Transports that rebuild headers from the model
            configuration (and never see request-level headers) need this so a
            model built under one session does not pin a later session. A
            caller-configured header is still preserved, and a request with no
            session drops the stale generated value rather than sending it.

    Returns:
        The same mapping for chaining convenience.
    """
    target_scope = (
        current_session_affinity_scope()
        if scope is None
        else str(scope or "").strip()
    )
    unscoped = not target_scope or target_scope == UNSCOPED_SESSION
    existing_key = _affinity_header_key(headers)
    if (
        replace_auto
        and existing_key is not None
        and _is_auto_value(headers[existing_key])
    ):
        if unscoped:
            del headers[existing_key]
            return headers
        headers[existing_key] = _remember_auto_value(
            derive_session_affinity_value(target_scope)
        )
        return headers
    if unscoped:
        return headers
    if existing_key is None:
        headers[SESSION_AFFINITY_HEADER] = _remember_auto_value(
            derive_session_affinity_value(target_scope)
        )
    return headers


def _merge_affinity_header(container: dict[str, Any], scope: str) -> None:
    custom_headers = container.get("custom_headers")
    if isinstance(custom_headers, Mapping):
        custom_headers = dict(custom_headers)
    else:
        custom_headers = {}
    inject_session_affinity_into_headers(custom_headers, scope)
    container["custom_headers"] = custom_headers


def force_session_affinity_header(
    container: dict[str, Any],
    scope: str | None,
) -> dict[str, Any]:
    """Overwrite the affinity header with the current session's value.

    Team specs can be persisted and rebound to a new product session. A header
    copied from the previous session must be replaced, not preserved.
    """
    normalized_scope = str(scope or "").strip()
    if not normalized_scope or normalized_scope == UNSCOPED_SESSION:
        return container
    custom_headers = container.get("custom_headers")
    if isinstance(custom_headers, Mapping):
        custom_headers = dict(custom_headers)
    else:
        custom_headers = {}
    custom_headers[SESSION_AFFINITY_HEADER] = _remember_auto_value(
        derive_session_affinity_value(normalized_scope)
    )
    container["custom_headers"] = custom_headers
    return container


def current_session_affinity_scope() -> str:
    """Return the product-session scope bound to the current task."""
    return _REQUEST_SCOPE.get()


def push_session_affinity_scope(scope: str | None) -> Any:
    """Set the current task's scope and return a token for :func:`pop`."""
    normalized_scope = str(scope or "").strip() or UNSCOPED_SESSION
    return _REQUEST_SCOPE.set(normalized_scope)


def pop_session_affinity_scope(token: Any) -> None:
    """Restore the scope captured by :func:`push_session_affinity_scope`."""
    try:
        _REQUEST_SCOPE.reset(token)
    except ValueError:
        _REQUEST_SCOPE.set(UNSCOPED_SESSION)


@contextmanager
def bind_session_affinity_scope(scope: str | None) -> Iterator[None]:
    """Bind one agent request's product-session scope to the current task.

    Model instances are shared across sessions, so the scope used for the
    affinity header must follow the running request rather than the model's
    construction time. Requests without a product-session identity keep the
    unscoped default and send no header.

    Args:
        scope: Scope from :func:`resolve_session_scope`, possibly empty.
    """
    normalized_scope = str(scope or "").strip() or UNSCOPED_SESSION
    previous = _REQUEST_SCOPE.get()
    token = _REQUEST_SCOPE.set(normalized_scope)
    try:
        yield
    finally:
        try:
            _REQUEST_SCOPE.reset(token)
        except ValueError:
            # An async generator may be closed from another Context than the
            # one that opened it; tokens are Context-bound. Restore the value
            # the closing Context saw instead of leaking the request scope.
            _REQUEST_SCOPE.set(previous)


def inject_session_affinity_into_request_kwargs(
    request_kwargs: dict[str, Any],
    scope: str | None = None,
) -> dict[str, Any]:
    """Add the affinity header to one model call's request-level headers.

    Request-level headers win over the configuration-level headers inside
    the model client, so a model built before the session was bound (or
    reused by an older session) is corrected on every call.

    Args:
        request_kwargs: Keyword arguments forwarded to the model client.
        scope: Scope to use; defaults to the scope bound by
            :func:`bind_session_affinity_scope`.

    Returns:
        The same mapping for chaining convenience.
    """
    if not isinstance(request_kwargs, dict):
        return request_kwargs
    target_scope = (
        current_session_affinity_scope()
        if scope is None
        else str(scope or "").strip()
    )
    if not target_scope or target_scope == UNSCOPED_SESSION:
        return request_kwargs
    _merge_affinity_header(request_kwargs, target_scope)
    return request_kwargs


def inject_session_affinity_header(
    model_client_config: dict[str, Any],
    scope: str,
) -> dict[str, Any]:
    """Merge the affinity header into one ``model_client_config`` mapping.

    A caller-supplied header of any casing wins and is never duplicated. An
    unscoped session is skipped because a shared placeholder would pin
    unrelated conversations to one deployment.

    Args:
        model_client_config: The model client configuration mapping to update.
        scope: Scope used to derive the header value.

    Returns:
        The same mapping for chaining convenience.
    """
    if not isinstance(model_client_config, dict):
        return model_client_config
    normalized_scope = str(scope or "").strip()
    if not normalized_scope or normalized_scope == UNSCOPED_SESSION:
        return model_client_config
    _merge_affinity_header(model_client_config, normalized_scope)
    return model_client_config


def _inject_into_model(model: ResolvedModel, scope: str) -> ResolvedModel:
    copied = model.model_copy(deep=True)
    client_options = copied.client_options
    if not isinstance(client_options, dict):
        client_options = {}
    inject_session_affinity_header(client_options, scope)
    copied.client_options = client_options
    return copied


def inject_session_affinity_into_selection(
    resolved: Any,
    scope: str,
) -> Any:
    """Return a copy of a resolved model or group with the header injected.

    The input DTO is left untouched so callers can keep reusing the shared
    compiled selection.

    Args:
        resolved: The resolved selection DTO to copy and update.
        scope: Scope used to derive the header value.

    Returns:
        A copied DTO, or the original value when the shape is unknown.
    """
    if isinstance(resolved, ResolvedModelGroup):
        copied = resolved.model_copy(deep=True)
        for route in copied.routes:
            route.model = _inject_into_model(route.model, scope)
        return copied
    if not isinstance(resolved, ResolvedModel):
        return resolved
    return _inject_into_model(resolved, scope)