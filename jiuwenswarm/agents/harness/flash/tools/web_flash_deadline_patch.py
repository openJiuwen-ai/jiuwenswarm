"""Let agent-core's argument-timeout resolver see web_flash's nested ``fetch`` timeout.

``web_flash`` accepts its fetch timeout either nested or flattened:
``{"fetch": {"url": ..., "timeout_seconds": 600}}`` and
``{"url": ..., "timeout_seconds": 600}`` are the same call to the tool
(``normalize_web_action``: nested wins, flattened shortcuts fill gaps).

agent-core's ``AbilityManager._timeout_seconds_from_args`` reads only
*top-level* timeout keys. The nested declaration is invisible to it, so the
outer tool-call deadline falls back to ``DEFAULT_TOOL_CALL_TIMEOUT`` (300s)
and kills a long fetch before the tool's own timeout fires. The log then
claims "the arguments declared no timeout", which misleads the model into
retrying with the same arguments.

Flash mode calls ``web_flash`` directly (the card is eager), so the deadline
is resolved inside agent-core's ``AbilityManager`` - no jiuwenswarm rail sits
between the model's arguments and that resolver. This module therefore wraps
``_timeout_seconds_from_args`` itself (same upstream-patch pattern as
``common/mcp_call_timeout_patch``): for ``web_flash`` only, the nested
declaration is projected onto a shallow copy before the original function
reads it. Both callers - ``_resolve_call_timeout_for_args`` (the deadline) and
``_describe_timeout_layer`` (the timeout message) - go through this function,
so one wrap fixes both. The arguments handed to the tool are never touched.

Contract sources:
- nested / flattened semantics: ``agents/harness/flash/tools/web_flash.py``
  ``normalize_web_action``
- key order (ms > seconds > bare) and the ``min(declared, 3600) + grace``
  deadline: agent-core ``openjiuwen/core.single_agent.ability_manager``
"""

from __future__ import annotations

import functools
import inspect
import math
from collections.abc import Callable
from typing import Any

from jiuwenswarm.common.utils import logger

WEB_FLASH_TOOL_NAME = "web_flash"
_WEB_FLASH_NESTED_TIMEOUT_ACTION = "fetch"
# Monkey-patching an upstream private hook is the point of this module; the
# name lives in one place and is set through setattr (G.CLS.11).
_RESOLVER_ATTR = "_timeout_seconds_from_args"
# Same order agent-core reads them in: ms keys first, then seconds keys.
TIMEOUT_ARG_KEYS = (
    "timeout_ms",
    "timeoutMs",
    "timeout_seconds",
    "timeout_sec",
    "timeout",
)

_PATCH_FLAG = "_jws_web_flash_nested_timeout"

__all__ = [
    "TIMEOUT_ARG_KEYS",
    "WEB_FLASH_TOOL_NAME",
    "apply_web_flash_deadline_patch",
    "project_web_flash_nested_timeout",
    "remove_web_flash_deadline_patch",
]


def _is_valid_timeout(raw: Any) -> bool:
    """True for a positive, finite number or numeric string (``bool`` excluded)."""
    # bool is an int subclass; ``True`` must not become 1 second.
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        return False
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError):
        return False
    return math.isfinite(value) and value > 0


def project_web_flash_nested_timeout(tool_name: Any, arguments: Any) -> Any:
    """Return the arguments agent-core's timeout resolver should see.

    Only ``web_flash`` is affected. When its nested ``fetch`` object carries a
    usable timeout key (first hit in agent-core's ms > seconds > bare order),
    a shallow copy is returned with that value lifted to the top level under
    the same key. Every top-level timeout key is dropped from the copy first:
    agent-core reads ms keys before seconds keys, so a stale top-level
    ``timeout_ms`` would otherwise shadow the nested declaration.

    In every other case the input is returned unchanged and agent-core reads
    the top-level keys itself (flattened declarations keep working as before).
    """
    if (
        not isinstance(tool_name, str)
        or tool_name.strip().lower() != WEB_FLASH_TOOL_NAME
    ):
        return arguments
    if not isinstance(arguments, dict):
        return arguments
    action = arguments.get(_WEB_FLASH_NESTED_TIMEOUT_ACTION)
    if not isinstance(action, dict):
        return arguments
    for key in TIMEOUT_ARG_KEYS:
        raw = action.get(key)
        if not _is_valid_timeout(raw):
            continue
        without_timeout = {
            k: v for k, v in arguments.items() if k not in TIMEOUT_ARG_KEYS
        }
        return {**without_timeout, key: raw}
    return arguments


def apply_web_flash_deadline_patch() -> bool:
    """Install the resolver wrap once per process.

    Returns ``True`` when the wrap is (or already was) installed. When the
    runtime has no ``AbilityManager._timeout_seconds_from_args``, or that
    function does not accept a ``tool_name`` parameter (agent-core before
    83d128a5f) or only accepts it by keyword, the patch is skipped and
    ``False`` is returned: the class is left untouched, behaviour stays at the
    status quo (300s outer deadline) and startup is never blocked. The
    signature check matters: the wrap forwards ``tool_name`` by position to
    the original, so installing it on such a runtime would raise
    ``TypeError`` on *every* tool call. Skips are logged (debug) because the
    300s truncation silently remains in that case.
    """
    try:
        from openjiuwen.core.single_agent.ability_manager import AbilityManager
    except ImportError:
        logger.debug(
            "[web-flash-deadline] agent-core AbilityManager unavailable, patch skipped"
        )
        return False
    original = getattr(AbilityManager, _RESOLVER_ATTR, None)
    if original is None:
        logger.debug(
            "[web-flash-deadline] AbilityManager.%s missing, patch skipped",
            _RESOLVER_ATTR,
        )
        return False
    if getattr(original, _PATCH_FLAG, False):
        return True
    accepts_tool_name, signature = _inspect_tool_name(original)
    if not accepts_tool_name:
        logger.debug(
            "[web-flash-deadline] AbilityManager.%s signature %s cannot take a positional "
            "tool_name, patch skipped (nested web_flash timeouts stay capped at the default)",
            _RESOLVER_ATTR,
            signature,
        )
        return False

    @functools.wraps(original)
    def _timeout_seconds_from_args(tool_args: Any, tool_name: str = "") -> float | None:
        return original(
            project_web_flash_nested_timeout(tool_name, tool_args), tool_name
        )

    setattr(_timeout_seconds_from_args, _PATCH_FLAG, True)
    setattr(AbilityManager, _RESOLVER_ATTR, staticmethod(_timeout_seconds_from_args))
    return True


def _inspect_tool_name(func: Callable[..., Any]) -> tuple[bool, str]:
    """Report whether ``func`` can be called as ``func(tool_args, tool_name)``.

    Only positional forms count: the wrap forwards ``tool_name`` by position,
    so a keyword-only ``tool_name`` must be rejected rather than installed.

    Returns ``(accepts, signature_text)``. The signature is inspected exactly
    once here: a callable without an introspectable signature is rejected and
    described by its ``repr``, so the caller can log the skip without ever
    re-evaluating ``inspect.signature`` (which would raise again).
    """
    try:
        signature = inspect.signature(func)
    except (TypeError, ValueError):  # builtins / C-callables without a signature
        return False, f"<no signature available: {func!r}>"
    parameters = signature.parameters
    for name, parameter in parameters.items():
        if name == "tool_name" and parameter.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        ):
            return True, str(signature)
    return False, str(signature)


def remove_web_flash_deadline_patch() -> None:
    """Undo the wrap (test isolation only); never raises if not installed."""
    try:
        from openjiuwen.core.single_agent.ability_manager import AbilityManager
    except ImportError:
        return
    # Restore exactly what the installed wrap replaced (its ``__wrapped__``).
    # Reading the original back from the module global would instead restore
    # whatever function happened to be on the class when the wrap was applied,
    # which may since have been superseded.
    current = getattr(AbilityManager, _RESOLVER_ATTR, None)
    if current is None or not getattr(current, _PATCH_FLAG, False):
        return
    setattr(AbilityManager, _RESOLVER_ATTR, staticmethod(current.__wrapped__))
