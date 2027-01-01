# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for External Harness host metadata and dynamic model endpoint sync."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from openjiuwen.harness_protocol import HarnessCapability, HarnessState
from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext
from jiuwenswarm.server.runtime.agent_adapter import external_harness_helpers as helpers


def test_external_harness_host_metadata_includes_tenant_fields_in_enterprise(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: True)
    req = SimpleNamespace(channel_id="web", session_id="sess-1")
    with TenantContext.scoped("tk-42", group_id="grp-a", bot_id="bot-b", user_id="usr-c"):
        meta = helpers._external_harness_host_metadata(req)

    assert meta == {
        "channel_id": "web",
        "tenant_id": "tk-42",
        "group_id": "grp-a",
        "bot_id": "bot-b",
        "user_id": "usr-c",
    }


def test_external_harness_host_metadata_omits_tenant_fields_in_personal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: False)
    req = SimpleNamespace(channel_id="tui", session_id="sess-1")
    with TenantContext.scoped("tk-42", group_id="grp-a", bot_id="bot-b", user_id="usr-c"):
        meta = helpers._external_harness_host_metadata(req)

    assert meta == {"channel_id": "tui"}


@pytest.mark.asyncio
async def test_start_external_harness_forwards_metadata_to_build_harness_context(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    captured: dict = {}

    class _FakeHarness:
        card = SimpleNamespace(capabilities=frozenset())

    class _FakeIO:
        def __init__(self, harness, *, emit_turn_lifecycle=True):
            self.harness = harness

        async def start(self, context):
            captured["started_context"] = context

    monkeypatch.setattr(helpers, "create_harness", lambda **kwargs: _FakeHarness())
    monkeypatch.setattr(helpers, "HarnessIOAdapter", _FakeIO)

    def _fake_build_context(**kwargs):
        captured["build_kwargs"] = kwargs
        return SimpleNamespace(metadata=kwargs.get("metadata"))

    monkeypatch.setattr(helpers, "build_harness_context", _fake_build_context)

    await helpers.start_external_harness(
        session_id="sess-9",
        agent_template_name="custom_expert",
        provider_name="custom_provider",
        runtime={"provider_name": "custom_provider", "config": {}},
        package_path=tmp_path,
        language="en",
        cwd=tmp_path,
        env={"FOO": "bar"},
        metadata={"tenant_id": "tk-9", "user_id": "usr-9"},
    )

    assert captured["build_kwargs"]["metadata"] == {"tenant_id": "tk-9", "user_id": "usr-9"}
    assert captured["started_context"].metadata == {"tenant_id": "tk-9", "user_id": "usr-9"}


@pytest.mark.asyncio
async def test_sync_external_harness_model_calls_set_model_for_third_party_provider() -> None:
    recorded = []

    class _FakeIO:
        def __init__(self, caps):
            self.harness = SimpleNamespace(card=SimpleNamespace(capabilities=caps))

        async def set_model(self, selection):
            recorded.append(selection)

    resolved = SimpleNamespace(
        model_config=SimpleNamespace(model_name="qwen-max"),
        model_client_config=SimpleNamespace(
            client_provider="openai",
            api_base="https://llm.example.com/v1",
            api_key="sk-test",
        ),
    )
    adapter = SimpleNamespace(
        _external_harness_binding={"provider_name": "custom_provider"},
        _resolve_model_for_request=lambda req: resolved,
    )
    io = _FakeIO(frozenset({HarnessCapability.MODEL_SELECTION, HarnessCapability.ENDPOINT_MODELS}))

    await helpers._sync_external_harness_model(adapter, SimpleNamespace(), io)
    assert len(recorded) == 1
    assert recorded[0].model == "qwen-max"

    # Built-in CLI providers keep their native model/auth fallback path untouched.
    recorded.clear()
    cli_adapter = SimpleNamespace(
        _external_harness_binding={"provider_name": "claudecode"},
        _resolve_model_for_request=lambda req: resolved,
    )
    await helpers._sync_external_harness_model(cli_adapter, SimpleNamespace(), io)
    assert recorded == []

    # Providers without ENDPOINT_MODELS are skipped cleanly.
    io_no_cap = _FakeIO(frozenset({HarnessCapability.MODEL_SELECTION}))
    await helpers._sync_external_harness_model(adapter, SimpleNamespace(), io_no_cap)
    assert recorded == []

    # Cards exposing ``supports()`` are honored without needing a raw capabilities set.
    recorded.clear()

    class _SupportsIO:
        def __init__(self):
            supported = {HarnessCapability.MODEL_SELECTION, HarnessCapability.ENDPOINT_MODELS}
            self.harness = SimpleNamespace(
                card=SimpleNamespace(supports=lambda cap: cap in supported)
            )

        async def set_model(self, selection):
            recorded.append(selection)

    await helpers._sync_external_harness_model(adapter, SimpleNamespace(), _SupportsIO())
    assert len(recorded) == 1
    assert recorded[0].model == "qwen-max"


@pytest.mark.asyncio
async def test_process_external_harness_stream_continues_when_model_sync_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[object] = []

    class _StreamIO:
        state = HarnessState.IDLE

        def __init__(self):
            self.harness = SimpleNamespace(card=SimpleNamespace(capabilities=frozenset()))

        async def send(self, query):
            sent.append(query)
            return None

    async def _boom(adapter, request, io):
        raise RuntimeError("transient sync failure")

    monkeypatch.setattr(helpers, "_ensure_external_harness", lambda adapter, request: _async_return(_StreamIO()))
    monkeypatch.setattr(helpers, "_sync_external_harness_model", _boom)

    req = SimpleNamespace(
        request_id="req-1",
        channel_id="web",
        session_id="sess-1",
        params={},
        metadata={},
    )
    chunks = [
        chunk
        async for chunk in helpers.process_external_harness_stream(
            SimpleNamespace(), req, {"query": "hello"}
        )
    ]
    assert sent == ["hello"]
    assert chunks  # emits error/completion chunk rather than raising out of the stream


async def _async_return(value):
    return value
