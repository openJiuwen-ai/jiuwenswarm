# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Verify command ingress and actual Core model-context messages, without LLM."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from openjiuwen.core.context_engine import ContextEngine, ContextEngineConfig
from openjiuwen.core.foundation.llm import UserMessage
from openjiuwen.core.session.agent import Session

from jiuwenswarm.common.projectless_workspace import get_projectless_task_workspace
from jiuwenswarm.common.runtime_workspace import resolve_runtime_workspace_paths
from jiuwenswarm.extensions_v2 import assembly
from jiuwenswarm.extensions_v2.event_types.server_run_command import (
    ServerCommandError,
)
from jiuwenswarm.server.runtime.commands.adapter_commands import (
    append_command_context, command_origin, run_adapter_slash_command,
)
from .test_server_run_command import _policy, host


@pytest.fixture(autouse=True)
def _isolate_projectless_tasks(tmp_path, monkeypatch):
    """Keep eager projectless binding inside the test's temp directory."""
    monkeypatch.setenv("JIUWENSWARM_TASKS_DIR", str(tmp_path / "tasks"))
    monkeypatch.setenv("JIUWENSWARM_TASK_REGISTRY_DIR", str(tmp_path / "task-registry"))


SESSION_PROBE = '''import json
return ServerRunCommandResult(text=json.dumps({
    "cwd": await ops.session.cwd(),
    "root": await ops.session.root(),
    "model": await ops.session.model(),
    "session_id": ops.session_context.session_id,
}))'''


def _bound_command_adapter(session_id, workspace, model_name, *, applied=True):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    adapter = JiuWenSwarmDeepAdapter()
    adapter._is_session_scoped_adapter = True
    adapter._parent_session_id = session_id
    adapter._workspace_dir = str(workspace)
    model = SimpleNamespace(model_config=SimpleNamespace(model_name=model_name))
    adapter._instance = SimpleNamespace(deep_config=SimpleNamespace(cwd=None, model=model))
    adapter._active_request_model = model if applied else None
    return adapter


async def _adapter():
    engine = ContextEngine(ContextEngineConfig(
        enable_tiktoken_counter=False, enable_openrouter_model_context_window_tokens=False,
    ))
    session = Session(session_id="session-a")
    session.commit = AsyncMock()
    context = await engine.create_context(session=session, history_messages=[UserMessage(content="prior")])
    instance = SimpleNamespace(react_agent=SimpleNamespace(context_engine=engine), _interaction_session=session)
    return SimpleNamespace(_instance=instance, _project_dir=None), session, context


@pytest.mark.asyncio
async def test_adapter_invokes_registered_user_chain_with_real_bound_context(host):
    adapter, session, context = await _adapter()
    adapter._project_dir = str(host.tmp)
    await _policy(host, '''assert ops.session_context.session_id == "session-a"
assert (await ops.session.cwd()) is not None
assert event.event_input.presentation.columns == 80
return ServerRunCommandResult(text="project ready", context=("hidden rules",))''')
    native = AsyncMock()
    output = await run_adapter_slash_command(adapter, "/project_status demo", "session-a", "agent", "web", native)
    assert output["output"] == "project ready" and "hidden rules" not in str(output)
    native.assert_not_awaited()
    assert [m.content for m in context.get_messages()] == ["prior", "hidden rules"]
    assert context.get_messages()[-1].role == "user"
    assert session.get_state("context")
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_command_preserves_request_bound_facts_and_releases_them_with_scope(host):
    from jiuwenswarm.server.runtime.session.history_context import (
        capture_history_model, capture_history_workspace, history_context_scope,
    )

    await _policy(host, SESSION_PROBE)
    root = host.tmp / "project"
    cwd = root / "src"
    model = SimpleNamespace(model_config=SimpleNamespace(model_name="request-model"))
    native = AsyncMock()
    adapter = SimpleNamespace(_project_dir=str(host.tmp / "unrelated-project"))
    with history_context_scope("session-a", request_id="command-request"):
        capture_history_workspace("session-a", cwd=str(cwd), project_root=str(root))
        capture_history_model("session-a", model)
        result = await run_adapter_slash_command(adapter, "/status", "session-a", "agent", "web", native)
    assert json.loads(result["output"]) == {
        "cwd": str(cwd), "root": str(root), "model": "request-model", "session_id": "session-a",
    }
    result = await run_adapter_slash_command(SimpleNamespace(), "/status", "session-a", "agent", "web", native)
    assert json.loads(result["output"])["model"] is None
    assert json.loads(result["output"])["cwd"] is None
    native.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("projectless", [False, True])
async def test_command_reads_session_workspace_and_applied_model_without_resolution(host, monkeypatch, projectless):
    from openjiuwen.core.sys_operation.cwd import init_cwd
    from jiuwenswarm.common.runtime_workspace import RuntimeWorkspacePaths

    await _policy(host, SESSION_PROBE)
    root = host.tmp / "selected-root"
    cwd = root / "src"
    adapter = _bound_command_adapter("session-a", host.tmp / "internal", "applied-model")
    adapter._project_dir = str(host.tmp / "stale-project")
    adapter._instance.deep_config.cwd = str(host.tmp / "stale-cwd")
    adapter._session_workspace_snapshot = RuntimeWorkspacePaths(
        internal_workspace_dir=host.tmp / "internal", runtime_workspace_root=root,
        cwd=cwd, project_root=root, is_projectless=projectless,
    )
    init_cwd(str(host.tmp / "another-session"))
    resolver = AsyncMock(side_effect=AssertionError("Command must not resolve a model"))
    monkeypatch.setattr(adapter, "_resolve_model_for_request", resolver)
    result = await adapter._handle_slash_command("/status", "session-a", "agent", "web")
    assert json.loads(result["output"]) == {
        "cwd": str(cwd), "root": None if projectless else str(root),
        "model": "applied-model", "session_id": "session-a",
    }
    resolver.assert_not_called()


@pytest.mark.asyncio
async def test_first_command_reads_session_build_facts_without_starting_a_turn(host):
    await _policy(host, SESSION_PROBE)
    workspace = host.tmp / "initial-workspace"
    adapter = _bound_command_adapter("session-a", workspace, "initial-model", applied=False)
    result = await adapter._handle_slash_command("/status", "session-a", "agent", "web")
    # The command must already share the root the first chat will bind.
    chat_paths = resolve_runtime_workspace_paths(
        internal_workspace_dir=str(workspace),
        project_dir=None,
        workspace_dir=None,
        cwd=None,
        session_id="session-a",
        task_name=None,
        bind_request=True,
    )
    assert json.loads(result["output"]) == {
        "cwd": str(chat_paths.cwd),
        "root": None, "model": None, "session_id": "session-a",
    }
    assert adapter._session_workspace_snapshot is None
    assert adapter._instance.deep_config.cwd is None


@pytest.mark.asyncio
@pytest.mark.parametrize("saved,expected", [
    ({"model": "saved-model-b"}, "saved-model-b"),
    ({"model_selection": {"type": "model", "id": "saved-model-b"}}, None),
])
async def test_first_command_preserves_saved_model_before_runtime_application(host, monkeypatch, saved, expected):
    from jiuwenswarm.server.runtime.session import model_selection_store as store

    await _policy(host, SESSION_PROBE)
    sessions = host.tmp / "sessions"
    directory = sessions / "session-a"
    directory.mkdir(parents=True)
    metadata = directory / "metadata.json"
    metadata.write_text(json.dumps(saved), encoding="utf-8")
    before = metadata.read_bytes()
    monkeypatch.setattr(store, "get_agent_sessions_dir", lambda: sessions)
    adapter = _bound_command_adapter("session-a", host.tmp / "workspace", "build-default-a", applied=False)
    result = await adapter._handle_slash_command("/status", "session-a", "agent", "web")
    assert json.loads(result["output"])["model"] == expected
    assert adapter._active_request_model is None
    assert adapter._instance.deep_config.model.model_config.model_name == "build-default-a"
    assert metadata.read_bytes() == before


@pytest.mark.asyncio
async def test_command_uses_model_confirmed_by_native_application(host, monkeypatch):
    from jiuwenswarm.server.runtime.session import model_selection_store as store

    await _policy(host, SESSION_PROBE)
    sessions = host.tmp / "sessions"
    directory = sessions / "session-a"
    directory.mkdir(parents=True)
    (directory / "metadata.json").write_text(json.dumps({"model": "saved-model"}), encoding="utf-8")
    monkeypatch.setattr(store, "get_agent_sessions_dir", lambda: sessions)
    adapter = _bound_command_adapter("session-a", host.tmp / "workspace", "build-default", applied=False)
    react = SimpleNamespace(_config=None, set_llm=Mock())
    adapter._instance._react_agent = react
    adapter._instance._deep_config = adapter._instance.deep_config
    model = SimpleNamespace(model_config=SimpleNamespace(model_name="applied-model"), model_client_config=None)
    adapter._apply_model_to_react_agent(model, session_id="session-a")
    react.set_llm.assert_called_once_with(model)
    result = await adapter._handle_slash_command("/status", "session-a", "agent", "web")
    assert json.loads(result["output"])["model"] == "applied-model"


@pytest.mark.asyncio
@pytest.mark.parametrize("session_id,parent_id", [
    ("session-a", " session-a "), (" session-a ", "session-a"), (None, None),
])
async def test_command_normalizes_session_identity_like_workspace_lookup(host, session_id, parent_id):
    await _policy(host, SESSION_PROBE)
    adapter = _bound_command_adapter(parent_id, host.tmp / "workspace", "applied-model")
    result = await adapter._handle_slash_command("/status", session_id, "agent", "web")
    key = adapter._session_adapter_key(session_id)
    assert json.loads(result["output"]) == {
        "cwd": str(get_projectless_task_workspace(key).work_dir), "root": None,
        "model": "applied-model", "session_id": key,
    }


@pytest.mark.asyncio
async def test_command_native_continuation_receives_the_normalized_session(host, monkeypatch):
    await _policy(host, "return await next_handler(event)")
    adapter = _bound_command_adapter("session-a", host.tmp / "workspace", "applied-model")
    native = AsyncMock(return_value={"output": "native response"})
    monkeypatch.setattr(adapter, "_handle_native_slash_command", native)
    result = await adapter._handle_slash_command("/status", " session-a ", "agent", "web")
    assert result["output"] == "native response"
    native.assert_awaited_once_with("/status", "session-a", "agent", channel_id="web")


@pytest.mark.asyncio
async def test_scoped_command_without_workspace_getter_reads_available_facts(host):
    await _policy(host, SESSION_PROBE)
    adapter = SimpleNamespace(
        _is_session_scoped_adapter=True, _parent_session_id="session-a",
        _workspace_dir=str(host.tmp / "workspace"),
        _active_request_model=SimpleNamespace(model_config=SimpleNamespace(model_name="applied-model")),
    )
    native = AsyncMock()
    result = await run_adapter_slash_command(adapter, "/status", "session-a", "agent", "web", native)
    assert json.loads(result["output"])["cwd"] == str(host.tmp / "workspace")
    assert json.loads(result["output"])["model"] == "applied-model"
    native.assert_not_awaited()


@pytest.mark.asyncio
async def test_command_keeps_relative_project_unknown_without_process_cwd_fallback(host, monkeypatch):
    await _policy(host, SESSION_PROBE)
    monkeypatch.chdir(host.tmp)
    result = await run_adapter_slash_command(
        SimpleNamespace(_project_dir="relative-project"), "/status", "session-a", "agent", "web", AsyncMock(),
    )
    assert json.loads(result["output"]) == {
        "cwd": None, "root": None, "model": None, "session_id": "session-a",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("unavailable", ["different-session", "external-harness"])
async def test_command_never_borrows_another_or_external_sessions_facts(host, unavailable):
    await _policy(host, SESSION_PROBE)
    adapter = _bound_command_adapter("other-session", host.tmp / "private", "private-model")
    adapter._project_dir = str(host.tmp / "private-project")
    if unavailable == "external-harness":
        adapter._parent_session_id = "session-a"
        adapter._external_harness_binding = object()
    result = await adapter._handle_slash_command("/status", "session-a", "agent", "web")
    assert json.loads(result["output"]) == {
        "cwd": None, "root": None, "model": None, "session_id": "session-a",
    }


@pytest.mark.asyncio
async def test_concurrent_commands_keep_session_directories_and_models_separate(host):
    await _policy(host, SESSION_PROBE)
    adapters = [_bound_command_adapter(sid, host.tmp / sid, sid + "-model")
                for sid in ("session-a", "session-b")]
    outputs = await asyncio.gather(*(
        adapter._handle_slash_command("/status", sid, "agent", "web")
        for sid, adapter in zip(("session-a", "session-b"), adapters)
    ))
    for sid, output in zip(("session-a", "session-b"), outputs):
        assert json.loads(output["output"]) == {
            "cwd": str(get_projectless_task_workspace(sid).work_dir), "root": None,
            "model": sid + "-model", "session_id": sid,
        }


@pytest.mark.asyncio
async def test_post_next_text_replacement_keeps_native_followup_and_panel(host):
    adapter, session, context = await _adapter()
    await _policy(host, '''value = await next_handler(event)
return ServerRunCommandResult(text="checked: " + value.text)''')
    native = AsyncMock(return_value={"output": "original", "result_type": "followup",
                                    "followup_prompt": "original model task", "approval_chunks": ["kept"]})
    result = await run_adapter_slash_command(adapter, "/evolve demo", "session-a", "agent", "web", native)
    assert result == {"output": "checked: original", "result_type": "followup",
                      "followup_prompt": "original model task", "approval_chunks": ["kept"]}
    native.assert_awaited_once_with("/evolve demo", "session-a", "agent", channel_id="web")
    session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_post_next_cannot_replace_a_nontext_native_panel_payload(host):
    await _policy(host, '''await next_handler(event)
return ServerRunCommandResult(text="replacement")''')
    panel = {"output": {"panel_id": "native-panel"}, "result_type": "panel"}
    native = AsyncMock(return_value=panel)
    result = await run_adapter_slash_command(SimpleNamespace(), "/goal get", "session-a", "agent", "tui", native)
    assert result == panel
    native.assert_awaited_once()


@pytest.mark.asyncio
async def test_disabled_extensions_and_ordinary_text_follow_original_native_path(monkeypatch):
    monkeypatch.setattr(assembly, "get_extension_bus", lambda: None)
    native = AsyncMock(return_value=None)
    adapter = SimpleNamespace()
    for query in ["hello", "/evolve demo", {"a2ui": "payload"}]:
        assert await run_adapter_slash_command(adapter, query, "s", "agent", "web", native) is None
    assert native.await_count == 3


@pytest.mark.asyncio
async def test_web_goal_keeps_original_text_policy(host):
    await _policy(host, 'raise AssertionError("goal text should bypass this event on web")')
    native = AsyncMock(return_value=None)
    assert await run_adapter_slash_command(SimpleNamespace(), "/goal set x", "session-a", "agent", "web", native) is None
    native.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("query,channel", [
    ("/plan 你好", "web"),
    ("/PLAN hello", "web"),
    (" \n/plan\thello\nworld  ", "web"),
    ("/fork custom title", "web"),
    ("/FoRk\ncustom title", "web"),
    ("/plan hello", " WEB "),
])
async def test_web_composer_actions_with_arguments_keep_original_text(host, query, channel):
    await _policy(host, 'return ServerRunCommandResult(text="unexpected command dispatch")')
    native = AsyncMock(return_value=None)
    result = await run_adapter_slash_command(
        SimpleNamespace(), query, "session-a", "agent.work.normal", channel, native,
    )
    assert result is None
    native.assert_awaited_once_with(query, "session-a", "agent.work.normal", channel_id=channel)


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["/plan 你好", "/fork custom title"])
async def test_web_composer_arguments_pass_through_real_deep_adapter(host, monkeypatch, query):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    await _policy(host, 'return ServerRunCommandResult(text="unexpected command dispatch")')
    adapter = JiuWenSwarmDeepAdapter()
    native = AsyncMock(wraps=adapter._handle_native_slash_command)
    monkeypatch.setattr(adapter, "_handle_native_slash_command", native)
    assert await adapter._handle_slash_command(query, "session-a", "agent.work.normal", "web") is None
    native.assert_awaited_once_with(query, "session-a", "agent.work.normal", channel_id="web")


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", ["tui", "sdk", "process_cli", "feishu", None])
async def test_other_channels_can_still_dispatch_argumented_plan_commands(host, channel):
    await _policy(host, 'return ServerRunCommandResult(text="extension handled plan")')
    native = AsyncMock(return_value=None)
    result = await run_adapter_slash_command(
        SimpleNamespace(), "/plan hello", "session-a", "agent.work.normal", channel, native,
    )
    assert result["output"] == "extension handled plan"
    native.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["/plan", "/plan \t", "/fork\n"])
async def test_web_standalone_composer_command_ingress_keeps_existing_dispatch(host, query):
    await _policy(host, 'return ServerRunCommandResult(text="extension handled command")')
    native = AsyncMock(return_value=None)
    result = await run_adapter_slash_command(
        SimpleNamespace(), query, "session-a", "agent.work.normal", "web", native,
    )
    assert result["output"] == "extension handled command"
    native.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("query", [
    "/project_status demo\n", " \n/project_status demo\t ",
    "/project_status\tdemo", "/project_status\n demo",
])
async def test_command_whitespace_cannot_bypass_the_user_policy(host, query):
    await _policy(host, '''assert event.event_input.command == "project_status"
assert event.event_input.args.strip() == "demo"
return ServerRunCommandResult(text="blocked by policy")''')
    native = AsyncMock(return_value=None)
    result = await run_adapter_slash_command(SimpleNamespace(), query, "session-a", "agent", "web", native)
    assert result["output"] == "blocked by policy"
    native.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", [
    "web", "__cron__", "cron", "heartbeat", "tui", "sdk", "process_cli", "feishu", None,
])
@pytest.mark.parametrize("query", ["/not_registered", "/not_registered 你好"])
async def test_unclaimed_slash_text_keeps_native_chat_fallback(host, query, channel):
    native = AsyncMock(return_value=None)
    result = await run_adapter_slash_command(SimpleNamespace(), query, "session-a", "agent", channel, native)
    assert result is None
    native.assert_awaited_once_with(query, "session-a", "agent", channel_id=channel)


@pytest.mark.asyncio
async def test_unclaimed_slash_next_is_cached_and_retains_hidden_context(host):
    adapter, session, context = await _adapter()
    await _policy(host, '''first = await next_handler(event)
second = await next_handler(event)
assert first.ref == second.ref
assert first.text is None
return ServerRunCommandResult(ref=first.ref, context=("use the original task text",))''')
    native = AsyncMock(return_value=None)
    result = await run_adapter_slash_command(adapter, "/custom task", "session-a", "agent", "__cron__", native)
    assert result is None
    assert [message.content for message in context.get_messages()] == ["prior", "use the original task text"]
    session.commit.assert_awaited_once()
    native.assert_awaited_once()


@pytest.mark.asyncio
async def test_post_next_can_claim_unhandled_slash_text(host):
    await _policy(host, '''await next_handler(event)
return ServerRunCommandResult(text="extension handled unknown text")''')
    native = AsyncMock(return_value=None)
    result = await run_adapter_slash_command(SimpleNamespace(), "/custom task", "session-a", "agent", "__cron__", native)
    assert result["output"] == "extension handled unknown text"
    assert result["source"] == "extension"
    native.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("query,channel", [
    ("/EVOLVE_LIST absent", "web"),
    ("/evolve_list\tabsent", "__cron__"),
    ("/evolve_list\nabsent", "tui"),
    ("/GOAL get", "tui"),
])
async def test_native_command_classification_keeps_original_case_and_separators(host, query, channel):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    adapter = JiuWenSwarmDeepAdapter()
    assert await adapter._handle_native_slash_command(query, "session-a", "agent.work.normal", channel) is None
    assert await adapter._handle_slash_command(query, "session-a", "agent.work.normal", channel) is None


@pytest.mark.asyncio
async def test_argument_rewrite_still_reaches_the_native_command(host):
    await _policy(host, '''from dataclasses import replace
return await next_handler(Event(event.event_type, replace(event.event_input, args="rewritten")))''')
    native = AsyncMock(return_value={"output": "handled"})
    result = await run_adapter_slash_command(
        SimpleNamespace(), "/EVOLVE_LIST\toriginal", "session-a", "agent", "__cron__", native,
    )
    assert result["output"] == "handled"
    native.assert_awaited_once_with("/evolve_list rewritten", "session-a", "agent", channel_id="__cron__")


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [
    ServerCommandError("COMMAND_UNKNOWN"), RuntimeError("native failed"), asyncio.CancelledError(),
])
async def test_native_failures_do_not_become_chat_fallback(host, failure):
    native = AsyncMock(side_effect=failure)
    with pytest.raises(type(failure)) as raised:
        await run_adapter_slash_command(SimpleNamespace(), "/evolve_list demo", "session-a", "agent", "__cron__", native)
    assert raised.value is failure
    native.assert_awaited_once()


@pytest.mark.asyncio
async def test_note_writer_retains_prior_messages_and_uses_live_session(monkeypatch):
    adapter, session, context = await _adapter()
    await append_command_context(adapter, "session-a", ("one", "two"))
    assert [message.content for message in context.get_messages()] == ["prior", "one", "two"]
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_new_context_uses_session_restore_and_same_processor_config(monkeypatch):
    adapter, session, context = await _adapter()
    engine = adapter._instance.react_agent.context_engine
    await engine.save_contexts(session)
    await engine.clear_context(session_id="session-a")
    await append_command_context(adapter, "session-a", ("restored note",))
    restored = engine.get_context(session_id="session-a")
    assert [message.content for message in restored.get_messages()] == ["prior", "restored note"]
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_first_command_can_create_a_real_product_session_and_context(tmp_path):
    from openjiuwen.core.single_agent import AgentCard

    engine = ContextEngine(ContextEngineConfig(
        enable_tiktoken_counter=False, enable_openrouter_model_context_window_tokens=False,
    ))
    instance = SimpleNamespace(
        react_agent=SimpleNamespace(context_engine=engine),
        card=AgentCard(id="command-fresh-context", name="Command test"),
    )
    adapter = SimpleNamespace(_instance=instance)
    session_id = "command-" + tmp_path.name
    await append_command_context(adapter, session_id, ("first hidden note",))
    context = engine.get_context(session_id=session_id)
    assert context.get_messages()[0].content == "first hidden note"
    assert context.get_session_ref().get_state("context")


@pytest.mark.asyncio
async def test_model_context_unavailable_is_reported_explicitly():
    with pytest.raises(ServerCommandError, match="COMMAND_CONTEXT_UNAVAILABLE"):
        await append_command_context(SimpleNamespace(), "session-a", ("note",))


@pytest.mark.parametrize("channel,kind", [
    ("web", "bridge"), ("sdk", "sdk"), ("tui", "unclassified"),
    ("cron", "scheduled-trigger"), ("heartbeat", "task-notification"), (None, "unclassified"),
])
def test_origin_is_host_classified_and_does_not_invent_a_human_gesture(channel, kind):
    assert command_origin(channel).kind == kind


def test_channel_origin_names_its_server():
    assert command_origin("feishu").server == "feishu"
