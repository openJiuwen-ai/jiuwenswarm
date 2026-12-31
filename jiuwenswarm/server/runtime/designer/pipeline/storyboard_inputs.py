# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Resolve production inputs from storyboard rows before graph scheduling."""

from copy import deepcopy

from jiuwenswarm.common.schema.designer_graph import (
    is_comfyui_node, node_agent_template, node_pipeline, node_uses_agent_runtime, normalize_node,
)

from jiuwenswarm.server.runtime.designer.pipeline.clip_story_state import mark_partial_cast, on_screen_ids
from jiuwenswarm.server.runtime.designer.pipeline.clip_scope import localize_beat_times
from jiuwenswarm.server.runtime.designer.pipeline.handoff_staging import resolve_marks
from jiuwenswarm.server.runtime.designer.pipeline.source_requirements import delivery_facts, resolved_source_record, source_cast_contract
from jiuwenswarm.server.runtime.designer.pipeline.storyboard_clip_state import (
    ensure_clip_start_end_states, mark_beat_partials, stamp_shot_states_on_clip_cfg,
)


def is_video_agent(node: dict) -> bool:
    """Include custom video workers, keeping uploaded media and the composer separate."""
    cfg = node.get("config") or {}
    if cfg.get("interaction_mode") == "upload" or node_pipeline(node) == "compose" or is_comfyui_node(node):
        return False
    return (node_pipeline(node) == "clip" or str(node.get("id") or "").startswith("n_clip")
            or (node.get("type") == "video" and node_uses_agent_runtime(node) and node_agent_template(node) != "compose"))


def _restore_authored_blocking(packet: dict, index: int | str | None, graph: dict) -> None:
    """Older agents merged prior poses, exits and seats into otherwise local fields."""
    if "previous_clip_finished_events" not in packet and "previous_clip_clip_index" not in packet:
        return
    analysis = (graph.get("metadata") or {}).get("script_analysis") or {}
    rows = analysis.get("clips") or []
    row = next((r for i, r in enumerate(rows, 1) if isinstance(r, dict)
                and str(r.get("clip_index", i)) == str(index)), {})
    fields = ["seat_anchors", "pose_holds", "crowd_state"]
    if packet.get("exited_ids"):
        fields.extend(("exited_ids", "occupancy", "offscreen"))
    for key in fields:
        packet.pop(key, None)
        if key in row:
            packet[key] = deepcopy(row[key])
    if "on_screen" in row:
        packet["on_screen"] = deepcopy(row["on_screen"])


def isolate_generated_clips(graph: dict, run: dict | None = None) -> None:
    """Remove legacy scheduling, media, and configuration paths between shots."""
    nodes = graph.get("nodes") or []
    clips = {n["id"] for n in nodes if is_video_agent(n)}
    if not clips:
        return
    for key in ("clip_wan_prompt_log", "setting_seat_map"):
        (graph.get("metadata") or {}).pop(key, None)
    children: dict[str, set[str]] = {}
    for edge in graph.get("edges") or []:
        children.setdefault(edge["source"], set()).add(edge["target"])
    for node in nodes:
        for parent in (node.get("config") or {}).get("inputs") or []:
            children.setdefault(parent, set()).add(node["id"])
    assets = {n["id"] for n in nodes if node_pipeline(n) in {"brief", "storyboard", "character", "scene"}}
    derived = clips | {n["id"] for n in nodes if node_pipeline(n) == "compose"}
    pending = list(derived)
    while pending:
        for child in children.get(pending.pop(), ()):
            if child not in derived and child not in assets:
                derived.add(child)
                pending.append(child)
    # Old reference plans can contain a file path without an accompanying edge.
    # Match recorded output URIs and their local path spelling without reading media.
    from urllib.request import url2pathname
    from os.path import normcase, normpath

    def media_key(value):
        raw = str(value or "")
        if raw.startswith("file://"):
            raw = url2pathname(raw[7:])
        return normcase(normpath(raw)) if raw else ""

    states = (run or {}).get("node_states") or {}
    derived_media = set()
    for node in nodes:
        if node["id"] not in derived:
            continue
        history = (node.get("config") or {}).get("superseded_media") or {}
        for item in (node, states.get(node["id"]) or {}, *history.values()):
            if not isinstance(item, dict):
                continue
            for ref in (item.get("output_ref"), *(item.get("output_refs") or [])):
                if isinstance(ref, dict):
                    derived_media.add(media_key(ref.get("uri") or ref.get("path")))
                    derived_media.update(media_key(uri) for uri in ref.get("extra_uris") or [])
    derived_media.discard("")
    # Production inputs themselves must also be independent. Otherwise repairing
    # a required card edge could silently reconnect a clip through that card.
    independent = clips | assets
    graph["edges"] = [
        edge for edge in graph.get("edges") or []
        if edge["target"] not in independent or edge["source"] not in derived
    ]
    for node in nodes:
        if node["id"] not in independent:
            continue
        cfg = node.setdefault("config", {})
        packets = [cfg]
        for field in ("identity_refs", "generate", "regenerate_packet"):
            packet = cfg.get(field)
            if not isinstance(packet, dict):
                continue
            if field == "regenerate_packet" and (
                packet.get("node_id") not in (None, "", node["id"])
                or any(isinstance(p, dict) and p.get("node_id") in derived for p in packet.get("upstream") or [])
            ):
                cfg.pop(field)
                continue
            packets.append(packet)
        for packet in packets:
            for field in ("inputs", "attachment_node_order", "character_node_ids", "reference_images"):
                if isinstance(packet.get(field), list):
                    packet[field] = [v for v in packet[field] if str(v) not in derived and media_key(v) not in derived_media]
            for key in ("reference_first_frame_node", "scene_node_id", "master_scene_node_id"):
                if str(packet.get(key)) in derived:
                    packet.pop(key)
                    if key == "reference_first_frame_node":
                        packet.pop("reference_first_frame", None)
            for key in ("reference_first_frame", "first_frame", "reference_file", "reference_video"):
                if media_key(packet.get(key)) in derived_media:
                    packet.pop(key)
            if isinstance(packet.get("reference_image_plan"), list):
                packet["reference_image_plan"] = [
                    entry for entry in packet["reference_image_plan"]
                    if isinstance(entry, dict) and entry.get("node_id") not in derived
                    and media_key(entry.get("path") or entry.get("uri")) not in derived_media
                ]
            if node["id"] not in clips:
                continue
            _restore_authored_blocking(packet, cfg.get("clip_index"), graph)
            if not cfg.get("user_edit_prompt") and cfg.get("prompt_origin") != "user":
                from jiuwenswarm.server.runtime.designer.pipeline.character_consistency import strip_prior_prompt_pastes

                for field in ("prompt", "agent_draft_prompt", "last_wan_prompt", "last_approved_prompt",
                              "clip_prompt_preview", "agent_authored_prompt_text"):
                    text = packet.get(field)
                    if isinstance(text, str) and any(label in text for label in (
                        "PREVIOUS CLIP HAD THE FOLLOWING (context only", "PRIOR CLIP PROMPT (do not redo",
                        "PRIOR SHOT CONSISTENCY (do NOT redo", "CHARACTER CONSISTENCY (Director):", "MASTER SCENE PROMPT:",
                    )):
                        packet[field] = strip_prior_prompt_pastes(text)
            for key in list(packet):
                if key.startswith(("previous_clip_", "scene_master_", "prior_clip_", "previous_shot_")) or key in {
                    "scene_prompt_handoff_from", "is_scene_master", "continuity_clip_node_id", "prior_storyboard_shots",
                    "speech_continuation_only", "forbidden_speech", "beat_done", "handoff_artifact_ready",
                    "already_done", "same_setting_prior_edit", "prior_wan_prompt",
                }:
                    packet.pop(key)
            for key in ("start_state", "end_state"):
                if isinstance(packet.get(key), dict) and "from_clip_index" in packet[key]:
                    packet.pop(key)


def reconcile_storyboard_inputs(graph: dict) -> list[str]:
    from jiuwenswarm.server.runtime.designer.smart_graph import _plan_cast_sheets, character_sheet_node, default_spatial_lock
    from jiuwenswarm.server.runtime.designer.pipeline.axis_locks import format_axis_clause
    from jiuwenswarm.server.runtime.designer.pipeline.clip_staging_lock import enrich_clip_staging
    from jiuwenswarm.server.runtime.designer.pipeline.content_language import current_content_language

    isolate_generated_clips(graph)
    nodes = graph.get("nodes") or []
    analysis = (graph.get("metadata") or {}).get("script_analysis") or {}
    from jiuwenswarm.server.runtime.designer.audio_locks import apply_default_speech_policy, prompt_declines_music, stamp_track_policy

    meta = graph.get("metadata") or {}
    audio = analysis.get("audio") or meta.get("audio_intent") or {}
    source = (analysis.get("source_requirements") or {}).get("source") or ""
    if source and audio and prompt_declines_music(source):
        audio = apply_default_speech_policy(audio, source)
        analysis.update(audio=audio, bgm_lock={})
        meta.update(audio_intent={**(meta.get("audio_intent") or {}), **audio}, bgm_lock={})
    people = {c["id"]: c for c in analysis.get("characters") or [] if isinstance(c, dict) and c.get("id")}
    record = resolved_source_record(analysis)
    if meta.get("structured_storyboard"):
        resolve_marks(analysis)
        rows = analysis.get("clips") or []
        for index, row in enumerate(rows, 1):
            mark_beat_partials(row)
            localize_beat_times(row)
            _resolve_shot_cast(analysis, row, int(row.get("clip_index") or index))
    else:
        rows = prepare_storyboard_rows(analysis)
    by_index = {int(row.get("clip_index") or i): row for i, row in enumerate(rows, 1)}
    sheets = {}
    plates = {}
    node_ids = {n["id"] for n in nodes}
    brief = next((n["id"] for n in nodes if node_pipeline(n) == "brief"), None)
    storyboard = next((n for n in nodes if node_pipeline(n) == "storyboard"), None)
    if brief and record.get("facts"):
        brief_node = next(n for n in nodes if n["id"] == brief)
        brief_node.setdefault("config", {})["source_requirements"] = record["facts"]
    if storyboard and rows:
        storyboard.setdefault("config", {})["planned_shots"] = deepcopy(rows)
    settings = {sc["id"]: sc for sc in analysis.get("scenes") or [] if isinstance(sc, dict) and sc.get("id")}
    spatial = meta.get("spatial_lock_by_setting") or {}
    for node in nodes:
        cfg = node.setdefault("config", {})
        direct = cfg.get("user_reference_subject") if cfg.get("user_reference_id") else None
        if cfg.get("setting_id") and (direct == "scene" or (
            node_pipeline(node) == "scene" and cfg.get("interaction_mode") != "upload"
        )):
            plates[node["id"]] = cfg["setting_id"]
        if node_pipeline(node) == "scene" and cfg.get("setting_id") in settings:
            sid = cfg["setting_id"]
            cfg["spatial_lock"] = deepcopy(spatial.get(sid) or cfg.get("spatial_lock") or default_spatial_lock(settings[sid]))
        if direct == "character" or (node_pipeline(node) == "character" and not cfg.get("combined_cast")):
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
        row = deepcopy(by_index.get(index))
        # A previous reconciliation records the sheets it owns. Older canvases
        # used identity_refs for the same binding. A bare manual edge is not one.
        managed = set(cfg.get("storyboard_character_node_ids",
                              (cfg.get("identity_refs") or {}).get("character_node_ids")) or [])
        if row:
            for field in ("start_state", "end_state", "seat_anchors", "pose_holds", "already_done",
                          "state_beats", "blocking", "screen_positions", "screen_axis", "forbidden_speech",
                          "speech_line", "speech_by_character", "irreversible", "exiting_character_ids",
                          "do_not_replay", "wardrobe_changes", "cast_states", "cast_actions", "walk_path", "absent_prop_ids"):
                cfg.pop(field, None)
            for field in ("camera", "speech_line", "speech_by_character", "on_screen", "offscreen",
                          "character_ids", "occupancy", "state_beats", "blocking", "screen_positions", "screen_axis",
                          "cast_actions", "setting_id", "timeline", "cast_states", "walk_path", "absent_prop_ids"):
                if field in row:
                    cfg[field] = deepcopy(row[field])
            if "action" in row:
                cfg["clip_action"] = row["action"]
            cfg.update(stamp_shot_states_on_clip_cfg(cfg, shot=row))
            from jiuwenswarm.server.runtime.designer.pipeline.scene_scope import scope_clip_inventory

            scope_clip_inventory(analysis, cfg)
            if row.get("beats_from_source") or row.get("state_beats"):
                cfg["irreversible"] = row.get("irreversible", "")
            cfg["axis_clause"] = format_axis_clause(row, analysis)
            cfg.update(enrich_clip_staging(row, list(people.values())))
            from jiuwenswarm.server.runtime.designer.pipeline.source_requirements import shot_overrides

            cfg["wardrobe_overrides"] = shot_overrides(analysis, cfg)
            cfg["source_requirements"] = deepcopy(row.get("source_requirements") or [])
            if row.get("unresolved_storyboard_cast"):
                cfg["unresolved_storyboard_cast"] = list(row["unresolved_storyboard_cast"])
            else:
                cfg.pop("unresolved_storyboard_cast", None)
            if storyboard:
                connect(storyboard["id"], clip["id"])
        # An edit can move this shot to a different set. Match only a unique
        # generated sheet, never replace an explicit upload or choose between variants.
        sid = (row or {}).get("setting_id")
        matches = [nid for nid, setting in plates.items() if setting == sid]
        if len(matches) == 1 and cfg.get("scene_node_id") in {None, "", *plates}:
            plate = matches[0]
            stale = set(plates) - {plate}
            edges[:] = [e for e in edges if e["target"] != clip["id"] or e["source"] not in stale]
            cfg["inputs"] = list(dict.fromkeys([*(nid for nid in cfg.get("inputs") or [] if nid not in stale), plate]))
            moved = cfg.get("scene_node_id") in stale
            scene_cfg = next(n["config"] for n in nodes if n["id"] == plate)
            identity = dict(cfg.get("identity_refs") or {})
            cfg["identity_refs"] = identity
            for target in (cfg, identity):
                target.update(setting_id=sid, scene_node_id=plate, master_scene_node_id=plate)
                for field in ("spatial_lock", "scene_specs"):
                    local = row.get(field) or {}
                    if isinstance(local, dict) and local.get("setting_id", local.get("setting")) == sid:
                        target[field] = deepcopy(local)
                    elif scene_cfg.get(field):
                        target[field] = deepcopy(scene_cfg[field])
                    elif moved:
                        target.pop(field, None)
            if isinstance(cfg.get("reference_image_plan"), list):
                cfg["reference_image_plan"] = [entry for entry in cfg["reference_image_plan"]
                                               if entry.get("node_id") not in stale]
            connect(plate, clip["id"])
        stamp_track_policy(cfg, audio)
        authority = row or cfg
        selected, partial = source_cast_contract(analysis, index, shot_config=authority)
        has_cast = any(k in authority for k in ("on_screen", "character_ids", "occupancy", "offscreen"))
        omitted = selected is None and not has_cast and not partial
        if omitted and not (row and managed):
            continue
        visible = on_screen_ids(authority)
        if row:
            # Replace the whole visibility declaration. An omitted counterpart
            # must not resurrect a previous on_screen, occupancy or character_ids.
            cfg["on_screen"] = list(visible)
            cfg["character_ids"] = list(visible)
            if "cast_names" in cfg:
                cfg["cast_names"] = [people.get(cid, {}).get("name") or cid for cid in visible]
            for field in ("occupancy", "offscreen"):
                if field not in row:
                    cfg.pop(field, None)
        ids = selected if selected is not None else list(dict.fromkeys([*visible, *sorted(partial)]))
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
        candidates = {nid for options in sheets.values() for nid in options}
        unwanted = (managed if omitted else candidates | managed) - set(wanted)
        cfg["storyboard_character_node_ids"] = list(wanted)
        if isinstance(cfg.get("reference_image_plan"), list):
            cfg["reference_image_plan"] = [
                item for item in cfg["reference_image_plan"] if item.get("node_id") not in unwanted
            ]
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


def _resolve_shot_cast(analysis: dict, row: dict, index: int) -> None:
    from jiuwenswarm.server.runtime.designer.pipeline.axis_locks import project_shot_axis

    # Visibility beats can describe an object as well as a person. Keep its
    # visual state, but never turn a known prop into a cast member.
    props = {p["id"] for p in analysis.get("movable_props") or [] if isinstance(p, dict) and p.get("id")}
    if props:
        for packet in (row, row.get("occupancy") or {}):
            for field in ("on_screen", "character_ids", "must_appear", "offscreen", "featured", "partial"):
                if isinstance(packet.get(field), list):
                    packet[field] = [cid for cid in packet[field] if cid not in props]
        for cid in props:
            (row.get("cast_states") or {}).pop(cid, None)
    project_shot_axis(row)
    _, partial = source_cast_contract(analysis, index, shot_config=row)
    if partial:
        mark_partial_cast(row, partial)
        for cid in partial:
            state = (row.get("cast_states") or {}).get(cid)
            if isinstance(state, dict):
                state["presence"] = "partial"
        visible = on_screen_ids(row)
        row["occupancy"]["must_appear"] = visible
        row["on_screen"] = list(visible)
        row["character_ids"] = list(visible)
        for field in ("visible_cast_ids", "compose_cast_ids", "on_camera_cast_ids", "featured_cast_ids"):
            if field in row:
                row[field] = [cid for cid in row[field] or [] if cid not in partial]
        if "off_screen_cast_ids" in row:
            row["off_screen_cast_ids"] = list(row["offscreen"])


def prepare_storyboard_rows(analysis: dict) -> list[dict]:
    """Resolve state on first compilation or on an explicit storyboard edit."""
    resolve_marks(analysis)
    authored_rows = []
    for pos, raw in enumerate(analysis.get("clips") or [], 1):
        if not isinstance(raw, dict):
            continue
        row = deepcopy(raw)
        localize_beat_times(row)
        authored_rows.append(row)
    rows = ensure_clip_start_end_states(authored_rows, movable_props=analysis.get("movable_props"))
    if rows:
        for pos, row in enumerate(rows, 1):
            _resolve_shot_cast(analysis, row, int(row.get("clip_index") or pos))
            row["source_requirements"] = delivery_facts(analysis, int(row.get("clip_index") or pos), row)
        analysis["clips"] = rows
    return rows
