# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""A story-wide chat edit reaches the approved brief, cast and storyboard."""

import json
from pathlib import Path

import pytest

from jiuwenswarm.agents.harness.design.rails.designer_execution_rail import REPORT_ONLY_REFUSAL
from jiuwenswarm.agents.harness.design.rails.designer_surface_sanitizer_rail import _KEEP_TOOL_NAMES
from jiuwenswarm.agents.swarm.context import SwarmBuildContext
from jiuwenswarm.agents.swarm.providers.designer_tools import (
    STORY_EDIT_TOOL_NAME,
    _build_story_edit_tool,
    build_designer_graph_tools,
)
from jiuwenswarm.common.schema.designer_graph import (
    NODE_TYPE_TABLE,
    NODE_TYPE_TEXT,
    NODE_TYPE_VIDEO,
    apply_graph_patch,
    normalize_execution_graph,
)
from jiuwenswarm.server.runtime.design.context import StoreNodeSpawner, get_design_context_registry
from jiuwenswarm.server.runtime.designer import story_edit
from jiuwenswarm.server.runtime.designer.graph_store import DesignerGraphStore
from jiuwenswarm.server.runtime.designer.handlers import text_nodes
from jiuwenswarm.server.runtime.designer.handlers.common import path_from_uri
from jiuwenswarm.server.runtime.designer.handlers.types import NodeExecutionContext

_APPROVED_BRIEF = "# Brief\n\n- Logline: 女店员 opens the cafe door on a sunny morning."
_APPROVED_STORYBOARD = (
    "| Shot | Timeline | Camera | Move | On screen | Character action | Speech |\n"
    "| --- | --- | --- | --- | --- | --- | --- |\n"
    "| 1 | 0-5s | wide | static | 店员 | 女店员 unlocks the cafe door | 早上好 |\n"
    "| 2 | 5-10s | close | push | 店员 | 女店员 smiles at the first guest | 欢迎 |\n"
)
_EDIT = "把全片的女店员改成男店员"


_DEFAULT_CHARACTERS = [
    {
        "id": "char_1",
        "name": "店员",
        "description": "年轻女店员，长发，围裙",
        "identity_attrs": {"sex": "female", "wardrobe": "apron"},
        "reference_ids": ["ref_1"],
    },
]


def _graph(
    *,
    brief: str = _APPROVED_BRIEF,
    storyboard: str = _APPROVED_STORYBOARD,
    characters: list[dict] | None = None,
) -> dict:
    metadata: dict = {
        "script_analysis": {
            "characters": characters if characters is not None else _DEFAULT_CHARACTERS,
        },
    }
    if brief:
        metadata["approved_brief"] = brief
    if storyboard:
        metadata["approved_storyboard"] = storyboard
    return normalize_execution_graph({
        "schema_version": "designer-execution-graph.v1",
        "graph_id": "g_story",
        "project_id": "p_story",
        "title": "story",
        "description": "A barista opens the cafe door.",
        "nodes": [
            {
                "id": "n_brief",
                "type": NODE_TYPE_TEXT,
                "label": "Brief",
                "config": {"role": "brief", "prompt": "Write the brief."},
            },
            {
                "id": "n_storyboard",
                "type": NODE_TYPE_TABLE,
                "label": "Storyboard",
                "config": {"pipeline": "storyboard", "prompt": "Write the storyboard."},
            },
            {
                "id": "n_clip_1",
                "type": NODE_TYPE_VIDEO,
                "label": "Clip 1",
                "config": {"pipeline": "clip", "clip_index": 1, "prompt": "Shot 1."},
            },
            {
                "id": "n_note",
                "type": NODE_TYPE_TEXT,
                "label": "Note",
                "config": {"prompt": "A note."},
            },
        ],
        "edges": [
            {"id": "e_1", "source": "n_brief", "target": "n_storyboard"},
            {"id": "e_2", "source": "n_storyboard", "target": "n_clip_1"},
        ],
        "metadata": metadata,
    })


def _node(graph: dict, node_id: str) -> dict:
    return next(node for node in graph["nodes"] if node["id"] == node_id)


def _rewrite(text: str) -> str:
    return text.replace("女店员", "男店员").replace("female", "male")


@pytest.fixture()
def llm_prompts(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Fake chat model: rewrites the approved text it was given."""
    prompts: list[str] = []

    async def complete(prompt: str, *, delegate: str = "") -> str:
        prompts.append(prompt)
        for marker in ("Approved storyboard:\n", "Approved Brief:\n", "\n\nCast:\n"):
            if marker in prompt:
                return _rewrite(prompt.split(marker, 1)[1])
        raise AssertionError(f"unexpected prompt: {prompt[:80]}")

    monkeypatch.setattr(story_edit, "complete_designer_node_text", complete)
    return prompts


@pytest.fixture()
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.designer.handlers.common.get_agent_workspace_dir",
        lambda: tmp_path,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.designer.graph_store.get_agent_root_dir",
        lambda: tmp_path,
    )
    return tmp_path


class _Coordinator:
    def __init__(self, active: bool = False) -> None:
        self.active = active

    def is_active(self) -> bool:
        return self.active


def _spawner(
    store: DesignerGraphStore,
    coordinator: _Coordinator | None = None,
    pushed: list[dict] | None = None,
) -> StoreNodeSpawner:
    return StoreNodeSpawner(
        store,
        "g_story",
        lambda: coordinator or _Coordinator(),
        on_graph_update=pushed.append if pushed is not None else None,
    )


def _assert_story_revised(graph: dict) -> None:
    meta = graph["metadata"]
    assert "男店员" in meta["approved_brief"] and "女店员" not in meta["approved_brief"]
    assert "男店员" in meta["approved_storyboard"] and "女店员" not in meta["approved_storyboard"]
    cast = meta["script_analysis"]["characters"][0]
    assert cast["description"] == "年轻男店员，长发，围裙"
    assert cast["identity_attrs"] == {"sex": "male", "wardrobe": "apron"}
    assert cast["reference_ids"] == ["ref_1"]
    specs = str(meta.get("production_specs") or "")
    assert "年轻男店员" in specs and "女店员" not in specs
    assert "男店员" in _node(graph, "n_clip_1")["config"]["clip_action"]
    assert all("user_edit_prompt" not in node["config"] for node in graph["nodes"])


async def _run(handler, graph: dict, node_id: str) -> str:
    result = await handler.execute(
        _node(graph, node_id),
        NodeExecutionContext(graph=graph, run_id="run_story", node_id=node_id),
    )
    assert result.output_ref is not None
    path = path_from_uri(result.output_ref["uri"])
    assert path is not None
    return path.read_text(encoding="utf-8")


# ─── leader tool: designer_story_edit ──────────────────────────────────────


@pytest.mark.asyncio
async def test_story_edit_tool_revises_and_saves_brief_cast_and_storyboard(workspace, llm_prompts):
    store = DesignerGraphStore()
    store.save_graph(_graph())
    pushed: list[dict] = []

    reply = json.loads(await _build_story_edit_tool(_spawner(store, pushed=pushed)).invoke({"edit": _EDIT}))

    assert reply["revised"] == ["approved_brief", "approved_storyboard", "script_analysis"]
    assert reply["brief_node_id"] == "n_brief"
    assert "cascade=true" in reply["next"]
    assert len(llm_prompts) == 3 and all(_EDIT in prompt for prompt in llm_prompts)
    saved = store.get_graph("g_story")
    _assert_story_revised(saved)
    assert pushed and pushed[-1]["metadata"]["approved_brief"] == saved["metadata"]["approved_brief"]


@pytest.mark.asyncio
async def test_story_edit_then_cascade_outputs_show_the_edit(workspace, llm_prompts):
    """Regression for #8820: after the edit, rerunning from the brief shows the new facts."""
    store = DesignerGraphStore()
    store.save_graph(_graph())
    await _build_story_edit_tool(_spawner(store)).invoke({"edit": _EDIT})
    graph = store.get_graph("g_story")
    llm_prompts.clear()

    brief = await _run(text_nodes.BriefNodeHandler(), graph, "n_brief")
    storyboard = await _run(text_nodes.StoryboardNodeHandler(), graph, "n_storyboard")

    assert "男店员" in brief and "女店员" not in brief
    assert "男店员" in storyboard and "女店员" not in storyboard
    assert "男店员" in _node(graph, "n_clip_1")["config"]["clip_action"]
    assert llm_prompts == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("active", "brief", "storyboard", "error"),
    [
        (True, _APPROVED_BRIEF, _APPROVED_STORYBOARD, "trigger is executing"),
        (False, "", "", "no Director-approved brief or storyboard"),
    ],
    ids=["trigger_active", "no_approved_story"],
)
async def test_story_edit_tool_refuses_without_touching_the_graph(
    workspace, llm_prompts, active, brief, storyboard, error
):
    store = DesignerGraphStore()
    before = store.save_graph(_graph(brief=brief, storyboard=storyboard))

    reply = await _build_story_edit_tool(_spawner(store, _Coordinator(active))).invoke({"edit": _EDIT})

    assert reply.startswith("error:") and error in reply
    assert llm_prompts == []
    assert store.get_graph("g_story")["metadata"] == before["metadata"]


@pytest.mark.asyncio
async def test_story_edit_tool_is_report_only_after_a_run(workspace, llm_prompts):
    store = DesignerGraphStore()
    store.save_graph(_graph())
    spawner = _spawner(store)
    spawner.report_pending = True

    assert await _build_story_edit_tool(spawner).invoke({"edit": _EDIT}) == REPORT_ONLY_REFUSAL
    assert llm_prompts == []


@pytest.mark.asyncio
async def test_story_edit_blocks_a_cast_rename_that_duplicates_another_characters_name(workspace, monkeypatch):
    """#15016: renaming a character onto an existing name must not reach the graph;
    the tool's error is what lets the Director ask the user for a different name."""
    two_characters = [
        *_DEFAULT_CHARACTERS,
        {"id": "char_2", "name": "老板", "description": "中年男店长", "identity_attrs": {}, "reference_ids": []},
    ]

    async def complete(prompt: str, *, delegate: str = "") -> str:
        if "\n\nCast:\n" in prompt:
            cast = json.loads(prompt.split("\n\nCast:\n", 1)[1])
            for character in cast:
                if character.get("id") == "char_2":
                    character["name"] = "店员"  # collides with char_1
            return json.dumps(cast, ensure_ascii=False)
        if "Approved storyboard:\n" in prompt:
            return prompt.split("Approved storyboard:\n", 1)[1]
        return prompt.split("Approved Brief:\n", 1)[1]

    monkeypatch.setattr(story_edit, "complete_designer_node_text", complete)
    store = DesignerGraphStore()
    before = store.save_graph(_graph(characters=two_characters))

    reply = await _build_story_edit_tool(_spawner(store)).invoke({"edit": "把老板改名叫店员"})

    assert reply.startswith("error:") and "店员" in reply
    assert store.get_graph("g_story")["metadata"] == before["metadata"]


@pytest.mark.asyncio
async def test_story_edit_allows_a_rename_to_a_genuinely_unique_name(workspace, monkeypatch):
    """A rename that lands on a name no other character holds must go through --
    the duplicate check must not confuse "introduces a collision" with "touches a name"."""
    two_characters = [
        *_DEFAULT_CHARACTERS,
        {"id": "char_2", "name": "老板", "description": "中年男店长", "identity_attrs": {}, "reference_ids": []},
    ]

    async def complete(prompt: str, *, delegate: str = "") -> str:
        if "\n\nCast:\n" in prompt:
            cast = json.loads(prompt.split("\n\nCast:\n", 1)[1])
            for character in cast:
                if character.get("id") == "char_1":
                    character["name"] = "张伟"
            return json.dumps(cast, ensure_ascii=False)
        if "Approved storyboard:\n" in prompt:
            return prompt.split("Approved storyboard:\n", 1)[1]
        return prompt.split("Approved Brief:\n", 1)[1]

    monkeypatch.setattr(story_edit, "complete_designer_node_text", complete)
    store = DesignerGraphStore()
    store.save_graph(_graph(characters=two_characters))

    reply = json.loads(await _build_story_edit_tool(_spawner(store)).invoke({"edit": "把店员改名叫张伟"}))

    assert "script_analysis" in reply["revised"]
    cast = store.get_graph("g_story")["metadata"]["script_analysis"]["characters"]
    assert [c["name"] for c in cast] == ["张伟", "老板"]


@pytest.mark.asyncio
async def test_story_edit_allows_a_name_unrelated_edit_despite_a_pre_existing_duplicate(workspace, llm_prompts):
    """A graph that already has two same-named characters (e.g. from an earlier
    unconstrained write path) must still accept edits that don't touch names --
    the duplicate check should only fire on duplicates the edit itself introduces."""
    two_characters = [
        {**_DEFAULT_CHARACTERS[0]},
        {"id": "char_2", "name": "店员", "description": "另一位男店员", "identity_attrs": {}, "reference_ids": []},
    ]
    store = DesignerGraphStore()
    store.save_graph(_graph(characters=two_characters))

    reply = json.loads(await _build_story_edit_tool(_spawner(store)).invoke({"edit": _EDIT}))

    assert reply["revised"] == ["approved_brief", "approved_storyboard", "script_analysis"]
    cast = store.get_graph("g_story")["metadata"]["script_analysis"]["characters"]
    assert [c["name"] for c in cast] == ["店员", "店员"]


@pytest.mark.asyncio
async def test_story_edit_blocks_a_third_character_joining_an_already_duplicate_name(workspace, monkeypatch):
    """A graph that already has two same-named characters (e.g. from an earlier
    unconstrained write path) must still block a THIRD character renaming onto
    that same name -- the pre-existing pair must not make that name key look
    "already duplicated" and let a new collision through unnoticed."""
    three_characters = [
        {**_DEFAULT_CHARACTERS[0]},
        {"id": "char_2", "name": "店员", "description": "另一位男店员", "identity_attrs": {}, "reference_ids": []},
        {"id": "char_3", "name": "老板", "description": "中年男店长", "identity_attrs": {}, "reference_ids": []},
    ]

    async def complete(prompt: str, *, delegate: str = "") -> str:
        if "\n\nCast:\n" in prompt:
            cast = json.loads(prompt.split("\n\nCast:\n", 1)[1])
            for character in cast:
                if character.get("id") == "char_3":
                    character["name"] = "店员"  # joins the already-duplicate pair
            return json.dumps(cast, ensure_ascii=False)
        if "Approved storyboard:\n" in prompt:
            return prompt.split("Approved storyboard:\n", 1)[1]
        return prompt.split("Approved Brief:\n", 1)[1]

    monkeypatch.setattr(story_edit, "complete_designer_node_text", complete)
    store = DesignerGraphStore()
    before = store.save_graph(_graph(characters=three_characters))

    reply = await _build_story_edit_tool(_spawner(store)).invoke({"edit": "把老板改名叫店员"})

    assert reply.startswith("error:") and "店员" in reply
    assert store.get_graph("g_story")["metadata"] == before["metadata"]


@pytest.mark.asyncio
async def test_story_edit_keeps_the_graph_when_the_storyboard_revision_drops_a_shot(workspace, monkeypatch):
    async def complete(prompt: str, *, delegate: str = "") -> str:
        if "Approved storyboard:\n" in prompt:
            return "\n".join(_APPROVED_STORYBOARD.splitlines()[:3])
        if "\n\nCast:\n" in prompt:
            return _rewrite(prompt.split("\n\nCast:\n", 1)[1])
        return _rewrite(prompt.split("Approved Brief:\n", 1)[1])

    monkeypatch.setattr(story_edit, "complete_designer_node_text", complete)
    store = DesignerGraphStore()
    before = store.save_graph(_graph())

    reply = await _build_story_edit_tool(_spawner(store)).invoke({"edit": _EDIT})

    assert reply.startswith("error:") and "1 shots instead of 2" in reply
    assert store.get_graph("g_story")["metadata"] == before["metadata"]


def test_story_edit_tool_is_on_the_leader_surface(workspace):
    DesignerGraphStore().save_graph(_graph())
    registry = get_design_context_registry()
    registry.bind("s_story", "g_story")
    try:
        tools = build_designer_graph_tools({}, SwarmBuildContext(session_id="s_story"))
    finally:
        registry.drop("s_story")

    assert STORY_EDIT_TOOL_NAME in [tool.card.name for tool in tools]
    assert STORY_EDIT_TOOL_NAME in _KEEP_TOOL_NAMES


@pytest.mark.asyncio
async def test_revised_storyboard_keeps_the_original_shot_numbers(monkeypatch):
    async def complete(prompt: str, *, delegate: str = "") -> str:
        table = prompt.split("Approved storyboard:\n", 1)[1]
        return "```markdown\n" + _rewrite(table).replace("| 1 |", "| 7 |") + "\n```"

    monkeypatch.setattr(story_edit, "complete_designer_node_text", complete)

    revised = await story_edit.revise_storyboard(_APPROVED_STORYBOARD, _EDIT, "")

    shots = text_nodes.parse_storyboard_shots(revised)
    assert [shot["shot_no"] for shot in shots] == ["1", "2"]
    assert shots[0]["character_action"] == "男店员 unlocks the cafe door"


# ─── node prompt patches (designer_graph_patch) ────────────────────────────


def test_agent_cannot_add_clip_reference_even_with_an_existing_edge_id(workspace):
    store = DesignerGraphStore()
    graph = store.save_graph(_graph())
    pushed = []
    patch = {
        "title": "must not be saved",
        "upsert_nodes": [{
            "id": "shot_b", "type": "video", "label": "B",
            "config": {"pipeline": "clip", "clip_index": 2},
        }],
        "upsert_edges": [{"id": "e_2", "source": "n_clip_1", "target": "shot_b"}],
    }
    with pytest.raises(ValueError, match="config.clip_index"):
        _spawner(store, pushed=pushed).apply_agent_graph_patch("g_story", patch)

    assert pushed == []
    assert store.get_graph("g_story") == graph


def test_manual_clip_reference_is_removed_before_unrelated_agent_edits(workspace):
    store = DesignerGraphStore()
    manual = apply_graph_patch(_graph(), {
        "upsert_nodes": [{"id": "n_clip_2", "type": "video", "label": "B", "config": {"clip_index": 2}}],
        "upsert_edges": [{"id": "ref", "source": "n_clip_1", "target": "n_clip_2"}],
    })
    store.save_graph(manual)
    spawner = _spawner(store)
    saved = spawner.apply_agent_graph_patch("g_story", {"title": "updated"})
    assert all(e["id"] != "ref" for e in saved["edges"])


def _patch(graph: dict, node_id: str, prompt: str) -> dict:
    store = DesignerGraphStore()
    store.save_graph(graph)
    node = _node(graph, node_id)
    edited = {
        "id": node_id,
        "type": node["type"],
        "label": node["label"],
        "config": {**node["config"], "prompt": prompt},
    }
    saved = _spawner(store).apply_agent_graph_patch("g_story", {"upsert_nodes": [edited]})
    return {node["id"]: node["config"] for node in saved["nodes"]}


@pytest.mark.parametrize("node_id", ["n_brief", "n_storyboard"])
def test_story_node_prompt_patch_is_kept_as_user_edit(workspace, node_id):
    configs = _patch(_graph(), node_id, f"Write it. {_EDIT}")

    assert configs[node_id]["user_edit_prompt"] == f"Write it. {_EDIT}"


@pytest.mark.parametrize(
    ("brief", "storyboard", "node_id", "prompt"),
    [
        ("", "", "n_brief", "Write the brief. Set the story on a rainy day."),
        (_APPROVED_BRIEF, "", "n_storyboard", "Write the storyboard. Rainy day."),
        (_APPROVED_BRIEF, _APPROVED_STORYBOARD, "n_note", "A rainy note."),
        (_APPROVED_BRIEF, _APPROVED_STORYBOARD, "n_brief", "Write the brief."),
        (_APPROVED_BRIEF, _APPROVED_STORYBOARD, "n_clip_1", "Shot 1."),
    ],
    ids=["no_approved_brief", "no_approved_storyboard", "other_node", "same_prompt", "same_clip_prompt"],
)
def test_other_patches_leave_no_user_edit(workspace, brief, storyboard, node_id, prompt):
    configs = _patch(_graph(brief=brief, storyboard=storyboard), node_id, prompt)

    assert all("user_edit_prompt" not in cfg for cfg in configs.values())


# ─── clip prompt patches ───────────────────────────────────────────────────

_RED_CUP = "店员 hands a red cup to the guest."


def _clip_graph() -> dict:
    graph = _graph()
    _node(graph, "n_clip_1")["config"].update({
        "clip_action": "店员 hands a white cup to the guest",
        "camera": "medium shot",
        "generate": {"prompt": "Shot 1.", "prompt_origin": "llm"},
    })
    return graph


def _assert_agent_origin(cfg: dict, text: str) -> None:
    assert cfg["prompt"] == text
    assert cfg["agent_draft_prompt"] == text
    assert "user_edit_prompt" not in cfg
    assert cfg["generate"] == {"prompt": text, "prompt_origin": "agent"}


def test_clip_prompt_patch_records_agent_origin(workspace):
    configs = _patch(_clip_graph(), "n_clip_1", _RED_CUP)

    _assert_agent_origin(configs["n_clip_1"], _RED_CUP)
    assert "user_edit_prompt" not in configs["n_brief"]


def test_clip_generate_prompt_patch_records_agent_origin(workspace):
    graph = _clip_graph()
    store = DesignerGraphStore()
    store.save_graph(graph)
    node = _node(graph, "n_clip_1")
    edited = {
        **node,
        "config": {**node["config"], "generate": {"prompt": _RED_CUP, "prompt_origin": "llm"}},
    }
    saved = _spawner(store).apply_agent_graph_patch("g_story", {"upsert_nodes": [edited]})

    _assert_agent_origin(_node(saved, "n_clip_1")["config"], _RED_CUP)


def test_patched_clip_prompt_survives_repeated_video_calls(workspace, monkeypatch):
    from jiuwenswarm.server.runtime.designer.pipeline import video_prompt_practice
    from jiuwenswarm.server.runtime.designer.pipeline.wan_call_locks import apply_wan_call_locks

    monkeypatch.setattr(video_prompt_practice, "current_content_language", lambda: "en")
    store = DesignerGraphStore()
    store.save_graph(_clip_graph())
    clip = _node(_clip_graph(), "n_clip_1")
    saved = _spawner(store).apply_agent_graph_patch(
        "g_story",
        {"upsert_nodes": [{**clip, "config": {**clip["config"], "prompt": _RED_CUP}}]},
    )
    cfg = _node(saved, "n_clip_1")["config"]

    for _ in range(2):
        sent = apply_wan_call_locks(cfg["prompt"], cfg=cfg, graph=saved, clip_index=1)
        assert "red cup" in sent and "white cup" not in sent
        assert cfg["agent_draft_prompt"] == _RED_CUP


# ─── brief / storyboard reruns ─────────────────────────────────────────────


@pytest.mark.asyncio
async def test_brief_rerun_with_an_edit_revises_brief_cast_and_storyboard(workspace, llm_prompts):
    graph = _graph()
    _node(graph, "n_brief")["config"]["user_edit_prompt"] = _EDIT

    brief = await _run(text_nodes.BriefNodeHandler(), graph, "n_brief")

    assert "男店员" in brief and "女店员" not in brief
    assert len(llm_prompts) == 3
    _assert_story_revised(graph)


@pytest.mark.asyncio
async def test_storyboard_rerun_with_an_edit_revises_only_the_storyboard(workspace, llm_prompts):
    graph = _graph()
    _node(graph, "n_storyboard")["config"]["user_edit_prompt"] = _EDIT

    storyboard = await _run(text_nodes.StoryboardNodeHandler(), graph, "n_storyboard")

    assert "男店员" in storyboard and "女店员" not in storyboard
    assert len(llm_prompts) == 1 and _APPROVED_BRIEF in llm_prompts[0]
    assert graph["metadata"]["approved_brief"] == _APPROVED_BRIEF
    assert "user_edit_prompt" not in _node(graph, "n_storyboard")["config"]
    assert "男店员" in _node(graph, "n_clip_1")["config"]["clip_action"]


@pytest.mark.asyncio
async def test_reruns_without_an_edit_replay_the_approved_texts(workspace, llm_prompts):
    graph = _graph()

    brief = await _run(text_nodes.BriefNodeHandler(), graph, "n_brief")
    storyboard = await _run(text_nodes.StoryboardNodeHandler(), graph, "n_storyboard")

    assert "女店员" in brief and "女店员" in storyboard
    assert llm_prompts == []

@pytest.mark.asyncio
async def test_scoped_edit_reaches_plan_sheet_clip_and_composer_in_one_authoring_call(monkeypatch):
    from types import SimpleNamespace
    from jiuwenswarm.server.runtime.designer.handlers.compose import composition_clips
    from jiuwenswarm.server.runtime.designer.pipeline.source_requirements import initialize_source_record, shot_facts
    from jiuwenswarm.server.runtime.designer.pipeline.wan_call_locks import apply_image_call_locks

    graph = _graph()
    meta = graph["metadata"]
    analysis = meta["script_analysis"]
    cast = analysis["characters"][0]
    cast["aliases"] = ["Maya"]
    cast["clothing_parts"] = {"top": "yellow cardigan"}
    base = "Maya wears a yellow cardigan."
    original = dict(property="wardrobe", garment_slot="top", subject="Maya", clause=base, value="yellow cardigan")
    initialize_source_record(base, analysis, [original])
    edit = "Only in shot two Maya wears a blue jacket."
    revised = _APPROVED_STORYBOARD.replace("女店员 smiles at the first guest", "Maya raises the key").replace(
        "| 欢迎 |", "| Maya: The key is yours. |")
    row = dict(original, clause=edit, value="blue jacket", first_shot=2, last_shot=2)
    footer = chr(96) * 3
    calls = []

    async def author(prompt, **kwargs):
        calls.append(prompt)
        return revised + "\n" + footer + "json\n" + json.dumps({"source_requirements": [row]}) + "\n" + footer

    monkeypatch.setattr(story_edit, "complete_designer_node_text", author)
    second = {"id": "n_clip_2", "type": NODE_TYPE_VIDEO, "config": {"role": "clip", "clip_index": 2,
              "user_edit_prompt": "My custom take", "generate": {"prompt": "My custom take", "prompt_origin": "user"}}}
    compose = {"id": "final", "config": {"role": "compose", "required_clip_ids": ["n_clip_2", "n_clip_1"]}}
    graph["nodes"].extend([second, compose])
    graph["edges"].extend({"id": "e_" + cid, "source": cid, "target": "final"} for cid in compose["config"]["required_clip_ids"])
    await story_edit.apply_storyboard_edit(graph, edit)
    assert len(calls) == 1
    meta = graph["metadata"]
    analysis = meta["script_analysis"]
    record = analysis["source_requirements"]
    assert [shot_facts(record, i)[0]["value"] for i in (1, 2, 3)] == ["yellow cardigan", "blue jacket", "yellow cardigan"]
    assert record["messages"] == [base, edit]
    assert footer not in meta["approved_storyboard"]
    assert meta["production_specs"] == analysis["production_specs"]
    assert "The key is yours." in meta["production_specs"] and "Maya raises the key" in meta["production_specs"]
    assert _node(graph, "n_storyboard")["config"]["planned_shots"] == analysis["clips"]
    cfg = second["config"]
    assert cfg["clip_action"] == analysis["clips"][1]["action"] == "Maya raises the key"
    assert cfg["speech_by_character"] == {"char_1": "The key is yours."}
    assert cfg["generate"]["prompt"] == cfg["user_edit_prompt"] == "My custom take"
    sheet = apply_image_call_locks("Turnaround", cfg={"character_ids": ["char_1"]}, graph=graph)
    assert "yellow cardigan" in sheet and "blue jacket" not in sheet
    assert [n["id"] for n in composition_clips(SimpleNamespace(graph=graph, node_id="final"))] == ["n_clip_2", "n_clip_1"]


def test_shot_sync_uses_shot_numbers_keeps_long_actions_and_preserves_missing_columns():
    graph = _graph()
    analysis = graph["metadata"]["script_analysis"]
    analysis["clips"] = [{"clip_index": 1, "speech_line": "keep", "motion_detail": "old"},
                         {"clip_index": 2, "speech_line": "second"}]
    long_action = "The clerk waits. " * 55 + "The guest takes the key."
    table = ("| Shot | Character action | Camera |\n|---|---|---|\n"
             "| 2 | The other room | reverse |\n| 1 | " + long_action + " | wide |")
    text_nodes.sync_shot_nodes_from_storyboard_markdown(graph, table)
    assert analysis["clips"][0]["motion_detail"] == analysis["clips"][0]["action"] == long_action
    assert analysis["clips"][1]["action"] == "The other room"
    assert _node(graph, "n_clip_1")["config"]["clip_action"] == long_action
    assert analysis["clips"][0]["speech_line"] == "keep"
