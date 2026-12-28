# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""The designer group's shared member tools (``tools/node_tools.py``)."""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

import jiuwenswarm
from jiuwenswarm.server.runtime.design.context import get_design_context_registry
from jiuwenswarm.server.runtime.design.event_bridge import DesignEventBridge

_GROUP = (
    Path(jiuwenswarm.__file__).parent
    / "resources"
    / "agent"
    / "workspace"
    / "plugins"
    / "agent_groups"
    / "designer"
)
_NODE_TOOLS = _GROUP / "tools" / "node_tools.py"
_BRIEF_TOOLS = _GROUP / "agents" / "brief" / "tools"
_SESSION = "session_node_tools_test"
_GRAPH_ID = "graph_node_tools_test"
_RUN_ID = "run_node_tools_test"


def _ticket(node_id: str) -> str:
    return f"design:{_GRAPH_ID}:{_RUN_ID}:{node_id}"


def _generated() -> SimpleNamespace:
    ref = {"kind": "text", "uri": "file:///C:/tmp/brief.md"}
    return SimpleNamespace(output_ref=ref, output_refs=[ref], message="brief written")


@pytest.fixture(scope="module")
def node_tools() -> ModuleType:
    spec = importlib.util.spec_from_file_location("designer_node_tools_under_test", _NODE_TOOLS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def run_env() -> Any:
    graph = {
        "graph_id": _GRAPH_ID,
        "nodes": [
            {"id": "n_brief", "type": "text", "config": {"pipeline": "brief"}},
            {"id": "n_character", "type": "image", "config": {"pipeline": "character"}},
            {"id": "n_clip", "type": "video", "config": {"pipeline": "clip"}},
            {"id": "n_clip_2", "type": "video", "config": {"pipeline": "clip", "duration_sec": 3}},
        ],
    }
    run: dict[str, Any] = {"run_id": _RUN_ID, "graph_id": _GRAPH_ID, "node_states": {}}
    env = {
        "graph": graph,
        "run": run,
        "bridge": DesignEventBridge(run, None, graph=graph),
        "media_root": None,
        "generations": {},
    }
    registry = get_design_context_registry()
    registry.bind(_SESSION, _GRAPH_ID).node_run_env = env
    yield env
    registry.drop(_SESSION)


@pytest.mark.parametrize("prompt", ["阿岚回头。", "身穿围裙的阿岚站在咖啡馆吧台左侧，侧身看向窗外。"])
async def test_clip_tool_sends_its_argument_over_the_saved_draft(
    node_tools, run_env, monkeypatch, tmp_path, prompt,
):
    node = next(n for n in run_env["graph"]["nodes"] if n["id"] == "n_clip")
    node["config"].update({
        "prompt": "Old task prompt",
        "clip_action": "A different storyboard action",
        "costume_lock": "white shirt and brown apron",
        "generate": {"prompt": "An old generated draft"},
    })
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"mp4" * 200)
    sent = []

    async def generate(prompt, **kwargs):
        sent.append(prompt)
        return {"video_path": str(video)}

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.designer.handlers.clip.generate_clip_video", generate,
    )
    result = await node_tools.generate_node_output(_ticket("n_clip"), member="clip", prompt=prompt)
    assert result["success"] is True
    assert len(sent) == 1 and sent[0].startswith(prompt)
    assert result["sent_prompt"] == sent[0]
    assert node["config"]["prompt"] == "Old task prompt"


async def test_worker_losing_balance_after_generation_keeps_the_original_take(node_tools, run_env, monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime.design.media_guarantee import MediaGuaranteeBackend

    calls = []
    video = tmp_path / "take.mp4"
    video.write_bytes(b"mp4" * 500)

    async def generate(prompt, **kwargs):
        calls.append(prompt)
        return {"video_path": str(video)}

    class Worker:
        async def run(self, *args, **kwargs):
            reply = await node_tools.generate_node_output(_ticket("n_clip"), member="clip", prompt="slow orbit")
            assert reply["success"]
            raise RuntimeError("402 after generation")

    monkeypatch.setattr("jiuwenswarm.server.runtime.designer.handlers.clip.generate_clip_video", generate)
    backend = MediaGuaranteeBackend(Worker(), graph=run_env["graph"], run=run_env["run"], bridge=run_env["bridge"])
    run_env["generations"] = backend.generations
    result = await backend.run("start", {"label": "n_clip"}, {"type": "object"})
    assert result.structured["output_ref"]["uri"] == video.as_uri()
    assert run_env["run"]["node_states"]["n_clip"]["status"] == "completed"
    assert len(calls) == 1


async def test_clip_context_hides_session_bgm_lock(node_tools, run_env):
    meta = {"bgm_lock": {"mood": "warm", "instruments": "piano"}, "style_lock": {"look": "watercolor"}}
    run_env["graph"]["metadata"] = meta
    next(n for n in run_env["graph"]["nodes"] if n["id"] == "n_clip")["config"]["bgm_lock"] = meta["bgm_lock"]

    packet = await node_tools.read_node_context(_ticket("n_clip"))
    assert "bgm_lock" not in packet["locks"] and packet["locks"]["style_lock"] == meta["style_lock"]
    assert node_tools._locks({}, meta, pipeline="music")["bgm_lock"] == meta["bgm_lock"]


async def test_text_generation_retries_once_after_a_failure(node_tools, run_env, monkeypatch):
    calls: list[str] = []

    async def flaky(env, node, injected, kind):
        calls.append(kind)
        if len(calls) == 1:
            raise RuntimeError("Chat model did not return a usable brief.")
        return _generated(), injected["prompt"]

    monkeypatch.setattr(node_tools, "_run_handler", flaky)

    result = await node_tools.generate_node_output(_ticket("n_brief"), member="brief", prompt="写大纲")

    assert result["success"] is True
    assert calls == ["text", "text"]
    assert run_env["bridge"].member_error_for("n_brief") is None


async def test_text_generation_records_the_error_after_the_retry_fails(
    node_tools, run_env, monkeypatch
):
    async def broken(env, node, injected, kind):
        raise RuntimeError("model timeout")

    monkeypatch.setattr(node_tools, "_run_handler", broken)

    result = await node_tools.generate_node_output(_ticket("n_brief"), member="brief", prompt="写大纲")

    assert result["success"] is False
    assert result["error"] == "generation_failed: model timeout"
    assert run_env["bridge"].member_error_for("n_brief") == "brief generation failed: model timeout"


async def test_media_generation_is_not_retried(node_tools, run_env, monkeypatch):
    calls: list[str] = []

    async def broken(env, node, injected, kind):
        calls.append(kind)
        raise RuntimeError("image backend unavailable")

    monkeypatch.setattr(node_tools, "_run_handler", broken)

    result = await node_tools.generate_node_output(
        _ticket("n_character"), member="character", prompt="角色设定"
    )

    assert result["success"] is False
    assert calls == ["image"]


async def test_video_generation_cancelled_records_a_specific_error(
    node_tools, run_env, monkeypatch
):
    """Any CancelledError path must note a real cause, not the receipt mask."""

    async def cancelled(env, node, injected, kind):
        raise asyncio.CancelledError()

    monkeypatch.setattr(node_tools, "_run_handler", cancelled)

    with pytest.raises(asyncio.CancelledError):
        await node_tools.generate_node_output(
            _ticket("n_clip"), member="clip", prompt="镜头视频"
        )

    error = run_env["bridge"].member_error_for("n_clip")
    assert error
    assert "structured_output" not in error


@pytest.mark.parametrize(("node_id", "expected"), [("n_clip", {"duration_sec": 5}), ("n_clip_2", {})])
async def test_member_duration_does_not_override_the_nodes_own(
    node_tools, run_env, monkeypatch, node_id, expected
):
    injected_by_call: list[dict[str, Any]] = []

    async def capture(env, node, injected, kind):
        injected_by_call.append(injected)
        return _generated(), injected["prompt"]

    monkeypatch.setattr(node_tools, "_run_handler", capture)

    await node_tools.generate_node_output(
        _ticket(node_id), member="clip", prompt="咖啡豆特写", duration_seconds=5
    )

    assert {k: v for k, v in injected_by_call[0].items() if k != "prompt"} == expected


async def test_leaf_cannot_replace_authored_five_second_timeline_with_four(node_tools, run_env, monkeypatch):
    async def capture(env, node, injected, kind):
        assert "duration_sec" not in injected
        return _generated(), injected["prompt"]

    next(n for n in run_env["graph"]["nodes"] if n["id"] == "n_clip")["config"]["timeline"] = "0-5s"
    monkeypatch.setattr(node_tools, "_run_handler", capture)
    result = await node_tools.generate_node_output(_ticket("n_clip"), member="clip", prompt="Raise the disk.",
                                                   duration_seconds=4)
    assert result["success"]


async def test_rejected_submit_keeps_the_generation_error(node_tools, run_env, monkeypatch):
    async def broken(env, node, injected, kind):
        raise RuntimeError("model timeout")

    monkeypatch.setattr(node_tools, "_run_handler", broken)
    await node_tools.generate_node_output(_ticket("n_brief"), member="brief", prompt="写大纲")

    result = await node_tools.submit_node_output(_ticket("n_brief"))

    assert result["error"] == "not_generated"
    assert run_env["bridge"].member_error_for("n_brief") == "brief generation failed: model timeout"


async def test_rejected_submit_is_recorded_when_nothing_failed_before(node_tools, run_env):
    result = await node_tools.submit_node_output(_ticket("n_brief"))

    assert result["error"] == "not_generated"
    assert (
        run_env["bridge"].member_error_for("n_brief")
        == "submit_node_output rejected: not_generated"
    )


def test_rejected_generate_call_is_recorded_on_its_node(node_tools, run_env):
    node_tools.note_rejection(_ticket("n_brief"), "brief", "generate_brief", "missing_prompt")

    assert (
        run_env["bridge"].member_error_for("n_brief")
        == "generate_brief rejected: missing_prompt"
    )


async def test_rejection_keeps_the_generation_error(node_tools, run_env, monkeypatch):
    async def broken(env, node, injected, kind):
        raise RuntimeError("model timeout")

    monkeypatch.setattr(node_tools, "_run_handler", broken)
    await node_tools.generate_node_output(_ticket("n_brief"), member="brief", prompt="写大纲")

    node_tools.note_rejection(
        _ticket("n_brief"), "brief", "generate_brief", "generate_already_called"
    )

    assert run_env["bridge"].member_error_for("n_brief") == "brief generation failed: model timeout"


async def test_rejection_after_a_successful_generation_is_not_recorded(
    node_tools, run_env, monkeypatch
):
    async def working(env, node, injected, kind):
        return _generated(), injected["prompt"]

    monkeypatch.setattr(node_tools, "_run_handler", working)
    await node_tools.generate_node_output(_ticket("n_brief"), member="brief", prompt="写大纲")

    node_tools.note_rejection(
        _ticket("n_brief"), "brief", "generate_brief", "generate_already_called"
    )

    assert run_env["bridge"].member_error_for("n_brief") is None


def test_rejection_on_another_members_node_is_only_logged(node_tools, run_env, caplog):
    with caplog.at_level(logging.WARNING):
        node_tools.note_rejection(_ticket("n_character"), "brief", "generate_brief", "missing_prompt")

    assert run_env["bridge"].member_error_for("n_character") is None
    assert "generate_brief rejected: error=missing_prompt (ticket_member_mismatch)" in caplog.text


async def test_unresolvable_generate_ticket_is_logged(node_tools, run_env, caplog):
    stale = f"design:{_GRAPH_ID}:run_stale:n_brief"

    with caplog.at_level(logging.WARNING):
        result = await node_tools.generate_node_output(stale, member="brief", prompt="写大纲")

    assert result["error"] == "ticket_run_mismatch"
    assert "brief generate rejected: error=ticket_run_mismatch" in caplog.text


@pytest.fixture
def generate_brief(monkeypatch) -> Any:
    monkeypatch.syspath_prepend(str(_BRIEF_TOOLS))
    for name in ("support", "designer_node_tools"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    spec = importlib.util.spec_from_file_location(
        "generate_brief_under_test", _BRIEF_TOOLS / "generate_brief.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    yield module.GenerateBrief()
    for name in ("support", "designer_node_tools"):
        sys.modules.pop(name, None)


async def test_generate_tool_records_a_missing_prompt(generate_brief, run_env):
    result = await generate_brief.invoke({"shot_ticket": _ticket("n_brief"), "prompt": " "})

    assert result["error"] == "missing_prompt"
    assert (
        run_env["bridge"].member_error_for("n_brief")
        == "generate_brief rejected: missing_prompt"
    )


async def test_generate_tool_records_a_guarded_second_call(generate_brief, run_env):
    result = await generate_brief.invoke(
        {
            "shot_ticket": _ticket("n_brief"),
            "prompt": "写大纲",
            "__node_guard_reject__": "generate_already_called",
        }
    )

    assert result["error"] == "generate_already_called"
    assert (
        run_env["bridge"].member_error_for("n_brief")
        == "generate_brief rejected: generate_already_called"
    )


def _drawn_sheet(tmp_path: Path, name: str) -> dict[str, str]:
    path = tmp_path / name
    path.write_bytes(b"img")
    return {"kind": "image", "uri": path.resolve().as_uri(), "mime_type": "image/png"}


def _wire_sheets(run_env: Any, tmp_path: Path, *, character: bool = True, scene: bool = True) -> None:
    """Wire drawn sheets into the clip the way a Director-built graph does."""
    graph = run_env["graph"]
    edges = graph.setdefault("edges", [])
    states = run_env["run"]["node_states"]
    if character:
        ref = _drawn_sheet(tmp_path, "grandma.png")
        states["n_character"] = {"status": "completed", "output_ref": ref}
        graph["nodes"][1]["config"]["character_name"] = "Grandma"
        edges.append({"id": "e_char", "source": "n_character", "target": "n_clip", "kind": "data"})
    if scene:
        ref = _drawn_sheet(tmp_path, "window.png")
        graph["nodes"].append(
            {
                "id": "n_scene",
                "type": "image",
                "label": "Scene 1",
                "config": {"pipeline": "scene", "setting_id": "set_1"},
            }
        )
        states["n_scene"] = {"status": "completed", "output_ref": ref}
        edges.append({"id": "e_scene", "source": "n_scene", "target": "n_clip", "kind": "data"})
    clip = next(n for n in graph["nodes"] if n["id"] == "n_clip")
    clip["config"].update({"clip_index": 1, "setting_id": "set_1", "on_screen": ["char_1"]})


async def test_a_clip_with_a_scene_sheet_stops_restating_the_room(node_tools, run_env, tmp_path):
    run_env["graph"]["metadata"] = {
        "production_specs": "FILM BIBLE: Grandma wears a cream wool sweater in every shot.",
        "style_lock": {"look": "photoreal"},
        "costume_lock": "Grandma: cream wool sweater; Maya: goose-yellow knit dress",
        "spatial_lock": {"layout": "a table under a window"},
    }
    _wire_sheets(run_env, tmp_path)
    clip = next(n for n in run_env["graph"]["nodes"] if n["id"] == "n_clip")
    clip["config"].update(
        {
            "positioning_lock": "Grandma stays by the window",
            "speech_line": "char_1: hello there",
        }
    )

    packet = await node_tools.read_node_context(_ticket("n_clip"))

    assert [(b["order"]) for b in packet["reference_bindings"]] == [1, 2]
    locks = packet["locks"]
    assert "spatial_lock" not in locks
    assert "production_specs" not in locks
    # Grandma's own sheet is attached, so her look is drawn; Maya has no sheet in
    # this call and keeps the words that are her only authority.
    assert "cream wool sweater" not in str(locks.get("costume_lock") or "")
    assert "goose-yellow knit dress" in str(locks.get("costume_lock") or "")
    assert locks["style_lock"] == {"look": "photoreal"}
    # Story locks still reach the shot.
    assert locks["positioning_lock"] == "Grandma stays by the window"
    assert packet["appearance_binding"]["covers"]


async def test_a_clip_whose_scene_has_no_plate_keeps_its_context(node_tools, run_env, tmp_path):
    run_env["graph"]["metadata"] = {
        "costume_lock": "Grandma: cream wool sweater",
        "spatial_lock": {"layout": "a table under a window"},
    }
    _wire_sheets(run_env, tmp_path, scene=False, character=False)
    # The scene is wired, but it has not drawn its plate yet.
    graph = run_env["graph"]
    graph["nodes"].append(
        {
            "id": "n_scene",
            "type": "image",
            "label": "Scene 1",
            "config": {"pipeline": "scene", "setting_id": "set_1"},
        }
    )
    graph.setdefault("edges", []).append(
        {"id": "e_scene", "source": "n_scene", "target": "n_clip", "kind": "data"}
    )

    packet = await node_tools.read_node_context(_ticket("n_clip"))

    # One undrawn plate must not cost the clip its locks, its cast or its lines.
    assert "error" not in packet
    assert packet["reference_bindings"] == []
    assert packet["locks"]["costume_lock"] == "Grandma: cream wool sweater"
    assert packet["locks"]["spatial_lock"] == {"layout": "a table under a window"}


async def test_a_clip_with_a_character_sheet_but_no_scene_sheet_keeps_the_room(
    node_tools, run_env, tmp_path
):
    run_env["graph"]["metadata"] = {
        "spatial_lock": {"layout": "a table under a window"},
        "costume_lock": "Grandma: cream wool sweater",
    }
    _wire_sheets(run_env, tmp_path, scene=False)

    packet = await node_tools.read_node_context(_ticket("n_clip"))

    locks = packet["locks"]
    # No scene sheet is attached, so the room has to be described in words.
    assert locks["spatial_lock"] == {"layout": "a table under a window"}
    # Grandma's sheet is attached, so her look is drawn rather than repeated.
    assert "costume_lock" not in locks


async def test_a_clip_with_a_scene_sheet_but_no_character_sheet_keeps_the_wardrobe(
    node_tools, run_env, tmp_path
):
    run_env["graph"]["metadata"] = {
        "spatial_lock": {"layout": "a table under a window"},
        "costume_lock": "Grandma: cream wool sweater",
    }
    _wire_sheets(run_env, tmp_path, character=False)

    packet = await node_tools.read_node_context(_ticket("n_clip"))

    locks = packet["locks"]
    assert "spatial_lock" not in locks
    # Nobody's sheet shows the wardrobe, so the words have to carry it.
    assert locks["costume_lock"] == "Grandma: cream wool sweater"


async def test_a_clip_without_sheets_keeps_its_locks(node_tools, run_env):
    run_env["graph"]["metadata"] = {"costume_lock": "Grandma: cream wool sweater"}
    clip = next(n for n in run_env["graph"]["nodes"] if n["id"] == "n_clip")
    clip["config"].update({"on_screen": ["char_1"]})

    packet = await node_tools.read_node_context(_ticket("n_clip"))

    assert packet["locks"]["costume_lock"] == "Grandma: cream wool sweater"
    # Nothing is attached, so there is nothing to bind and nothing to withhold.
    assert packet["appearance_binding"] is None


async def test_a_character_member_keeps_its_locks(node_tools, run_env):
    graph = run_env["graph"]
    graph["metadata"] = {
        "production_specs": "FILM BIBLE: the room has one window.",
        "costume_lock": "Grandma: cream wool sweater",
    }
    character = next(n for n in graph["nodes"] if n["id"] == "n_character")
    character["config"].update({"character_node_ids": ["char_1"]})

    packet = await node_tools.read_node_context(_ticket("n_character"))

    locks = packet["locks"]
    assert locks["costume_lock"] == "Grandma: cream wool sweater"
    assert "FILM BIBLE" in locks["production_specs"]
