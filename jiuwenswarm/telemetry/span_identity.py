# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Span-level identity attributes for the APM trace reflux pipeline.

Reflux quality gaps this closes (problems 1/4/9): the APM backend keeps only a
whitelist of Resource attributes (host.name / instance.name / host.ip) and drops
the rest, so ``claw_version`` and ``os.*`` configured on the Resource never
reach the reflux samples; the AgentArts probe wheel also exports spans without
naming its own version, leaving downstream unable to tell probe generations
apart. Version and platform identity therefore ride on every span as span
attributes instead. Values resolve once when the processor is installed; both
installation sites run repeatedly (per-run bind), so registration is idempotent
per provider.
"""

from __future__ import annotations

import logging
import os
import platform
import weakref
from importlib import metadata
from typing import Any
from urllib.parse import unquote

try:  # Minimal deployments may lack the OTel SDK; degrade to a plain base class.
    from opentelemetry.sdk.trace import SpanProcessor
except Exception:  # pragma: no cover - SDK absent
    SpanProcessor = object  # type: ignore[assignment,misc]

_LOGGER = logging.getLogger(__name__)

PROBE_DISTRO_PACKAGE = "huaweicloud-opentelemetry-instrumentation"
_PROBE_ENABLE_ENV_KEYS = (
    "agentarts_agentops_otel_agent_apm_enable",
    "agentarts_agentops_otel_agent_aom_enable",
)
_TRUTHY = frozenset({"1", "true", "yes", "on"})


def _resource_claw_version() -> str:
    """Read ``claw_version`` from OTEL_RESOURCE_ATTRIBUTES, if relay-claw set it."""
    raw = os.environ.get("OTEL_RESOURCE_ATTRIBUTES", "")
    if not raw:
        return ""
    for entry in raw.split(","):
        key, separator, value = entry.partition("=")
        if separator and key.strip() == "claw_version":
            # relay-claw writes the entry URL-encoded (encodeURIComponent parity).
            return unquote(value).strip()
    return ""


def _resolve_claw_version() -> str:
    for value in (
        os.environ.get("OTEL_CLAW_VERSION", "").strip(),
        _resource_claw_version(),
        os.environ.get("OFFICE_CLAW_VERSION", "").strip(),
    ):
        if value:
            return value
    return ""


def _os_type() -> str:
    return platform.system().lower()


def _os_version() -> str:
    # On Windows platform.version() matches Node's os.release() (e.g. 10.0.26100);
    # platform.release() there would only report the marketing name (11 / 10).
    if platform.system() == "Windows":
        return platform.version()
    return platform.release()


def _probe_enabled() -> bool:
    for key in _PROBE_ENABLE_ENV_KEYS:
        if os.environ.get(key, "").strip().lower() in _TRUTHY:
            return True
    return False


def _resolve_probe_distro() -> tuple[str, str] | None:
    """Name the OTel distro (the AgentArts probe wheel) when it owns the export."""
    if not _probe_enabled():
        return None
    try:
        version = metadata.version(PROBE_DISTRO_PACKAGE)
    except Exception:
        return None
    return (PROBE_DISTRO_PACKAGE, version)


def resolve_identity_span_attributes() -> dict[str, str]:
    """Attributes stamped onto every span: claw_version, os.*, probe distro."""
    attributes: dict[str, str] = {}
    claw_version = _resolve_claw_version()
    if claw_version:
        attributes["claw_version"] = claw_version
    os_type = _os_type()
    if os_type:
        attributes["os.type"] = os_type
    os_version = _os_version()
    if os_version:
        attributes["os.version"] = os_version
    distro = _resolve_probe_distro()
    if distro is not None:
        attributes["telemetry.distro.name"] = distro[0]
        attributes["telemetry.distro.version"] = distro[1]
    return attributes


class IdentityEnrichmentSpanProcessor(SpanProcessor):  # type: ignore[misc]
    """Stamp identity attributes onto every span, never overwriting set values."""

    def __init__(self) -> None:
        self._attributes = resolve_identity_span_attributes()

    def on_start(self, span: Any, parent_context: Any = None) -> None:
        try:
            existing = getattr(span, "attributes", None) or {}
            for key, value in self._attributes.items():
                if key in existing:
                    continue
                span.set_attribute(key, value)
        except Exception:
            # Telemetry enrichment must never break the span pipeline.
            _LOGGER.debug("identity span enrichment skipped", exc_info=True)

    def on_end(self, span: Any) -> None:
        return None

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True

    def shutdown(self) -> None:
        return None


# bind_agentarts_tracer_provider runs before every agent run, so installations
# must dedupe by provider. WeakSet: a discarded provider (telemetry restart)
# frees its slot instead of leaking.
_installed_providers: "weakref.WeakSet[Any]" = weakref.WeakSet()


def install_identity_span_processor(provider: Any) -> bool:
    """Register the identity processor on ``provider`` once.

    Returns True when the processor is installed (now or on a previous call).
    Providers without weak-reference support simply re-register; the duplicate
    is harmless because the processor never overwrites existing attributes.
    """
    if provider is None or not hasattr(provider, "add_span_processor"):
        return False
    try:
        if provider in _installed_providers:
            return True
    except TypeError:
        pass
    try:
        provider.add_span_processor(IdentityEnrichmentSpanProcessor())
    except Exception as error:
        _LOGGER.warning("identity span processor install failed: %s", error)
        return False
    try:
        _installed_providers.add(provider)
    except TypeError:
        pass
    return True
