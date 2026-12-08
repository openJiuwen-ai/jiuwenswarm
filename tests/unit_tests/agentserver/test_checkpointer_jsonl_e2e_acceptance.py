# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""M4 end-to-end acceptance matrix (T1-T8) for GitCode Issue #6968.

Explicitly excludes E1 (concurrent multi-process write contention stress tests)
and SQLite-vs-JSONL performance benchmarks per M4 PRD scope.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from openjiuwen.core.foundation.llm import AssistantMessage, UserMessage
from openjiuwen.core.foundation.llm.schema.tool_call import ToolCall
from openjiuwen.core.graph.store import GraphState, PendingNode
from openjiuwen.core.session import InteractiveInput
from openjiuwen.core.session.checkpointer import CheckpointerFactory
from openjiuwen.core.session.checkpointer.checkpointer import CheckpointerConfig
from openjiuwen.core.session.checkpointer.jsonl import (
    JsonlCheckpointer,
    SessionLockConflictError,
    decode_line,
)
from openjiuwen.core.session.checkpointer.step_storage import StepResume
from openjiuwen.core.session.config.base import Config
from openjiuwen.core.session.internal.agent import AgentSession
from openjiuwen.core.single_agent import create_agent_session
from openjiuwen.core.single_agent.interrupt.response import InterruptRequest
from openjiuwen.core.single_agent.interrupt.state import (
    INTERRUPTION_KEY,
    ToolInterruptEntry,
    ToolInterruptionState,
)
from openjiuwen.core.single_agent.schema.agent_card import AgentCard
from openjiuwen.harness.rails.interrupt.confirm_rail import ConfirmPayload
from openjiuwen.harness.schema.state import _SESSION_STATE_KEY

from jiuwenswarm.agents.harness.common.rails.stream_event_rail import (
    _EARLY_CHECKPOINT_EXTRA_KEY,
    JiuSwarmStreamEventRail,
)
from jiuwenswarm.agents.harness.common.session_ops_service import (
    copy_session_state,
    fork_session,
    rewind_session_context,
)
from jiuwenswarm.server.runtime.agent_adapter import interface_deep as iface
from jiuwenswarm.server.runtime.agent_adapter.deep import checkpoint_db
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
    JiuWenSwarmDeepAdapter,
)
from jiuwenswarm.server.runtime.session.permission_interrupt_cancel import (
    settle_persisted_cancelled_confirm_interrupt,
)
from jiuwenswarm.server.runtime.skill_turbo.resume_context import (
    ResumeContextManager,
    set_skill_turbo_id,
)


@pytest.fixture(autouse=True)
def _isolate_acceptance_env(monkeypatch: pytest.MonkeyPatch):
    prev_default = CheckpointerFactory._default_checkpointer
    for env_name in (
        "CHECKPOINT_TYPE",
        "CHECKPOINT_DB_TYPE",
        "CHECKPOINT_JSONL_ROOT",
        "CHECKPOINT_JSONL_MAX_SEGMENT_BYTES",
        "CHECKPOINT_JSONL_MAX_SEGMENT_EVENTS",
        "JIUWENSWARM_EDITION",
    ):
        monkeypatch.delenv(env_name, raising=False)
    checkpoint_db.reset_shared_checkpoint_for_tests()
    yield
    checkpoint_db.reset_shared_checkpoint_for_tests()
    CheckpointerFactory.set_default_checkpointer(prev_default)


def _new_agent_session(sid: str, agent_id: str = "main_agent") -> AgentSession:
    cfg = Config()
    cfg.set_agent_config(type("AgentCfg", (), {"id": agent_id})())
    return AgentSession(session_id=sid, config=cfg)


def _set_context_messages(session: AgentSession, texts: list[str]) -> None:
    session.state().update(
        {
            "context": {
                "default_context_id": {
                    "messages": [{"role": "user", "content": t} for t in texts],
                    "offload_messages": {},
                }
            }
        }
    )


def _get_context_texts(session: AgentSession) -> list[str]:
    ctx = session.state().get("context") or {}
    msgs = (ctx.get("default_context_id") or {}).get("messages") or []
    return [m["content"] if isinstance(m, dict) else m.content for m in msgs]


def _decode_jsonl_file(path: Path) -> list:
    frames = []
    with open(path, "rb") as fh:
        for raw in fh:
            env = decode_line(raw)
            assert env is not None
            frames.append(env)
    return frames


# ---------------------------------------------------------------------------
# T1: Single session continuous append & full replay (no duplicate upsert)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_t1_single_session_continuous_append_and_full_replay(tmp_path: Path):
    root = tmp_path / "t1_cp"
    sid = "t1-session"
    cp = await CheckpointerFactory.create(
        CheckpointerConfig(type="jsonl", conf={"root": str(root), "fsync": True})
    )
    try:
        sess = _new_agent_session(sid, "agent-main")
        await cp.pre_agent_execute(sess, None)
        assert cp.begin_agent_steps(sess) is None

        # Multi-turn ReAct steps
        _set_context_messages(sess, ["u1", "step1"])
        sess.state().update({"turn": 1, "progress": "step1"})
        await cp.save_agent_step(sess, 0, query="u1")

        _set_context_messages(sess, ["u1", "step1", "step2"])
        sess.state().update({"turn": 1, "progress": "step2"})
        await cp.save_agent_step(sess, 1, query="u1")

        _set_context_messages(sess, ["u1", "step1", "step2", "final1"])
        sess.state().update({"turn": 1, "progress": "done"})
        await cp.save_agent_step(sess, 2, query="u1", final=True)

        active_file = root / f"{sid}.jsonl"
        frames_after_final = _decode_jsonl_file(active_file)
        assert [f.op for f in frames_after_final] == ["step", "step", "final"]

        # post_agent_execute with no new diff after final=True must NOT append redundant upsert
        await cp.post_agent_execute(sess)
        frames_after_post = _decode_jsonl_file(active_file)
        assert len(frames_after_post) == len(frames_after_final)
        assert [f.op for f in frames_after_post] == ["step", "step", "final"]

        # Turn 2 continues appending without clearing previous step records
        _set_context_messages(sess, ["u1", "step1", "step2", "final1", "u2", "final2"])
        sess.state().update({"turn": 2, "progress": "turn2_done"})
        await cp.save_agent_step(sess, 0, query="u2", final=True)
        await cp.post_agent_execute(sess)

        frames_turn2 = _decode_jsonl_file(active_file)
        assert [f.op for f in frames_turn2] == ["step", "step", "final", "final"]
    finally:
        await cp.close()

    # Restart and verify full replay matches pre-restart state exactly
    cp_restarted = await CheckpointerFactory.create(
        CheckpointerConfig(type="jsonl", conf={"root": str(root), "fsync": True})
    )
    try:
        reader = _new_agent_session(sid, "agent-main")
        await cp_restarted.pre_agent_execute(reader, None)
        assert _get_context_texts(reader) == [
            "u1",
            "step1",
            "step2",
            "final1",
            "u2",
            "final2",
        ]
        assert reader.state().get("turn") == 2
        assert reader.state().get("progress") == "turn2_done"
        assert cp_restarted.peek_agent_step_resume(reader) is None
    finally:
        await cp_restarted.close()


# ---------------------------------------------------------------------------
# T2: Simulated single-process crash recovery (os._exit tail half-line + bad CRC)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_t2_crash_recovery_truncated_tail_via_os_exit_and_corrupt_crc(
    tmp_path: Path,
):
    # T2a: Real child process writes valid frames + half-line tail, then crashes via os._exit(99)
    root_a = tmp_path / "t2a_cp"
    sid_a = "t2-os-exit"
    crash_script = """
import asyncio, os, sys
from pathlib import Path
from openjiuwen.core.session.checkpointer import CheckpointerFactory
from openjiuwen.core.session.checkpointer.checkpointer import CheckpointerConfig
from openjiuwen.core.session.config.base import Config
from openjiuwen.core.session.internal.agent import AgentSession

async def main():
    root = Path(sys.argv[1])
    sid = sys.argv[2]
    cp = await CheckpointerFactory.create(
        CheckpointerConfig(type="jsonl", conf={"root": str(root), "fsync": True})
    )
    cfg = Config()
    cfg.set_agent_config(type("AgentCfg", (), {"id": "agent-crash"})())
    s = AgentSession(session_id=sid, config=cfg)
    await cp.pre_agent_execute(s, None)
    s.state().update({"step": 1, "note": "committed-1"})
    await cp.save_agent_step(s, 0, query="q-crash")
    s.state().update({"step": 2, "note": "committed-2"})
    await cp.save_agent_step(s, 1, query="q-crash")
    # Inject a partial un-terminated tail frame simulating mid-write power loss
    with open(root / f"{sid}.jsonl", "ab") as fh:
        fh.write(b'{"v":1,"seq":3,"ts":1.0,"ns":"agent","entity_id":"agent-crash","op":"step","paylo')
        fh.flush()
    os._exit(99)

asyncio.run(main())
"""
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        crash_script,
        str(root_a),
        sid_a,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    await asyncio.wait_for(proc.communicate(), timeout=30)
    assert proc.returncode == 99

    jsonl_a = root_a / f"{sid_a}.jsonl"
    raw_before = jsonl_a.read_bytes()
    assert not raw_before.endswith(b"\n")

    # Reopen after crash: file is truncated to last valid frame, state restored, writable
    cp_rec = await CheckpointerFactory.create(
        CheckpointerConfig(type="jsonl", conf={"root": str(root_a), "fsync": True})
    )
    try:
        reader = _new_agent_session(sid_a, "agent-crash")
        await cp_rec.pre_agent_execute(reader, None)
        assert reader.state().get("step") == 2
        assert reader.state().get("note") == "committed-2"
        assert cp_rec.peek_agent_step_resume(reader) == StepResume(
            iteration=1, query="q-crash"
        )
        raw_after = jsonl_a.read_bytes()
        assert len(raw_after) < len(raw_before)
        assert raw_after.endswith(b"\n")

        # Continue writing after recovery
        reader.state().update({"step": 3, "note": "resumed-3"})
        await cp_rec.save_agent_step(reader, 2, query="q-crash", final=True)
    finally:
        await cp_rec.close()

    cp_verify = await CheckpointerFactory.create(
        CheckpointerConfig(type="jsonl", conf={"root": str(root_a), "fsync": False})
    )
    try:
        check = _new_agent_session(sid_a, "agent-crash")
        await cp_verify.pre_agent_execute(check, None)
        assert check.state().get("step") == 3
        assert check.state().get("note") == "resumed-3"
    finally:
        await cp_verify.close()

    # T2b: Corrupted CRC in the middle stops replay & truncates before bad frame (never skips)
    root_b = tmp_path / "t2b_cp"
    sid_b = "t2-bad-crc"
    cp_b = await CheckpointerFactory.create(
        CheckpointerConfig(type="jsonl", conf={"root": str(root_b), "fsync": False})
    )
    try:
        s = _new_agent_session(sid_b, "agent-crc")
        await cp_b.pre_agent_execute(s, None)
        for idx in (1, 2, 3):
            s.state().update({"stage": f"ok-{idx}"})
            await cp_b.post_agent_execute(s)
    finally:
        await cp_b.close()

    jsonl_b = root_b / f"{sid_b}.jsonl"
    lines = jsonl_b.read_bytes().splitlines(keepends=True)
    assert len(lines) == 3
    # Tamper line 2 payload without updating CRC, leaving line 3 valid behind it
    corrupted_line2 = lines[1].replace(b"ok-2", b"BAD2")
    assert corrupted_line2 != lines[1]
    jsonl_b.write_bytes(lines[0] + corrupted_line2 + lines[2])

    cp_b2 = await CheckpointerFactory.create(
        CheckpointerConfig(type="jsonl", conf={"root": str(root_b), "fsync": False})
    )
    try:
        reader_b = _new_agent_session(sid_b, "agent-crc")
        await cp_b2.pre_agent_execute(reader_b, None)
        # Must stop at line 1 and truncate line 2 + line 3 (never skip bad frame to ok-3)
        assert reader_b.state().get("stage") == "ok-1"
        assert len(jsonl_b.read_bytes().splitlines()) == 1

        # Writable again after truncation repair
        reader_b.state().update({"stage": "healed-4"})
        await cp_b2.post_agent_execute(reader_b)
        assert len(jsonl_b.read_bytes().splitlines()) == 2
    finally:
        await cp_b2.close()


# ---------------------------------------------------------------------------
# T3 & T7: Single-writer lock rejection (in-process + cross-process) & orphan .lock
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_t3_and_t7_single_writer_lock_conflict_and_exit_unlock(tmp_path: Path):
    root = tmp_path / "t3_t7_cp"
    sid = "t3-locked-session"

    # Part A: In-process duplicate open raises SessionLockConflictError
    cp1 = await CheckpointerFactory.create(
        CheckpointerConfig(type="jsonl", conf={"root": str(root), "fsync": False})
    )
    cp2 = await CheckpointerFactory.create(
        CheckpointerConfig(type="jsonl", conf={"root": str(root), "fsync": False})
    )
    try:
        s1 = _new_agent_session(sid, "a1")
        await cp1.pre_agent_execute(s1, None)
        s1.state().update({"owner": "cp1"})
        await cp1.post_agent_execute(s1)

        s2 = _new_agent_session(sid, "a1")
        with pytest.raises(SessionLockConflictError):
            await cp2.pre_agent_execute(s2, None)
    finally:
        await cp2.close()
        await cp1.close()

    # Part B: Cross-process lock conflict while child holds lock, then auto-unlock on exit
    ready_file = tmp_path / "t3_child_ready.flag"
    stop_file = tmp_path / "t3_child_stop.flag"
    holder_script = """
import asyncio, os, sys, time
from pathlib import Path
from openjiuwen.core.session.checkpointer import CheckpointerFactory
from openjiuwen.core.session.checkpointer.checkpointer import CheckpointerConfig
from openjiuwen.core.session.config.base import Config
from openjiuwen.core.session.internal.agent import AgentSession

async def main():
    root = Path(sys.argv[1])
    sid = sys.argv[2]
    ready_flag = Path(sys.argv[3])
    stop_flag = Path(sys.argv[4])
    cp = await CheckpointerFactory.create(
        CheckpointerConfig(type="jsonl", conf={"root": str(root), "fsync": False})
    )
    cfg = Config()
    cfg.set_agent_config(type("AgentCfg", (), {"id": "a1"})())
    s = AgentSession(session_id=sid, config=cfg)
    await cp.pre_agent_execute(s, None)
    s.state().update({"owner": "child-process"})
    await cp.post_agent_execute(s)
    ready_flag.write_text("LOCKED", encoding="utf-8")
    deadline = time.monotonic() + 20.0
    while not stop_flag.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    # Abruptly terminate leaving orphan .lock file on disk; OS releases lock
    os._exit(0)

asyncio.run(main())
"""
    child = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        holder_script,
        str(root),
        sid,
        str(ready_file),
        str(stop_file),
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + 25.0
        while not ready_file.exists():
            if child.returncode is not None:
                _, err_bytes = await child.communicate()
                raise AssertionError(
                    f"child exited prematurely rc={child.returncode}: {err_bytes.decode(errors='replace')}"
                )
            assert time.monotonic() < deadline, "timed out waiting for child lock"
            await asyncio.sleep(0.05)

        # Parent must be rejected while child holds the cross-process lock
        cp_parent = await CheckpointerFactory.create(
            CheckpointerConfig(type="jsonl", conf={"root": str(root), "fsync": False})
        )
        try:
            probe = _new_agent_session(sid, "a1")
            with pytest.raises(SessionLockConflictError):
                await cp_parent.pre_agent_execute(probe, None)
        finally:
            await cp_parent.close()

        # Release child (exits via os._exit leaving orphan .lock file on disk)
        stop_file.write_text("STOP", encoding="utf-8")
        await asyncio.wait_for(child.wait(), timeout=15)
    finally:
        if child.returncode is None:
            child.kill()
            await child.wait()

    # Orphan .lock file may still exist on disk, yet OS lock is released -> reopen succeeds
    assert (root / f"{sid}.lock").exists()
    cp_after = await CheckpointerFactory.create(
        CheckpointerConfig(type="jsonl", conf={"root": str(root), "fsync": False})
    )
    try:
        reopened = _new_agent_session(sid, "a1")
        await cp_after.pre_agent_execute(reopened, None)
        assert reopened.state().get("owner") == "child-process"
        reopened.state().update({"owner": "parent-after-unlock"})
        await cp_after.post_agent_execute(reopened)
    finally:
        await cp_after.close()


# ---------------------------------------------------------------------------
# T4: Multi-entity isolation in one session (main agent + {card.id}__skill_turbo)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_t4_multi_agent_id_isolation_and_partial_release(tmp_path: Path):
    root = tmp_path / "t4_cp"
    sid = "t4-multi-entity"
    cp = await CheckpointerFactory.create(
        CheckpointerConfig(type="jsonl", conf={"root": str(root), "fsync": False})
    )
    try:
        main_s = _new_agent_session(sid, "card_1")
        turbo_s = _new_agent_session(sid, "card_1__skill_turbo")

        await cp.pre_agent_execute(main_s, None)
        main_s.state().update({"role": "main", "counter": 10})
        await cp.post_agent_execute(main_s)

        await cp.pre_agent_execute(turbo_s, None)
        turbo_s.state().update({"role": "turbo", "resume_step": 3})
        await cp.post_agent_execute(turbo_s)

        # Partial release clears only SkillTurbo entity via op="clear" tombstone
        await cp.release(sid, agent_id="card_1__skill_turbo")

        frames = _decode_jsonl_file(root / f"{sid}.jsonl")
        assert any(
            f.op == "clear" and f.entity_id == "card_1__skill_turbo" for f in frames
        )
    finally:
        await cp.close()

    cp2 = await CheckpointerFactory.create(
        CheckpointerConfig(type="jsonl", conf={"root": str(root), "fsync": False})
    )
    try:
        main_r = _new_agent_session(sid, "card_1")
        await cp2.pre_agent_execute(main_r, None)
        assert main_r.state().get("role") == "main"
        assert main_r.state().get("counter") == 10

        turbo_r = _new_agent_session(sid, "card_1__skill_turbo")
        await cp2.pre_agent_execute(turbo_r, None)
        assert turbo_r.state().get("role") is None
        assert turbo_r.state().get("resume_step") is None
    finally:
        await cp2.close()


# ---------------------------------------------------------------------------
# T5: Non-JSON native objects lossless roundtrip (JSON-first + typed fallback)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_t5_non_json_objects_json_first_and_lossless_roundtrip(tmp_path: Path):
    root = tmp_path / "t5_cp"
    sid = "t5-serde"
    cp = await CheckpointerFactory.create(
        CheckpointerConfig(type="jsonl", conf={"root": str(root), "fsync": False})
    )

    tool_call = ToolCall(id="tc-5", type="function", name="bash", arguments='{"cmd":"pwd"}')
    interrupt_state = ToolInterruptionState(
        ai_message=AssistantMessage(content="running", tool_calls=[tool_call]),
        iteration=2,
        interrupted_tools={
            "tc-5": ToolInterruptEntry(
                tool_call=tool_call,
                interrupt_requests={
                    "tc-5": InterruptRequest(
                        message="approve?",
                        payload_schema=ConfirmPayload.to_schema(),
                    )
                },
            )
        },
    )
    interactive = InteractiveInput(raw_inputs="approved-by-user")
    g_state = GraphState(
        ns="wf-main",
        step=4,
        channel_values={"plain_label": "human-readable-graph-value"},
        pending_buffer=[],
        pending_node={
            "node_a": PendingNode(
                node_name="node_a",
                status="failed",
                exception=[ValueError("graph-boom")],
            )
        },
        node_version={"node_a": 4},
    )

    try:
        sess = _new_agent_session(sid, "agent-serde")
        await cp.pre_agent_execute(sess, None)
        sess.state().update(
            {
                "plain_title": "readable-plain-json",
                INTERRUPTION_KEY: interrupt_state,
                "interactive_obj": interactive,
            }
        )
        await cp.post_agent_execute(sess)
        await cp.graph_store().save(sid, "wf-main", g_state)
    finally:
        await cp.close()

    # Verify JSON-first readability on raw disk text + typed fallback marker for non-JSON leaves
    raw_text = (root / f"{sid}.jsonl").read_text(encoding="utf-8")
    assert "readable-plain-json" in raw_text
    assert "__jws_serde__" in raw_text

    # Reopen and assert lossless reconstruction of all complex objects
    cp2 = await CheckpointerFactory.create(
        CheckpointerConfig(type="jsonl", conf={"root": str(root), "fsync": False})
    )
    try:
        reader = _new_agent_session(sid, "agent-serde")
        await cp2.pre_agent_execute(reader, None)
        assert reader.state().get("plain_title") == "readable-plain-json"

        restored_int = reader.state().get(INTERRUPTION_KEY)
        assert isinstance(restored_int, ToolInterruptionState)
        assert restored_int.iteration == 2
        assert "tc-5" in restored_int.interrupted_tools

        restored_input = reader.state().get("interactive_obj")
        assert isinstance(restored_input, InteractiveInput)
        assert restored_input.raw_inputs == "approved-by-user"

        restored_graph = await cp2.graph_store().get(sid, "wf-main")
        assert isinstance(restored_graph, GraphState)
        assert restored_graph.channel_values == {
            "plain_label": "human-readable-graph-value"
        }
        restored_exc = restored_graph.pending_node["node_a"].exception[0]
        assert isinstance(restored_exc, ValueError)
        assert restored_exc.args == ("graph-boom",)
    finally:
        await cp2.close()


# ---------------------------------------------------------------------------
# T6: Product-level CHECKPOINT_TYPE=jsonl full-chain compatibility
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_t6_product_config_switch_jsonl_full_chain(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    cp_root = tmp_path / "t6_cp"
    sessions_dir = tmp_path / "sessions"
    ws_dir = tmp_path / "workspace"
    sessions_dir.mkdir(parents=True)
    ws_dir.mkdir(parents=True)

    monkeypatch.setenv("CHECKPOINT_TYPE", "jsonl")
    monkeypatch.setattr(checkpoint_db, "get_checkpoint_dir", lambda: cp_root)
    monkeypatch.setattr(checkpoint_db, "get_config", dict)
    monkeypatch.setattr(iface, "get_checkpoint_dir", lambda: cp_root)
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.session_ops_service.get_agent_sessions_dir",
        lambda: sessions_dir,
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.session_ops_service.get_agent_workspace_dir",
        lambda: ws_dir,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_metadata.get_agent_sessions_dir",
        lambda: sessions_dir,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_history.get_agent_sessions_dir",
        lambda: sessions_dir,
    )
    from jiuwenswarm.server.runtime.session.session_metadata import _write_metadata_sync

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_metadata._enqueue_write",
        lambda sid, meta, **_kwargs: _write_metadata_sync(sid, meta),
    )

    shared_cp = await checkpoint_db.ensure_persistent_checkpointer()
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._checkpointer = None
    adapter._checkpoint_init_lock = asyncio.Lock()
    adapter._stream_event_rail = None
    adapter._user_workspace_dir = ws_dir
    adapter._env_service_id = "svc_t6"
    adapter._env_agent_id = "agent_t6"
    adapter._service_id = "svc_t6"
    adapter._agent_id = "agent_t6"
    await adapter.set_checkpoint()

    assert isinstance(shared_cp, JsonlCheckpointer)
    assert isinstance(adapter._checkpointer, JsonlCheckpointer)

    card = AgentCard(id="t6_agent", name="t6_agent")
    try:
        # 1. Early checkpoint
        rail = JiuSwarmStreamEventRail()
        rail.set_checkpointer(shared_cp)
        early_sess = create_agent_session(session_id="t6-early", card=card)

        async def _save_ctx(actual_session):
            actual_session.update_state({"early": "ok"})

        ctx = SimpleNamespace(
            session=early_sess,
            agent=SimpleNamespace(
                context_engine=SimpleNamespace(save_contexts=AsyncMock(side_effect=_save_ctx))
            ),
            extra={},
            inputs=SimpleNamespace(conversation_id="conv-t6"),
        )
        await rail._maybe_early_checkpoint(ctx)
        assert ctx.extra[_EARLY_CHECKPOINT_EXTRA_KEY] is True
        assert (cp_root / "t6-early.jsonl").is_file()

        # 2. session_ops fork + copy_session_state + rewind_session_context
        src_sid, dst_sid = "t6-src", "t6-dst"
        s_src = create_agent_session(session_id=src_sid, card=card)
        await s_src.pre_run(inputs=None)
        s_src.update_state(
            {
                _SESSION_STATE_KEY: {
                    "iteration": 4,
                    "task_plan": {"goal": "T6", "tasks": [], "current_task_id": None},
                    "stop_condition_state": {"should_continue": True},
                    "pending_follow_ups": ["p1"],
                    "plan_mode": {"mode": "normal", "pre_plan_mode": "normal", "plan_slug": None},
                }
            }
        )
        await s_src.post_run()

        (sessions_dir / src_sid).mkdir(parents=True, exist_ok=True)
        (sessions_dir / src_sid / "metadata.json").write_text(
            json.dumps({"session_id": src_sid, "channel_id": "web", "title": "T6"}),
            encoding="utf-8",
        )
        (sessions_dir / src_sid / "history.jsonl").write_text(
            json.dumps({"role": "user", "content": "hello"}) + "\n"
            + json.dumps({"role": "assistant", "event_type": "chat.final", "content": "hi"}) + "\n",
            encoding="utf-8",
        )
        with patch(
            "jiuwenswarm.server.runtime.session.session_metadata.get_all_sessions_metadata",
            return_value=[],
        ):
            fork_session(
                source_session_id=src_sid,
                target_session_id=dst_sid,
                title="t6-fork",
                channel_id="web",
            )
        assert await copy_session_state(src_sid, dst_sid, card=card) is True

        class _Ctx:
            def __init__(self) -> None:
                self.msgs: list = []

            def get_messages(self):
                return list(self.msgs)

        class _Engine:
            def __init__(self) -> None:
                self.ctx = _Ctx()

            def get_context(self, session_id: str):
                return self.ctx

            async def clear_context(self, session_id: str):
                self.ctx.msgs.clear()

            async def create_context(self, session=None, history_messages=None, **_kwargs):
                self.ctx.msgs = list(history_messages or [])
                return self.ctx

            async def save_contexts(self, session):
                session.update_state({"rewound": [m.content for m in self.ctx.msgs]})

        live = create_agent_session(session_id=dst_sid, card=card)
        await live.pre_run(inputs=None)
        fake_da = SimpleNamespace(
            card=card,
            _interaction_session=live,
            react_agent=SimpleNamespace(
                context_engine=_Engine(),
                _config=SimpleNamespace(context_processors=[]),
            ),
        )
        assert await rewind_session_context(deep_agent=fake_da, session_id=dst_sid, turn_index=1) is True

        # 3. SkillTurbo HITL dual agent_id coexist & clear
        turbo_sess = create_agent_session(session_id="t6-early", card=card)
        set_skill_turbo_id(turbo_sess, card)
        await ResumeContextManager(turbo_sess, card=card).save(
            plan_code="a()", inputs={"k": 1}, pending_tool_call_id="tc-t6"
        )
        loaded_hitl = await ResumeContextManager(turbo_sess, card=card).load()
        assert loaded_hitl is not None and loaded_hitl["pending_tool_call_id"] == "tc-t6"
        await ResumeContextManager.for_isolated_clear("t6-early", card).clear()
        turbo_after = create_agent_session(session_id="t6-early", card=card)
        set_skill_turbo_id(turbo_after, card)
        assert await ResumeContextManager(turbo_after, card=card).load() is None

        # 4. Offline permission cancel settlement
        tc = ToolCall(id="tc-cancel-t6", type="function", name="bash", arguments="{}")
        ai_m = AssistantMessage(content="", tool_calls=[tc])
        perm_sess = create_agent_session(session_id="t6-perm", card=card)
        await perm_sess.pre_run(inputs=None)
        perm_sess.update_state(
            {
                INTERRUPTION_KEY: ToolInterruptionState(
                    ai_message=ai_m,
                    iteration=1,
                    interrupted_tools={
                        "tc-cancel-t6": ToolInterruptEntry(
                            tool_call=tc,
                            interrupt_requests={
                                "tc-cancel-t6": InterruptRequest(
                                    message="approve?",
                                    payload_schema=ConfirmPayload.to_schema(),
                                )
                            },
                        )
                    },
                ),
                "context": {
                    "default_context_id": {
                        "messages": [UserMessage(content="run"), ai_m],
                        "offload_messages": {},
                    }
                },
            }
        )
        await perm_sess.post_run()
        assert await settle_persisted_cancelled_confirm_interrupt("t6-perm", card=card, language="en") is True
    finally:
        await shared_cp.close()
        await adapter._checkpointer.close()


# ---------------------------------------------------------------------------
# T8: Dual-threshold rollover, same-second archive suffix, snapshot equivalence
#     & crash/interrupted-rollover fallback recovery
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_t8_dual_threshold_rollover_equivalence_and_interrupted_recovery(
    tmp_path: Path,
):
    # T8a: Event-count threshold rollover (same-second archive suffix _1) + large snapshot anti-storm
    root_ev = tmp_path / "t8_events"
    sid_ev = "t8-ev"
    cp_ev = await CheckpointerFactory.create(
        CheckpointerConfig(
            type="jsonl",
            conf={
                "root": str(root_ev),
                "max_segment_bytes": 1024 * 1024,
                "max_segment_events": 3,
                "fsync": False,
            },
        )
    )
    try:
        s_main = _new_agent_session(sid_ev, "main")
        s_turbo = _new_agent_session(sid_ev, "main__skill_turbo")
        await cp_ev.pre_agent_execute(s_main, None)
        await cp_ev.pre_agent_execute(s_turbo, None)

        for idx in range(1, 9):
            s_main.state().update({"seq_val": idx, "history_tag": f"m-{idx}"})
            await cp_ev.post_agent_execute(s_main)
            if idx in (2, 5):
                s_turbo.state().update({"turbo_val": f"t-{idx}"})
                await cp_ev.post_agent_execute(s_turbo)

        archives = sorted(root_ev.glob(f"{sid_ev}.*.jsonl"))
        assert len(archives) >= 2
        # Active segment begins with op="snapshot"
        active_frames = _decode_jsonl_file(root_ev / f"{sid_ev}.jsonl")
        assert active_frames[0].op == "snapshot"

        # Inject tail corruption on the active segment and verify recovery uses only active segment
        active_ev_path = root_ev / f"{sid_ev}.jsonl"
        active_ev_path.write_bytes(
            active_ev_path.read_bytes() + b'{"v":1,"broken_half_line'
        )
    finally:
        await cp_ev.close()

    cp_ev_rec = await CheckpointerFactory.create(
        CheckpointerConfig(type="jsonl", conf={"root": str(root_ev), "fsync": False})
    )
    try:
        m_rec = _new_agent_session(sid_ev, "main")
        t_rec = _new_agent_session(sid_ev, "main__skill_turbo")
        await cp_ev_rec.pre_agent_execute(m_rec, None)
        await cp_ev_rec.pre_agent_execute(t_rec, None)
        assert m_rec.state().get("seq_val") == 8
        assert m_rec.state().get("history_tag") == "m-8"
        assert t_rec.state().get("turbo_val") == "t-5"
    finally:
        await cp_ev_rec.close()

    # T8b: Byte threshold rollover + large snapshot > max_segment_bytes does NOT trigger infinite loop
    root_bytes = tmp_path / "t8_bytes"
    sid_bytes = "t8-bytes"
    cp_bytes = await CheckpointerFactory.create(
        CheckpointerConfig(
            type="jsonl",
            conf={
                "root": str(root_bytes),
                "max_segment_bytes": 512,
                "max_segment_events": 1000,
                "fsync": False,
            },
        )
    )
    try:
        s_big = _new_agent_session(sid_bytes, "big")
        await cp_bytes.pre_agent_execute(s_big, None)
        # Write payload larger than max_segment_bytes (512B); next write rolls over with snapshot > 512B
        s_big.state().update({"blob": "X" * 900, "rev": 1})
        await cp_bytes.post_agent_execute(s_big)
        s_big.state().update({"rev": 2})
        await cp_bytes.post_agent_execute(s_big)
        archives_1 = list(root_bytes.glob(f"{sid_bytes}.*.jsonl"))
        assert len(archives_1) == 1

        # Subsequent tiny delta (well under 512B net bytes after large snapshot) must NOT roll over again
        s_big.state().update({"rev": 3})
        await cp_bytes.post_agent_execute(s_big)
        archives_2 = list(root_bytes.glob(f"{sid_bytes}.*.jsonl"))
        assert len(archives_2) == 1
    finally:
        await cp_bytes.close()

    # T8c: Interrupted rollover (.snapshot.tmp leftover + empty active file) falls back to latest archive
    active_bytes_file = root_bytes / f"{sid_bytes}.jsonl"
    latest_archive = max(root_bytes.glob(f"{sid_bytes}.*.jsonl"))
    assert latest_archive.is_file()
    # Replace active segment with empty file and leave a stray .snapshot.tmp simulating crash mid-rollover
    active_bytes_file.write_bytes(b"")
    (root_bytes / f"{sid_bytes}.snapshot.tmp").write_bytes(b'{"partial":"snapshot"}')

    cp_bytes_rec = await CheckpointerFactory.create(
        CheckpointerConfig(type="jsonl", conf={"root": str(root_bytes), "fsync": False})
    )
    try:
        s_rec = _new_agent_session(sid_bytes, "big")
        await cp_bytes_rec.pre_agent_execute(s_rec, None)
        assert s_rec.state().get("blob") == "X" * 900
        assert s_rec.state().get("rev") == 1
    finally:
        await cp_bytes_rec.close()
