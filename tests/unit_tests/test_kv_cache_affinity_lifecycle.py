from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import pytest_asyncio

from agent_gateway.common.model_selection import ModelSelection
from openjiuwen.core.kv_cache.kv_cache_types import KVCacheIdentity
from jiuwenswarm.common import config as config_module
from jiuwenswarm.common import model_selection_store
from jiuwenswarm.common.model_errors import ModelSelectionError
from jiuwenswarm.common.runtime_model_config import runtime_model_config
from jiuwenswarm.server.runtime.session.kv_cache import kv_cache_application_runtime
from jiuwenswarm.server.runtime.session.kv_cache import kv_cache_model_provider


class _AffinityModel:
    def __init__(self) -> None:
        self.model_client_config = SimpleNamespace(
            client_provider="AscendAffinity",
            api_base="http://127.0.0.1:8000/v1",
            extensions=None,
        )
        self.model_config = SimpleNamespace(model_name="test-model")
        self.calls: list[tuple[str, dict]] = []

    async def prefetch_kvc(self, **kwargs) -> bool:
        self.calls.append(("prefetch", kwargs))
        return True

    async def offload_kvc(self, **kwargs) -> bool:
        self.calls.append(("offload", kwargs))
        return True

    async def evict_kvc(self, **kwargs) -> bool:
        self.calls.append(("evict", kwargs))
        return True


@pytest_asyncio.fixture(autouse=True)
async def _reset_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        kv_cache_model_provider,
        "is_kv_cache_affinity_enabled",
        lambda config=None: True,
    )
    await kv_cache_application_runtime.close_kv_cache_runtime()
    yield
    await kv_cache_application_runtime.close_kv_cache_runtime()


def test_application_runtime_is_not_created_when_affinity_is_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        kv_cache_model_provider,
        "is_kv_cache_affinity_enabled",
        lambda config=None: False,
    )
    monkeypatch.setattr(
        kv_cache_application_runtime,
        "KVCacheRuntime",
        lambda **_kwargs: pytest.fail("disabled KVC must not create a runtime"),
    )

    assert kv_cache_application_runtime.get_kv_cache_runtime() is None
    assert kv_cache_application_runtime.get_kv_cache_runtime() is None


def test_application_runtime_gate_failure_is_fail_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        kv_cache_model_provider,
        "is_kv_cache_affinity_enabled",
        lambda config=None: (_ for _ in ()).throw(RuntimeError("broken config")),
    )

    assert kv_cache_application_runtime.get_kv_cache_runtime() is None


def test_application_runtime_initialization_failure_is_fail_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _raise_initialization_error(**_kwargs):
        raise RuntimeError("broken runtime")

    monkeypatch.setattr(
        kv_cache_application_runtime,
        "KVCacheRuntime",
        _raise_initialization_error,
    )

    assert kv_cache_application_runtime.get_kv_cache_runtime() is None


def _model_entry(model_id: str, mode: str) -> dict:
    return {
        "model_id": model_id,
        "model_client_config": {
            "model_name": "shared-name",
            "extensions": {"kv_cache": {"mode": mode}},
        },
    }


@pytest.mark.parametrize(
    ("selection", "expected"),
    [
        (ModelSelection(type="model", id="affinity-model"), True),
        (ModelSelection(type="model", id="plain-model"), False),
        (ModelSelection(type="model_group", id="group-a"), False),
        (None, False),
    ],
)
def test_session_capability_follows_selected_model_only(
    monkeypatch: pytest.MonkeyPatch,
    selection: ModelSelection | None,
    expected: bool,
) -> None:
    monkeypatch.setattr(
        kv_cache_model_provider,
        "get_session_model_selection",
        lambda _session_id: selection,
    )

    config = {
        "models": {
            "defaults": [
                _model_entry("affinity-model", "affinity"),
                _model_entry("plain-model", "none"),
            ],
        },
    }
    assert kv_cache_model_provider.session_has_kv_cache_affinity_capability("session-a", config) is expected


def test_session_capability_tracks_selection_and_config_without_decrypting_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "config.yaml"
    entries = [_model_entry("first", "affinity"), _model_entry("second", "none")]
    path.write_text(json.dumps({"models": {"defaults": entries}}), encoding="utf-8")
    metadata = tmp_path / "session-a" / "metadata.json"
    metadata.parent.mkdir()
    metadata.write_text('{"model_selection": {"type": "model", "id": "first"}}', encoding="utf-8")
    monkeypatch.setattr(config_module, "get_config_file", lambda: path)
    monkeypatch.setattr(model_selection_store, "get_agent_sessions_dir", lambda: tmp_path)
    monkeypatch.setattr(
        config_module, "_decrypt_model_entries", lambda _: pytest.fail("unexpected catalog decryption"),
    )
    supports = kv_cache_model_provider.session_has_kv_cache_affinity_capability
    assert supports("session-a")
    assert supports("session-a")
    metadata.write_text('{"model_selection": {"type": "model", "id": "second"}}', encoding="utf-8")
    assert not supports("session-a")
    entries[1] = _model_entry("second", "${JW_TEST_KVC_MODE}")
    monkeypatch.setenv("JW_TEST_KVC_MODE", "affinity")
    path.write_text(json.dumps({"models": {"defaults": entries}}), encoding="utf-8")
    assert supports("session-a")
    with runtime_model_config(_model_entry("second", "none")):
        assert not supports("session-a")
    assert supports("session-a")
    monkeypatch.setenv("JW_TEST_KVC_MODE", "none")
    assert not supports("session-a")
    path.write_text("models: {}", encoding="utf-8")
    with pytest.raises(ModelSelectionError):
        supports("session-a")


def test_session_capability_matches_agentos_catalog_precedence(monkeypatch: pytest.MonkeyPatch) -> None:
    selection = ModelSelection(type="model", id="selected")
    monkeypatch.setattr(kv_cache_model_provider, "get_session_model_selection", lambda _: selection)
    agentos = {"model_id": "selected", "model_client_config": {"client_provider": "AscendAffinity"}}
    config = {"models": {"defaults": [_model_entry("selected", "none")], "agentos": [agentos]}}
    supports = kv_cache_model_provider.session_has_kv_cache_affinity_capability
    assert not supports("session-a", config)
    agentos["model_client_config"]["model_name"] = "configured"
    assert supports("session-a", config)


@pytest.mark.asyncio
async def test_ambiguous_cold_session_waits_for_live_binding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _entry(model_name: str, api_base: str) -> dict:
        return {
            "model_client_config": {
                "api_base": api_base,
                "model_name": model_name,
                "client_provider": "OpenAI",
                "extensions": {"kv_cache": {"mode": "affinity"}},
            },
            "model_config_obj": {},
            "is_default": model_name == "model-a",
        }

    models = [
        _entry("model-a", "http://model-a/v1"),
        _entry("model-b", "http://model-b/v1"),
    ]
    monkeypatch.setattr(kv_cache_model_provider, "get_config", lambda: {})
    monkeypatch.setattr(
        kv_cache_model_provider,
        "get_default_models",
        lambda _config: models,
    )

    assert kv_cache_model_provider.create_default_kv_cache_model() is None

    runtime = kv_cache_application_runtime.get_kv_cache_runtime()
    identity = KVCacheIdentity("session-b", "session-b")
    assert await runtime.prepare(identity) is False

    # The actual model call establishes the binding without a default guess.
    offload_started = asyncio.Event()

    class _LiveModel(_AffinityModel):
        async def offload_kvc(self, **kwargs) -> bool:
            result = await super().offload_kvc(**kwargs)
            offload_started.set()
            return result

    model = _LiveModel()
    model.model_config.model_name = "model-b"
    lease = await runtime.begin_inference(identity, model)
    assert lease is not None
    await runtime.end_inference(lease, succeeded=True)
    assert await runtime.suspend(identity) is True
    await asyncio.wait_for(offload_started.wait(), timeout=1)
    assert [action for action, _ in model.calls] == ["offload"]
    assert await runtime.prepare(identity) is True
    assert await runtime.release(identity) is True
    assert [action for action, _ in model.calls] == ["offload", "prefetch", "evict"]
    assert all(kwargs["model"] == "model-b" for _, kwargs in model.calls)


@pytest.mark.parametrize(
    ("agentos_provider", "expected_model"),
    [
        (None, "model-a"),
        ("OpenAI", "model-a"),
        ("AscendAffinity", None),
    ],
)
def test_fallback_considers_all_models_and_skips_ambiguous_targets(
    monkeypatch: pytest.MonkeyPatch,
    agentos_provider: str | None,
    expected_model: str | None,
) -> None:
    import openjiuwen.core.foundation.llm as llm

    config = {
        "models": {
            "defaults": [
                {
                    "model_client_config": {
                        "client_provider": "AscendAffinity",
                        "model_name": "model-a",
                        "api_base": "http://model-a/v1",
                    },
                }
            ]
        },
    }
    if agentos_provider:
        config["models"]["agentos"] = [
            {
                "model_client_config": {
                    "client_provider": agentos_provider,
                    "model_name": "model-b",
                    "api_base": "http://model-b/v1",
                },
            }
        ]
    monkeypatch.setattr(kv_cache_model_provider, "get_config", lambda: config)
    built = []

    def _build_model(**kwargs):
        built.append(kwargs)
        return SimpleNamespace(supports_kv_cache_affinity=lambda: True)

    monkeypatch.setattr(llm, "Model", _build_model)
    result = kv_cache_model_provider.create_default_kv_cache_model()
    if expected_model is None:
        assert result is None
        assert not built
    else:
        assert result is not None
        assert built[0]["model_config"].model_name == expected_model


def test_agentos_only_configuration_supplies_kvc_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import openjiuwen.core.foundation.llm as llm

    config = {
        "models": {
            "agentos": [
                {
                    "model_client_config": {
                        "client_provider": "AscendAffinity",
                        "model_name": "agentos-model",
                        "api_base": "http://agentos-model/v1",
                    },
                    "model_config_obj": {"temperature": 0.25},
                }
            ]
        }
    }
    monkeypatch.setattr(kv_cache_model_provider, "get_config", lambda: config)
    built = []

    def _build_model(**kwargs):
        built.append(kwargs)
        return SimpleNamespace(supports_kv_cache_affinity=lambda: True)

    monkeypatch.setattr(llm, "Model", _build_model)

    assert kv_cache_model_provider.create_default_kv_cache_model() is not None
    assert built[0]["model_config"].model_name == "agentos-model"
    assert built[0]["model_config"].temperature == 0.25


def test_multiple_agentos_affinity_targets_remain_ambiguous(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = {
        "models": {
            "agentos": [
                {
                    "model_client_config": {
                        "client_provider": "AscendAffinity",
                        "model_name": model_name,
                        "api_base": api_base,
                    }
                }
                for model_name, api_base in (
                    ("agentos-a", "http://agentos-a/v1"),
                    ("agentos-b", "http://agentos-b/v1"),
                )
            ]
        }
    }
    monkeypatch.setattr(kv_cache_model_provider, "get_config", lambda: config)

    assert kv_cache_model_provider.create_default_kv_cache_model() is None


@pytest.mark.parametrize(
    "agentos_api_base",
    [
        "http://model-a/v1",
        "http://model-a/v1/",
    ],
)
def test_default_binding_deduplicates_same_agentos_affinity_target(
    monkeypatch: pytest.MonkeyPatch,
    agentos_api_base: str,
) -> None:
    import openjiuwen.core.foundation.llm as llm

    def _entry(*, is_default: bool, api_base: str) -> dict:
        return {
            "model_client_config": {
                "client_provider": "AscendAffinity",
                "model_name": "model-a",
                "api_base": api_base,
                "api_key": "same-key",
                "custom_headers": {"X-KVC-Domain": "domain-a"},
                "extensions": {
                    "kv_cache": {
                        "mode": "affinity",
                        "affinity_field": "agent_hint",
                    },
                },
            },
            "model_config_obj": {},
            "is_default": is_default,
        }

    models = [
        _entry(is_default=True, api_base="http://model-a/v1"),
        _entry(is_default=False, api_base=agentos_api_base),
    ]
    monkeypatch.setattr(kv_cache_model_provider, "get_config", lambda: {})
    monkeypatch.setattr(
        kv_cache_model_provider,
        "get_default_models",
        lambda _config: models,
    )
    monkeypatch.setattr(
        llm,
        "Model",
        lambda **_kwargs: SimpleNamespace(supports_kv_cache_affinity=lambda: True),
    )

    assert kv_cache_model_provider.create_default_kv_cache_model() is not None


def test_application_runtime_is_shared_until_closed() -> None:
    first = kv_cache_application_runtime.get_kv_cache_runtime()
    second = kv_cache_application_runtime.get_kv_cache_runtime()

    assert first is second


@pytest.mark.asyncio
async def test_close_replaces_application_runtime() -> None:
    first = kv_cache_application_runtime.get_kv_cache_runtime()

    await kv_cache_application_runtime.close_kv_cache_runtime()
    second = kv_cache_application_runtime.get_kv_cache_runtime()

    assert first.closed is True
    assert second is not first


@pytest.mark.asyncio
@pytest.mark.parametrize("error_type", [RuntimeError, asyncio.CancelledError])
async def test_kvc_close_failure_is_not_server_cancellation(monkeypatch, error_type):
    class BrokenRuntime:
        async def close(self):
            raise error_type("KVC cleanup failed")

    monkeypatch.setattr(kv_cache_application_runtime, "_runtime", BrokenRuntime())
    await kv_cache_application_runtime.close_kv_cache_runtime()
    assert kv_cache_application_runtime._runtime is None


@pytest.mark.asyncio
async def test_shutdown_budget_includes_cancellation_resistant_cleanup(
    monkeypatch,
) -> None:
    release = asyncio.Event()
    cancelled = asyncio.Event()
    tasks = []

    class SlowRuntime:
        async def close(self):
            tasks.append(asyncio.current_task())
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.set()
                await release.wait()
                raise RuntimeError("late cleanup failure")

    monkeypatch.setattr(kv_cache_application_runtime, "_runtime", SlowRuntime())
    monkeypatch.setattr(
        kv_cache_application_runtime, "KVC_TERMINAL_CLEANUP_TIMEOUT_SECONDS", 0.01
    )
    try:
        await asyncio.wait_for(
            kv_cache_application_runtime.close_kv_cache_runtime(), timeout=0.5
        )
        await asyncio.wait_for(cancelled.wait(), timeout=0.5)
        assert kv_cache_application_runtime._runtime is None
    finally:
        release.set()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_historical_session_uses_cached_default_binding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = _AffinityModel()
    builds: list[None] = []

    def _build_model() -> _AffinityModel:
        builds.append(None)
        return model

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.kv_cache.kv_cache_model_provider."
        "create_default_kv_cache_model",
        _build_model,
    )
    runtime = kv_cache_application_runtime.get_kv_cache_runtime()
    identity = KVCacheIdentity("session-a", "session-a")

    assert await runtime.prepare(identity) is True
    assert await runtime.release(identity) is True

    assert builds == [None]
    assert [action for action, _ in model.calls] == ["prefetch", "evict"]


@pytest.mark.asyncio
async def test_runtime_action_failure_does_not_escape_session_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _BrokenModel(_AffinityModel):
        async def evict_kvc(self, **kwargs) -> bool:
            raise RuntimeError("provider unavailable")

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.kv_cache.kv_cache_model_provider."
        "create_default_kv_cache_model",
        _BrokenModel,
    )
    from openjiuwen.core.session.agent import create_agent_session

    session = create_agent_session(
        session_id="session-a",
        kv_cache_runtime=kv_cache_application_runtime.get_kv_cache_runtime(),
    )

    assert await session.release_kvc() is False


@pytest.mark.asyncio
async def test_model_changes_refresh_fallback_without_losing_existing_binding(monkeypatch):
    import openjiuwen.core.foundation.llm as llm

    def entry(name):
        return {"model_client_config": {"client_provider": "AscendAffinity", "model_name": name,
                "api_base": "http://" + name + "/v1"}}

    config = {"models": {"defaults": [entry("first")]}}
    monkeypatch.setattr(kv_cache_model_provider, "get_config", lambda: config)
    model = _AffinityModel()
    monkeypatch.setattr(model, "supports_kv_cache_affinity", lambda: True, raising=False)
    monkeypatch.setattr(llm, "Model", lambda **kwargs: model)
    runtime = kv_cache_application_runtime.get_kv_cache_runtime()
    bound = KVCacheIdentity("bound", "bound")
    assert await runtime.prepare(bound) is True
    config["models"]["defaults"].append(entry("second"))
    unbound = KVCacheIdentity("unbound", "unbound")
    assert await runtime.prepare(unbound) is False
    assert await runtime.release(bound) is True
    assert [action for action, _ in model.calls] == ["prefetch", "evict"]
