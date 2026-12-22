from __future__ import annotations

from copy import deepcopy
from typing import Any
from unittest.mock import AsyncMock

import pytest

from openjiuwen.agent_teams.workflow.engine.progress import ProgressKind, WorkflowProgressEvent

from jiuwenswarm.server.runtime.design.event_bridge import DesignEventBridge


class _RecordingStore:
    def __init__(self) -> None:
        self.saved: list[dict[str, Any]] = []

    def save_run(self, run: dict[str, Any]) -> dict[str, Any]:
        self.saved.append(deepcopy(run))
        return run


def _bridge() -> tuple[DesignEventBridge, _RecordingStore, list[str | None]]:
    store = _RecordingStore()
    pushed: list[str | None] = []
    run = {"run_id": "run_1", "graph_id": "graph_1", "status": "running", "node_states": {}}
    bridge = DesignEventBridge(
        run,
        lambda _run, node_id=None: pushed.append(node_id),
        store=store,
        graph={"nodes": [{"id": "n_brief", "label": "Brief", "config": {"pipeline": "brief"}}]},
    )
    return bridge, store, pushed


def test_node_status_changes_are_persisted_for_run_polling():
    bridge, store, pushed = _bridge()

    bridge.emit(WorkflowProgressEvent(kind=ProgressKind.AGENT_STARTED, label="n_brief"))
    assert store.saved[-1]["node_states"]["n_brief"]["status"] == "running"
    assert "n_brief" in pushed

    bridge.emit(WorkflowProgressEvent(kind=ProgressKind.AGENT_COMPLETED, label="n_brief"))
    assert store.saved[-1]["node_states"]["n_brief"]["status"] == "completed"


def test_node_failure_is_persisted_with_its_error():
    bridge, store, _pushed = _bridge()

    bridge.emit(WorkflowProgressEvent(kind=ProgressKind.AGENT_STARTED, label="n_brief"))
    bridge.emit(
        WorkflowProgressEvent(kind=ProgressKind.AGENT_FAILED, label="n_brief", message="model timeout")
    )

    state = store.saved[-1]["node_states"]["n_brief"]
    assert state["status"] == "failed"
    assert state["error"] == "model timeout"



@pytest.mark.asyncio
@pytest.mark.parametrize("event", ["designer.graph.updated", "designer.run.updated", "designer.node.updated", "designer.leader.activity"])
@pytest.mark.parametrize("channel", ["video_tool", "web"])
async def test_voice_design_canvas_events_reach_web_session(event, channel):
    from jiuwenswarm.runtime.host_services import install_runtime_push_handler, restore_runtime_push_handler
    from jiuwenswarm.server.runtime.design.team_bridge import _push_team_event

    send_push = AsyncMock(return_value=True)
    payload = {"event_type": event, "session_id": "design-chat", "graph": {"graph_id": "g"}}
    previous = install_runtime_push_handler(send_push)
    try:
        await _push_team_event(channel, "design-chat", payload, "original-turn")
    finally:
        restore_runtime_push_handler(send_push, previous)
    send_push.assert_awaited_once()
    frame = send_push.await_args.args[0]
    assert frame["channel_id"] == "web"
    assert frame["session_id"] == "design-chat"
    assert frame["request_id"] == "original-turn"
    assert frame["payload"] is payload


def test_success_clears_stale_error():
    bridge, store, _pushed = _bridge()

    bridge.emit(WorkflowProgressEvent(kind=ProgressKind.AGENT_STARTED, label="n_brief"))
    bridge.emit(
        WorkflowProgressEvent(kind=ProgressKind.AGENT_FAILED, label="n_brief", message="model timeout")
    )
    bridge.on_node_result("n_brief", {"text": "v2"})

    state = store.saved[-1]["node_states"]["n_brief"]
    assert state["status"] == "completed"
    assert "error" not in state


def test_node_warning_is_lifted_to_the_run_record():
    bridge, store, _pushed = _bridge()
    warning = "BGM generation failed: HTTP 429 - using a silent track"

    bridge.on_node_result("n_music", {"text": "silent", "warning": warning})

    saved = store.saved[-1]
    assert saved["warning"] == warning
    assert saved["warnings"] == [warning]
    assert saved["node_states"]["n_music"]["status"] == "completed"

    # A plain successful result must not erase the recorded fallback.
    bridge.on_node_result("n_compose", {"text": "composed"})
    saved = store.saved[-1]
    assert saved["warning"] == warning


def test_node_result_without_warning_leaves_no_run_warning():
    bridge, store, _pushed = _bridge()

    bridge.on_node_result("n_brief", {"text": "v2"})

    saved = store.saved[-1]
    assert "warning" not in saved
    assert "warnings" not in saved


def test_warnings_are_deduped_after_truncation():
    bridge, store, _pushed = _bridge()
    head = "BGM generation failed: " + "x" * 480

    bridge.on_node_result("n_music", {"text": "silent", "warning": head + " one"})
    bridge.on_node_result("n_music", {"text": "silent", "warning": head + " two"})

    saved = store.saved[-1]
    assert len(saved["warnings"]) == 1
    assert len(saved["warnings"][0]) == 500


def test_restart_clears_stale_error():
    bridge, store, _pushed = _bridge()

    bridge.emit(WorkflowProgressEvent(kind=ProgressKind.AGENT_STARTED, label="n_brief"))
    bridge.emit(
        WorkflowProgressEvent(kind=ProgressKind.AGENT_FAILED, label="n_brief", message="model timeout")
    )
    bridge.emit(WorkflowProgressEvent(kind=ProgressKind.AGENT_STARTED, label="n_brief"))

    state = store.saved[-1]["node_states"]["n_brief"]
    assert state["status"] == "running"
    assert "error" not in state


def test_first_result_writes_current_slots_and_double_writes_refs():
    bridge, store, _pushed = _bridge()
    ref_a = {"uri": "file:///a.png"}

    bridge.on_node_result("n_brief", {"text": "v1", "output_ref": dict(ref_a)})

    state = store.saved[-1]["node_states"]["n_brief"]
    assert state["text"] == "v1"
    assert state["output_ref"] == ref_a
    # A single-artifact submit also lands in output_refs: list-first
    # downstream readers must never see a stale set from an earlier version.
    assert state["output_refs"] == [ref_a]
    # First version: nothing to archive yet.
    assert state.get("history", []) == []


def test_rerun_archives_previous_version_and_replaces_refs():
    bridge, store, _pushed = _bridge()
    ref_a = {"uri": "file:///a.png"}
    ref_a2 = {"uri": "file:///a2.png"}
    ref_b = {"uri": "file:///b.png"}

    bridge.on_node_result(
        "n_brief",
        {"text": "v1", "output_ref": dict(ref_a), "output_refs": [dict(ref_a), dict(ref_a2)]},
    )
    bridge.on_node_result("n_brief", {"text": "v2", "output_ref": dict(ref_b)})

    state = store.saved[-1]["node_states"]["n_brief"]
    assert state["text"] == "v2"
    assert state["output_ref"] == ref_b
    # Full replacement: the v2 single artifact must be the only ref — the
    # stale a2 from v1 is exactly the old scarf-video bug.
    assert state["output_refs"] == [ref_b]
    # Old-version log: history[-1] is the TRUE previous version.
    assert len(state["history"]) == 1
    assert state["history"][-1]["text"] == "v1"
    assert state["history"][-1]["output_ref"] == ref_a


def test_text_only_rerun_over_media_node_archives_old_ref():
    bridge, store, _pushed = _bridge()
    ref_a = {"uri": "file:///a.png"}

    bridge.on_node_result("n_brief", {"text": "v1", "output_ref": dict(ref_a)})
    bridge.on_node_result("n_brief", {"text": "v2"})

    state = store.saved[-1]["node_states"]["n_brief"]
    assert state["text"] == "v2"
    # Per-field write: no new ref in the product, the current ref is kept.
    assert state["output_ref"] == ref_a
    assert state["history"][-1]["text"] == "v1"
    assert state["history"][-1]["output_ref"] == ref_a


def test_worker_fallback_preserves_warning_and_accepts_plain_text():
    bridge, store, _ = _bridge()
    bridge.on_workflow_output("n_music", {"text": "silent", "warning": "worker warning"})
    assert store.saved[-1]["warnings"] == ["worker warning"]
    bridge.on_workflow_output("n_music", "final text")
    assert bridge.produced_for("n_music") == {"text": "final text", "warning": "worker warning"}
    assert store.saved[-1]["warnings"] == ["worker warning"]
    bridge.on_workflow_output("n_brief", "ordinary text")
    assert bridge.produced_for("n_brief") == {"text": "ordinary text"}
    bridge.on_workflow_output("n_brief", {"text": "", "warning": "ignored"})
    assert store.saved[-1]["warnings"] == ["worker warning"]


@pytest.mark.parametrize("warning", [{"code": 429}, "   ", None])
def test_invalid_worker_warning_keeps_same_trigger_warning(warning):
    bridge, store, _ = _bridge()
    bridge.on_node_result("n_music", {"warning": "fallback"})
    bridge.on_workflow_output("n_music", {"text": "done", "warning": warning})
    assert bridge.produced_for("n_music") == {"text": "done", "warning": "fallback"}
    assert store.saved[-1]["warnings"] == ["fallback"]
    bridge.on_workflow_output("n_music", {"text": "done", "warning": "new"})
    assert bridge.produced_for("n_music")["warning"] == "new"


@pytest.mark.parametrize("output", [{}, {"text": "  "}, {"text": 123}, {"warning": "no audio"}])
def test_empty_worker_result_requires_a_submitted_product(output):
    bridge, _, _ = _bridge()
    assert bridge.workflow_output_failed("n_music", output)
    assert bridge.workflow_output_failed("n_music", None)
    assert not bridge.workflow_output_failed("n_music", {"text": "ready"})
    assert not bridge.workflow_output_failed("n_music", "ready")
    bridge.on_node_result("n_music", {"output_ref": {"uri": "music.wav"}})
    assert not bridge.workflow_output_failed("n_music", output)
