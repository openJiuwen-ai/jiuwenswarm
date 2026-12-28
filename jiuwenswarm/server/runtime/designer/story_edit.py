# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Story-wide edits of the Director-approved texts.

The Director chain approves a Brief, a storyboard table and a cast
(``script_analysis.characters``, the source of ``production_specs``) once,
and the brief / storyboard handlers replay those approved texts on every run.
A chat edit that changes a story fact ("make the female clerk a man") must
therefore rewrite the approved texts themselves; patching node prompts alone
never reaches them.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from jiuwenswarm.common.schema.designer_graph import (
    NODE_ROLE_BRIEF,
    NODE_ROLE_CLIP,
    NODE_ROLE_STORYBOARD,
    DesignerExecutionGraph,
    node_config,
    node_pipeline,
)
from jiuwenswarm.server.runtime.designer.subagent import complete_designer_node_text

_BRIEF_REVISION_INSTRUCTION = """Revise the approved short-film Brief below so it follows the edit.
Apply what the edit asks for and what it directly implies across every section;
keep everything else, including identity locks and explicit user facts, unchanged.
Keep the Brief's language and section structure.
Output the full revised Brief as Markdown only.

Edit:
"""

_STORYBOARD_REVISION_INSTRUCTION = """Revise the approved storyboard table below so it follows the edit
and the revised Brief. Apply what the edit asks for and what it directly implies in every row;
keep everything else unchanged. Keep exactly the same header row, the same number of rows,
the same row order and the same Shot numbers. Keep the cell language.
Output the Markdown table only.

Edit:
"""

_CAST_REVISION_INSTRUCTION = """Revise the cast entries below so they follow the edit.
Change only the values the edit asks for or directly implies (for example sex, wardrobe,
description, name). Change shared sheet wardrobe only for a film-wide edit. Keep every other value unchanged. Keep every "id", the same entries
in the same order and the same keys. Output a JSON array only.

Edit:
"""

_STORY_EDIT_KEYS = ("approved_brief", "approved_storyboard", "script_analysis")

def _strip_fence(text: str) -> str:
    body = str(text or "").strip()
    if body.startswith("```") and body.endswith("\n```"):
        return body.partition("\n")[2][:-3].strip()
    return body


def _edit_packet(text: str) -> tuple[str, str]:
    prefix, opening, body = text.rstrip().removesuffix("```").rstrip().rpartition("\n```")
    if opening and text.rstrip().endswith("```") and body.partition("\n")[0].strip().casefold() == "json":
        return prefix.rstrip(), body.partition("\n")[2]
    return text, ""


def _metadata(graph: DesignerExecutionGraph) -> dict[str, Any]:
    meta = graph.get("metadata")
    return meta if isinstance(meta, dict) else {}


def has_approved_story(graph: DesignerExecutionGraph) -> bool:
    """True when the Director approved a brief or a storyboard for this graph."""
    meta = _metadata(graph)
    return any(str(meta.get(key) or "").strip() for key in ("approved_brief", "approved_storyboard"))


def mark_story_prompt_edits(before: DesignerExecutionGraph, after: DesignerExecutionGraph) -> None:
    """Keep a brief / storyboard prompt edit made after approval as ``user_edit_prompt``.

    The handlers replay the approved text and never read the prompt, so the
    edit is parked on the node and applied when the node next runs.
    """
    meta = _metadata(after)
    approved_by_role = {
        NODE_ROLE_BRIEF: str(meta.get("approved_brief") or "").strip(),
        NODE_ROLE_STORYBOARD: str(meta.get("approved_storyboard") or "").strip(),
    }
    previous = {
        str(node.get("id") or ""): str(node_config(node).get("prompt") or "").strip()
        for node in before.get("nodes") or []
        if isinstance(node, dict)
    }
    for node in after.get("nodes") or []:
        if not isinstance(node, dict) or not approved_by_role.get(node_pipeline(node)):
            continue
        prompt = str(node_config(node).get("prompt") or "").strip()
        old = previous.get(str(node.get("id") or ""))
        if prompt and old and prompt != old:
            node["config"] = {**node_config(node), "user_edit_prompt": prompt}


def _clip_prompts(node: Any) -> tuple[str, str]:
    cfg = node_config(node)
    generate = cfg.get("generate") if isinstance(cfg.get("generate"), dict) else {}
    return str(cfg.get("prompt") or "").strip(), str(generate.get("prompt") or "").strip()


def mark_clip_prompt_edits(before: DesignerExecutionGraph, after: DesignerExecutionGraph) -> None:
    """Persist director drafts separately from explicit user toolbar overrides."""
    previous = {
        str(node.get("id") or ""): node
        for node in before.get("nodes") or []
        if isinstance(node, dict)
    }
    for node in after.get("nodes") or []:
        if not isinstance(node, dict) or node_pipeline(node) != NODE_ROLE_CLIP:
            continue
        old = previous.get(str(node.get("id") or ""))
        if old is None:
            continue
        prompt, generate_prompt = _clip_prompts(node)
        old_prompt, old_generate = _clip_prompts(old)
        if prompt and prompt != old_prompt:
            text = prompt
        elif generate_prompt and generate_prompt != old_generate:
            text = generate_prompt
        else:
            continue
        cfg = node_config(node)
        generate = dict(cfg["generate"]) if isinstance(cfg.get("generate"), dict) else {}
        # This entry point receives an agent graph patch. The toolbar owns
        # user_edit_prompt, including on graphs saved before provenance existed.
        node["config"] = {**cfg, "agent_draft_prompt": text, "prompt": text}
        from jiuwenswarm.server.runtime.designer.pipeline.video_prompt_practice import resolve_user_origin_prompt

        user_text = resolve_user_origin_prompt(node_config(old))
        changed = node["config"]
        if user_text:
            changed["user_edit_prompt"] = user_text
            changed["generate"] = {**generate, "prompt": user_text, "prompt_origin": "user"}
        else:
            changed.pop("user_edit_prompt", None)
            changed["generate"] = {**generate, "prompt": text, "prompt_origin": "agent"}


def _clear_pending_edits(graph: DesignerExecutionGraph, roles: set[str]) -> None:
    for node in graph.get("nodes") or []:
        if not isinstance(node, dict) or node_pipeline(node) not in roles:
            continue
        cfg = node_config(node)
        if "user_edit_prompt" in cfg:
            node["config"] = {key: value for key, value in cfg.items() if key != "user_edit_prompt"}


async def _complete(prompt: str, delegate: str, what: str) -> str:
    text = _strip_fence(await complete_designer_node_text(prompt, delegate=delegate))
    if not text:
        raise RuntimeError(f"Chat model did not return a usable revised {what}.")
    return text


async def revise_brief(approved: str, edit: str, *, delegate: str = "", analysis: dict | None = None) -> str:
    text = await _complete(
        f"{_BRIEF_REVISION_INSTRUCTION}{edit}{_source_edit_context(analysis or {})}\n\nApproved Brief:\n{approved}",
        delegate,
        "brief",
    )
    return _read_source_edit(text, edit, analysis or {})


async def revise_storyboard(approved: str, edit: str, brief: str, *, delegate: str = "", analysis: dict | None = None) -> str:
    """Revised storyboard table; refuses a revision that changes the shot rows."""
    from jiuwenswarm.server.runtime.designer.handlers.text_nodes import (
        parse_storyboard_shots,
        render_storyboard_shots,
    )

    original = parse_storyboard_shots(approved)
    if not original:
        raise RuntimeError("The approved storyboard has no shot rows to revise.")
    context = f"\n\nRevised Brief:\n{brief}" if brief else ""
    text = await _complete(
        f"{_STORYBOARD_REVISION_INSTRUCTION}{edit}{context}{_source_edit_context(analysis or {})}"
        "\nAfter the table, include one fenced JSON object. In its shot_states array include each changed "
        "shot's clip_index, opening and closing states including fixture_states, story_thread, blocking, "
        "walk_path along clear floor, absent_prop_ids and ordered state_beats "
        "(time, action, visible_parts by cast ID, prop_owners and final pose). Preserve source_requirements "
        "and superseded in that same object when requested. Record unchanged world facts and exact dialogue "
        "in the corresponding row. Current storyboard state:\n"
        + json.dumps((analysis or {}).get("clips") or [], ensure_ascii=False)
        + f"\n\nApproved storyboard:\n{approved}",
        delegate,
        "storyboard",
    )
    _, packet = _edit_packet(text)
    revised = parse_storyboard_shots(_read_source_edit(text, edit, analysis if analysis is not None else {}))
    if len(revised) != len(original):
        raise RuntimeError(
            f"The revised storyboard has {len(revised)} shots instead of {len(original)}; "
            "add or remove shots with designer_graph_patch instead."
        )
    for before, after in zip(original, revised):
        after["shot_no"] = before["shot_no"]
    if packet and analysis is not None:
        try:
            payload = json.loads(packet)
        except ValueError:
            payload = {}
        rows = {int(row.get("clip_index") or pos): row for pos, row in enumerate(analysis.get("clips") or [], 1)}
        states = payload.get("shot_states") if isinstance(payload, dict) else []
        for state in states or []:
            if not isinstance(state, dict) or type(state.get("clip_index")) is not int:
                continue
            row = rows.get(state["clip_index"])
            if row is not None:
                row["revised_storyboard_state"] = {key: state[key] for key, kind in (
                    ("story_thread", str), ("start_state", dict), ("end_state", dict),
                    ("blocking", dict), ("walk_path", str), ("absent_prop_ids", list), ("state_beats", list)) if isinstance(state.get(key), kind)}
    return render_storyboard_shots(revised)


def _cast_view(character: dict[str, Any]) -> dict[str, Any]:
    view: dict[str, Any] = {
        key: value for key, value in character.items() if isinstance(value, str)
    }
    attrs = character.get("identity_attrs")
    if isinstance(attrs, dict):
        view["identity_attrs"] = {key: value for key, value in attrs.items() if isinstance(value, str)}
    if isinstance(character.get("clothing_parts"), dict):
        view["clothing_parts"] = dict(character["clothing_parts"])
    return view


def _merge_cast(original: list[dict[str, Any]], revised: Any) -> list[dict[str, Any]]:
    if not isinstance(revised, list):
        raise RuntimeError("Chat model did not return the revised cast as a JSON array.")
    by_id = {
        str(item.get("id") or ""): item
        for item in revised
        if isinstance(item, dict) and str(item.get("id") or "")
    }
    merged: list[dict[str, Any]] = []
    for character in original:
        update = by_id.get(str(character.get("id") or ""))
        if update is None:
            merged.append(character)
            continue
        out = dict(character)
        for key, value in update.items():
            if key != "id" and isinstance(value, str) and isinstance(character.get(key), str):
                out[key] = value
        attrs = character.get("identity_attrs")
        new_attrs = update.get("identity_attrs")
        if isinstance(attrs, dict) and isinstance(new_attrs, dict):
            out["identity_attrs"] = {
                **attrs,
                **{
                    key: value
                    for key, value in new_attrs.items()
                    if isinstance(value, str) and isinstance(attrs.get(key), str)
                },
            }
        if isinstance(update.get("clothing_parts"), dict):
            from jiuwenswarm.server.runtime.designer.pipeline.clothing_lock import normalize_clothing_parts

            out["clothing_parts"] = normalize_clothing_parts(update["clothing_parts"])
        merged.append(out)
    return merged


def _cast_name_groups(characters: list[dict[str, Any]]) -> dict[str, tuple[str, set[str]]]:
    """Every name (case-insensitive) shared by two or more characters, with its members' ids.

    Maps the casefolded name to ``(display form, {character_id, ...})``. Canvas
    labels are ``Character {index}: {name}`` (``designer_node_labels.label_character``);
    two characters sharing a name still get distinct labels by index, but the
    mention list and chat-facing cast roster read by name alone, so a collision
    here would otherwise surface as "the same cast member twice" to the user.

    Keeping the member ids (not just whether the name is duplicated at all) lets
    a caller tell "this name was already shared before the edit" apart from
    "this edit just added another character to an already-shared name" -- the
    latter is still a newly introduced collision even though the name itself
    was not unique beforehand.
    """
    ids_by_name: dict[str, set[str]] = {}
    display_by_name: dict[str, str] = {}
    for character in characters:
        display = str(character.get("name") or "").strip()
        name = display.casefold()
        if not name:
            continue
        display_by_name[name] = display
        ids_by_name.setdefault(name, set()).add(str(character.get("id") or ""))
    return {name: (display_by_name[name], ids) for name, ids in ids_by_name.items() if len(ids) > 1}


async def revise_cast(characters: list[dict[str, Any]], edit: str, *, delegate: str = "") -> list[dict[str, Any]]:
    views = [_cast_view(character) for character in characters]
    text = await _complete(
        f"{_CAST_REVISION_INSTRUCTION}{edit}\n\nCast:\n{json.dumps(views, ensure_ascii=False, indent=2)}",
        delegate,
        "cast",
    )
    try:
        revised = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Chat model returned an unreadable revised cast: {exc}") from exc
    merged = _merge_cast(characters, revised)
    pre_existing = _cast_name_groups(characters)
    for name, (display, ids) in _cast_name_groups(merged).items():
        # A name already shared by two characters before this edit is not itself
        # new -- but a THIRD character joining that same name group is, even
        # though the name key already existed in pre_existing.
        if ids - pre_existing.get(name, ("", set()))[1]:
            raise ValueError(
                f'名称 "{display}" 已被另一个角色使用，无法重命名为重复名称，请换一个名称。'
            )
    return merged


def _source_edit_context(analysis: dict) -> str:
    from jiuwenswarm.server.runtime.designer.pipeline.source_requirements import resolved_source_record

    previous = resolved_source_record(analysis)
    if not previous:
        return ""
    from jiuwenswarm.server.runtime.designer.pipeline.source_requirements import EXTRACTION_RULE

    return ("\n\nAfter the requested text, append a fenced json block with source_requirements "
            "for literal facts added by this edit and superseded for the indices of prior facts "
            "explicitly withdrawn by the edit. Keep unrelated facts and film defaults for shot overrides. "
            + EXTRACTION_RULE + "\nPrior indexed facts: " + json.dumps(previous.get("facts", []), ensure_ascii=False))


def _read_source_edit(text: str, edit: str, analysis: dict) -> str:
    from jiuwenswarm.server.runtime.designer.pipeline.source_requirements import _bind_cast_ids, cast_name_index, initialize_source_record, resolved_source_record

    previous = resolved_source_record(analysis)
    if not previous:
        return text
    text, packet = _edit_packet(text)
    delta = {}
    if packet:
        try:
            candidate = json.loads(packet)
            if isinstance(candidate, dict):
                delta = candidate
        except ValueError:
            pass
    messages = [*(previous.get("messages") or [previous.get("source", "")]), edit]
    initialize_source_record(edit, analysis, delta.get("source_requirements"))
    record = analysis["source_requirements"]
    record["messages"] = messages
    record["source"] = "\n".join(messages)
    record["revision"] = hashlib.sha256(json.dumps(messages, ensure_ascii=False).encode()).hexdigest()
    removed = delta.get("superseded")
    indices = {n for n in removed if type(n) is int} if isinstance(removed, list) else set()
    record["facts"] = [dict(f) for i, f in enumerate(previous.get("facts", [])) if i not in indices] + [
        {**f, "message_index": len(messages) - 1} for f in record["facts"]]
    record["cast_bindings"] = {**previous.get("cast_bindings", {}), **record["cast_bindings"]}
    _bind_cast_ids(record["facts"], cast_name_index(analysis))
    return text


async def apply_story_edit(
    graph: DesignerExecutionGraph,
    edit: str,
    *,
    delegate: str = "",
) -> list[str]:
    """Revise the approved brief, cast and storyboard in ``graph`` to follow ``edit``.

    All revisions are computed before any is written, so a failure leaves the
    graph untouched. Returns the metadata keys that changed. The clip nodes'
    beats are re-synced from the revised storyboard and the brief / storyboard
    nodes' parked prompt edits are cleared (``edit`` supersedes them).
    """
    from jiuwenswarm.server.runtime.designer.handlers.text_nodes import (
        sync_shot_nodes_from_storyboard_markdown,
    )
    from jiuwenswarm.server.runtime.designer.media_model_playbook import (
        synchronize_graph_style_from_brief,
    )

    edit = str(edit or "").strip()
    if not edit:
        raise ValueError("edit is required")
    meta = dict(_metadata(graph))
    brief = str(meta.get("approved_brief") or "").strip()
    storyboard = str(meta.get("approved_storyboard") or "").strip()
    analysis = meta.get("script_analysis") if isinstance(meta.get("script_analysis"), dict) else {}
    characters = [c for c in (analysis.get("characters") or []) if isinstance(c, dict)]

    updates: dict[str, Any] = {}
    from copy import deepcopy

    analysis = deepcopy(analysis)
    if brief:
        brief = await revise_brief(brief, edit, delegate=delegate, analysis=analysis if not storyboard else None)
        updates["approved_brief"] = brief
    if characters:
        updates["script_analysis"] = {
            **analysis,
            "characters": await revise_cast(characters, edit, delegate=delegate),
        }
    analysis = updates.get("script_analysis", analysis)
    if storyboard:
        updates["approved_storyboard"] = await revise_storyboard(storyboard, edit, brief, delegate=delegate, analysis=analysis)
    if analysis.get("source_requirements"):
        if brief and not storyboard and characters:
            record = analysis["source_requirements"]
            record["sheet_wardrobes"] = {ch["id"]: dict(ch["clothing_parts"]) for ch in analysis["characters"]
                                         if ch.get("id") and ch.get("clothing_parts")}
        updates["script_analysis"] = analysis

    graph["metadata"] = {**meta, **updates}
    _clear_pending_edits(graph, {NODE_ROLE_BRIEF, NODE_ROLE_STORYBOARD})
    if "approved_storyboard" in updates:
        sync_shot_nodes_from_storyboard_markdown(graph, updates["approved_storyboard"])
    if brief and ("approved_brief" in updates or "script_analysis" in updates):
        synchronize_graph_style_from_brief(graph, brief)
    return [key for key in _STORY_EDIT_KEYS if key in updates]


async def apply_storyboard_edit(graph: DesignerExecutionGraph, edit: str, *, delegate: str = "") -> bool:
    """Revise only the approved storyboard (a storyboard-node prompt edit)."""
    from jiuwenswarm.server.runtime.designer.handlers.text_nodes import (
        sync_shot_nodes_from_storyboard_markdown,
    )

    meta = dict(_metadata(graph))
    storyboard = str(meta.get("approved_storyboard") or "").strip()
    if not storyboard:
        return False
    brief = str(meta.get("approved_brief") or "").strip()
    analysis = dict(meta.get("script_analysis") or {})
    revised = await revise_storyboard(storyboard, edit, brief, delegate=delegate, analysis=analysis)
    if analysis:
        meta["script_analysis"] = analysis
    graph["metadata"] = {**meta, "approved_storyboard": revised}
    _clear_pending_edits(graph, {NODE_ROLE_STORYBOARD})
    sync_shot_nodes_from_storyboard_markdown(graph, revised)
    if brief:
        from jiuwenswarm.server.runtime.designer.media_model_playbook import synchronize_graph_style_from_brief

        synchronize_graph_style_from_brief(graph, brief)
    return True


__all__ = [
    "apply_story_edit",
    "apply_storyboard_edit",
    "has_approved_story",
    "mark_clip_prompt_edits",
    "mark_story_prompt_edits",
    "revise_brief",
    "revise_cast",
    "revise_storyboard",
]
