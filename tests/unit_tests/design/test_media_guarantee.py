# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""MediaGuaranteeBackend failure messages for member nodes."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from openjiuwen.agent_teams.workflow.engine.backends.base import AgentResult
from openjiuwen.agent_teams.workflow.engine.errors import BackendError

from jiuwenswarm.server.runtime.design.event_bridge import DesignEventBridge
from jiuwenswarm.server.runtime.design.media_guarantee import MediaGuaranteeBackend
from jiuwenswarm.server.runtime.designer.handlers.types import NodeResult

_NO_RECEIPT = "worker 'run-1-n-brief' did not submit a structured result via structured_output"
_SCHEMA = {"type": "object"}


class _RaisingInner:
    async def run(self, prompt, opts, schema_json, *, call_key=None) -> AgentResult:
        raise BackendError(_NO_RECEIPT)


class _ReturningInner:
    async def run(self, prompt, opts, schema_json, *, call_key=None) -> AgentResult:
        return AgentResult(text="done")


def _backend(inner: Any) -> tuple[MediaGuaranteeBackend, DesignEventBridge, dict[str, Any]]:
    graph = {
        "graph_id": "graph_1",
        "nodes": [{"id": "n_brief", "type": "text", "config": {"pipeline": "brief"}}],
    }
    run: dict[str, Any] = {"run_id": "run_1", "graph_id": "graph_1", "node_states": {}}
    bridge = DesignEventBridge(run, None, graph=graph)
    return MediaGuaranteeBackend(inner, graph=graph, run=run, bridge=bridge), bridge, run


async def test_member_failure_reports_the_recorded_generation_error():
    backend, bridge, run = _backend(_RaisingInner())
    bridge.note_member_error("n_brief", "brief generation failed: model timeout")

    result = await backend.run("prompt", {"label": "n_brief"}, _SCHEMA)

    assert result.skipped is True
    state = run["node_states"]["n_brief"]
    assert state["status"] == "failed"
    assert state["error"]
    assert "structured_output" not in state["error"]


async def test_member_failure_without_a_recorded_error_keeps_the_worker_error():
    backend, _bridge, run = _backend(_RaisingInner())

    await backend.run("prompt", {"label": "n_brief"}, _SCHEMA)

    assert run["node_states"]["n_brief"]["error"] == _NO_RECEIPT


async def test_member_turn_without_submit_reports_the_recorded_error():
    backend, bridge, run = _backend(_ReturningInner())
    bridge.note_member_error("n_brief", "submit_node_output rejected: not_generated")

    result = await backend.run("prompt", {"label": "n_brief"}, _SCHEMA)

    assert result.skipped is True
    assert run["node_states"]["n_brief"]["error"] == "submit_node_output rejected: not_generated"


async def test_member_turn_without_submit_falls_back_to_the_generic_error():
    backend, _bridge, run = _backend(_ReturningInner())

    await backend.run("prompt", {"label": "n_brief"}, _SCHEMA)

    assert run["node_states"]["n_brief"]["error"] == "node n_brief finished without submit_node_output"


def test_clearing_a_member_error_forgets_it():
    _, bridge, _run = _backend(_RaisingInner())
    bridge.note_member_error("n_brief", "brief generation failed: model timeout")

    bridge.note_member_error("n_brief", None)

    assert bridge.member_error_for("n_brief") is None


async def test_member_warning_reaches_the_guarantee(monkeypatch):
    graph = {
        "graph_id": "graph_1",
        "nodes": [{"id": "n_music", "type": "audio", "config": {}}],
    }
    run: dict[str, Any] = {"run_id": "run_1", "graph_id": "graph_1", "node_states": {}}
    bridge = DesignEventBridge(run, None, graph=graph)
    backend = MediaGuaranteeBackend(_ReturningInner(), graph=graph, run=run, bridge=bridge)
    warning = "BGM generation failed: HTTP 429 - using a silent track"
    bridge.on_node_result("n_music", {"text": "music placeholder silent 8s", "warning": warning})
    seen: dict[str, Any] = {}

    async def fake_materialize(_self, node, agent_result, ctx):
        seen["warning"] = agent_result.warning

    monkeypatch.setattr(MediaGuaranteeBackend, "_materialize_media", fake_materialize)

    await backend._enforce({"label": "n_music"}, AgentResult(text=""), member_call=True)

    assert seen["warning"] == warning


@pytest.mark.parametrize("role,kind,suffix", [
    ("clip", "video", ".mp4"), ("compose", "video", ".mp4"), ("scene", "image", ".png"),
    ("character", "image", ".png"), ("speech", "audio", ".mp3"),
])
@pytest.mark.parametrize("raises", [True, False])
async def test_generated_media_survives_missing_worker_receipt(tmp_path: Path, role, kind, suffix, raises):
    path = tmp_path / ("fresh" + suffix)
    path.write_bytes(b"m" * 900)
    output = {"uri": path.as_uri(), "kind": kind}
    node_id = "n_" + role

    class Worker:
        async def run(self, *args, **kwargs):
            backend.generations[node_id] = NodeResult(output_ref=output, message="done", warning="quality")
            if raises:
                raise BackendError("balance exhausted after generation")
            return AgentResult(text="untrusted receipt")

    backend, bridge, run = _backend(Worker())
    backend._graph["nodes"] = [{"id": node_id, "type": kind, "config": {"pipeline": role}}]
    result = await backend.run("go", {"label": node_id}, _SCHEMA)
    assert result.structured["output_ref"] == output
    assert bridge.produced_for(node_id)["warning"] == "quality"
    assert run["node_states"][node_id]["status"] == "completed"


@pytest.mark.parametrize("defect", ["old", "missing", "empty", "wrong", "rejected", "other"])
async def test_failed_worker_cannot_claim_unusable_or_unrelated_media(tmp_path: Path, defect):
    path = tmp_path / ("take.txt" if defect == "wrong" else "take.png")
    if defect != "missing":
        path.write_bytes(b"" if defect == "empty" else b"x" * 800)
    output = NodeResult(output_ref={"uri": path.as_uri(), "kind": "image"})

    class Worker:
        async def run(self, *args, **kwargs):
            if defect != "old":
                backend.generations["n_other" if defect == "other" else "n_scene"] = output
            if defect == "rejected":
                bridge.note_member_error("n_scene", "invalid result")
            raise BackendError("worker interrupted")

    backend, bridge, run = _backend(Worker())
    backend._graph["nodes"] = [{"id": "n_scene", "type": "image", "config": {"pipeline": "scene"}}]
    backend.generations["n_scene"] = output
    result = await backend.run("go", {"label": "n_scene"}, _SCHEMA)
    assert result.skipped
    assert bridge.produced_for("n_scene") is None
    assert run["node_states"]["n_scene"]["status"] == "failed"


async def test_reported_failure_does_not_run_paid_handler_again(monkeypatch):
    backend, bridge, _ = _backend(_ReturningInner())
    backend._graph["nodes"] = [{"id": "n_clip", "type": "video", "config": {"pipeline": "clip"}}]
    bridge.note_member_error("n_clip", "submission lost")

    async def forbidden(*args):
        pytest.fail("Second generation attempt after worker failure")

    monkeypatch.setattr(backend, "_materialize_media", forbidden)
    assert (await backend.run("go", {"label": "n_clip"}, _SCHEMA)).skipped
