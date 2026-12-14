# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Text intermediate handlers: brief, storyboard (includes camera script)."""

from __future__ import annotations

import re
from typing import Any, TypedDict

from jiuwenswarm.common.schema.designer_graph import (
    NODE_ROLE_CLIP,
    NODE_TYPE_TABLE,
    NODE_TYPE_TEXT,
    DesignerGraphNode,
    node_config,
    node_pipeline,
)
from jiuwenswarm.server.runtime.designer.handlers.common import (
    file_output_ref,
    graph_prompt,
    write_workspace_text,
)
from jiuwenswarm.server.runtime.designer.subagent import complete_designer_node_text
from jiuwenswarm.server.runtime.designer.handlers.types import NodeExecutionContext, NodeResult

_BRIEF_INSTRUCTION = """Turn the request below into an executable short-film Brief.
Write English Markdown with these sections:
- User prompt (verbatim intent)
- Logline
- Visual style (REQUIRED: preserve the user's requested medium and rendering details verbatim;
  if no style can be inferred, write "cartoonish animation — flat shapes, soft rendering,
  rounded forms")
- Creative concept (specific interpretation and promise; fill unspecified details creatively)
- Narrative / content arc (setup or hook → development/turn → payoff or CTA)
- Timed shot plan spanning the full requested duration; every shot adds new content, no filler or repetition
- Script / speech plan (speaker + timing + exact concise dialogue or voiceover; speech is the default; visual-only only when the user asked for mime, a silent film, or no dialogue)
- Cast (identity locks — face, hair, body, FULL costume for EACH on-screen person, including unnamed groups that share one look; never concatenate; list them on every shot where they are visible)
- Setting / scene geography, lighting, landmarks, opening blocking (who sits/stands where)
- Language / speech lock (film language; exact lines if the user gave them)
- Consistency gates: character consistency, scene consistency, shot consistency, camera views covering every shot
- Shot-view coverage list (distinct cameras/angles needed)
- Duration target and per-shot timing budget
- Audio policy (speech vs music)
- Production specs (style, axis, occupancy, clothing) — copy locks, do not drop them
- What to avoid
Preserve every on-screen person, including unnamed groups that share one look, and every shot from the user prompt in FULL DETAIL. Output Markdown only.
Explicit user facts and constraints are authoritative. For a sparse request, develop a coherent
story, celebration, advertisement, or other fitting concept rather than stretching one premise.

Request:
"""

STORYBOARD_COLUMNS: tuple[tuple[str, str], ...] = (
    ("shot_no", "Shot"),
    ("timeline", "Timeline"),
    ("camera", "Camera"),
    ("move", "Move"),
    ("on_screen", "On screen"),
    ("character_action", "Character action"),
    ("speech", "Speech"),
)

_TABLE_SEP_CELL = re.compile(r"^:?-{3,}:?$")


class StoryboardShot(TypedDict):
    shot_no: str
    timeline: str
    camera: str
    move: str
    on_screen: str
    character_action: str
    speech: str


_FIELD_BY_HEADER: dict[str, str] = {
    header.casefold(): field for field, header in STORYBOARD_COLUMNS
}


def _split_markdown_row(line: str) -> list[str]:
    text = line.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|"):
        text = text[:-1]
    return [cell.strip() for cell in text.split("|")]


def _empty_shot() -> StoryboardShot:
    return {
        "shot_no": "",
        "timeline": "",
        "camera": "",
        "move": "",
        "on_screen": "",
        "character_action": "",
        "speech": "",
    }


def _header_field_map(cells: list[str]) -> dict[int, str] | None:
    mapping = {
        index: _FIELD_BY_HEADER[cell.casefold()]
        for index, cell in enumerate(cells)
        if cell.casefold() in _FIELD_BY_HEADER
    }
    return mapping if "shot_no" in mapping.values() else None


def parse_storyboard_shots(text: str) -> list[StoryboardShot]:
    """Read shot rows from the storyboard's Markdown table."""
    shots: list[StoryboardShot] = []
    field_map: dict[int, str] | None = None
    for line in (text or "").splitlines():
        if "|" not in line:
            if field_map is not None:
                break
            continue
        cells = _split_markdown_row(line)
        if field_map is None:
            field_map = _header_field_map(cells)
            continue
        if all(_TABLE_SEP_CELL.match(cell) for cell in cells if cell):
            continue
        shot = _empty_shot()
        for index, field in field_map.items():
            if index < len(cells):
                shot[field] = cells[index]
        if not shot["shot_no"]:
            shot["shot_no"] = str(len(shots) + 1)
        shots.append(shot)
    return shots


def _table_cell(value: Any) -> str:
    return " ".join(str(value or "").replace("|", "/").split())


def _table_header() -> list[str]:
    return [
        "| " + " | ".join(header for _, header in STORYBOARD_COLUMNS) + " |",
        "| " + " | ".join("---" for _ in STORYBOARD_COLUMNS) + " |",
    ]


def render_storyboard_shots(shots: list[StoryboardShot]) -> str:
    """Render parsed storyboard rows back into the canonical table."""
    lines = _table_header()
    for shot in shots:
        lines.append("| " + " | ".join(_table_cell(shot[field]) for field, _ in STORYBOARD_COLUMNS) + " |")
    return "\n".join(lines) + "\n"


def _cast_names(ids: Any, id_to_name: dict[str, str]) -> list[str]:
    if not isinstance(ids, list):
        return []
    return [id_to_name.get(str(cid), str(cid)) for cid in ids if str(cid).strip()]


def render_storyboard_table(
    shots: list[dict[str, Any]],
    characters: list[dict[str, Any]],
    content_language: str = "",
) -> str:
    """Render structured shots as the storyboard's only content: one Markdown table.

    Column headers stay canonical English: the canvas parses them and localizes
    the display itself. Cell text is the authored content language.
    """
    zh = content_language == "zh"
    doing_label = "动作：" if zh else "Doing: "
    pair_sep = "；" if zh else "; "
    id_to_name = {
        str(c.get("id")): str(c.get("name") or c.get("id"))
        for c in characters
        if isinstance(c, dict) and c.get("id")
    }
    lines = _table_header()
    for position, shot in enumerate((s for s in shots if isinstance(s, dict)), start=1):
        on_screen = _cast_names(
            shot.get("on_screen") if isinstance(shot.get("on_screen"), list) else
            shot.get("visible_cast_ids") or shot.get("character_ids"),
            id_to_name,
        )
        action = str(shot.get("action") or shot.get("clip_prompt") or "").strip()
        cast_actions = shot.get("cast_actions") if isinstance(shot.get("cast_actions"), dict) else {}
        name_sep = "：" if zh else ": "
        doing = pair_sep.join(
            f"{id_to_name.get(str(cid), str(cid))}{name_sep}{act}"
            for cid, act in cast_actions.items()
            if str(act).strip()
        )
        if doing:
            action = f"{action} {doing_label}{doing}".strip()
        by_char = (
            shot.get("speech_by_character")
            if isinstance(shot.get("speech_by_character"), dict)
            else {}
        )
        speech = pair_sep.join(
            f"{id_to_name.get(str(cid), str(cid))}{name_sep}{line}"
            for cid, line in by_char.items()
            if str(line).strip()
        ) or str(shot.get("speech_line") or "").strip()
        row = {
            "shot_no": shot.get("clip_index") or position,
            "timeline": shot.get("timeline"),
            "camera": shot.get("camera"),
            "move": shot.get("move") or shot.get("camera_move"),
            "on_screen": ", ".join(on_screen),
            "character_action": action,
            "speech": speech,
        }
        lines.append(
            "| " + " | ".join(_table_cell(row.get(field)) for field, _ in STORYBOARD_COLUMNS) + " |"
        )
    return "\n".join(lines) + "\n"


def sync_shot_nodes_from_storyboard_markdown(
    graph: dict[str, Any],
    markdown: str,
    *,
    refresh_drafts: bool = True,
) -> list[str]:
    """Propagate each approved row to its plan and clip, preserving toolbar overrides."""
    from ..orchestration import _set_visible_cast
    from ..pipeline.source_requirements import cast_name_index, source_cast_contract
    from ..pipeline.video_prompt_practice import clip_scene_label, resolve_user_origin_prompt, shot_brief_prompt

    shots = parse_storyboard_shots(markdown or "")
    if not shots:
        return []
    meta = graph.setdefault("metadata", {})
    analysis = meta.setdefault("script_analysis", {})
    names = cast_name_index(analysis)
    display = {ch["id"]: ch.get("name") or ch["id"] for ch in analysis.get("characters") or [] if ch.get("id")}
    fields = next((set(mapping.values()) for line in markdown.splitlines()
                   if (mapping := _header_field_map(_split_markdown_row(line)))), set())
    plans = {int(row.get("clip_index") or i): row for i, row in enumerate(analysis.get("clips") or [], 1)
             if isinstance(row, dict)}
    nodes = graph.get("nodes") or []
    clips = {int(node_config(n).get("clip_index") or 0): n for n in nodes if node_pipeline(n) == NODE_ROLE_CLIP}
    notes = []
    sheet_by_id = {cid: n["id"] for n in nodes if node_pipeline(n) == "character"
                   and not node_config(n).get("combined_cast") for cid in node_config(n).get("character_ids", [])}
    for pos, shot in enumerate(shots, 1):
        idx = int(shot["shot_no"]) if shot["shot_no"].isdecimal() else pos
        plan = plans.setdefault(idx, {"clip_index": idx})
        node = clips.get(idx)
        cfg = node_config(node) if node else {}
        changed = False
        for field, key in (("timeline", "timeline"), ("camera", "camera"), ("move", "move"),
                           ("character_action", "action"), ("speech", "speech_line")):
            if field not in fields:
                continue
            value = shot[field].strip()
            plan_value = value
            if field == "character_action":
                split = re.split(r"(?:\s+|^)(?:Doing: |动作：)", value, maxsplit=1)
                plan_value = split[0]
                if len(split) == 2:
                    acts = _named_storyboard_values(split[1], names)
                    if acts:
                        plan["cast_actions"] = acts
                    else:
                        plan_value = value
                        plan.pop("cast_actions", None)
                else:
                    plan.pop("cast_actions", None)
                cfg["cast_actions"] = dict(plan.get("cast_actions") or {})
                if plan_value != plan.get("action") and plan.get("action"):
                    for target in (plan, cfg):
                        for stale in ("start_state", "end_state", "state_beats", "opening_prop_owners",
                                      "closing_prop_owners", "opening_prop_hands", "closing_prop_hands",
                                      "irreversible", "pose_holds", "seat_anchors"):
                            target.pop(stale, None)
                if plan_value != plan.get("action"):
                    for target in (plan, cfg):
                        for alias in ("clip_prompt", "motion_detail", "character_action"):
                            if alias in target:
                                target[alias] = value
            if field == "speech":
                speakers = _named_storyboard_values(value, names)
                if speakers:
                    plan_value = " ".join(speakers.values())
                elif value and value == plan.get("speech_line"):
                    speakers = dict(plan.get("speech_by_character") or {})
                for target in (plan, cfg):
                    target["speech_by_character"] = dict(speakers)
                value = plan_value
            if field == "camera" and plan.get("camera") and value != plan["camera"]:
                for target in (plan, cfg):
                    blocking = target.get("blocking")
                    if isinstance(blocking, dict):
                        fixed = [{k: v for k, v in point.items() if k != "zone"}
                                 for point in blocking.get("positions") or []
                                 if isinstance(point, dict) and point.get("world_side")]
                        if fixed:
                            target["blocking"] = {"positions": fixed}
                        else:
                            target.pop("blocking", None)
                    for stale in ("screen_axis", "screen_positions", "positioning_lock"):
                        target.pop(stale, None)
            if field == "camera" and value and plan.get("camera") != value and plan.get("camera_rig"):
                from ..media_model_playbook import camera_rig_for_index

                rig = camera_rig_for_index(idx, value)
                for target in (plan, cfg):
                    target["camera_rig"] = dict(rig)
                    target["facing"] = rig.get("facing", "")
            if field == "move":
                for target in (plan, cfg):
                    if isinstance(target.get("camera_rig"), dict):
                        target["camera_rig"] = {**target["camera_rig"], "move": value}
                plan["camera_move"] = cfg["camera_move"] = value
            cfg_key = "clip_action" if key == "action" else key
            changed |= str(cfg.get(cfg_key) or "") != str(plan_value)
            plan[key] = plan_value
            cfg[cfg_key] = plan_value
        if "on_screen" in fields and names:
            cast_cell = re.sub(r"[（(][^()（）]*[）)]", "", shot["on_screen"])
            labels = [n.strip().casefold() for n in re.split("[,，、]", cast_cell) if n.strip()]
            if labels in (["—"], ["-"], ["none"], ["无"]):
                labels = []
            # An occupancy annotation such as Ada (Maya: sleeve only) is not a second full-body actor.
            prior_ids = plan.get("on_screen") or []
            if labels == [str(display.get(cid, cid)).casefold() for cid in prior_ids]:
                resolved_ids = list(prior_ids)
            else:
                resolved_ids = [names[label] for label in labels if label in names]
            if len(resolved_ids) != len(labels):
                plan["unresolved_storyboard_cast"] = [label for label in labels if label not in names]
            else:
                plan.pop("unresolved_storyboard_cast", None)
                cfg.pop("unresolved_storyboard_cast", None)
                selected, partial = source_cast_contract(analysis, idx, shot_config=plan)
                visible = [cid for cid in resolved_ids if cid not in partial]
                sheet_ids = selected if selected is not None else [*visible, *sorted(partial)]
                spec_nodes = [sheet_by_id[cid] for cid in sheet_ids if cid in sheet_by_id]
                cast_differs = plan.get("on_screen") != visible or (node and cfg.get("on_screen") != visible)
                refs_differ = selected is not None and node and spec_nodes != cfg.get("character_node_ids", [])
                if cast_differs or refs_differ or (partial - set((cfg.get("occupancy") or {}).get("partial", []))):
                    changed = True
                    for target in (plan, cfg):
                        _set_visible_cast(target, visible)
                        if partial:
                            from ..pipeline.clip_story_state import mark_partial_cast

                            mark_partial_cast(target, partial)
                    cfg["cast_names"] = [display[cid] for cid in visible]
                    if sheet_by_id:
                        cfg["character_node_ids"] = spec_nodes
                        cfg["identity_refs"] = {**(cfg.get("identity_refs") or {}),
                                                "character_ids": sheet_ids,
                                                "character_node_ids": list(cfg["character_node_ids"])}
                        if "identity_ref_ids" in cfg:
                            cfg["identity_ref_ids"] = sheet_ids
        revised = plan.pop("revised_storyboard_state", None)
        if revised:
            plan.update(revised)
            plan.pop("beats_from_source", None)
            for state in ("opening_prop_owners", "closing_prop_owners"):
                plan.pop(state, None)
        if node:
            if refresh_drafts and changed and cfg.get("clip_action") and not resolve_user_origin_prompt(cfg):
                seed = shot_brief_prompt(idx, camera=cfg.get("camera", ""), action=cfg["clip_action"],
                                         scene=clip_scene_label(cfg))
                cfg.pop("agent_draft_prompt", None)
                cfg["prompt"] = seed
                cfg["generate"] = {**(cfg.get("generate") or {}), "prompt": seed}
            node["config"] = cfg
            notes.append(f"{node.get('id')}: synced from storyboard shot {idx}")
    analysis["clips"] = [plans[i] for i in sorted(plans)]
    for n in nodes:
        if node_pipeline(n) == "storyboard":
            n["config"] = {**node_config(n), "planned_shots": analysis["clips"]}
    from ..pipeline.storyboard_inputs import reconcile_storyboard_inputs

    notes.extend(reconcile_storyboard_inputs(graph))
    return notes


def _named_storyboard_values(value: str, names: dict[str, str]) -> dict[str, str]:
    pairs = {}
    for item in re.split(r"[;；]\s*(?=[^;；:：]+[:：])", value):
        match = re.match(r"([^:：]+)[:：]\s*(.+)", item)
        if not match or match[1].strip().casefold() not in names:
            return {}
        pairs[names[match[1].strip().casefold()]] = match[2]
    return pairs


_LOGLINE_RE = re.compile(
    r"(?im)^(?:[-*]\s*)?(?:\*\*)?logline(?:\*\*)?\s*:\s*(.+)$",
)


def brief_logline(brief: str) -> str:
    text = brief or ""
    match = _LOGLINE_RE.search(text)
    if match:
        return match.group(1).strip().strip("*").strip()
    match = re.search(r"(?i)\*\*logline:\*\*\s*(.+)", text)
    if match:
        return match.group(1).strip()
    return ""


def brief_story_focus(prompt: str) -> str:
    text = (prompt or "").strip()
    text = re.sub(
        r"^(?:generate|create|make|please\s+(?:make|create))\s+"
        r"(?:a\s+)?(?:\d{3,4}p\s+)?(?:video|film|clip|short)?"
        r"(?:\s+in\s+\d+\s+seconds?)?"
        r"(?:\s*,\s*(?:at least\s+)?(?:two|2)\s+cams?)?"
        r"[,:]?\s*",
        "",
        text,
        flags=re.I,
    )
    return text.strip(" ,.")


def _stamp_bible_on_text(text: str, ctx: NodeExecutionContext) -> str:
    try:
        from jiuwenswarm.server.runtime.designer.pipeline.production_specs import (
            append_specs_to_markdown,
            build_production_specs,
        )

        meta = ctx.graph.get("metadata") if isinstance(ctx.graph.get("metadata"), dict) else {}
        bible = str(meta.get("production_specs") or "").strip()
        if not bible:
            analysis = meta.get("script_analysis") if isinstance(meta.get("script_analysis"), dict) else {}
            bible = build_production_specs(
                analysis,
                user_prompt=str(ctx.graph.get("description") or ""),
            )
        return append_specs_to_markdown(text, bible)
    except Exception:  # noqa: BLE001
        return text


def _sync_style_authority(text: str, ctx: NodeExecutionContext) -> None:
    from jiuwenswarm.server.runtime.designer.media_model_playbook import (
        synchronize_graph_style_from_brief,
    )

    synchronize_graph_style_from_brief(ctx.graph, text)


def _audio_plan_instruction(plan: dict[str, Any]) -> str:
    """Tell the brief author the three audio dimensions, and what is unsupported.

    Every line follows the plan instead of assuming speech and diegetic sound: a
    silent or mime request sets ``speech.include``/``sfx.include`` to false, and
    telling the author to promise dialogue would contradict that request.
    """
    music = plan.get("music") if isinstance(plan.get("music"), dict) else {}
    speech = plan.get("speech") if isinstance(plan.get("speech"), dict) else {}
    sfx = plan.get("sfx") if isinstance(plan.get("sfx"), dict) else {}
    lines = ["Audio plan (authoritative: do not promise anything else):"]
    speech_off = speech.get("include") is False or str(speech.get("kind") or "") == "none"
    if speech_off:
        lines.append("- Speech: none - no dialogue, no narration, no voice-over.")
    else:
        lines.append("- Speech: narration / dialogue in the locked language.")
    if sfx.get("include") is False:
        lines.append("- Diegetic sound: none - no room tone, no effects, no ambience.")
    else:
        lines.append("- Diegetic sound: room tone and action sound only.")
    if music.get("requested") and music.get("supported"):
        lines.append("- Music: one film-level score, mixed after the clips are joined.")
    elif music.get("requested"):
        lines.append(
            "- Music: NOT SUPPORTED in this build; say so explicitly in the brief's "
            "Audio section, the film carries no score."
        )
    else:
        lines.append("- Music: none.")
    return "\n".join(lines) + "\n"


class BriefNodeHandler:
    async def execute(self, node: DesignerGraphNode, ctx: NodeExecutionContext) -> NodeResult:
        cfg = node_config(node)
        meta = ctx.graph.get("metadata") if isinstance(ctx.graph.get("metadata"), dict) else {}
        approved = str(meta.get("approved_brief") or "").strip()
        if approved:
            edit = str(cfg.get("user_edit_prompt") or "").strip()
            if edit:
                from jiuwenswarm.server.runtime.designer.story_edit import apply_story_edit

                await apply_story_edit(ctx.graph, edit, delegate=str(cfg.get("delegate") or ""))
                approved = str(ctx.graph["metadata"].get("approved_brief") or "").strip()
            _sync_style_authority(approved, ctx)
            text = _stamp_bible_on_text(approved, ctx)
            path = write_workspace_text(f"designer_brief_{ctx.run_id}_{ctx.node_id}", text)
            return NodeResult(
                output_ref=file_output_ref(path, kind=NODE_TYPE_TEXT, mime_type="text/markdown"),
                message="brief written (director)",
            )
        source = graph_prompt(ctx.graph, node)
        skill = str(cfg.get("skill_excerpt") or "")
        meta_now = ctx.graph.get("metadata") if isinstance(ctx.graph.get("metadata"), dict) else {}
        audio_plan = meta_now.get("audio_plan") if isinstance(meta_now.get("audio_plan"), dict) else {}
        audio = meta_now.get("audio_intent") or {}
        instruction = _BRIEF_INSTRUCTION
        if skill:
            instruction = skill[:2500] + "\n\n" + instruction
        if audio_plan:
            instruction += "\n" + _audio_plan_instruction(audio_plan)
        elif audio:
            instruction += f"\nAudio policy: {audio}\n"
        text = await complete_designer_node_text(
            instruction + source,
            delegate=str(cfg.get("delegate") or ""),
        )
        if not str(text or "").strip():
            raise RuntimeError("Chat model did not return a usable brief.")
        from jiuwenswarm.server.runtime.designer.media_model_playbook import (
            ensure_audio_statement,
        )

        text = ensure_audio_statement(text, audio_plan)
        _sync_style_authority(text, ctx)
        text = _stamp_bible_on_text(text, ctx)
        path = write_workspace_text(f"designer_brief_{ctx.run_id}_{ctx.node_id}", text)
        return NodeResult(
            output_ref=file_output_ref(path, kind=NODE_TYPE_TEXT, mime_type="text/markdown"),
            message="brief written",
        )


class StoryboardNodeHandler:
    async def execute(self, node: DesignerGraphNode, ctx: NodeExecutionContext) -> NodeResult:
        meta = ctx.graph.get("metadata") if isinstance(ctx.graph.get("metadata"), dict) else {}
        text = str(meta.get("approved_storyboard") or "").strip()
        cfg = node_config(node)
        edit = str(cfg.get("user_edit_prompt") or "").strip()
        if text and edit:
            from jiuwenswarm.server.runtime.designer.story_edit import apply_storyboard_edit

            await apply_storyboard_edit(ctx.graph, edit, delegate=str(cfg.get("delegate") or ""))
            text = str(ctx.graph["metadata"].get("approved_storyboard") or "").strip()
        if not text:
            planned = node_config(node).get("planned_shots")
            if not isinstance(planned, list) or not planned:
                raise RuntimeError(
                    "Storyboard has no planned shots because this graph was not built "
                    "by the Director chain; rebuild the graph."
                )
            analysis = meta.get("script_analysis") if isinstance(meta.get("script_analysis"), dict) else {}
            characters = [c for c in (analysis.get("characters") or []) if isinstance(c, dict)]
            from jiuwenswarm.server.runtime.designer.pipeline.content_language import (
                current_content_language,
            )

            text = render_storyboard_table(planned, characters, current_content_language())
        sync_shot_nodes_from_storyboard_markdown(ctx.graph, text)
        path = write_workspace_text(f"designer_storyboard_{ctx.run_id}_{ctx.node_id}", text)
        return NodeResult(
            output_ref=file_output_ref(path, kind=NODE_TYPE_TABLE, mime_type="text/markdown"),
            message="storyboard table written",
        )
