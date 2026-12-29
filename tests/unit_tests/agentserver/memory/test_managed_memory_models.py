"""Swarm changes and image settings share the managed Portal model store."""

import json

import pytest

from jiuwenswarm.server.runtime.managed_memory_models import PortalModels


def prepare_portal_models(config, root, *, host_config=None):
    models = PortalModels(root, {"org": "o", "user": "u"})
    models.seed(config, host_config or {})
    config["globals"].update(models.media_globals())
    return models.store, models.apply(config)


def configuration(tmp_path):
    return {
        "globals": {"local_media_roots": [{"scope": {"org": "o", "user": "u"}, "root": str(tmp_path)}],
                    "embedder_dim": 1024, "video_model": "vision", "video_base_url": "https://vision.test/v1",
                    "video_api_key": "vision-secret", "asr_model": "audio",
                    "asr_base_url": "https://audio.test/api/v1", "asr_api_key": "audio-secret",
                    "embedder_model": "embed", "embedder_base_url": "https://embed.test/v1",
                    "embedder_api_key": "embed-secret"},
        "llm": {"video_vision": {"target": "openai", "params": {"llm_temperature": 0.0}}},
        "asr": {"video": {"target": "token_plan", "params": {"timeout_seconds": 30}}},
        "embedder": {"default": {"target": "openai", "params": {}}},
    }


def test_sdk_connections_seed_the_scoped_portal_store(tmp_path):
    from jiuwen_memory_entry.portal.video_impl.video_models import VideoModels

    config = configuration(tmp_path)
    store, defaults = prepare_portal_models(config, tmp_path)
    models = VideoModels(store, lambda *_args: True, embedding_defaults=defaults)
    view = models.read(None)
    assert set(view["models"]) == {"vision", "image", "asr", "embedding"}
    assert all(view["models"][name]["key_configured"] for name in ("vision", "asr", "embedding"))
    assert not view["models"]["image"]["key_configured"]
    assert "secret" not in json.dumps(view)
    assert b"vision-secret" not in (tmp_path / "portal-models.sqlite3").read_bytes()
    assert config["asr"]["video"]["target"] == "token_plan"
    models.save({"version": view["version"], "models": {"asr": {
        "provider": "token_plan", "base_url": "https://audio.test/api/v1", "model": "audio-updated",
        "api_key": "", "no_auth": False,
    }}}, None)
    fresh = configuration(tmp_path)
    prepare_portal_models(fresh, tmp_path)
    assert fresh["globals"]["asr_model"] == "audio-updated"
    assert fresh["asr"]["video"]["params"]["asr_api_key"] == "audio-secret"
    assert fresh["asr"]["video"]["params"]["timeout_seconds"] == 30
    assert fresh["llm"]["video_vision"]["params"]["llm_temperature"] == 0.0


def host_models():
    return {"models": {kind: {"enabled": True, "model_client_config": {
        "client_provider": "OpenAI", "model_name": model,
        "api_base": url, "api_key": "host-secret",
    }} for kind, model, url in [
        ("video", "swarm-vision", "https://vision.test/v1"),
        ("audio", "swarm-audio", "https://audio.test/api/v1"),
    ]}}


def test_swarm_connection_changes_update_portal_without_overwriting_embedding(tmp_path):
    from jiuwen_memory_entry.portal.video_impl.video_models import VideoModels
    from jiuwenswarm.server.runtime.managed_memory_models import sync_swarm_media_models

    config = configuration(tmp_path)
    host = host_models()
    store, defaults = prepare_portal_models(config, tmp_path, host_config=host)
    models = VideoModels(store, lambda *_args: True, embedding_defaults=defaults)
    view = models.read(None)
    assert view["models"]["vision"]["model"] == "swarm-vision"
    assert view["models"]["asr"]["provider"] == "token_plan"
    models.save({"version": view["version"], "models": {"vision": {
        "provider": "openai", "base_url": "https://vision.test/v1", "model": "portal-override",
        "api_key": "", "no_auth": False,
    }}}, None)
    assert not sync_swarm_media_models(models, host, None)
    assert models.read(None)["models"]["vision"]["model"] == "portal-override"
    embedding = models.startup()["embedding"]
    host["models"]["video"]["model_client_config"]["model_name"] = "swarm-new"
    assert sync_swarm_media_models(models, host, None)
    assert models.read(None)["models"]["vision"]["model"] == "swarm-new"
    assert models.startup()["embedding"] == embedding
    host["models"]["audio"]["enabled"] = False
    assert sync_swarm_media_models(models, host, None)
    assert models.read(None)["models"]["asr"]["enabled"] is False
    assert "host-secret" not in json.dumps(models.read(None))
    fresh = configuration(tmp_path)
    prepare_portal_models(fresh, tmp_path, host_config=host)
    assert fresh["globals"]["video_model"] == "swarm-new"


def test_disabled_complete_connections_keep_scoped_portal_storage(tmp_path, monkeypatch):
    from jiuwenswarm.agents.harness.common.memory import jiuwen_rail_builder as builder

    host = host_models()
    host["models"]["video"]["enabled"] = False
    host["models"]["audio"]["enabled"] = False
    binding = {"scope": {"org": "o", "user": "u"}, "root": str(tmp_path)}
    monkeypatch.setattr(builder, "_session_import_binding", lambda _config: binding)
    monkeypatch.delenv("VIDEO_ENABLED", raising=False)
    monkeypatch.delenv("AUDIO_ENABLED", raising=False)
    media = builder.get_jiuwen_sdk_media_globals(
        host, host, workspace=None, agent_name=None, allow_session_uploads=True,
    )
    assert media["local_media_roots"] == [binding]
    config = configuration(tmp_path)
    config["globals"].update(media)
    store, defaults = prepare_portal_models(config, tmp_path, host_config=host)
    from jiuwen_memory_entry.portal.video_impl.video_models import VideoModels
    view = VideoModels(store, lambda *_args: True, embedding_defaults=defaults).read(None)
    assert set(view["models"]) == {"vision", "image", "asr", "embedding"}
    assert not view["models"]["vision"]["enabled"]
    assert not view["models"]["asr"]["enabled"]


def test_image_connection_is_independent_redacted_and_restored(tmp_path):
    from jiuwen_memory_entry.portal.video_impl.video_models import VideoModels
    from jiuwenswarm.server.runtime.managed_memory_models import sync_swarm_media_models

    config = configuration(tmp_path)
    host = host_models()
    host["models"]["vision"] = {"enabled": True, "model_client_config": {
        "client_provider": "OpenAI", "model_name": "image-model", "api_base": "https://image.test/v1",
        "api_key": "image-secret",
    }}
    store, defaults = prepare_portal_models(config, tmp_path, host_config=host)
    models = VideoModels(store, lambda *_args: True, embedding_defaults=defaults)
    view = models.read(None)
    assert view["models"]["image"]["model"] == "image-model"
    assert view["models"]["vision"]["model"] == "swarm-vision"
    assert "image-secret" not in json.dumps(view)
    assert b"image-secret" not in (tmp_path / "portal-models.sqlite3").read_bytes()
    host["models"]["vision"]["model_client_config"]["model_name"] = "image-changed"
    assert sync_swarm_media_models(models, host, None)
    changed = models.read(None)
    assert changed["models"]["image"]["model"] == "image-changed"
    assert changed["image_requires_restart"]
    assert changed["models"]["vision"] == view["models"]["vision"]
    assert changed["models"]["embedding"] == view["models"]["embedding"]
    fresh = configuration(tmp_path)
    prepare_portal_models(fresh, tmp_path)
    assert fresh["globals"]["image_model"] == "image-changed"


@pytest.mark.parametrize("stage", ["settings", "assembly"])
def test_broken_optional_media_keeps_real_text_memory_available(tmp_path, monkeypatch, stage):
    from jiuwen_memory.api import Credentials, Surface, new_request_context
    from jiuwen_memory_entry.http_server.__main__ import HttpServer
    from jiuwenswarm.server.runtime import managed_memory_http as managed

    sdk = {"globals": {"watch_document": False, "embedder_dim": 64,
                       "image_model": "broken", "image_clip_path": str(tmp_path / "missing")},
           "llm": {"default": "echo"},
           "embedder": {"default": {"target": "hashing"}},
           "classifier": {"default": "keyword"},
           "extractor": {"default": "keyword"}}
    options = {"sdk": sdk}
    host = {"memory": {"builtin": {"provider": "jiuwen", "jiuwen": options}}}
    from jiuwenswarm.agents.harness.common.memory import jiuwen_rail_builder
    monkeypatch.setattr(jiuwen_rail_builder, "_initial_sdk_media_globals", lambda _host: {})
    if stage == "settings":
        from jiuwenswarm.server.runtime import managed_memory_models

        def fail_settings(*_args, **_kwargs):
            raise ValueError("bad media")

        monkeypatch.setattr(managed_memory_models.PortalModels, "seed", fail_settings)
    elif stage == "assembly":
        original = HttpServer.build_personal.__func__
        attempts = []

        def build(cls, config, **kwargs):
            attempts.append(config)
            if len(attempts) == 1:
                raise ValueError("missing media model")
            return original(cls, config, **kwargs)

        monkeypatch.setattr(HttpServer, "build_personal", classmethod(build))
    # Without a CLIP model, real media assembly must fail or report unavailable.
    server = managed._build_server(host, options, tmp_path / "memory", "test-media-fallback-key")
    try:
        capabilities = server.api.media_resources.capabilities()
        assert not capabilities.image
        assert not capabilities.audio
        assert not capabilities.video
        auth = server.authenticator.authenticate(Credentials(api_key="test-media-fallback-key", headers={
            "x-org-id": "local", "x-principal-type": "user", "x-principal-id": "developer",
        }))
        security = new_request_context(auth, surface=Surface.HTTP)
        units = server.api.add("text survives optional media failure", auth.actor, security=security)
        assert units
        assert server.api.get(units[0].id, units[0].scope, security=security).content
    finally:
        server.close(wait=True)


def test_media_fallback_does_not_hide_broken_text_configuration(tmp_path):
    from jiuwenswarm.server.runtime import managed_memory_http as managed

    options = {"sdk": {"globals": {"watch_document": False},
                       "llm": {"default": "echo"}}}
    with pytest.raises(ValueError, match="requires a real model"):
        managed._build_server({}, options, tmp_path, "test-media-fallback-key")
