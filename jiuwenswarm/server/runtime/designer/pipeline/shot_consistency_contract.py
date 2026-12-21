# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Domain-agnostic shot consistency contract (storyboard + Director).

No scene/genre/prompt hardcodes. Continuity comes from:
  - prior same-setting storyboard rows (action / camera / speech)
  - compact structured end_state (not raw prior Wan paragraphs)

Leaf agents receive structured state only. Director hard-clears duplicate speech
while retaining authored video prose.
"""

from __future__ import annotations

import re
from typing import Any


def _clip_nodes(graph: dict[str, Any] | None) -> list[dict[str, Any]]:
    nodes: list[dict[str, Any]] = []
    for n in (graph or {}).get("nodes") or []:
        if not isinstance(n, dict):
            continue
        cfg = n.get("config") if isinstance(n.get("config"), dict) else {}
        if str(cfg.get("role") or "") == "clip":
            nodes.append(n)
    return sorted(
        nodes,
        key=lambda n: int((n.get("config") or {}).get("clip_index") or 0) or 99,
    )


def _same_setting(a: dict[str, Any] | None, b: dict[str, Any] | None) -> bool:
    sa = str((a or {}).get("setting_id") or "").strip()
    sb = str((b or {}).get("setting_id") or "").strip()
    return bool(sa and sb and sa == sb)


def _short(text: str) -> str:
    raw = re.sub(r"\s+", " ", str(text or "").strip())
    return raw


def collect_same_setting_prior_clips(
    graph: dict[str, Any] | None,
    *,
    clip_index: int,
    setting_id: str = "",
    this_cfg: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Earlier clip rows in the same setting — storyboard fields only."""
    out: list[dict[str, Any]] = []
    sid = str(setting_id or (this_cfg or {}).get("setting_id") or "").strip()
    for node in _clip_nodes(graph):
        cfg = node.get("config") if isinstance(node.get("config"), dict) else {}
        idx = int(cfg.get("clip_index") or 0) or 0
        if idx <= 0 or idx >= int(clip_index or 0):
            continue
        if sid and str(cfg.get("setting_id") or "").strip() != sid:
            continue
        if this_cfg is not None and sid and not _same_setting(cfg, this_cfg):
            continue
        action = str(
            cfg.get("clip_action") or cfg.get("character_action") or cfg.get("action") or ""
        ).strip()
        speech = str(cfg.get("speech_line") or "").strip()
        by_char = cfg.get("speech_by_character") if isinstance(cfg.get("speech_by_character"), dict) else {}
        if not speech and by_char:
            speech = " ".join(str(v).strip() for v in by_char.values() if str(v).strip())
        camera = str(cfg.get("camera") or "").strip()
        if not action and not speech and not camera:
            continue
        out.append(
            {
                "node_id": str(node.get("id") or ""),
                "clip_index": idx,
                "clip_action": _short(action),
                "speech_line": _short(speech),
                "camera": _short(camera),
                "setting_id": str(cfg.get("setting_id") or "").strip(),
            }
        )
    return out


def storyboard_already_done_notes(priors: list[dict[str, Any]] | None) -> list[str]:
    """Compact already_done notes from prior storyboard shots (not Wan prose)."""
    notes: list[str] = []
    for p in priors or []:
        if not isinstance(p, dict):
            continue
        idx = int(p.get("clip_index") or 0) or "?"
        action = _short(str(p.get("clip_action") or ""))
        speech = _short(str(p.get("speech_line") or ""))
        if action:
            note = f"shot {idx} already filmed: {action}"
            if note not in notes:
                notes.append(note)
        if speech:
            note = f"shot {idx} dialogue already spoken: {speech}"
            if note not in notes:
                notes.append(note)
    return notes[:16]


def accumulate_forbidden_speech(
    cfg: dict[str, Any],
    priors: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    """Union prior same-setting speech into forbidden_speech (cfg-only)."""
    out = dict(cfg or {})
    forbid = [
        str(x).strip()
        for x in (out.get("forbidden_speech") or [])
        if str(x).strip()
    ]
    prior_one = str(out.get("previous_clip_speech") or "").strip()
    if prior_one and prior_one not in forbid:
        forbid.append(prior_one)
    for p in priors or []:
        line = str((p or {}).get("speech_line") or "").strip()
        if line and line not in forbid:
            forbid.append(line)
    out["forbidden_speech"] = forbid[:12]
    return out


def enforce_speech_uniqueness(
    cfg: dict[str, Any],
    *,
    graph: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Hard-clear this shot's speech when it duplicates any earlier same-setting line.

    Domain-agnostic: uses fuzzy speech match only — no content rules.
    """
    from jiuwenswarm.server.runtime.designer.pipeline.clip_last_frame_handoff import (
        scrub_restated_speech,
        speech_already_delivered,
    )

    out = dict(cfg or {})
    notes: list[str] = []
    clip_index = int(out.get("clip_index") or 0) or 0
    priors = collect_same_setting_prior_clips(
        graph,
        clip_index=clip_index,
        setting_id=str(out.get("setting_id") or ""),
        this_cfg=out,
    )
    out = accumulate_forbidden_speech(out, priors)
    before = str(out.get("speech_line") or "").strip()
    out = scrub_restated_speech(out, graph)
    after = str(out.get("speech_line") or "").strip()
    if before and not after:
        notes.append("cleared_duplicate_speech")
        out["include_speech"] = False
        out["speech_continuation_only"] = True

    # Also clear when this line matches any prior storyboard speech even if
    # previous_clip_speech was missing (first scrub path).
    this_line = str(out.get("speech_line") or "").strip()
    forbid = [str(x).strip() for x in (out.get("forbidden_speech") or []) if str(x).strip()]
    if this_line and any(speech_already_delivered(this_line, p) for p in forbid):
        out["speech_line"] = ""
        out["speech_by_character"] = {}
        out["include_speech"] = False
        out["speech_continuation_only"] = True
        if "cleared_duplicate_speech" not in notes:
            notes.append("cleared_duplicate_speech")

    by_char = (
        dict(out["speech_by_character"])
        if isinstance(out.get("speech_by_character"), dict)
        else {}
    )
    cleaned: dict[str, str] = {}
    for cid, line in by_char.items():
        text = str(line or "").strip()
        if text and any(speech_already_delivered(text, p) for p in forbid):
            if "cleared_duplicate_speech" not in notes:
                notes.append("cleared_duplicate_speech")
            continue
        if text:
            cleaned[str(cid)] = text
    if by_char and cleaned != by_char:
        out["speech_by_character"] = cleaned
        if not cleaned:
            out["speech_line"] = ""
            out["include_speech"] = False
    return out, notes


def merge_storyboard_consistency(
    cfg: dict[str, Any],
    *,
    graph: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Stamp already_done / forbidden_speech / end_state from prior storyboard rows."""
    out = dict(cfg or {})
    notes: list[str] = []
    clip_index = int(out.get("clip_index") or 0) or 0
    if clip_index <= 0:
        return out, notes
    priors = collect_same_setting_prior_clips(
        graph,
        clip_index=clip_index,
        setting_id=str(out.get("setting_id") or ""),
        this_cfg=out,
    )
    if not priors:
        out, speech_notes = enforce_speech_uniqueness(out, graph=graph)
        return out, speech_notes

    done = [str(x).strip() for x in (out.get("already_done") or []) if str(x).strip()]
    for note in storyboard_already_done_notes(priors):
        if note not in done:
            done.append(note)
            notes.append("storyboard_already_done")
    out["already_done"] = done[:16]

    # Compact beat_done / pose_holds from storyboard actions (positive holds).
    beat_done = [str(x).strip() for x in (out.get("beat_done") or []) if str(x).strip()]
    holds = [str(x).strip() for x in (out.get("pose_holds") or []) if str(x).strip()]
    for p in priors:
        action = _short(str(p.get("clip_action") or ""))
        if not action:
            continue
        beat_note = f"shot {p.get('clip_index')}: {action}"
        if beat_note not in beat_done:
            beat_done.append(beat_note)
        # The previous action stays on already_done for the continuity check.
        # It is not an opening hold: quoting it makes the next clip replay that tail.
    out["beat_done"] = beat_done[:16]
    out["pose_holds"] = holds[:8]

    latest = priors[-1]
    out["previous_clip_action"] = str(
        out.get("previous_clip_action") or latest.get("clip_action") or ""
    )
    if latest.get("speech_line") and not str(out.get("previous_clip_speech") or "").strip():
        out["previous_clip_speech"] = str(latest.get("speech_line"))
    if not out.get("previous_clip_clip_index"):
        out["previous_clip_clip_index"] = int(latest.get("clip_index") or 0)
    out["previous_clip_handoff_ready"] = True

    # Structured end_state for leaf/Director — never the full prior Wan body.
    out["end_state"] = {
        "from_clip_index": int(latest.get("clip_index") or 0),
        "action_done": _short(str(latest.get("clip_action") or "")),
        "speech_done": _short(str(latest.get("speech_line") or "")),
        "camera_was": _short(str(latest.get("camera") or "")),
        "already_done": list(out.get("already_done") or [])[:12],
        "pose_holds": list(out.get("pose_holds") or [])[:6],
        "seat_anchors": out.get("seat_anchors") if isinstance(out.get("seat_anchors"), dict) else {},
        "exited_ids": [
            str(x) for x in (out.get("exited_ids") or []) if str(x).strip()
        ][:12],
        "forbidden_speech": list(out.get("forbidden_speech") or [])[:8],
    }
    notes.append("stamped_end_state_from_storyboard")

    out, speech_notes = enforce_speech_uniqueness(out, graph=graph)
    notes.extend(speech_notes)
    return out, notes


def _is_opening_hold(hold: str, action_done: str) -> bool:
    low = hold.lower()
    if "already past:" in low or "after this shot" in low:
        return False
    return not action_done or action_done.lower() not in low


def agent_structured_continuity_block(cfg: dict[str, Any] | None) -> str:
    """Leaf-facing continuity — structured fields only (no prior Wan dump)."""
    cfg = cfg if isinstance(cfg, dict) else {}
    lines: list[str] = []
    end = cfg.get("end_state") if isinstance(cfg.get("end_state"), dict) else {}
    idx = end.get("from_clip_index") or cfg.get("previous_clip_clip_index") or ""
    action_done = str(
        end.get("action_done") or cfg.get("previous_clip_action") or ""
    ).strip()
    has_holds = cfg.get("already_done") or cfg.get("pose_holds")
    if action_done or end or has_holds:
        lines.append(
            f"CONTINUITY STATE (prior shot {idx} finished — structured only; "
            "write a NEW prompt for THIS storyboard row; never paste prior Wan text):"
        )
    if action_done:
        lines.append(
            "- Prior action is already finished. Open on the resulting image, then play only this shot."
        )
    speech_done = str(
        end.get("speech_done") or cfg.get("previous_clip_speech") or ""
    ).strip()
    if speech_done:
        lines.append(f"- Prior speech already delivered: \"{speech_done[:160]}\"")
    done = [str(x).strip() for x in (cfg.get("already_done") or end.get("already_done") or []) if str(x).strip()]
    if done:
        lines.append("- Already done: " + "; ".join(done[:8]))
    holds = [str(x).strip() for x in (cfg.get("pose_holds") or end.get("pose_holds") or []) if str(x).strip()]
    holds = [hold for hold in holds if _is_opening_hold(hold, action_done)]
    if holds:
        lines.append("- Opening holds: " + "; ".join(holds[:6]))
    seats = cfg.get("seat_anchors") if isinstance(cfg.get("seat_anchors"), dict) else {}
    if not seats and isinstance(end.get("seat_anchors"), dict):
        seats = end["seat_anchors"]
    if seats:
        bits = []
        for cid, anchor in list(seats.items())[:6]:
            if isinstance(anchor, dict):
                bits.append(f"{cid}@{anchor.get('zone') or anchor.get('place') or 'held'}")
            else:
                bits.append(f"{cid}@{anchor}")
        if bits:
            lines.append("- Seat holds: " + ", ".join(bits))
    exited = [
        str(x)
        for x in (cfg.get("exited_ids") or end.get("exited_ids") or [])
        if str(x).strip()
    ]
    if exited:
        lines.append("- Exited (omit until returned): " + ", ".join(exited[:8]))
    forbid = [
        str(x)
        for x in (cfg.get("forbidden_speech") or end.get("forbidden_speech") or [])
        if str(x).strip()
    ]
    if forbid:
        lines.append(
            "- Forbidden speech (do not restate): "
            + "; ".join(f'"{x}"' for x in forbid[:4])
        )
    this_action = str(cfg.get("clip_action") or "").strip()
    this_cam = str(cfg.get("camera") or "").strip()
    this_speech = str(cfg.get("speech_line") or "").strip()
    if this_action or this_cam or this_speech:
        assign = f"- THIS shot assignment: action={_short(this_action) or '(see storyboard)'}"
        if this_cam:
            assign += f"; camera={_short(this_cam)}"
        if this_speech:
            assign += '; speech="' + _short(this_speech) + '"'
        else:
            assign += "; speech=(silent)"
        lines.append(assign)
    return "\n".join(lines)
