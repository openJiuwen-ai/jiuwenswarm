# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Storyboard start/end state — sole continuity authority (domain-agnostic).

Each shot is a closed window:
  start_state → action/camera/speech → end_state
Same-setting chain: shot N start_state must match shot N-1 end_state.
No prior-clip Wan text required.
"""

from __future__ import annotations

import re
from typing import Any

from jiuwenswarm.server.runtime.designer.pipeline.content_language import (
    current_content_language,
    phrase,
    sentence,
    strip_phrase,
)


def _short(text: str, *, limit: int = 200) -> str:
    flat = re.sub(r"\s+", " ", str(text or "").strip())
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
    for key in ("prop_hands", "prop_locations", "prop_states", "visible_parts"):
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
    body = re.sub(r"\s+", " ", str(text or "").strip().lower()).rstrip(".")
    return re.sub(
        r"^(after this shot|by the last frame|the earlier event is already finished)\s*:\s*",
        "",
        body,
    )


def _is_action_restatement(text: str, *actions: str) -> bool:
    """True when text is the previous shot's motion, not an image result."""
    raw = re.sub(r"\s+", " ", str(text or "").strip().lower())
    if "after this shot" in raw or "already past:" in raw:
        return True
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


def _normalize_cast_states(shot: dict[str, Any]) -> dict[str, dict[str, str]]:
    """Per-shot wardrobe / emotion / presence. Face identity stays on the character sheet."""
    on_screen = set(_id_list(shot.get("on_screen")))
    offscreen = set(_id_list(shot.get("offscreen")))
    exited = set(
        _id_list(shot.get("exiting_character_ids") or shot.get("exiting"))
    )
    raw = shot.get("cast_states") if isinstance(shot.get("cast_states"), dict) else {}
    out: dict[str, dict[str, str]] = {}
    for cid, state in raw.items():
        key = str(cid or "").strip()
        if not key:
            continue
        item = state if isinstance(state, dict) else {"emotion": state}
        entry: dict[str, str] = {}
        wardrobe = _short(str(item.get("wardrobe") or item.get("costume") or ""), limit=160)
        feeling = _short(str(item.get("emotion") or ""), limit=80)
        presence = str(item.get("presence") or "").strip().lower()
        for field in ("wardrobe_override", "visible_parts", "excluded_parts", "position"):
            value = _prose(item.get(field), limit=180)
            if value:
                entry[field] = value
        if wardrobe:
            entry["wardrobe"] = wardrobe
        if feeling:
            entry["emotion"] = feeling
        if presence in {"on_screen", "offscreen", "exited", "absent"}:
            entry["presence"] = presence
        if entry:
            out[key] = entry
    ids = list(dict.fromkeys([*_id_list(shot.get("character_ids")), *on_screen, *offscreen, *exited]))
    for cid in ids:
        entry = dict(out.get(cid) or {})
        if cid in exited:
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
    carried_by_setting: dict[str, dict[str, dict[str, str]]] = {}
    for shot in rows:
        sid = str(shot.get("setting_id") or "set_1").strip() or "set_1"
        states = _normalize_cast_states(shot)
        carried = carried_by_setting.get(sid) or {}
        changes: list[str] = []
        for cid, entry in list(states.items()):
            previous = carried.get(cid) or {}
            wardrobe = str(entry.get("wardrobe") or "").strip()
            previous_wardrobe = str(previous.get("wardrobe") or "").strip()
            if wardrobe and previous_wardrobe and wardrobe != previous_wardrobe:
                changes.append(f"{cid} now wears {wardrobe}")
            states[cid] = entry
        shot["cast_states"] = states
        shot["wardrobe_changes"] = changes[:6]
        carried_by_setting[sid] = {
            cid: dict(entry) for cid, entry in states.items()
        }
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


def reviewed_patch(shot: dict, suggestion: dict) -> dict:
    """Accept an action revision only as a coherent replacement of its authored facts."""
    fix = dict(suggestion)
    changed = bool(fix.get("action") and shot.get("action") != fix["action"])
    state_keys = ("state_beats", "start_state", "end_state")
    if changed and any(shot.get(k) for k in (*state_keys, "opening_prop_owners", "closing_prop_owners")):
        beats = fix.get("state_beats")
        if not isinstance(beats, list) or not beats or any(
            not isinstance(b, dict) or not b.get("action") or not str(b.get("time", "")).strip()
            for b in beats
        ):
            return {}
        for key in ("start_state", "end_state"):
            state = fix.get(key)
            if not isinstance(state, dict) or not normalize_shot_state(state):
                return {}
            prior = normalize_shot_state(shot.get(key))
            for field in ("prop_owners", "prop_hands", "prop_states", "prop_locations", "seats", "visible_parts"):
                required = prior.get(field) or {}
                supplied = state.get(field)
                if required and (not isinstance(supplied, dict) or any(not supplied.get(k) for k in required)):
                    return {}
        for key in ("prop_owners", "prop_hands", "visible_parts", "received_by", "contact_at"):
            required = {k for b in shot.get("state_beats") or []
                        if isinstance(b, dict) and isinstance(b.get(key), dict) for k in b[key]}
            supplied = {k for b in beats if isinstance(b.get(key), dict) for k, value in b[key].items() if value}
            if required - supplied:
                return {}
    for key in ("blocking", "cast_actions"):
        if not fix.get(key) or (key == "blocking" and isinstance(fix[key], dict) and not fix[key].get("positions")):
            fix.pop(key, None)
    if not changed:
        for key in state_keys:
            if shot.get(key):
                fix.pop(key, None)
    if fix.get("camera") and fix["camera"] != shot.get("camera") and shot.get("blocking"):
        if not isinstance(fix.get("blocking"), dict) or not fix["blocking"].get("positions"):
            fix.pop("camera", None)
            fix.pop("blocking", None)
    return fix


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


def _resting_props(snapshot: dict) -> set[str]:
    """Recognize explicit resting destinations in legacy structured snapshots."""
    locations = snapshot.get("prop_locations") or {}
    states = snapshot.get("prop_states") or {}
    resting = set()
    for prop in locations.keys() | states.keys():
        place = locations.get(prop, "")
        state = states.get(prop, "")
        if re.search(r"\b(?:hands?|palm|held|holding|grip|carried|above|over|towards?)\b|手|胸前|握|持|上方", place, re.I):
            continue
        if re.search(r"\b(?:pockets?|wrists?|palms?|hands?|arms?|lap|fingers?)\b|"
                     r"口袋|衣袋|手中|手心|手腕|掌心|掌中|左掌|右掌", f"{place} {state}", re.I):
            continue
        if re.search(r"\b(?:held|holding|gripped|not|never|before|about to|will|to be|yet|being placed)\b|"
                     r"仍握|握持|尚未|未放|准备|即将|将要|没有|不放|正在放", state, re.I):
            continue
        if (re.search(r"^(?:on(?:to)?|inside|within)\s+(?!.*['’]s\b)|"
                      r"^in (?:the |a |an )?(?:box|safe|case|drawer|cabinet|container|basket)\b|"
                      r"(?:桌面|台面|栏杆上|柜内|盒内|箱内|架上|地面)", place, re.I)
                or (place and re.search(r"\b(?:released|resting)\b", state, re.I))
                or re.search(r"\b(?:deposited|at rest|placed (?:on|inside|in)|locked inside|resting on)\b|"
                             r"平放|静置|放在|放到|放入|锁入", state, re.I)):
            resting.add(prop)
    return resting


def _physical_holders(owners: dict, hands: dict, resting: set[str], catalog: dict) -> None:
    """A surface or container can hold an object without a character gripping it."""
    for prop in resting:
        hands.pop(prop, None)
        owner = owners.get(prop)
        if isinstance(owner, str) and not owner.startswith("prop_") and owner not in catalog:
            owners[prop] = "scene"


def _deposit_in_beat(beat: dict, end: dict, released: set[str], catalog: dict) -> set[str]:
    """Recover a missing timed location only when object and final destination agree."""
    from .scene_scope import prop_names
    from .source_requirements import _mentions_name

    deposits = set()
    action = str(beat.get("action") or "")
    for key in released.intersection(catalog, end.get("prop_locations") or {}):
        item = catalog[key]
        place = re.split(r"[,，;；。]", end["prop_locations"][key], maxsplit=1)[0].strip()
        if not place or place.casefold() not in action.casefold():
            continue
        names = prop_names(item)
        for clause in re.split(r"[,，;；。.!?]", action):
            if re.search(r"\b(?:not|never|without|before|until|will|about to)\b|未|不|准备|即将", clause, re.I):
                continue
            if not re.search(r"\b(?:sets?|places?|puts?|lays?|lowers?|drops?)\b|放到|放在|放入|平放|搁在", clause, re.I):
                continue
            if place.casefold() in clause.casefold() and any(
                isinstance(name, str) and _mentions_name(clause, name) for name in names
            ):
                deposits.add(key)
    return deposits


def ensure_clip_start_end_states(
    shots: list[dict[str, Any]] | None,
    *,
    movable_props: list[dict] | None = None,
) -> list[dict[str, Any]]:
    """Compile shot-local states in story order, carrying only authored prop facts per thread."""
    from .handoff_staging import recipients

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
        if not isinstance(closing, dict):
            closing = shot["closing_prop_owners"] = dict(end.get("prop_owners") or {})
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
                if owner == "scene":
                    places[prop] = setting
                elif isinstance(owner, str) and owner in places:
                    places[prop] = places[owner]
                else:
                    places.pop(prop, None)
            for prop, hand in _prop_grips(new_hands, owners, catalog).items():
                owner = owners.get(prop)
                if hand and isinstance(owner, str) and owner != "scene" and owner not in catalog:
                    hands[prop] = hand
                else:
                    hands.pop(prop, None)

        beats = [dict(b) for b in shot.get("state_beats") or [] if isinstance(b, dict)]
        if beats:
            shot["state_beats"] = beats
        # An explicit time-zero beat also describes the opening, even when the
        # author only supplied pose prose in start_state.
        first = beats[0] if beats and re.fullmatch(
            r"0+(?:[.]0+)?\s*(?:s|秒)?", str(beats[0].get("time", "")).strip()
        ) else None
        if first:
            owner_at_zero = first.get("prop_owners")
            hand_at_zero = first.get("prop_hands")
            apply_transfer(owner_at_zero if isinstance(owner_at_zero, dict) else {},
                           hand_at_zero if isinstance(hand_at_zero, dict) else {})
        opening_hands = _prop_grips(opening_hands, {**owners, **opening}, catalog)
        apply_transfer(opening, opening_hands)
        opening_rest = _resting_props(start)
        _physical_holders(owners, hands, opening_rest, catalog)
        places.update(dict.fromkeys(opening_rest, setting))
        start.pop("prop_hands", None)
        if hands:
            start["prop_hands"] = dict(hands)
        start.pop("prop_owners", None)
        if owners:
            start["prop_owners"] = local_owners()
        # Timed transfers take precedence over the proposed closing snapshot.
        released = _resting_props(end)
        destinations = {key: owner for key, owner in closing.items()
                        if isinstance(owner, str) and (owner == "scene" or owner in catalog)}
        released.update(destinations)
        for beat in beats:
            beat_owners = dict(beat["prop_owners"]) if isinstance(beat.get("prop_owners"), dict) else {}
            # A structured receipt supplies a missing holder, but never replaces
            # an explicit owner (including an immediate deposit or a container).
            if isinstance(beat.get("received_by"), dict):
                for prop, recipient in beat["received_by"].items():
                    if prop in owners and isinstance(recipient, str) and recipient.strip():
                        beat_owners.setdefault(prop, recipient)
            beat_hands = dict(beat["prop_hands"]) if isinstance(beat.get("prop_hands"), dict) else {}
            beat_hands = _prop_grips(beat_hands, {**owners, **beat_owners}, catalog)
            resting = _resting_props(normalize_shot_state(beat))
            resting.update(key for key, owner in beat_owners.items()
                           if isinstance(owner, str) and (owner == "scene" or owner in catalog))
            if beat is first:
                resting.update(opening_rest)
            elif beat is beats[-1]:
                resting.update(released)
                beat_owners.update({key: owner for key, owner in destinations.items() if key in beat_owners})
            elif released and catalog:
                resting.update(_deposit_in_beat(beat, end, released, catalog))
            # A receipt and a deposit can share one legacy beat. Preserve the
            # intervening recipient even when the final holder is a surface.
            if resting and not beat.get("received_by"):
                received = {k: v for k, v in recipients(beat, owners).items()
                            if k in resting and isinstance(v, str) and v not in catalog}
                if received:
                    beat["received_by"] = received
            # Materialize a sparse deposit too. Otherwise an old closing grip
            # can take precedence because the beat has no owner entry.
            for prop in sorted(resting):
                if prop in owners:
                    holder = destinations.get(prop, owners[prop]) if beat is beats[-1] else owners[prop]
                    beat_owners.setdefault(prop, holder)
            _physical_holders(beat_owners, beat_hands, resting, catalog)
            if "prop_owners" in beat or beat_owners:
                beat["prop_owners"] = beat_owners
            if "prop_hands" in beat:
                beat["prop_hands"] = beat_hands
            apply_transfer(beat_owners, beat_hands)
            _physical_holders(owners, hands, resting, catalog)
            places.update(dict.fromkeys(resting, setting))
        touched = {k for b in beats if isinstance(b.get("prop_owners"), dict) for k in b["prop_owners"]}
        closing_hands = _prop_grips(closing_hands, {**owners, **closing}, catalog)
        apply_transfer({k: v for k, v in closing.items() if k not in touched},
                       {k: v for k, v in closing_hands.items()
                        if (k not in closing or closing[k] == owners.get(k))
                        and not any(isinstance(b.get("prop_hands"), dict) and k in b["prop_hands"] for b in beats)})
        owners.update(destinations)
        _physical_holders(owners, hands, released, catalog)
        places.update(dict.fromkeys(released, setting))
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
        for beat in beats:
            if isinstance(beat.get("visible_parts"), dict):
                from .clip_story_state import mark_partial_cast

                partial_only = {cid for cid, part in beat["visible_parts"].items()
                                if isinstance(part, str) and part.strip()
                                and part.strip().lower() not in {"none", "hidden", "offscreen", "full body", "全身", "不可见"}
                                and cid not in (shot.get("on_screen") or [])}
                mark_partial_cast(shot, partial_only)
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
            leaked = sorted(prior_exited & start_on)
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
    changes = [
        _short(str(item), limit=160)
        for item in (shot.get("wardrobe_changes") or [])
        if str(item).strip()
    ]
    if changes:
        out["wardrobe_changes"] = changes[:6]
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
    for change in list(cfg.get("wardrobe_changes") or [])[:3]:
        text = _short(str(change), limit=160)
        if text:
            lines.append(sentence(text, lang))
    return lines[:8]
