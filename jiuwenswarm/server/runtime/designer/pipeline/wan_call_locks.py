# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Preserve media prompt authority and bind video calls to actual attachments."""

from __future__ import annotations

import re
from typing import Any

from jiuwenswarm.server.runtime.designer.pipeline.reference_binding import (
    ReferenceSlot,
    append_reference_binding,
    strip_reference_binding,
)


def _style_from(cfg: dict[str, Any], graph: dict[str, Any], analysis: dict[str, Any]) -> dict[str, Any]:
    for src in (
        cfg.get("style_lock"),
        (graph.get("metadata") or {}).get("style_lock") if isinstance(graph.get("metadata"), dict) else None,
        analysis.get("style_lock"),
    ):
        if isinstance(src, dict) and src:
            return src
    return {}


def set_orientation_lock_clause(*, scene_specs: bool = False) -> str:
    """Keep first-frame room orientation stable (fixes spin/flip drift)."""
    subject = "Scene spec / Image 1" if scene_specs else "Image 1"
    return (
        f"SET/ORIENTATION LOCK: keep {subject}'s exact room geometry, wall/window sides, "
        "furniture layout, and camera roll/horizon — FORBIDDEN: spin or rotate the set, "
        "mirror/flip architecture left-right, tilt the world, or rebuild a different room. "
        "Camera may push-in/pan slightly only if it does not reorient the space."
    )


def apply_image_call_locks(
    prompt: str,
    *,
    cfg: dict[str, Any] | None = None,
    graph: dict[str, Any] | None = None,
) -> str:
    """Resolve image call text without hard-coded practice rewrites.

    User toolbar text (``user_edit_prompt`` / packet) wins; otherwise the
    generated sheet prompts carry the subject's sourced identity, material and
    film-wide costume. Shot-only costumes belong to the clip.
    """
    cfg_map = cfg if isinstance(cfg, dict) else {}
    from jiuwenswarm.server.runtime.designer.pipeline.video_prompt_practice import (
        resolve_user_origin_prompt,
    )

    user_text = resolve_user_origin_prompt(cfg_map, "")
    text = user_text or str(prompt or "").strip()
    if text and not user_text:
        analysis = ((graph or {}).get("metadata") or {}).get("script_analysis") or {}
        from .source_requirements import (
            cast_aliases, resolved_source_record, sheet_materials, wardrobe_continuity_rule,
        )

        record = resolved_source_record(analysis)
        if (cfg_map.get("pipeline") or cfg_map.get("role")) == "scene" or cfg_map.get("is_scene_master"):
            from .handoff_staging import room_staging
            from .scene_scope import scoped_scene_prompt

            text = scoped_scene_prompt(text, cfg_map, analysis)
            for layout in room_staging(analysis, cfg_map.get("setting_id")):
                if layout not in text:
                    text += "\n" + layout
        ids = set(cfg_map.get("character_ids") or [])
        names = {str(ch.get("name") or "").casefold() for ch in analysis.get("characters") or []
                 if isinstance(ch, dict) and ch.get("id") in ids}
        names = cast_aliases(analysis, names)

        if names:
            from .clip_story_state import on_screen_ids

            first_appearance = min((int(row.get("clip_index") or index)
                                    for index, row in enumerate(analysis.get("clips") or [], 1)
                                    if isinstance(row, dict) and ids.intersection(on_screen_ids(row))), default=None)
            for material in sheet_materials(record, names, first_appearance):
                text += f"\nThe depicted subject's physical material is {material}. Show it on the subject itself."
        for fact in record.get("facts") or []:
            if fact.get("property") == "wardrobe" and wardrobe_continuity_rule(str(fact.get("value") or "")):
                continue
            if (fact.get("property") in {"identity", "wardrobe"} and not fact.get("first_shot")
                    and not fact.get("last_shot") and names
                    and (fact.get("subject", "").casefold() in names
                         or (fact["property"] == "identity" and fact.get("subject", "").casefold() == "cast"))
                    and fact["value"] not in text):
                text += f"\n{fact['subject']}: {fact['value']}."
    if text:
        # Stamp last_* with what we send; keep durable user surfaces intact.
        _stamp_sent_prompt(
            cfg_map,
            text,
            user_origin=bool(user_text),
            user_edit=user_text,
        )
        cfg_map["director_image_prompt_notes"] = (
            ["image_user_authority"] if user_text else ["image_llm_authority"]
        )
        cfg_map["director_image_prompt_approved"] = True
    return text


def _stamp_sent_prompt(
    cfg: dict[str, Any],
    approved: str,
    *,
    user_origin: bool,
    user_edit: str = "",
) -> None:
    """Keep saved surfaces honest with the text actually sent to the video API.

    When origin is user, durable beat authority (``user_edit_prompt`` + packet)
    stays the original toolbar text, independent of appended dialogue and
    attachment bindings.
    """
    text = str(approved or "").strip()
    if not text:
        return
    edit = str(user_edit or cfg.get("user_edit_prompt") or "").strip()
    if user_origin and edit:
        cfg["user_edit_prompt"] = edit
        packet = (
            dict(cfg["regenerate_packet"])
            if isinstance(cfg.get("regenerate_packet"), dict)
            else {}
        )
        packet["prompt"] = edit
        cfg["regenerate_packet"] = packet
    cfg["prompt"] = text
    generate = dict(cfg.get("generate") or {}) if isinstance(cfg.get("generate"), dict) else {}
    generate["prompt"] = text
    if user_origin:
        generate["prompt_origin"] = "user"
    cfg["generate"] = generate
    cfg["last_wan_prompt"] = text
    cfg["last_approved_prompt"] = text


def _reconcile_framing_and_shades(prompt: str, facts: list[dict], analysis: dict) -> str:
    """Resolve common literal conflicts in authored prose using shot-scoped source facts."""
    from .source_requirements import _mentions_name, cast_aliases, cast_name_index

    segments = re.split(r"([,;，；。.!?\n])", prompt)
    clauses = [f["clause"].casefold() for f in facts if f.get("clause")]

    def editable(segment: str) -> bool:
        words = segment.strip().casefold()
        return bool(words and not any(words in clause or clause in words for clause in clauses)
                    and not re.search(r"\b(?:not|never|no|avoid|without|instead of)\b|不|避免|禁止", words))

    for fact in facts:
        clause = fact.get("clause", "")
        if fact["property"] in {"visibility", "blocking", "camera"} and re.search(
            r"head.to.toe|entire figure|full.body|soles of both shoes|全身入画", clause, re.I
        ) and re.search(r"throughout|always|entire shot|始终|全程", clause, re.I):
            # Preserve quoted user constraints, including any explicit camera changes.
            if not any(re.search(r"close.up|medium shot|特写|中景", f.get("clause", ""), re.I) for f in facts):
                for i in range(0, len(segments), 2):
                    if editable(segments[i]):
                        segments[i] = re.sub(r"固定(?:机位)?(?:中近景|中景|特写)", "固定全身镜头", segments[i])
                        segments[i] = re.sub(r"\b(?:fixed|static|locked) (?:medium shot|close[- ]up)\b",
                                             "fixed full-body shot", segments[i], flags=re.I)
        if fact["property"] != "wardrobe":
            continue
        value = fact.get("value", "")
        if not re.search(r"canary[- ]yellow|金丝雀黄", value, re.I):
            continue
        aliases = cast_aliases(analysis, {fact.get("subject", "").casefold()}) - {""}
        # A color may belong to another actor in the same list. Change only
        # clauses naming this actor alone, with the shade attached to a garment.
        others = set(cast_name_index(analysis)) - aliases
        for english, chinese in (("sweater", "毛衣"), ("cardigan", "开衫"), ("top", "上衣")):
            if not re.search(rf"\b{english}\b|{chinese}", value, re.I):
                continue
            for i in range(0, len(segments), 2):
                segment = segments[i]
                if (not editable(segment) or not any(_mentions_name(segment, n) for n in aliases)
                        or any(_mentions_name(segment, n) for n in others)):
                    continue
                segment = re.sub(rf"(?:芥末黄|淡金黄)(?=色?(?:针织)?{chinese})", "金丝雀黄", segment)
                segments[i] = re.sub(r"\b(?:mustard(?:[- ]yellow)?|pale golden(?:[- ]yellow)?)"
                                     rf"(?= (?:knitted |knit )?{english}\b)", "canary-yellow", segment, flags=re.I)
    return "".join(segments)


def apply_wan_call_locks(
    prompt: str,
    *,
    cfg: dict[str, Any] | None = None,
    graph: dict[str, Any] | None = None,
    clip_index: int = 0,
    from_storyboard: bool = False,
    slots: list[ReferenceSlot] | None = None,
) -> str:
    """Preserve authored video prose, explicit dialogue, clip audio rule, and image bindings.

    For auto-generated / agent-authored prompts, a deterministic no-music (or
    silent) clause is appended idempotently via ``cfg["clip_audio_clause"]``
    without regex scanning of the prose. Explicit user toolbar edits are kept
    verbatim so user intent is never overridden behind the scenes.
    """
    from jiuwenswarm.server.runtime.designer.pipeline.video_call_contract import (
        append_clip_audio_clause,
        prepare_video_prompt,
        strip_clip_audio_clause,
    )
    from jiuwenswarm.server.runtime.designer.pipeline.video_prompt_practice import (
        active_video_family,
        resolve_user_origin_prompt,
    )

    cfg_map = cfg if isinstance(cfg, dict) else {}
    user_text = "" if from_storyboard else resolve_user_origin_prompt(cfg_map)
    candidate = user_text or prompt
    if not isinstance(candidate, str) or not candidate.strip():
        raise ValueError("Video prompt must be a non-empty string")
    # Remove only a previously stamped binding / audio clause, then render fresh.
    candidate = strip_reference_binding(candidate, cfg_map)
    if not user_text:
        candidate = strip_clip_audio_clause(candidate, cfg_map)
    from .source_requirements import cast_aliases, delivery_facts, resolved_source_record

    analysis = ((graph or {}).get("metadata") or {}).get("script_analysis") or {}
    record = resolved_source_record(analysis)
    effective = delivery_facts(analysis, clip_index, cfg_map) if clip_index else []
    cfg_map["continuity_source_revision"] = record.get("revision")
    cfg_map["continuity_requirements"] = effective
    prepared = prepare_video_prompt(candidate, cfg=cfg_map, graph=graph)
    if effective and not user_text:
        from .video_prompt_practice import _partial_names, on_screen_names

        from .source_requirements import source_cast_contract

        _, partial = source_cast_contract(analysis, clip_index, shot_config=cfg_map)
        pictured = on_screen_names(cfg_map, graph) + _partial_names(cfg_map, graph) + sorted(partial)
        visible = cast_aliases(analysis, {name.casefold() for name in pictured})
        # The leaf may describe just the first timed beat of a continuous shot.
        # Preserve the entire authored action window before binding any images.
        action = str(cfg_map.get("clip_action") or "").strip()
        intervals = r"\d+(?:\.\d+)?\s*[s秒]?\s*[-–—~至到]\s*\d+(?:\.\d+)?\s*[s秒]"
        beats = re.findall(intervals, action, flags=re.I)
        if len(beats) > 1 and action not in prepared and not all(b in prepared for b in beats):
            prepared += "\n" + action
        prepared = _reconcile_framing_and_shades(prepared, effective, analysis)
        seen = set()
        for fact in effective:
            subject = fact.get("subject", "")
            if fact["property"] == "wardrobe" and subject.casefold() in visible:
                value = fact["value"]
                if value not in prepared:
                    prepared += f"\n{subject}: {value}."
            if (fact["property"] in {"action", "handoff", "visibility", "partial_visibility", "blocking", "camera", "cast_material"}
                    or (fact["property"] == "identity" and subject.casefold() in visible | {"cast"})):
                clause = fact["clause"]
                if clause not in seen and clause not in prepared:
                    prepared += "\n" + clause
                    seen.add(clause)
    if not user_text:
        from .handoff_staging import staging_lines
        from .scene_scope import shot_prop_lines

        for line in shot_prop_lines(analysis, cfg_map, effective) + staging_lines(analysis, cfg_map):
            if line not in prepared:
                prepared += "\n" + line
        prepared = append_clip_audio_clause(prepared, cfg=cfg_map, graph=graph)
    if slots is not None:
        prepared = append_reference_binding(
            prepared,
            slots,
            cfg=cfg_map,
            family=active_video_family(cfg_map.get("discovered_reference_model")),
        )
    _stamp_sent_prompt(
        cfg_map,
        prepared,
        user_origin=bool(user_text),
        user_edit=user_text,
    )
    return prepared
