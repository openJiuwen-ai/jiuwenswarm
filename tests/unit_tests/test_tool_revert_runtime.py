"""Tool revert in swarm: rails attach once per session agent; the adapter routes revert.* to the session's manager."""
from __future__ import annotations

import asyncio
import sys

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.runtime import tool_revert_runtime as runtime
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

    def __init__(self, *rails):
        self.rails: list = list(rails)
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


def _request(method: ReqMethod | str, **params) -> AgentRequest:
    return AgentRequest(request_id="r1", channel_id="web", session_id="s1", req_method=method, params=params)


@pytest.mark.asyncio
async def test_rails_attach_once_and_again_after_a_reload_drops_them(revert_on):
    agent = _Agent()
    work = revert_on / "work"
    await runtime.attach(agent, "s1", work)
    entry = runtime.get_session("s1")
    rails = entry.manager.rails()
    assert agent.rails == rails, "recording rail and the confirm rail for the model's revert"
    assert entry.root == work.resolve() and not entry.unavailable

    await runtime.attach(agent, "s1", work)
    assert agent.rails == rails, "a later round does not register them twice"

    agent.rails.clear()
    await runtime.attach(agent, "s1", work)
    assert agent.rails == rails


@pytest.mark.asyncio
async def test_a_models_revert_is_confirmed_in_the_language_the_page_is_set_to(revert_on, monkeypatch):
    from jiuwenswarm.enterprise.config import preferred_language

    page = {"language": "zh"}
    monkeypatch.setattr(preferred_language, "resolve_preferred_language", lambda: page["language"])
    await runtime.attach(_Agent(), "s1", revert_on / "work")
    manager = runtime.get_session("s1").manager
    assert manager.display_language() == "cn"
    page["language"] = "en"
    assert manager.display_language() == "en", "a switch on the page applies to the next confirmation"


@pytest.mark.asyncio
async def test_a_rebuilt_agent_takes_the_sessions_rails(revert_on):
    old, new = _Agent(), _Agent()
    await runtime.attach(old, "s1", revert_on / "work")
    manager = runtime.get_session("s1").manager

    await runtime.attach(new, "s1", revert_on / "work")
    assert runtime.get_session("s1").manager is manager, "one manager per session: its records continue"
    assert old.rails == [] and new.rails == manager.rails()


class _Session:
    def __init__(self, session_id: str):
        self.session_id = session_id

    def get_session_id(self) -> str:
        return self.session_id


@pytest.mark.asyncio
@pytest.mark.parametrize("resumed_id", ["s2", "rebuilt-s2"])
async def test_a_second_session_on_the_directory_says_why_it_records_nothing(revert_on, resumed_id):
    work = revert_on / "work"
    work.mkdir()
    agents, managers = {}, {}
    for sid in ("s1", "s2"):
        agent = agents[sid] = _Agent()
        await runtime.attach(agent, sid, work)
        managers[sid] = runtime.get_session(sid).manager
        managers[sid].bind_workspace(work, sandboxed=False)  # As DeepAgent does when it takes the rails.
    await managers["s1"].begin_round(_Session("s1"), agents["s1"])  # s2's round runs while s1's does.
    await managers["s2"].begin_round(_Session("s2"), agent)
    await managers["s2"].end_round(_Session("s2"))
    assert not runtime.get_session("s1").unavailable
    assert runtime.get_session("s2").unavailable == "session s1 already has revert on in this workspace"
    adapter = ToolRevertAdapter()
    request = _request(ReqMethod.REVERT_ROUNDS, session_id="s2")
    listed = await adapter.handle(request)
    assert listed.payload["available"] is False and listed.payload["rounds"] == []
    assert listed.payload["reason_code"] == "WORKSPACE_ALREADY_RECORDING"
    await managers["s1"].end_round(_Session("s1"))
    assert not managers["s1"].release_session("s1"), "the end of its round let go of the directory"
    entry = runtime.get_session("s2")
    await entry.manager.begin_round(_Session(resumed_id), agent)
    await entry.manager.end_round(_Session(resumed_id))
    assert not entry.unavailable and entry.records_id() == resumed_id
    listed = await adapter.handle(request)
    assert listed.payload["available"] is True and "reason_code" not in listed.payload
    assert not entry.manager.release_session(resumed_id)


@pytest.mark.asyncio
async def test_another_process_holding_the_workspace_has_the_same_reason_code(revert_on):
    pytest.importorskip("fcntl")
    work = revert_on / "work"
    work.mkdir()
    agent = _Agent()
    await runtime.attach(agent, "s2", work)
    manager = runtime.get_session("s2").manager
    manager.bind_workspace(work, sandboxed=False)
    lock_path = manager._workspace_lock.path
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    child = await asyncio.create_subprocess_exec(
        sys.executable, "-c",
        "import fcntl, sys\nwith open(sys.argv[1], 'a') as f:\n"
        "    fcntl.flock(f, fcntl.LOCK_EX)\n    print('ready', flush=True)\n    sys.stdin.read()",
        str(lock_path), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
    )
    try:
        assert (await asyncio.wait_for(child.stdout.readline(), 5)).strip() == b"ready"
        await manager.begin_round(_Session("s2"), agent)
        await manager.end_round(_Session("s2"))
        listed = await ToolRevertAdapter().handle(_request(ReqMethod.REVERT_ROUNDS, session_id="s2"))
        assert listed.payload["available"] is False and listed.payload["rounds"] == []
        assert listed.payload["reason_code"] == "WORKSPACE_ALREADY_RECORDING"
    finally:
        child.stdin.close()
        await asyncio.wait_for(child.wait(), 5)


@pytest.mark.asyncio
async def test_temporary_rail_attach_failure_clears_after_a_success(revert_on, monkeypatch):
    agent = _Agent()
    work = revert_on / "work"
    register = agent.register_rail

    async def unavailable(_rail):
        raise RuntimeError("temporarily busy")

    monkeypatch.setattr(agent, "register_rail", unavailable)
    await runtime.attach(agent, "s1", work)
    entry = runtime.get_session("s1")
    assert "temporarily busy" in entry.unavailable
    monkeypatch.setattr(agent, "register_rail", register)
    await runtime.attach(agent, "s1", work)
    assert not entry.unavailable and agent.rails == entry.manager.rails()


@pytest.mark.asyncio
async def test_no_revert_after_the_directory_changes(revert_on):
    await runtime.attach(_Agent(), "s1", revert_on / "work")
    await runtime.attach(_Agent(), "s1", revert_on / "elsewhere")
    assert "working directory changed" in runtime.get_session("s1").unavailable
    listed = await ToolRevertAdapter().handle(_request(ReqMethod.REVERT_ROUNDS, session_id="s1"))
    assert listed.payload["available"] is False and "reason_code" not in listed.payload


@pytest.mark.asyncio
async def test_a_revert_command_meets_the_deny_rules_auto_permission_mode_wraps(revert_on):
    from openjiuwen.harness.rails.security.tool_security_rail import PermissionInterruptRail

    from jiuwenswarm.agents.harness.common.rails.permissions.auto_permission_rail import (
        AutoPermissionInterruptRail,
    )

    rules = {"enabled": True, "defaults": {"*": "allow"}, "tools": {},
             "rules": [{"id": "no_rm", "tools": ["bash"], "pattern": "rm -r *", "action": "deny"}]}
    auto = AutoPermissionInterruptRail(base_rail=PermissionInterruptRail(config=rules),
                                       permission_config={"mode": "auto"}, workspace_root=revert_on)
    await runtime.attach(_Agent(auto), "s1", revert_on / "work")
    manager = runtime.get_session("s1").manager
    # The check a revert's reverse command passes before it runs unattended.
    assert await manager._blocked_command("rm -r cache") == (
        "the command is denied by the permission policy (tiered_policy:rules:deny:rules[no_rm])")
    assert await manager._blocked_command("ls cache") is None


@pytest.mark.parametrize("auto_mode", [False, True], ids=["manual", "auto"])
@pytest.mark.asyncio
async def test_chat_and_revert_use_the_same_session_deny_rule(revert_on, monkeypatch, auto_mode):
    from openjiuwen.core.foundation.llm import ToolCall
    from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, ToolCallInputs

    from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import build_permission_rail

    monkeypatch.setenv("JIUWENSWARM_HOME", str(revert_on / "profile"))
    command = "echo preview"
    sid = "shared-policy"
    policy = {"enabled": True, "mode": "auto" if auto_mode else "manual", "defaults": {"*": "allow"},
              "rules": [{"id": "deny_preview", "tools": ["bash"], "pattern": command, "action": "deny"}]}
    rail = build_permission_rail({"permissions": policy}, session_id=sid, channel_id="web",
                                 workspace_root=revert_on, enable_auto_permission=auto_mode)
    assert rail is not None
    agent = _Agent(rail)
    rail.init(agent)
    try:
        await runtime.attach(agent, sid, revert_on / "work")
        manager = runtime.get_session(sid).manager
        base = rail.base_rail if auto_mode else rail
        call = ToolCall(type="function", id="ordinary-check", name="bash", arguments='{"command":"echo preview"}')
        context = AgentCallbackContext(agent=agent, session=_Session(sid),
                                       inputs=ToolCallInputs(tool_call=call, tool_name="bash"))
        normal, _ = await base.execute_tool_check(context)
        assert normal.permission.value == "deny"
        assert "deny_preview" in normal.matched_rule
        assert "deny_preview" in (await manager._blocked_command(command) or "")
        assert await manager._blocked_command("echo other") is None
    finally:
        rail.uninit(agent)


@pytest.mark.asyncio
@pytest.mark.parametrize("wrapped", [False, True])
async def test_revert_checks_the_original_shells_deny_rules(revert_on, wrapped):
    from openjiuwen.harness.rails.security.tool_security_rail import PermissionInterruptRail
    from jiuwenswarm.agents.harness.common.rails.permissions.auto_permission_rail import (
        AutoPermissionInterruptRail,
    )

    rules = {"enabled": True, "defaults": {"*": "allow"}, "tools": {},
             "rules": [{"id": "powershell_only", "tools": ["powershell"],
                        "pattern": "echo inventory", "action": "deny"}]}
    rail = PermissionInterruptRail(config=rules)
    if wrapped:
        rail = AutoPermissionInterruptRail(base_rail=rail, permission_config={"mode": "auto"},
                                           workspace_root=revert_on)
    await runtime.attach(_Agent(rail), "s1", revert_on / "work")
    manager = runtime.get_session("s1").manager
    assert "powershell_only" in (await manager._blocked_command("echo inventory", "powershell") or "")
    assert await manager._blocked_command("echo inventory", "bash") is None


@pytest.mark.asyncio
async def test_storage_inside_the_directory_turns_revert_off(revert_on):
    agent = _Agent()
    await runtime.attach(agent, "s1", revert_on)
    assert agent.rails == []
    assert "inside the workspace" in runtime.get_session("s1").unavailable


@pytest.mark.asyncio
async def test_nothing_happens_with_the_flag_off(revert_on, monkeypatch):
    monkeypatch.delenv(runtime.ENV_FLAG)
    agent = _Agent()
    await runtime.attach(agent, "s1", revert_on / "work")
    assert agent.rails == [] and runtime.get_session("s1") is None
    response = await ToolRevertAdapter().handle(_request(ReqMethod.REVERT_ROUNDS, session_id="s1"))
    assert response.ok and response.payload == {"enabled": False}


@pytest.mark.asyncio
async def test_a_session_that_never_recorded_is_deleted_with_the_flag_off(monkeypatch):
    """Session deletion asks for revert records whatever the flag says; finding none must not fail it."""
    from jiuwenswarm.common.paths import get_user_workspace_dir

    monkeypatch.delenv(runtime.ENV_FLAG, raising=False)
    monkeypatch.setattr(runtime, "_SESSIONS", {})
    assert runtime.storage_dir() == get_user_workspace_dir() / "tool-revert"
    assert await runtime.has_stored_session("never-recorded") is False
    await runtime.delete_session("never-recorded")


@pytest.mark.asyncio
async def test_the_list_before_any_round_explains_why_it_is_empty(revert_on):
    response = await ToolRevertAdapter().handle(_request(ReqMethod.REVERT_ROUNDS, session_id="s1"))
    assert response.ok
    assert response.payload["enabled"] is True and response.payload["available"] is False
    assert "send a message first" in response.payload["reason"]

    refused = await ToolRevertAdapter().handle(_request(ReqMethod.REVERT_PLAN, session_id="s1", op_ids=[1]))
    assert not refused.ok and refused.payload["code"] == "REVERT_UNAVAILABLE"


class _Manager:
    """Records what the adapter asks; the real manager is covered in agent-core."""

    def __init__(self):
        self.calls: list = []

    async def list_rounds(self, session_id):
        self.calls.append(("list", session_id))
        return []

    async def plan_revert(self, session_id, op_ids):
        from openjiuwen.core.common.exception.codes import StatusCode
        from openjiuwen.core.common.exception.errors import build_error

        self.calls.append(("plan", session_id, op_ids))
        raise build_error(StatusCode.DEEPAGENT_INPUT_PARAM_ERROR, error_msg="operation 9 is not in this session")

    async def apply_revert(self, approval):
        self.calls.append(("apply", approval.plan_id, approval.cancelled_actions, approval.verified_actions))
        from openjiuwen.harness.revert.models import RevertResult, RevertStatus

        return RevertResult(plan_id=approval.plan_id, session_id="agent-s1", status=RevertStatus.COMPLETED, note="done")

    def release_session(self, session_id):
        self.calls.append(("release", session_id))
        return True


@pytest.mark.asyncio
async def test_requests_reach_the_manager_under_the_recorded_session_id(revert_on):
    manager = _Manager()
    entry = runtime.SessionRevert("s1", revert_on / "work", manager=manager, record_session_id="agent-s1")
    runtime._SESSIONS["s1"] = entry
    adapter = ToolRevertAdapter()

    listed = await adapter.handle(_request("revert.rounds", session_id="s1"))
    assert listed.ok and listed.payload["available"] is True and listed.payload["rounds"] == []

    refused = await adapter.handle(_request(ReqMethod.REVERT_PLAN, session_id="s1", op_ids=[9, "x"]))
    assert not refused.ok and refused.payload["code"] == "REVERT_REFUSED"
    assert "operation 9" in refused.payload["error"]

    applied = await adapter.handle(_request(
        ReqMethod.REVERT_APPLY, session_id="s1", plan_id="p1", cancelled_actions=["3:0"], verified_actions=["4:1"],
    ))
    assert applied.ok and applied.payload["result"]["note"] == "done"
    assert manager.calls == [("list", "agent-s1"), ("plan", "agent-s1", [9]), ("apply", "p1", ["3:0"], ["4:1"]),
                             ("release", "agent-s1")], "a person's revert lets go of the directory when it ends"
    invalid = await adapter.handle(_request(ReqMethod.REVERT_APPLY, session_id="s1", plan_id="p1",
                                            cancelled_actions="3:0"))
    assert not invalid.ok and invalid.payload["code"] == "BAD_REQUEST"
    for key in ("cancelled_action", "include_changed"):
        invalid = await adapter.handle(_request(ReqMethod.REVERT_APPLY, plan_id="p1", **{key: ["3:0"]}))
        assert not invalid.ok and key in invalid.payload["error"]
    assert sum(call[0] == "apply" for call in manager.calls) == 1


def test_the_list_shows_what_the_person_typed_not_the_envelope():
    from jiuwenswarm.server.runtime.gateway_adapter.tool_revert_adapter import _shown_query

    wrapped = '你收到一条消息：\n{"source": "web", "timestamp": "t", "content": "把 \\"a\\" 改成 b", "type": "user input"}'
    assert _shown_query(wrapped) == '把 "a" 改成 b'
    assert _shown_query('{"source": "web", "content": "cut by the length lim') == "cut by the length lim"
    assert _shown_query("plain text") == "plain text"


@pytest.mark.asyncio
async def test_missing_upstream_core_is_explained_on_the_revert_panel(revert_on, monkeypatch):
    monkeypatch.setitem(sys.modules, "openjiuwen.harness.revert", None)  # Its import fails, as without the module.
    await runtime.attach(_Agent(), "s1", revert_on / "work")
    response = await ToolRevertAdapter().handle(_request(ReqMethod.REVERT_ROUNDS))
    assert response.ok and response.payload["enabled"] and not response.payload["available"]
    assert "Core" in response.payload["reason"] and "Revert" in response.payload["reason"]
