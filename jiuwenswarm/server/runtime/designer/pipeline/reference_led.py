# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Classified reference images and video inputs for new and saved workflows."""

from __future__ import annotations

from typing import Any

from jiuwenswarm.server.runtime.designer.pipeline.content_language import (
    current_content_language,
    phrase,
    strip_phrase,
)


ROLE_CHARACTER = "character_identity"
ROLE_SCENE = "scene_source"
ROLE_PRODUCT = "product_hero"
ROLE_MOTION = "motion_source"
ROLE_STYLE = "style_source"

ROLES = frozenset(
    {ROLE_CHARACTER, ROLE_SCENE, ROLE_PRODUCT, ROLE_MOTION, ROLE_STYLE}
)

BINDING_VERBATIM = "verbatim"
BINDING_CONDITION = "condition"
BINDINGS = frozenset({BINDING_VERBATIM, BINDING_CONDITION})

MODE_REFERENCE = "reference_led"

# How clips call the video model. Roles describe what a reference image *is*;
# video_binding alone decides I2V vs R2V (never role presence alone).
VIDEO_MULTI_REF = "multi_ref_story"
VIDEO_ANIMATE_IMAGE = "animate_image"
VIDEO_BINDINGS = frozenset({VIDEO_MULTI_REF, VIDEO_ANIMATE_IMAGE})
_REF_PHRASES: dict[str, dict[str, str]] = {
    "en": {
        "approved_style": "the approved style",
        "the_person": "the person",
        "still_medium_change": (
            "The attached image is the subject. Keep the same subject and layout. "
            "Render a new image in this medium: {medium}."
        ),
        "still_character": (
            "Image 1 is {name}. Same face, body, and wardrobe. "
            "Plain studio backdrop. Do not invent a different person. "
            "Visual style: {medium}."
        ),
    },
    "zh": {
        "approved_style": "已确定的画风",
        "the_person": "该人物",
        "still_medium_change": "所附图片就是主体。保持同一主体与构图，用以下媒介重新绘制：{medium}。",
        "still_character": "Image 1 是{name}。面部、身形和服装保持一致。纯色摄影棚背景，保持为同一个人。画面风格：{medium}。",
    },
}
_SUBJECT_ROLE = {
    "character": ROLE_CHARACTER,
    "scene": ROLE_SCENE,
    "object": ROLE_PRODUCT,
}
_ROLE_SUBJECT = {
    ROLE_CHARACTER: "character",
    ROLE_SCENE: "scene",
    ROLE_PRODUCT: "object",
}


class ReferenceIntentError(ValueError):
    """Attached stills could not be given a role."""


def classified_image_slots(analysis: dict[str, Any]) -> list[dict[str, Any]]:
    intent = analysis.get("creative_intent")
    if not isinstance(intent, dict) or intent.get("mode") != MODE_REFERENCE:
        return []
    return [slot for slot in intent.get("slots") or [] if isinstance(slot, dict)]


def skips_final_frame_reverse(graph: dict[str, Any] | None) -> bool:
    """A motion-source still is the frame that moves, not an ending pose."""
    meta = (graph or {}).get("metadata") if isinstance(graph, dict) else None
    analysis = (meta or {}).get("script_analysis") if isinstance(meta, dict) else None
    slots = classified_image_slots(analysis) if isinstance(analysis, dict) else []
    return any(ROLE_MOTION in (slot.get("roles") or []) for slot in slots)


def absorb_reference_read(
    item: dict[str, Any],
    index: int,
    subject: str,
) -> dict[str, Any] | None:
    """Keep a classifier row. Legacy subjects gain a role; explicit roles win."""
    roles = _role_list(item.get("roles"))
    if not roles and subject:
        mapped = _SUBJECT_ROLE.get(subject)
        if mapped:
            roles = [mapped]
    if not subject:
        for role in roles:
            subject = _ROLE_SUBJECT.get(role, "")
            if subject:
                break
    if not roles and not subject:
        return None
    try:
        slot = int(item.get("slot") or index)
    except (TypeError, ValueError):
        slot = index
    if slot < 1:
        slot = index
    bindings = _bindings_for(item, roles)
    read = {
        "slot": slot,
        "subject": subject,
        "character_id": str(item.get("character_id") or "").strip(),
        "setting_id": str(item.get("setting_id") or "").strip(),
        "roles": roles,
        "bindings": bindings,
    }
    _carry_intent_fields(read, item)
    return read


def stamp_creative_intent(
    analysis: dict[str, Any],
    reads: list[dict[str, Any]] | None,
    image_refs: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    """Attach ``creative_intent`` when stills have roles. No stills: leave analysis alone."""
    images = [item for item in (image_refs or []) if isinstance(item, dict)]
    if not images:
        return analysis
    slots: list[dict[str, Any]] = []
    by_slot = {}
    for index, read in enumerate(reads or [], start=1):
        if not isinstance(read, dict):
            continue
        try:
            slot = int(read.get("slot") or index)
        except (TypeError, ValueError):
            slot = index
        by_slot[slot] = read
    for index, image in enumerate(images, start=1):
        read = by_slot.get(index) or {}
        roles = _role_list(read.get("roles"))
        if not roles:
            mapped = _SUBJECT_ROLE.get(str(read.get("subject") or "").strip().lower())
            if mapped:
                roles = [mapped]
        if not roles:
            raise ReferenceIntentError(
                "Attached stills need a reference role before a graph can be built."
            )
        path = str(image.get("path") or image.get("uri") or "").strip()
        slot_entry = {
            "slot": index,
            "path": path,
            "roles": roles,
            "bindings": _bindings_for(read, roles),
            "character_id": str(read.get("character_id") or "").strip(),
            "setting_id": str(read.get("setting_id") or "").strip(),
            "node_id": f"n_ref_{index:02d}",
        }
        _carry_intent_fields(slot_entry, read)
        slots.append(slot_entry)
    out = dict(analysis)
    out["reference_reads"] = [{**read, "slot": index} for index, read in by_slot.items()]
    intent: dict[str, Any] = {
        "mode": MODE_REFERENCE,
        "slots": slots,
        "video_binding": video_binding_from_reads(reads),
    }
    for slot in slots:
        if slot["roles"] == [ROLE_STYLE] and slot.get("style_read"):
            out["style_lock"] = {**(out.get("style_lock") or {}), **slot["style_read"]}
    out["creative_intent"] = intent
    return out


def video_generation_overrides(
    cfg: dict[str, Any] | None,
    graph: dict[str, Any] | None,
    fallback_paths: list[str] | None,
) -> dict[str, Any]:
    """Select image-to-video or reference-to-video. Unset mode keeps today's call."""
    cfg = cfg if isinstance(cfg, dict) else {}
    mode = str(cfg.get("reference_call_mode") or "").strip().lower()
    fallback = [str(p) for p in (fallback_paths or []) if str(p).strip()]
    # New workflows resolve the opening image from project uploads at execution
    # time. The classifier numbered images only (audio and video have separate slots).
    if not mode and cfg.get("clip_index") == 1:
        analysis = ((graph or {}).get("metadata") or {}).get("script_analysis") or {}
        slots = classified_image_slots(analysis)
        if slots and analysis["creative_intent"].get("video_binding") == VIDEO_ANIMATE_IMAGE:
            from jiuwenswarm.server.runtime.designer.user_references import graph_user_references

            source = next((s for s in slots if ROLE_MOTION in (s.get("roles") or [])), None)
            if source is None:
                source = next((s for s in slots if s.get("roles") != [ROLE_STYLE]), None)
            images = [ref for ref in graph_user_references(graph) if ref.get("kind") == "image"]
            index = source.get("slot") if source else None
            if not isinstance(index, int) or not 1 <= index <= len(images):
                raise ReferenceIntentError("The uploaded opening image is missing.")
            frame = images[index - 1].get("path") or images[index - 1].get("uri")
            if not frame:
                raise ReferenceIntentError("The uploaded opening image has no file.")
            # Some backends fold the frame into soft references when both are sent.
            return {"first_frame": frame, "reference_images": None, "force_reference_mode": False}
    planned = _paths_from_plan(cfg, graph)
    if mode == "i2v":
        frame = str(cfg.get("reference_first_frame") or "").strip()
        if not frame:
            frame = _node_image_path(graph, str(cfg.get("reference_first_frame_node") or ""))
        # Pure animate-image: first_frame only. If companions also resolved
        # onto the plan, attach them as identity refs (never hard-null cast).
        companion_refs = [
            p for p in _merge_ref_paths(planned, fallback) if p and p != frame
        ]
        return {
            "first_frame": frame or None,
            "reference_images": companion_refs or None,
            "force_reference_mode": bool(companion_refs),
        }
    if mode == "r2v":
        refs = _merge_ref_paths(planned, fallback)
        return {
            "first_frame": None,
            "reference_images": refs or None,
            "force_reference_mode": True,
        }
    return {
        "first_frame": None,
        "reference_images": _merge_ref_paths([], fallback) or None,
        "force_reference_mode": True,
    }


def still_task_prompt(cfg: dict[str, Any]) -> str:
    """Image prompt for a reference image. The medium and the person come from config."""
    lang = current_content_language()
    task = str(cfg.get("reference_image_task") or "").strip()
    style = cfg.get("style_lock") if isinstance(cfg.get("style_lock"), dict) else {}
    medium = strip_phrase(style.get("medium") or style.get("look")) or phrase(_REF_PHRASES, lang, "approved_style")
    if task == "medium_change":
        return phrase(_REF_PHRASES, lang, "still_medium_change", medium=medium)
    name = str(cfg.get("character_name") or "").strip() or phrase(_REF_PHRASES, lang, "the_person")
    return phrase(_REF_PHRASES, lang, "still_character", name=name, medium=medium)


def _role_list(value: Any) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        role = str(item or "").strip()
        if role in ROLES and role not in out:
            out.append(role)
    return out


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"true", "1", "yes", "y"}


def _style_read(item: dict[str, Any]) -> dict[str, str]:
    """Pull a vision medium/look/palette read off a classifier row, if present."""
    out: dict[str, str] = {}
    nested = item.get("style_read") if isinstance(item.get("style_read"), dict) else {}
    for source in (item, nested):
        for key in ("medium", "look", "palette"):
            value = str(source.get(key) or "").strip()
            if value and key not in out:
                out[key] = value[:280]
    return out


def _carry_intent_fields(target: dict[str, Any], item: dict[str, Any]) -> None:
    """Persist classifier style/lock flags. Topology never reads leftover suppress JSON."""
    raw_matches = item.get("character_matches")
    if isinstance(raw_matches, dict):
        matches = {
            cid.strip(): cue.strip()[:280]
            for cid, cue in raw_matches.items()
            if isinstance(cid, str) and cid.strip() and isinstance(cue, str)
        }
        if matches:
            target["character_matches"] = matches
    if _as_bool(item.get("style_authority")):
        target["style_authority"] = True
    if _as_bool(item.get("set_lock")):
        target["set_lock"] = True
    if _as_bool(item.get("motion_source")):
        target["motion_source"] = True
    vb = str(item.get("video_binding") or "").strip().lower()
    if vb in VIDEO_BINDINGS:
        target["video_binding"] = vb
    style_read = _style_read(item)
    if style_read:
        target["style_read"] = style_read
    rationale = str(item.get("rationale") or "").strip()
    if rationale:
        target["rationale"] = rationale[:280]


def video_binding_from_reads(reads: list[dict[str, Any]] | None) -> str:
    """Job-level video binding from classifier rows. Default is multi-ref story."""
    for read in reads or []:
        if not isinstance(read, dict):
            continue
        vb = str(read.get("video_binding") or "").strip().lower()
        if vb in VIDEO_BINDINGS:
            return vb
    return VIDEO_MULTI_REF


def _bindings_for(item: dict[str, Any], roles: list[str]) -> dict[str, str]:
    raw = item.get("bindings") if isinstance(item.get("bindings"), dict) else {}
    single = str(item.get("binding") or "").strip().lower()
    out: dict[str, str] = {}
    for role in roles:
        chosen = str(raw.get(role) or "").strip().lower()
        if chosen not in BINDINGS:
            # A legacy subject-only route identified the sheet to draw.
            default = BINDING_VERBATIM if item.get("roles") else BINDING_CONDITION
            chosen = single if single in BINDINGS else default
        out[role] = chosen
    return out


def _node_image_path(graph: dict[str, Any] | None, node_id: str) -> str:
    if not node_id or not isinstance(graph, dict):
        return ""
    for node in graph.get("nodes") or []:
        if not isinstance(node, dict) or str(node.get("id") or "") != node_id:
            continue
        output = node.get("output_ref") if isinstance(node.get("output_ref"), dict) else {}
        uri = str(output.get("uri") or output.get("path") or "").strip()
        if uri:
            return uri
        cfg = node.get("config") if isinstance(node.get("config"), dict) else {}
        return str(cfg.get("user_reference_path") or "").strip()
    return ""


def _paths_from_plan(cfg: dict[str, Any], graph: dict[str, Any] | None) -> list[str]:
    plan = cfg.get("reference_image_plan")
    if not isinstance(plan, list):
        return []
    paths: list[str] = []
    for entry in plan:
        if not isinstance(entry, dict):
            continue
        path = str(entry.get("path") or "").strip()
        if not path:
            path = _node_image_path(graph, str(entry.get("node_id") or ""))
        if path:
            paths.append(path)
    return paths


def _merge_ref_paths(planned: list[str], fallback: list[str]) -> list[str]:
    """Keep plan order, then append any edge-collected paths the plan missed."""
    from jiuwenswarm.server.runtime.designer.pipeline.reference_binding import (
        reference_path_key,
    )

    out: list[str] = []
    seen: set[str] = set()
    for path in list(planned or []) + list(fallback or []):
        text = str(path or "").strip()
        key = reference_path_key(text) if text else ""
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(text)
    return out
