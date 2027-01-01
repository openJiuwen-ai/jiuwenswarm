# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Analyze user prompts into cast, shots, scenes, and audio for smart graph build.

Production requires an authored analysis with explicit identities and settings.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

from jiuwenswarm.server.runtime.designer.pipeline.handoff_staging import STAGING_RULE

logger = logging.getLogger(__name__)

_DEFAULT_LLM_TIMEOUT_SEC = 90.0


def _cast_id_maps(
    characters: list[dict[str, Any]],
) -> tuple[set[str], dict[str, str]]:
    """valid ids + lowercase name/alias → id (exact name match only)."""
    valid: set[str] = set()
    by_name: dict[str, str] = {}
    for ch in characters:
        if not isinstance(ch, dict):
            continue
        cid = str(ch.get("id") or "").strip()
        if not cid:
            continue
        valid.add(cid)
        by_name[cid.lower()] = cid
        name = str(ch.get("name") or "").strip()
        if name:
            by_name[name.lower()] = cid
        for alias in ch.get("aliases") or []:
            a = str(alias or "").strip()
            if a:
                by_name[a.lower()] = cid
    return valid, by_name


def resolve_cast_token(token: object, *, valid_ids: set[str], by_name: dict[str, str]) -> str:
    """Map a cast token (id or display name) to a character id; else ''."""
    raw = str(token or "").strip()
    if not raw:
        return ""
    if raw in valid_ids:
        return raw
    hit = by_name.get(raw.lower())
    if hit:
        return hit
    return ""


def resolve_cast_token_list(
    tokens: object,
    *,
    valid_ids: set[str],
    by_name: dict[str, str],
) -> list[str]:
    if not isinstance(tokens, list):
        return []
    out: list[str] = []
    for tok in tokens:
        cid = resolve_cast_token(tok, valid_ids=valid_ids, by_name=by_name)
        if cid and cid not in out:
            out.append(cid)
    return out


def _select_clips_for_budget(
    shots: list[dict[str, Any]],
    budget: int,
    characters: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Keep up to budget shots while preserving cast coverage (do not drop uncovered cast)."""
    if len(shots) <= budget:
        return list(shots)
    selected: list[dict[str, Any]] = []
    covered: set[str] = set()
    remaining = list(shots)

    def take(idx: int) -> None:
        shot = remaining.pop(idx)
        selected.append(shot)
        covered.update(str(x) for x in (shot.get("character_ids") or []))

    # Always keep first establishing beat when present.
    if remaining:
        take(0)
    while len(selected) < budget and remaining:
        # Prefer a shot that introduces uncovered cast.
        best_i = 0
        best_gain = -1
        for i, shot in enumerate(remaining):
            cids = {str(x) for x in (shot.get("character_ids") or [])}
            gain = len(cids - covered)
            # Slight preference for earlier story order when gain ties.
            score = gain * 10 - i
            if score > best_gain:
                best_gain = score
                best_i = i
        take(best_i)

    # Uncovered cast stays uncovered (Director must list them).
    # Never fold into on_screen/character_ids via action-text scoring — that bleeds
    # later-meet people into early beats.
    for i, shot in enumerate(selected, start=1):
        shot["clip_index"] = i
    return selected


def _director_pipeline_decisions(
    prompt: str,
    characters: list[dict[str, Any]],
    shots: list[dict[str, Any]],
) -> dict[str, Any]:
    """Director-style layout + shot budget from prompt length and cast coverage."""
    n_chars = len(characters)
    n_shots = max(1, len(shots))
    words = len((prompt or "").split())
    if words < 40:
        budget = min(2, n_shots)
    elif words < 120:
        budget = min(3, n_shots)
    else:
        budget = min(4, n_shots)
    # Multi-cast stories need enough beats so later subjects survive budget trim.
    if n_chars >= 3:
        budget = max(budget, min(4, n_shots, max(3, n_chars - 1)))
    budget = max(1, budget)

    multi = any(len(s.get("character_ids") or []) >= 2 for s in shots if isinstance(s, dict))
    has_single_character = any(
        len(s.get("character_ids") or []) == 1 for s in shots if isinstance(s, dict)
    )
    if n_chars <= 1:
        cast_layout = "single"
        prefer_combined = False
        prefer_split = False
    elif multi and has_single_character:
        cast_layout = "hybrid"
        prefer_combined = True
        prefer_split = True
    elif multi:
        cast_layout = "combined"
        prefer_combined = True
        prefer_split = False
    else:
        cast_layout = "split"
        prefer_combined = False
        prefer_split = True

    return {
        "target_clip_count": budget,
        "cast_layout": cast_layout,
        "prefer_combined_cast": prefer_combined,
        "prefer_split_cast": prefer_split,
    }


def _normalize_shot_crowd(raw: Any) -> dict[str, Any]:
    """Carry the agent's per-shot crowd decision, preserving the tri-state.

    The storyboard agent decides crowd presence from meaning, in whatever
    language the shot was written. Python only normalizes; it never inspects
    the prose. ``present`` stays ``None`` when the agent declared nothing so
    downstream emits no crowd sentence instead of asserting the set is empty.
    """
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {}
    present = raw.get("present")
    if isinstance(present, bool):
        out["present"] = present
    else:
        text = str(present).strip().lower()
        if text in {"", "none", "null", "unknown", "unspecified"}:
            out["present"] = None
        elif text in {"true", "yes", "present", "1"}:
            out["present"] = True
        elif text in {"false", "no", "absent", "0"}:
            out["present"] = False
        else:
            out["present"] = None
    for key in ("density", "disposition", "placement", "note", "hold"):
        value = str(raw.get(key) or "").strip()
        if value:
            out[key] = value[:240]
    return out


_BLOCKING_ZONES = frozenset({"left", "center", "right", "foreground", "background"})


def _normalize_shot_blocking(
    raw: Any,
    *,
    valid_ids: set[str],
    by_name: dict[str, str],
) -> dict[str, Any]:
    """Carry the director's declared staging; Python never invents geometry.

    Positions keep the declared zone/facing/pose/adjacency/gaze with cast
    refs resolved to ids. Unknown refs are dropped, and an empty result
    means "nothing declared" — downstream then leaves staging unstated
    instead of fabricating zones or a default facing.
    """
    if not isinstance(raw, dict):
        return {}
    positions: list[dict[str, Any]] = []
    for pos in raw.get("positions") or []:
        if not isinstance(pos, dict):
            continue
        cid = resolve_cast_token(
            pos.get("character_id") or pos.get("id") or pos.get("name") or "",
            valid_ids=valid_ids,
            by_name=by_name,
        )
        if not cid:
            continue
        entry: dict[str, Any] = {"character_id": cid}
        zone = str(pos.get("zone") or "").strip().lower()
        if zone in _BLOCKING_ZONES:
            entry["zone"] = zone
        for key in ("facing", "pose", "landmark", "world_side"):
            text = str(pos.get(key) or "").strip()
            if text:
                entry[key] = text[:160]
        for key in ("next_to", "looks_at", "talks_to"):
            ref = resolve_cast_token(pos.get(key) or "", valid_ids=valid_ids, by_name=by_name)
            if ref and ref != cid:
                entry[key] = ref
        positions.append(entry)
    if not positions:
        return {}
    out: dict[str, Any] = {"positions": positions}
    if raw.get("camera_facing") in ("north", "east", "south", "west"):
        out["camera_facing"] = raw["camera_facing"]
    landmark = str(raw.get("landmark") or "").strip()
    if landmark:
        out["landmark"] = landmark[:120]
    return out


def _scene_name_is_placeholder(name: str, scene_id: str) -> bool:
    """True when a scene "name" is just its id (``set_1``, ``scene_2``)."""
    value = str(name or "").strip().casefold()
    sid = str(scene_id or "").strip().casefold()
    if not value:
        return True
    if value == sid and (value.isdecimal() or (len(value) >= 16 and all(c in "0123456789abcdef-" for c in value))):
        return True
    return value.rstrip("0123456789").rstrip(" _-") in {"set", "scene", "setting"} and value[-1].isdecimal()


def _extract_json_object(text: str) -> dict[str, Any] | None:
    """Parse the first JSON object from model output.

    Tolerates reasoning blocks, markdown fences, leading prose, trailing chatter,
    and raw newlines inside strings so slight messiness does not force a
    heuristic fallback.
    """
    raw = str(text or "").strip()
    index = raw.lower().rfind("</think>")
    if index >= 0:
        raw = raw[index + len("</think>"):].strip()
    if not raw:
        return None
    unfenced = raw
    _, marker, payload = raw.partition("```")
    if marker:
        unfenced = payload.partition("```")[0].strip()
        if unfenced[:4].casefold() == "json":
            unfenced = unfenced[4:].strip()
    parsed = _parse_json_object(unfenced)
    if parsed is None and unfenced != raw:
        # A fence inside a JSON string value cuts the fence match short.
        parsed = _parse_json_object(raw)
    return parsed


def _parse_json_object(raw: str) -> dict[str, Any] | None:
    def _as_dict(value: Any) -> dict[str, Any] | None:
        return value if isinstance(value, dict) else None

    try:
        return _as_dict(json.loads(raw, strict=False))
    except json.JSONDecodeError:
        pass

    start = raw.find("{")
    if start < 0:
        return None

    try:
        data, _end = json.JSONDecoder(strict=False).raw_decode(raw[start:])
        return _as_dict(data)
    except json.JSONDecodeError:
        pass

    # Brace-balanced fallback when raw_decode fails on lightly broken JSON tails.
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(raw)):
        ch = raw[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                chunk = raw[start:i + 1]
                try:
                    return _as_dict(json.loads(chunk, strict=False))
                except json.JSONDecodeError:
                    return None
    return None


_REFERENCE_SUBJECTS = {
    "character": "character",
    "person": "character",
    "human": "character",
    "portrait": "character",
    "people": "character",
    "人物": "character",
    "角色": "character",
    "人像": "character",
    "scene": "scene",
    "place": "scene",
    "location": "scene",
    "environment": "scene",
    "background": "scene",
    "setting": "scene",
    "场景": "scene",
    "地点": "scene",
    "环境": "scene",
    "object": "object",
    "product": "object",
    "prop": "object",
    "item": "object",
    "goods": "object",
    "sku": "object",
    "产品": "object",
    "物品": "object",
    "道具": "object",
    "商品": "object",
}


def _reference_subject(value: Any) -> str:
    text = str(value or "").strip().lower()
    if text in _REFERENCE_SUBJECTS:
        return _REFERENCE_SUBJECTS[text]
    for token, subject in _REFERENCE_SUBJECTS.items():
        if token and token in text:
            return subject
    return ""


def _reference_reads(parsed: dict[str, Any]) -> list[dict[str, Any]]:
    """Keep only image routes the model actually assigned after seeing the files."""
    raw = parsed.get("reference_reads")
    if not isinstance(raw, list):
        raw = parsed.get("reads")
    if not isinstance(raw, list):
        return []
    reads: list[dict[str, Any]] = []
    for index, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            continue
        subject = _reference_subject(item.get("subject") or item.get("kind") or item.get("type"))
        from jiuwenswarm.server.runtime.designer.pipeline.reference_led import (
            absorb_reference_read,
        )

        read = absorb_reference_read(item, index, subject)
        if read is None:
            continue
        reads.append(read)
    return reads


def _normalize_llm_analysis(
    parsed: dict[str, Any],
    base: dict[str, Any],
    *,
    allow_empty_cast: bool = False,
) -> dict[str, Any] | None:
    characters = parsed.get("characters") if isinstance(parsed.get("characters"), list) else []
    scenes = parsed.get("scenes") if isinstance(parsed.get("scenes"), list) else []
    shots = parsed.get("clips") if isinstance(parsed.get("clips"), list) else []
    if allow_empty_cast and len(shots) < 1:
        shots = [
            {
                "clip_index": 1,
                "action": str(base.get("user_prompt") or "")[:500],
                "setting_id": "set_1",
            }
        ]
    if (not allow_empty_cast and len(characters) < 1) or len(shots) < 1:
        return None
    from jiuwenswarm.server.runtime.designer.pipeline.clothing_lock import appearance, normalize_clothing_parts
    from jiuwenswarm.server.runtime.designer.pipeline.source_requirements import _mentions_name

    norm_chars: list[dict[str, Any]] = []
    for i, ch in enumerate(characters, start=1):
        if not isinstance(ch, dict):
            continue
        name = str(ch.get("name") or f"Character {i}")
        desc = str(ch.get("description") or ch.get("name") or "")
        entry: dict[str, Any] = {
            "id": str(ch.get("id") or f"char_{i}"),
            "name": name,
            "description": desc,
            "match_terms": [name.casefold()],
        }
        if attrs := appearance(ch):
            entry["identity_attrs"] = attrs
        parts = normalize_clothing_parts(ch.get("clothing_parts"))
        if parts:
            entry["clothing_parts"] = parts
        source_name = ch.get("source_name")
        if isinstance(source_name, str) and source_name.strip() and _mentions_name(str(base.get("user_prompt") or ""), source_name.strip()):
            entry["aliases"] = [source_name.strip()]
        entry.update(cast_form="group" if ch.get("cast_form") == "group" else "single")
        if ch.get("cast_group_size"):
            entry["cast_group_size"] = str(ch["cast_group_size"])[:40]
        norm_chars.append(entry)
    if not norm_chars and not allow_empty_cast:
        return None
    valid_ids, by_name = _cast_id_maps(norm_chars)
    norm_scenes: list[dict[str, Any]] = []
    for i, sc in enumerate(scenes, start=1):
        if not isinstance(sc, dict):
            continue
        sid = str(sc.get("id") or f"scene_{i}")
        name = str(sc.get("name") or "").strip()
        desc = str(sc.get("description") or "").strip()
        if not name or _scene_name_is_placeholder(name, sid):
            # A name equal to the id carries no place information; the video
            # prompt quotes it, so prefer the description over the bare id.
            name = desc or ""
        norm_scenes.append(
            {
                "id": sid,
                "name": name,
                "description": desc,
                **({"anchors": sc["anchors"]} if isinstance(sc.get("anchors"), dict) else {}),
                **({"scene_card": False} if sc.get("scene_card") is False else {}),
                **({"fixed_features": [v for v in sc["fixed_features"] if isinstance(v, str)]}
                   if isinstance(sc.get("fixed_features"), list) else {}),
                **{k: sc[k].strip() for k in ("physical_id", "access_path", "enclosure") if isinstance(sc.get(k), str)},
            }
        )
    norm_shots: list[dict[str, Any]] = []
    for i, sh in enumerate(shots, start=1):
        if not isinstance(sh, dict):
            continue
        cids = resolve_cast_token_list(
            sh.get("character_ids") or [],
            valid_ids=valid_ids,
            by_name=by_name,
        )
        # Fail closed: never invent round-robin cast when the shot omitted ids.
        ensemble = resolve_cast_token_list(
            sh.get("ensemble_cast_ids") or sh.get("character_ids") or [],
            valid_ids=valid_ids,
            by_name=by_name,
        ) or list(cids)
        featured = resolve_cast_token_list(
            sh.get("featured_cast_ids") or [],
            valid_ids=valid_ids,
            by_name=by_name,
        ) or list(cids[:1])
        exiting = resolve_cast_token_list(
            sh.get("exiting_character_ids") or [],
            valid_ids=valid_ids,
            by_name=by_name,
        )
        on_screen = resolve_cast_token_list(
            sh.get("on_screen")
            or sh.get("visible_cast_ids")
            or sh.get("featured_cast_ids")
            or [],
            valid_ids=valid_ids,
            by_name=by_name,
        )
        # Fail closed: do not promote full character_ids / ensemble when on_screen absent.
        if not on_screen:
            on_screen = resolve_cast_token_list(
                (sh.get("character_ids") or [])[:1],
                valid_ids=valid_ids,
                by_name=by_name,
            )
        offscreen_ids = resolve_cast_token_list(
            sh.get("offscreen") or sh.get("off_screen_cast_ids") or [],
            valid_ids=valid_ids,
            by_name=by_name,
        )
        offscreen = [cid for cid in offscreen_ids if cid not in on_screen]
        cast_actions: dict[str, str] = {}
        raw_actions = sh.get("cast_actions") or sh.get("doing")
        if isinstance(raw_actions, dict):
            for k, v in raw_actions.items():
                cid = resolve_cast_token(k, valid_ids=valid_ids, by_name=by_name)
                if cid and str(v or "").strip():
                    cast_actions[cid] = str(v).strip()[:240]
        strategy = str(sh.get("clip_strategy") or "").strip()
        crowd = _normalize_shot_crowd(
            sh.get("crowd_spec") if isinstance(sh.get("crowd_spec"), dict) else sh.get("crowd_lock")
        )
        only_scene = norm_scenes[0]["id"] if len(norm_scenes) == 1 else f"set_{i}"
        setting_id = str(sh.get("setting_id") or sh.get("scene_id") or only_scene).strip()
        # Prefer on_screen as the drawn cast for this shot.
        cids = list(on_screen) or cids
        entry: dict[str, Any] = {
            "clip_index": i,
            "title": str(sh.get("title") or ""),
            "action": str(sh.get("action") or "")[:500],
            "camera": str(sh.get("camera") or "medium / eye-level"),
            "character_ids": cids,
            "on_screen": on_screen or list(cids),
            "visible_cast_ids": on_screen or list(cids),
            "offscreen": offscreen,
            "off_screen_cast_ids": offscreen,
            "ensemble_cast_ids": ensemble,
            "featured_cast_ids": featured,
            "exiting_character_ids": exiting,
            "setting_id": setting_id or f"set_{i}",
            "clip_prompt": str(sh.get("clip_prompt") or sh.get("action") or "")[:600],
            "timeline": str(sh.get("timeline") or f"{(i - 1) * 2:.1f}-{i * 2:.1f}s"),
        }
        for field in ("start_state", "end_state", "state_beats", "story_thread", "opening_prop_owners",
                      "walk_path", "absent_prop_ids"):
            if field in sh:
                entry[field] = sh[field]
        if cast_actions:
            entry["cast_actions"] = cast_actions
        from jiuwenswarm.server.runtime.designer.pipeline.storyboard_clip_state import (
            emotion_label,
        )

        labeled = emotion_label(sh.get("emotion") or sh.get("beat"))
        if labeled:
            entry["emotion"] = labeled
        irreversible = str(sh.get("irreversible") or "").strip()
        if irreversible:
            entry["irreversible"] = irreversible[:160]
        if isinstance(sh.get("cast_states"), dict) and sh.get("cast_states"):
            entry["cast_states"] = sh["cast_states"]
        if strategy in {"compose_from_character_specs", "edit_prior_image"}:
            entry["clip_strategy"] = "compose_from_character_specs"
        if crowd:
            entry["crowd_spec"] = crowd
        blocking = _normalize_shot_blocking(
            sh.get("blocking"),
            valid_ids=valid_ids,
            by_name=by_name,
        )
        if blocking:
            entry["blocking"] = blocking
        from jiuwenswarm.common.schema.designer_node_labels import derive_clip_name

        entry["title"] = derive_clip_name(entry, fallback_index=i)
        norm_shots.append(entry)
    if not norm_shots:
        return None
    # Every shot's setting must be a named scene: the scene image and the clip
    # binding are built from it, and there is no honest place to invent here.
    named_scene_ids = {sc["id"] for sc in norm_scenes if sc["name"]}
    unnamed = sorted({str(sh["setting_id"]) for sh in norm_shots} - named_scene_ids)
    if unnamed and not (allow_empty_cast and not norm_scenes):
        logger.warning("Designer analysis has shots without a named scene: %s", ", ".join(unnamed))
        return None
    audio = parsed.get("audio") if isinstance(parsed.get("audio"), dict) else base.get("audio")
    try:
        tsc = int(parsed.get("target_clip_count") or 0)
    except (TypeError, ValueError):
        tsc = 0
    from jiuwenswarm.common.schema.designer_node_labels import derive_story_name

    story_name = derive_story_name(
        analysis={
            "story_name": parsed.get("story_name") or parsed.get("film_title") or parsed.get("title"),
            "title": parsed.get("title"),
        },
        prompt=str(base.get("user_prompt") or base.get("summary") or ""),
        graph_title=str(parsed.get("story_name") or ""),
    )
    user_prompt = str(base.get("user_prompt") or base.get("summary") or "")
    from jiuwenswarm.server.runtime.designer.media_model_playbook import (
        default_style_lock,
        is_default_style_look,
    )

    # Explicit user language is authoritative. Otherwise accept the Director's
    # inferred style, and finally use the product's cartoonish default.
    user_style = default_style_lock(user_prompt)
    raw_style = parsed.get("style_lock")
    visual_style = str(
        parsed.get("visual_style")
        or parsed.get("style")
        or (raw_style if isinstance(raw_style, str) else "")
        or ""
    ).strip()
    if not is_default_style_look(user_style.get("look")):
        style_lock = user_style
    elif isinstance(raw_style, dict) and any(str(v or "").strip() for v in raw_style.values()):
        style_lock = {
            str(k): str(v)[:280]
            for k, v in raw_style.items()
            if str(v or "").strip()
        }
    elif visual_style:
        style_lock = default_style_lock(visual_style)
        if is_default_style_look(style_lock.get("look")):
            style_lock["look"] = visual_style[:280]
            style_lock["medium"] = "brief_specified"
    else:
        style_lock = user_style
    decisions = _director_pipeline_decisions(user_prompt, norm_chars, norm_shots)
    decisions["angle_coverage"] = parsed.get("angle_coverage") is True
    heuristic_budget = int(decisions["target_clip_count"])
    explicit = parsed.get("requested_clip_count")
    if type(explicit) is not int or explicit < 1:
        explicit = 0
    # The user's explicit N-shot is the only ceiling. Otherwise keep every shot.
    # Heuristic budget is only a fallback when the model returned no shots.
    if explicit >= 1:
        decisions["target_clip_count"] = max(1, explicit)
    elif norm_shots:
        decisions["target_clip_count"] = max(1, len(norm_shots))
    elif tsc >= 1:
        decisions["target_clip_count"] = tsc
    else:
        decisions["target_clip_count"] = heuristic_budget
    # Honor explicit LLM layout only when it matches co-appearance reality.
    raw_layout = str(parsed.get("cast_layout") or "").strip().lower()
    if raw_layout in {"single", "split", "combined", "hybrid"}:
        multi = any(len(s.get("character_ids") or []) >= 2 for s in norm_shots)
        if raw_layout == "combined" and multi:
            decisions["cast_layout"] = "combined"
            decisions["prefer_combined_cast"] = True
            decisions["prefer_split_cast"] = False
        elif raw_layout == "hybrid" and multi:
            decisions["cast_layout"] = "hybrid"
            decisions["prefer_combined_cast"] = True
            decisions["prefer_split_cast"] = True
        elif raw_layout == "split" and len(norm_chars) > 1 and not multi:
            decisions["cast_layout"] = "split"
            decisions["prefer_combined_cast"] = False
            decisions["prefer_split_cast"] = True
        elif raw_layout == "single" and len(norm_chars) <= 1:
            decisions["cast_layout"] = "single"
            decisions["prefer_combined_cast"] = False
            decisions["prefer_split_cast"] = False
    # Prefer coverage-preserving selection over naive first-N truncate.
    ceiling = max(1, int(decisions["target_clip_count"]))
    if explicit < 1 and len(norm_shots) > ceiling:
        ceiling = len(norm_shots)
    decisions["target_clip_count"] = ceiling
    norm_shots = _select_clips_for_budget(norm_shots, ceiling, norm_chars)
    layout_decisions = _director_pipeline_decisions(user_prompt, norm_chars, norm_shots)
    for key in ("cast_layout", "prefer_combined_cast", "prefer_split_cast"):
        if key in layout_decisions:
            decisions[key] = layout_decisions[key]
    # Keep LLM-owned N after layout refresh (do not re-clamp to heuristic 2–4).
    if explicit >= 1:
        decisions["target_clip_count"] = max(1, explicit)
    else:
        decisions["target_clip_count"] = max(1, len(norm_shots) or ceiling)
    if len(norm_shots) > int(decisions["target_clip_count"]):
        norm_shots = norm_shots[: int(decisions["target_clip_count"])]
    from jiuwenswarm.server.runtime.designer.pipeline.storyboard_clip_state import (
        ensure_clip_start_end_states,
    )

    norm_shots = ensure_clip_start_end_states(norm_shots, movable_props=parsed.get("movable_props"))
    out: dict[str, Any] = {
        "schema_version": "designer-script-analysis.v1",
        "source": "llm",
        "story_name": story_name,
        "characters": norm_chars,
        "scenes": norm_scenes,
        "movable_props": [dict(p) for p in parsed.get("movable_props") or []
                          if isinstance(p, dict) and isinstance(p.get("name"), str) and p["name"].strip()],
        "clips": norm_shots,
        "style_lock": style_lock,
        "audio": audio,
        "scene_consistency_mode": "scene_specs_plus_clips",
        "summary": str(parsed.get("summary") or "")[:500]
        or f"{len(norm_chars)} characters, {len(norm_shots)} shots",
        **decisions,
    }
    from jiuwenswarm.server.runtime.designer.pipeline.source_requirements import initialize_source_record

    initialize_source_record(user_prompt, out, parsed.get("source_requirements"))
    reads = _reference_reads(parsed)
    if reads:
        out["reference_reads"] = reads
    try:
        tds = int(parsed.get("target_duration_sec") or 0)
    except (TypeError, ValueError):
        tds = 0
    if 1 <= tds <= 30:
        out["target_duration_sec"] = tds
    from jiuwenswarm.server.runtime.designer.pipeline.scene_scope import canonicalize_settings

    canonicalize_settings(out)
    return out


async def analyze_creative_brief(
    prompt: str,
    *,
    timeout_sec: float = _DEFAULT_LLM_TIMEOUT_SEC,
    reference_images: list[str] | None = None,
    motion_reference: bool = False,
    film_duration_sec: int | None = None,
) -> dict[str, Any]:
    """LLM cast/shot analysis. Designer requires a configured chat model.

    ``film_duration_sec`` is the runtime the user asked for (see ``media_intent``).
    It only steers how many shots the plan spans; clips keep their own timelines.
    """
    from jiuwenswarm.server.runtime.designer.model_tools import (
        DesignerLlmError,
        LLM_API_ERROR,
        call_model_tool,
        model_text_or_raise,
    )
    from jiuwenswarm.server.runtime.designer.pipeline.clothing_lock import CLOTHING_PARTS_RULE
    from jiuwenswarm.server.runtime.designer.pipeline.content_language import (
        POSITIVE_VISUAL_RULE,
        authoring_language_rule,
        current_content_language,
    )

    language_rules = authoring_language_rule(current_content_language()) + POSITIVE_VISUAL_RULE

    # Only authored cast and shots enter the graph.
    base = {
        "user_prompt": prompt,
        "summary": (prompt or "")[:500],
        "scenes": [],
        "audio": {},
    }

    duration_sec = int(film_duration_sec or 0)
    started_at = time.monotonic()
    attempt = 1
    try:

        story_enrichment_rule = (
            "Treat explicit user facts and constraints as authoritative. When the request is "
            "sparse (for example only a topic, format, and duration), creatively develop the "
            "unspecified content into a coherent video concept instead of repeating the premise. "
            "Give the film a clear progression and payoff: for narrative/celebration content use "
            "setup → development/turn → climax or emotional payoff; for advertising use "
            "hook → desire/problem → product demonstration or proof → payoff/CTA. "
            "Create enough distinct visual shots to earn the requested runtime; every shot must "
            "advance the idea, reveal new information, or change the emotional state. No filler, "
            "duplicate actions, or same-moment camera coverage presented as new content. "
            "Use one emotion curve and exactly one climax. Each shot needs emotion "
            "(setup, rise, climax, or release) and irreversible (what is newly true at the end). "
            "Each independently renderable row records opening and closing prop_owners, timed state_beats "
            "(time, action, visible_parts, prop_owners, prop_hands, prop_locations, prop_states, final pose). "
            f"{STAGING_RULE}"
            "Use scene or the container ID as physical holder after release, clear the released grip, "
            "and record the resting location. Use story_thread for parallel action "
            "or flashbacks. Set actor positions against room landmarks for this camera. cast_states may change clothing or "
            "emotion for that shot; face identity stays the character description. "
        )
        shot_count_rule = (
            "Set angle_coverage=true only for requested same-moment angles. Set requested_clip_count only for an explicit user count. Use positive integers. "
            "Set cast_form=single or group and cast_group_size on each character. "
            "Shots are consecutive TIME windows that concatenate to the film. "
            "Each shot.action describes ONLY that window — do not paste the user prompt "
            "into actions and do not restage the whole story from a new camera "
            "(angle coverage only if the user asked for multi-cam / same-moment angles). "
            "New setting_id / hard cut / clothing / on-screen cast change → new shot. "
            "Qwen image: lock identity+clothing; first setting clip = compose_from_character_specs, "
            "every shot uses its own cast, approved scene plate and storyboard row. "
            "Clip prompt = this shot's motion and camera only. "
            "Explicit user N-shot / N分镜 is the only shot ceiling. "
            "Do not drop shots to fit a fixed count. "
        )
        if duration_sec:
            duration_rule = (
                f"Film ~{duration_sec}s total: set target_duration_sec={duration_sec}. "
                "Each clip covers only its own advancing story window and may be as long as that window."
            )
        else:
            duration_rule = ""
        # Compact schema — long prompts make deepseek-flash return prose/empty.
        system = (
            "You are the Designer Director. Domain-agnostic. "
            + story_enrichment_rule
            + "Do not alter explicit people, places, brand facts, claims, or requested events. "
            "Extract every on-screen human into characters[], including unnamed people and groups. "
            "Group members who carry their own part of the story — a named person, a "
            "distinct role, or an individual the camera singles out (two chess elders, "
            "a lead dancer and her partner) — are SEPARATE characters, one id each, so "
            "each gets their own plate and shots can stage them individually. A "
            "background group that shares one look (villagers, soldiers, passers-by) "
            "is ONE character id for the whole group: describe the group as several "
            "distinct people with varied faces, ages, and postures inside one shared "
            "costume family — never one locked face copied onto many bodies. Put that "
            "id in on_screen on every shot where they are visible so later shots keep "
            "the same people. Do not leave them only in the action prose. "
            + CLOTHING_PARTS_RULE
            + "Per shot also lock staging: cast_actions (posture/doing), blocking positions "
            "(zone/facing), who looks_at whom, who talks_to whom, adjacency (next_to). "
            "Shots grouped by setting_id (different places = different setting_id). "
            "Crowd state belongs to the SETTING, not the shot. It covers unnamed "
            "extras, congregations, passers-by, audiences, and any group sharing one "
            "look, whether or not you also gave them a character id. Declare a "
            "crowd_spec object ONLY on the first shot of a setting_id to establish "
            "that setting's crowd — decide it in any language, from the shot's "
            "meaning, never by spot-checking keywords: "
            '"present": true when unnamed people are visible, false only when you are confident '
            'the setting is empty of them, null only when the shot genuinely does not establish one '
            'either way. "density" is a short free-text count such as "sparse", "a dozen", '
            '"dense". "placement" is "in_frame", "background", or "off_camera". "disposition" '
            'may override placement with "in_frame", "background_hold", "off_camera", "exited", '
            '"empty", or "unspecified". Later shots in the same setting omit '
            "crowd_spec and inherit the setting's crowd; declare it again only when "
            "the story itself changes the crowd (they gather, leave, or return), and "
            "that new declaration becomes the setting's state. Never invent a new "
            "crowd mid-setting and never clear one without showing them leave. "
            "scenes[]: one per setting_id; name is a real 2-6 word place label (never "
            "the id, never empty). Describe only permanent architecture, furniture and lighting. "
            "Put all population, character positions and actions in clips, portable objects in movable_props. "
            "Infer one film-wide visual style from the user's exact wording. Preserve "
            "non-English style cues verbatim. If no style can be inferred, use cartoonish "
            "animation with flat shapes, soft rendering, and rounded forms. "
            "NOT every character in every scene. Per shot: on_screen (visible), offscreen "
            "(in scene, not in frame), cast_actions {id: doing-what}. "
            + ("A motion upload guides movement only. Include nonhuman subjects needing their own "
               "reference sheets in characters, with stable IDs in on_screen. Use [] for a cast-free shot. "
               if motion_reference else "")
            + shot_count_rule
            + duration_rule
            + (
                "Attached images are image 1, image 2, ... in that order. Look at each one. "
                "If nobody appears in the requested video, use characters: []. "
                "Use scenes: [] when the uploaded image supplies the entire setting or the user "
                "wants only a plain backdrop without a scene card. If a setting is still listed for "
                "geography but the user wants no scene image generation, mark it scene_card=false. "
                "reference_reads.subject is character when the image is a person who will "
                "perform (map each identified characters[].id to its visual cue "
                "in character_matches) — default is use the "
                "file as-is, not an automatic character-sheet pass; "
                "scene when it is a place (set setting_id to the matching shot setting_id); "
                "object when it is a prop or product that must appear inside the clips. "
                if reference_images
                else ""
            )
            + " Output ONLY one JSON object (no markdown). "
            '{"story_name":"short film title any language",'
            '"style_lock":{"look":"...","medium":"..."},'
            '"characters":[{"id":"char_1","name":"...","description":"...","identity_attrs":{},'
                '"clothing_parts":{"top":"...","bottom":"...","outerwear":"","footwear":"...",'
                '"accessories":"","outfit":""}}],'
            '"clips":[{"clip_index":1,"title":"2-4 word clip name NEVER Shot N",'
            '"action":"...","camera":"...","on_screen":["char_1"],'
            '"offscreen":[],"cast_actions":{"char_1":"..."},'
            '"blocking":{"landmark":"...","positions":[{"character_id":"char_1",'
            '"zone":"left|center|right|foreground|background","facing":"...",'
            '"next_to":"char_2","looks_at":"char_2","talks_to":"char_2"}]},'
            '"featured_cast_ids":["char_1"],'
            '"ensemble_cast_ids":["char_1"],"setting_id":"set_1","clip_prompt":"...","timeline":"0-5s",'
            '"crowd_spec":{"present":true,"density":"sparse","placement":"background","note":"..."},'
            '"emotion":"setup","irreversible":"what is newly true at the end",'
            '"cast_states":{"char_1":{"wardrobe_override":"","visible_slots":[],"anchor_id":"","emotion":"","presence":"on_screen"}}}],'
            '"scenes":[{"id":"set_1","name":"2-6 word place label","description":"..."}],'
            '"target_clip_count":N'
            + (f',"target_duration_sec":{duration_sec}' if duration_sec else "")
            + (
                ',"reference_reads":[{"slot":1,"subject":"character",'
                '"character_matches":{"char_1":"person on the left"},"setting_id":""}]'
                if reference_images
                else ""
            )
            + "}"
        )

        async def _call(*, reinforce_json: bool = False) -> dict[str, Any] | None:
            """Return normalized LLM analysis, or None on soft failure (caller retries)."""
            sys_msg = system
            payload: dict[str, Any] = {
                "user_prompt": prompt,
                "instructions": "JSON only. Every on-screen person and recurring group is a character.",
            }
            if reinforce_json:
                sys_msg = (
                    "Output ONLY one JSON object starting with '{'. "
                    + story_enrichment_rule
                    + "The shots must be distinct, sequential content shots that fill the "
                    "requested duration without repetition. "
                    '{"style_lock":{"look":"...","medium":"..."},'
                    '"characters":[{"id":"char_1","name":"...","description":"...","identity_attrs":{},'
                    '"clothing_parts":{"top":"...","bottom":"...","outerwear":"","footwear":"...",'
                    '"accessories":"","outfit":""}}],'
                    '"clips":[{"clip_index":1,"action":"...","camera":"...",'
                    '"character_ids":["char_1"],"ensemble_cast_ids":["char_1"],'
                    '"featured_cast_ids":["char_1"],"setting_id":"set_1",'
                    '"blocking":{"landmark":"...","positions":[{"character_id":"char_1",'
                    '"zone":"center","facing":"...","looks_at":"char_2"}]},'
                    '"clip_prompt":"...","timeline":"0-5s",'
                    '"crowd_spec":{"present":true,"density":"sparse","placement":"background"}}],'
                    '"scenes":[{"id":"set_1","name":"2-6 word place label","description":"..."}]}'
                )
                payload["retry"] = True
            from jiuwenswarm.server.runtime.designer.pipeline.source_requirements import EXTRACTION_RULE

            schema = (
                '"source_requirements":[{"clause":"exact user sentence","property":"wardrobe",'
                '"subject":"source name","value":"exact substring","garment_slot":"...","baseline":true,"first_shot":null,"last_shot":null}],'
                '"movable_props":[{"id":"prop_1","name":"source noun phrase","quantity":1,'
                '"aliases":["translated name"],"description":"appearance only"}],'
            )
            sys_msg = sys_msg.replace('"characters":[{', schema + '"characters":[{', 1)
            sys_msg += language_rules + EXTRACTION_RULE + (
                " Return both arrays at the top level. Include portable, transferred or concealed props in "
                "movable_props. Use their IDs throughout. Keep these out of permanent scene descriptions. "
                "Keep fixed furniture and fixtures in their own scene. Preserve the source name as source_name."
            )
            result = await call_model_tool(
                prompt=json.dumps(payload, ensure_ascii=False),
                system=sys_msg,
                max_tokens=32768,
                images=list(reference_images or []) or None,
            )
            if result.get("unavailable") or result.get("ok") is False or result.get("fallback"):
                raise DesignerLlmError.from_call_result(result)
            text = model_text_or_raise(result)
            parsed = _extract_json_object(text)
            if not parsed:
                logger.info(
                    "LLM script analysis returned non-JSON (len=%s); soft-fail",
                    len(text),
                )
                return None
            chars = parsed.get("characters") if isinstance(parsed.get("characters"), list) else []
            placeholder = False
            for ch in chars:
                if not isinstance(ch, dict):
                    continue
                name = str(ch.get("name") or "").strip()
                if name in {"", "...", "…", "string", "name"}:
                    placeholder = True
                    break
            allow_empty_cast = bool(reference_images) or (
                motion_reference and parsed.get("characters") == [] and isinstance(parsed.get("clips"), list)
                and bool(parsed["clips"]) and isinstance(parsed.get("scenes"), list) and bool(parsed["scenes"])
            )
            if placeholder or (not chars and not allow_empty_cast):
                logger.info("LLM script analysis looked like schema echo; soft-fail")
                return None
            if duration_sec:
                parsed.setdefault("target_duration_sec", duration_sec)
            normalized = _normalize_llm_analysis(
                parsed, base, allow_empty_cast=allow_empty_cast
            )
            if not normalized:
                return None
            if duration_sec and normalized.get("clips"):
                shots_n = list(normalized["clips"])
                n = max(1, len(shots_n))
                for i, shot in enumerate(shots_n, start=1):
                    shot["clip_index"] = i
                    if not str(shot.get("timeline") or "").strip():
                        half = float(duration_sec) / n
                        shot["timeline"] = f"{(i - 1) * half:.1f}-{i * half:.1f}s"
                normalized["clips"] = shots_n
                normalized["target_duration_sec"] = duration_sec
                normalized["target_clip_count"] = len(shots_n)
            normalized["source"] = "llm"
            return normalized

        # Prefer LLM; one reinforce if first reply empty/non-JSON (max 2 attempts).
        # Billing / credential failures raise immediately (no second attempt).
        first = await asyncio.wait_for(_call(), timeout=max(3.0, float(timeout_sec)))
        if isinstance(first, dict) and first.get("source") == "llm":
            return first
        remaining = max(8.0, float(timeout_sec) * 0.4)
        attempt = 2
        second = await asyncio.wait_for(_call(reinforce_json=True), timeout=remaining)
        if isinstance(second, dict) and second.get("source") == "llm":
            return second
        raise DesignerLlmError(
            "Chat model did not return a usable cast/shot analysis.",
            code=LLM_API_ERROR,
        )
    except DesignerLlmError:
        raise
    except asyncio.TimeoutError as exc:
        elapsed = time.monotonic() - started_at
        logger.info(
            "LLM script analysis timed out after %.1fs (attempt %d, budget %.0fs)",
            elapsed,
            attempt,
            timeout_sec,
        )
        detail = (
            "the first reply was not usable JSON and the retry did not finish in time"
            if attempt > 1
            else "no reply arrived in time"
        )
        raise DesignerLlmError(
            f"Chat model timed out after {elapsed:.0f}s during script analysis ({detail}).",
            code=LLM_API_ERROR,
        ) from exc
    except Exception as exc:  # noqa: BLE001
        logger.info("LLM script analysis failed: %s", exc)
        raise DesignerLlmError(
            f"Chat model request failed during script analysis: {exc}",
            code=LLM_API_ERROR,
        ) from exc


