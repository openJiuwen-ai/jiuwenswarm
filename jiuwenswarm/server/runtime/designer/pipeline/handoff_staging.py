# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Compile contact geometry from authored storyboard beats, without reading clip nodes."""

from __future__ import annotations

import re

from .clip_story_state import on_screen_ids, partial_cast_ids

STAGING_RULE = (
    "Key prop_hands by prop ID (left/right/both). On the contact beat record "
    "received_by {prop_id: recipient_id} for hand-to-hand contact only. For a limb through an opening "
    "add contact_at {opening: doorway/window, surface: desk/table/counter, stance: seated/standing/approach}, "
    "omitting inapplicable fields. Show approach if needed, "
    "contact before release, then any deposit as a separate beat. In scene description and cast_states.position "
    "place handoff marks, seating and work surfaces within natural reach of the specified opening at contact. "
    "Keep the shared contact point visible at one depth. Respect fixed geography, seated marks and permitted motion. "
    "For opening/closing actions keep the moving surface and its final state visible from the requested viewpoint. "
)

_MANUAL = re.compile(
    r"\b(?:hands? (?:over|to|the|a|it)|handed|handing|handoff|hand-off|passes?|passing|"
    r"gives?|receives?|accepts?|takes? from|into .{0,24}(?:palm|hand))\b|"
    r"递给|递入|递出|接过|接下|交给|交接|放入.{0,12}(?:手中|掌|手心)", re.I,
)
_INDIRECT = re.compile(
    r"\b(?:throw\w*|toss\w*|slid\w*|roll\w*|drop\w*|catch\w*|threw|caught|"
    r"without|never|not|refuses?|picks? up)\b|抛|扔|掷|滑向|接住|捡起|拾起|拒绝|未接|没有递", re.I,
)
_PORTALS = (("doorway", r"\bdoor(?:way)?\b|门洞|门口|门外|门框"),
            ("window", r"\bwindow\b|窗口|窗外|窗框"))
_SURFACES = (("desk", r"\bdesk\b|书桌|办公桌"), ("counter", r"\bcounter\b|柜台|吧台"),
             ("table", r"\btable\b|展台|桌"))


def _mapping(value):
    return value if isinstance(value, dict) else {}


def recipients(beat: dict, owners: dict) -> dict:
    """Use explicit receipt events, or an unambiguous legacy change of hands."""
    explicit = _mapping(beat.get("received_by"))
    if explicit:
        return explicit
    action = str(beat.get("action") or "")
    if not _MANUAL.search(action) or _INDIRECT.search(action):
        return {}
    changed = {k: v for k, v in _mapping(beat.get("prop_owners")).items()
               if k in owners and owners[k] != v and v != "scene"}
    return changed if len(changed) == 1 else {}


def _matches(text, choices):
    return next((label for label, pattern in choices if re.search(pattern, text, re.I)), "")


def _geometry(shot, partial, partner, beat, motion):
    states = _mapping(shot.get("cast_states"))
    outside = _mapping(states.get(partial))
    inside = _mapping(states.get(partner))
    position = str(inside.get("position") or "")
    anchor = _mapping(beat.get("contact_at"))
    portal = anchor.get("opening")
    if portal not in ("doorway", "window"):
        portal = (_matches(str(outside.get("position") or ""), _PORTALS)
                  or _matches(str(beat.get("action") or ""), _PORTALS))
    if not portal:
        return "", ""
    stance = anchor.get("stance")
    moving = re.search(r"\b(?:walks?|steps?|approaches?|rises?|stands? up|crosses?)\b|起身|站起来|走向|走到|移步",
                       motion, re.I)
    if stance == "approach" or (not stance and moving):
        return portal, ""
    seat = _mapping(_mapping(shot.get("start_state")).get("seats")).get(partner)
    seated = seat or re.search(r"\bseated\b|坐在|坐于|坐着", position, re.I)
    if stance in ("seated", "standing"):
        seated = stance == "seated"
    mark = "seated position" if seated else "inside position"
    surface = anchor.get("surface")
    if surface not in ("desk", "table", "counter"):
        surface = _matches(f"{position} {seat or ''}", _SURFACES)
    if surface:
        mark = f"{mark} at the end of the {surface}"
    return portal, (f"Keep the {mark} directly beside the {portal}, within arm's reach of the opening "
                    "with a clear line of sight and no intervening aisle.")


def staging_lines(analysis: dict, shot: dict, *, room=False) -> list[str]:
    """Project one contact into an empty layout or a timed action, never another shot."""
    names = {c["id"]: c["name"] for c in analysis.get("characters") or []
             if isinstance(c, dict) and c.get("id") and c.get("name")}
    props = {p["id"]: p.get("name") or p["id"] for p in analysis.get("movable_props") or []
             if isinstance(p, dict) and p.get("id")}
    partial = set(partial_cast_ids(shot))
    visible = partial.union(on_screen_ids(shot))
    owners = dict(_mapping(_mapping(shot.get("start_state")).get("prop_owners")))
    lines = []
    motion = []
    for beat in shot.get("state_beats") or []:
        if not isinstance(beat, dict):
            continue
        motion.append(str(beat.get("action") or ""))
        for prop, recipient in recipients(beat, owners).items():
            giver = owners.get(prop)
            if not all(isinstance(cid, str) and cid in names and cid in visible for cid in (giver, recipient)):
                continue
            holder = _mapping(beat.get("prop_owners")).get(prop)
            if giver == recipient or (isinstance(holder, str) and holder in names and holder != recipient):
                continue
            cropped = {giver, recipient} & partial
            portal = geometry = ""
            if len(cropped) == 1:
                outside = next(iter(cropped))
                partner = recipient if outside == giver else giver
                portal, geometry = _geometry(shot, outside, partner, beat, " ".join(motion))
            if room:
                if geometry:
                    lines.append(geometry)
                continue
            when = beat.get("time") or "At transfer"
            if holder and holder != recipient:
                when = f"Before placement in the {when} beat"
            where = f" at the {portal}" if portal else ""
            contact = geometry or f"Meet within arm's reach{where} at the exchange."
            line = (f"{when} — {names[giver]} → {names[recipient]} ({props.get(prop, prop)}). {contact} "
                    "Show the hands meeting on the same object at one depth, contact before release.")
            if portal:
                line += (f" {names[outside]}'s visible limb extends only from that opening, "
                         "never a separate foreground insert.")
            lines.append(line)
        owners.update(_mapping(beat.get("prop_owners")))
    return list(dict.fromkeys(lines))


def room_staging(analysis: dict, setting_id: str) -> list[str]:
    """Only persistent geometry belongs on a shared room sheet."""
    if not setting_id:
        return []
    return list(dict.fromkeys(
        line for row in analysis.get("clips") or []
        if isinstance(row, dict) and row.get("setting_id") == setting_id
        for line in staging_lines(analysis, row, room=True)
    ))
