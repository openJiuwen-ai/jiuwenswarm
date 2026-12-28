# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Compile contact geometry from authored storyboard beats, without reading clip nodes."""

from __future__ import annotations


from jiuwenswarm.server.runtime.designer.pipeline.clip_story_state import on_screen_ids, partial_cast_ids

STAGING_RULE = (
    "Use one scenes entry per physical place, with physical_id equal to its original setting ID. "
    "Reuse that ID after a cut, camera reversal, insert or return. Keep fixture closeups in their room. "
    "Honor the requested room sheet count. Describe each whole set once in world coordinates. "
    "Use shot-local seconds. Give each actor a distinct starting anchor_id or position. "
    "For a shared region use distinct mark_index values in physical order. Use destination_anchor_id "
    "for a walk_path endpoint. Camera directions describe only what is visible. If a door is behind "
    "the camera, show the approach or exit at the frame edge. Keep door swing and path clear. "
    "Keep fixture descriptions state-neutral. Record start_state.fixture_states and end_state.fixture_states "
    "as {fixed furnishing: physical state}. Keep occupants in cast_states and portable objects in prop_states. "
    "Show concealed interiors only during open beats. "
    "List absent_prop_ids for portable objects explicitly excluded from the whole shot. "
    "Track actors once, never also as props. Use prop_hands by prop ID. Encode changes once: "
    "received_by maps a transferred object to its new actor; released_to maps a deposit to scene "
    "or a container ID. Omit repeated holder snapshots, omit grip on release. Exiting keeps possession. "
    "For a handoff give contact_at {opening, surface} using scenes[].anchors IDs. For a reach through an opening "
    "put the receiving mark within reach on the other side, or stage movement there before contact. "
    "Describe the fixed spatial relationship in fixed_features. Anchors are for staging only. "
    "Use fixed_features (one string per permanent feature including its location) and enclosure "
    "(interior or exterior if known) on each scene. Never include cast, inventory or transient states there. "
    "Describe only fixed architecture in scenes[].description. Store transient states only in shots. "
    "Camera crops and occlusion keep actors on_screen. Only an entrance from outside the frame "
    "uses offscreen with visible_parts and excluded_parts. Omit full-body defaults. For crops and "
    "partial entrances select visible_identity_attributes by key from identity_attrs, never hidden "
    "features. Set visible_slots to exposed garments only ([] for bare skin). "
    "Use action prose for motion, never restate the wardrobe or duplicate position assignments. "
    "For opening/closing actions keep the moving surface and its final state visible from the requested viewpoint. "
)


def resolve_marks(analysis: dict) -> None:
    """Resolve the same physical mark for a room and all shots using it."""
    from jiuwenswarm.server.runtime.designer.pipeline.scene_scope import separate_cast_inventory

    separate_cast_inventory(analysis)
    places = {s.get("id"): s.get("anchors") for s in analysis.get("scenes") or [] if isinstance(s, dict)}
    for row in analysis.get("clips") or []:
        if not isinstance(row, dict):
            continue
        anchors = places.get(row.get("setting_id"))
        if not isinstance(anchors, dict):
            continue
        for state in (row.get("cast_states") or {}).values():
            if isinstance(state, dict) and isinstance(state.get("start_anchor_id") or state.get("anchor_id"), str):
                start = state.get("start_anchor_id") or state["anchor_id"]
                if start == state.get("destination_anchor_id") and not state.get("start_anchor_id"):
                    if state.get("position") == anchors.get(start):
                        state.pop("position")
                    continue
                mark = anchors.get(start)
                if isinstance(mark, str) and mark.strip():
                    state["position"] = mark.strip()


def staging_lines(analysis: dict, shot: dict) -> list[str]:
    """Only explicit contact events can introduce a handoff instruction."""
    names = {c["id"]: c["name"] for c in analysis.get("characters") or []
             if isinstance(c, dict) and c.get("id") and c.get("name")}
    props = {p["id"]: p.get("name") or p["id"] for p in analysis.get("movable_props") or []
             if isinstance(p, dict) and p.get("id")}
    partial = set(partial_cast_ids(shot))
    visible = partial | set(on_screen_ids(shot))
    owners = dict((shot.get("start_state") or {}).get("prop_owners") or {})
    states = shot.get("cast_states") or {}
    marks = next((s.get("anchors") or {} for s in analysis.get("scenes") or []
                  if isinstance(s, dict) and s.get("id") == shot.get("setting_id")), {})
    marks = marks if isinstance(marks, dict) else {}
    lines = []
    for beat in shot.get("state_beats") or []:
        if not isinstance(beat, dict):
            continue
        anchor = beat.get("contact_at")
        opening = anchor.get("opening") if isinstance(anchor, dict) else None
        receipts = beat.get("received_by")
        for prop, recipient in receipts.items() if isinstance(receipts, dict) else ():
            giver = owners.get(prop)
            if not all(isinstance(cid, str) and cid in names and cid in visible for cid in (giver, recipient)):
                continue
            if giver == recipient:
                continue
            surface = anchor.get("surface") if isinstance(anchor, dict) else None
            point = next((cid for cid in (giver, recipient) if cid in partial), None)
            state = states.get(point) or {}
            key = opening or state.get("anchor_id")
            place = marks.get(key, key) if isinstance(key, str) else state.get("position")
            surface = marks.get(surface, surface) if isinstance(surface, str) else None
            contact = " directly beside the ".join(dict.fromkeys(x for x in (surface, place) if isinstance(x, str) and x))
            where = f" at {contact}" if contact else ""
            if point:
                where += " within reach of the visible part"
            timing = str(beat.get("time") or "")
            if prop in (beat.get("released_to") or {}):
                timing = f"Before placement in the {timing} beat"
            lines.append(f"{timing} — {names[giver]} → {names[recipient]} ({props.get(prop, prop)})"
                         f"{where}. Show contact before release at one depth.")
        if isinstance(beat.get("prop_owners"), dict):
            owners.update(beat["prop_owners"])
    return lines
