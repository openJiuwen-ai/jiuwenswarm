# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for jiuwen_rail_builder (builtin jiuwen memory variant).

Covers all three modes (local / http / sdk) by stubbing the site-packages rail /
provider classes at call time. The adapter is imported ONCE at module level
(skip the whole module when absent) and only its class attribute is swapped
per test — the builder's lazy dotted from-import is flaky when the module
isn't already cached in sys.modules (intermittent ModuleNotFoundError in the
pytest process after openjiuwen imports), so the tests pre-cache the real
module and never exercise the finder during tests.

sdk 模式的内核配置优先级（2026-10-17 起 builder 不再自行缝合）：
``memory.builtin.jiuwen.sdk`` 内联的两层命名空间 dict > provider 内置 agent 场景
默认装配（裸构造）；``sdk.config_path`` 为历史字段，已不再读取。
"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

# Import the adapter EARLY (clean import state, before jiuwenswarm/openjiuwen
# module-graph side effects) and skip this module when it is not installed.
adapter_mod = pytest.importorskip(
    "jiuwen_memory_adapter.jiuwenswarm.agent_memory_provider"
)

from jiuwenswarm.agents.harness.common.memory import jiuwen_rail_builder as jrb  # noqa: E402
from jiuwenswarm.common import paths


class _FakeJiuwenRail:
    last_args = None

    def __init__(
        self,
        provider,
        *,
        user_id="__default__",
        scope_id="__default__",
        agent_id="jiuwenswarm",
        session_id="",
        session_end_extract=False,
    ):
        _FakeJiuwenRail.last_args = {
            "provider": provider,
            "user_id": user_id,
            "scope_id": scope_id,
            "agent_id": agent_id,
            "session_id": session_id,
            "session_end_extract": session_end_extract,
        }
        self.provider = provider


class _FakeAgentMemoryProvider:
    name = "fake-agent-memory"
    is_initialized = False
    last_init_kwargs = None
    available = True

    def __init__(
        self,
        *,
        base_url=None,
        config_path=None,
        config_dict=None,
        security_provider=None,
        api_key="",
        user_id="",
        agent_id="",
        space="",
        identity_org="local",
        identity_user="developer",
        **_kwargs,
    ):
        _FakeAgentMemoryProvider.last_init_kwargs = {
            "base_url": base_url,
            "config_path": config_path,
            "config_dict": config_dict,
            "security_provider": security_provider,
            "api_key": api_key,
            "user_id": user_id,
            "agent_id": agent_id,
            "space": space,
            "identity_org": identity_org,
            "identity_user": identity_user,
            **_kwargs,
        }

    @staticmethod
    def is_available() -> bool:
        return _FakeAgentMemoryProvider.available


@pytest.fixture(autouse=True)
def _stubs(monkeypatch):
    """Fake rail/provider + hermetic env."""
    _FakeJiuwenRail.last_args = None
    _FakeAgentMemoryProvider.last_init_kwargs = None
    _FakeAgentMemoryProvider.available = True

    # The pinned openjiuwen may not export JiuwenMemoryRail at all (the builder
    # then disables the variant). Inject the stub unconditionally so the
    # builder's lazy from-import resolves it in either dependency state.
    monkeypatch.setattr(
        "openjiuwen.harness.rails.JiuwenMemoryRail", _FakeJiuwenRail, raising=False
    )

    # Patch the provider class on the (module-level imported, hence cached)
    # real adapter module — the builder's lazy from-import then resolves the
    # fake without touching the import machinery.
    monkeypatch.setattr(adapter_mod, "AgentMemoryMemoryProvider", _FakeAgentMemoryProvider)

    for env in (
        "JIUWEN_MEMORY_MODE",
        "JIUWEN_MEMORY_BASE_URL",
        "JIUWEN_MEMORY_API_KEY",
        "JIUWEN_MEMORY_TEAM_PREFETCH_TIMEOUT",
        "JIUWEN_MEMORY_VIDEO_ROOTS",
        "VIDEO_ENABLED",
        "AUDIO_ENABLED",
        "VIDEO_MODEL_NAME",
        "ASR_MODEL_NAME",
    ):
        monkeypatch.delenv(env, raising=False)
    yield


def _cfg(jiuwen: dict) -> dict:
    """A full-shaped config with the jiuwen builtin section."""
    return {"memory": {"builtin": {"provider": "jiuwen", "jiuwen": jiuwen}}}


# ---------------------------------------------------------------------------
# mode resolution
# ---------------------------------------------------------------------------

def test_default_mode_is_local():
    assert jrb.get_jiuwen_builtin_mode(_cfg({})) == "local"


def test_sdk_mode_selected_from_config():
    assert jrb.get_jiuwen_builtin_mode(_cfg({"mode": "sdk"})) == "sdk"


def test_sdk_mode_env_override(monkeypatch):
    monkeypatch.setenv("JIUWEN_MEMORY_MODE", "sdk")
    assert jrb.get_jiuwen_builtin_mode(_cfg({})) == "sdk"


def test_unknown_mode_falls_back_to_local():
    assert jrb.get_jiuwen_builtin_mode(_cfg({"mode": "socks"})) == "local"


@pytest.mark.asyncio
async def test_local_video_tool_uses_host_session(monkeypatch):
    from jiuwenswarm.server.runtime.attachments import memory_video

    provider = jrb._instantiate_memory_provider(
        _cfg({}), options={"connection": "local"}, markdown_root=None,
        scene="agent", provider_options={}, agent_id="main_agent",
    )
    client, scope = object(), object()
    monkeypatch.setattr(provider, "_video_tools_enabled", lambda: True)
    monkeypatch.setattr(provider, "_ensure_client", lambda: client)
    monkeypatch.setattr(provider, "bound_scope", lambda: scope, raising=False)
    submit = AsyncMock(return_value='{"job_id":"job"}')
    monkeypatch.setattr(memory_video, "submit_chat_video", submit)
    args = {"uri": "file:///video.mp4", "session_id": "untrusted"}
    with provider.bind_system_memory_turn("web_one", "turn"):
        result = await provider.handle_tool_call("agent_memory_video_submit", args)
    submit.assert_awaited_once_with(
        client, scope, "web_one", {**args, "project": "default"}, local_home=None,
    )
    assert json.loads(result) == {"job_id": "job"}
    monkeypatch.setattr(jrb, "memory_tool_allowed", lambda name: False)
    denied = await provider.handle_tool_call("agent_memory_video_submit", args)
    assert json.loads(denied)["success"] is False
    assert submit.await_count == 1


@pytest.mark.asyncio
async def test_local_task_tool_normalizes_legacy_error(monkeypatch):
    upstream = AsyncMock(return_value='{"error":"provider not initialized"}')
    monkeypatch.setattr(_FakeAgentMemoryProvider, "handle_tool_call", upstream, raising=False)
    provider = jrb._instantiate_memory_provider(
        _cfg({"mode": "local"}), options={"connection": "local"}, markdown_root=None,
        scene="agent", provider_options={}, agent_id="main_agent",
    )
    ctx = SimpleNamespace(extra={}, session=None, inputs=SimpleNamespace(conversation_id="chat-id"))
    provider.enter_memory_turn(ctx, create=True)
    try:
        args = {"request": {"operation": "find"}}
        result = await provider.handle_tool_call("agent_memory_continuity_task", args)
        upstream.assert_awaited_once_with("agent_memory_continuity_task", args, host_session_id="chat-id")
        assert json.loads(result) == {"success": False, "error": "provider not initialized"}
    finally:
        provider.leave_memory_turn(ctx)


@pytest.mark.parametrize(
    ("connection", "options", "inject_guidance"),
    [
        ("local", {"connection": "local"}, True),
        ("http", {"base_url": "http://127.0.0.1:8137"}, False),
        ("sdk", {"config_dict": {}}, False),
    ],
)
def test_continuity_task_guidance_is_added_only_for_local_connection(
    monkeypatch, connection, options, inject_guidance,
):
    base_schemas = [
        {"name": "agent_memory_continuity_task", "description": "Base task description"},
        {"name": "agent_memory_search", "description": "Search description"},
    ]
    monkeypatch.setattr(
        _FakeAgentMemoryProvider,
        "get_tool_schemas",
        lambda _self: base_schemas,
        raising=False,
    )
    provider = jrb._instantiate_memory_provider(
        _cfg({"mode": connection}), options=options, markdown_root=None,
        scene="agent", provider_options={}, agent_id="main_agent",
    )

    schemas = provider.get_tool_schemas()
    by_name = {schema["name"]: schema for schema in schemas}
    task_description = by_name["agent_memory_continuity_task"]["description"]

    if inject_guidance:
        assert "Base task description" in task_description
        assert "一个会话同一时刻最多只能有一个正在绑定的任务" in task_description
    else:
        assert task_description == "Base task description"
    assert by_name["agent_memory_search"]["description"] == "Search description"


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [RuntimeError, asyncio.CancelledError])
async def test_local_turn_ids_survive_aborted_and_overlapping_invokes(monkeypatch, failure):
    prefetch = AsyncMock(return_value="")
    sync = AsyncMock(return_value=None)
    monkeypatch.setattr(_FakeAgentMemoryProvider, "prefetch", prefetch, raising=False)
    monkeypatch.setattr(_FakeAgentMemoryProvider, "sync_turn", sync, raising=False)
    provider = jrb._instantiate_memory_provider(
        _cfg({"mode": "local"}), options={"connection": "local"}, markdown_root=None,
        scene="agent", provider_options={}, agent_id="main_agent",
    )

    class Rail:
        _provider = provider

        async def before_invoke(self, ctx):
            if ctx.inputs.query == "fail":
                raise failure()

        async def before_model_call(self, ctx):
            await provider.prefetch(ctx.inputs.query)

        async def after_invoke(self, ctx):
            ctx.extra["write"] = asyncio.create_task(provider.sync_turn(ctx.inputs.query, "reply"))

    def callback(query):
        return SimpleNamespace(
            extra={}, session=None, inputs=SimpleNamespace(conversation_id="shared", query=query),
        )

    rail = jrb._with_local_memory_turn(Rail)()
    aborted = callback("fail")
    with pytest.raises(failure):
        await rail.before_invoke(aborted)
    assert aborted.extra == {}
    # A later BEFORE_INVOKE callback can abort the chain without firing AFTER_INVOKE.
    await rail.before_invoke(callback("abandoned"))

    first_ready = asyncio.Event()
    second_ready = asyncio.Event()

    async def turn(query, ready, peer_ready):
        ctx = callback(query)
        await rail.before_invoke(ctx)
        ready.set()
        await peer_ready.wait()
        await rail.before_model_call(callback(query))  # Separate inner callback context.
        await rail.after_invoke(ctx)
        await ctx.extra["write"]
        assert set(ctx.extra) == {"write"}

    await asyncio.wait_for(asyncio.gather(
        turn("first", first_ready, second_ready), turn("second", second_ready, first_ready),
    ), timeout=2)
    recalls = {call.args[0]: call.kwargs for call in prefetch.await_args_list}
    writes = {call.args[0]: call.kwargs for call in sync.await_args_list}
    assert set(recalls) == set(writes) == {"first", "second"}
    for query in recalls:
        assert recalls[query]["host_session_id"] == writes[query]["host_session_id"] == "shared"
        assert recalls[query]["event_id"] == writes[query]["event_id"]
    assert recalls["first"]["event_id"] != recalls["second"]["event_id"]


# ---------------------------------------------------------------------------
# build: http mode (unchanged behavior)
# ---------------------------------------------------------------------------

def test_http_mode_builds_network_provider():
    rail = jrb.build_jiuwen_memory_rail(_cfg({"mode": "http", "base_url": "http://127.0.0.1:8137"}))
    assert isinstance(rail, _FakeJiuwenRail)
    init = _FakeAgentMemoryProvider.last_init_kwargs
    assert init["base_url"] == "http://127.0.0.1:8137"
    assert init["config_path"] is None
    assert init["identity_org"] == "local"
    assert rail.PREFETCH_TIMEOUT == 6.0
    # rail wiring: cross-session sharing default
    assert _FakeJiuwenRail.last_args["session_id"] == ""
    assert _FakeJiuwenRail.last_args["session_end_extract"] is False


@pytest.mark.parametrize("value", [None, "", "oops", "0", "-1", "nan", "inf"])
def test_invalid_team_timeout_preserves_default(monkeypatch, value):
    if value is not None:
        monkeypatch.setenv("JIUWEN_MEMORY_TEAM_PREFETCH_TIMEOUT", value)
    assert jrb._team_prefetch_timeout() is None


@pytest.mark.asyncio
async def test_trusted_team_timeout_applies_only_to_index_search(monkeypatch):
    import httpx

    monkeypatch.setenv("JIUWEN_MEMORY_TEAM_PREFETCH_TIMEOUT", "75.5")
    options = {
        "base_url": "http://memory:8137", "identity_org": "org", "identity_user": "user",
        "api_key": "test", "trusted_headers": {"X-Space-Id": "bot"},
    }

    async def initialize(self):
        self._http = SimpleNamespace(event_hooks={"request": []})

    async def read_timeout(client, path="/v1/search", read=30.0):
        timeout = {"read": read, "connect": 5.0, "write": 20.0, "pool": 1.0}
        request = httpx.Request(
            "POST", options["base_url"] + path, headers={"X-Space-Id": "other"},
            extensions={"timeout": timeout.copy()},
        )
        for hook in client._http.event_hooks["request"]:
            await hook(request)
        assert request.headers["X-Space-Id"] == "bot"
        actual = request.extensions["timeout"]
        assert actual == {**timeout, "read": actual["read"]}
        return actual["read"]

    monkeypatch.setattr(adapter_mod._HttpClient, "initialize", initialize)
    client = jrb.trusted_http_client(options, {"team": "user:team"})
    await client.initialize()

    class TeamRail(_FakeJiuwenRail):
        PREFETCH_TIMEOUT = 6.0

    monkeypatch.setitem(jrb.SCENE_FACTORIES, "team", lambda *_: jrb.MemoryRailSpec(TeamRail))
    monkeypatch.setattr(jrb, "memory_connection_options", lambda *a, **kw: (options, None))
    rail = jrb.build_jiuwen_memory_rail(_cfg({"mode": "http"}), scene="team")
    rail._provider = rail.provider
    rail._provider._client = client
    assert client.team_prefetch_timeout is None and rail.PREFETCH_TIMEOUT == 6.0
    assert await read_timeout(client) == 30.0
    client.collective_index = True
    assert client.team_prefetch_timeout == 75.5 and rail.PREFETCH_TIMEOUT == 76.5
    assert await read_timeout(client) == 75.5
    assert await read_timeout(client, read=90.0) == 90.0
    assert await read_timeout(client, read=None) is None
    assert await read_timeout(client, path="/v1/add") == 30.0
    personal = jrb.trusted_http_client(options, {"project": "user:default"})
    await personal.initialize()
    personal.collective_index = True
    assert await read_timeout(personal) == 30.0


@pytest.mark.parametrize("settings,env_key,expected", [
    ({}, "env-test-key", "env-test-key"),
    ({"api_key": ""}, "env-test-key", "env-test-key"),
    ({"api_key": None}, "env-test-key", "env-test-key"),
    ({"api_key": "encrypted-test-key"}, "env-test-key", "config-test-key"),
    ({"api_key": "plaintext-test-key"}, "env-test-key", "plaintext-test-key"),
    ({"api_key": ""}, "", ""),
])
def test_http_provider_preserves_key_fallback_and_decryption(monkeypatch, caplog, settings, env_key, expected):
    monkeypatch.setenv("JIUWEN_MEMORY_API_KEY", env_key)

    def decrypt(value):
        if value == "encrypted-test-key":
            return "config-test-key"
        raise ValueError(f"Cannot decrypt {value}")

    crypto = SimpleNamespace(decrypt=Mock(side_effect=decrypt))
    monkeypatch.setattr("jiuwenswarm.common.security.base_crypto.get_crypto_provider", lambda: crypto)

    rail = jrb.build_jiuwen_memory_rail(_cfg({"mode": "http", **settings}))

    assert isinstance(rail, _FakeJiuwenRail)
    assert _FakeAgentMemoryProvider.last_init_kwargs["api_key"] == expected
    if not settings.get("api_key"):
        crypto.decrypt.assert_not_called()
    assert "Cannot decrypt" not in caplog.text
    assert "plaintext-test-key" not in caplog.text


# ---------------------------------------------------------------------------
# build: sdk mode
# ---------------------------------------------------------------------------

def test_sdk_bare_uses_provider_builtin_default():
    """sdk + 无内联 sdk dict：provider 自填内置 agent 默认装配。"""
    rail = jrb.build_jiuwen_memory_rail(_cfg({"mode": "sdk"}))
    assert isinstance(rail, _FakeJiuwenRail)
    init = _FakeAgentMemoryProvider.last_init_kwargs
    root = init["config_dict"]["markdown_store"]["default"]["params"]["root"]
    assert root.replace("\\", "/").endswith("/agent/workspace")
    assert init["config_path"] is None
    assert not init["base_url"]
    assert init["security_provider"] is not None  # mem2.0 进程内身份 fail-closed
    assert _FakeJiuwenRail.last_args["user_id"] == "__default__"
    assert _FakeJiuwenRail.last_args["session_id"] == ""


def test_sdk_inline_config_dict_passthrough():
    """sdk + 内联 sdk dict：整份 dict 直传 provider（config_path 被忽略）。"""
    rail = jrb.build_jiuwen_memory_rail(
        _cfg({"mode": "sdk", "sdk": {"globals": {"llm_model": "inline-model"}}})
    )
    assert isinstance(rail, _FakeJiuwenRail)
    init = _FakeAgentMemoryProvider.last_init_kwargs
    assert init["config_path"] is None
    assert not init["base_url"]
    passed = init["config_dict"]
    assert passed["globals"]["llm_model"] == "inline-model"
    # 空凭证字段就地填入 jiuwenswarm 真源（可能为空串），不破坏内联值
    assert "llm_api_key" in passed["globals"]
    assert "config_path" not in passed


@pytest.mark.parametrize("mode", ["sdk", "http"])
@pytest.mark.parametrize("agent_id,expected", [("cfg-agent", "cfg-agent"), (None, "main_agent")])
def test_configured_memory_identity_overrides_runtime_name(mode, agent_id, expected):
    cfg = _cfg({"mode": mode, "agent_id": agent_id})
    rail = jrb.build_jiuwen_memory_rail(cfg, agent_name="run-agent")
    assert isinstance(rail, _FakeJiuwenRail)
    assert _FakeJiuwenRail.last_args["agent_id"] == expected
    assert _FakeAgentMemoryProvider.last_init_kwargs["agent_id"] == expected
    assert jrb.jiuwen_builtin_config_fingerprint(cfg, agent_name="run-agent") == (
        jrb.jiuwen_builtin_config_fingerprint(cfg, agent_name="another-agent")
    )


def test_sdk_portal_video_globals_passthrough(tmp_path):
    video_settings = {
        "local_media_roots": [{"scope": {"org": "local"}, "root": str(tmp_path)}],
        "asr_base_url": "https://asr.example.invalid/v1",
        "asr_model": "asr-model",
        "asr_api_key": None,
        "video_base_url": "https://video.example.invalid/v1",
        "video_model": "video-model",
        "video_api_key": "",
    }
    config = _cfg({"mode": "sdk", "sdk": {"globals": dict(video_settings)}})
    rail = jrb.build_jiuwen_memory_rail(config)
    assert isinstance(rail, _FakeJiuwenRail)
    forwarded = _FakeAgentMemoryProvider.last_init_kwargs["config_dict"]["globals"]
    assert {key: forwarded[key] for key in video_settings} == video_settings


def _web_tool_config() -> dict:
    return {
        "permissions": {"enabled": False, "mode": "manual"},
        "models": {
            kind: {
                "enabled": True,
                "model_client_config": {
                    "client_provider": "OpenAI",
                    "api_base": f"https://{kind}.example.invalid/v1",
                    "api_key": f"{kind}-test-key",
                    "model_name": f"{kind}-test-model",
                },
            }
            for kind in ("video", "audio")
        },
    }


def test_web_settings_assemble_sdk_video_with_exact_scope(tmp_path):
    local_media = pytest.importorskip("jiuwen_memory.common.security.protection.local_media")
    from jiuwen_memory.api import Scope
    from jiuwen_memory.common.errors import PermissionDeniedError

    config = _cfg({
        "mode": "sdk", "scope_id": "org", "space": "space", "user_id": "user", "session_id": "session", "agent_id": "memory-agent",
    })
    project = tmp_path / "project"
    project.mkdir()
    media = jrb.get_jiuwen_sdk_media_globals(
        config, _web_tool_config(), workspace=str(project), agent_name="run-agent",
    )
    assert jrb.build_jiuwen_memory_rail(config, "run-agent", sdk_media_globals=media)
    forwarded = _FakeAgentMemoryProvider.last_init_kwargs["config_dict"]
    assembled = adapter_mod._merge_config_over_default(forwarded)
    assert assembled["asr"]["video"]["params"] == {
        "asr_base_url": "https://audio.example.invalid/v1",
        "asr_api_key": "audio-test-key",
        "asr_model": "audio-test-model",
    }
    video = assembled["llm"]["video_vision"]["params"]
    assert video["llm_base_url"] == "https://video.example.invalid/v1"
    assert video["llm_api_key"] == "video-test-key"
    assert video["llm_model"] == "video-test-model"
    normalizer = assembled["normalizer"]["default"]["params"]["routes"]["video"]["params"]
    imports = local_media.LocalMediaImports(normalizer["local_media_roots"])
    scope = Scope(org="org", space="space", user="user", agent="memory-agent", session="session")
    inside = project / "inside.mp4"
    outside = tmp_path / "outside.mp4"
    inside.touch()
    outside.touch()
    assert imports.preflight_video(inside.as_uri(), scope) == inside.as_uri()
    with pytest.raises(PermissionDeniedError):
        imports.preflight_video(outside.as_uri(), scope)
    with pytest.raises(PermissionDeniedError):
        imports.preflight_video(
            inside.as_uri(), Scope(org="org", space="space", user="user", agent="other", session="session"),
        )


def test_web_model_settings_preserve_deployment_import_roots(tmp_path, monkeypatch):
    deployed_root = tmp_path / "deployed"
    deployed_root.mkdir()
    roots = [{"scope": {"org": "__default__"}, "root": str(deployed_root)}]
    config = _cfg({"mode": "sdk", "sdk": {"globals": {"local_media_roots": roots}}})
    media = jrb.get_jiuwen_sdk_media_globals(config, _web_tool_config(), workspace=str(tmp_path), agent_name=None)
    assert media["video_model"] == "video-test-model"
    assert "local_media_roots" not in media
    assert jrb.build_jiuwen_memory_rail(config, sdk_media_globals=media)
    assert _FakeAgentMemoryProvider.last_init_kwargs["config_dict"]["globals"]["local_media_roots"] == roots

    monkeypatch.setenv("JIUWEN_MEMORY_VIDEO_ROOTS", json.dumps(roots))
    media = jrb.get_jiuwen_sdk_media_globals(
        _cfg({"mode": "sdk"}), _web_tool_config(), workspace=str(tmp_path), agent_name=None,
    )
    assert media["asr_model"] == "audio-test-model"
    assert "local_media_roots" not in media


@pytest.mark.parametrize("deployment_source", ["inline", "env", "workspace"])
def test_video_upload_root_preserves_effective_import_roots(tmp_path, monkeypatch, deployment_source):
    local_media = pytest.importorskip("jiuwen_memory.common.security.protection.local_media")
    from jiuwen_memory.api import Scope
    from jiuwen_memory.common.errors import PermissionDeniedError

    workspace = tmp_path / "workspace"
    workspace.mkdir()

    sessions = tmp_path / "sessions"
    uploads = sessions / "web_session" / "uploads"
    uploads.mkdir(parents=True)
    monkeypatch.setattr(paths, "get_agent_sessions_dir", lambda: sessions)
    scope = {"org": "org", "space": "space", "user": "user", "agent": "memory-agent", "session": "memory-session"}
    roots = [{"scope": scope, "root": str(workspace)}]
    jiuwen = {"mode": "sdk", "scope_id": "org", "space": "space", "user_id": "user", "session_id": "memory-session", "agent_id": "memory-agent"}
    if deployment_source == "inline":
        jiuwen["sdk"] = {"globals": {"local_media_roots": roots}}
    elif deployment_source == "env":
        monkeypatch.setenv("JIUWEN_MEMORY_VIDEO_ROOTS", json.dumps(roots))
    media = jrb.get_jiuwen_sdk_media_globals(
        _cfg(jiuwen), _web_tool_config(), workspace=str(workspace), agent_name="run-agent",
        session_upload_root=uploads,
    )
    assert media["local_media_roots"] == [*roots, {"scope": scope, "root": str(sessions)}]
    imports = local_media.LocalMediaImports(media["local_media_roots"])
    uploaded = uploads / "demo.mp4"
    uploaded.touch()
    unrelated = tmp_path / "unrelated.mp4"
    unrelated.touch()
    assert imports.preflight_video(uploaded.as_uri(), Scope(**scope)) == uploaded.as_uri()
    with pytest.raises(PermissionDeniedError):
        imports.preflight_video(unrelated.as_uri(), Scope(**scope))


def test_resolved_incomplete_models_keep_session_media_roots(tmp_path, monkeypatch):
    sessions = tmp_path / "sessions"
    monkeypatch.setattr(paths, "get_agent_sessions_dir", lambda: sessions)
    monkeypatch.setenv("VIDEO_MODEL_NAME", "env-only-video")
    monkeypatch.setenv("ASR_MODEL_NAME", "env-only-asr")
    roots = [{"scope": {"org": "__default__"}, "root": str(tmp_path)}]
    monkeypatch.setenv("JIUWEN_MEMORY_VIDEO_ROOTS", json.dumps(roots))
    config = _cfg({"mode": "sdk"})
    runtime = {
        "models": {
            "video": {"model_client_config": {"model_name": "deploy-video"}},
            "audio": {"model_client_config": {"model_name": "deploy-audio"}},
        },
    }

    media = jrb.get_jiuwen_sdk_media_globals(
        config, runtime, workspace=None, agent_name=None, allow_session_uploads=True,
    )
    assert media["local_media_roots"] == [*roots, {"scope": jrb.get_jiuwen_memory_scope(config), "root": str(sessions)}]
    assert "video_model" not in media
    assert "asr_model" not in media

    runtime["models"]["video"]["enabled"] = False
    runtime["models"]["audio"]["enabled"] = False
    assert jrb.get_jiuwen_sdk_media_globals(
        config, runtime, workspace=None, agent_name=None, allow_session_uploads=True,
    ) == {}

    monkeypatch.delenv("VIDEO_MODEL_NAME")
    monkeypatch.delenv("ASR_MODEL_NAME")
    assert jrb.get_jiuwen_sdk_media_globals(
        config, {"models": {}}, workspace=None, agent_name=None, allow_session_uploads=True,
    ) == {}


@pytest.mark.parametrize(("disabled_kind", "prefix"), [("audio", "asr"), ("video", "video")])
def test_web_model_settings_can_use_deployment_fallback(tmp_path, disabled_kind, prefix):
    pytest.importorskip("jiuwen_memory.common.security.protection.local_media")
    fallback = {
        f"{prefix}_base_url": "https://deployment.example.invalid/v1",
        f"{prefix}_model": "deployment-model",
        f"{prefix}_api_key": "deployment-test-key",
    }
    config = _cfg({"mode": "sdk", "sdk": {"globals": fallback}})
    web_config = _web_tool_config()
    web_config["models"][disabled_kind]["enabled"] = False

    media = jrb.get_jiuwen_sdk_media_globals(config, web_config, workspace=str(tmp_path), agent_name=None)
    assert media["local_media_roots"][0]["root"] == str(tmp_path.resolve())
    assert not fallback.keys() & media.keys()
    assert jrb.build_jiuwen_memory_rail(config, sdk_media_globals=media)
    assembled = adapter_mod._merge_config_over_default(_FakeAgentMemoryProvider.last_init_kwargs["config_dict"])
    audio_model = assembled["asr"]["video"]["params"]["asr_model"]
    video_model = assembled["llm"]["video_vision"]["params"]["llm_model"]
    if disabled_kind == "audio":
        assert (audio_model, video_model) == ("deployment-model", "video-test-model")
    else:
        assert (audio_model, video_model) == ("audio-test-model", "deployment-model")


@pytest.mark.asyncio
async def test_memory_rail_rebuilds_for_web_media_settings_and_permission_changes(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep as deep

    sessions = tmp_path / "sessions"
    monkeypatch.setattr(paths, "get_agent_sessions_dir", lambda: sessions)
    config = _cfg({"mode": "sdk", "sdk": {"globals": {"llm_model": "text-model"}}})
    monkeypatch.setattr(deep, "get_config", lambda: config)
    monkeypatch.setattr(deep, "get_memory_mode", lambda _: "local")
    monkeypatch.setattr(deep, "is_builtin_memory_allowed", lambda _: True)
    monkeypatch.setattr(deep, "is_memory_enabled", lambda _mode, _config: True)

    adapter = object.__new__(deep.JiuWenSwarmDeepAdapter)
    adapter._memory_rail_lock = asyncio.Lock()
    adapter._instance = SimpleNamespace(register_rail=AsyncMock(), unregister_rail=AsyncMock())
    adapter._instance_overrides = {}
    adapter._enable_auto_permission = False
    adapter._sys_operation_card = SimpleNamespace(mode=deep.OperationMode.LOCAL)
    adapter._config_base_cache = _web_tool_config()
    adapter._agent_name = "run-agent"
    adapter._memory_media_workspace = str(tmp_path)
    adapter._memory_rail = None
    adapter._memory_embedding_fingerprint = ""
    adapter._drain_jiuwen_memory_rail = AsyncMock()

    await adapter._handle_memory_rail_by_config("team.design.normal")
    first = adapter._memory_rail
    globals_config = _FakeAgentMemoryProvider.last_init_kwargs["config_dict"]["globals"]
    assert globals_config["llm_model"] == "text-model"
    assert globals_config["local_media_roots"][0]["root"] == str(tmp_path.resolve())
    assert "video-test-key" not in adapter._memory_embedding_fingerprint
    assert config["memory"]["builtin"]["jiuwen"]["sdk"] == {"globals": {"llm_model": "text-model"}}

    await adapter._handle_memory_rail_by_config("team.design.normal")
    assert adapter._memory_rail is first
    adapter._config_base_cache["models"]["audio"]["model_client_config"]["api_key"] = "rotated"
    await adapter._handle_memory_rail_by_config("team.design.normal")
    adapter._instance.unregister_rail.assert_awaited_once_with(first)
    assert _FakeAgentMemoryProvider.last_init_kwargs["config_dict"]["globals"]["asr_api_key"] == "rotated"

    other_project = tmp_path / "other-project"
    other_project.mkdir()
    adapter._memory_media_workspace = str(other_project)
    await adapter._handle_memory_rail_by_config("team.design.normal")
    bindings = _FakeAgentMemoryProvider.last_init_kwargs["config_dict"]["globals"]["local_media_roots"]
    assert [binding["root"] for binding in bindings] == [str(other_project.resolve()), str(sessions)]

    adapter._config_base_cache["permissions"]["enabled"] = True
    await adapter._handle_memory_rail_by_config("team.design.normal")
    globals_config = _FakeAgentMemoryProvider.last_init_kwargs["config_dict"]["globals"]
    assert "local_media_roots" not in globals_config
    assert globals_config["video_api_key"] == "video-test-key"
    assert globals_config["asr_api_key"] == "rotated"

    roots = [{"scope": {"org": "__default__"}, "root": str(tmp_path)}]
    config["memory"]["builtin"]["jiuwen"]["sdk"]["globals"]["local_media_roots"] = roots
    await adapter._handle_memory_rail_by_config("team.design.normal")
    adapter._config_base_cache["models"]["video"]["model_client_config"]["api_key"] = "new-video-key"
    previous = adapter._memory_rail
    await adapter._handle_memory_rail_by_config("team.design.normal")
    assert adapter._memory_rail is not previous
    globals_config = _FakeAgentMemoryProvider.last_init_kwargs["config_dict"]["globals"]
    assert globals_config["local_media_roots"] == roots
    assert globals_config["video_api_key"] == "new-video-key"
    assert globals_config["asr_api_key"] == "rotated"

    adapter._config_base_cache["permissions"]["enabled"] = False
    for setting in ("auto_permission", "run_permissions_enabled"):
        adapter._enable_auto_permission = setting == "auto_permission"
        adapter._instance_overrides["run_permissions_enabled"] = setting == "run_permissions_enabled"
        media = adapter._jiuwen_memory_media_globals(_cfg({"mode": "sdk"}))
        assert "local_media_roots" not in media
        assert media["video_api_key"] == "new-video-key"
        assert media["asr_api_key"] == "rotated"
    adapter._instance_overrides.clear()

    adapter._enable_auto_permission = False
    adapter._config_base_cache["permissions"]["enabled"] = True
    assert "local_media_roots" not in adapter._jiuwen_memory_media_globals(config)
    adapter._config_base_cache["permissions"]["enabled"] = False
    media = adapter._jiuwen_memory_media_globals(config)
    assert media["local_media_roots"][-1]["root"] == str(sessions)
    await adapter._handle_memory_rail_by_config("agent")
    before_upload = adapter._memory_rail
    (sessions / "future-session" / "uploads").mkdir(parents=True)
    await adapter._handle_memory_rail_by_config("agent")
    assert adapter._memory_rail is before_upload

    adapter._config_base_cache["models"]["video"]["enabled"] = False
    adapter._config_base_cache["models"]["audio"]["enabled"] = False
    assert adapter._jiuwen_memory_media_globals(config) == {}
    adapter._config_base_cache["models"]["video"]["enabled"] = True
    adapter._sys_operation_card.mode = deep.OperationMode.SANDBOX
    assert adapter._jiuwen_memory_media_globals(config) == {}


# ---------------------------------------------------------------------------
# failure contract: None = memory disabled, never an error
# ---------------------------------------------------------------------------

def test_missing_adapter_class_returns_none(monkeypatch):
    # `from <adapter> import AgentMemoryMemoryProvider` raises ImportError when
    # the attribute is gone — the same builder branch as a missing package.
    monkeypatch.delattr(adapter_mod, "AgentMemoryMemoryProvider")
    assert jrb.build_jiuwen_memory_rail(_cfg({"mode": "sdk"})) is None


def test_provider_unavailable_returns_none():
    _FakeAgentMemoryProvider.available = False
    assert jrb.build_jiuwen_memory_rail(_cfg({"mode": "sdk"})) is None


# ---------------------------------------------------------------------------
# fingerprint: stable, and sensitive to every semantic change
# ---------------------------------------------------------------------------

def test_fingerprint_stable_for_equal_config():
    cfg = _cfg({"mode": "sdk"})
    assert jrb.jiuwen_builtin_config_fingerprint(cfg) == jrb.jiuwen_builtin_config_fingerprint(cfg)


@pytest.mark.parametrize("mode", ["http", "sdk"])
@pytest.mark.parametrize("key", ["scope_id", "space", "user_id", "agent_id", "session_id"])
def test_fingerprint_tracks_each_configured_identity_dimension(mode, key):
    cfg = _cfg({"mode": mode})
    before = jrb.jiuwen_builtin_config_fingerprint(cfg, agent_name="same-runtime")
    cfg["memory"]["builtin"]["jiuwen"][key] = "different"
    assert jrb.jiuwen_builtin_config_fingerprint(cfg, agent_name="same-runtime") != before


def test_fingerprint_sensitive_to_mode():
    sdk = jrb.jiuwen_builtin_config_fingerprint(_cfg({"mode": "sdk"}))
    http = jrb.jiuwen_builtin_config_fingerprint(_cfg({"mode": "http", "base_url": "http://x:1"}))
    assert sdk != http


def test_fingerprint_builtin_default_is_constant_marker():
    fp = jrb.jiuwen_builtin_config_fingerprint(_cfg({"mode": "sdk"}))
    assert "builtin-default" in fp


def test_fingerprint_distinguishes_builtin_and_inline_dict():
    bare = jrb.jiuwen_builtin_config_fingerprint(_cfg({"mode": "sdk"}))
    inline_fp = jrb.jiuwen_builtin_config_fingerprint(
        _cfg({"mode": "sdk", "sdk": {"globals": {"a": 1}}})
    )
    assert bare != inline_fp


def test_fingerprint_sensitive_to_inline_dict_content():
    cfg = _cfg({"mode": "sdk", "sdk": {"globals": {"a": 1}}})
    base = jrb.jiuwen_builtin_config_fingerprint(cfg)
    assert jrb.jiuwen_builtin_config_fingerprint(cfg) == base  # stable
    cfg["memory"]["builtin"]["jiuwen"]["sdk"]["globals"]["a"] = 2  # 内容变化
    assert jrb.jiuwen_builtin_config_fingerprint(cfg) != base


def test_fingerprint_sensitive_to_http_endpoint():
    a = jrb.jiuwen_builtin_config_fingerprint(_cfg({"mode": "http", "base_url": "http://a:1"}))
    b = jrb.jiuwen_builtin_config_fingerprint(_cfg({"mode": "http", "base_url": "http://b:1"}))
    assert a != b


def test_http_connection_and_fingerprint_agree_on_empty_api_key(monkeypatch):
    explicit = _cfg({"mode": "http", "api_key": ""})
    inherited = _cfg({"mode": "http"})
    monkeypatch.setenv("JIUWEN_MEMORY_API_KEY", "test-key")
    monkeypatch.setattr("jiuwenswarm.common.security.base_crypto.get_crypto_provider", lambda: None)

    explicit_options, _ = jrb.memory_connection_options(explicit)
    inherited_options, _ = jrb.memory_connection_options(inherited)
    assert explicit_options["api_key"] == inherited_options["api_key"] == "test-key"
    with_key = jrb.jiuwen_builtin_config_fingerprint(explicit)
    assert with_key == jrb.jiuwen_builtin_config_fingerprint(inherited)

    monkeypatch.delenv("JIUWEN_MEMORY_API_KEY")
    explicit_options, _ = jrb.memory_connection_options(explicit)
    inherited_options, _ = jrb.memory_connection_options(inherited)
    assert explicit_options["api_key"] == inherited_options["api_key"] == ""
    without_key = jrb.jiuwen_builtin_config_fingerprint(explicit)
    assert without_key == jrb.jiuwen_builtin_config_fingerprint(inherited)
    assert without_key != with_key


@pytest.mark.parametrize("mode", ["sdk", "http"])
@pytest.mark.asyncio
async def test_jiuwen_provider_uses_default_project_across_operations(monkeypatch, mode):
    prefetch = AsyncMock(return_value="")
    sync_turn = AsyncMock()
    tool = AsyncMock(return_value='{"success":true}')
    monkeypatch.setattr(_FakeAgentMemoryProvider, "prefetch", prefetch, raising=False)
    monkeypatch.setattr(_FakeAgentMemoryProvider, "sync_turn", sync_turn, raising=False)
    monkeypatch.setattr(_FakeAgentMemoryProvider, "handle_tool_call", tool, raising=False)
    provider = jrb.build_jiuwen_memory_rail(_cfg({"mode": mode})).provider

    await provider.prefetch("query", project=None)
    await provider.sync_turn("user", "assistant")
    assert prefetch.call_args.kwargs["project"] == sync_turn.call_args.kwargs["project"] == "default"
    await provider.prefetch("query", project="testMemory")
    await provider.sync_turn("user", "assistant", project="testMemory")
    assert prefetch.call_args.kwargs["project"] == sync_turn.call_args.kwargs["project"] == "testMemory"

    assert _FakeAgentMemoryProvider.last_init_kwargs["collective_coordinates"] == {"project": "default"}

    for tool_name in (
        "agent_memory_conclude", "agent_memory_search", "agent_memory_video_submit",
        "agent_memory_read_md_file", "agent_memory_edit_md_file", "agent_memory_delete_md_file",
    ):
        assert await provider.handle_tool_call(tool_name, {}) == tool.return_value
        tool.assert_awaited_with(tool_name, {"project": "default"})
    await provider.handle_tool_call("agent_memory_read_md_file", {"project": ""})
    tool.assert_awaited_with("agent_memory_read_md_file", {"project": ""})
    # Preserve an empty project for legacy document tools instead of injecting the default.
    await provider.handle_tool_call("agent_memory_delete_md_file", {"project": ""})
    tool.assert_awaited_with("agent_memory_delete_md_file", {"project": ""})
    await provider.handle_tool_call("agent_memory_conclude", {"project": "testMemory"})
    tool.assert_awaited_with("agent_memory_conclude", {"project": "testMemory"})
    pending = json.dumps({"status": "pending", "error": "Previous attempt failed"})
    tool.return_value = pending
    assert await provider.handle_tool_call("agent_memory_video_status", {"job_id": "ing-1"}) == pending


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [False, True], ids=["standard-failure", "legacy-error"])
async def test_sdk_memory_failure_reaches_tool_result_event(monkeypatch, legacy):
    from openjiuwen.core.foundation.tool import ToolExposure
    from openjiuwen.harness.tools.tool_discovery.tool_call import ToolCallTool

    rail_module = pytest.importorskip("openjiuwen.harness.rails.memory.jiuwen_memory_rail")
    memory_rail_class = getattr(rail_module, "JiuwenMemoryRail", None)
    if memory_rail_class is None:
        pytest.skip("Installed Core does not provide JiuwenMemoryRail")

    from jiuwenswarm.agents.harness.common.rails.stream_event_rail import JiuSwarmStreamEventRail
    from jiuwenswarm.agents.harness.common.rails.tool_retrieval_prompt_rail import ToolRetrievalPromptRail

    tool_name = "agent_memory_conclude"
    error = "AgentMemory add failed (server unavailable)."
    schema = {
        "name": tool_name,
        "parameters": {"type": "object", "properties": {"conclusion": {"type": "string"}}},
    }
    monkeypatch.setattr("openjiuwen.harness.rails.JiuwenMemoryRail", memory_rail_class)
    monkeypatch.setattr(_FakeAgentMemoryProvider, "get_tool_schemas", lambda self: [schema], raising=False)
    monkeypatch.setattr(
        _FakeAgentMemoryProvider, "handle_tool_call",
        AsyncMock(return_value=json.dumps({"error": error} if legacy else {"success": False, "error": error})),
        raising=False,
    )
    registered = {}

    def register(card, function):
        card.exposure = ToolExposure.DEFERRED
        registered[card.name] = function
        return SimpleNamespace(added=True)

    async def execute(*, tool_call, **_kwargs):
        result = await registered[tool_call.name].invoke(json.loads(tool_call.arguments))
        return [(result, SimpleNamespace(content=json.dumps(result)))]

    agent = SimpleNamespace(ability_manager=SimpleNamespace(
        add_ability=register, get=lambda name: registered[name].card, execute=execute,
    ))
    rail = jrb.build_jiuwen_memory_rail(_cfg({"mode": "sdk"}))
    rail.init(agent)
    args = {"conclusion": "Uses Python"}
    direct = await registered[tool_name].invoke(args)
    assert direct == {"success": False, "error": error}
    retrieval = ToolRetrievalPromptRail(toolkit=SimpleNamespace(deferred_tool_names={tool_name}))
    wrapper = await ToolCallTool(call_tool=retrieval._call_deferred_tool).invoke(
        {"name": tool_name, "args": args},
        _tool_callback_context=SimpleNamespace(agent=agent, extra={}),
    )
    assert wrapper.success is True
    assert wrapper.data["result"] == direct

    for name, result in ((tool_name, direct), ("tool_call", wrapper)):
        session = SimpleNamespace(write_stream=AsyncMock())
        call = SimpleNamespace(name=name, id="memory-call")
        assert await JiuSwarmStreamEventRail()._emit_tool_result(session, call, result)
        payload = session.write_stream.call_args.args[0].payload["tool_result"]
        assert payload["success"] is False
        assert payload["status"] == "error"
        assert payload["is_error"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("template_source", ["swarm", "core", "edited", "custom-root"])
async def test_sdk_initialize_archives_only_stock_workspace_memory(monkeypatch, tmp_path, template_source):
    from openjiuwen.harness.workspace.workspace import Workspace

    workspace = tmp_path / "agent" / "workspace"
    root = tmp_path / "custom" if template_source == "custom-root" else workspace
    target = root / "memory" / "MEMORY.md"
    target.parent.mkdir(parents=True)
    content = (
        paths.find_package_root() / "resources" / "agent" / "workspace" / "memory" / "MEMORY_EN.md"
    ).read_text(encoding="utf-8")
    if template_source == "core":
        templates = next(node["children"] for node in Workspace.get_default_directory("cn") if node["name"] == "memory")
        content = next(node["default_content"] for node in templates if node["name"] == "MEMORY.md")
    elif template_source == "edited":
        content += "\nI prefer Python.\n"
    target.write_text(content, encoding="utf-8")
    monkeypatch.setattr(paths, "get_agent_workspace_dir", lambda: workspace)
    monkeypatch.setattr(paths, "get_user_workspace_dir", lambda: tmp_path)

    archive_stock = template_source in ("swarm", "core")

    async def initialize():
        assert target.exists() is not archive_stock

    base_initialize = AsyncMock(side_effect=initialize)
    monkeypatch.setattr(_FakeAgentMemoryProvider, "initialize", base_initialize, raising=False)
    rail = jrb.build_jiuwen_memory_rail(_cfg({
        "mode": "sdk", "sdk": {"markdown_store": {"default": {"params": {"root": str(root)}}}},
    }))
    await rail.provider.initialize()
    base_initialize.assert_awaited_once()

    backups = list(target.parent.glob(".MEMORY.md.bootstrap-*.bak"))
    if archive_stock:
        assert len(backups) == 1
        assert backups[0].read_text(encoding="utf-8") == content
    else:
        assert not backups
        assert target.read_text(encoding="utf-8") == content


@pytest.mark.asyncio
async def test_jiuwen_rail_routes_same_named_projects_by_absolute_path(monkeypatch, tmp_path):
    rail_module = pytest.importorskip("openjiuwen.harness.rails.memory.jiuwen_memory_rail")
    rail_class = getattr(rail_module, "JiuwenMemoryRail", None)
    if rail_class is None:
        pytest.skip("Installed Core does not provide JiuwenMemoryRail")
    monkeypatch.setattr("openjiuwen.harness.rails.JiuwenMemoryRail", rail_class, raising=False)
    schema = {"name": "agent_memory_conclude", "parameters": {"properties": {
        "project": {"type": "string"}, "conclusion": {"type": "string"},
    }}}
    monkeypatch.setattr(_FakeAgentMemoryProvider, "get_tool_schemas", lambda self: [schema], raising=False)
    tool_handler = AsyncMock(return_value='{"result": "stored"}')
    monkeypatch.setattr(_FakeAgentMemoryProvider, "handle_tool_call", tool_handler, raising=False)
    monkeypatch.setattr(_FakeAgentMemoryProvider, "initialize", AsyncMock(), raising=False)
    prefetch = AsyncMock(return_value="")
    sync_finished = asyncio.Event()

    async def mark_synced(*_args, **_kwargs):
        sync_finished.set()

    sync_turn = AsyncMock(side_effect=mark_synced)
    monkeypatch.setattr(_FakeAgentMemoryProvider, "prefetch", prefetch, raising=False)
    monkeypatch.setattr(_FakeAgentMemoryProvider, "sync_turn", sync_turn, raising=False)

    rail = jrb.build_jiuwen_memory_rail(_cfg({"mode": "sdk"}))
    registrations = {}

    def register(card, function):
        registrations[card.name] = function
        return SimpleNamespace(added=True)

    agent = SimpleNamespace(ability_manager=SimpleNamespace(add_ability=register))
    rail.init(agent)
    tool = registrations["agent_memory_conclude"]
    coordinates = set()

    for parent in ("work", "archive"):
        sync_finished.clear()
        agent._jiuwenswarm_memory_project_dir = str(tmp_path / parent / "testMemory")
        ctx = SimpleNamespace(
            agent=agent, session=None, extra={},
            inputs=SimpleNamespace(query="Uses Python", messages=[], result={"output": "Saved"}),
        )
        await rail.before_invoke(ctx)
        await rail.before_model_call(ctx)
        await rail.after_invoke(ctx)
        await asyncio.wait_for(sync_finished.wait(), timeout=2)
        project = prefetch.call_args.kwargs["project"]
        assert project.split("-", 1)[0].casefold() == "testmemory"
        assert len(project.rsplit("-", 1)[1]) == 12
        assert sync_turn.call_args.kwargs["project"] == project
        await tool.invoke({"conclusion": "Uses Python"})
        assert tool_handler.call_args.args[1]["project"] == project
        coordinates.add(project)
    assert len(coordinates) == 2
    assert "description" not in schema["parameters"]["properties"]["project"]

    agent._jiuwenswarm_memory_project_dir = None
    agent._jiuwenswarm_project_dir = str(tmp_path / "chat-1")
    await tool.invoke({"conclusion": "General memory"})
    assert tool_handler.call_args.args[1]["project"] == "default"

    await tool._func(conclusion="Explicit group", project="testMemory")
    assert tool_handler.call_args.args[1]["project"] == "testMemory"


@pytest.mark.asyncio
async def test_work_memory_sync_does_not_hold_next_turn_open(monkeypatch, tmp_path):
    rail_module = pytest.importorskip("openjiuwen.harness.rails.memory.jiuwen_memory_rail")
    rail_class = getattr(rail_module, "JiuwenMemoryRail", None)
    if rail_class is None:
        pytest.skip("Installed Core does not provide JiuwenMemoryRail")
    monkeypatch.setattr("openjiuwen.harness.rails.JiuwenMemoryRail", rail_class, raising=False)
    started = asyncio.Event()
    release = asyncio.Event()
    writes = []

    async def sync_turn(query, output, *, project, **_identity):
        writes.append((query, output, project))
        if query == "first":
            started.set()
            await release.wait()

    factory = jrb._work_memory_spec({}, "").rail_factory
    provider = SimpleNamespace(sync_turn=sync_turn, shutdown=AsyncMock())
    rail = factory(provider)
    rail._initialized = True
    rail._turn_buffer = SimpleNamespace(finish=lambda ctx: (ctx.query, ctx.output))
    agent = SimpleNamespace(_jiuwenswarm_memory_project_dir=str(tmp_path / "first"))
    first = SimpleNamespace(agent=agent, query="first", output="one")
    second = SimpleNamespace(agent=agent, query="second", output="two")

    await rail.after_invoke(first)
    drain = None
    try:
        await asyncio.wait_for(started.wait(), timeout=1)
        agent._jiuwenswarm_memory_project_dir = str(tmp_path / "second")
        await asyncio.wait_for(rail.after_invoke(second), timeout=1)
        assert [write[0] for write in writes] == ["first"]
        agent._jiuwenswarm_memory_project_dir = str(tmp_path / "other")
        from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

        drain = asyncio.create_task(JiuWenSwarmDeepAdapter._drain_jiuwen_memory_rail(rail))
        await asyncio.sleep(0)
        assert not drain.done()
        provider.shutdown.assert_not_awaited()
        await rail.after_invoke(SimpleNamespace(agent=agent, query="during-close", output="ignored"))
        assert len(rail._pending_syncs) == 2
    finally:
        release.set()
        await asyncio.wait_for(rail.drain_pending_syncs(), timeout=1)
        if drain is not None:
            await asyncio.wait_for(drain, timeout=1)

    provider.shutdown.assert_awaited_once()
    await rail.after_invoke(SimpleNamespace(agent=agent, query="after-close", output="ignored"))
    assert not rail._pending_syncs
    assert writes == [
        ("first", "one", jrb.resolve_coding_memory_project_name(str(tmp_path / "first"))),
        ("second", "two", jrb.resolve_coding_memory_project_name(str(tmp_path / "second"))),
    ]


@pytest.mark.parametrize("scene", ["agent", "code", "team"])
def test_shared_video_root_admits_future_sessions_from_first_assembly(tmp_path, monkeypatch, scene):
    from jiuwen_memory.api import Scope
    from jiuwen_memory.common.errors import PermissionDeniedError
    from jiuwen_memory.common.security.protection.local_media import LocalMediaImports

    sessions = tmp_path / "tenant" / "agent" / "sessions"
    monkeypatch.setattr(paths, "get_agent_sessions_dir", lambda: sessions)
    monkeypatch.setitem(jrb.SCENE_FACTORIES, scene, lambda *_: jrb.MemoryRailSpec(_FakeJiuwenRail))
    config = {**_web_tool_config(), **_cfg({"mode": "sdk"})}
    assert not sessions.exists()
    assert jrb.build_jiuwen_memory_rail(config, scene=scene)
    forwarded = _FakeAgentMemoryProvider.last_init_kwargs["config_dict"]
    scope = jrb.get_jiuwen_memory_scope(config)
    assert forwarded["globals"]["local_media_roots"] == [{"scope": scope, "root": str(sessions)}]
    assembled = adapter_mod._merge_config_over_default(forwarded)
    route = assembled["normalizer"]["default"]["params"]["routes"]["video"]["params"]
    imports = LocalMediaImports(route["local_media_roots"])
    for name in ("session-a", "session-b"):
        uploads = sessions / name / "uploads"
        uploads.mkdir(parents=True)
        video = uploads / "clip.mp4"
        video.write_bytes(name.encode())
        assert imports.preflight_video(video.as_uri(), Scope(**scope)) == video.as_uri()
        with pytest.raises(PermissionDeniedError):
            imports.preflight_video(video.as_uri(), Scope(**{**scope, "user": "other"}))
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"outside")
    with pytest.raises(PermissionDeniedError):
        imports.preflight_video(outside.as_uri(), Scope(**scope))
    assert "sdk" not in config["memory"]["builtin"]["jiuwen"]


@pytest.mark.parametrize("permissions", [None, {"enabled": True}, {"enabled": False, "mode": "auto"}])
def test_shared_video_root_preserves_permission_gate(tmp_path, monkeypatch, permissions):

    sessions = tmp_path / "sessions"
    monkeypatch.setattr(paths, "get_agent_sessions_dir", lambda: sessions)
    config = {**_web_tool_config(), **_cfg({"mode": "sdk"}), "permissions": permissions}
    assert jrb.build_jiuwen_memory_rail(config)
    globals_config = _FakeAgentMemoryProvider.last_init_kwargs["config_dict"]["globals"]
    assert "local_media_roots" not in globals_config
    assert not sessions.exists()


@pytest.mark.parametrize("variant", ["http", "sandbox", "no-models", "invalid-roots"])
def test_shared_video_root_does_not_override_explicit_gates(tmp_path, monkeypatch, variant):

    sessions = tmp_path / "sessions"
    monkeypatch.setattr(paths, "get_agent_sessions_dir", lambda: sessions)
    config = {**_web_tool_config(), **_cfg({"mode": "sdk"})}
    kwargs = {}
    if variant == "http":
        config["memory"]["builtin"]["jiuwen"].update(mode="http", base_url="http://localhost:1")
    elif variant == "sandbox":
        kwargs["sdk_media_globals"] = {}
    elif variant == "no-models":
        config["models"] = {}
    else:
        monkeypatch.setenv("JIUWEN_MEMORY_VIDEO_ROOTS", "invalid-json")
    assert jrb.build_jiuwen_memory_rail(config, **kwargs)
    assert not sessions.exists()


def test_prefetch_dedupe_honors_ttl_and_capacity(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(jrb, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    cache = jrb._PrefetchDedupe(ttl=1.0, max_entries=2)
    assert cache.lookup(("a",)) == (False, "")
    cache.store(("a",), "")
    assert cache.lookup(("a",)) == (True, "")
    clock[0] += 1.5
    assert cache.lookup(("a",)) == (False, "")
    cache.store(("b",), "b")
    cache.store(("c",), "c")
    cache.store(("d",), "d")
    assert cache.lookup(("b",)) == (False, "")
    assert cache.lookup(("c",)) == (True, "c")
    assert cache.lookup(("d",)) == (True, "d")
    cache.clear()
    assert cache.lookup(("c",)) == (False, "")


@pytest.mark.parametrize("mode", ["sdk", "http"])
@pytest.mark.asyncio
async def test_repeated_prefetch_reuses_result_until_a_memory_write(monkeypatch, mode):
    prefetch = AsyncMock(return_value="recalled")
    sync_turn = AsyncMock()
    tool = AsyncMock(return_value='{"success":true}')
    monkeypatch.setattr(_FakeAgentMemoryProvider, "prefetch", prefetch, raising=False)
    monkeypatch.setattr(_FakeAgentMemoryProvider, "sync_turn", sync_turn, raising=False)
    monkeypatch.setattr(_FakeAgentMemoryProvider, "handle_tool_call", tool, raising=False)
    provider = jrb.build_jiuwen_memory_rail(_cfg({"mode": mode})).provider

    assert await provider.prefetch("query") == "recalled"
    assert await provider.prefetch("query") == "recalled"
    assert prefetch.await_count == 1

    assert await provider.prefetch("query", project="other") == "recalled"
    assert prefetch.await_count == 2

    await provider.sync_turn("user", "assistant")
    assert await provider.prefetch("query") == "recalled"
    assert prefetch.await_count == 3

    await provider.handle_tool_call("agent_memory_search", {})
    assert await provider.prefetch("query") == "recalled"
    assert prefetch.await_count == 4


@pytest.mark.parametrize("mode", ["sdk", "http"])
@pytest.mark.asyncio
async def test_prefetch_key_separates_recall_parameters(monkeypatch, mode):
    async def recall(query, **kwargs):
        return f"background={bool(kwargs.get('background'))};top_k={kwargs.get('top_k')}"

    prefetch = AsyncMock(side_effect=recall)
    monkeypatch.setattr(_FakeAgentMemoryProvider, "prefetch", prefetch, raising=False)
    provider = jrb.build_jiuwen_memory_rail(_cfg({"mode": mode})).provider

    assert await provider.prefetch("query", background=True, top_k=3) == "background=True;top_k=3"
    assert await provider.prefetch("query", top_k=10) == "background=False;top_k=10"
    assert await provider.prefetch("query", top_k=10) == "background=False;top_k=10"
    assert prefetch.await_count == 2


@pytest.mark.parametrize("mode", ["sdk", "http"])
@pytest.mark.asyncio
async def test_prefetch_in_flight_write_does_not_repopulate_cache(monkeypatch, mode):
    holder = {}
    calls = {"count": 0}

    async def recall(query, **kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            # Simulate a memory write completing while the prefetch is in flight.
            holder["provider"]._invalidate_prefetch()
            return "stale"
        return "fresh"

    prefetch = AsyncMock(side_effect=recall)
    monkeypatch.setattr(_FakeAgentMemoryProvider, "prefetch", prefetch, raising=False)
    provider = jrb.build_jiuwen_memory_rail(_cfg({"mode": mode})).provider
    holder["provider"] = provider

    assert await provider.prefetch("query") == "stale"
    assert await provider.prefetch("query") == "fresh"
    assert prefetch.await_count == 2
