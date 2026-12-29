"""Tool revert in swarm: which rounds record, when a session lets go of its directory, and a Core without Revert."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.runtime import tool_revert_runtime as runtime
from jiuwenswarm.server.runtime.agent_adapter.interface_code import JiuwenSwarmCodeAdapter
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter
from jiuwenswarm.server.runtime.gateway_adapter.tool_revert_adapter import ToolRevertAdapter


class _Abilities:
    def __init__(self):
        self.cards: dict = {}

    def add_ability(self, card, tool):
        self.cards[card.name] = card

    def get(self, name):
        return self.cards.get(name)

    def remove_ability(self, name):
        self.cards.pop(name, None)


class _Agent:
    """Stands in for the session's DeepAgent: it initializes the rails it takes, as DeepAgent does."""

    loop_session = None
    deep_config = None
    react_agent = None

    def __init__(self):
        self.rails: list = []
        self.ability_manager = _Abilities()

    async def register_rail(self, rail):
        rail.init(self)
        self.rails.append(rail)
        return self

    async def unregister_rail(self, rail):
        self.rails.remove(rail)
        rail.uninit(self)
        return self

    def configured_rails(self):
        return list(self.rails)


class _Session:
    def __init__(self, session_id: str):
        self.session_id = session_id

    def get_session_id(self) -> str:
        return self.session_id


@pytest.fixture
async def revert_on(tmp_path, monkeypatch):
    monkeypatch.setenv(runtime.ENV_FLAG, "1")
    monkeypatch.setattr(runtime, "storage_dir", lambda: tmp_path / "data" / "tool-revert")
    monkeypatch.setattr(runtime, "_SESSIONS", {})
    monkeypatch.setattr(runtime, "_KV_STORE", None)
    yield tmp_path
    store = runtime._KV_STORE
    if store is not None:
        await store.engine.dispose()


def _rounds(session_id: str) -> AgentRequest:
    return AgentRequest(request_id="r1", channel_id="web", session_id=session_id,
                        req_method=ReqMethod.REVERT_ROUNDS, params={"session_id": session_id})


@pytest.mark.asyncio
async def test_a_chat_records_in_a_directory_another_chat_worked_in_before(revert_on):
    work = revert_on / "work"
    work.mkdir()
    for sid in ("first", "second"):
        agent = _Agent()
        await runtime.attach(agent, sid, work)
        manager = runtime.get_session(sid).manager
        manager.bind_workspace(work, sandboxed=False)  # As DeepAgent does when it takes the rails.
        await manager.begin_round(_Session(sid), agent)
        await manager.end_round(_Session(sid))

    for sid in ("first", "second"):
        listed = await ToolRevertAdapter().handle(_rounds(sid))
        assert listed.payload["available"] is True, listed.payload
        assert [view["round"] for view in listed.payload["rounds"]] == [1]


def _adapter(adapter_cls, tmp_path: Path, monkeypatch):
    """A session's adapter with the round setup it does not need here stubbed out."""
    adapter = adapter_cls()
    adapter._is_session_scoped_adapter = True
    adapter._instance = SimpleNamespace(
        ability_manager=SimpleNamespace(add=lambda *_args, **_kwargs: None),
        deep_config=SimpleNamespace(cwd=None, project_root=None),
    )
    internal = tmp_path / "internal"
    internal.mkdir(exist_ok=True)
    adapter._agent_workspace_dir = adapter._workspace_dir = str(internal)
    adapter._project_dir = None
    for name in ("_runtime_prompt_rail", "_subagent_rail", "_project_memory_rail", "_code_agent_rail",
                 "_permission_rail", "_eternal_conversation_rail"):
        setattr(adapter, name, None)
    adapter._force_english_runtime_prompt = False
    for name in ("_resolve_runtime_language", "_resolve_output_language", "_resolve_model_name"):
        monkeypatch.setattr(adapter, name, lambda: "en", raising=False)  # Code mode alone has the second.
    monkeypatch.setattr(adapter, "_resolve_prompt_channel", lambda _sid: "web")
    monkeypatch.setattr(adapter, "_write_runtime_state", lambda **_kwargs: None)
    for name in ("_update_rails_for_mode", "_set_user_interaction_enabled", "_update_tools_for_mode",
                 "_update_session_tools", "_sync_code_graph"):
        monkeypatch.setattr(adapter, name, AsyncMock(), raising=False)
    monkeypatch.setattr(adapter, "_refresh_acp_runtime_tools", lambda *_args: None)
    monkeypatch.setattr(adapter, "_update_prompt_for_mode", lambda *_args: None)
    monkeypatch.setattr(adapter, "_register_shared_tool", lambda *_args: None)
    return adapter


@pytest.mark.asyncio
@pytest.mark.parametrize(("adapter_cls", "mode"), [(JiuWenSwarmDeepAdapter, "agent"), (JiuwenSwarmCodeAdapter, "code")])
async def test_chat_rounds_record_in_both_modes_and_cron_runs_do_not(revert_on, monkeypatch, adapter_cls, mode):
    from jiuwenswarm.server.runtime.session import session_metadata

    monkeypatch.setenv("JIUWENSWARM_TASKS_DIR", str(revert_on / "Documents"))
    monkeypatch.setenv("JIUWENSWARM_TASK_REGISTRY_DIR", str(revert_on / "registry"))
    monkeypatch.setattr(session_metadata, "get_session_metadata",
                        lambda sid, **_kwargs: {"cron_id": "job-1"} if sid == "scheduled-run" else {})
    attach = AsyncMock()
    monkeypatch.setattr(runtime, "attach", attach)
    adapter = _adapter(adapter_cls, revert_on, monkeypatch)
    project = revert_on / "project"
    project.mkdir()

    async def round_in(session_id: str) -> None:
        await adapter._update_runtime_config(adapter._RuntimeConfig(
            session_id=session_id, mode=mode, request_id="r1", channel_id="web", project_dir=str(project),
        ))

    # A chat, a cron run told by its id, and one told by the session's metadata.
    for sid in ("chat", "__cron___1700000000_ab12", "scheduled-run"):
        await round_in(sid)
    assert [call.args[1:] for call in attach.await_args_list] == [("chat", str(project))]
    assert attach.await_args.args[0] is adapter._instance

    monkeypatch.delenv(runtime.ENV_FLAG)
    await round_in("chat")
    assert attach.await_count == 1, "off: nothing to attach"


@pytest.mark.asyncio
async def test_deleting_a_chat_goes_on_when_the_core_has_no_revert(revert_on, monkeypatch):
    storage = runtime.storage_dir()
    storage.mkdir(parents=True)
    (storage / "revert.db").write_bytes(b"")  # Records from when the Core had Revert.
    monkeypatch.setitem(sys.modules, "openjiuwen.harness.revert", None)  # Its import fails, as without the module.

    assert await runtime.has_stored_session("s1") is False
    await runtime.delete_session("s1")
    assert runtime.get_session("s1") is None
