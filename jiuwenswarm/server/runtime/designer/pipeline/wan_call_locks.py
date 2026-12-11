# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Preserve media prompt authority and bind video calls to actual attachments."""

from __future__ import annotations

import json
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
        record = analysis.get("source_requirements") or {}
        ids = set(cfg_map.get("character_ids") or [])
        names = {str(ch.get("name") or "").casefold() for ch in analysis.get("characters") or []
                 if isinstance(ch, dict) and ch.get("id") in ids}
        from .source_requirements import sheet_materials

        if names:
            from .clip_story_state import on_screen_ids

            first_appearance = min((int(row.get("clip_index") or index)
                                    for index, row in enumerate(analysis.get("clips") or [], 1)
                                    if isinstance(row, dict) and ids.intersection(on_screen_ids(row))), default=None)
            for material in sheet_materials(record, names, first_appearance):
                text += f"\nThe depicted subject's physical material is {material}. Show it on the subject itself."
        for fact in record.get("facts") or []:
            if (fact.get("property") in {"identity", "wardrobe"} and not fact.get("first_shot")
                    and not fact.get("last_shot") and fact.get("subject", "").casefold() in names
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


async def prepare_reviewed_video_call(
    prompt: str, *, cfg: dict[str, Any], graph: dict[str, Any], clip_index: int,
    slots: list[ReferenceSlot],
) -> str:
    """Remove contradictory director prose before binding the literal shot requirements."""
    from .source_requirements import shot_facts
    from .video_prompt_practice import active_video_family, resolve_user_origin_prompt
    from ..orchestration import _model_json_object

    user_edit = resolve_user_origin_prompt(cfg)
    prompt = apply_wan_call_locks(prompt, cfg=cfg, graph=graph, clip_index=clip_index)
    # Review the complete draft, including any restored timed beats and dialogue.
    record = ((graph.get("metadata") or {}).get("script_analysis") or {}).get("source_requirements") or {}
    from .video_prompt_practice import _partial_names, on_screen_names

    visible = {n.casefold() for n in on_screen_names(cfg, graph) + _partial_names(cfg, graph)}
    facts = [f for f in shot_facts(record, clip_index)
             if (f["property"] in {"action", "visibility", "blocking", "camera", "cast_material"})
             or (f["property"] == "wardrobe" and f.get("subject", "").casefold() in visible)]
    if facts and record.get("revision") and not user_edit:
        # Restrict model output to exact deletions. A reviewer cannot invent
        # dialogue, costumes or actions, or change a user's explicit toolbar edit.
        review = await _model_json_object(
            phase="shot action fidelity",
            system=("Compare the draft against the shot requirements, including timing, negation, visibility "
                    "and prop ownership, across languages. Eliminate conflicting hue, material, framing, or camera "
                    "instructions. Resolve camera size against required visible anatomy: for a doorway close-up "
                    "that must show a full figure, preserve head-to-toe framing. Keep a required empty opening "
                    "clear until the entrance beat. For a locked camera preserve background scale and position. "
                    "Protect the exact specified shade and physical material on the subject. "
                    "Return JSON with a remove array containing only exact "
                    "unique passages from the draft that contradict a requirement. Include every contradictory "
                    "passage. Preserve unrelated clauses, camera, staging, and allowed shot overrides. An empty "
                    "array means the draft is compatible. Keep the quoted requirements intact."),
            prompt=json.dumps({"draft": prompt, "requirements": facts}, ensure_ascii=False), max_tokens=2400)
        removals = review.get("remove") if isinstance(review, dict) else None
        if not isinstance(removals, list):
            raise ValueError("Shot action review did not return a usable result.")
        for passage in removals:
            if not isinstance(passage, str) or not passage.strip() or prompt.count(passage) != 1:
                raise ValueError("Shot action review could not locate a unique conflicting passage.")
            prompt = prompt.replace(passage, "", 1)
        if any((f["value"] if f["property"] == "wardrobe" else f["clause"]) not in prompt for f in facts):
            raise ValueError("Shot action review removed a required source instruction.")
    prompt = append_reference_binding(prompt, slots, cfg=cfg,
                                      family=active_video_family(cfg.get("discovered_reference_model")))
    _stamp_sent_prompt(cfg, prompt, user_origin=bool(user_edit), user_edit=user_edit)
    return prompt


def apply_wan_call_locks(
    prompt: str,
    *,
    cfg: dict[str, Any] | None = None,
    graph: dict[str, Any] | None = None,
    clip_index: int = 0,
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
    user_text = resolve_user_origin_prompt(cfg_map)
    candidate = user_text or prompt
    if not isinstance(candidate, str) or not candidate.strip():
        raise ValueError("Video prompt must be a non-empty string")
    # Remove only a previously stamped binding / audio clause, then render fresh.
    candidate = strip_reference_binding(candidate, cfg_map)
    if not user_text:
        candidate = strip_clip_audio_clause(candidate, cfg_map)
    from .source_requirements import shot_facts

    analysis = ((graph or {}).get("metadata") or {}).get("script_analysis") or {}
    record = analysis.get("source_requirements") or {}
    effective = shot_facts(record, clip_index) if clip_index else []
    cfg_map["continuity_source_revision"] = record.get("revision")
    cfg_map["continuity_requirements"] = effective
    prepared = prepare_video_prompt(candidate, cfg=cfg_map, graph=graph)
    if effective and not user_text:
        from .video_prompt_practice import _partial_names, on_screen_names

        visible = {n.casefold() for n in on_screen_names(cfg_map, graph) + _partial_names(cfg_map, graph)}
        # The leaf may describe just the first timed beat of a continuous shot.
        # Preserve the entire authored action window before binding any images.
        action = str(cfg_map.get("clip_action") or "").strip()
        intervals = r"\d+(?:\.\d+)?\s*[s秒]?\s*[-–—~至到]\s*\d+(?:\.\d+)?\s*[s秒]"
        beats = re.findall(intervals, action, flags=re.I)
        if len(beats) > 1 and action not in prepared and not all(b in prepared for b in beats):
            prepared += "\n" + action
        seen = set()
        for fact in effective:
            subject = fact.get("subject", "")
            if fact["property"] == "wardrobe" and subject.casefold() in visible:
                value = fact["value"]
                if value not in prepared:
                    prepared += f"\n{subject}: {value}."
            if fact["property"] in {"action", "visibility", "blocking", "camera", "cast_material"}:
                clause = fact["clause"]
                if clause not in seen and clause not in prepared:
                    prepared += "\n" + clause
                    seen.add(clause)
    if not user_text:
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
