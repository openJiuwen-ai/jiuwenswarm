# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Node Agent host, template loading, and agent-owned graph scheduler."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from jiuwenswarm.common.schema.designer_graph import (
    NODE_ROLE_BRIEF,
    NODE_TYPE_TEXT,
    ROLE_DEFAULT_TEMPLATES,
    node_agent_template,
    node_delegate,
    normalize_node,
)
from jiuwenswarm.server.runtime.designer.graph_store import DesignerGraphStore
from jiuwenswarm.server.runtime.designer.handlers.types import NodeResult
from jiuwenswarm.server.runtime.designer.node_agent import (
    DesignerGraphToolkit,
    parse_agent_template_ref,
)


@pytest.fixture()
def designer_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stub_director_llm: None
) -> DesignerGraphStore:
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.designer.graph_store.get_agent_root_dir",
        lambda: tmp_path,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.designer.handlers.common.get_agent_workspace_dir",
        lambda: tmp_path,
    )

    async def fake_image(prompt: str, **kwargs) -> dict[str, str]:
        path = tmp_path / "agent_stub.png"
        path.write_bytes(b"png")
        return {"image_path": str(path)}

    async def fake_video(prompt: str, **kwargs) -> dict[str, str]:
        path = tmp_path / "agent_stub.mp4"
        path.write_bytes(b"mp4" * 200)
        return {"video_path": str(path), "revised_prompt": prompt}

    def fake_concat(paths: list[Path], dest: Path) -> Path:
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"mp4-merged" * 80)
        return dest.resolve()

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.designer.handlers.common.generate_designer_image",
        fake_image,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.designer.handlers.clip.generate_clip_video",
        fake_video,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.designer.handlers.compose.concatenate_clip_videos",
        fake_concat,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.designer.model_tools.require_llm",
        lambda: None,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.designer.model_tools.llm_available",
        lambda: True,
    )
    return DesignerGraphStore()


def test_parse_agent_template_ref() -> None:
    assert parse_agent_template_ref("designer/leader") == ("designer", "leader")
    assert parse_agent_template_ref("my_template") == (None, "my_template")


def test_node_agent_template_uses_role_default() -> None:
    node = normalize_node(
        {
            "id": "n_brief",
            "type": NODE_TYPE_TEXT,
            "label": "brief",
            "config": {"role": NODE_ROLE_BRIEF},
        }
    )
    assert node_delegate(node) == "agent"
    assert node_agent_template(node) == ROLE_DEFAULT_TEMPLATES[NODE_ROLE_BRIEF]
    explicit = normalize_node(
        {
            "id": "n_brief",
            "type": NODE_TYPE_TEXT,
            "label": "brief",
            "config": {
                "role": NODE_ROLE_BRIEF,
                "agent_template": "custom/leader",
            },
        }
    )
    assert node_agent_template(explicit) == "custom/leader"



class _DummySpawner:
    async def spawn_node_agent(self, run_id: str, node_id: str) -> str:
        return "ok"

    def apply_agent_graph_patch(self, graph_id: str, patch: dict) -> dict:
        return {}

    def load_graph_snapshot(self, graph_id: str, run_id: str) -> dict:
        return {}


def test_media_round_timeouts_follow_the_model_per_trigger(monkeypatch: pytest.MonkeyPatch) -> None:
    from openjiuwen.agent_teams.schema.deep_agent_spec import DeepAgentSpec
    from openjiuwen.agent_teams.workflow.backends.expert_specs import SwarmflowExpertEntry

    from jiuwenswarm.server.runtime.design.team_worker import build_worker_backend
    from jiuwenswarm.server.runtime.designer import media_generation

    base = DeepAgentSpec(completion_timeout=123.0)
    cached = {
        name: SwarmflowExpertEntry(name, name, "", base, None)
        for name in ("clip", "compose", "character", "scene", "brief", "storyboard")
    }

    def build(protocol: str):
        monkeypatch.setenv("VIDEO_GEN_PROTOCOL", protocol)
        return build_worker_backend(
            team_name="design", worker_base_spec=base, build_context=None, run_id="run",
            expert_specs=cached,
        )

    cloud = build("dashscope")
    assert media_generation.video_tool_timeout_seconds() == 1800.0
    omni = build("vllm-omni")
    assert media_generation.video_tool_timeout_seconds() == 7200.0
    for backend, seconds in ((cloud, 1800.0), (omni, 7200.0)):
        specs = backend._expert_specs
        for name in ("clip", "compose"):
            assert specs[name].spec.completion_timeout == seconds
        for name in ("character", "scene"):
            assert specs[name].spec.completion_timeout == 600.0
        for name in ("brief", "storyboard"):
            assert specs[name] is cached[name]
    assert all(entry.spec.completion_timeout == 123.0 for entry in cached.values())


def test_image_tool_and_handler_use_the_same_timeout() -> None:
    from openjiuwen.core.single_agent.ability_manager import AbilityManager

    from jiuwenswarm.server.runtime.designer.handlers.types import NodeExecutionContext
    from jiuwenswarm.server.runtime.designer.media_generation import image_tool_timeout_seconds
    from jiuwenswarm.server.runtime.designer.node_agent import build_designer_tools

    node = {"id": "n_scene", "type": "image", "config": {"pipeline": "scene", "tools": ["call_image_model"]}}
    ctx = NodeExecutionContext(graph={"nodes": [node], "edges": []}, run_id="r1", node_id="n_scene")
    tools = build_designer_tools(DesignerGraphToolkit(_DummySpawner(), ctx))
    image = next(tool for tool in tools if tool.card.name == "call_image_model")
    assert AbilityManager._resolve_call_timeout(image.card) == image_tool_timeout_seconds() == 600.0

    from jiuwenswarm.server.runtime.designer.node_agent import _node_execute_timeout_sec

    assert _node_execute_timeout_sec(node) == 600.0


def test_clip_video_tool_timeout_overrides_ability_manager_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VIDEO_GEN_PROTOCOL", "minimax")
    from openjiuwen.core.single_agent.ability_manager import (
        AbilityManager,
        DEFAULT_TOOL_CALL_TIMEOUT,
    )

    from jiuwenswarm.server.runtime.designer.node_agent import _node_execute_timeout_sec
    from jiuwenswarm.server.runtime.designer.handlers.types import NodeExecutionContext
    from jiuwenswarm.server.runtime.designer.node_agent import build_designer_tools

    node = {
        "id": "n_clip_1",
        "type": "video",
        "config": {"pipeline": "clip", "tools": ["call_video_model"]},
    }
    ctx = NodeExecutionContext(
        graph={"graph_id": "g1", "nodes": [node], "edges": []},
        run_id="r1",
        node_id="n_clip_1",
    )
    tools = build_designer_tools(DesignerGraphToolkit(_DummySpawner(), ctx))
    video = next(tool for tool in tools if tool.card.name == "call_video_model")
    timeout = AbilityManager._resolve_call_timeout(video.card)
    assert timeout == 1800.0
    assert timeout > DEFAULT_TOOL_CALL_TIMEOUT
    assert _node_execute_timeout_sec(node) == timeout

    mgr = AbilityManager(owner_id="designer:r1:n_clip_1")
    mgr.add_ability(video.card, video)
    registered = mgr._tools["call_video_model"]
    assert AbilityManager._resolve_call_timeout(registered) == 1800.0


def test_vllm_omni_clip_waits_as_long_as_the_video_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    from openjiuwen.core.single_agent.ability_manager import AbilityManager

    from jiuwenswarm.server.runtime.designer.node_agent import _node_execute_timeout_sec
    from jiuwenswarm.server.runtime.designer.handlers.types import NodeExecutionContext
    from jiuwenswarm.server.runtime.designer.node_agent import build_designer_tools

    monkeypatch.setenv("VIDEO_GEN_PROTOCOL", "vllm-omni")
    monkeypatch.setenv("VIDEO_GEN_API_BASE", "http://127.0.0.1:8091/v1")
    node = {
        "id": "n_clip_1",
        "type": "video",
        "config": {"pipeline": "clip", "tools": ["call_video_model"]},
    }
    compose = {
        "id": "n_compose",
        "type": "video",
        "config": {"pipeline": "compose"},
    }
    ctx = NodeExecutionContext(
        graph={"graph_id": "g1", "nodes": [node, compose], "edges": []},
        run_id="r1",
        node_id="n_clip_1",
    )
    tools = build_designer_tools(DesignerGraphToolkit(_DummySpawner(), ctx))
    video = next(tool for tool in tools if tool.card.name == "call_video_model")
    assert AbilityManager._resolve_call_timeout(video.card) == 7200.0
    assert _node_execute_timeout_sec(node) == 7200.0
    assert _node_execute_timeout_sec(compose) == 7200.0


@pytest.mark.asyncio
@pytest.mark.parametrize("prompt", ["阿岚回头。", "STYLE LOCK: watercolor. Sam waves. Do not add extras."])
async def test_call_video_model_preserves_short_and_labeled_agent_text(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    prompt: str,
) -> None:
    from jiuwenswarm.server.runtime.designer.handlers.types import NodeExecutionContext

    saved = tmp_path / "clip.mp4"
    saved.write_bytes(b"mp4" * 200)
    calls = []

    async def generate(prompt: str, **kwargs) -> dict[str, str]:
        calls.append(prompt)
        return {"video_path": str(saved)}

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.designer.handlers.clip.generate_clip_video", generate,
    )
    node = {
        "id": "n_clip_1",
        "type": "video",
        "config": {"pipeline": "clip", "clip_index": 1, "clip_action": "A different action"},
    }
    ctx = NodeExecutionContext(graph={"nodes": [node]}, run_id="run_video", node_id="n_clip_1")
    toolkit = DesignerGraphToolkit(_DummySpawner(), ctx)
    result = await toolkit.call_video_model(prompt=prompt)
    assert result.startswith("video_ready")
    assert len(calls) == 1 and calls[0].startswith(prompt)
    assert toolkit.completed is not None


@pytest.mark.asyncio
async def test_call_video_model_excludes_storyboard_but_keeps_other_text_inputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.common.schema.designer_graph import (
        NODE_ROLE_STORYBOARD,
        NODE_TYPE_TABLE,
    )
    from jiuwenswarm.server.runtime.designer.handlers.common import file_output_ref
    from jiuwenswarm.server.runtime.designer.handlers.types import NodeExecutionContext

    video = tmp_path / "clip.mp4"
    video.write_bytes(b"mp4" * 200)
    storyboard = tmp_path / "storyboard.md"
    storyboard.write_text("STORYBOARD LEAK SENTINEL: other shots and locations", encoding="utf-8")
    note = tmp_path / "direction.md"
    note.write_text("Keep the camera low and steady.", encoding="utf-8")
    calls: list[str] = []

    async def generate(prompt: str, **kwargs) -> dict[str, str]:
        calls.append(prompt)
        return {"video_path": str(video)}

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.designer.handlers.clip.generate_clip_video",
        generate,
    )
    clip = {
        "id": "n_clip_1",
        "type": "video",
        "config": {"pipeline": "clip", "clip_index": 1},
    }
    graph = {
        "nodes": [
            {
                "id": "n_storyboard",
                "type": NODE_TYPE_TABLE,
                "label": "storyboard",
                "config": {"role": NODE_ROLE_STORYBOARD},
            },
            {
                "id": "n_direction",
                "type": NODE_TYPE_TEXT,
                "label": "direction",
                "config": {"role": NODE_ROLE_BRIEF},
            },
            clip,
        ],
        "edges": [
            {"source": "n_storyboard", "target": "n_clip_1", "kind": "data"},
            {"source": "n_direction", "target": "n_clip_1", "kind": "data"},
        ],
    }
    ctx = NodeExecutionContext(
        graph=graph,
        run_id="run_video_inputs",
        node_id="n_clip_1",
        run={
            "node_states": {
                "n_storyboard": {
                    "status": "completed",
                    "output_ref": file_output_ref(
                        storyboard,
                        kind=NODE_TYPE_TABLE,
                        mime_type="text/markdown",
                    ),
                },
                "n_direction": {
                    "status": "completed",
                    "output_ref": file_output_ref(
                        note,
                        kind=NODE_TYPE_TEXT,
                        mime_type="text/markdown",
                    ),
                },
            }
        },
    )

    result = await DesignerGraphToolkit(_DummySpawner(), ctx).call_video_model(
        prompt="Ada crosses the library."
    )

    assert result.startswith("video_ready")
    assert len(calls) == 1
    assert "Keep the camera low and steady." in calls[0]
    assert "STORYBOARD LEAK SENTINEL" not in calls[0]


@pytest.mark.asyncio
async def test_call_image_model_uses_designer_helper_not_localfunction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.agents.harness.common.tools.image_tools import generate_image
    from jiuwenswarm.server.runtime.designer.handlers.types import NodeExecutionContext
    from jiuwenswarm.server.runtime.designer.node_agent import DesignerGraphToolkit
    from openjiuwen.core.foundation.tool import LocalFunction

    # @tool wraps generate_image as LocalFunction — awaiting it raises TypeError.
    assert isinstance(generate_image, LocalFunction)

    saved = tmp_path / "sheet.png"
    saved.write_bytes(b"png")
    calls: list[str] = []

    async def fake_image(prompt: str, **kwargs) -> dict[str, str]:
        calls.append(prompt)
        return {"image_path": str(saved)}

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.designer.handlers.common.generate_designer_image",
        fake_image,
    )
    node = {
        "id": "n_character_1",
        "type": "image",
        "label": "character",
        "config": {"pipeline": "character", "prompt": "a hero"},
    }
    ctx = NodeExecutionContext(
        graph={"nodes": [node]},
        run_id="run_img",
        node_id="n_character_1",
    )
    toolkit = DesignerGraphToolkit(_DummySpawner(), ctx)
    out = await toolkit.call_image_model(prompt="a hero")
    assert out.startswith("image_ready")
    assert calls == ["a hero"]
    assert toolkit.completed is not None


@pytest.mark.asyncio
async def test_call_image_model_attaches_scene_character_sheets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.server.runtime.designer.handlers.types import NodeExecutionContext
    from jiuwenswarm.server.runtime.designer.node_agent import DesignerGraphToolkit

    young = tmp_path / "young.png"
    partner = tmp_path / "partner.png"
    young.write_bytes(b"png1")
    partner.write_bytes(b"png2")
    out = tmp_path / "frame.png"
    out.write_bytes(b"png3")
    seen: dict[str, object] = {}

    async def fake_image(prompt: str, **kwargs) -> dict[str, str]:
        seen["prompt"] = prompt
        seen["reference_images"] = kwargs.get("reference_images")
        return {"image_path": str(out)}

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.designer.handlers.common.generate_designer_image",
        fake_image,
    )
    char_1 = {
        "id": "n_character_1",
        "type": "image",
        "label": "character: young",
        "config": {
            "pipeline": "character",
            "character_ids": ["char_1"],
            "character_name": "young",
        },
    }
    char_2 = {
        "id": "n_character_2",
        "type": "image",
        "label": "character: partner",
        "config": {
            "pipeline": "character",
            "character_ids": ["char_2"],
            "character_name": "partner",
        },
    }
    frame = {
        "id": "n_scene_2",
        "type": "image",
        "label": "scene 2",
        "config": {
            "pipeline": "scene",
            "character_ids": ["char_1", "char_2"],
            "character_node_ids": ["n_character_1", "n_character_2"],
            "cast_names": ["young", "partner"],
            "identity_refs": {
                "character_ids": ["char_1", "char_2"],
                "character_node_ids": ["n_character_1", "n_character_2"],
            },
        },
    }
    ctx = NodeExecutionContext(
        graph={"nodes": [char_1, char_2, frame]},
        run_id="run_img_refs",
        node_id="n_scene_2",
        run={
            "node_states": {
                "n_character_1": {
                    "output_ref": {
                        "kind": "image",
                        "uri": young.resolve().as_uri(),
                        "mime_type": "image/png",
                    }
                },
                "n_character_2": {
                    "output_ref": {
                        "kind": "image",
                        "uri": partner.resolve().as_uri(),
                        "mime_type": "image/png",
                    }
                },
            }
        },
    )
    toolkit = DesignerGraphToolkit(_DummySpawner(), ctx)
    result = await toolkit.call_image_model(prompt="compose dinner")
    assert result.startswith("image_ready")
    assert seen["reference_images"] == [str(young.resolve()), str(partner.resolve())]
    assert seen["prompt"] == "compose dinner"


def test_agent_failure_message_reads_task_loop_timeout() -> None:
    from jiuwenswarm.server.runtime.designer.node_agent import _agent_failure_message

    timeout = {
        "output": "Task loop round timed out after 600 seconds.",
        "result_type": "error",
        "error": "completion_timeout",
    }
    assert _agent_failure_message(timeout) == timeout["output"]
    assert _agent_failure_message({"output": json.dumps(timeout)}) == timeout["output"]
    assert _agent_failure_message({"output": "红色陶瓷杯静置", "result_type": "answer"}) is None
    assert _agent_failure_message("The scene is as in Image 1.") is None


def test_agent_failure_message_reads_bare_task_loop_failure() -> None:
    from jiuwenswarm.server.runtime.designer.node_agent import _agent_failure_message

    cause = "[181001] model call failed, reason: openAI API async stream error: ReadError"
    assert _agent_failure_message({"error": cause}) == cause
    assert _agent_failure_message({"output": json.dumps({"error": cause})}) == cause
    assert _agent_failure_message({"error": "  "}) is None
    assert _agent_failure_message({"output": "红色陶瓷杯静置", "error": "warn"}) is None


class _FakeNodeAgent:
    def __init__(self, result: dict) -> None:
        self.result = result
        self.card = None

    def ensure_initialized(self) -> None:
        return None

    async def invoke(self, _payload: dict, session: object = None) -> dict:
        return self.result


def _install_fake_deep_agent(monkeypatch: pytest.MonkeyPatch, result: dict) -> dict:
    captured: dict = {}

    def fake_create(model: object, **kwargs: object) -> _FakeNodeAgent:
        captured["completion_timeout"] = kwargs.get("completion_timeout")
        return _FakeNodeAgent(result)

    monkeypatch.setattr("openjiuwen.harness.factory.create_deep_agent", fake_create)
    monkeypatch.setattr(
        "jiuwenswarm.common.config.get_config",
        lambda: {},
    )
    monkeypatch.setattr(
        "jiuwenswarm.common.config.get_default_models",
        lambda _config: [
            {
                "is_default": True,
                "model_client_config": {
                    "api_key": "test-key",
                    "model_name": "test-model",
                    "api_base": "http://127.0.0.1",
                    "client_provider": "OpenAI",
                },
                "model_config_obj": {},
            }
        ],
    )
    return captured


@pytest.mark.asyncio
async def test_task_loop_error_does_not_submit_another_video(
    designer_store: DesignerGraphStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.server.runtime.designer.handlers.types import NodeExecutionContext
    from jiuwenswarm.server.runtime.designer.node_agent import NodeAgentHost

    monkeypatch.setenv("VIDEO_GEN_PROTOCOL", "vllm-omni")
    monkeypatch.setenv("VIDEO_GEN_API_BASE", "http://127.0.0.1:8091/v1")
    monkeypatch.setattr(
        "jiuwenswarm.common.paths.get_agent_workspace_dir",
        lambda: tmp_path,
    )
    captured = _install_fake_deep_agent(
        monkeypatch,
        {
            "output": "Task loop round timed out after 600 seconds.",
            "result_type": "error",
            "error": "completion_timeout",
        },
    )
    calls: list[str] = []

    async def fake_materialize(self, node):  # noqa: ANN001
        calls.append(str(node.get("id") or ""))
        raise AssertionError("error result must not materialize media")

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.designer.node_agent.DesignerGraphToolkit.materialize_media",
        fake_materialize,
    )
    node = {
        "id": "n_clip_1",
        "type": "video",
        "label": "clip",
        "config": {"pipeline": "clip", "tools": ["call_model"]},
    }
    ctx = NodeExecutionContext(
        graph={"graph_id": "g1", "nodes": [node], "edges": [], "metadata": {}},
        run_id="r1",
        node_id="n_clip_1",
        run={"run_id": "r1", "node_states": {}},
    )
    with pytest.raises(RuntimeError, match="timed out after 600 seconds"):
        await NodeAgentHost(_DummySpawner())._run_deep_agent(node, ctx, DesignerGraphToolkit(_DummySpawner(), ctx))
    assert calls == []
    assert captured["completion_timeout"] == 7200.0


@pytest.mark.asyncio
async def test_task_loop_failure_keeps_original_cause(
    designer_store: DesignerGraphStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.server.runtime.designer.handlers.types import NodeExecutionContext
    from jiuwenswarm.server.runtime.designer.node_agent import NodeAgentHost

    monkeypatch.setattr(
        "jiuwenswarm.common.paths.get_agent_workspace_dir",
        lambda: tmp_path,
    )
    _install_fake_deep_agent(
        monkeypatch,
        {"error": "[181001] model call failed, reason: openAI API async stream error: ReadError"},
    )
    node = {
        "id": "n_char_1",
        "type": "text",
        "label": "character",
        "config": {"tools": ["call_model"]},
    }
    ctx = NodeExecutionContext(
        graph={"graph_id": "g1", "nodes": [node], "edges": [], "metadata": {}},
        run_id="r1",
        node_id="n_char_1",
        run={"run_id": "r1", "node_states": {}},
    )
    with pytest.raises(RuntimeError, match="stream error: ReadError"):
        await NodeAgentHost(_DummySpawner())._run_deep_agent(node, ctx, DesignerGraphToolkit(_DummySpawner(), ctx))


@pytest.mark.asyncio
async def test_creative_text_still_materializes_one_video(
    designer_store: DesignerGraphStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.server.runtime.designer.handlers.common import file_output_ref
    from jiuwenswarm.server.runtime.designer.handlers.types import NodeExecutionContext
    from jiuwenswarm.server.runtime.designer.node_agent import NodeAgentHost

    monkeypatch.setattr(
        "jiuwenswarm.common.paths.get_agent_workspace_dir",
        lambda: tmp_path,
    )
    _install_fake_deep_agent(
        monkeypatch,
        {"output": "The scene is as in Image 1. 红色陶瓷杯静置。", "result_type": "answer"},
    )
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"v" * 600)
    calls: list[str] = []

    async def fake_materialize(self, node):  # noqa: ANN001
        calls.append(str(node.get("id") or ""))
        return NodeResult(
            output_ref=file_output_ref(video, kind="video", mime_type="video/mp4"),
            message="one video",
        )

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.designer.node_agent.DesignerGraphToolkit.materialize_media",
        fake_materialize,
    )
    node = {
        "id": "n_clip_1",
        "type": "video",
        "label": "clip",
        "config": {"pipeline": "clip", "tools": ["call_model"]},
    }
    ctx = NodeExecutionContext(
        graph={"graph_id": "g1", "nodes": [node], "edges": [], "metadata": {}},
        run_id="r1",
        node_id="n_clip_1",
        run={"run_id": "r1", "node_states": {}},
    )
    result = await NodeAgentHost(_DummySpawner())._run_deep_agent(
        node, ctx, DesignerGraphToolkit(_DummySpawner(), ctx)
    )
    assert calls == ["n_clip_1"]
    assert result.output_ref is not None
    assert str(result.output_ref.get("uri") or "").endswith("clip.mp4")


def test_own_saved_image_is_not_treated_as_upstream(tmp_path: Path) -> None:
    from jiuwenswarm.server.runtime.designer.handlers.common import file_output_ref
    from jiuwenswarm.server.runtime.designer.handlers.types import NodeExecutionContext
    from jiuwenswarm.server.runtime.designer.node_agent import (
        _prefer_media_primary,
        _result_satisfies_required_media,
    )

    own = tmp_path / "dad_card.png"
    other = tmp_path / "mom_card.png"
    spec = tmp_path / "dad_spec.md"
    own.write_bytes(b"png")
    other.write_bytes(b"png")
    spec.write_text("wardrobe", encoding="utf-8")
    own_ref = file_output_ref(own, kind="image", mime_type="image/png")
    other_ref = file_output_ref(other, kind="image", mime_type="image/png")
    spec_ref = file_output_ref(spec, kind="text", mime_type="text/markdown")
    dad = {"id": "n_dad", "type": "image", "config": {"pipeline": "character"}}
    mom = {"id": "n_mom", "type": "image", "config": {"pipeline": "character"}}
    ctx = NodeExecutionContext(
        graph={"nodes": [dad, mom], "edges": []},
        run_id="run_double",
        node_id="n_dad",
        run={
            "node_states": {
                "n_dad": {"output_ref": own_ref, "output_refs": [own_ref]},
                "n_mom": {"output_ref": other_ref, "output_refs": [other_ref]},
            }
        },
    )
    assert _result_satisfies_required_media(
        NodeResult(output_ref=own_ref, output_refs=[own_ref, spec_ref]),
        dad,
        ctx,
    )
    assert not _result_satisfies_required_media(
        NodeResult(output_ref=other_ref, output_refs=[other_ref]),
        dad,
        ctx,
    )
    handler = tmp_path / "dad_handler.png"
    handler.write_bytes(b"png2")
    handler_ref = file_output_ref(handler, kind="image", mime_type="image/png")
    preferred = _prefer_media_primary(
        NodeResult(output_ref=handler_ref, output_refs=[handler_ref], message="handler"),
        NodeResult(output_ref=own_ref, output_refs=[own_ref, spec_ref], message="agent"),
        required="image",
    )
    assert preferred is not None
    assert preferred.output_ref == handler_ref
    uris = [str((ref or {}).get("uri") or "") for ref in preferred.output_refs or []]
    assert handler_ref["uri"] in uris
    assert own_ref["uri"] not in uris
    assert spec_ref["uri"] in uris


@pytest.mark.asyncio
async def test_completed_character_image_is_not_generated_again(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.server.runtime.designer.handlers.common import file_output_ref
    from jiuwenswarm.server.runtime.designer.handlers.types import NodeExecutionContext
    from jiuwenswarm.server.runtime.designer.node_agent import (
        DesignerGraphToolkit,
        NodeAgentHost,
    )

    monkeypatch.setattr(
        "jiuwenswarm.common.paths.get_agent_workspace_dir",
        lambda: tmp_path,
    )
    _install_fake_deep_agent(monkeypatch, {"output": "done", "result_type": "answer"})
    own = tmp_path / "dad_card.png"
    own.write_bytes(b"png")
    own_ref = file_output_ref(own, kind="image", mime_type="image/png")
    calls: list[str] = []

    async def fake_materialize(self, node):  # noqa: ANN001
        calls.append(str(node.get("id") or ""))
        raise AssertionError("own image must not trigger a second image call")

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.designer.node_agent.DesignerGraphToolkit.materialize_media",
        fake_materialize,
    )
    node = {
        "id": "n_dad",
        "type": "image",
        "label": "Dad",
        "config": {"pipeline": "character"},
    }
    ctx = NodeExecutionContext(
        graph={"graph_id": "g1", "nodes": [node], "edges": [], "metadata": {}},
        run_id="r1",
        node_id="n_dad",
        run={"run_id": "r1", "node_states": {"n_dad": {"output_ref": own_ref, "output_refs": [own_ref]}}},
    )
    toolkit = DesignerGraphToolkit(_DummySpawner(), ctx)
    toolkit.completed = NodeResult(output_ref=own_ref, output_refs=[own_ref], message="call_image_model")
    result = await NodeAgentHost(_DummySpawner())._run_deep_agent(node, ctx, toolkit)
    assert calls == []
    assert result.output_ref == own_ref
