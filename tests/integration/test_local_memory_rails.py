"""Exercise Swarm Rails against the agent-memory Local service."""

import ast
import asyncio
import json
import re
import time
from threading import Thread

import pytest
import yaml
from openjiuwen.core.foundation.llm import AssistantMessage, Model, ModelClientConfig, ModelRequestConfig
from openjiuwen.core.foundation.llm import ToolCall
from openjiuwen.core.runner import Runner
from openjiuwen.harness import create_deep_agent

from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import (
    build_jiuwen_memory_rail,
    supports_local_memory,
)
from jiuwenswarm.agents.harness.common.memory.team_memory_members import prepare_team_memory
from jiuwenswarm.agents.swarm.context import SwarmBuildContext

TASK_TOOL = "agent_memory_continuity_task"
ORDINARY = "orchidprotocolxyz"
TASK_EVENT = "taskcheckpointxyz"

pytestmark = pytest.mark.skipif(
    not supports_local_memory(),
    reason="Run uv sync with the sibling agent-memory checkout for Local support",
)


@pytest.fixture
def local_memory(tmp_path, monkeypatch):
    from jiuwen_memory.common.llm.llm_impl.echo_llm import EchoLLM
    from jiuwen_memory_entry.local.discovery import live_discovery
    from jiuwen_memory_entry.local.home import MemoryHome, ModelSettings, init_home
    from jiuwen_memory_entry.local.install import connect
    from jiuwen_memory_entry.local.service import LocalService

    original = EchoLLM.chat

    def extract(self, messages, **kwargs):
        prompt = next((message.content for message in reversed(messages) if message.role == "user"), "")
        if isinstance(prompt, str) and ORDINARY in prompt:
            try:
                payload = json.loads(prompt)
            except ValueError:
                payload = {}
            if isinstance(payload, dict) and "source_segments" in payload:
                source = next(item for item in payload["source_segments"] if ORDINARY in item["text"])
                destination = "project" if "project" in payload["destinations"] else "user_profile"
                return json.dumps([{
                    "source_id": source["id"], "destination": destination,
                    "kind": "experience" if destination == "project" else "user_fact",
                    "evidence": ORDINARY, "content": f"The preferred protocol is {ORDINARY}.",
                }])
            match = re.search(r"\[ID:\s*([^\]]+)\]", prompt)
            if match:
                return json.dumps([{
                    "source_id": match[1], "target": "fact", "tier": "semantic",
                    "content": f"The preferred protocol is {ORDINARY}.", "title": "Protocol choice",
                    "project_fact": True, "memory_class": "long_term_memory", "confidence": 0.95,
                }])
        if isinstance(prompt, str) and ('"source_segments"' in prompt or "[ID:" in prompt):
            return "[]"
        return original(self, messages, **kwargs)

    monkeypatch.setattr(EchoLLM, "chat", extract)
    home = MemoryHome(tmp_path / "memory")
    monkeypatch.setenv("JIUWEN_MEMORY_HOME", str(home.root))
    monkeypatch.delenv("JIUWEN_SWARM_CONFIG", raising=False)
    init_home(home, document_root=tmp_path / "documents", model=ModelSettings(
        llm_base_url="http://127.0.0.1:1/v1", llm_model="offline",
    ))
    settings = yaml.safe_load(home.service_config.read_text(encoding="utf-8"))
    api = settings["memory_api"]
    api["tokenizer"] = {"default": {"target": "whitespace"}}
    api["llm"] = {"default": "echo"}
    api["embedder"] = {"default": {"target": "hashing", "params": {
        "tokenizer": "default", "embedder_dim": 64,
    }}}
    api["reranker"] = {"default": {"target": "overlap", "params": {"tokenizer": "default"}}}
    home.service_config.write_text(yaml.safe_dump(settings, sort_keys=False), encoding="utf-8")
    service = LocalService(home)
    requests = []
    original_hook = service.handle_hook

    def record_hook(path, body, security):
        status, result = original_hook(path, body, security)
        requests.append((path, body, status, result))
        return status, result

    monkeypatch.setattr(service, "handle_hook", record_hook)
    thread = Thread(target=service.serve, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 30
        while live_discovery(home) is None and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.1)
        assert live_discovery(home) is not None
        install = connect(home, "jiuwenswarm", confirm=lambda _: True)
        assert install.state == "complete", install.message
        yield {"memory": {"builtin": {"provider": "jiuwen", "jiuwen": {
            "connection": "local", "install_id": install.install_id, "project": "default",
        }}}}, requests
    finally:
        service.request_stop()
        thread.join(15)
        assert not thread.is_alive()


@pytest.mark.asyncio
@pytest.mark.parametrize("scene", ["agent", "code", "team"], ids=["work", "code", "team"])
async def test_swarm_local_ordinary_and_task_round_trip(scene, local_memory, tmp_path, monkeypatch):
    from jiuwenswarm.agents.harness.common.memory.plugin import resolve_memory_plugin_options
    from jiuwenswarm.common.team_memory_binding import team_memory_user_context

    config, requests = local_memory
    resolved = resolve_memory_plugin_options(config, {}, {})
    assert resolved["connection"] == "local"
    config["memory"]["builtin"]["jiuwen"] = resolved
    monkeypatch.setattr(
        "openjiuwen.harness.deep_agent.schedule_image_support_probe", lambda *args, **kwargs: None,
    )
    team = {"team": "integration-team"} if scene == "team" else None
    if team:
        ctx = SwarmBuildContext(config=config, mode="team.code.normal",
                                memory_project="integration-project", memory_team=team["team"])
        assert await prepare_team_memory(ctx)
    rail = build_jiuwen_memory_rail(config, scene=scene, project="integration-project",
                                   team_binding=team)
    assert rail is not None
    prompts = []
    calls = []
    results = []
    command = None

    async def scripted_model(self, messages, **kwargs):
        nonlocal command
        prompts.append("\n".join(str(message.content) for message in messages))
        if command is not None:
            request = command
            command = None
            tool_id = f"task-tool-{len(calls)}"
            calls.append(tool_id)
            return AssistantMessage(content="", tool_calls=[
                ToolCall(id=tool_id, name=TASK_TOOL, type="function",
                         arguments=json.dumps({"request": request})),
            ])
        for message in reversed(messages):
            if getattr(message, "tool_call_id", None) in calls[-1:]:
                result = message.content
                if isinstance(result, str):
                    try:
                        result = json.loads(result)
                    except ValueError:
                        result = ast.literal_eval(result)
                if isinstance(result, dict) and result not in results:
                    results.append(result)
                break
        return AssistantMessage(content="The response is confirmed.")

    monkeypatch.setattr(Model, "invoke", scripted_model)
    model = Model(
        model_client_config=ModelClientConfig(client_provider="OpenAI", api_key="test",
                                              api_base="http://127.0.0.1:1/v1"),
        model_config=ModelRequestConfig(model="offline"),
    )
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    await Runner.start()
    agent = create_deep_agent(model=model, workspace=str(workspace), rails=[rail],
                              auto_create_workspace=False, enable_task_loop=False,
                              add_general_purpose_agent=False, enable_read_image_multimodal=False)

    async def turn(query, operation=None):
        nonlocal command
        command = operation
        start = len(prompts)
        args = {"query": query, "conversation_id": f"local-{scene}"}
        if team:
            args["run"] = {"context": team_memory_user_context(None, query)}
        await agent.invoke(args)
        if scene == "agent":
            await asyncio.gather(*tuple(rail._pending_syncs))
        else:
            await rail.drain()
        assert len(prompts) > start
        return "\n".join(prompts[start:])

    try:
        await turn(f"Please remember that the preferred protocol is {ORDINARY}.")
        ordinary = await turn("What is the preferred protocol?")
        assert ORDINARY in ordinary
        assert any(
            ORDINARY in json.dumps(result.get("view"), ensure_ascii=False)
            for path, _, _, result in requests if path.endswith("/recall")
        ), [(path, status, result) for path, _, status, result in requests]
        await turn("Create the migration follow-up task.", {
            "operation": "create", "title": "Migration follow-up", "description": "Track migration work.",
        })
        assert results and "task_id" in results[-1], results
        task_id = results[-1]["task_id"]
        await turn("Bind the confirmed follow-up task.", {"operation": "bind", "task_id": task_id})
        assert any(binding["active"] for binding in results[-1]["task"]["bindings"])
        await turn(f"The migration checkpoint is {TASK_EVENT}.")
        task_prompt = await turn("What is the migration checkpoint?")
        assert any(TASK_EVENT in block for block in re.findall(
            r"<memory-context>(.*?)</memory-context>", task_prompt, re.S,
        ))
        assert any(
            TASK_EVENT in json.dumps(result.get("view"), ensure_ascii=False)
            for path, _, _, result in requests if path.endswith("/recall")
        ), requests
        await turn("Unbind the follow-up task.", {"operation": "unbind", "task_id": task_id})
        assert all(not binding["active"] for binding in results[-1]["task"]["bindings"])
        await turn("Recall the protocol after switching out of the task.")
        last_recall = next(result for path, _, _, result in reversed(requests) if path.endswith("/recall"))
        assert last_recall["status"] == "unbound"
        assert {body["host_session_id"] for _, body, _, _ in requests} == {f"local-{scene}"}
    finally:
        close = getattr(rail, "aclose", None)
        if close:
            await close()
        else:
            await rail._provider.shutdown()
        await Runner.stop()
