# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import re
from types import SimpleNamespace

from jiuwenswarm.common.session_affinity import (
    SESSION_AFFINITY_HEADER,
    UNSCOPED_SESSION,
    bind_session_affinity_scope,
    current_session_affinity_scope,
    derive_session_affinity_value,
    inject_session_affinity_header,
    inject_session_affinity_into_headers,
    inject_session_affinity_into_request_kwargs,
    inject_session_affinity_into_selection,
    resolve_owner_session_scope,
    resolve_session_scope,
)
from jiuwenswarm.server.runtime.agent_adapter.model_factory import ModelFactory


def _resolved_model(model_id: str = "mdl_1", **overrides):
    from agent_gateway.common.model_selection import ResolvedModel

    data = {
        "model_id": model_id,
        "source": "defaults",
        "model_name": "test-model",
        "provider": "OpenAI",
        "api_base": "http://127.0.0.1:4000/v1",
        "api_key": "test-key",
        "client_options": {},
    }
    data.update(overrides)
    return ResolvedModel(**data)


def _owner(*, scope: str = "session:test-session") -> SimpleNamespace:
    return SimpleNamespace(
        _model_recipes={},
        _model_name_to_keys={},
        _model_id_to_key={},
        _model_alias_to_key={},
        _model_cache={},
        _opencode_go_scope=lambda: scope,
        _session_affinity_scope=lambda: scope,
    )


def test_derived_value_matches_gateway_header_rules() -> None:
    value = derive_session_affinity_value(resolve_session_scope("team:owner:member"))

    assert re.fullmatch(r"[A-Za-z0-9_-]{8,}", value)
    assert len(value) == 32
    assert value == derive_session_affinity_value(resolve_session_scope("team:owner:member"))
    assert value != derive_session_affinity_value(resolve_session_scope("team:other"))


def test_owner_scope_falls_back_to_opencode_scope() -> None:
    owner = SimpleNamespace(_opencode_go_scope=lambda: "session:fallback")

    assert resolve_owner_session_scope(owner) == "session:fallback"
    assert resolve_owner_session_scope(SimpleNamespace()) == "session:unscoped"


def test_unscoped_session_is_not_injected() -> None:
    config = {"model_name": "test-model"}

    assert inject_session_affinity_header(config, resolve_session_scope("")) is config
    assert "custom_headers" not in config


def test_inject_preserves_other_and_user_headers() -> None:
    config = {"model_name": "test-model", "custom_headers": {"x-existing": "keep"}}

    inject_session_affinity_header(config, resolve_session_scope("session-1"))

    assert config["custom_headers"]["x-existing"] == "keep"
    assert config["custom_headers"][SESSION_AFFINITY_HEADER] == (
        derive_session_affinity_value(resolve_session_scope("session-1"))
    )

    user_config = {
        "model_name": "test-model",
        "custom_headers": {SESSION_AFFINITY_HEADER.upper(): "user-value"},
    }
    inject_session_affinity_header(user_config, resolve_session_scope("session-2"))

    assert user_config["custom_headers"] == {SESSION_AFFINITY_HEADER.upper(): "user-value"}


def test_inject_into_selection_returns_copy() -> None:
    resolved = _resolved_model()

    injected = inject_session_affinity_into_selection(
        resolved, resolve_session_scope("session-1")
    )

    assert injected is not resolved
    assert injected.client_options["custom_headers"][SESSION_AFFINITY_HEADER] == (
        derive_session_affinity_value(resolve_session_scope("session-1"))
    )
    assert "custom_headers" not in resolved.client_options


def test_inject_into_group_injects_every_route() -> None:
    from agent_gateway.common.model_selection import ResolvedModelGroup, ResolvedRoute

    group = ResolvedModelGroup(
        model_group_id="mgp_1",
        routes=[
            ResolvedRoute(route_id="r1", model=_resolved_model()),
            ResolvedRoute(route_id="r2", model=_resolved_model("mdl_2")),
        ],
    )

    injected = inject_session_affinity_into_selection(
        group, resolve_session_scope("session-1")
    )

    expected = derive_session_affinity_value(resolve_session_scope("session-1"))
    assert injected is not group
    assert all(
        route.model.client_options["custom_headers"][SESSION_AFFINITY_HEADER]
        == expected
        for route in injected.routes
    )
    assert all(
        "custom_headers" not in route.model.client_options
        for route in group.routes
    )


def test_register_recipe_injects_header() -> None:
    owner = _owner()
    entry = {
        "model_id": "model-1",
        "model_client_config": {"model_name": "test-model", "custom_headers": {"x-existing": "keep"}},
    }

    cache_key = ModelFactory.register_recipe(owner, entry, {})

    headers = owner._model_recipes[cache_key]["model_client_config"]["custom_headers"]
    assert headers["x-existing"] == "keep"
    assert headers[SESSION_AFFINITY_HEADER] == derive_session_affinity_value(
        owner._session_affinity_scope()
    )


def test_build_legacy_injects_header() -> None:
    owner = _owner()
    captured: list[dict] = []
    owner._build_kernel_model = lambda mcc, mco: captured.append(mcc) or object()
    config = {
        "models": {
            "default": {
                "model_client_config": {
                    "model_name": "legacy-model",
                    "api_base": "http://127.0.0.1:4000/v1",
                    "api_key": "test-key",
                },
                "model_config_obj": {},
            }
        },
    }

    ModelFactory.build_legacy(owner, config)

    assert captured[0]["custom_headers"][SESSION_AFFINITY_HEADER] == (
        derive_session_affinity_value(owner._session_affinity_scope())
    )


def test_openai_and_anthropic_clients_send_injected_header() -> None:
    from openjiuwen.core.foundation.llm.model_clients.anthropic_model_client import (
        AnthropicModelClient,
    )
    from openjiuwen.core.foundation.llm.model_clients.openai_model_client import (
        OpenAIModelClient,
    )
    from openjiuwen.core.foundation.llm.schema.config import (
        ModelClientConfig,
        ModelRequestConfig,
    )

    header_value = derive_session_affinity_value(resolve_session_scope("session-client"))
    config = ModelClientConfig(
        client_provider="OpenAI",
        api_key="test-key",
        api_base="http://127.0.0.1:4000/v1",
        custom_headers={SESSION_AFFINITY_HEADER: header_value},
    )
    request_config = ModelRequestConfig()

    openai_client = OpenAIModelClient(request_config, config)
    openai_headers = openai_client._build_request_headers(openai_client._base_headers, None)
    assert openai_headers[SESSION_AFFINITY_HEADER] == header_value

    anthropic_client = AnthropicModelClient(request_config, config)
    anthropic_headers = anthropic_client._build_request_headers(anthropic_client._base_headers, None)
    assert anthropic_headers[SESSION_AFFINITY_HEADER] == header_value


def test_openai_affinity_gateway_headers_include_injected_header() -> None:
    from openjiuwen.core.foundation.llm.model_clients.openai_model_client import (
        OpenAIModelClient,
    )
    from openjiuwen.core.foundation.llm.schema.config import (
        ModelClientConfig,
        ModelRequestConfig,
    )

    header_value = derive_session_affinity_value(resolve_session_scope("session-affinity"))
    config = ModelClientConfig(
        client_provider="OpenAI",
        api_key="test-key",
        api_base="http://127.0.0.1:4000/v1",
        custom_headers={SESSION_AFFINITY_HEADER: header_value},
        extensions={"kv_cache": {"mode": "affinity"}},
    )

    client = OpenAIModelClient(ModelRequestConfig(), config)

    assert client._affinity_http_headers(stream=True)[SESSION_AFFINITY_HEADER] == header_value


def test_request_scope_drives_request_level_header() -> None:
    expected = derive_session_affinity_value(resolve_session_scope("session-live"))

    assert current_session_affinity_scope() == UNSCOPED_SESSION
    assert inject_session_affinity_into_request_kwargs({}) == {}

    with bind_session_affinity_scope(resolve_session_scope("session-live")):
        kwargs = inject_session_affinity_into_request_kwargs({"temperature": 0})
        assert current_session_affinity_scope() == resolve_session_scope("session-live")
        assert kwargs["temperature"] == 0
        assert kwargs["custom_headers"][SESSION_AFFINITY_HEADER] == expected

    assert current_session_affinity_scope() == UNSCOPED_SESSION
    assert inject_session_affinity_into_request_kwargs({}) == {}


def test_request_scope_survives_stale_config_and_keeps_user_header() -> None:
    stale = derive_session_affinity_value(resolve_session_scope("session-old"))
    live = derive_session_affinity_value(resolve_session_scope("session-new"))

    with bind_session_affinity_scope(resolve_session_scope("session-new")):
        config = {"custom_headers": {SESSION_AFFINITY_HEADER: stale}}
        request_kwargs = inject_session_affinity_into_request_kwargs({})
        # The request-level value wins when the client merges the two maps.
        assert request_kwargs["custom_headers"][SESSION_AFFINITY_HEADER] == live
        assert config["custom_headers"][SESSION_AFFINITY_HEADER] == stale

        user_headers = {"Custom-Header": "keep", "X-Workswarm-Session-Id": "user-choice"}
        user_kwargs = inject_session_affinity_into_request_kwargs(
            {"custom_headers": user_headers}
        )
        assert user_kwargs["custom_headers"]["Custom-Header"] == "keep"
        assert user_kwargs["custom_headers"]["X-Workswarm-Session-Id"] == "user-choice"


def test_raw_headers_refresh_a_stale_generated_value() -> None:
    config = {"model_name": "test-model"}
    inject_session_affinity_header(config, resolve_session_scope("session-a"))
    stale = config["custom_headers"][SESSION_AFFINITY_HEADER]

    headers = dict(config["custom_headers"])
    with bind_session_affinity_scope(resolve_session_scope("session-b")):
        inject_session_affinity_into_headers(headers, replace_auto=True)
        assert headers[SESSION_AFFINITY_HEADER] == derive_session_affinity_value(
            resolve_session_scope("session-b")
        )

    unscoped = dict(config["custom_headers"])
    inject_session_affinity_into_headers(unscoped, replace_auto=True)
    assert SESSION_AFFINITY_HEADER not in unscoped
    assert stale == derive_session_affinity_value(resolve_session_scope("session-a"))


def test_raw_headers_keep_caller_configured_value() -> None:
    headers = {SESSION_AFFINITY_HEADER: "caller-choice"}

    with bind_session_affinity_scope(resolve_session_scope("session-b")):
        inject_session_affinity_into_headers(headers, replace_auto=True)

    assert headers[SESSION_AFFINITY_HEADER] == "caller-choice"


def test_runtime_model_refreshes_stale_raw_header_on_reuse() -> None:
    import asyncio

    from jiuwenswarm.server.runtime.model_transport import _install_session_affinity

    config = {"model_name": "test-model"}
    inject_session_affinity_header(config, resolve_session_scope("session-a"))
    stale = config["custom_headers"][SESSION_AFFINITY_HEADER]

    class _Client:
        def _affinity_http_headers(self, *, stream: bool) -> dict[str, str]:
            return {"Content-Type": "application/json", SESSION_AFFINITY_HEADER: stale}

    class _FakeModel:
        _client = _Client()

        async def invoke(self, messages, **kwargs):
            return "response"

        async def stream(self, messages, **kwargs):
            yield "chunk"

    model = _install_session_affinity(_FakeModel())
    fresh = derive_session_affinity_value(resolve_session_scope("session-b"))

    async def scenario() -> None:
        with bind_session_affinity_scope(resolve_session_scope("session-b")):
            headers = model._client._affinity_http_headers(stream=True)
            assert headers[SESSION_AFFINITY_HEADER] == fresh
            assert headers["Content-Type"] == "application/json"

        unbound = model._client._affinity_http_headers(stream=True)
        assert SESSION_AFFINITY_HEADER not in unbound

    asyncio.run(scenario())


def test_real_client_raw_headers_follow_the_bound_session() -> None:
    from openjiuwen.core.foundation.llm import (
        Model,
        ModelClientConfig,
        ModelRequestConfig,
    )

    from jiuwenswarm.server.runtime.model_transport import _install_session_affinity

    config = {"model_name": "test-model"}
    inject_session_affinity_header(config, resolve_session_scope("session-a"))
    stale = config["custom_headers"][SESSION_AFFINITY_HEADER]

    model = Model(
        model_client_config=ModelClientConfig(
            client_provider="OpenAI",
            api_key="test-key",
            api_base="http://127.0.0.1:1/v1",
            custom_headers=dict(config["custom_headers"]),
            extensions={"kv_cache": {"mode": "affinity"}},
        ),
        model_config=ModelRequestConfig(model="test-model"),
    )
    # The raw transport only reads the construction-time configuration.
    assert (
        model._client._affinity_http_headers(stream=True)[SESSION_AFFINITY_HEADER]
        == stale
    )

    _install_session_affinity(model)
    fresh = derive_session_affinity_value(resolve_session_scope("session-b"))
    with bind_session_affinity_scope(resolve_session_scope("session-b")):
        headers = model._client._affinity_http_headers(stream=True)

    assert headers[SESSION_AFFINITY_HEADER] == fresh
    assert headers["Accept"] == "text/event-stream"


def test_scope_is_task_local_and_nested_bindings_restore() -> None:
    import asyncio

    async def scenario() -> None:
        observed: list[str] = []

        async def bound_child() -> None:
            with bind_session_affinity_scope(resolve_session_scope("session-child")):
                await asyncio.sleep(0)
                observed.append(current_session_affinity_scope())

        task = asyncio.create_task(bound_child())
        await asyncio.sleep(0)
        assert current_session_affinity_scope() == UNSCOPED_SESSION
        await task
        assert observed == [resolve_session_scope("session-child")]
        assert current_session_affinity_scope() == UNSCOPED_SESSION

        with bind_session_affinity_scope(resolve_session_scope("session-outer")):
            with bind_session_affinity_scope(resolve_session_scope("session-inner")):
                assert current_session_affinity_scope() == resolve_session_scope(
                    "session-inner"
                )
            assert current_session_affinity_scope() == resolve_session_scope(
                "session-outer"
            )

    asyncio.run(scenario())


def test_runtime_model_stamps_header_on_each_call() -> None:
    import asyncio

    from jiuwenswarm.server.runtime.model_transport import _install_session_affinity

    class _RecordingClient:
        def __init__(self) -> None:
            self.calls: list[dict] = []

        async def invoke(self, messages, **kwargs):
            self.calls.append(kwargs)
            return "response"

        async def stream(self, messages, **kwargs):
            self.calls.append(kwargs)
            yield "chunk"

        def _affinity_http_headers(self, *, stream: bool) -> dict[str, str]:
            return {"Content-Type": "application/json"}

    class _FakeModel:
        def __init__(self) -> None:
            self._client = _RecordingClient()

        async def invoke(self, messages, **kwargs):
            return await self._client.invoke(messages, **kwargs)

        async def stream(self, messages, **kwargs):
            async for chunk in self._client.stream(messages, **kwargs):
                yield chunk

    model = _install_session_affinity(_FakeModel())
    assert type(model) is _FakeModel
    header = derive_session_affinity_value(resolve_session_scope("session-call"))

    async def scenario() -> None:
        await model.invoke("hello")
        with bind_session_affinity_scope(resolve_session_scope("session-call")):
            await model.invoke("hello")
            async for _ in model.stream("hello"):
                pass
            headers = model._client._affinity_http_headers(stream=True)
            assert headers[SESSION_AFFINITY_HEADER] == header
            assert "custom_headers" not in model._client._affinity_http_headers(
                stream=False
            )
        await model.invoke("hello")
        assert SESSION_AFFINITY_HEADER not in model._client._affinity_http_headers(
            stream=True
        )

    asyncio.run(scenario())

    assert "custom_headers" not in model._client.calls[0]
    assert model._client.calls[1]["custom_headers"][SESSION_AFFINITY_HEADER] == header
    assert model._client.calls[2]["custom_headers"][SESSION_AFFINITY_HEADER] == header
    assert "custom_headers" not in model._client.calls[3]


def test_team_spec_stamp_covers_pool_and_agent_configs() -> None:
    from jiuwenswarm.server.runtime.agent_adapter.team_helpers import (
        _stamp_team_spec_session_affinity,
    )

    class _Config:
        def __init__(self, headers):
            self.custom_headers = dict(headers)

        def model_copy(self, update):
            return _Config(update["custom_headers"])

    class _Model:
        def __init__(self) -> None:
            self.model_client_config = _Config({})

        def model_copy(self, update):
            copied = _Model()
            copied.model_client_config = update["model_client_config"]
            return copied

    pool_entry = SimpleNamespace(model_name="test-model", metadata={"client": {}})
    agent = SimpleNamespace(model=_Model())
    spec = SimpleNamespace(model_pool=[pool_entry], agents={"leader": agent})

    _stamp_team_spec_session_affinity(spec, "team-session")

    expected = derive_session_affinity_value(resolve_session_scope("team-session"))
    assert (
        pool_entry.metadata["client"]["custom_headers"][SESSION_AFFINITY_HEADER]
        == expected
    )
    assert (
        agent.model.model_client_config.custom_headers[SESSION_AFFINITY_HEADER]
        == expected
    )


def test_team_spec_stamp_replaces_stale_session_header() -> None:
    from jiuwenswarm.server.runtime.agent_adapter.team_helpers import (
        _stamp_team_spec_session_affinity,
    )

    stale = derive_session_affinity_value(resolve_session_scope("old-session"))
    expected = derive_session_affinity_value(resolve_session_scope("new-session"))

    class _Config:
        def __init__(self, headers):
            self.custom_headers = dict(headers)

        def model_copy(self, update):
            return _Config(update["custom_headers"])

    class _Model:
        def __init__(self) -> None:
            self.model_client_config = _Config({SESSION_AFFINITY_HEADER: stale})

        def model_copy(self, update):
            copied = _Model()
            copied.model_client_config = update["model_client_config"]
            return copied

    pool_entry = SimpleNamespace(
        model_name="test-model",
        metadata={"client": {"custom_headers": {SESSION_AFFINITY_HEADER: stale}}},
    )
    agent = SimpleNamespace(model=_Model())
    spec = SimpleNamespace(model_pool=[pool_entry], agents={"leader": agent})

    _stamp_team_spec_session_affinity(spec, "new-session")

    pool_headers = pool_entry.metadata["client"]["custom_headers"]
    agent_headers = agent.model.model_client_config.custom_headers
    assert pool_headers[SESSION_AFFINITY_HEADER] == expected
    assert agent_headers[SESSION_AFFINITY_HEADER] == expected
    assert stale not in pool_headers.values()
    assert stale not in agent_headers.values()


def test_team_member_rail_uses_member_scope() -> None:
    import asyncio

    from openjiuwen.core.foundation.llm import (
        Model,
        ModelClientConfig,
        ModelRequestConfig,
    )

    from jiuwenswarm.agents.harness.team.rails.session_affinity_rail import (
        SessionAffinityRail,
    )

    llm = Model(
        model_client_config=ModelClientConfig(
            client_provider="OpenAI",
            api_key="test-key",
            api_base="http://127.0.0.1:1/v1",
        ),
        model_config=ModelRequestConfig(model="test-model"),
    )

    class _Agent:
        def __init__(self) -> None:
            self.llm = llm

        def get_llm(self):
            return self.llm

        def set_llm(self, updated):
            self.llm = updated

    ctx = SimpleNamespace(agent=_Agent())
    rail = SessionAffinityRail("team-session", "member-a")
    expected = derive_session_affinity_value(
        resolve_session_scope("team-session:member:member-a")
    )
    parent = derive_session_affinity_value(resolve_session_scope("team-session"))

    async def scenario() -> None:
        await rail.before_model_call(ctx)
        await rail.after_model_call(ctx)

    asyncio.run(scenario())
    value = ctx.agent.llm.model_client_config.custom_headers[SESSION_AFFINITY_HEADER]
    assert value == expected
    assert value != parent


def test_intelli_router_is_not_wrapped_for_request_headers() -> None:
    from openjiuwen.core.foundation.llm.schema.config import ModelClientConfig

    from jiuwenswarm.server.runtime.model_transport import _supports_request_headers

    assert _supports_request_headers(
        ModelClientConfig(
            client_provider="OpenAI",
            api_key="test-key",
            api_base="http://127.0.0.1:4000/v1",
        )
    )
    assert not _supports_request_headers(
        ModelClientConfig(client_provider="intelli_router")
    )