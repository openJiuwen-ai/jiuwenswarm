# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Clip spec policies — domain-agnostic (any brief / any setting).

Plan A commercial path (ensemble_master / setting-master):
  Per setting_id, the FIRST clip spec is a MASTER image that GENERATES the environment
  together with ALL named cast who appear in that setting (clearly visible, blocked).
  No scene specs template. Character spec sheets = identity locks only (few Image-N slots).
  Later same-set clip specs EDIT the prior/master (reframe / zoom / pose / exits).
  New setting_id → new master with that setting's ensemble, then edit again.

Plan B (setting_master): shot-1 master with featured cast; later edit prior.
"""

from __future__ import annotations

from typing import Any


def _is_prop_character(character: dict[str, Any]) -> bool:
    return bool(character.get("is_prop")) or str(character.get("cast_kind") or "") in {"brand_mascot", "prop"}


def compute_setting_ensembles(
    shots: list[dict[str, Any]],
    characters: list[dict[str, Any]] | None = None,
) -> dict[str, list[str]]:
    """setting_id → ordered unique human character ids who appear in any shot there."""
    prop_chars = {
        str(c.get("id"))
        for c in (characters or [])
        if isinstance(c, dict) and c.get("id") and _is_prop_character(c)
    }
    by_set: dict[str, list[str]] = {}
    for shot in shots:
        if not isinstance(shot, dict):
            continue
        sid = str(shot.get("setting_id") or "set_1").strip() or "set_1"
        bucket = by_set.setdefault(sid, [])
        prop_ids = {str(x) for x in (shot.get("prop_ids") or []) if str(x)} | prop_chars
        sources = (
            list(shot.get("ensemble_cast_ids") or [])
            + list(shot.get("compose_cast_ids") or [])
            + (
                list(shot.get("character_ids") or [])
                + list(shot.get("on_screen") or [])
                + list(shot.get("visible_cast_ids") or [])
                + list(shot.get("offscreen") or [])
                + list(shot.get("off_screen") or [])
                + list(shot.get("off_screen_cast_ids") or [])
                + list(shot.get("featured_cast_ids") or [])
            )
        )
        for cid in sources:
            c = str(cid).strip()
            if c and c not in bucket and c not in prop_ids:
                bucket.append(c)
    return by_set


def identity_ref_priority(
    *,
    ensemble: list[str],
    featured: list[str],
    limit: int | None = None,
) -> list[str]:
    """Order identity refs: featured first, then rest of ensemble.

    Compose clip specs must keep **every** ensemble character spec available as a graph
    reference (no hard 3-cap). Callers that need a tight Image-N budget may
    pass an explicit ``limit``.
    """
    if limit is None:
        lim = max(1, len(ensemble) or len(featured) or 1)
    else:
        lim = max(1, int(limit or 1))
    out: list[str] = []
    for cid in list(featured) + list(ensemble):
        c = str(cid).strip()
        if c and c not in out:
            out.append(c)
        if len(out) >= lim:
            break
    return out


_CROWD_DISPOSITIONS = frozenset(
    {
        "in_frame",
        "background_hold",
        "off_camera",
        "exited",
        "empty",
        "unspecified",
        # A group that left earlier returns: infer_crowd_state treats it as
        # present again, so the whitelist must not drop it.
        "returned",
    }
)
_CROWD_PLACEMENTS = frozenset({"in_frame", "background", "off_camera"})
_PLACEMENT_DISPOSITION = {
    "in_frame": "in_frame",
    "background": "background_hold",
    "off_camera": "off_camera",
}
_CROWD_RULE = (
    "CROWD LOCK: keep the crowd the storyboard agent declared for this shot. "
    "If the agent reported the first clip spec of this setting shows a crowd/extras/"
    "congregation, EVERY later same-setting clip spec must keep that same group "
    "(count, placement, wardrobe vibe) unless the storyboard says they exit/disperse. "
    "NEVER invent a new crowd mid-setting; NEVER erase a locked crowd without showing them leave."
)


def _tri_state(value: Any) -> bool | None:
    """Agent-declared presence; ``None`` means the agent did not decide."""
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"", "none", "null", "unknown", "unspecified"}:
        return None
    if text in {"true", "yes", "present", "1"}:
        return True
    if text in {"false", "no", "absent", "0"}:
        return False
    return None


def crowd_present_label(value: Any) -> str:
    """One wording for a tri-state crowd decision, shared by every prompt path.

    ``present`` is legitimately ``None`` when nobody decided; printing the
    literal ``None`` into a model prompt has no stable meaning, so both the
    staging prompt and the clip prompt say ``unspecified``.
    """
    state = _tri_state(value)
    if state is None:
        return "unspecified"
    return "true" if state else "false"


def _crowd_lock_for_setting(
    shot: dict[str, Any],
    *,
    is_first_of_set: bool,
    prev_crowd: dict[str, Any] | None,
) -> dict[str, Any]:
    """Resolve this shot's crowd lock as SETTING state, not per-shot state.

    The storyboard declares crowd_spec on the first shot of a setting to
    establish that setting's crowd; later shots omit it and inherit the
    setting's lock unchanged. A fresh declaration mid-setting is a story
    event (crowd gathers/leaves/returns) and replaces the setting state.
    Crowd presence is a semantic, language-dependent judgement, so only the
    agent's declaration decides it — never prose scanning here — and the
    tri-state is preserved: when nothing was ever declared for the setting,
    ``present`` stays ``None`` so downstream emits no crowd sentence at all.

    ``is_first_of_set`` is retained for call-site compatibility.
    """
    prev = prev_crowd if isinstance(prev_crowd, dict) else {}
    declared = shot.get("crowd_spec") if isinstance(shot.get("crowd_spec"), dict) else {}
    if not declared and isinstance(shot.get("crowd_lock"), dict):
        declared = shot["crowd_lock"]

    if not declared and prev:
        # Undecided shot inside a decided setting: inherit the setting state.
        inherited: dict[str, Any] = {
            "present": _tri_state(prev.get("present")),
            "density": str(prev.get("density") or "").strip(),
            "disposition": str(prev.get("disposition") or "").strip(),
            "rule": _CROWD_RULE,
        }
        hold = str(prev.get("hold") or "").strip()
        if hold:
            inherited["hold"] = hold[:240]
        note = str(prev.get("note") or "").strip()
        if note:
            inherited["note"] = note[:240]
        return inherited

    present = _tri_state(declared.get("present"))
    density = str(declared.get("density") or "").strip()
    disposition = str(declared.get("disposition") or "").strip().lower()
    if disposition not in _CROWD_DISPOSITIONS:
        disposition = ""
    placement = str(declared.get("placement") or "").strip().lower()
    if placement not in _CROWD_PLACEMENTS:
        placement = ""
    if not disposition and placement:
        disposition = _PLACEMENT_DISPOSITION[placement]
    if present is None and disposition:
        present = disposition not in {"empty", "exited", "unspecified"}

    lock: dict[str, Any] = {
        "present": present,
        "density": density,
        "disposition": disposition,
        "rule": _CROWD_RULE,
    }
    hold = str(declared.get("hold") or "").strip()
    if hold:
        lock["hold"] = hold[:240]
    note = str(declared.get("note") or "").strip()
    if note:
        lock["note"] = note[:240]
    return lock


def _cid_list(raw: Any, *, exclude: set[str] | None = None) -> list[str]:
    ban = exclude or set()
    out: list[str] = []
    if not isinstance(raw, list):
        return out
    for item in raw:
        c = str(item).strip()
        if c and c not in ban and c not in out:
            out.append(c)
    return out


def _cast_actions_map(shot: dict[str, Any]) -> dict[str, str]:
    """Per-character doing-what for this shot (composer / storyboard authority)."""
    raw = shot.get("cast_actions") or shot.get("doing") or shot.get("character_actions")
    out: dict[str, str] = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            cid = str(k).strip()
            act = str(v or "").strip()
            if cid and act:
                out[cid] = act[:240]
        return out
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            cid = str(item.get("id") or item.get("character_id") or "").strip()
            act = str(item.get("action") or item.get("doing") or item.get("pose") or "").strip()
            if cid and act:
                out[cid] = act[:240]
    return out


def resolve_shot_cast_roles(
    shot: dict[str, Any],
    *,
    setting_ensemble: list[str],
    prop_ids: set[str],
) -> dict[str, list[str]]:
    """Per-shot visible / offscreen / absent — not every film character in every frame.

    - visible (on_screen): drawn in this clip spec
    - offscreen: in this setting but not in frame this shot
    - absent: film cast not in this setting at all (never drawn here)
    """
    ban = set(prop_ids)
    ensemble = [c for c in setting_ensemble if c not in ban]
    visible = _cid_list(
        shot.get("on_screen")
        or shot.get("visible_cast_ids")
        or shot.get("featured_cast_ids")
        or shot.get("character_ids"),
        exclude=ban,
    )
    offscreen = _cid_list(
        shot.get("offscreen")
        or shot.get("off_screen")
        or shot.get("off_screen_cast_ids"),
        exclude=ban,
    )
    # Fail closed: never promote the whole setting ensemble to on_screen.
    # Empty visible → featured-only or first explicit character_id, else [].
    if not visible:
        featured_only = _cid_list(shot.get("featured_cast_ids"), exclude=ban)
        visible = list(featured_only[:1]) if featured_only else []
    # Visible wins over offscreen if both listed.
    off_set = {c for c in offscreen if c not in visible}
    # Anyone in setting ensemble not visible → offscreen (still "in scene").
    for c in ensemble:
        if c not in visible and c not in off_set:
            off_set.add(c)
    offscreen = [c for c in offscreen if c in off_set] or sorted(off_set)
    # Keep storyboard order for visible; do NOT fall back to full ensemble.
    if ensemble:
        ens_set = set(ensemble)
        visible = [c for c in visible if c in ens_set] or [
            c for c in ensemble if c in set(visible)
        ]
        offscreen = [c for c in offscreen if c in ens_set and c not in visible]
    featured = _cid_list(
        shot.get("featured_cast_ids") or visible[:1],
        exclude=ban,
    )
    featured = [c for c in featured if c in visible] or list(visible[:1])
    return {
        "visible": visible,
        "offscreen": offscreen,
        "featured": featured,
        "ensemble": ensemble or list(dict.fromkeys(visible + offscreen)),
    }


def apply_compose_character_specs_setting_policy(analysis: dict[str, Any]) -> dict[str, Any]:
    """Per setting_id: first clip spec composes THIS SCENE's visible cast into a generated setting;
    later same-set clip specs edit that composed clip spec (architecture locked).

    Not every film character appears in every scene. Storyboard decides per shot who is
    visible, who is offscreen, and what each visible person is doing.
    """
    out = analysis if isinstance(analysis, dict) else {}
    shots = [s for s in (out.get("clips") or []) if isinstance(s, dict)]
    characters = [c for c in (out.get("characters") or []) if isinstance(c, dict)]
    by_id = {str(c.get("id")): c for c in characters if c.get("id")}
    prop_ids = {str(c.get("id")) for c in characters if c.get("id") and _is_prop_character(c)}
    all_human_ids = [
        str(c.get("id"))
        for c in characters
        if c.get("id") and str(c.get("id")) not in prop_ids
    ]
    ensembles = compute_setting_ensembles(shots, characters)
    # Do NOT force orphan cast into scene 1 visuals — character specs still come from characters[].
    out["setting_ensembles"] = ensembles
    # Scene specs are the geography lock for clip R2V (Qwen images).
    out["scene_consistency_mode"] = "scene_specs_plus_clips"

    # Distinct place text per setting_id (from scenes[] or first compose action).
    scenes = [s for s in (out.get("scenes") or []) if isinstance(s, dict)]
    scene_by_id = {str(s.get("id") or "").strip(): s for s in scenes if s.get("id")}
    setting_place: dict[str, str] = {}
    for sid, sc in scene_by_id.items():
        # The scene name is a short place label; the description is prose. The
        # video prompt quotes the name, so prefer it over the description.
        place = str(sc.get("name") or sc.get("description") or "").strip()
        if place:
            setting_place[sid] = place[:280]

    prev_set = ""
    crowd_by_set: dict[str, dict[str, Any]] = {}
    try:
        from jiuwenswarm.server.runtime.designer.pipeline.clip_scope import (
            user_asked_coverage,
        )

        coverage = user_asked_coverage(str(out.get("user_prompt") or ""))
    except Exception:  # noqa: BLE001
        coverage = False
    for i, shot in enumerate(shots, start=1):
        shot["clip_index"] = i
        sid = str(shot.get("setting_id") or "set_1").strip() or "set_1"
        setting_changed = bool(prev_set) and sid != prev_set
        is_first_of_set = (i == 1) or setting_changed or not prev_set

        roles = resolve_shot_cast_roles(
            shot,
            setting_ensemble=list(ensembles.get(sid) or []),
            prop_ids=prop_ids,
        )
        ensemble = roles["ensemble"]
        visible = roles["visible"]
        offscreen = roles["offscreen"]
        featured = roles["featured"]
        actions = _cast_actions_map(shot)
        # If no per-char actions, fall back to shared action line for featured.
        shared = str(shot.get("action") or shot.get("clip_prompt") or "").strip()
        if shared:
            for cid in visible:
                actions.setdefault(cid, shared[:240])

        shot["ensemble_cast_ids"] = ensemble
        shot["on_screen"] = list(visible)
        shot["visible_cast_ids"] = list(visible)
        shot["offscreen"] = list(offscreen)
        shot["off_screen_cast_ids"] = list(offscreen)
        shot["featured_cast_ids"] = featured
        shot["character_ids"] = list(visible)
        shot["cast_actions"] = actions
        # Compose scenes ONLY visible people; identity refs = visible (+ offscreen character specs optional).
        shot["compose_cast_ids"] = list(visible)
        shot["identity_ref_ids"] = identity_ref_priority(
            ensemble=list(dict.fromkeys(visible + offscreen)),
            featured=featured,
            limit=None,
        )
        _expand_blocking_to_visible(shot, visible, actions)

        crowd = _crowd_lock_for_setting(
            shot,
            is_first_of_set=is_first_of_set,
            prev_crowd=crowd_by_set.get(sid),
        )
        crowd_by_set[sid] = crowd
        shot["crowd_lock"] = crowd

        absent = [c for c in all_human_ids if c not in ensemble]
        # The place comes only from a named scene (or an authored shot setting
        # description). Inventing one from the action prose put a beat summary
        # where the video prompt quotes a place.
        place = setting_place.get(sid) or str(shot.get("setting_description") or "").strip()
        if place:
            shot["setting_description"] = place

        if is_first_of_set:
            shot["clip_strategy"] = "compose_from_character_specs"
            shot["same_setting_prior_edit"] = False
            shot["ensemble_master"] = False
            shot["is_scene_master"] = True
            other_sets = [s for s in setting_place if s != sid]
            distinct = (
                f"NEW SCENE `{sid}` — different scene from {', '.join(other_sets)}. "
                if other_sets
                else f"ESTABLISH SCENE `{sid}`. "
            )
            shot["scene_distinctness"] = (
                distinct
                + (f"Scene: {place}. " if place else "")
                + "Do not reuse architecture/landmarks from other setting_ids. "
                "Use this setting plate and this shot’s visible cast."
            )
        else:
            # Same setting: still compose from character specs (not edit prior image).
            # Consistency comes from shared scene_specs + prompt handoff from master clip spec.
            shot["clip_strategy"] = "compose_from_character_specs"
            shot["same_setting_prior_edit"] = False
            shot["ensemble_master"] = False
            shot["is_scene_master"] = False
            shot["setting_lock"] = {
                "setting_id": sid,
                "scene_name": place or setting_place.get(sid) or "",
                "rule": (
                    (
                        "SAME SCENE LOCK: compose again from character specs using the "
                        "scene specs and this storyboard row. Keep the setting geometry, "
                        "landmarks, crowd, and fixed props identical. Change ONLY camera view + "
                        "on_screen + cast_actions. Never invent new set dressing; never borrow "
                        "another setting_id."
                    )
                    if coverage
                    else (
                        "SAME SCENE LOCK: same scene, lighting, landmarks, and wardrobe. "
                        "This clip is the NEXT time window — film THIS shot's action only. "
                        "Do not restage the previous window from a new angle. Never borrow "
                        "another setting_id."
                    )
                ),
            }
            if str(shot.get("shot_relation") or "").lower() == "hard_cut":
                shot["setting_master_hard_cut"] = True

        # Angle orbit only when the user asked for coverage. Otherwise each clip
        # is its own time window, not front/left/right of one empty action.
        view_cycle = ("front", "left", "right", "side", "top", "bottom")
        view_i = int(shot.get("clip_index") or 1) - 1
        relation = str(shot.get("shot_relation") or "").strip().lower()
        raw_view = str(shot.get("view_key") or "").strip().lower()
        if coverage or relation == "angle_variant":
            view_key = raw_view or view_cycle[view_i % len(view_cycle)]
            shot["view_key"] = view_key
        else:
            view_key = "sequence"
            shot["view_key"] = ""
        shot["scene_specs"] = build_scene_specs_for_setting(
            setting_id=sid,
            scene_name=place or setting_place.get(sid) or "",
            crowd=crowd,
            shot=shot,
            view_key=view_key,
        )

        doing_bits = "; ".join(
            f"{by_id.get(cid, {}).get('name') or cid}: {actions[cid]}"
            for cid in visible
            if actions.get(cid)
        )
        shot["occupancy"] = {
            **(shot.get("occupancy") if isinstance(shot.get("occupancy"), dict) else {}),
            "must_appear": list(visible),
            "offscreen": list(offscreen),
            "must_not_appear": sorted((set(absent) | set(offscreen)) - set(visible)),
            "featured": list(featured),
            "cast_actions": actions,
            "doing": doing_bits,
            "crowd_lock": crowd,
            "rule": (
                (
                    "SCENE COMPOSE: generate THIS setting only; include ONLY on_screen/"
                    "must_appear people doing cast_actions. Offscreen cast stay out of "
                    "frame. Absent cast (other scenes) must not appear. "
                    if is_first_of_set
                    else "SAME-SCENE COMPOSE: use the shared scene specs; include ONLY "
                    "this shot's on_screen + cast_actions from character specs. Do not erase "
                    "must_appear; do not draw offscreen/absent; do not invent new props. "
                )
                + str(crowd.get("rule") or "")
            ),
        }
        prev_set = sid

    from .scene_scope import fixed_description, movable_names, scene_records

    places = scene_records(out)
    portable = movable_names(out)
    # Per-setting scene locks (hierarchical views) for Director / graph stamps.
    scene_locks: dict[str, dict[str, Any]] = {}
    for shot in shots:
        sid = str(shot.get("setting_id") or "set_1")
        bible = shot.get("scene_specs") if isinstance(shot.get("scene_specs"), dict) else None
        if bible and sid in places:
            desc = places[sid].get("description")
            bible = dict(bible)
            if desc:
                bible.update(description=desc, architecture=desc)
            bible["objects"] = [obj for obj in bible.get("objects") or []
                                if fixed_description(str(obj), portable) == str(obj)]
            shot["scene_specs"] = bible
        if bible and sid not in scene_locks:
            scene_locks[sid] = dict(bible)
        elif bible and sid in scene_locks:
            # Merge view coverage into the shared bible.
            views = dict(scene_locks[sid].get("views") or {})
            views.update(dict(bible.get("views") or {}))
            scene_locks[sid]["views"] = views

    out["clips"] = shots
    out["crowd_locks_by_setting"] = crowd_by_set
    out["setting_places"] = setting_place
    out["scene_locks"] = scene_locks
    out["scene_consistency_mode"] = "scene_specs_plus_clips"
    out["clip_policy"] = "scene_specs_plus_clips"
    out["clip_policy_notes"] = {
        "version": "plan_a.scene_spec_clip.v17_time_lock",
        "rule": (
            "Scene specs per setting_id (Qwen image) + character spec sheets. "
            "Clips use R2V: on-screen character specs + scene specs. Same-setting clips "
            "use their own storyboard beats, time-of-day, lighting, "
            "language / style across every same-setting shot."
        ),
    }
    return out


def build_scene_specs_for_setting(
    *,
    setting_id: str,
    scene_name: str,
    crowd: dict[str, Any] | None,
    shot: dict[str, Any],
    view_key: str,
) -> dict[str, Any]:
    """Deterministic scene specs with hierarchical view coverage."""
    crowd = crowd if isinstance(crowd, dict) else {}
    place_bit = (scene_name or str(shot.get("setting_description") or "") or "coherent scene").strip()
    lighting_raw = shot.get("lighting")
    if not lighting_raw and isinstance(shot.get("setting_lock"), dict):
        lighting_raw = (shot.get("setting_lock") or {}).get("lighting")
    tod_raw = ""
    if isinstance(shot.get("time_of_day_lock"), dict):
        tod_raw = str((shot.get("time_of_day_lock") or {}).get("time_of_day") or "")
        if not lighting_raw:
            lighting_raw = (shot.get("time_of_day_lock") or {}).get("lighting")
    if not lighting_raw:
        try:
            from jiuwenswarm.server.runtime.designer.pipeline.axis_locks import (
                infer_time_of_day_lock,
            )

            tod_lock = infer_time_of_day_lock(place_bit, str(shot.get("action") or ""))
            lighting_raw = tod_lock.get("lighting")
            tod_raw = tod_raw or str(tod_lock.get("time_of_day") or "")
        except Exception:  # noqa: BLE001
            lighting_raw = "motivated key light with stable direction; no relight mid-scene"
    lighting = str(lighting_raw or "motivated key light with stable direction; no relight mid-scene").strip()
    from jiuwenswarm.server.runtime.designer.pipeline.image_prompt_practice import (
        visual_place_name,
        visual_prop_list,
    )

    named = visual_place_name(scene_name) or visual_place_name(
        str(shot.get("setting_description") or "")
    )
    place_bit = named or (place_bit if visual_place_name(place_bit) else "")
    objects = visual_prop_list(shot.get("scene_objects"))
    view_defs = {
        "front": f"VIEW front: facing primary landmark of `{setting_id}`; show full width of locked props.",
        "left": "VIEW left: 90° left of front; same objects must remain fixed — no new props.",
        "right": "VIEW right: 90° right of front; mirrored coverage of the same locked set.",
        "side": "VIEW side: oblique ~45°; reveal depth while keeping object L/R continuity.",
        "top": "VIEW top/high: elevated angle; floor plan of props matches other views.",
        "bottom": "VIEW bottom/low: low angle looking up; ceiling/sky consistent with lighting lock.",
        "sequence": (
            "TIME WINDOW: film this shot's own action. Do not restage another "
            "window of the same scene from front, left, or right."
        ),
    }
    active = str(view_key or "sequence").strip().lower() or "sequence"
    if active not in view_defs:
        active = "sequence"
    return {
        "setting_id": setting_id,
        "scene_name": place_bit[:400],
        "architecture": place_bit[:400],
        "lighting": lighting[:320],
        "time_of_day": (tod_raw or "unspecified")[:40],
        "objects": [str(x)[:160] for x in objects[:12]],
        "crowd": {
            "present": crowd.get("present"),
            "density": crowd.get("density"),
            "rule": str(crowd.get("rule") or "")[:280],
        },
        "views": view_defs,
        "active_view": active,
        "coherence_rule": (
            "All views of this setting describe ONE scene at ONE time of day. "
            "Objects/lighting/crowd exist in every view even if off-camera; nothing "
            "pops into existence when the camera moves; no day↔night jump mid-scene."
        ),
    }


def _expand_blocking_to_visible(
    shot: dict[str, Any],
    visible: list[str],
    actions: dict[str, str],
) -> None:
    """Declared blocking for visible cast only — geometry is never invented.

    Positions the director declared survive for this shot's visible cast
    (pose refreshed from cast_actions). Cast without declared geometry
    gets no fabricated zone/facing, and when nothing was declared the key
    is dropped instead of writing a default landmark.
    """
    blocking = shot.get("blocking") if isinstance(shot.get("blocking"), dict) else {}
    positions = [p for p in (blocking.get("positions") or []) if isinstance(p, dict)]
    visible_set = {str(x) for x in visible if str(x)}
    kept: list[dict[str, Any]] = []
    for pos in positions:
        cid = str(pos.get("character_id") or "")
        if cid not in visible_set:
            continue
        if actions.get(cid):
            pos = {**pos, "pose": actions[cid][:160]}
        kept.append(pos)
    if not kept:
        shot.pop("blocking", None)
        return
    out: dict[str, Any] = {
        "positions": kept,
        "rule": (
            "Place ONLY on_screen / visible cast. Offscreen characters must not appear. "
            "Pose = cast_actions / doing for this shot. Same-scene edits keep landmark "
            "and seats unless storyboard moves someone."
        ),
    }
    if blocking.get("camera_facing"):
        out["camera_facing"] = blocking["camera_facing"]
    landmark = str(blocking.get("landmark") or "").strip()
    if landmark:
        out["landmark"] = landmark
    shot["blocking"] = out


def _expand_blocking_to_ensemble(
    shot: dict[str, Any],
    ensemble: list[str],
) -> None:
    """Legacy helper — prefer visible-only blocking."""
    actions = _cast_actions_map(shot)
    _expand_blocking_to_visible(shot, ensemble, actions)
