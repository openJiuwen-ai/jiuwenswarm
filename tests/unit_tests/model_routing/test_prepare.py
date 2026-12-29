import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from jiuwenswarm.common.model_catalog import ModelCatalog
from jiuwenswarm.server.runtime.agent_adapter import model_routing as routing
from openjiuwen.core.single_agent.agents.react_agent import ReActAgent
from openjiuwen.core.single_agent.schema.agent_card import AgentCard

requires_binding = pytest.mark.skipif(routing.core_binding is None, reason="Requires Core request binding")


def model(name):
    return SimpleNamespace(model_config=SimpleNamespace(model_name=name, context_window=8192),
                           model_client_config=SimpleNamespace(client_provider="openai"))


@pytest.fixture
def setup(monkeypatch):
    catalog = ModelCatalog({"models": {"defaults": [
        {"model_id": name, "model_client_config": {"model_name": name, "client_provider": "openai"},
         "model_config_obj": {"context_window": 4096}}
        for name in ("flash", "glm-5.3")
    ]}})
    monkeypatch.setattr(routing, "_catalog", lambda owner: catalog)
    runtime_info = (Mock(), None, None)
    monkeypatch.setattr(routing, "_runtime", lambda: runtime_info)
    count = []

    async def choose(tx, bus, timeout):
        count.append(tx.text)
        await asyncio.sleep(0)
        return next((m for m in tx.catalog() if m.model_id == "glm-5.3"), None)

    monkeypatch.setattr(routing.Recommendation, "resolve", choose)
    monkeypatch.setattr(routing.Recommendation, "live", lambda self: True)
    access = {"flash", "glm-5.3"}
    baseline = model("flash")
    agent = ReActAgent(AgentCard(name="main", description="test"))
    agent.set_llm(baseline)
    factory = Mock()
    factory.resolve_selection.return_value = model("glm-5.3")
    owner = SimpleNamespace(
        _instance=SimpleNamespace(_react_agent=agent),
        routing_baseline=lambda req: baseline, routing_model_name=lambda selector: "flash",
        _model_selection_can_access=lambda req, kind, key: key in access,
        routing_factory=lambda: factory, _config_base_cache={"model_routing": {"enabled": True}},
        apply_routing_baseline=Mock(),
    )
    request = SimpleNamespace(request_id="r", session_id="s", metadata={}, params={
        "enable_routing": True, "query": "analyze", "model_name": "flash",
    })
    monkeypatch.delenv("JIUWENSWARM_MODEL_ROUTING_ENABLED", raising=False)
    return owner, request, baseline, agent, count, access


@pytest.mark.asyncio
@requires_binding
async def test_singleflight_restore_and_revocation(setup):
    owner, request, base, agent, count, access = setup
    calls = [routing.apply_request_model(owner, request, {}) for i in range(2)]
    first, second = await asyncio.gather(*calls)
    assert count == ["analyze"]
    assert first.lease is not second.lease
    assert agent.get_llm() is base
    assert routing.core_binding.request_agent(agent, first.attach({}))._config.model_name == "glm-5.3"
    assert first.lease.view._config.context_engine_config.model_context_window_tokens_override == 4096
    first.close()
    second.close()
    request.params.pop("enable_routing")
    request.params.update(query="", answers=["ok"])
    restored = await routing.apply_request_model(owner, request, {})
    assert routing._name(restored.model) == "glm-5.3" and len(count) == 1
    access.remove("glm-5.3")
    with pytest.raises(PermissionError):
        restored.lease.check()
    restored.close()
    with pytest.raises(PermissionError):
        await routing.apply_request_model(owner, request, {})


@pytest.mark.asyncio
@pytest.mark.parametrize("params", [
    {"model_selection": {"type": "model", "id": "flash"}}, {"model_name": "model:flash"},
    {"enable_routing": False}, {"enable_routing": "true"}, {"model_name": "model_group:g"},
    {"media_items": [{"type": "image", "path": "a.png"}]}, {"files": {"uploaded_images": ["a.png"]}},
    {"image_files": ["a.png"]}, {"messages": [{"content": [{"type": "image_url"}]}]},
    {"input_status": "truncated"}, {"query": ""},
])
async def test_pass_through(setup, params):
    owner, request, base, agent, count, _ = setup
    request.params.update(params)
    assert (await routing.apply_request_model(owner, request, {})).model is base
    owner.apply_routing_baseline.assert_called_once()
    assert not count


@pytest.mark.asyncio
@requires_binding
async def test_build_failure_and_missing_plugin(setup, monkeypatch):
    owner, request, base, _, count, access = setup
    owner.routing_factory().resolve_selection.side_effect = ValueError
    result = await routing.apply_request_model(owner, request, {})
    assert result.model is base
    result.close()
    request.request_id = "new"
    monkeypatch.setattr(routing, "_runtime", lambda: None)
    assert (await routing.apply_request_model(owner, request, {})).model is base
    assert len(count) == 1
    owner.apply_routing_baseline.assert_called_once()


@pytest.mark.asyncio
async def test_cancel_one_waiter_keeps_the_shared_decision_alive():
    decisions = routing.Decisions()
    entered, release = asyncio.Event(), asyncio.Event()

    async def select():
        entered.set()
        await release.wait()
        return "chosen"

    first = asyncio.create_task(decisions.choose("request", select))
    await entered.wait()
    other = asyncio.create_task(decisions.choose("request", select))
    await asyncio.sleep(0)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    release.set()
    assert await other == "chosen"
    assert not decisions.pending and not decisions.waiters


@pytest.mark.asyncio
async def test_attachment_and_acp_do_not_select(setup):
    owner, request, base, _, count, _ = setup
    assert (await routing.apply_request_model(owner, request, {}, attach_only=True)).model is base
    request.channel_id = "acp"
    assert (await routing.apply_request_model(owner, request, {})).model is base
    assert not count


@pytest.mark.asyncio
@requires_binding
async def test_member_preparation_and_teardown(setup):
    from contextlib import ExitStack
    from openjiuwen.core.single_agent.request_model import prepare_request_agent

    owner, request, _, agent, count, _ = setup
    with ExitStack() as stack:
        context = routing.team_context(owner, request, None, stack)
        inputs = {"run_context": context, "query": "independent task"}
        view = await prepare_request_agent(agent, inputs)
        assert view.get_llm().model_config.model_name == "glm-5.3"
        assert await prepare_request_agent(agent, inputs) is view
        assert count == ["independent task"]
    with pytest.raises(PermissionError):
        await prepare_request_agent(agent, inputs)
    with pytest.raises(PermissionError):
        view._request_model_lease.check()


@pytest.mark.asyncio
@requires_binding
async def test_unmanaged_baseline_and_denied_baseline_are_distinct(setup):
    owner, request, base, _, count, access = setup
    base.model_config.model_name = request.params["model_name"] = "unmanaged"
    assert (await routing.apply_request_model(owner, request, {})).model is base
    assert not count
    base.model_config.model_name = request.params["model_name"] = "flash"
    access.remove("flash")
    with pytest.raises(PermissionError):
        await routing.apply_request_model(owner, request, {})
    assert not count


@pytest.mark.asyncio
async def test_pinned_core_uses_baseline(setup, monkeypatch):
    owner, request, base, _, count, _ = setup
    monkeypatch.setattr(routing, "core_binding", None)
    owner._config_base_cache["thinking"] = {"compat_profile": "relay_v1"}
    assert (await routing.apply_request_model(owner, request, {})).model is base
    assert routing.team_context(owner, request, {}, None) == {}
    owner.apply_routing_baseline.assert_called_once()
    assert not count


@requires_binding
@pytest.mark.asyncio
@pytest.mark.parametrize("selector", ["flash#0", "alias"])
async def test_resolved_selector_uses_target_config(setup, selector, monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter import relay_thinking
    owner, request, _, _, _, _ = setup
    request.params["model_name"] = selector
    owner._config_base_cache["thinking"] = {"compat_profile": "relay_v1"}
    monkeypatch.setattr(routing.Directory, "raw", lambda self, item: {"origin": item.model_id})
    adapt = Mock(side_effect=lambda model, raw, depth: model)
    monkeypatch.setattr(relay_thinking, "adapt_model", adapt)
    prepared = await routing.apply_request_model(owner, request, {})
    assert adapt.call_args.args[1] == {"origin": "glm-5.3"}
    prepared.close()
