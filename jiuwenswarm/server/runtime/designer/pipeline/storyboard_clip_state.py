# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Storyboard start/end state — sole continuity authority (domain-agnostic).

Each shot is a closed window:
  start_state → action/camera/speech → end_state
Same-setting chain: shot N start_state must match shot N-1 end_state.
No prior-clip Wan text required.
"""

from __future__ import annotations

from typing import Any

from jiuwenswarm.server.runtime.designer.pipeline.content_language import (
    current_content_language,
    phrase,
    sentence,
    strip_phrase,
)


def _short(text: str, *, limit: int = 200) -> str:
    flat = " ".join(str(text or "").split())
    if len(flat) <= limit:
        return flat
    cut = flat[:limit]
    # Prefer a clause/word boundary over a mid-word cut ("drifts to the do").
    boundary = max(cut.rfind("; "), cut.rfind(", "), cut.rfind(" "), cut.rfind("，"), cut.rfind("；"))
    if boundary >= int(limit * 0.5):
        return cut[:boundary].rstrip(" ,;，；")
    return cut


def _prose(value: Any, *, limit: int) -> str:
    """Authored prose only. Structured blocking stays in config and is never ``str()``-ed into text."""
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        value = "; ".join(item.strip() for item in value if item.strip())
    if not isinstance(value, str):
        return ""
    return _short(value, limit=limit)


def _as_state(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        return {"pose": raw.strip()[:280]}
    return {}


def normalize_shot_state(raw: Any) -> dict[str, Any]:
    """Normalize start_state / end_state to a compact structured dict."""
    st = _as_state(raw)
    out: dict[str, Any] = {}
    for key in ("prop_hands", "prop_locations", "prop_states", "visible_parts", "fixture_states"):
        if isinstance(st.get(key), dict):
            out[key] = {k: v.strip() for k, v in st[key].items() if isinstance(v, str) and v.strip()}
    if isinstance(st.get("prop_owners"), dict):
        out["prop_owners"] = dict(st["prop_owners"])
    pose = (
        _prose(st.get("pose"), limit=280)
        or _prose(st.get("blocking"), limit=280)
        or _prose(st.get("holds"), limit=280)
    )
    if pose:
        out["pose"] = pose
    seats = st.get("seats") if isinstance(st.get("seats"), dict) else {}
    if not seats and isinstance(st.get("seat_anchors"), dict):
        seats = st["seat_anchors"]
    if seats:
        cleaned: dict[str, Any] = {}
        for cid, anchor in seats.items():
            key = str(cid or "").strip()
            if not key:
                continue
            if isinstance(anchor, dict):
                cleaned[key] = {
                    str(k): str(v)[:120]
                    for k, v in anchor.items()
                    if str(k).strip() and str(v).strip()
                }
            elif str(anchor).strip():
                cleaned[key] = {"place": str(anchor).strip()[:120]}
        if cleaned:
            out["seats"] = cleaned
    facing = _prose(st.get("facing"), limit=160) or _prose(st.get("gaze"), limit=160)
    if facing:
        out["facing"] = facing
    camera = _short(str(st.get("camera") or ""), limit=120)
    if camera:
        out["camera"] = camera
    exited = [
        str(x).strip()
        for x in (st.get("exited") or st.get("exited_ids") or [])
        if str(x).strip()
    ]
    if exited:
        out["exited"] = exited[:12]
    speech_done = _short(str(st.get("speech_done") or st.get("speech") or ""), limit=160)
    if speech_done:
        out["speech_done"] = speech_done
    on_screen = [str(x).strip() for x in (st.get("on_screen") or []) if str(x).strip()]
    if on_screen:
        out["on_screen"] = on_screen
    offscreen = [str(x).strip() for x in (st.get("offscreen") or []) if str(x).strip()]
    if offscreen:
        out["offscreen"] = offscreen
    return out


def _infer_start_from_shot(shot: dict[str, Any]) -> dict[str, Any]:
    # positioning_lock and dict blocking are machine locks for the agent, not opening prose.
    pose = _prose(shot.get("start_pose"), limit=280) or _prose(shot.get("blocking"), limit=280)
    seats = shot.get("seat_anchors") if isinstance(shot.get("seat_anchors"), dict) else {}
    out: dict[str, Any] = {}
    if pose:
        out["pose"] = pose
    if seats:
        out["seats"] = seats
    camera = _short(str(shot.get("camera") or ""), limit=120)
    if camera:
        out["camera"] = camera
    on_screen = [str(x) for x in (shot.get("on_screen") or []) if str(x)]
    if on_screen:
        out["on_screen"] = on_screen
    offscreen = [str(x) for x in (shot.get("offscreen") or []) if str(x)]
    if offscreen:
        out["offscreen"] = offscreen
    return out


def _norm_phrase(text: str) -> str:
    return " ".join(str(text or "").casefold().split()).rstrip(".")


def _is_action_restatement(text: str, *actions: str) -> bool:
    """True when text is the previous shot's motion, not an image result."""
    body = _norm_phrase(text)
    if not body:
        return False
    for action in actions:
        act = _norm_phrase(action)
        if act and (body == act or act in body):
            return True
    return False


def _hold_state(state: dict[str, Any], *actions: str) -> dict[str, Any]:
    """Drop a pose that would make the next clip replay the previous motion."""
    out = dict(state)
    if _is_action_restatement(str(out.get("pose") or ""), *actions):
        out.pop("pose", None)
    if _is_action_restatement(str(out.get("irreversible") or ""), *actions):
        out.pop("irreversible", None)
    return {key: value for key, value in out.items() if value not in ("", [], {})}


def _infer_end_from_shot(shot: dict[str, Any]) -> dict[str, Any]:
    action = _short(str(shot.get("action") or shot.get("clip_prompt") or ""), limit=220)
    result = _short(str(shot.get("irreversible") or ""), limit=160)
    speech = _short(str(shot.get("speech_line") or ""), limit=160)
    exiting = [
        str(x)
        for x in (shot.get("exiting_character_ids") or shot.get("exiting") or [])
        if str(x)
    ]
    out: dict[str, Any] = {}
    if result and not _is_action_restatement(result, action):
        out["pose"] = result
        out["irreversible"] = result
    if speech:
        out["speech_done"] = speech
    if exiting:
        out["exited"] = exiting
    # Remaining on_screen after exits.
    on_screen = [str(x) for x in (shot.get("on_screen") or []) if str(x)]
    remain = [c for c in on_screen if c not in set(exiting)]
    if remain:
        out["on_screen"] = remain
    offscreen = [str(x) for x in (shot.get("offscreen") or []) if str(x)]
    if offscreen or exiting:
        out["offscreen"] = list(dict.fromkeys(offscreen + exiting))
    camera = _short(str(shot.get("camera") or ""), limit=120)
    if camera:
        out["camera"] = camera
    seats = shot.get("seat_anchors") if isinstance(shot.get("seat_anchors"), dict) else {}
    if seats:
        # Drop exited seats.
        out["seats"] = {
            k: v for k, v in seats.items() if str(k) not in set(exiting)
        }
    return out


_EMOTIONS = {
    "setup": "setup",
    "hook": "setup",
    "opening": "setup",
    "rise": "rise",
    "rising": "rise",
    "development": "rise",
    "turn": "rise",
    "problem": "rise",
    "desire": "rise",
    "proof": "rise",
    "demonstration": "rise",
    "climax": "climax",
    "peak": "climax",
    "release": "release",
    "payoff": "release",
    "cta": "release",
    "ending": "release",
}


def emotion_label(raw: Any) -> str:
    text = str(raw or "").strip().lower().replace("-", " ").replace("_", " ")
    return _EMOTIONS.get(text, "")


def _id_list(raw: Any) -> list[str]:
    return [str(x).strip() for x in (raw or []) if str(x).strip()]


def visible_region(value: Any) -> str:
    """Whole-cast presence and absence are not region instructions."""
    if not isinstance(value, str) or value.strip().casefold() in {"none", "hidden", "offscreen", "full body", "全身", "不可见"}:
        return ""
    return value.strip()


def mark_beat_partials(shot: dict) -> None:
    """Use the same visibility evidence for newly parsed and saved storyboard rows."""
    from jiuwenswarm.server.runtime.designer.pipeline.clip_story_state import mark_partial_cast

    partial = {cid for beat in shot.get("state_beats") or []
               if isinstance(beat, dict) and isinstance(beat.get("visible_parts"), dict)
               for cid, part in beat["visible_parts"].items()
               if visible_region(part) and cid not in (shot.get("on_screen") or [])}
    mark_partial_cast(shot, partial)


def _normalize_cast_states(shot: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Per-shot wardrobe / emotion / presence. Face identity stays on the character sheet."""
    on_screen = set(_id_list(shot.get("on_screen")))
    offscreen = set(_id_list(shot.get("offscreen")))
    exited = set(
        _id_list(shot.get("exiting_character_ids") or shot.get("exiting"))
    )
    raw = shot.get("cast_states") if isinstance(shot.get("cast_states"), dict) else {}
    out: dict[str, dict[str, Any]] = {}
    for cid, state in raw.items():
        key = str(cid or "").strip()
        if not key:
            continue
        item = state if isinstance(state, dict) else {"emotion": state}
        entry: dict[str, Any] = {}
        wardrobe = _short(str(item.get("wardrobe") or item.get("costume") or ""), limit=160)
        feeling = _short(str(item.get("emotion") or ""), limit=80)
        presence = str(item.get("presence") or "").strip().lower()
        if type(item.get("mark_index")) is int:
            entry["mark_index"] = item["mark_index"]
        for field in ("wardrobe_override", "visible_parts", "excluded_parts", "position", "anchor_id",
                      "start_anchor_id", "destination_anchor_id"):
            value = _prose(item.get(field), limit=180)
            if value:
                entry[field] = value
        for field in ("visible_slots", "visible_identity_attributes"):
            if isinstance(item.get(field), list):
                entry[field] = [key for key in item[field] if isinstance(key, str) and key]
        if wardrobe:
            entry["wardrobe"] = wardrobe
        if feeling:
            entry["emotion"] = feeling
        if presence in {"on_screen", "offscreen", "partial", "exited", "absent"}:
            entry["presence"] = presence
        if entry:
            out[key] = entry
    ids = list(dict.fromkeys([*_id_list(shot.get("character_ids")), *on_screen, *offscreen, *exited]))
    for cid in ids:
        entry = dict(out.get(cid) or {})
        if (entry.get("presence") == "partial" or cid in (shot.get("occupancy") or {}).get("partial", [])
                or cid in offscreen and visible_region(entry.get("visible_parts"))):
            entry["presence"] = "partial"
        elif cid in exited:
            entry["presence"] = "exited"
        elif cid in offscreen:
            entry["presence"] = "offscreen"
        elif cid in on_screen:
            entry["presence"] = "on_screen"
        elif "presence" not in entry:
            entry["presence"] = "absent"
        if entry:
            out[cid] = entry
    return out


def apply_story_curve(shots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One climax, an irreversible end, and a carried character state.

    The next shot starts from the previous end. Face identity is not stored here.
    """
    rows = [shot for shot in shots if isinstance(shot, dict)]
    count = len(rows)
    if not count:
        return shots
    for shot in rows:
        shot["emotion"] = emotion_label(shot.get("emotion") or shot.get("beat"))
    climaxes = [i for i, shot in enumerate(rows) if shot.get("emotion") == "climax"]
    if len(climaxes) > 1:
        keep = climaxes[-1]
        for index in climaxes:
            if index != keep:
                rows[index]["emotion"] = "rise"
        climaxes = [keep]
    if not climaxes and count >= 2:
        index = count - 2 if count >= 3 else count - 1
        rows[index]["emotion"] = "climax"
    climax_index = next(
        (i for i, shot in enumerate(rows) if shot.get("emotion") == "climax"),
        None,
    )
    for index, shot in enumerate(rows):
        if shot.get("emotion"):
            continue
        if index == 0:
            shot["emotion"] = "setup"
        elif climax_index is not None and index > climax_index:
            shot["emotion"] = "release"
        else:
            shot["emotion"] = "rise"
    # Re-find after fills. A lone climax must survive the fill above.
    climaxes = [i for i, shot in enumerate(rows) if shot.get("emotion") == "climax"]
    if len(climaxes) > 1:
        keep = climaxes[-1]
        for index in climaxes:
            if index != keep:
                rows[index]["emotion"] = "rise"
    for shot in rows:
        shot["cast_states"] = _normalize_cast_states(shot)
        shot.pop("wardrobe_changes", None)
        end = normalize_shot_state(shot.get("end_state"))
        action = str(shot.get("action") or "")
        irreversible = _short(
            str(shot.get("irreversible") or end.get("irreversible") or ""),
            limit=160,
        )
        if _is_action_restatement(irreversible, action):
            irreversible = ""
        if irreversible:
            shot["irreversible"] = irreversible
            end["irreversible"] = irreversible
            shot["end_state"] = end
        authored = [
            _short(str(item), limit=160)
            for item in (shot.get("do_not_replay") or [])
            if str(item).strip()
        ]
        replay: list[str] = []
        for item in authored:
            if item and item not in replay and not _is_action_restatement(item, action):
                replay.append(item)
        shot["do_not_replay"] = replay[:6]
    return shots


_HANDS = {
    "left": "left", "left hand": "left", "左手": "left", "左": "left",
    "right": "right", "right hand": "right", "右手": "right", "右": "right",
    "both": "both", "both hands": "both", "双手": "both", "两手": "both",
}


def _prop_grips(raw: dict, owners: dict, catalog: dict) -> dict:
    """Resolve actor-keyed legacy grips only for a unique object in this snapshot."""
    grips = {}
    for key, value in raw.items():
        if not isinstance(value, str) and value is not None:
            continue
        prop = key
        if key not in owners and key not in catalog:
            matches = [item for item, holder in owners.items() if holder == key]
            if len(matches) != 1 or matches[0] in raw:
                continue
            prop = matches[0]
        holder = owners.get(prop)
        if not isinstance(holder, str) or holder == "scene" or holder in catalog:
            continue
        label = (value or "").strip()
        grips[prop] = _HANDS.get(label.casefold(), label)
    return grips


def hand_label(hand: str, zh: bool) -> str:
    """Use the same anatomical terms in snapshots and timed beats."""
    if not isinstance(hand, str):
        return ""
    value = _HANDS.get(hand.strip().casefold(), hand.strip())
    if zh:
        return {"left": "左手", "right": "右手", "both": "双手"}.get(value, value)
    return {"left": "left hand", "right": "right hand", "both": "both hands"}.get(value, value)


def ensure_clip_start_end_states(
    shots: list[dict[str, Any]] | None,
    *,
    movable_props: list[dict] | None = None,
) -> list[dict[str, Any]]:
    """Compile shot-local states in story order, carrying only authored prop facts per thread."""
    from jiuwenswarm.server.runtime.designer.pipeline.clip_scope import seconds_range

    out: list[dict[str, Any]] = []
    hands_by_thread: dict[str, dict] = {}
    owners_by_thread: dict[str, dict] = {}
    resting_sets: dict[str, dict] = {}
    catalog = {item["id"]: item for item in movable_props or [] if isinstance(item, dict) and item.get("id")}
    for raw in shots or []:
        if not isinstance(raw, dict):
            continue
        shot = dict(raw)
        thread = str(shot.get("story_thread") or "main")
        owners = owners_by_thread.setdefault(thread, {})
        setting = shot.get("setting_id")
        places = resting_sets.setdefault(thread, {})

        def local_owners() -> dict:
            return {key: value for key, value in owners.items()
                    if not setting or not places.get(key) or places[key] == setting}

        start = normalize_shot_state(shot.get("start_state")) or _infer_start_from_shot(shot)
        end = normalize_shot_state(shot.get("end_state")) or _infer_end_from_shot(shot)
        # Keep authored inputs separate from derived snapshots so an upstream edit recomputes cleanly.
        opening = shot.get("opening_prop_owners")
        if not isinstance(opening, dict):
            opening = shot["opening_prop_owners"] = dict(start.get("prop_owners") or {})
        closing = shot.get("closing_prop_owners")
        closing = shot["closing_prop_owners"] = dict(closing if isinstance(closing, dict) else end.get("prop_owners") or {})
        hands = hands_by_thread.setdefault(thread, {})
        for field, snapshot in (("opening_prop_hands", start), ("closing_prop_hands", end)):
            if not isinstance(shot.get(field), dict):
                shot[field] = dict(snapshot.get("prop_hands") or {})
        opening_hands = shot["opening_prop_hands"]
        closing_hands = shot["closing_prop_hands"]

        def apply_transfer(new_owners: dict, new_hands: dict) -> None:
            for prop, owner in new_owners.items():
                if owners.get(prop) != owner:
                    hands.pop(prop, None)
                owners[prop] = owner
                if owner == "scene" or owner == setting:
                    places[prop] = setting
                elif isinstance(owner, str) and owner in places:
                    places[prop] = places[owner]
                else:
                    places.pop(prop, None)
            for prop, hand in _prop_grips(new_hands, owners, catalog).items():
                owner = owners.get(prop)
                if hand and owner != setting:
                    hands[prop] = hand
                else:
                    hands.pop(prop, None)

        beats = [dict(b) for b in shot.get("state_beats") or [] if isinstance(b, dict)]
        if beats:
            shot["state_beats"] = beats
        # An explicit time-zero beat also describes the opening, even when the
        # author only supplied pose prose in start_state.
        first = beats[0] if beats and seconds_range(beats[0].get("time")) == [0] else None
        if first:
            owner_at_zero = first.get("prop_owners")
            hand_at_zero = first.get("prop_hands")
            apply_transfer(owner_at_zero if isinstance(owner_at_zero, dict) else {},
                           hand_at_zero if isinstance(hand_at_zero, dict) else {})
        opening_hands = _prop_grips(opening_hands, {**owners, **opening}, catalog)
        apply_transfer(opening, opening_hands)
        start.pop("prop_owners", None)
        start.pop("prop_hands", None)
        if hands:
            start["prop_hands"] = dict(hands)
        if owners:
            start["prop_owners"] = local_owners()

        # An exit changes visibility, never possession. A deposit or receipt is
        # a separate event. A sparse closing snapshot cannot undo a timed event.
        exits = set(end.get("exited") or []) | set(shot.get("exiting_character_ids") or [])
        touched = set()
        for beat in beats:
            transfers = dict(beat["prop_owners"]) if isinstance(beat.get("prop_owners"), dict) else {}
            receipts = beat.get("received_by")
            deposits = beat.get("released_to")
            if isinstance(receipts, dict):
                transfers.update({p: who for p, who in receipts.items() if isinstance(who, str) and who})
            for prop, owner in transfers.items():
                if owner == "scene" and owners.get(prop) in exits:
                    transfers[prop] = owners[prop]
            if isinstance(deposits, dict):
                transfers.update({p: "scene" if dest == setting else dest for p, dest in deposits.items()
                                  if isinstance(dest, str) and dest and (dest in ("scene", setting) or dest in catalog)})
            grips = beat.get("prop_hands")
            apply_transfer(transfers, grips if isinstance(grips, dict) else {})
            if beat is not first or receipts or deposits:
                touched.update(transfers)
            if transfers:
                beat["prop_owners"] = transfers
            if transfers or grips:
                beat["prop_hands"] = {p: hands[p] for p in hands if p in transfers or p in (grips or {})}
        final = {p: who for p, who in closing.items() if p not in touched
                 and not (who == "scene" and owners.get(p) in exits)}
        apply_transfer(final, {p: hand for p, hand in closing_hands.items() if p not in touched})
        end.pop("prop_hands", None)
        if hands:
            end["prop_hands"] = dict(hands)
        end.pop("prop_owners", None)
        if owners:
            end["prop_owners"] = local_owners()
        final_pose = str(next((beat["pose"] for beat in reversed(beats) if beat.get("pose")), "") or shot.get("irreversible") or "")
        if final_pose:
            end["pose"] = final_pose
            if beats:
                shot["irreversible"] = final_pose
        mark_beat_partials(shot)
        # Carry seats from start into end when end omitted seats.
        if start.get("seats") and not end.get("seats"):
            exited = set(end.get("exited") or [])
            end["seats"] = {
                k: v for k, v in (start.get("seats") or {}).items() if k not in exited
            }
        shot["start_state"] = start
        shot["end_state"] = end
        # Seat anchors for this clip open = start seats.
        if isinstance(start.get("seats"), dict) and start["seats"]:
            shot["seat_anchors"] = dict(start["seats"])
        out.append(shot)
    return apply_story_curve(out)


def validate_storyboard_state_chain(
    shots: list[dict[str, Any]] | None,
) -> list[str]:
    """Return domain-agnostic validation notes (empty = ok)."""
    notes: list[str] = []
    last_end_by_setting: dict[str, dict[str, Any]] = {}
    owners_by_thread = {}
    for shot in shots or []:
        if not isinstance(shot, dict):
            continue
        idx = int(shot.get("clip_index") or 0) or "?"
        sid = str(shot.get("setting_id") or "").strip() or "set_1"
        start = normalize_shot_state(shot.get("start_state"))
        end = normalize_shot_state(shot.get("end_state"))
        if not start:
            notes.append(f"shot{idx}:missing_start_state")
        if not end:
            notes.append(f"shot{idx}:missing_end_state")
        thread = str(shot.get("story_thread") or "main")
        carried = owners_by_thread.setdefault(thread, {})
        opening = start.get("prop_owners") or {}
        for prop in carried.keys() & opening.keys():
            if carried[prop] != opening[prop]:
                notes.append(f"shot{idx}:opening_prop_owner:{prop}")
        expected = {**carried, **opening}
        beats = [b for b in shot.get("state_beats") or [] if isinstance(b, dict)]
        for beat in beats:
            expected.update(beat.get("prop_owners") or {})
        closing = end.get("prop_owners") or {}
        for beat in reversed(beats):
            if beat.get("pose"):
                if end.get("pose") != beat["pose"]:
                    notes.append(f"shot{idx}:closing_pose_differs_from_last_beat")
                break
        for prop in {key for beat in beats for key in (beat.get("prop_owners") or {})}:
            if expected[prop] != closing.get(prop):
                notes.append(f"shot{idx}:closing_prop_owner:{prop}")
        owners_by_thread[thread] = {**expected, **closing}
        prior = last_end_by_setting.get(sid)
        if prior and start:
            # Soft structural check: prior exited should not be on_screen at start
            # unless storyboard returned them.
            prior_exited = {str(x) for x in (prior.get("exited") or []) if str(x)}
            start_on = {str(x) for x in (start.get("on_screen") or shot.get("on_screen") or []) if str(x)}
            # Return is allowed — only flag if start explicitly lists them in exited too.
            start_exited = {str(x) for x in (start.get("exited") or []) if str(x)}
            bad = sorted(prior_exited & start_exited & start_on)
            if bad:
                notes.append(f"shot{idx}:exited_cast_marked_on_screen:{','.join(bad)}")
        last_end_by_setting[sid] = end or prior or {}
    return notes


def stamp_shot_states_on_clip_cfg(
    cfg: dict[str, Any],
    *,
    shot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Copy this storyboard row's start/end onto clip config."""
    out = dict(cfg or {})
    shot = shot if isinstance(shot, dict) else {}
    start = normalize_shot_state(shot.get("start_state") or out.get("start_state"))
    end = normalize_shot_state(shot.get("end_state") or out.get("end_state"))
    if start:
        out["start_state"] = start
        if isinstance(start.get("seats"), dict) and start["seats"]:
            out["seat_anchors"] = dict(start["seats"])
        holds = [str(x) for x in (out.get("pose_holds") or []) if str(x).strip()]
        lang = current_content_language()
        pose = str(start.get("pose") or "").strip()
        if pose:
            hold = (
                pose
                if pose.lower().startswith(("already", "已经"))
                else phrase(_STORY_LINE_PHRASES, lang, "opening_hold", pose=strip_phrase(pose))
            )
            if hold not in holds:
                holds.insert(0, hold[:200])
            out["pose_holds"] = holds[:8]
        facing = str(start.get("facing") or "").strip()
        if facing:
            hold = phrase(_STORY_LINE_PHRASES, lang, "opening_facing", facing=strip_phrase(facing))
            if hold not in (out.get("pose_holds") or []):
                out.setdefault("pose_holds", [])
                out["pose_holds"] = [hold, *list(out.get("pose_holds") or [])][:8]
    if end:
        out["end_state"] = end
        # Exited after this shot — for next storyboard row, not prior-clip handoff.
        exited = [str(x) for x in (end.get("exited") or []) if str(x)]
        if exited:
            out["exiting_character_ids"] = exited
    emotion = emotion_label(shot.get("emotion") or out.get("emotion"))
    if emotion:
        out["emotion"] = emotion
    irreversible = _short(str(shot.get("irreversible") or out.get("irreversible") or ""), limit=160)
    if irreversible:
        out["irreversible"] = irreversible
    replay = [
        _short(str(item), limit=160)
        for item in (shot.get("do_not_replay") or out.get("do_not_replay") or [])
        if str(item).strip()
    ]
    if replay:
        out["do_not_replay"] = replay[:6]
    if isinstance(shot.get("cast_states"), dict) and shot.get("cast_states"):
        out["cast_states"] = shot["cast_states"]
    out.pop("wardrobe_changes", None)
    # Storyboard row is authority — do not require prior clip wiring.
    out.pop("continuity_clip_node_id", None)
    return out


_STORY_LINE_PHRASES: dict[str, dict[str, str]] = {
    "en": {
        "facing": "Opening: facing {facing}.",
        "opening_hold": "Opening hold: {pose}.",
        "opening_facing": "Opening facing: {facing}.",
        "last_frame": "By the last frame, {state}.",
    },
    "zh": {
        "facing": "开场：面向{facing}。",
        "opening_hold": "开场姿态：{pose}。",
        "opening_facing": "开场朝向：{facing}。",
        "last_frame": "到最后一帧时，{state}。",
    },
}


def start_end_story_lines(cfg: dict[str, Any] | None, lang: str = "") -> list[str]:
    """Opening placement from start_state. Finished action poses stay off the video body."""
    cfg = cfg if isinstance(cfg, dict) else {}
    lang = lang or current_content_language()
    lines: list[str] = []
    action = str(cfg.get("clip_action") or cfg.get("action") or "")
    start = normalize_shot_state(cfg.get("start_state"))
    end = normalize_shot_state(cfg.get("end_state"))
    if start.get("pose") and not _is_action_restatement(
        str(start["pose"]), action
    ):
        lines.append(sentence(start["pose"], lang))
    elif start.get("facing"):
        lines.append(phrase(_STORY_LINE_PHRASES, lang, "facing", facing=strip_phrase(start["facing"])))
    # Seats become seat_anchors and are phrased per cast member, by name, in the cast sentence.
    irreversible = _short(str(cfg.get("irreversible") or end.get("irreversible") or end.get("pose") or ""), limit=160)
    if irreversible and not _is_action_restatement(irreversible, action):
        lines.append(phrase(_STORY_LINE_PHRASES, lang, "last_frame", state=strip_phrase(irreversible)))
    return lines[:8]
