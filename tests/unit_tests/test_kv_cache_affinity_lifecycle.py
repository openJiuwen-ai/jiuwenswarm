from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
import pytest_asyncio

from agent_gateway.common.model_selection import ModelSelection
from openjiuwen.core.kv_cache.kv_cache_types import KVCacheIdentity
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


@pytest.mark.parametrize(
    ("selection", "capable", "expected"),
    [
        (ModelSelection(type="model", id="affinity-model"), True, True),
        (ModelSelection(type="model", id="plain-model"), False, False),
        (ModelSelection(type="model_group", id="group-a"), True, False),
        (None, True, False),
    ],
)
def test_session_capability_follows_selected_model_only(
    monkeypatch: pytest.MonkeyPatch,
    selection: ModelSelection | None,
    capable: bool,
    expected: bool,
) -> None:
    monkeypatch.setattr(
        kv_cache_model_provider,
        "get_session_model_selection",
        lambda _session_id: selection,
    )

    class _Catalog:
        def __init__(self, _config=None) -> None:
            pass

        @staticmethod
        def get_model(model_id: str) -> dict:
            return {
                "entry": {
                    "model_id": model_id,
                    "model_client_config": {
                        "model_name": model_id,
                        "extensions": {
                            "kv_cache": {
                                "mode": "affinity" if capable else "none",
                            },
                        },
                    },
                },
            }

    monkeypatch.setattr(kv_cache_model_provider, "ModelCatalog", _Catalog)

    assert (
        kv_cache_model_provider.session_has_kv_cache_affinity_capability("session-a")
        is expected
    )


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
@pytest.mark.parametrize("mode", ["agent.work.normal", "agent.code.normal", "normal"])
@pytest.mark.parametrize("bound", [True, False])
async def test_implicit_model_lifecycle_follows_only_inference_binding(monkeypatch, mode, bound):
    from jiuwenswarm.runtime.session_lifecycle import (
        SessionDescriptor, SessionExecutionEvent, SessionExecutionFinishedEvent, SessionForegroundEvent,
        SessionInputIntentEvent, SessionKind, SessionLifecycleTarget,
    )
    from jiuwenswarm.server.runtime.session.kv_cache.kv_cache_session_lifecycle_participant import (
        KVCacheSessionLifecycleParticipant,
    )

    monkeypatch.delenv("JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY", raising=False)
    monkeypatch.setattr(kv_cache_model_provider, "get_session_model_selection", lambda _sid: None)
    fallback = _AffinityModel()
    monkeypatch.setattr(kv_cache_model_provider, "create_default_kv_cache_model", lambda: fallback)
    runtime = kv_cache_application_runtime.get_kv_cache_runtime()
    participant = KVCacheSessionLifecycleParticipant(runtime)
    model = _AffinityModel()
    sid = "implicit-" + mode
    target = SessionLifecycleTarget(
        descriptor=SessionDescriptor(session_id=sid, channel_id="web", mode=mode, work_mode="work"),
        kind=SessionKind.AGENT,
    )

    async def show(visible):
        await participant.foreground_changed(SessionForegroundEvent(
            target=target, view_id="view", visible=visible, has_history=not visible,
        ))
        await asyncio.gather(*participant._tasks)

    try:
        await show(True)
        await participant.execution_started(SessionExecutionEvent(target=target, request_id="turn"))
        if bound:
            lease = await runtime.begin_inference(KVCacheIdentity(sid, sid), model)
            await runtime.end_inference(lease, succeeded=True)
        participant.execution_finished(SessionExecutionFinishedEvent(target=target, request_id="turn", succeeded=True))
        await asyncio.gather(*participant._tasks)
        assert not model.calls
        await show(False)
        assert [name for name, _ in model.calls] == (["offload"] if bound else [])
        await show(True)
        intent = SessionInputIntentEvent(target=target, view_id="view", has_history=True, intent_id="typing")
        await participant.session_input_intent(intent)
        await asyncio.gather(*participant._tasks)
        await participant.session_input_intent(intent)
        await participant.before_delete(target)
        await participant.release_resources(target)
        assert not fallback.calls
        assert [name for name, _ in model.calls] == (["offload", "prefetch", "evict"] if bound else [])
        assert all(params["session_id"] == sid and params["target"] == "session" for _, params in model.calls)
    finally:
        await participant.delete_committed(target)
        await participant.close()


@pytest.mark.asyncio
async def test_unbound_normal_evaluation_never_evicts_the_cached_default(monkeypatch):
    from jiuwenswarm.common import eval_sessions
    from jiuwenswarm.runtime.session_lifecycle import SessionDescriptor, SessionKind, SessionLifecycleTarget
    from jiuwenswarm.server.runtime.session.kv_cache.kv_cache_session_lifecycle_participant import (
        KVCacheSessionLifecycleParticipant,
    )

    monkeypatch.setenv("JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY", "1")
    fallback = _AffinityModel()
    monkeypatch.setattr(kv_cache_model_provider, "create_default_kv_cache_model", lambda: fallback)
    runtime = kv_cache_application_runtime.get_kv_cache_runtime()
    participant = KVCacheSessionLifecycleParticipant(runtime)
    historical = KVCacheIdentity("history", "history")
    assert await runtime.prepare(historical)
    sid = "normal-cancelled-before-inference"
    target = SessionLifecycleTarget(
        descriptor=SessionDescriptor(session_id=sid, channel_id="web", mode="normal", work_mode="work"),
        kind=SessionKind.AGENT,
    )
    release = runtime.release
    entered = asyncio.Event()
    resume = asyncio.Event()

    async def pause_release(identity):
        if identity.cache_id == sid:
            entered.set()
            await resume.wait()
        return await release(identity)

    monkeypatch.setattr(runtime, "release", pause_release)
    eval_sessions.register(sid, {"session_id": sid, "mode": "normal"})
    pending = asyncio.create_task(participant.release_resources(target))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        # The historical session can still use the fallback during evaluation cleanup.
        assert await runtime.release(KVCacheIdentity("other", "other"))
        resume.set()
        await pending
        assert [action for action, _ in fallback.calls] == ["prefetch", "evict"]
    finally:
        resume.set()
        await asyncio.gather(pending, return_exceptions=True)
        eval_sessions.release(sid)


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
