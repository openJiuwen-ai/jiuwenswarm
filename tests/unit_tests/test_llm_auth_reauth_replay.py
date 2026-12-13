"""401 re-auth replay at the OpenAI model client exit.

The request overlay is sealed at request start and does not update mid-run, so
a credential rotated inside a ReAct loop leaves later model calls on the old
snapshot: the first call succeeds, a later call is rejected with 401. The
credential must be re-read from the live tenant tip and the *same* model
request replayed once, before any token was emitted. These tests pin that
behavior.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from jiuwenswarm import llm_sse_patch


class _AuthenticationError(Exception):
    status_code = 401


def _client_config(
    *,
    api_base: str = "https://maas.example.agentarts.com/v1",
    authorization: str | None = "Basic c3RhbGU=",
    api_key: str = "huawei-maas-session",
) -> SimpleNamespace:
    headers = {"Authorization": authorization} if authorization else {}
    return SimpleNamespace(
        api_key=api_key,
        api_base=api_base,
        custom_headers=headers,
        client_provider="OpenAI",
    )


class _FakeClient:
    """Minimal OpenAI-compatible client exposing the attributes the patch reads."""

    def __init__(
        self,
        *,
        api_base: str = "https://maas.example.agentarts.com/v1",
        authorization: str | None = "Basic c3RhbGU=",
        api_key: str = "huawei-maas-session",
    ) -> None:
        self.model_client_config = _client_config(
            api_base=api_base,
            authorization=authorization,
            api_key=api_key,
        )
        self._base_headers = dict(self.model_client_config.custom_headers)
        self.calls = 0
        self.seen_authorizations: list[str | None] = []
        self.invoke_behavior = None
        self.stream_behavior = None

    def _current_authorization(self) -> str | None:
        for source in (self.model_client_config.custom_headers, self._base_headers):
            for key, value in (source or {}).items():
                if str(key).lower() == "authorization":
                    return str(value)
        return None

    async def invoke(self, *args, **kwargs):
        self.calls += 1
        self.seen_authorizations.append(self._current_authorization())
        if self.invoke_behavior is not None:
            return await self.invoke_behavior(self)
        if self.calls == 1:
            raise _AuthenticationError("Error code: 401")
        return "ok"

    async def stream(self, *args, **kwargs):
        self.calls += 1
        self.seen_authorizations.append(self._current_authorization())
        if self.stream_behavior is not None:
            async for chunk in self.stream_behavior(self):
                yield chunk
            return
        if self.calls == 1:
            raise _AuthenticationError("Error code: 401")
        yield "chunk-1"
        yield "chunk-2"


def _install(monkeypatch, live: tuple[str, str] | None) -> None:
    llm_sse_patch._wrap_auth_reauth_on_class(_FakeClient, ("invoke", "stream"))
    monkeypatch.setattr(
        llm_sse_patch,
        "_read_live_tip_authorization",
        lambda: live,
    )


async def _raise_value_error(client: _FakeClient):
    raise ValueError("boom")


async def _stream_after_yield(client: _FakeClient):
    yield "first"
    raise _AuthenticationError("Error code: 401")


def test_invoke_401_replays_once_with_refreshed_credential(monkeypatch) -> None:
    _install(monkeypatch, ("Authorization", "Basic bGl2ZQ=="))
    client = _FakeClient()

    result = asyncio.run(client.invoke())

    assert result == "ok"
    assert client.calls == 2
    assert client.seen_authorizations == ["Basic c3RhbGU=", "Basic bGl2ZQ=="]
    assert client.model_client_config.custom_headers["Authorization"] == "Basic bGl2ZQ=="
    assert client._base_headers["Authorization"] == "Basic bGl2ZQ=="


def test_invoke_401_without_new_credential_does_not_replay(monkeypatch) -> None:
    _install(monkeypatch, ("Authorization", "Basic c3RhbGU="))
    client = _FakeClient()

    try:
        asyncio.run(client.invoke())
    except _AuthenticationError:
        pass
    else:  # pragma: no cover - the point of the test
        raise AssertionError("401 must propagate when the live credential is unchanged")

    assert client.calls == 1


def test_invoke_401_on_non_maas_endpoint_does_not_replay(monkeypatch) -> None:
    _install(monkeypatch, ("Authorization", "Basic bGl2ZQ=="))
    client = _FakeClient(api_base="https://api.openai.com/v1")

    try:
        asyncio.run(client.invoke())
    except _AuthenticationError:
        pass
    else:  # pragma: no cover
        raise AssertionError("third-party 401 must not trigger MaaS re-auth replay")

    assert client.calls == 1


def test_invoke_non_auth_error_does_not_replay(monkeypatch) -> None:
    _install(monkeypatch, ("Authorization", "Basic bGl2ZQ=="))
    client = _FakeClient()
    client.invoke_behavior = _raise_value_error

    try:
        asyncio.run(client.invoke())
    except ValueError:
        pass
    else:  # pragma: no cover
        raise AssertionError("non-auth errors must propagate unchanged")

    assert client.calls == 1


def test_stream_401_before_first_chunk_replays_once(monkeypatch) -> None:
    _install(monkeypatch, ("Authorization", "Basic bGl2ZQ=="))
    client = _FakeClient()

    async def _collect() -> list[str]:
        return [chunk async for chunk in client.stream()]

    chunks = asyncio.run(_collect())

    assert chunks == ["chunk-1", "chunk-2"]
    assert client.calls == 2
    assert client.seen_authorizations == ["Basic c3RhbGU=", "Basic bGl2ZQ=="]


def test_stream_401_after_a_chunk_is_not_replayed(monkeypatch) -> None:
    _install(monkeypatch, ("Authorization", "Basic bGl2ZQ=="))
    client = _FakeClient()
    client.stream_behavior = _stream_after_yield

    async def _collect() -> list[str]:
        return [chunk async for chunk in client.stream()]

    try:
        asyncio.run(_collect())
    except _AuthenticationError:
        pass
    else:  # pragma: no cover
        raise AssertionError("a partial stream must not be replayed")

    assert client.calls == 1


def test_refresh_updates_only_the_authorization_and_preserves_key_case(monkeypatch) -> None:
    monkeypatch.setattr(
        llm_sse_patch,
        "_read_live_tip_authorization",
        lambda: ("Authorization", "Basic bGl2ZQ=="),
    )
    client = _FakeClient()
    client.model_client_config.custom_headers = {
        "authorization": "Basic c3RhbGU=",
        "X-Keep": "1",
    }
    client._base_headers = {"authorization": "Basic c3RhbGU=", "X-Keep": "1"}

    changed, old_fp, new_fp = llm_sse_patch._reauth_model_client_from_live_tip(client)

    assert changed is True
    assert old_fp == llm_sse_patch._auth_fp_short("Basic c3RhbGU=")
    assert new_fp == llm_sse_patch._auth_fp_short("Basic bGl2ZQ==")
    for headers in (client.model_client_config.custom_headers, client._base_headers):
        auth_keys = [key for key in headers if str(key).lower() == "authorization"]
        assert len(auth_keys) == 1
        assert headers[auth_keys[0]] == "Basic bGl2ZQ=="
        assert headers["X-Keep"] == "1"


def test_refresh_is_a_noop_when_live_credential_is_unchanged(monkeypatch) -> None:
    monkeypatch.setattr(
        llm_sse_patch,
        "_read_live_tip_authorization",
        lambda: ("Authorization", "Basic c3RhbGU="),
    )
    client = _FakeClient()

    changed, old_fp, new_fp = llm_sse_patch._reauth_model_client_from_live_tip(client)

    assert changed is False
    assert old_fp == new_fp == llm_sse_patch._auth_fp_short("Basic c3RhbGU=")


def test_message_only_wrapped_401_is_recognized(monkeypatch) -> None:
    """agent-core wraps the SDK error; the cause chain may be lost, text remains."""

    async def _wrapped(client: _FakeClient):
        if client.calls == 1:
            raise RuntimeError(
                "openAI API async stream error: AuthenticationError: Error code: 401"
            )
        return "ok"

    _install(monkeypatch, ("Authorization", "Basic bGl2ZQ=="))
    client = _FakeClient()
    client.invoke_behavior = _wrapped

    assert asyncio.run(client.invoke()) == "ok"
    assert client.calls == 2
    assert client.seen_authorizations == ["Basic c3RhbGU=", "Basic bGl2ZQ=="]


def test_live_headers_bypass_the_sealed_request_overlay() -> None:
    """A mid-run tip update must be visible even after the overlay was sealed."""
    from jiuwenswarm.common import local_env_config as env_cfg

    previous = env_cfg.effective_tip()
    env_cfg.replace_active_env(
        {"default_headers": '{"Authorization":"Basic c3RhbGU="}'}
    )
    token = env_cfg.bind_task_env_overlay(
        {"default_headers": '{"Authorization":"Basic c3RhbGU="}'}
    )
    try:
        env_cfg.replace_active_env(
            {"default_headers": '{"Authorization":"Basic bGl2ZQ=="}'}
        )
        sealed = env_cfg.read_default_headers() or {}
        live = env_cfg.read_default_headers_live() or {}
        assert sealed.get("Authorization") == "Basic c3RhbGU="
        assert live.get("Authorization") == "Basic bGl2ZQ=="
    finally:
        env_cfg.reset_task_env_overlay(token)
        env_cfg.replace_active_env(previous)


def test_live_headers_do_not_fall_back_to_the_sealed_overlay() -> None:
    """When the live tip drops the key, the sealed old credential is not reused."""
    from jiuwenswarm.common import local_env_config as env_cfg

    previous = env_cfg.effective_tip()
    env_cfg.replace_active_env({})
    token = env_cfg.bind_task_env_overlay(
        {"default_headers": '{"Authorization":"Basic c3RhbGU="}'}
    )
    try:
        assert (env_cfg.read_default_headers() or {}).get("Authorization") == "Basic c3RhbGU="
        assert env_cfg.read_default_headers_live() is None
    finally:
        env_cfg.reset_task_env_overlay(token)
        env_cfg.replace_active_env(previous)

