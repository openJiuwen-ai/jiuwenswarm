"""Credential guard at the model HTTP exit.

A Huawei MaaS model is addressed with the placeholder ``api_key``
``huawei-maas-session``; the real credential must come from the request-scoped
task env overlay (or the config-level ``custom_headers`` snapshot). When none of
those carry an ``Authorization``, sending the request would hit the gateway with
no credential and come back as an unattributable 401/APIG.0303. The guard must
fail before the HTTP call and leave a WARN with the routing fields.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from jiuwenswarm import llm_sse_patch


class _FakeModelClient:
    def __init__(
        self,
        *,
        api_key: str = "huawei-maas-session",
        api_base: str = "https://officeace.chat.huaweicloud-agentarts.com",
        custom_headers: dict | None = None,
        client_provider: str = "OpenAI",
    ) -> None:
        self.model_client_config = SimpleNamespace(
            api_key=api_key,
            api_base=api_base,
            custom_headers=custom_headers,
            client_provider=client_provider,
        )
        self.model_config = SimpleNamespace(model_name="deepseek-v4.1-flash-1017")


async def _noop_hook(**_kwargs) -> None:
    return None


def _run_guard(client: _FakeModelClient, kwargs: dict) -> None:
    asyncio.run(llm_sse_patch._trigger_before_model_http(client, kwargs))


def _patch_overlay(monkeypatch, *, bound: bool, headers: dict | None) -> None:
    from jiuwenswarm.common import local_env_config

    monkeypatch.setattr(
        local_env_config, "is_task_env_overlay_bound", lambda: bound
    )
    monkeypatch.setattr(
        local_env_config, "read_default_headers", lambda: headers
    )


def _patch_hook(monkeypatch) -> None:
    monkeypatch.setattr(llm_sse_patch, "apply_model_http_hook", _noop_hook)


def test_raises_when_overlay_unbound_and_no_authorization(monkeypatch) -> None:
    _patch_hook(monkeypatch)
    _patch_overlay(monkeypatch, bound=False, headers=None)

    with pytest.raises(llm_sse_patch.ModelCredentialMissingError) as excinfo:
        _run_guard(_FakeModelClient(), {"purpose": "chat", "session_id": "sess-1"})

    err = excinfo.value
    assert err.overlay_bound is False
    assert err.placeholder_key is True
    assert err.purpose == "chat"
    assert err.session_id == "sess-1"
    assert "huawei-maas-session" in str(err)


def test_raises_when_overlay_bound_but_has_no_authorization(monkeypatch) -> None:
    _patch_hook(monkeypatch)
    _patch_overlay(monkeypatch, bound=True, headers={"X-Request-Source": "scheduletask"})

    with pytest.raises(llm_sse_patch.ModelCredentialMissingError):
        _run_guard(_FakeModelClient(), {"purpose": "chat"})


def test_allows_overlay_authorization(monkeypatch) -> None:
    _patch_hook(monkeypatch)
    _patch_overlay(
        monkeypatch,
        bound=True,
        headers={"Authorization": "Basic bGl2ZQ==", "X-Request-Source": "scheduletask"},
    )

    _run_guard(_FakeModelClient(), {"purpose": "chat"})


def test_allows_config_level_authorization(monkeypatch) -> None:
    _patch_hook(monkeypatch)
    _patch_overlay(monkeypatch, bound=False, headers=None)

    _run_guard(
        _FakeModelClient(custom_headers={"Authorization": "Basic c25hcHNob3Q=="}),
        {"purpose": "chat"},
    )


def test_allows_request_level_authorization(monkeypatch) -> None:
    _patch_hook(monkeypatch)
    _patch_overlay(monkeypatch, bound=False, headers=None)

    _run_guard(
        _FakeModelClient(),
        {"purpose": "chat", "custom_headers": {"Authorization": "Basic cmVx"}},
    )


def test_allows_real_api_key(monkeypatch) -> None:
    _patch_hook(monkeypatch)
    _patch_overlay(monkeypatch, bound=False, headers=None)

    _run_guard(_FakeModelClient(api_key="sk-real"), {"purpose": "chat"})


def test_warns_with_routing_fields_before_raising(monkeypatch) -> None:
    _patch_hook(monkeypatch)
    _patch_overlay(monkeypatch, bound=False, headers=None)

    from openjiuwen.extensions.observability import span_context

    monkeypatch.setattr(span_context, "get_current_request_id", lambda: "req-1")

    warnings: list[tuple[str, tuple]] = []

    def _capture(msg, *args):
        warnings.append((str(msg), args))

    monkeypatch.setattr(llm_sse_patch.logger, "warning", _capture)

    with pytest.raises(llm_sse_patch.ModelCredentialMissingError):
        _run_guard(
            _FakeModelClient(),
            {"purpose": "chat", "session_id": "sess-1"},
        )

    assert warnings, "missing credential must leave a WARN before raising"
    message, args = warnings[-1]
    assert "MODEL_CRED_MISSING" in message
    rendered = message % args
    assert "request_id=req-1" in rendered
    assert "session_id=sess-1" in rendered
    assert "overlay_bound=False" in rendered
    assert "placeholder_key=True" in rendered
    assert "purpose=chat" in rendered


def test_warns_with_span_context_session_id(monkeypatch) -> None:
    """Production kwargs do not carry session_id; span_context must fill it."""
    _patch_hook(monkeypatch)
    _patch_overlay(monkeypatch, bound=False, headers=None)

    from openjiuwen.extensions.observability import span_context

    monkeypatch.setattr(span_context, "get_current_session_id", lambda: "sess-ctx")

    warnings: list[tuple[str, tuple]] = []
    monkeypatch.setattr(
        llm_sse_patch.logger,
        "warning",
        lambda msg, *args: warnings.append((str(msg), args)),
    )

    with pytest.raises(llm_sse_patch.ModelCredentialMissingError) as excinfo:
        _run_guard(_FakeModelClient(), {"purpose": "chat"})

    assert excinfo.value.session_id == "sess-ctx"
    rendered = warnings[-1][0] % warnings[-1][1]
    assert "session_id=sess-ctx" in rendered
