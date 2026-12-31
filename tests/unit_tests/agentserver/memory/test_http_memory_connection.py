# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Explicit HTTP must not initialize or connect to Local memory."""

import asyncio
import importlib.metadata
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from jiuwenswarm.agents.harness.common.memory import jiuwen_rail_builder as builder
from jiuwenswarm.agents.harness.common.memory import local_connection, plugin
from jiuwenswarm.server.runtime import managed_memory_http as managed


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [None, "capability", "agent", "missing_hook", "register", "prompt"])
async def test_late_video_registration_keeps_text_tools(monkeypatch, caplog, failure):
    """Exercise the actual Core Rail even when the installed HTTP adapter is text-only."""
    from jiuwen_memory_adapter.jiuwenswarm.agent_memory_provider import AgentMemoryMemoryProvider

    async def initialize(self, **kwargs):
        self._initialized = True

    def fail(*args):
        raise RuntimeError("private-model-value")

    video = ["agent_memory_video_submit", "agent_memory_video_status"]
    text = "agent_memory_search"

    def schemas(self):
        names = [text, *video] if self.is_initialized else [text]
        return [{"name": name, "parameters": {"type": "object"}} for name in names]

    monkeypatch.setattr(AgentMemoryMemoryProvider, "initialize", initialize)
    monkeypatch.setattr(AgentMemoryMemoryProvider, "get_tool_schemas", schemas)
    config = {"memory": {"builtin": {"provider": "jiuwen", "jiuwen": {
        "mode": "http", "base_url": "http://127.0.0.1:1", "portal": {"enabled": False},
    }}}}
    rail = builder.build_jiuwen_memory_rail(config, scene="agent")
    provider = rail._provider
    registered = []
    prompts = []

    def add(card, tool):
        registered.append(card.name)
        return SimpleNamespace(added=True)

    rail.init(SimpleNamespace(ability_manager=SimpleNamespace(add_ability=add)))
    assert registered == [text]
    monkeypatch.setattr(provider, "_video_tools_enabled", fail if failure == "capability" else lambda: True)
    if failure == "agent":
        monkeypatch.setattr(rail, "_agent", None)
    if failure == "missing_hook":
        monkeypatch.setattr(rail, "_register_provider_tools", None)
    if failure == "register":
        monkeypatch.setattr(rail, "_register_provider_tools", fail)
    monkeypatch.setattr(rail, "_sync_memory_prompt", fail if failure == "prompt" else lambda: prompts.append(True))
    await provider.initialize()
    await provider.initialize()
    assert provider.is_initialized and not provider._registering_video
    assert provider.get_tool_schemas()[0]["name"] == text
    assert registered == ([text, *video] if failure in (None, "prompt") else [text])
    assert prompts == ([True] if failure is None else [])
    if failure:
        assert "video" in caplog.text.lower()
        assert "private-model-value" not in caplog.text


@pytest.mark.parametrize("host", ["hashing", {"target": "hashing", "params": {"embedder_dim": 64}}])
def test_mismatched_embedding_keeps_host_index(caplog, host):
    from jiuwenswarm.server.runtime.managed_memory_models import PortalModels

    models = object.__new__(PortalModels)
    models.saved = {"embedding": {"provider": "openai", "dimension": 1024, "api_key": "private-model-value"}}
    sdk = {"llm": {}, "globals": {"embedder_dim": 64}, "embedder": {"default": host}}
    defaults = models.apply(sdk)
    assert defaults["dimension"] == 64
    assert defaults["provider"] == defaults["model"] == "hashing"
    assert defaults["no_auth"] is True
    assert sdk["embedder"]["default"] is host
    assert "dimension" in caplog.text and "private-model-value" not in caplog.text


@pytest.mark.parametrize("deferred", [None, False, True], ids=["legacy", "declined", "enabled"])
def test_portal_video_pair_only_required_for_deferred_route(tmp_path, monkeypatch, deferred):
    """Check Swarm's attachment contract even when the pinned server lacks model settings."""
    from jiuwen_memory_adapter.jiuwenswarm import pipeline_profiles
    from jiuwen_memory_adapter.jiuwenswarm.agent_memory_provider import _agent_default_config
    from jiuwen_memory_entry.http_server.__main__ import HttpServer

    from jiuwenswarm.server.runtime.managed_memory_models import PortalModels

    hook = "configure_deferred_video_pipeline"
    configure = Mock(return_value=deferred)
    if deferred is None:
        monkeypatch.delattr(pipeline_profiles, hook, raising=False)
    else:
        monkeypatch.setattr(pipeline_profiles, hook, configure, raising=False)
    models = object.__new__(PortalModels)
    models.saved = {}
    models.store = object()
    server = SimpleNamespace(video_library=object(), configure_video_models=Mock())
    monkeypatch.setattr(HttpServer, "build_personal", Mock(return_value=server))
    sdk = _agent_default_config()
    sdk["globals"].update(video_archive={"root": str(tmp_path)}, embedder_dim=64)
    sdk["embedder"]["default"] = "hashing"
    managed._build_configured_server({}, {}, tmp_path, "test-key", sdk, models)
    if deferred is not None:
        configure.assert_called_once_with(sdk, [])
    server.configure_video_models.assert_called_once()
    kwargs = server.configure_video_models.call_args.kwargs
    assert kwargs["embedding_defaults"]["provider"] == "hashing"
    if deferred:
        assert kwargs["require_pair"] is True
    else:
        assert "require_pair" not in kwargs


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["settings", "attach"])
async def test_video_setup_failure_keeps_text_portal(tmp_path, monkeypatch, caplog, stage):
    from jiuwen_memory_entry.http_server.__main__ import HttpServer

    def broken_video(*args, **kwargs):
        raise ValueError("private-model-value")

    if stage == "settings":
        monkeypatch.setattr(builder, "_initial_sdk_media_globals", broken_video)
    elif hasattr(HttpServer, "configure_video_models"):
        monkeypatch.setattr(HttpServer, "configure_video_models", broken_video)
    else:
        pytest.skip("This release has no video model attachment hook")
    monkeypatch.setattr(managed, "_memory_root", lambda: tmp_path / "memory")
    manager = managed.ManagedMemoryHttp()
    monkeypatch.setattr(managed, "managed_memory_http", manager)
    options = {"mode": "http", "sdk": {
        "globals": {"embedder_dim": 64}, "embedder": {"default": "hashing"},
        "extractor": {"default": "keyword"}, "llm": {"default": "echo"},
    }}
    config = {"memory": {"builtin": {"provider": "jiuwen", "jiuwen": options}}}
    try:
        address = manager.start(config, options)["base_url"]
        _, url = await managed.open_bundled_memory_portal(config)
        token = parse_qs(urlsplit(url).fragment)["access"][0]
        async with httpx.AsyncClient(base_url=address, trust_env=False) as browser:
            health = await browser.get("/healthz")
            health.raise_for_status()
            assert not health.json().get("video_ingest")
            browser.headers.update({"Origin": address, "X-Memory-Portal-Browser": "1"})
            session = await browser.post("/portal/api/bootstrap", json={"token": token, "embedded": True})
            session.raise_for_status()
            browser.headers["X-Memory-Portal-Session"] = session.json()["session_token"]
            (await browser.post("/v1/read_config", json={})).raise_for_status()
            payload = {"content": "text after video failure", "scope": {}}
            added = (await browser.post("/v1/add", json=payload)).raise_for_status().json()
            listing = await browser.post("/v1/list", json={"extensions": {"personal": {}}})
            assert added[0]["id"] in {item["id"] for item in listing.raise_for_status().json()["items"]}
        assert "without video" in caplog.text and "private-model-value" not in caplog.text
    finally:
        manager.stop()


@pytest.mark.asyncio
async def test_personal_portal_models_persist_and_activate(tmp_path, monkeypatch):
    from jiuwen_memory_entry.http_server.__main__ import HttpServer

    if not hasattr(HttpServer, "configure_video_models"):
        pytest.skip("JiuwenMemory release lacks Portal video model settings")
    from jiuwen_memory_adapter.jiuwenswarm import pipeline_profiles

    hot = hasattr(pipeline_profiles, "configure_deferred_video_pipeline")
    monkeypatch.delenv("JIUWEN_MEMORY_VIDEO_ROOTS", raising=False)
    monkeypatch.setattr(managed, "_memory_root", lambda: tmp_path / "memory")
    manager = managed.ManagedMemoryHttp()
    monkeypatch.setattr(managed, "managed_memory_http", manager)
    options = {"mode": "http", "sdk": {
        "globals": {"embedder_dim": 64}, "embedder": {"default": "hashing"},
        "extractor": {"default": "keyword"}, "llm": {"default": "echo"},
    }}
    config = {"memory": {"builtin": {"provider": "jiuwen", "jiuwen": options}}}
    path = "/v1/portal-videos/settings"
    models = {
        name: {"model": name, "base_url": "https://example.invalid/v1",
               "api_key": "test-portal-secret", "no_auth": False}
        for name in ("vision", "asr", "embedding")
    }
    models["embedding"].update(provider="openai", local_path="", dimension=64)
    for phase in ("initial", "restart", "dimension_changed"):
        if phase == "dimension_changed":
            options["sdk"]["globals"]["embedder_dim"] = 128
        try:
            manager.start(config, options)
            address = manager.connection_options()["base_url"]
            _, url = await managed.open_bundled_memory_portal(config)
            token = parse_qs(urlsplit(url).fragment)["access"][0]
            async with httpx.AsyncClient(base_url=address, trust_env=False) as browser:
                browser.headers.update({"Origin": address, "X-Memory-Portal-Browser": "1"})
                assert (await browser.get(path)).status_code in (401, 403)
                bootstrap = await browser.post("/portal/api/bootstrap", json={"token": token, "embedded": True})
                bootstrap.raise_for_status()
                browser.headers["X-Memory-Portal-Session"] = bootstrap.json()["session_token"]
                response = await browser.get(path)
                response.raise_for_status()
                data = response.json()
                assert set(data["models"]) == set(models)
                assert data["models"]["embedding"]["dimension"] == 64
                assert "test-portal-secret" not in response.text
                if phase == "dimension_changed":
                    text_models = await browser.post("/v1/read_config", json={})
                    text_models.raise_for_status()
                    assert text_models.json()["instance"]["embedding_model"] != "embedding"
                    rejected = await browser.post(path, json={
                        "version": data["version"], "models": {"embedding": models["embedding"]},
                    })
                    assert rejected.status_code in (400, 422)
                    corrected = await browser.post(path, json={
                        "version": data["version"],
                        "models": {"embedding": {**models["embedding"], "dimension": 128}},
                    })
                    corrected.raise_for_status()
                    assert corrected.json()["models"]["embedding"]["dimension"] == 128
                elif phase == "restart":
                    assert not data["requires_restart"]
                    assert all(data["models"][key]["model"] == key for key in models)
                    assert all(item["key_configured"] for item in data["models"].values())
                    health = (await browser.get("/healthz")).json()
                    assert health["status"] == "ok"
                    if hot or "video_ingest" in health:
                        assert health["video_ingest"]
                    # Earlier Portal releases only report the pipeline via capabilities.
                    caps = (await browser.get("/v1/portal-videos/capabilities")).json()
                    assert caps["available"] and "native_video_pipeline" not in caps["missing"]
                    text_models = await browser.post("/v1/read_config", json={})
                    text_models.raise_for_status()
                    # Memory may describe unmanaged clients as read-only. The Portal hides that card.
                    assert not any(
                        field["writable"] and field["key"].startswith("llm.video_vision.")
                        for field in text_models.json()["fields"]
                    )
                    assert text_models.json()["instance"]["embedding_model"] == "embedding"
                    assert data["video_hot_update"]
                    paused = await browser.post(path, json={
                        "version": data["version"], "models": {"asr": {"enabled": False}},
                    })
                    paused.raise_for_status()
                    assert not (await browser.get("/healthz")).json().get("video_ingest")
                    caps = (await browser.get("/v1/portal-videos/capabilities")).json()
                    assert not caps["parse_enabled"] and "asr_disabled" in caps["missing"]
                else:
                    assert not (await browser.get("/healthz")).json().get("video_ingest")
                    assert data["video_hot_update"] is hot
                    for key, item in models.items():
                        result = await browser.post(path, json={"version": data["version"], "models": {key: item}})
                        result.raise_for_status()
                        assert "test-portal-secret" not in result.text
                        data = result.json()
                        assert bool((await browser.get("/healthz")).json().get("video_ingest")) == (
                            hot and key != "vision"
                        )
                    assert data["embedding_requires_restart"] and data["video_requires_restart"] is not hot
        finally:
            manager.stop()


@pytest.mark.asyncio
async def test_worker_warms_managed_http_before_first_session(tmp_path, monkeypatch):
    from jiuwenswarm.common import config as host_config
    from jiuwenswarm.server.runtime import memory_service
    from jiuwenswarm.server.worker import lifecycle

    config = {"memory": {"plugin": {"enabled": True}, "builtin": {"jiuwen": {
        "mode": "http", "sdk": {"embedder": {"default": "hashing"}, "globals": {"embedder_dim": 64},
                               "extractor": {"default": "keyword"}, "llm": {"default": "echo"}},
    }}}}
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    monkeypatch.delenv("JIUWEN_MEMORY_EXTERNAL_ENABLED", raising=False)
    monkeypatch.setattr(host_config, "get_config_raw", lambda: config)
    monkeypatch.setattr(host_config, "get_config", lambda: config)
    monkeypatch.setattr(plugin, "get_config", lambda: config)
    monkeypatch.setattr(managed, "_memory_root", lambda: tmp_path / "memory")
    listener = managed.ManagedMemoryHttp()
    monkeypatch.setattr(managed, "managed_memory_http", listener)
    monkeypatch.setattr(memory_service, "bundled_memory_service", memory_service.BundledMemoryService())
    send = httpx.AsyncClient.send
    searches = []

    async def observe(client, request, **kwargs):
        response = await send(client, request, **kwargs)
        if request.url.path == "/v1/search":
            searches.append((str(request.url), response.status_code))
        return response

    monkeypatch.setattr(httpx.AsyncClient, "send", observe)
    try:
        await lifecycle._prepare_bundled_memory_service()
        address = listener.status()["base_url"]
        assert searches == [(f"{address}/v1/search", 200)]
        options = await plugin.system_memory_options(config)
        assert options["base_url"] == address
        assert len(searches) == 1
    finally:
        await asyncio.to_thread(listener.stop)


@pytest.mark.asyncio
@pytest.mark.parametrize("scene", ["agent", "code", "team"])
async def test_explicit_http_uses_real_managed_http(tmp_path, monkeypatch, scene):

    def unexpected(*args, **kwargs):
        raise AssertionError("HTTP must not enter Local memory")

    for module in (plugin, builder):
        monkeypatch.setattr(module, "supports_local_memory", unexpected)
    monkeypatch.setattr(builder, "_with_local_memory_turn", unexpected)
    monkeypatch.setattr(local_connection, "ensure_local_memory_connection", unexpected)
    monkeypatch.setattr(local_connection, "_initialize_local_memory_service_home", unexpected)
    monkeypatch.setattr(local_connection, "sync_local_memory_default_model", unexpected)
    monkeypatch.setattr(managed.ManagedMemoryHttp, "_sync_local_model_settings", unexpected)
    monkeypatch.setattr(managed, "_memory_root", lambda: tmp_path / "memory")
    monkeypatch.setenv("JIUWEN_MEMORY_MODE", "local")
    config = {"memory": {"builtin": {"provider": "jiuwen", "jiuwen": {
        "mode": "http", "install_id": "old-install",
        "base_url": "http://127.0.0.1:1", "api_key": "stale-key", "agent_id": "main_agent",
        "sdk": {"embedder": {"default": "hashing"}, "globals": {"embedder_dim": 64},
                "extractor": {"default": "keyword"}, "llm": {"default": "echo"}},
    }}}}
    monkeypatch.setattr(managed, "get_config", lambda: config)
    manager = managed.ManagedMemoryHttp()
    monkeypatch.setattr(managed, "managed_memory_http", manager)
    provider = None
    try:
        managed.start_bundled_memory_http()
        assert managed.bundled_memory_available(config)
        assert not managed.bundled_memory_uses_local(config)
        options = plugin.resolve_memory_plugin_options(config)
        assert options["mode"] == "http"
        assert options["base_url"] == manager.status()["base_url"]
        assert options["api_key"] != "stale-key"
        assert not {"sdk", "config_dict", "connection", "install_id"}.intersection(options)
        config["memory"]["builtin"]["jiuwen"] = options
        rail = builder.build_jiuwen_memory_rail(
            config, scene=scene, project="http-regression",
            team_binding={"team": "rollback-team", "member": "main_agent"},
        )
        assert rail is not None
        provider = rail._provider
        await provider.initialize(scope_id="local", session_id="")
        assert provider.is_initialized
        assert provider.get_tool_schemas()
        if scene == "agent":
            tools = {}

            def register(card, tool):
                tools[card.name] = tool
                return SimpleNamespace(added=True)

            agent = SimpleNamespace(ability_manager=SimpleNamespace(add_ability=register))
            rail.init(agent)
            result = await tools["agent_memory_conclude"].invoke({"conclusion": "prefer dark theme"})
            assert result["success"], result
            search = tools["agent_memory_search"]
            result = await search.invoke({"query": "dark theme"})
            assert any("dark theme" in item["memory"] for item in result["results"]), result
            agent._jiuwenswarm_memory_project_dir = str(tmp_path / "other")
            other = await search.invoke({"query": "dark theme"})
            assert other["count"] == 0, other
            original = await search.invoke({"query": "dark theme", "project": "default"})
            assert any("dark theme" in item["memory"] for item in original["results"]), original
    finally:
        if provider is not None:
            await provider.shutdown()
        manager.stop()


@pytest.mark.asyncio
async def test_work_http_video_tools_after_rail_init(tmp_path, monkeypatch):
    from jiuwen_memory.common.normalizer.normalizer_impl.video_normalizer import VideoNormalizer
    from jiuwen_memory_adapter.jiuwenswarm.agent_memory_provider import _HttpClient
    from jiuwenswarm.common import paths
    from jiuwenswarm.server.runtime.attachments import video_attachments

    documents = tmp_path / "memory"
    sessions = tmp_path / "sessions"
    monkeypatch.setattr(paths, "get_agent_sessions_dir", lambda: sessions)
    monkeypatch.setattr(video_attachments, "get_agent_sessions_dir", lambda: sessions)
    monkeypatch.setattr(managed, "_memory_root", lambda: documents)
    monkeypatch.setattr(builder, "get_embed_config", lambda: {})
    monkeypatch.delenv("JIUWEN_MEMORY_VIDEO_ROOTS", raising=False)
    manager = managed.ManagedMemoryHttp()
    monkeypatch.setattr(managed, "managed_memory_http", manager)
    settings = {
        "mode": "http",
        "agent_id": "video_agent",
        "session_id": "video_session",
        "sdk": {
            "globals": {"embedder_dim": 64, "video_archive": False},
            "embedder": {"default": "hashing"}, "extractor": {"default": "keyword"},
            "llm": {"default": "echo"},
        },
    }
    config = {
        "permissions": {"enabled": False, "mode": "manual"},
        "models": {kind: {"enabled": True, "model_client_config": {
            "client_provider": "OpenAI", "api_key": "test", "model_name": kind,
            "api_base": "https://example.invalid/v1",
        }} for kind in ("audio", "video")},
        "memory": {"builtin": {"provider": "jiuwen", "jiuwen": settings}},
    }
    processed = []

    def process(_normalizer, path, run_root):
        assert path.is_relative_to(run_root)
        processed.append(path.read_bytes())
        return ([{"id": "clip", "time_range": [0, 1], "visual_summary": "violet sky"}],
                [{"task_id": "event", "time_span": [0, 1], "child_clip_ids": ["clip"],
                  "narrative_summary": "violet sunset"}])

    monkeypatch.setattr(VideoNormalizer, "_run_pipeline", process)
    tools = {}

    def register(card, tool):
        assert card.name not in tools
        tools[card.name] = tool
        return SimpleNamespace(added=True)

    provider = None
    try:
        manager.start(config, plugin.memory_http_server_options(config))
        config["memory"]["builtin"]["jiuwen"] = plugin.resolve_memory_plugin_options(config)
        rail = builder.build_jiuwen_memory_rail(config, scene="agent")
        assert rail is not None
        provider = rail._provider
        rail.init(SimpleNamespace(ability_manager=SimpleNamespace(add_ability=register)))
        assert "agent_memory_search" in tools and "agent_memory_video_submit" not in tools
        await provider.initialize(scope_id="local", agent_id=rail._agent_id, session_id=rail._session_id)
        if not hasattr(_HttpClient, "submit_video"):
            # The pinned 0.2.2 adapter is text-only, even when the service has video models.
            assert importlib.metadata.version("JiuwenMemory") == "0.2.2"
            assert provider.is_initialized and "agent_memory_search" in tools
            assert not {"agent_memory_video_submit", "agent_memory_video_status"}.intersection(tools)
            assert "agent_memory_video_submit" not in provider.system_prompt_block()
            return
        assert {"agent_memory_video_submit", "agent_memory_video_status"} <= tools.keys()
        assert "agent_memory_video_submit" in provider.system_prompt_block()
        video = sessions / "web_one" / "uploads" / "video.mp4"
        video.parent.mkdir(parents=True)
        video.write_bytes(b"video fixture")
        files = video_attachments.video_upload_prompt_files(
            {"uploaded_documents": [{"path": str(video)}]}, "web_one",
        )
        uri = {"uri": files["video_memory_attachments"]["videos"][0]["uri"]}
        submitted = await tools["agent_memory_video_submit"].invoke(uri)
        assert "job_id" in submitted, submitted
        repeated = await tools["agent_memory_video_submit"].invoke(uri)
        assert repeated["reused"] and repeated["job_id"] == submitted["job_id"]
        async with asyncio.timeout(10):
            while True:
                status = await tools["agent_memory_video_status"].invoke({"job_id": submitted["job_id"]})
                if status.get("status") not in {"pending", "running"}:
                    break
                await asyncio.sleep(0.02)
        assert status["status"] == "succeeded", status
        assert len(status["unit_ids"]) == 2
        assert "violet sunset" in (documents / "memory/default/MEMORY.md").read_text(encoding="utf-8")
        outside = tmp_path / "outside.mp4"
        outside.write_bytes(b"denied")
        refused = await tools["agent_memory_video_submit"].invoke({"uri": outside.as_uri()})
        assert refused["success"] is False and "job_id" not in refused
        assert processed == [b"video fixture"]
    finally:
        if provider is not None:
            await provider.shutdown()
        manager.stop()
