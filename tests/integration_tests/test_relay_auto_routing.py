"""Use an actual plugin archive with the current Core runtime and Swarm handlers."""

import asyncio
import json
import os
from types import SimpleNamespace

import httpx
from pathlib import Path
from zipfile import ZipFile

import pytest
from openjiuwen.core.events import Event, OPS_BUILD_EVENT_TYPE
from openjiuwen.core.extension.manifest import load_manifest
from openjiuwen.core.extension.orchestrator import Orchestrator
from openjiuwen.core.extension.runtime import Runtime

from jiuwenswarm.extensions_v2.event_types.model_before_bind import (
    Candidate, subscription, PACKAGE, Recommendation, register_model_before_bind_event,
)
from jiuwenswarm.extensions_v2.handler_ops.model import register_model_ops


async def publish(tmp_path):
    archive = os.environ.get("W06_EXTENSION_ZIP")
    if not archive:
        pytest.skip("Set W06_EXTENSION_ZIP to the model-routing build")
    with ZipFile(archive) as bundle:
        bundle.extractall(tmp_path)
    from jiuwenswarm.extensions_v2.assembly import _AgentServerEventBus
    bus = _AgentServerEventBus()
    register_model_before_bind_event(bus)
    register_model_ops(bus)
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    runtime = Runtime()
    manifest = load_manifest(tmp_path)
    plan = Orchestrator().build_plan(tmp_path, manifest, "install", None)
    prepared = runtime.prepare(plan)
    assert prepared.error is None
    result = runtime.publish(prepared.candidate, plan, bus, manifest=manifest)
    assert result.error is None
    return runtime, bus


@pytest.mark.asyncio
async def test_scoped_recommendation(tmp_path, monkeypatch):
    runtime, bus = await publish(tmp_path)
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: config())
    models = (Candidate("a", "flash", "openai", None, "1"), Candidate("b", "glm-5.3", "openai", None, "1"))
    snapshot = subscription(runtime, bus)
    assert snapshot
    for text, expected in (("请分析为什么冬季气温低于夏季，并逐步解释原因。", models[1]), ("继续", None)):
        tx = Recommendation(runtime, snapshot, "s", models[0], lambda: models, text, {})
        assert await tx.resolve(bus, 5) == expected
        assert not tx.open
    runtime.unpublish(PACKAGE, bus)
    assert subscription(runtime, bus) is None


def config():
    return {"models": {"defaults": [
        {"model_id": key, "model_client_config": {"model_name": name, "client_provider": "openai"},
         "model_config_obj": {"context_window": 8192}}
        for key, name in (("a", "flash"), ("b", "glm-5.3"))
    ]}}


A = "deepseek-v4.1-flash-1017"
B = "glm-5.3"
TASK = "请用 Python 写一个函数，解析 CSV 文件并按日期排序，给出完整测试用例。"


def catalog(gear):
    def entry(key, name):
        options = {"extra_body": {"thinking": {"type": "disabled" if gear == "Fast" else "enabled"}}}
        if gear in ("Balanced", "Extreme"):
            options["reasoning_effort"] = "medium" if gear == "Balanced" else "high"
        return {
            "model_id": key,
            "model_client_config": {"model_name": name, "client_provider": "OpenAI",
                                    "api_key": "test-" + key, "api_base": "http://127.0.0.1:1/v1"},
            "model_config_obj": options,
        }
    return {"models": {"defaults": [entry("a", A), entry("b", B)]},
            "model_routing": {"enabled": True, "timeout_seconds": 5},
            "thinking": {"compat_profile": "relay_v1"}}


def adapter(agent, configuration):
    from jiuwenswarm.server.runtime.agent_adapter.model_factory import ModelFactory, build_model_from_entry

    factory = ModelFactory(build_model_from_entry)

    def resolve(request):
        entry = next(entry for entry in configuration["models"]["defaults"]
                     if entry["model_client_config"]["model_name"] == request.params["model_name"])
        return build_model_from_entry(entry["model_client_config"], entry["model_config_obj"])

    return SimpleNamespace(
        _instance=SimpleNamespace(_react_agent=agent), _config_base_cache=configuration,
        routing_baseline=resolve, routing_factory=lambda: factory, _opencode_go_scope=lambda: None,
        _model_selection_can_access=lambda request, kind, key: kind == "model" and key in {"a", "b"},
        apply_routing_baseline=lambda model, session_id: agent.set_llm(model),
    )


def capture_provider(monkeypatch, records, *, use_tool=False):
    async def send(client, request, **kwargs):
        body = json.loads(await request.aread())
        records.append((request.headers.get("authorization"), body))
        message = {"role": "assistant", "content": "done"}
        finish = "stop"
        if use_tool and len(records) == 1:
            finish = "tool_calls"
            message = {"role": "assistant", "content": None, "tool_calls": [
                {"id": "call_1", "type": "function", "function": {"name": "read_csv", "arguments": "{}"}},
            ]}
        choice = {"index": 0, "finish_reason": finish, "message": message}
        result = {"id": "reply", "model": body["model"], "object": "chat.completion",
                  "created": 1760000000, "choices": [choice]}
        if body.get("stream"):
            result["object"] = "chat.completion.chunk"
            choice["delta"] = choice.pop("message")
            if finish == "tool_calls":
                choice["delta"]["tool_calls"][0]["index"] = 0
            return httpx.Response(200, request=request, headers={"content-type": "text/event-stream"},
                                  text="data: " + json.dumps(result) + "\n\ndata: [DONE]\n\n")
        return httpx.Response(200, request=request, json=result)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)


@pytest.mark.asyncio
@pytest.mark.parametrize("gear", ["Auto", "Fast", "Balanced", "Extreme"])
@pytest.mark.parametrize("streaming", [False, True])
async def test_real_agent_and_provider_payload(tmp_path, monkeypatch, gear, streaming):
    from openjiuwen.core.foundation.tool import LocalFunction, ToolCard
    from openjiuwen.core.runner import Runner
    from openjiuwen.core.single_agent.agents.react_agent import ReActAgent, ReActAgentConfig
    from openjiuwen.core.single_agent.schema.agent_card import AgentCard
    from jiuwenswarm.common.model_catalog import ModelCatalog
    from jiuwenswarm.extensions_v2 import assembly
    from jiuwenswarm.server.runtime.agent_adapter import model_routing

    runtime, bus = await publish(tmp_path)
    cfg = catalog(gear)
    monkeypatch.delenv("JIUWENSWARM_MODEL_ROUTING_ENABLED", raising=False)
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: cfg)
    monkeypatch.setattr(model_routing, "_catalog", lambda owner: ModelCatalog(cfg))
    monkeypatch.setattr(assembly, "get_extension_manager", lambda: SimpleNamespace(
        registry=SimpleNamespace(is_ready=True, runtime=runtime)))
    monkeypatch.setattr(assembly, "get_extension_bus", lambda: bus)
    records, tools, events = [], [], []
    trigger = bus.trigger

    async def track(event, *args, **kwargs):
        events.append(event.event_type)
        return await trigger(event, *args, **kwargs)

    monkeypatch.setattr(bus, "trigger", track)
    capture_provider(monkeypatch, records, use_tool=gear == "Auto")
    key = f"w06_{gear}_{streaming}"
    initial = B if gear == "Extreme" else A
    request = SimpleNamespace(session_id=key, request_id=key, metadata={},
                              params={"query": TASK, "model_name": initial})
    if gear == "Auto":
        request.params["enable_routing"] = True

    await Runner.start()
    agent = ReActAgent(AgentCard(id=key))
    agent.configure(ReActAgentConfig(model_name=initial, max_iterations=3))
    owner = adapter(agent, cfg)
    base = owner.routing_baseline(request)
    agent.set_llm(base)

    async def read_csv():
        tools.append("read_csv")
        return "tool result"

    card = ToolCard(id="read_csv", name="read_csv", description="read the data",
                    input_params={"type": "object", "properties": {}})
    Runner.resource_mgr.add_tool(LocalFunction(card=card, func=read_csv), tag=key)
    agent.ability_manager.add(card)
    prepared = None
    try:
        inputs = {"query": TASK, "conversation_id": key}
        prepared = await model_routing.apply_request_model(owner, request, inputs)
        inputs = prepared.attach(inputs)
        expected = B if gear in ("Auto", "Extreme") else A
        assert prepared.model.model_config.model_name == expected
        if streaming:
            frames = [frame async for frame in agent.stream(inputs)]
            assert frames[-1].payload["output"] == "done"
        else:
            assert (await agent.invoke(inputs))["output"] == "done"
        assert events == (["model.before_bind"] if gear == "Auto" else [])
        assert tools == (["read_csv"] if gear == "Auto" else [])
        assert len(records) == (2 if gear == "Auto" else 1)
        for authorization, body in records:
            assert authorization == ("Bearer test-b" if expected == B else "Bearer test-a")
            assert body["model"] == expected
            assert body["thinking"]["type"] == ("disabled" if gear == "Fast" else "enabled")
            assert body.get("reasoning_effort") == {"Auto": "low", "Balanced": "medium", "Extreme": "high"}.get(gear)
            assert "reasoning_level" not in body and "enable_thinking" not in body
        assert agent.get_llm() is base
    finally:
        if prepared:
            prepared.close()
        runtime.unpublish(PACKAGE, bus)
        await Runner.stop()


@pytest.mark.asyncio
async def test_disabled_unloaded_and_republished(tmp_path, monkeypatch):
    from openjiuwen.core.single_agent.agents.react_agent import ReActAgent
    from openjiuwen.core.single_agent.schema.agent_card import AgentCard
    from jiuwenswarm.common.model_catalog import ModelCatalog
    from jiuwenswarm.extensions_v2 import assembly
    from jiuwenswarm.server.runtime.agent_adapter import model_routing

    cfg = catalog("Auto")
    cfg["thinking"]["compat_profile"] = "develop"
    cfg["model_routing"]["enabled"] = False
    runtime, bus = await publish(tmp_path)
    monkeypatch.delenv("JIUWENSWARM_MODEL_ROUTING_ENABLED", raising=False)
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: cfg)
    monkeypatch.setattr(model_routing, "_catalog", lambda owner: ModelCatalog(cfg))
    monkeypatch.setattr(assembly, "get_extension_manager", lambda: SimpleNamespace(
        registry=SimpleNamespace(is_ready=True, runtime=runtime)))
    monkeypatch.setattr(assembly, "get_extension_bus", lambda: bus)
    agent = ReActAgent(AgentCard(id="w06-reload"))
    owner = adapter(agent, cfg)
    req = SimpleNamespace(session_id="shared", request_id="manual", metadata={},
                          params={"model_name": A, "enable_routing": True, "query": TASK})
    events = []
    trigger = bus.trigger

    async def track(event, *args, **kwargs):
        events.append(event.event_type)
        return await trigger(event, *args, **kwargs)

    monkeypatch.setattr(bus, "trigger", track)
    disabled = await model_routing.apply_request_model(owner, req, {})
    assert disabled.lease is None and disabled.model is agent.get_llm()
    assert not events
    cfg["model_routing"]["enabled"] = True
    req.request_id = "auto"
    first = await model_routing.apply_request_model(owner, req, {})
    assert first.model.model_config.model_name == B
    assert agent.get_llm().model_config.model_name == A
    generation = subscription(runtime, bus)
    runtime.unpublish(PACKAGE, bus)
    assert subscription(runtime, bus) is None
    first.lease.check()
    first.close()
    req.request_id = "inactive"
    inactive = await model_routing.apply_request_model(owner, req, {})
    assert inactive.model.model_config.model_name == A and inactive.lease is None
    assert events == ["model.before_bind"]
    manifest = load_manifest(tmp_path)
    plan = Orchestrator().build_plan(tmp_path, manifest, "install", None)
    prepared = runtime.prepare(plan)
    result = runtime.publish(prepared.candidate, plan, bus, manifest=manifest)
    assert result.error is None
    assert subscription(runtime, bus) != generation
    req.request_id = "reinstalled"
    second = await model_routing.apply_request_model(owner, req, {})
    assert second.model.model_config.model_name == B
    assert events == ["model.before_bind", "model.before_bind"]
    second.close()
    runtime.unpublish(PACKAGE, bus)


@pytest.mark.asyncio
async def test_concurrent_low_and_high_score_keep_their_own_model(tmp_path, monkeypatch):
    from openjiuwen.core.runner import Runner
    from openjiuwen.core.single_agent.agents.react_agent import ReActAgent, ReActAgentConfig
    from openjiuwen.core.single_agent.schema.agent_card import AgentCard
    from jiuwenswarm.common.model_catalog import ModelCatalog
    from jiuwenswarm.extensions_v2 import assembly
    from jiuwenswarm.server.runtime.agent_adapter import model_routing

    runtime, bus = await publish(tmp_path)
    cfg = catalog("Auto")
    monkeypatch.delenv("JIUWENSWARM_MODEL_ROUTING_ENABLED", raising=False)
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: cfg)
    monkeypatch.setattr(model_routing, "_catalog", lambda owner: ModelCatalog(cfg))
    monkeypatch.setattr(assembly, "get_extension_manager", lambda: SimpleNamespace(
        registry=SimpleNamespace(is_ready=True, runtime=runtime)))
    monkeypatch.setattr(assembly, "get_extension_bus", lambda: bus)
    records = []
    capture_provider(monkeypatch, records)
    await Runner.start()
    agent = ReActAgent(AgentCard(id="concurrent"))
    agent.configure(ReActAgentConfig(model_name=A, max_iterations=2))
    owner = adapter(agent, cfg)
    base = owner.routing_baseline(SimpleNamespace(params={"model_name": A}))
    agent.set_llm(base)

    async def run(key, task, streaming):
        request = SimpleNamespace(session_id=key, request_id="shared-id", metadata={},
                                  params={"model_name": A, "enable_routing": True, "query": task})
        inputs = {"query": task, "conversation_id": key}
        prepared = await model_routing.apply_request_model(owner, request, inputs)
        try:
            scoped = prepared.attach(inputs)
            await asyncio.sleep(0)
            if streaming:
                frames = [frame async for frame in agent.stream(scoped)]
                assert frames[-1].payload["output"] == "done"
            else:
                assert (await agent.invoke(scoped))["output"] == "done"
        finally:
            prepared.close()

    try:
        await asyncio.gather(run("first", TASK, True), run("second", "继续", False))
        sent = {body["messages"][-1]["content"]: body["model"] for _, body in records}
        assert sent == {TASK: B, "继续": A}
        assert agent.get_llm() is base and agent._config.model_name == A
    finally:
        runtime.unpublish(PACKAGE, bus)
        await Runner.stop()
