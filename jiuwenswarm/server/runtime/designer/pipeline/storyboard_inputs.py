# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Resolve production inputs from storyboard rows before graph scheduling."""

from copy import deepcopy

from jiuwenswarm.common.schema.designer_graph import isolate_storyboard_clips, node_pipeline, normalize_node

from .clip_story_state import mark_partial_cast, on_screen_ids
from .source_requirements import delivery_facts, resolved_source_record, source_cast_contract
from .storyboard_clip_state import ensure_clip_start_end_states, stamp_shot_states_on_clip_cfg


def reconcile_storyboard_inputs(graph: dict) -> list[str]:
    from ..smart_graph import _plan_cast_sheets, character_sheet_node
    from .axis_locks import format_axis_clause, project_shot_axis
    from .clip_staging_lock import enrich_clip_staging
    from .content_language import current_content_language

    isolate_storyboard_clips(graph)
    nodes = graph.get("nodes") or []
    analysis = (graph.get("metadata") or {}).get("script_analysis") or {}
    from ..audio_locks import apply_default_speech_policy, prompt_declines_music, stamp_track_policy

    meta = graph.get("metadata") or {}
    audio = analysis.get("audio") or meta.get("audio_intent") or {}
    source = (analysis.get("source_requirements") or {}).get("source") or ""
    if source and audio and prompt_declines_music(source):
        audio = apply_default_speech_policy(audio, source)
        analysis.update(audio=audio, bgm_lock={})
        meta.update(audio_intent={**(meta.get("audio_intent") or {}), **audio}, bgm_lock={})
    people = {c["id"]: c for c in analysis.get("characters") or [] if isinstance(c, dict) and c.get("id")}
    record = resolved_source_record(analysis)
    authored_rows = []
    for pos, raw in enumerate(analysis.get("clips") or [], 1):
        if not isinstance(raw, dict):
            continue
        row = dict(raw)
        index = int(row.get("clip_index") or pos)
        # Legacy boards only stored the timed action in prose. Recover ordered beats
        # when multiple shot-specific action facts occur verbatim in that same row.
        closing_state = row.get("end_state")
        has_closing_pose = isinstance(closing_state, dict) and closing_state.get("pose")
        if row.get("beats_from_source") or (not row.get("state_beats") and not has_closing_pose
                                            and not row.get("irreversible")):
            action = str(row.get("action") or "")
            facts = delivery_facts(analysis, index, row)
            phrases = {f["value"] for f in facts if f["property"] == "action"
                       and f.get("first_shot") == index and f.get("value") in action}
            if len(phrases) > 1:
                ordered = sorted(phrases, key=action.index)
                row["state_beats"] = [{"action": phrase} for phrase in ordered]
                if any(f.get("value") == ordered[-1]
                       and str(f.get("clause") or "").rstrip(" .!?。！？").endswith(ordered[-1])
                       for f in facts):
                    row["state_beats"][-1]["pose"] = ordered[-1]
                row["beats_from_source"] = True
            elif row.pop("beats_from_source", False):
                for key in ("state_beats", "irreversible", "end_state"):
                    row.pop(key, None)
        authored_rows.append(row)
    rows = ensure_clip_start_end_states(authored_rows, movable_props=analysis.get("movable_props"))
    if rows:
        for pos, row in enumerate(rows, 1):
            project_shot_axis(row)
            _, partial = source_cast_contract(analysis, int(row.get("clip_index") or pos), shot_config=row)
            partial.update(cid for cid, state in (row.get("cast_states") or {}).items()
                           if isinstance(state, dict) and state.get("visible_parts") and state.get("excluded_parts"))
            if partial:
                mark_partial_cast(row, partial)
                for field in ("on_screen", "character_ids"):
                    if field in row:
                        row[field] = [cid for cid in row[field] if cid not in partial]
            row["source_requirements"] = delivery_facts(analysis, int(row.get("clip_index") or pos), row)
        analysis["clips"] = rows
    by_index = {int(row.get("clip_index") or i): row for i, row in enumerate(rows, 1)}
    sheets = {}
    node_ids = {n["id"] for n in nodes}
    brief = next((n["id"] for n in nodes if node_pipeline(n) == "brief"), None)
    storyboard = next((n for n in nodes if node_pipeline(n) == "storyboard"), None)
    if brief and record.get("facts"):
        brief_node = next(n for n in nodes if n["id"] == brief)
        brief_node.setdefault("config", {})["source_requirements"] = record["facts"]
    if storyboard and rows:
        storyboard.setdefault("config", {})["planned_shots"] = rows
    for node in nodes:
        cfg = node.get("config") or {}
        if node_pipeline(node) == "character" and not cfg.get("combined_cast"):
            for cid in cfg.get("character_ids") or []:
                sheets.setdefault(cid, []).append(node["id"])
    edges = graph.setdefault("edges", [])
    pairs = {(e["source"], e["target"]) for e in edges}
    notes = []

    def connect(parent, child):
        if (parent, child) not in pairs:
            edges.append({"id": f"e_{parent}_{child}", "source": parent, "target": child, "kind": "data"})
            pairs.add((parent, child))
            notes.append(f"{child}: connected {parent}")

    for clip in list(nodes):
        if node_pipeline(clip) != "clip":
            continue
        cfg = clip.setdefault("config", {})
        index = int(cfg.get("clip_index") or 1)
        row = by_index.get(index)
        if row:
            for field in ("start_state", "end_state", "seat_anchors", "pose_holds", "already_done",
                          "state_beats", "blocking", "screen_positions", "screen_axis", "forbidden_speech",
                          "speech_line", "speech_by_character", "irreversible", "exiting_character_ids",
                          "do_not_replay", "wardrobe_changes", "cast_states", "cast_actions"):
                cfg.pop(field, None)
            for field in ("camera", "speech_line", "speech_by_character", "on_screen", "offscreen",
                          "character_ids", "occupancy", "state_beats", "blocking", "screen_positions", "screen_axis",
                          "cast_actions", "setting_id", "timeline", "cast_states", "already_done"):
                if field in row:
                    cfg[field] = deepcopy(row[field])
            if "action" in row:
                cfg["clip_action"] = row["action"]
            cfg.update(stamp_shot_states_on_clip_cfg(cfg, shot=row))
            if row.get("beats_from_source") or row.get("state_beats"):
                cfg["irreversible"] = row.get("irreversible", "")
            cfg["axis_clause"] = format_axis_clause(row, analysis)
            cfg.update(enrich_clip_staging(row, list(people.values())))
            from .source_requirements import shot_overrides

            cfg["wardrobe_overrides"] = shot_overrides(analysis, cfg)
            # A shorter outfit description is not evidence of a change.
            cfg["wardrobe_changes"] = [f"{people.get(cid, {}).get('name') or cid} now wears {value}"
                                       for cid, value in cfg["wardrobe_overrides"].items()]
            cfg["source_requirements"] = row["source_requirements"]
            if row.get("unresolved_storyboard_cast"):
                cfg["unresolved_storyboard_cast"] = list(row["unresolved_storyboard_cast"])
            else:
                cfg.pop("unresolved_storyboard_cast", None)
            if storyboard:
                connect(storyboard["id"], clip["id"])
        stamp_track_policy(cfg, audio)
        authority = row or cfg
        selected, partial = source_cast_contract(analysis, index, shot_config=authority)
        has_cast = any(k in authority for k in ("on_screen", "character_ids", "occupancy"))
        if selected is None and not has_cast and not partial:
            continue
        ids = selected if selected is not None else list(dict.fromkeys([*on_screen_ids(authority), *sorted(partial)]))
        for cid in ids:
            if cid in sheets or cid not in people:
                continue
            lang = current_content_language()
            planned, _, _ = _plan_cast_sheets([dict(people[cid])], [], content_language=lang)
            number = 1
            while f"n_character_{number}" in node_ids:
                number += 1
            nid = f"n_character_{number}"
            sheet = character_sheet_node({**planned[0], "node_id": nid}, number, analysis.get("style_lock") or {}, lang)
            sheet["config"].update(pipeline="character", inputs=[brief] if brief else [])
            nodes.append(normalize_node(sheet))
            node_ids.add(nid)
            sheets[cid] = [nid]
            if brief:
                connect(brief, nid)
        connected = [e["source"] for e in edges if e["target"] == clip["id"]]
        preferred = [*(cfg.get("attachment_node_order") or []), *(cfg.get("character_node_ids") or []), *connected]
        wanted = []
        for cid in ids:
            candidates = sheets.get(cid) or []
            if candidates:
                wanted.append(next((nid for nid in preferred if nid in candidates), candidates[0]))
        wanted = list(dict.fromkeys(wanted))
        unwanted = {nid for options in sheets.values() for nid in options} - set(wanted)
        edges[:] = [e for e in edges if e["target"] != clip["id"] or e["source"] not in unwanted]
        cfg["inputs"] = list(dict.fromkeys([*(n for n in cfg.get("inputs") or [] if n not in unwanted), *wanted]))
        order = cfg.get("attachment_node_order")
        if isinstance(order, list) and len(order) == len(set(order)):
            cfg["attachment_node_order"] = [nid for nid in order if nid in wanted] + [
                nid for nid in wanted if nid not in order]
        cfg["character_node_ids"] = wanted
        cfg["identity_refs"] = {**(cfg.get("identity_refs") or {}), "character_ids": ids, "character_node_ids": wanted}
        for nid in wanted:
            connect(nid, clip["id"])
    return notes
