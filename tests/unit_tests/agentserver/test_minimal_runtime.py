"""Minimal uses the real SDK, tool execution and local OpenAI-compatible HTTP."""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
import json
import asyncio
from pathlib import Path
import threading
import os
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import uuid

import pytest
import pytest_asyncio
from PIL import Image

from openjiuwen.core.runner import Runner
from jiuwenswarm.agents.harness.minimal.prompt import SYSTEM_PROMPT
from jiuwenswarm.server.runtime.agent_adapter import interface_minimal as minimal
from jiuwenswarm.server.runtime.agent_adapter.user_turn import TEAM_USER_TURN_KEY, UserTurn
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod


NORMAL_FILE_TOOLS = {"bash", "read_file", "edit_file", "glob", "write_file"}
if os.name != "nt":
    NORMAL_FILE_TOOLS.add("grep")


@contextmanager
def local_model(tool_path: Path | None = None, *, tool_name="read_file", tool_args=None, tool_batch=None,
                reviewer_reply=None, tool_call_at=1, tool_sequence=None, stall_first_stream=False):
    # Keep the SDK's lazy module imports outside the first cache management timeout.
    import_module("openai.resources.chat")
    calls = []
    retry_started = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append(body)
            if len(calls) > 1:
                retry_started.set()
            batch = None
            if tool_sequence is not None and len(calls) <= len(tool_sequence):
                batch = tool_sequence[len(calls) - 1]
            elif (tool_path is not None or tool_batch is not None) and len(calls) == tool_call_at:
                batch = tool_batch if tool_batch is not None else [{
                    "name": tool_name, "arguments": tool_args or {
                        "file_path": str(tool_path), "offset": 1, "limit": 1,
                    },
                }]
            if batch is not None:
                delta = {"role": "assistant", "tool_calls": [{
                    "index": index, "id": (f"sequence-{len(calls)}-{index}" if tool_sequence is not None
                                           else "read-probe" if len(batch) == 1 else f"probe-{index}"),
                    "type": "function", "function": {"name": item["name"],
                    "arguments": json.dumps(item["arguments"])},
                } for index, item in enumerate(batch)]}
                finish = "tool_calls"
            else:
                delta, finish = {"role": "assistant", "content": "PONG"}, "stop"
            if body.get("stream"):
                chunks = [{"id": "local", "object": "chat.completion.chunk", "created": 1,
                           "model": "minimal-test", "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                          {"id": "local", "object": "chat.completion.chunk", "created": 1,
                           "model": "minimal-test", "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]}]
                raw = ("".join("data: " + json.dumps(c) + "\n\n" for c in chunks) + "data: [DONE]\n\n").encode()
                content_type = "text/event-stream"
            else:
                content = (json.dumps(reviewer_reply)
                           if reviewer_reply is not None and body.get("response_format", {}).get("type") == "json_object"
                           else "PONG")
                raw = json.dumps({"id": "local", "object": "chat.completion", "created": 1,
                                  "model": "minimal-test", "choices": [{"index": 0,
                                  "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}]}).encode()
                content_type = "application/json"
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            if stall_first_stream and len(calls) == 1 and body.get("stream"):
                self.wfile.write(raw.split(b"\n\n", 1)[0] + b"\n\n")
                self.wfile.flush()
                retry_started.wait(timeout=5)
                return
            self.wfile.write(raw)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1", calls
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest_asyncio.fixture
async def sdk():
    await Runner.start()
    yield
    await Runner.stop()


async def adapter_for(monkeypatch, tmp_path, url, permissions=None, *, stream_idle_timeout=None):
    config = {"models": {"defaults": [{
        "model_id": "minimal-test", "is_default": True,
        "model_client_config": {"client_provider": "OpenAI", "api_base": url,
                                "api_key": "local-test-only", "model_name": "minimal-test"},
        "model_config_obj": {"temperature": 0, "max_tokens": 200},
    }]}, "permissions": permissions or {"enabled": False},
        "react": {"max_iterations": 5, "context_engine_config": {"enable_tiktoken_counter": False}}}
    if stream_idle_timeout is not None:
        config["models"]["defaults"][0]["model_client_config"]["stream_idle_timeout"] = stream_idle_timeout
    monkeypatch.setattr(minimal, "get_config", lambda: config)
    monkeypatch.setattr(minimal, "get_agent_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(minimal, "ensure_persistent_checkpointer", AsyncMock())
    from jiuwenswarm.server.runtime.session import model_selection_store
    monkeypatch.setattr(model_selection_store, "get_session_model_selection", lambda _sid: None)
    adapter = minimal.MinimalAdapter()
    await adapter.create_instance({"project_dir": str(tmp_path)})
    return adapter


@pytest.mark.asyncio
@pytest.mark.parametrize(("affinity", "capable"), [
    pytest.param(False, True, id="off"),
    pytest.param(True, True, id="on-supported"),
    pytest.param(True, False, id="on-unsupported"),
])
@pytest.mark.parametrize("explicit", [False, True], ids=["default-model", "selected-model"])
async def test_normal_eval_evicts_only_the_bound_model_session(sdk, monkeypatch, tmp_path, affinity, capable, explicit):
    from jiuwenswarm.common import eval_sessions, model_catalog
    from jiuwenswarm.runtime.session_lifecycle import SessionDescriptor, SessionKind, SessionLifecycleTarget
    from jiuwenswarm.server.runtime.session.kv_cache import kv_cache_application_runtime, kv_cache_model_provider
    from jiuwenswarm.server.runtime.session.kv_cache.kv_cache_session_lifecycle_participant import (
        KVCacheSessionLifecycleParticipant,
    )

    monkeypatch.setenv("JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY", "1")
    monkeypatch.setattr(kv_cache_application_runtime, "_runtime", None)
    turn = request()
    with local_model() as (url, calls), local_model() as (other_url, other_calls):
        adapter = await adapter_for(monkeypatch, tmp_path, url)
        try:
            config = adapter._config_cache
            config["kv_cache_affinity_config"] = {"enable_kv_cache_affinity": affinity}
            add_second_model(adapter)
            primary, other = config["models"]["defaults"]
            other["model_client_config"]["api_base"] = other_url
            # A different endpoint can support affinity even when the active model does not.
            for entry in ([primary, other] if capable else [other]):
                entry["model_client_config"]["extensions"] = {
                    "kv_cache": {"mode": "affinity", "affinity_field": "agent_hint"},
                }
            monkeypatch.setattr(kv_cache_model_provider, "get_config", lambda: config)
            monkeypatch.setattr(model_catalog, "get_config", lambda: config)
            metadata = {"session_id": turn.session_id, "mode": "normal"}
            if explicit:
                metadata["model_selection"] = {"type": "model", "id": "minimal-test"}
                turn.params["model_selection"] = metadata["model_selection"]
            eval_sessions.register(turn.session_id, metadata)
            fallback = Mock(wraps=kv_cache_model_provider.create_default_kv_cache_model)
            monkeypatch.setattr(kv_cache_model_provider, "create_default_kv_cache_model", fallback)
            runtime = kv_cache_application_runtime.get_kv_cache_runtime()
            result = await adapter.process_message_impl(turn, {"query": "Ping"})
            assert result.ok
            assert len(calls) == 1
            assert calls[0]["model"] == "minimal-test"
            assert not other_calls
            target = SessionLifecycleTarget(
                descriptor=SessionDescriptor(
                    session_id=turn.session_id, channel_id=turn.channel_id, mode="normal", work_mode="normal",
                ),
                kind=SessionKind.AGENT,
            )
            if not affinity:
                assert runtime is None
                assert "agent_hint" not in calls[0]
                assert len(calls) == 1
                return
            participant = KVCacheSessionLifecycleParticipant(runtime)
            if not explicit and capable:
                # Changing the default before cleanup must not redirect the eviction.
                primary["is_default"] = False
                other["is_default"] = True
            await participant.release_resources(target)
            assert not other_calls
            fallback.assert_not_called()
            if not capable:
                assert "agent_hint" not in calls[0]
                assert len(calls) == 1
                return
            assert calls[0]["agent_hint"]["session_id"] == turn.session_id
            assert len(calls) == 2
            assert calls[1]["model"] == calls[0]["model"] == "minimal-test"
            assert calls[1]["stream"] is False
            hint = calls[1]["agent_hint"]
            assert hint["session_id"] == turn.session_id
            assert hint["context_management"] == {
                "manage_request": True, "edits": [{"type": "evict", "target": "session"}],
            }
        finally:
            eval_sessions.release(turn.session_id)
            await adapter.cleanup()
            await kv_cache_application_runtime.close_kv_cache_runtime()


@pytest.mark.asyncio
@pytest.mark.parametrize("restore", [False, True], ids=["warm", "restored"])
async def test_normal_follow_up_keeps_history_and_uses_the_inference_binding(sdk, monkeypatch, tmp_path, restore):
    from jiuwenswarm.runtime.session_lifecycle import (
        SessionDescriptor, SessionExecutionEvent, SessionExecutionFinishedEvent, SessionForegroundEvent,
        SessionInputIntentEvent, SessionKind, SessionLifecycleTarget,
    )
    from jiuwenswarm.server.runtime.session.kv_cache import kv_cache_application_runtime, kv_cache_model_provider
    from jiuwenswarm.server.runtime.session.kv_cache.kv_cache_session_lifecycle_participant import (
        KVCacheSessionLifecycleParticipant,
    )

    monkeypatch.setenv("JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY", "0")
    monkeypatch.setattr(kv_cache_application_runtime, "_runtime", None)
    monkeypatch.setattr(kv_cache_model_provider, "get_session_model_selection", lambda _sid: None)
    first = request()
    target = SessionLifecycleTarget(
        descriptor=SessionDescriptor(
            session_id=first.session_id, channel_id=first.channel_id, mode="normal", work_mode="normal",
        ),
        kind=SessionKind.AGENT,
    )
    with local_model() as (url, calls):
        adapter = await adapter_for(monkeypatch, tmp_path, url)
        config = adapter._config_cache
        config["kv_cache_affinity_config"] = {"enable_kv_cache_affinity": True}
        config["models"]["defaults"][0]["model_client_config"]["extensions"] = {
            "kv_cache": {"mode": "affinity", "affinity_field": "agent_hint"},
        }
        monkeypatch.setattr(kv_cache_model_provider, "get_config", lambda: config)
        participant = KVCacheSessionLifecycleParticipant(kv_cache_application_runtime.get_kv_cache_runtime())
        try:
            await participant.foreground_changed(SessionForegroundEvent(target, "view", True))
            await participant.execution_started(SessionExecutionEvent(target, first.request_id))
            result = await adapter.process_message_impl(first, {"query": "FIRST_TURN_MARKER"})
            assert result.ok
            participant.execution_finished(SessionExecutionFinishedEvent(target, first.request_id, True))
            await participant.foreground_changed(SessionForegroundEvent(target, "view", False, has_history=True))
            await asyncio.gather(*participant._tasks)
            if restore:
                assert await adapter.cleanup_session_adapter(first.session_id)
            await participant.session_input_intent(SessionInputIntentEvent(target, has_history=True, view_id="view"))
            await asyncio.gather(*participant._tasks)
            result = await adapter.process_message_impl(request(first.session_id), {"query": "FOLLOW_UP_MARKER"})
            assert result.ok
            await participant.before_delete(target)
            await participant.release_resources(target)

            assert [call["stream"] for call in calls] == [True, False, False, True, False]
            assert "FIRST_TURN_MARKER" in str(calls[3]["messages"])
            assert "FOLLOW_UP_MARKER" in str(calls[3]["messages"])
            assert all(call["agent_hint"]["session_id"] == first.session_id for call in calls)
            for index, action in ((1, "offload"), (2, "prefetch"), (4, "evict")):
                assert calls[index]["agent_hint"]["context_management"] == {
                    "manage_request": True, "edits": [{"type": action, "target": "session"}],
                }
        finally:
            await participant.delete_committed(target)
            await participant.close()
            await adapter.cleanup()
            await kv_cache_application_runtime.close_kv_cache_runtime()


@pytest.mark.asyncio
@pytest.mark.parametrize("eval_mode", [True, False])
async def test_normal_retries_idle_stream_before_tool_execution(sdk, monkeypatch, tmp_path, eval_mode):
    monkeypatch.setenv("JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY", "1" if eval_mode else "0")
    target = tmp_path / "unfinished.txt"
    arguments = {"file_path": str(target), "content": "unfinished"}
    with local_model(target, tool_name="write_file", tool_args=arguments,
                     stall_first_stream=True) as (url, calls):
        adapter = await adapter_for(monkeypatch, tmp_path, url, stream_idle_timeout=0.2)
        try:
            result = await adapter.process_message_impl(request(), {"query": "Write the file."})
            assert result.ok
            assert result.payload["content"] == "PONG"
            assert len(calls) == 2
            assert all("stream_idle_timeout" not in call for call in calls)
            assert not target.exists()
            assert not any(message["role"] == "tool" for message in calls[1]["messages"])
        finally:
            await adapter.cleanup()


@pytest.mark.asyncio
async def test_prepared_normal_session_reuses_agent_on_first_model_request(sdk, monkeypatch, tmp_path):
    with local_model() as (url, calls):
        adapter = await adapter_for(monkeypatch, tmp_path, url)
        first = request()
        try:
            await adapter.prepare_session(session_id=first.session_id, channel_id=first.channel_id,
                                          mode="normal", project_dir=str(tmp_path), speculative_prewarm=True)
            state = adapter._sessions[first.session_id]
            assert calls == []
            await adapter.process_message_impl(first, {"query": "FIRST INPUT", "project_dir": str(tmp_path)})
            assert adapter._sessions[first.session_id] is state
            assert len(calls) == 1
            assert any(message["content"] == "FIRST INPUT" for message in calls[0]["messages"])
        finally:
            await adapter.cleanup()


@pytest.mark.asyncio
async def test_prepared_normal_session_rebuilds_after_sandbox_enable(sdk, monkeypatch, tmp_path):
    with local_model() as (url, calls):
        adapter = await adapter_for(monkeypatch, tmp_path, url)
        first = request()
        runtime = {"enabled": False}
        sandbox_calls = []
        monkeypatch.setattr(minimal, "get_sandbox_runtime", lambda **_: runtime)
        monkeypatch.setattr(minimal, "get_sandbox_endpoint", lambda **_: {"url": url, "type": "local"})

        def sandbox_card(endpoint, sandbox_type, *, project_dir, **_):
            sandbox_calls.append((endpoint, sandbox_type, project_dir))
            return minimal.create_local_sysop_card()

        monkeypatch.setattr(minimal, "create_sandbox_sysop_card", sandbox_card)
        try:
            await adapter.prepare_session(session_id=first.session_id, channel_id=first.channel_id,
                                          mode="normal", project_dir=str(tmp_path), speculative_prewarm=True)
            state = adapter._sessions[first.session_id]
            assert not state.sandboxed
            runtime["enabled"] = True

            await adapter.process_message_impl(first, {"query": "FIRST INPUT", "project_dir": str(tmp_path)})

            assert adapter._sessions[first.session_id].agent is not state.agent
            assert adapter._sessions[first.session_id].sandboxed
            assert sandbox_calls == [(url, "local", tmp_path.resolve())]
            assert len(calls) == 1
        finally:
            await adapter.cleanup()


@pytest.mark.asyncio
@pytest.mark.parametrize("permission_mode", ["manual", "auto"])
async def test_minimal_denied_bash_cannot_modify_files(sdk, monkeypatch, tmp_path, permission_mode):
    target = tmp_path / "must-not-exist.txt"
    with local_model(target, tool_name="bash", tool_args={
        "command": f'echo forbidden > "{target}"', "workdir": str(tmp_path),
    }) as (url, calls):
        adapter = await adapter_for(monkeypatch, tmp_path, url, permissions={
            "enabled": True, "mode": permission_mode, "tools": {"bash": "deny"},
        })
        try:
            await adapter.process_message_impl(request(), {"query": "Try the command."})
            assert not target.exists()
            results = [m for call in calls[1:] for m in call["messages"] if m["role"] == "tool"]
            assert results, calls
            assert "denied" in str(results).lower() or "permission" in str(results).lower()
        finally:
            await adapter.cleanup()


@pytest.mark.asyncio
async def test_minimal_history_and_compression_survive_reload(sdk, monkeypatch, tmp_path):
    with local_model() as (url, calls):
        adapter = await adapter_for(monkeypatch, tmp_path, url)
        adapter._config_cache["react"]["context_engine_config"].update({
            "context_window_tokens": 4096,
            "enable_reload": True,
            "compression_recall_config": {"enabled": True},
            "dialogue_compressor_config": {"trigger_context_ratio": 0.01, "min_target_context_ratio": 0.0},
        })
        sid = str(uuid.uuid4())
        try:
            await adapter.process_message_impl(request(sid), {"query": "FIRST_TURN_MARKER " * 80})
            await adapter.reload_agent_config(config_base=adapter._config_cache)
            await adapter.process_message_impl(request(sid), {"query": "SECOND_TURN_MARKER"})
            compression_calls = [c for c in calls if not c.get("stream")]
            assert compression_calls, "Expected a real compressor model request"
            assert any("FIRST_TURN_MARKER" in str(c["messages"]) for c in compression_calls)
            last = [c for c in calls if c.get("stream")][-1]
            assert "<memory_block_dialogue>" in str(last["messages"])
            assert "SECOND_TURN_MARKER" in str(last["messages"])
            assert [m["content"] for m in last["messages"] if m["role"] == "system"] == [SYSTEM_PROMPT]
            assert {tool["function"]["name"] for tool in last["tools"]} == NORMAL_FILE_TOOLS | {"skill_tool"}
        finally:
            await adapter.cleanup()


def request(sid=None, **params):
    return AgentRequest(request_id=str(uuid.uuid4()), session_id=sid or str(uuid.uuid4()),
                        channel_id="bench", params={"mode": "normal", **params})


def add_second_model(adapter):
    second = deepcopy(adapter._config_cache["models"]["defaults"][0])
    second.update(model_id="minimal-second", is_default=False)
    second["model_client_config"]["model_name"] = "minimal-second"
    adapter._config_cache["models"]["defaults"].append(second)


@pytest.mark.asyncio
@pytest.mark.parametrize("switch_model", [False, True])
async def test_minimal_permission_question_can_resume_once(sdk, monkeypatch, tmp_path, switch_model):
    target = tmp_path / "approval.txt"
    target.write_text("heading\napproved-content", encoding="utf-8")
    with local_model(target, tool_call_at=2 if switch_model else 1) as (url, calls):
        adapter = await adapter_for(monkeypatch, tmp_path, url, permissions={
            "enabled": True, "tools": {"read_file": "ask"},
        })
        sid = str(uuid.uuid4())
        selection = {"model_name": "minimal-second"} if switch_model else {}
        try:
            if switch_model:
                add_second_model(adapter)
                await adapter.process_message_impl(request(sid), {"query": "before switch"})
            req = request(sid, **selection)
            before = len(calls)
            state = await adapter._session(req)
            chunks = [c async for c in adapter.process_message_stream_impl(req, {"query": "Read approval.txt."})]
            questions = [c.payload for c in chunks if c.payload.get("event_type") == "chat.ask_user_question"]
            assert len(questions) == 1, [c.payload for c in chunks]
            assert len(calls) == before + 1
            assert not any(c.payload.get("event_type") == "chat.final" for c in chunks)
            question = questions[0]
            assert state.permission_queue.has_live(root_session_id=req.session_id)
            cards = [state.permission_queue.get(k) for k in state.permission_queue.snapshot_scope(root_session_id=req.session_id)]
            assert any(c.state == "pending" for c in cards)
            reply = minimal.InteractiveInput()
            reply.update(question["request_id"], {"approved": True, "auto_confirm": False})
            resume_request = request(req.session_id, **selection)
            assert state.model_identity == adapter._resolve_model_selection(resume_request)[1]
            resume_request.params.update(request_id=question["request_id"],
                source="permission_interrupt", interrupt_id=question["interrupt_id"],
                answers=[{"selected_options": ["allow_once"]}])
            assert (await adapter.handle_user_answer(resume_request)).ok
            assert len(calls) == before + 2
            assert "approved-content" in str(calls[-1]["messages"])
            with pytest.raises(Exception):
                await adapter.process_message_impl(request(req.session_id, **selection), {"query": reply})
            assert len(calls) == before + 2
        finally:
            await adapter.cleanup()


@pytest.mark.asyncio
@pytest.mark.parametrize("evaluation", [True, False])
async def test_minimal_cancel_stops_active_stream(sdk, monkeypatch, tmp_path, evaluation):
    monkeypatch.setenv("JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY", "1" if evaluation else "0")
    with local_model() as (url, _calls):
        adapter = await adapter_for(monkeypatch, tmp_path, url)
        req = request()
        state = await adapter._session(req)
        started = asyncio.Event()
        async def waiting_stream(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()
            yield None
        monkeypatch.setattr(state.agent, "stream", waiting_stream)
        task = asyncio.create_task(adapter.process_message_impl(req, {"query": "wait"}))
        try:
            await asyncio.wait_for(started.wait(), 5)
            response = await adapter.process_interrupt(request(req.session_id, intent="cancel"))
            assert response.ok
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 5)
            assert not state.pending
            if evaluation:
                assert not adapter.has_session_runtime(req.session_id)
        finally:
            await adapter.cleanup()


@pytest.mark.asyncio
async def test_minimal_cold_session_restore_keeps_history(sdk, monkeypatch, tmp_path):
    with local_model() as (url, calls):
        sid = str(uuid.uuid4())
        adapter = await adapter_for(monkeypatch, tmp_path, url)
        await adapter.process_message_impl(request(sid), {"query": "RESTORE_FIRST_TURN"})
        await adapter.cleanup()
        restored = await adapter_for(monkeypatch, tmp_path, url)
        try:
            await restored.process_message_impl(request(sid), {"query": "RESTORE_SECOND_TURN"})
            assert "RESTORE_FIRST_TURN" in str(calls[-1]["messages"])
            assert "RESTORE_SECOND_TURN" in str(calls[-1]["messages"])
            assert {tool["function"]["name"] for tool in calls[-1]["tools"]} == NORMAL_FILE_TOOLS | {"skill_tool"}
        finally:
            await restored.cleanup()


@pytest.mark.asyncio
@pytest.mark.parametrize("permission_mode", ["manual", "auto"])
async def test_minimal_bash_edits_and_tests_real_file(sdk, monkeypatch, tmp_path, permission_mode):
    target = tmp_path / "result.py"
    if os.name == "nt":
        command = ("Set-Content -LiteralPath result.py -Encoding ascii -Value 'assert 1 + 1 == 2'; "
                   f"& '{sys.executable}' result.py; "
                   "if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; Write-Output TEST_OK")
    else:
        command = f"printf '%s\\n' 'assert 1 + 1 == 2' > result.py && '{sys.executable}' result.py && echo TEST_OK"
    with local_model(target, tool_name="bash", tool_args={
        "command": command, "workdir": str(tmp_path),
        "shell_type": "powershell" if os.name == "nt" else "bash",
    }) as (url, calls):
        adapter = await adapter_for(monkeypatch, tmp_path, url, permissions={"enabled": False, "mode": permission_mode})
        try:
            await adapter.process_message_impl(request(), {"query": "Create and test result.py."})
            assert target.exists(), calls[-1]["messages"]
            assert target.read_text() == "assert 1 + 1 == 2\n"
            results = [m["content"] for m in calls[-1]["messages"] if m["role"] == "tool"]
            assert len(results) == 1
            assert "TEST_OK" in results[0] and "Exit Code: 0" in results[0]
            assert f"Command: {command}" not in results[0]
        finally:
            await adapter.cleanup()


@pytest.mark.asyncio
@pytest.mark.parametrize("success", [True, False])
async def test_minimal_bash_omits_only_the_echo_from_model_text(monkeypatch, success):
    command = "python - <<'PY'\nprint('hello')\nPY"
    prefix = "Warning\n" if success else "Timed out\nWarning\n"
    streams = "Stdout: Command: echo keep\nStdout: real\n\nStderr: details\nExit Code: " + ("0" if success else "-1")
    original = prefix + f"Command: {command}\n" + streams
    raw = minimal.ToolOutput(success=success, data={"content": original}, error=None if success else original)
    before = raw.model_dump()
    monkeypatch.setattr(minimal.BashTool, "invoke", AsyncMock(return_value=raw))
    tool = minimal._build_session_tools(None, lambda: [])[0]
    result = await tool.invoke({"command": command})
    assert tool.render_for_llm(result) == prefix + streams
    assert result.model_dump() == before
    assert minimal.BashTool(None, language="en").render_for_llm(result) == original


@pytest.mark.asyncio
async def test_minimal_bash_stream_keeps_chunks_and_unmatched_commands(monkeypatch):
    async def stream(_self, _inputs):
        yield minimal.ToolOutput(success=True, data={"text": "ok"})
        yield minimal.ToolOutput(success=True, data={"content": "Command: echo ok\nStdout: ok"})

    monkeypatch.setattr(minimal.BashTool, "stream", stream)
    tool = minimal._build_session_tools(None, lambda: [])[0]
    chunks = [chunk async for chunk in tool.stream({"command": "echo ok"})]
    other = [chunk async for chunk in tool.stream({"command": "echo other"})]
    assert chunks[0].data == {"text": "ok"}
    assert tool.render_for_llm(chunks[1]) == "Stdout: ok"
    assert tool.render_for_llm(other[1]) == "Command: echo ok\nStdout: ok"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("permission_mode", "eval_mode"),
    [("disabled", False), ("manual", False), ("auto", False), ("auto", True)],
)
async def test_minimal_model_switch_keeps_prompt_tools_and_compression(
    sdk, monkeypatch, tmp_path, permission_mode, eval_mode,
):
    monkeypatch.setenv("JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY", "1" if eval_mode else "0")
    target = tmp_path / "after-switch.txt"
    skill_path = tmp_path / "skills" / "switch-probe" / "SKILL.md"
    skill_path.parent.mkdir(parents=True)
    skill_path.write_text("---\nname: switch-probe\n---\nMODEL_SWITCH_SKILL", encoding="utf-8")
    command = (f"Set-Content -LiteralPath '{target}' -Encoding ascii -Value switched"
               if os.name == "nt" else f"printf switched > '{target}'")
    batch = [{"name": "bash", "arguments": {
        "command": command, "shell_type": "powershell" if os.name == "nt" else "bash",
    }}]
    with local_model(tool_batch=batch, tool_call_at=2) as (url, calls):
        adapter = await adapter_for(monkeypatch, tmp_path, url, permissions={
            "enabled": permission_mode != "disabled", "mode": permission_mode, "tools": {"bash": "deny"},
        })
        adapter.set_skill_manager(SimpleNamespace(
            list_enabled_skill_names=lambda: ["switch-probe"],
            get_skill_meta=lambda name: {"skill_dir": str(skill_path.parent), "skill_file": str(skill_path)},
        ))
        add_second_model(adapter)
        sid = str(uuid.uuid4())
        try:
            await adapter.process_message_impl(request(sid), {"query": "before switch"})
            if eval_mode:
                assert not adapter.has_session_runtime(sid)
                await adapter.process_message_impl(request(sid, model_name="minimal-second"), {"query": "after switch"})
                assert not adapter.has_session_runtime(sid)
                assert calls[-1]["model"] == "minimal-second"
                assert "before switch" not in str(calls[-1]["messages"])
                assert {tool["function"]["name"] for tool in calls[-1]["tools"]} == NORMAL_FILE_TOOLS
                assert target.read_text().strip() == "switched"
                return
            state = adapter._sessions[sid]
            required = (minimal.MinimalAttachments, minimal.JiuSwarmStreamEventRail)
            permission_rails = (
                minimal.RootPermissionQueueRail, minimal.RootContextRail, minimal.RootPermissionCompletionRail,
            )
            required += permission_rails
            persistent = state.agent.find_rails_by_type(required)
            assert len(persistent) == len(required)
            assert {type(rail) for rail in persistent} == set(required)
            assert all(state.agent.is_registered_rail(rail) for rail in persistent)
            old_permission = state.permission
            old_compressor, = state.agent.find_rails_by_type((minimal.ContextProcessorRail,))
            state.attachments.shell = "MODEL_SWITCH_SHELL"
            state.attachments.platform_name = "MODEL_SWITCH_PLATFORM"
            turn = UserTurn(text="after switch", channel="web", language="en", files={}, skills=["switch-probe"])
            await adapter.process_message_impl(request(sid, model_name="minimal-second"), {TEAM_USER_TURN_KEY: turn})
            assert calls[-1]["model"] == "minimal-second"
            assert "before switch" in str(calls[-1]["messages"])
            assert [m["content"] for m in calls[-1]["messages"] if m["role"] == "system"] == [SYSTEM_PROMPT]
            expected_tools = NORMAL_FILE_TOOLS | {"skill_tool"}
            assert {tool["function"]["name"] for tool in calls[-1]["tools"]} == expected_tools
            switched = [call for call in calls if call["model"] == "minimal-second"]
            assert len(switched) == 2
            for call in switched:
                assert str(call["messages"]).count("MODEL_SWITCH_SKILL") == 1
                assert "Current working directory:" in str(call["messages"])
                assert "Platform: MODEL_SWITCH_PLATFORM" in str(call["messages"])
                assert "Shell: MODEL_SWITCH_SHELL" in str(call["messages"])
            assert len(state.agent.find_rails_by_type(required)) == len(persistent)
            for rail in persistent:
                assert state.agent.is_registered_rail(rail) and not state.agent.is_pending_rail(rail)
            compressor, = state.agent.find_rails_by_type((minimal.ContextProcessorRail,))
            assert compressor is not old_compressor and state.agent.is_registered_rail(compressor)
            if permission_mode == "disabled":
                assert target.read_text().strip() == "switched"
            else:
                assert state.permission is not old_permission
                assert state.agent.is_registered_rail(state.permission)
                assert not state.agent.is_pending_rail(state.permission)
                assert not target.exists()
                results = [message for message in calls[-1]["messages"] if message["role"] == "tool"]
                assert "denied" in str(results).lower() or "permission" in str(results).lower()
        finally:
            await adapter.cleanup()


@pytest.mark.asyncio
async def test_minimal_tool_schemas_match_sdk(sdk, monkeypatch, tmp_path):
    with local_model() as (url, calls):
        adapter = await adapter_for(monkeypatch, tmp_path, url)
        try:
            req = request()
            await adapter.process_message_impl(req, {"query": "Say PONG."})
            state = adapter._sessions[req.session_id]
            expected = [minimal.BashTool(state.operation, language="en"),
                        minimal.ReadFileTool(state.operation, language="en", enable_image_multimodal=True),
                        minimal.EditFileTool(state.operation, language="en"),
                        minimal.GlobTool(state.operation, language="en"),
                        minimal.WriteFileTool(state.operation, language="en"),
                        minimal.SkillTool(state.operation, get_skills=adapter._skills, language="en")]
            search_tool = "bash" if os.name == "nt" else "grep"
            if search_tool == "grep":
                expected.append(minimal.GrepTool(state.operation, language="en"))
            actual = {tool["function"]["name"]: tool["function"] for tool in calls[0]["tools"]}
            for tool in expected:
                if tool.card.name == "skill_tool":
                    assert actual[tool.card.name]["description"] == minimal.SKILL_TOOL_DESCRIPTION
                    assert tool.card.description != minimal.SKILL_TOOL_DESCRIPTION
                parameters = json.loads(json.dumps(actual[tool.card.name]["parameters"]))
                # Swarm adds this shared display-only field to all tool schemas.
                if "call_goal" not in tool.card.input_params["properties"]:
                    parameters["properties"].pop("call_goal", None)
                if tool.card.name == "read_file":
                    assert actual["read_file"]["description"] == tool.card.description.replace("grep", search_tool)
                if tool.card.name == "bash":
                    sdk_description = tool.card.description.replace("grep", search_tool)
                    assert actual["bash"]["description"].startswith(sdk_description.split("For background work")[0])
                assert parameters == tool.card.input_params
            assert "run_in_background" in actual["bash"]["parameters"]["properties"]
            description = actual["bash"]["description"]
            assert set(actual) == NORMAL_FILE_TOOLS | {"skill_tool"}
            assert len(actual) == len(calls[0]["tools"])
            for available in ("edit_file", "write_file", "glob"):
                assert available in description
            assert f"{search_tool} to locate text" in description
            if os.name == "nt":
                assert "grep" not in description and "grep" not in actual["read_file"]["description"]
            assert "Run focused tests first" in description
            system = [item["content"] for item in calls[0]["messages"] if item["role"] == "system"]
            assert system == [SYSTEM_PROMPT]
            assert "issue multiple tool calls in the same response" in system[0]
            assert "Wait for prerequisite results" in system[0]
            assert "do not edit the same file concurrently" in system[0]
            assert "issue multiple tool calls" not in description
            sdk_edit = next(tool for tool in expected if tool.card.name == "edit_file")
            assert actual["edit_file"]["description"].endswith(sdk_edit.card.description)
            assert "Prefer edit_file for partial changes" in actual["edit_file"]["description"]
            assert "read all lines with read_file" in actual["write_file"]["description"]
            for name in ("edit_file", "write_file"):
                assert f"{search_tool}, cat and sed" in actual[name]["description"]
            assert "After a timeout" in description
            assert "Do not repeat the full suite unchanged" in description
            assert "Report incomplete verification when blocked" in description
            assert "Preserve the test command's exit code" in description
            assert "check the returned PID" in description
            assert "await notification" not in description
            assert "returned path if accessible" in description
            assert "do not bypass hooks" in description
            assert "default 300, max 3600" in actual["bash"]["parameters"]["properties"]["timeout"]["description"]
            skill_description = actual["skill_tool"]["description"]
            assert "known, enabled skill" in skill_description
            assert "<skill> attachment directly" in skill_description
            assert "missing from context or need refreshing" in skill_description
            assert "relative_file_path for supporting files or nested skills" in skill_description
        finally:
            await adapter.cleanup()


@pytest.mark.asyncio
async def test_minimal_real_request_tools_skill_order_and_absolute_lines(sdk, monkeypatch, tmp_path):
    target = tmp_path / "source.txt"
    target.write_text("one\ntwo\nthree\n", encoding="utf-8")
    skill_path = tmp_path / "skills" / "probe" / "SKILL.md"
    skill_path.parent.mkdir(parents=True)
    skill_path.write_text("---\nname: probe\n---\nFULL_SKILL_BODY_MARKER", encoding="utf-8")
    with local_model(target) as (url, calls):
        adapter = await adapter_for(monkeypatch, tmp_path, url)
        adapter.set_skill_manager(SimpleNamespace(
            list_enabled_skill_names=lambda: ["probe"],
            get_skill_meta=lambda name: {"skill_dir": str(skill_path.parent), "skill_file": str(skill_path)},
        ))
        req = request()
        turn = UserTurn(text="Read the selected line.", channel="web", language="en", files={}, skills=["probe"])
        try:
            chunks = [c async for c in adapter.process_message_stream_impl(req, {TEAM_USER_TURN_KEY: turn})]
            assert any(c.payload.get("event_type") == "chat.final" for c in chunks)
            assert len(calls) == 2
            first = calls[0]
            systems = [m["content"] for m in first["messages"] if m["role"] == "system"]
            assert systems == [SYSTEM_PROMPT]
            assert {t["function"]["name"] for t in first["tools"]} == NORMAL_FILE_TOOLS | {"skill_tool"}
            users = [m for m in first["messages"] if m["role"] == "user"]
            assert "Read the selected line." in str(users[-2]["content"])
            assert "<skill>" in str(users[-1]["content"])
            assert "FULL_SKILL_BODY_MARKER" in str(users[-1]["content"])
            assert str(calls[1]["messages"]).count("FULL_SKILL_BODY_MARKER") == 1
            results = [m for m in calls[1]["messages"] if m["role"] == "tool"]
            assert "2\\ttwo" in json.dumps(results) or "2\ttwo" in str(results)
            assert adapter._sessions[req.session_id].agent.deep_config.enable_task_loop is False
        finally:
            await adapter.cleanup()


@pytest.mark.asyncio
async def test_minimal_skill_tool_reads_reference_after_main_attachment(sdk, monkeypatch, tmp_path):
    skill_path = tmp_path / "skills" / "probe" / "SKILL.md"
    reference = skill_path.parent / "references" / "checklist.md"
    reference.parent.mkdir(parents=True)
    skill_path.write_text("---\nname: probe\n---\nMAIN_SKILL_ONCE\nRead references/checklist.md.", encoding="utf-8")
    reference.write_text("REFERENCE_ONLY_IN_TOOL_RESULT", encoding="utf-8")
    batch = [{"name": "skill_tool", "arguments": {
        "skill_name": "probe", "relative_file_path": "references/checklist.md",
    }}]
    with local_model(tool_batch=batch) as (url, calls):
        adapter = await adapter_for(monkeypatch, tmp_path, url)
        adapter.set_skill_manager(SimpleNamespace(
            list_enabled_skill_names=lambda: ["probe"],
            get_skill_meta=lambda name: {"skill_dir": str(skill_path.parent), "skill_file": str(skill_path)},
        ))
        turn = UserTurn(text="Read the skill reference.", channel="web", language="en", files={}, skills=["probe"])
        try:
            await adapter.process_message_impl(request(), {TEAM_USER_TURN_KEY: turn})
            assert len(calls) == 2
            assert str(calls[0]["messages"]).count("MAIN_SKILL_ONCE") == 1
            assert "REFERENCE_ONLY_IN_TOOL_RESULT" not in str(calls[0]["messages"])
            assert str(calls[1]["messages"]).count("MAIN_SKILL_ONCE") == 1
            results = [m for m in calls[1]["messages"] if m["role"] == "tool"]
            assert len(results) == 1
            assert "REFERENCE_ONLY_IN_TOOL_RESULT" in str(results[0]["content"])
            users = [m for m in calls[1]["messages"] if m["role"] == "user"]
            assert "REFERENCE_ONLY_IN_TOOL_RESULT" not in str(users)
            assert [m["content"] for m in calls[1]["messages"] if m["role"] == "system"] == [SYSTEM_PROMPT]
        finally:
            await adapter.cleanup()


@pytest.mark.asyncio
@pytest.mark.parametrize("eval_mode", [False, True])
async def test_minimal_read_image_reaches_actual_model_request(sdk, monkeypatch, tmp_path, eval_mode):
    monkeypatch.setenv("JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY", "1" if eval_mode else "0")
    target = tmp_path / "wide.jpg"
    Image.new("RGB", (2000, 100), "white").save(target, quality=1, optimize=True)
    with local_model(target) as (url, calls):
        adapter = await adapter_for(monkeypatch, tmp_path, url)
        try:
            req = request()
            await adapter.process_message_impl(req, {"query": "Inspect the image."})
            assert len(calls) == 2
            assert "data:image/" in json.dumps(calls[1]["messages"])
            if eval_mode:
                minimal.ensure_persistent_checkpointer.assert_not_awaited()
                assert req.session_id not in adapter._sessions
                assert req.session_id not in adapter._locks
            else:
                assert adapter._sessions[req.session_id].agent.deep_config.enable_read_image_multimodal is True
        finally:
            await adapter.cleanup()


def test_factory_selects_independent_minimal_adapter():
    from jiuwenswarm.server.runtime.agent_adapter.agent_adapters import create_adapter
    adapter = create_adapter("harness", mode="normal")
    assert type(adapter) is minimal.MinimalAdapter
    assert len(type(adapter).__mro__) == 2


@pytest.mark.asyncio
async def test_minimal_adapter_rejects_unsupported_mode():
    with pytest.raises(ValueError, match="only supports normal"):
        await minimal.MinimalAdapter().create_instance(mode="unsupported")


@pytest.mark.asyncio
async def test_facade_keeps_minimal_user_text_and_selected_skills(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter import interface
    monkeypatch.setattr(interface, "get_config", lambda: {})
    facade = object.__new__(interface.JiuWenSwarm)
    req = request(skills=["probe"], query="/probe check this")
    inputs, memory, turn = await facade.build_inputs_async(req)
    assert inputs["query"] == "/probe check this"
    assert inputs[TEAM_USER_TURN_KEY] is turn
    assert turn.resolved_skills == ["probe"]
    assert memory == "off"
    assert facade._adapter_mode_for_request(req) == "normal"


@pytest.mark.asyncio
async def test_minimal_facade_cleanup_releases_only_target_session(sdk, monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime.agent_adapter.interface import JiuWenSwarm
    with local_model() as (url, calls):
        adapter = await adapter_for(monkeypatch, tmp_path, url)
        first, second = request(), request()
        try:
            await adapter.process_message_impl(first, {"query": "RETAIN_FIRST_HISTORY"})
            await adapter.process_message_impl(second, {"query": "Keep this other session."})
            operation_id = adapter._sessions[first.session_id].operation_id
            facade = object.__new__(JiuWenSwarm)
            facade._adapter = adapter
            facade._session_manager = SimpleNamespace(close_session=AsyncMock(return_value=False),
                                                     has_session_runtime=lambda sid: False)
            assert await facade.cleanup_session_runtime(first.session_id)
            assert not facade.has_session_runtime(first.session_id)
            assert first.session_id not in adapter._locks
            assert Runner.resource_mgr.get_sys_operation(operation_id) is None
            assert facade.has_session_runtime(second.session_id)
            await adapter.process_message_impl(request(first.session_id), {"query": "Restore the first session."})
            assert "RETAIN_FIRST_HISTORY" in str(calls[-1]["messages"])
        finally:
            await adapter.cleanup()


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["fresh_input", "cancel", "cleanup"])
async def test_minimal_supersedes_paused_permission_without_executing_old_tool(sdk, monkeypatch, tmp_path, action):
    target = tmp_path / "pending.txt"
    target.write_text("heading\nMUST_NOT_BE_READ", encoding="utf-8")
    with local_model(target) as (url, calls):
        adapter = await adapter_for(monkeypatch, tmp_path, url, permissions={
            "enabled": True, "tools": {"read_file": "ask"},
        })
        req = request()
        try:
            await adapter.process_message_impl(req, {"query": "Read pending.txt."})
            assert len(await adapter.pending_interactions(req.session_id)) == 1
            if action == "cancel":
                assert (await adapter.process_interrupt(request(req.session_id, intent="cancel"))).ok
            elif action == "cleanup":
                assert await adapter.cleanup_session_adapter(req.session_id)
            response = await adapter.process_message_impl(request(req.session_id), {"query": "Ignore the old task. Say PONG."})
            assert response.payload["content"] == "PONG"
            assert len(calls) == 2
            assert "MUST_NOT_BE_READ" not in str(calls[-1]["messages"])
            assert await adapter.pending_interactions(req.session_id) == []
            assert not adapter._sessions[req.session_id].permission_queue.has_live(root_session_id=req.session_id)
            stale = request(req.session_id, request_id="read-probe", source="permission_interrupt",
                            answers=[{"selected_options": ["allow_once"]}])
            assert not (await adapter.handle_user_answer(stale)).ok
            assert len(calls) == 2
        finally:
            await adapter.cleanup()


@pytest.mark.asyncio
async def test_minimal_sdk_background_bash_preserves_sibling_tool_results(sdk, monkeypatch, tmp_path):
    target = tmp_path / "background.txt"
    source = tmp_path / "parallel-read.txt"
    source.write_text("heading\nREAD_SIBLING_COMPLETED", encoding="utf-8")
    command = ("Set-Content -LiteralPath background.txt -Encoding ascii -Value BACKGROUND_COMPLETED"
               if os.name == "nt" else "printf BACKGROUND_COMPLETED > background.txt")
    with local_model(tool_batch=[
        {"name": "bash", "arguments": {"command": command, "workdir": str(tmp_path),
                                       "shell_type": "powershell" if os.name == "nt" else "bash",
                                       "run_in_background": True}},
        {"name": "read_file", "arguments": {"file_path": str(source), "offset": 1, "limit": 1}},
    ]) as (url, calls):
        adapter = await adapter_for(monkeypatch, tmp_path, url)
        try:
            await adapter.process_message_impl(request(), {"query": "Run both tool calls."})
            async with asyncio.timeout(5):
                while not target.exists():
                    await asyncio.sleep(0.02)
            assert target.read_text().strip() == "BACKGROUND_COMPLETED"
            results = {item["tool_call_id"]: item["content"]
                       for item in calls[-1]["messages"] if item["role"] == "tool"}
            assert "started in background" in results["probe-0"]
            assert "READ_SIBLING_COMPLETED" in results["probe-1"]
        finally:
            await adapter.cleanup()


@pytest.mark.asyncio
@pytest.mark.parametrize("directory_source", ["workspace", "metadata", "normalized"])
@pytest.mark.parametrize("permission_mode", ["disabled", "manual", "auto"])
async def test_minimal_initial_workspace_uses_effective_request(
    sdk, monkeypatch, tmp_path, directory_source, permission_mode,
):
    project = tmp_path / "benchmark"
    project.mkdir()
    target = project / "evidence.txt"
    command = ("Set-Content -LiteralPath evidence.txt -Encoding ascii -Value WORKSPACE_BOUND"
               if os.name == "nt" else "printf WORKSPACE_BOUND > evidence.txt")
    with local_model(target, tool_name="bash", tool_args={
        "command": command, "shell_type": "powershell" if os.name == "nt" else "bash",
    }, reviewer_reply={"outcome": "allow_once", "reason_code": "requested_workspace_write",
                       "rationale": "The user requested this evidence file in the task directory."}) as (url, calls):
        adapter = await adapter_for(monkeypatch, tmp_path, url, permissions={
            "enabled": permission_mode != "disabled", "mode": permission_mode, "tools": {"bash": "allow"},
        })
        adapter._overrides.pop("project_dir")
        req = request()
        req.req_method = ReqMethod.CHAT_SEND
        inputs = {"query": "Write evidence.txt in the task directory."}
        if directory_source == "workspace":
            req.params.update(workspace_dir=str(project), cwd=str(project))
            inputs.update(workspace_dir=str(project), cwd=str(project))
        elif directory_source == "metadata":
            req.metadata = {"project_dir": str(project)}
            inputs["project_dir"] = str(project)
        else:
            inputs["project_dir"] = str(project)
        try:
            response = await adapter.process_message_impl(req, inputs)
            assert response.payload["content"] == "PONG"
            assert target.read_text().strip() == "WORKSPACE_BOUND"
            assert not (tmp_path / "evidence.txt").exists()
            assert adapter._sessions[req.session_id].paths.runtime_workspace_root == project
            assert len([call for call in calls if call.get("stream")]) == 2
            if permission_mode == "auto":
                assert len([call for call in calls if call.get("response_format", {}).get("type") == "json_object"]) == 1
        finally:
            await adapter.cleanup()


@pytest.mark.asyncio
@pytest.mark.parametrize("permission_mode", ["disabled", "manual", "auto"])
async def test_minimal_initial_workspace_cannot_change_after_first_turn(sdk, monkeypatch, tmp_path, permission_mode):
    project = tmp_path / "first"
    other = tmp_path / "other"
    project.mkdir()
    other.mkdir()
    with local_model() as (url, calls):
        adapter = await adapter_for(monkeypatch, tmp_path, url, permissions={
            "enabled": permission_mode != "disabled", "mode": permission_mode,
        })
        adapter._overrides.pop("project_dir")
        req = request(workspace_dir=str(project))
        inputs = {"query": "Say PONG.", "workspace_dir": str(project)}
        try:
            await adapter.process_message_impl(req, inputs)
            binding = adapter._sessions[req.session_id].paths
            before = len(calls)
            with pytest.raises(ValueError, match="runtime_workspace_changed:new_session_required"):
                await adapter.process_message_impl(
                    request(req.session_id, workspace_dir=str(other)),
                    {"query": "Move elsewhere.", "workspace_dir": str(other)},
                )
            assert len(calls) == before
            assert adapter._sessions[req.session_id].paths is binding
            assert binding.runtime_workspace_root == project
            response = await adapter.process_message_impl(request(req.session_id), inputs)
            assert response.payload["content"] == "PONG"
            assert len(calls) == before + 1
        finally:
            await adapter.cleanup()


@pytest.mark.asyncio
async def test_minimal_initial_workspace_rejects_conflicting_roots(sdk, monkeypatch, tmp_path):
    project = tmp_path / "project"
    other = tmp_path / "other"
    project.mkdir()
    other.mkdir()
    with local_model() as (url, calls):
        adapter = await adapter_for(monkeypatch, tmp_path, url)
        req = request(project_dir=str(project), workspace_dir=str(other))
        try:
            with pytest.raises(ValueError, match="runtime_workspace_changed:new_session_required"):
                await adapter.process_message_impl(req, {
                    "query": "Say PONG.", "project_dir": str(project), "workspace_dir": str(other),
                })
            assert calls == []
        finally:
            await adapter.cleanup()


@pytest.mark.asyncio
async def test_minimal_initial_workspace_does_not_promote_cwd(sdk, monkeypatch, tmp_path):
    arbitrary = tmp_path / "cwd-only"
    arbitrary.mkdir()
    with local_model() as (url, calls):
        adapter = await adapter_for(monkeypatch, tmp_path, url)
        adapter._overrides.pop("project_dir")
        req = request(cwd=str(arbitrary))
        try:
            response = await adapter.process_message_impl(req, {"query": "Say PONG.", "cwd": str(arbitrary)})
            assert response.payload["content"] == "PONG"
            binding = adapter._sessions[req.session_id].paths
            assert binding.is_projectless
            assert binding.runtime_workspace_root != arbitrary
        finally:
            await adapter.cleanup()


@pytest.mark.asyncio
async def test_minimal_initial_workspace_keeps_normalizer_fallback(sdk, monkeypatch, tmp_path):
    with local_model() as (url, calls):
        adapter = await adapter_for(monkeypatch, tmp_path, url)
        adapter._overrides.pop("project_dir")
        req = request(workspace_dir=str(tmp_path / "rejected-workspace"))
        try:
            # Missing normalized workspace_dir means the facade rejected the
            # override, for example because its mkdir failed.
            response = await adapter.process_message_impl(req, {"query": "Say PONG."})
            assert response.payload["content"] == "PONG"
            assert adapter._sessions[req.session_id].paths.is_projectless
        finally:
            await adapter.cleanup()


@pytest.mark.asyncio
async def test_minimal_padded_session_id_keeps_permission_scope(sdk, monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime.session import model_selection_store

    target = tmp_path / "padded-session.txt"
    target.write_text("heading\nPADDED_SESSION_APPROVED", encoding="utf-8")
    with local_model(target) as (url, calls):
        adapter = await adapter_for(monkeypatch, tmp_path, url, permissions={
            "enabled": True, "tools": {"read_file": "ask"},
        })
        sid = str(uuid.uuid4())
        padded = f" \t{sid}\n"
        stored_ids = []

        def stored_selection(session_id):
            stored_ids.append(session_id)
            return None

        monkeypatch.setattr(model_selection_store, "get_session_model_selection", stored_selection)
        original_session = adapter._session
        admissions = {}

        async def bounded_session(req, inputs=None):
            # A pre-fix busy loop never yields, so an asyncio timeout cannot stop it.
            admissions[req.request_id] = admissions.get(req.request_id, 0) + 1
            if admissions[req.request_id] > 2:
                raise AssertionError("Session admission did not settle for a padded id")
            return await original_session(req, inputs)

        monkeypatch.setattr(adapter, "_session", bounded_session)
        req = request(padded)
        try:
            chunks = [chunk async for chunk in adapter.process_message_stream_impl(req, {"query": "Read the file."})]
            question, = [chunk.payload for chunk in chunks
                         if chunk.payload.get("event_type") == "chat.ask_user_question"]
            assert req.session_id == padded
            assert set(adapter._sessions) == {sid}
            state = adapter._sessions[sid]
            assert adapter.get_session_workspace_paths(padded) is state.paths
            assert adapter.has_session_runtime(padded)
            assert await adapter.pending_interactions(padded) == [question]
            assert state.permission_queue.has_live(root_session_id=sid)
            assert not state.permission_queue.has_live(root_session_id=padded)
            assert await adapter.get_context_usage(padded) == await adapter.get_context_usage(sid)

            resume = request(f"\n{sid}\t", request_id=question["request_id"], source="permission_interrupt",
                             interrupt_id=question["interrupt_id"], answers=[{"selected_options": ["allow_once"]}])
            assert (await adapter.handle_user_answer(resume)).ok
            assert len(calls) == 2 and "PADDED_SESSION_APPROVED" in str(calls[-1]["messages"])
            assert set(stored_ids) == {sid}
            assert not await adapter.pending_interactions(padded)
            abort = AsyncMock(wraps=state.agent.abort)
            monkeypatch.setattr(state.agent, "abort", abort)
            assert await adapter.cancel_session_tasks(padded) == 0
            assert (await adapter.process_interrupt(request(padded, intent="cancel"))).ok
            assert abort.await_count == 2
            await adapter.reload_agent_config(config_base=adapter._config_cache, target_session_id=padded)
            assert state.model_identity == ""
            assert await adapter.cleanup_session_adapter(padded)
            assert not adapter.has_session_runtime(padded)
        finally:
            await adapter.cleanup()


@pytest.mark.asyncio
@pytest.mark.parametrize("session_id", [None, "", " \t\n"])
async def test_minimal_empty_session_id_is_rejected(session_id):
    adapter = minimal.MinimalAdapter()
    with pytest.raises(ValueError, match="requires a session_id"):
        await adapter.process_message_impl(replace(request(), session_id=session_id), {"query": "hello"})
    assert not adapter.has_session_runtime()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["add", "remove", "replace"])
async def test_minimal_reload_handles_sessions_changing_while_waiting(monkeypatch, change):
    blocked = asyncio.Event()

    class ObservableLock(asyncio.Lock):
        async def acquire(self):
            blocked.set()
            return await super().acquire()

    def state(identity, lock):
        return SimpleNamespace(model_identity=identity, lock=lock,
                               agent=SimpleNamespace(strip_rails_by_type=Mock(), add_rail=Mock()))

    adapter = minimal.MinimalAdapter()
    lock = ObservableLock()
    old = state("old-model", lock)
    new = state("new-model", asyncio.Lock())
    adapter._sessions["sid"] = old
    monkeypatch.setattr(adapter, "_compression_rail", lambda: object())
    await lock.acquire()
    blocked.clear()
    reload_task = asyncio.create_task(adapter.reload_agent_config(config_base={}))
    try:
        await asyncio.wait_for(blocked.wait(), 2)
        if change == "add":
            adapter._sessions["new"] = new
        elif change == "remove":
            adapter._sessions.pop("sid")
        else:
            adapter._sessions["sid"] = new
        lock.release()
        await asyncio.wait_for(reload_task, 2)
        if change == "add":
            assert old.model_identity == ""
            old.agent.add_rail.assert_called_once()
        else:
            assert old.model_identity == "old-model"
            old.agent.strip_rails_by_type.assert_not_called()
            old.agent.add_rail.assert_not_called()
        assert new.model_identity == "new-model"
        new.agent.add_rail.assert_not_called()
    finally:
        if lock.locked():
            lock.release()
        if not reload_task.done():
            reload_task.cancel()
        await asyncio.gather(reload_task, return_exceptions=True)


@pytest.mark.asyncio
async def test_eval_parallel_turns_keep_tools_and_context_private(sdk, monkeypatch, tmp_path):
    monkeypatch.setenv("JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY", "1")
    with local_model() as (url, calls):
        adapter = await adapter_for(monkeypatch, tmp_path, url)
        requests = [request() for _ in range(3)]
        try:
            results = await asyncio.gather(*(
                adapter.process_message_impl(req, {"query": req.session_id}) for req in requests
            ))
            assert all(response.ok for response in results)
            assert len(calls) == len(requests)
            for req in requests:
                assert sum(req.session_id in str(call["messages"]) for call in calls) == 1
            assert not adapter._sessions and not adapter._locks
            assert not adapter.has_session_runtime()
        finally:
            await adapter.cleanup()


@pytest.mark.asyncio
@pytest.mark.parametrize("eval_mode", [True, False])
@pytest.mark.parametrize("tool_name", [
    "edit_file", "write_file", "glob",
    pytest.param("grep", marks=pytest.mark.skipif(os.name == "nt", reason="Normal uses bash on Windows")),
])
async def test_normal_file_tools_execute_through_model(sdk, monkeypatch, tmp_path, eval_mode, tool_name):
    monkeypatch.setenv("JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY", "1" if eval_mode else "0")
    target = tmp_path / "probe.py"
    target.write_text("NEEDLE = 'before'\n", encoding="utf-8")
    created = tmp_path / "created.py"
    arguments = {
        "edit_file": {"file_path": str(target), "old_string": "'before'", "new_string": "'after'"},
        "write_file": {"file_path": str(created), "content": "CREATED = True\n"},
        "grep": {"pattern": "NEEDLE", "path": str(tmp_path)},
        "glob": {"pattern": "*.py", "path": str(tmp_path)},
    }
    sequence = []
    if tool_name == "edit_file":
        sequence.append([{"name": "read_file", "arguments": {"file_path": str(target)}}])
    sequence.append([{"name": tool_name, "arguments": arguments[tool_name]}])
    with local_model(tool_sequence=sequence) as (url, calls):
        adapter = await adapter_for(monkeypatch, tmp_path, url)
        req = request()
        try:
            result = await adapter.process_message_impl(req, {"query": "Inspect or update the probe file."})
            assert result.ok
            assert len(calls) == len(sequence) + 1
            expected = NORMAL_FILE_TOOLS.copy()
            if not eval_mode:
                expected.add("skill_tool")
            for call in calls:
                names = [tool["function"]["name"] for tool in call["tools"]]
                assert set(names) == expected and len(names) == len(expected)
            results = [m for m in calls[-1]["messages"] if m["role"] == "tool"]
            if tool_name == "edit_file":
                assert target.read_text(encoding="utf-8") == "NEEDLE = 'after'\n"
            elif tool_name == "write_file":
                assert created.read_text(encoding="utf-8") == "CREATED = True\n"
            elif tool_name == "grep":
                assert any("probe.py:1:NEEDLE = 'before'" in str(message["content"]) for message in results)
            else:
                assert "probe.py" in str(results)
            if eval_mode:
                assert not adapter.has_session_runtime(req.session_id)
        finally:
            await adapter.cleanup()


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["edit_file", "write_file"])
@pytest.mark.parametrize("permission_mode", ["manual", "auto"])
async def test_normal_denied_file_tools_preserve_file(sdk, monkeypatch, tmp_path, tool_name, permission_mode):
    monkeypatch.setenv("JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY", "0")
    target = tmp_path / "protected.txt"
    target.write_text("UNCHANGED\n", encoding="utf-8")
    args = {"file_path": str(target), "content": "CHANGED\n"}
    if tool_name == "edit_file":
        args = {"file_path": str(target), "old_string": "UNCHANGED", "new_string": "CHANGED"}
    with local_model(target, tool_name=tool_name, tool_args=args) as (url, calls):
        adapter = await adapter_for(monkeypatch, tmp_path, url, permissions={
            "enabled": True, "mode": permission_mode, "tools": {tool_name: "deny"},
        })
        try:
            await adapter.process_message_impl(request(), {"query": "Change the protected file."})
            assert target.read_text(encoding="utf-8") == "UNCHANGED\n"
            results = [m for m in calls[-1]["messages"] if m["role"] == "tool"]
            assert results
            assert "denied" in str(results).lower() or "permission" in str(results).lower()
        finally:
            await adapter.cleanup()
