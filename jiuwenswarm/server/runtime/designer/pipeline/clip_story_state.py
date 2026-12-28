# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Shot-local cast occupancy, staging and crowd state."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from jiuwenswarm.server.runtime.designer.pipeline.content_language import (
    current_content_language,
    phrase,
    strip_phrase,
)

_LOCK_MARKERS = (
    "PRIOR CLIP PROMPT",
    "PRIOR SHOT CONSISTENCY",
    "PREVIOUS CLIP HAD",
    "YOUR ASSIGNMENT",
    "MASTER SCENE PROMPT",
    "LANGUAGE LOCK",
    "SPEECH LOCK",
    "BGM LOCK",
    "SCENE SPECS",
    "ASPECT LOCK",
    "STYLE LOCK",
    "STYLE HOLD",
    "AUDIO ROUTE",
    "CLOTHING LOCK",
    "CLOTHING HOLD",
    "STAGING LOCK",
    "SET/ORIENTATION LOCK",
    "CONTACT / ANTI-PENETRATION",
    "ANTI-PENETRATION",
    "WAN R2V PROMPT FORMULA",
    "WAN REFERENCE MEDIA RULES",
    "[WAN REFERENCE MODE",
    "CLIP CAST LOCK",
    "R2V CAST LOCK",
    "CHARACTER CONSISTENCY",
    "SAME-SCENE CONSISTENCY GATE",
    "COMPOSED SCENE MASTER",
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


def extract_finished_events(
    text: str,
    *,
    characters: list[dict[str, Any]] | None = None,
    on_screen: list[str] | None = None,
    clip_index: int | None = None,
    source: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    """Already-done events the storyboard agent declared for the prior shot.

    The storyboard already writes ``end_state {pose, seats, facing, exited,
    speech_done}`` and ``exiting_character_ids`` per shot, so prior exits and
    completed beats are structured facts. Nothing is inferred from the prose any
    more: the old ``_EXIT_RE`` / ``_ONSET_RE`` / ``_BEAT_RE`` scans only matched
    English wording, so a Chinese storyboard never produced any event (#10377).

    ``text`` is accepted for call-site compatibility and is intentionally unused.
    """
    state = source if isinstance(source, dict) else {}
    ended = state.get("end_state") if isinstance(state.get("end_state"), dict) else {}
    names = character_name_map(characters)
    prefix = f"shot {clip_index}: " if clip_index else ""
    events: list[dict[str, str]] = []

    def add(kind: str, note: str, cid: str = "") -> None:
        events.append(
            {
                "type": kind,
                "character_id": cid,
                "already_done": f"{prefix}{note}",
            }
        )

    # Merge every declared source: an `or` chain would let a truthy non-list
    # (a bare "char_1, char_2" string) win and silently drop the other two.
    exited_ids = list(
        dict.fromkeys(
            _norm_ids(ended.get("exited"))
            + _norm_ids(state.get("exiting_character_ids"))
            + _norm_ids(state.get("exited_ids"))
        )
    )
    for cid in exited_ids:
        who = names.get(cid, cid)
        add(
            "exit",
            f"{who} left this setting in the prior shot — omit until the storyboard returns them",
            cid,
        )

    speech_done = str(ended.get("speech_done") or state.get("speech_done") or "").strip()
    if speech_done and speech_done.lower() not in {"false", "none", "no"}:
        add("beat", f"already said: {speech_done[:160]} — do not replay that line")

    pose = str(ended.get("pose") or "").strip()
    if pose:
        add("beat", f"prior shot ended in pose: {pose[:160]} — open already in that pose")

    for note in state.get("already_done") or []:
        text_note = str(note or "").strip()
        if text_note:
            add("beat", text_note[:200])

    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in events:
        key = str(item.get("already_done") or "").lower()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out[:12]


def _norm_ids(raw: Any) -> list[str]:
    """Normalize an id list, tolerating a bare id or a comma-separated string."""
    if isinstance(raw, str):
        raw = raw.translate(str.maketrans(",;、", "   ")).split()
    if not isinstance(raw, (list, tuple, set)):
        return []
    return [str(x).strip() for x in raw if str(x).strip()]


def partial_cast_ids(shot: dict[str, Any] | None) -> list[str]:
    return _norm_ids(((shot or {}).get("occupancy") or {}).get("partial"))


def mark_partial_cast(shot: dict[str, Any], partial: set[str]) -> None:
    """Keep partial entrances out of full-body requirements and complete exclusions."""
    if not partial:
        return
    occupancy = dict(shot.get("occupancy") or {})
    occupancy["partial"] = list(dict.fromkeys([*_norm_ids(occupancy.get("partial")), *sorted(partial)]))
    partial = set(occupancy["partial"])
    for field in ("must_appear", "must_not_appear", "featured"):
        occupancy[field] = [cid for cid in _norm_ids(occupancy.get(field)) if cid not in partial]
    offscreen = list(dict.fromkeys([*_norm_ids(shot.get("offscreen")), *sorted(partial)]))
    shot["offscreen"] = offscreen
    occupancy["offscreen"] = list(offscreen)
    if str(occupancy.get("rule") or "").startswith(("SCENE COMPOSE:", "SAME-SCENE COMPOSE:")):
        occupancy["rule"] = (
            "Show the must_appear cast. For each partially visible subject, show only the body part "
            "specified by the storyboard. Keep all other offscreen and absent subjects outside the frame. "
            + str((occupancy.get("crowd_lock") or {}).get("rule") or "")
        ).strip()
    shot["occupancy"] = occupancy


def on_screen_ids(cfg: dict[str, Any] | None) -> list[str]:
    cfg = cfg if isinstance(cfg, dict) else {}
    occ = cfg.get("occupancy") if isinstance(cfg.get("occupancy"), dict) else {}
    declared = cfg.get("on_screen")
    visible = _norm_ids(declared if declared is not None else cfg.get("character_ids"))
    excluded = set(offscreen_ids(cfg)) | set(_norm_ids(occ.get("partial")))
    return [cid for cid in dict.fromkeys(visible + _norm_ids(occ.get("must_appear"))) if cid not in excluded]


def offscreen_ids(cfg: dict[str, Any] | None) -> list[str]:
    cfg = cfg if isinstance(cfg, dict) else {}
    occ = cfg.get("occupancy") if isinstance(cfg.get("occupancy"), dict) else {}
    return list(
        dict.fromkeys(
            _norm_ids(cfg.get("offscreen"))
            + _norm_ids(occ.get("must_not_appear"))
            + _norm_ids(occ.get("offscreen"))
        )
    )


def character_name_map(characters: list[dict[str, Any]] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for ch in characters or []:
        if not isinstance(ch, dict):
            continue
        cid = str(ch.get("id") or "").strip()
        if cid:
            out[cid] = str(ch.get("name") or cid).strip() or cid
    return out


def characters_from_graph(graph: dict[str, Any] | None) -> list[dict[str, Any]]:
    graph = graph if isinstance(graph, dict) else {}
    meta = graph.get("metadata") if isinstance(graph.get("metadata"), dict) else {}
    analysis = meta.get("script_analysis") if isinstance(meta.get("script_analysis"), dict) else {}
    chars = analysis.get("characters") if isinstance(analysis.get("characters"), list) else []
    return [c for c in chars if isinstance(c, dict)]


def narrative_from_wan_prompt(text: str, *, limit: int = 2500) -> str:
    """Keep the motion/dialogue body; drop lock banners so the next agent can read it."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    lines: list[str] = []
    skip_block = False
    for line in raw.splitlines():
        upper = line.strip().upper()
        if any(upper.startswith(m) or m in upper for m in _LOCK_MARKERS):
            skip_block = True
            continue
        if skip_block:
            if not line.strip():
                skip_block = False
            elif ":" in line and line.partition(":")[0].isupper():
                skip_block = any(m in line.upper() for m in _LOCK_MARKERS)
                if skip_block:
                    continue
            else:
                continue
        lines.append(line)
    cleaned = "\n".join(lines).strip()
    if not cleaned:
        cleaned = " ".join(raw.split())[:limit]
    return cleaned[:limit]


def seat_anchors_from_cfg(cfg: dict[str, Any] | None) -> dict[str, dict[str, str]]:
    """Per-character zone / landmark / screen from this shot's blocking."""
    cfg = cfg if isinstance(cfg, dict) else {}
    out: dict[str, dict[str, str]] = {}
    blocking = cfg.get("blocking") if isinstance(cfg.get("blocking"), dict) else {}
    landmark = str(blocking.get("landmark") or "").strip()
    positions = blocking.get("positions") if isinstance(blocking.get("positions"), list) else []
    for pos in positions:
        if not isinstance(pos, dict):
            continue
        cid = str(pos.get("character_id") or "").strip()
        if not cid:
            continue
        anchor = {
            "zone": str(pos.get("zone") or "").strip(),
            "landmark": str(pos.get("near") or pos.get("beside") or landmark or "").strip(),
            "pose": str(pos.get("pose") or "").strip(),
            "screen": str(pos.get("screen") or "").strip(),
        }
        out[cid] = {k: v for k, v in anchor.items() if v}
        if landmark and "landmark" not in out[cid]:
            out[cid]["landmark"] = landmark
    screen = cfg.get("screen_axis") or cfg.get("screen_positions")
    if isinstance(screen, dict):
        for cid, side in screen.items():
            key = str(cid).strip()
            val = str(side or "").strip()
            if not key or not val:
                continue
            out.setdefault(key, {})
            out[key].setdefault("screen", val)
    if landmark:
        for cid in on_screen_ids(cfg):
            out.setdefault(cid, {})
            out[cid].setdefault("landmark", landmark)
    return {k: v for k, v in out.items() if v}


def compact_wan_story_clause(
    cfg: dict[str, Any] | None,
    *,
    characters: list[dict[str, Any]] | None = None,
) -> str:
    """Positive continuity for the Wan API — seats and this window, no prior quotes."""
    from jiuwenswarm.server.runtime.designer.pipeline.wan_prompt_hygiene import (
        positive_continuity_clause,
    )

    return positive_continuity_clause(cfg, characters=characters)


def ensure_prior_clip_story_on_cfg(
    cfg: dict[str, Any] | None,
    graph: dict[str, Any] | None,
) -> dict[str, Any]:
    """Discard legacy handoffs even for callers without a storyboard."""
    return {key: value for key, value in (cfg or {}).items()
            if key != "continuity_clip_node_id" and not key.startswith(("previous_clip_", "prior_clip_"))}


def apply_story_state_to_next_cfg(
    next_cfg: dict[str, Any],
    *,
    from_cfg: dict[str, Any] | None = None,
    from_prompt: str = "",
    from_action: str = "",
    from_clip_index: int = 0,
    graph: dict[str, Any] | None = None,
    characters: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Legacy callers may supply a prior result. Only resolve this storyboard row."""
    from jiuwenswarm.server.runtime.designer.pipeline.shot_consistency_contract import merge_storyboard_consistency

    cfg, _ = merge_storyboard_consistency(next_cfg, graph=graph)
    cfg["crowd_state"] = infer_crowd_state(cfg)
    return cfg


_STORY_STATE_PHRASES: dict[str, dict[str, str]] = {
    "en": {
        "crowd_in_frame": "Extras are visible in the background.",
        "crowd_background_hold": "Extras stay distant in the background, unchanged.",
        "crowd_off_camera": "Extras are off-camera elsewhere in the setting.",
        "crowd_exited": "The area is clear of the earlier crowd — they already left.",
        "crowd_empty": "The setting is empty of extras.",
        "crowd_returned": "The earlier crowd has returned to the scene.",
        "crowd_density": "{hold}, density {density}.",
    },
    "zh": {
        "crowd_in_frame": "背景中可见群众演员。",
        "crowd_background_hold": "群众演员远远留在背景中，保持不变。",
        "crowd_off_camera": "群众演员在场景中的别处，不在镜头内。",
        "crowd_exited": "此前的人群已经离开，这片区域空了下来。",
        "crowd_empty": "场景中没有群众演员。",
        "crowd_returned": "此前离开的人群又回到了场景中。",
        "crowd_density": "{hold}，密度：{density}。",
    },
}


def infer_crowd_state(
    cfg: dict[str, Any] | None,
    *,
    prior_cfg: dict[str, Any] | None = None,
    prior_text: str = "",
    events: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Use the storyboard declaration for this shot, including authored crowd events."""
    cfg = cfg if isinstance(cfg, dict) else {}
    crowd = cfg.get("crowd_lock") if isinstance(cfg.get("crowd_lock"), dict) else {}
    if not crowd:
        occ = cfg.get("occupancy") if isinstance(cfg.get("occupancy"), dict) else {}
        crowd = occ.get("crowd_lock") if isinstance(occ.get("crowd_lock"), dict) else {}
    bible = cfg.get("scene_specs") if isinstance(cfg.get("scene_specs"), dict) else {}
    disposition = str(crowd.get("disposition") or "").strip().lower()
    present = crowd.get("present")
    if isinstance(present, str):
        present = _tri_state(present)
    density = str(crowd.get("density") or "").strip()
    rule = str(crowd.get("rule") or "").strip()
    if not rule and isinstance(bible.get("crowd"), dict):
        rule = str(bible["crowd"].get("rule") or "").strip()

    # Structured events are agent-declared facts; never inferred from prose here.
    if any(str(e.get("type") or "") == "crowd_exit" for e in (events or [])):
        disposition = "exited"
        present = False
    if not disposition:
        if present is False:
            disposition = "empty"
        elif present is True:
            disposition = "in_frame"
        elif isinstance(bible.get("crowd"), dict) and bible["crowd"].get("present") is True:
            disposition = "in_frame"
        else:
            # Nothing decided by the agent: say nothing rather than assert "empty".
            disposition = "unspecified"

    if present is None and disposition != "unspecified":
        # "returned" means the group is back on screen, matching the derivation
        # in clip_policy._crowd_lock_for_setting for the same declaration.
        present = disposition in {"in_frame", "background_hold", "off_camera", "returned"}

    lang = current_content_language()
    hold = str(crowd.get("hold") or "").strip()
    if disposition == "unspecified":
        # The agent did not decide whether a crowd is present — emit no crowd
        # sentence at all instead of asserting the setting is empty.
        hold = ""
    elif not hold and f"crowd_{disposition}" in _STORY_STATE_PHRASES[lang]:
        hold = phrase(_STORY_STATE_PHRASES, lang, f"crowd_{disposition}")
    needs_density = (
        bool(hold)
        and bool(density)
        and disposition in {"in_frame", "background_hold", "returned"}
        and density.lower() not in hold.lower()
    )
    if needs_density:
        hold = phrase(_STORY_STATE_PHRASES, lang, "crowd_density", hold=strip_phrase(hold), density=density)

    return {
        "disposition": disposition,
        "present": present,
        "density": density,
        "rule": rule,
        "hold": hold,
    }


def cap_r2v_reference_paths(paths: list[Path], *, max_refs: int = 5) -> list[Path]:
    """Keep on-screen character specs + last scene specs within Wan's 5-ref cap."""
    unique: list[Path] = []
    seen: set[str] = set()
    for path in paths or []:
        if path is None:
            continue
        key = str(path.resolve())
        if key in seen:
            continue
        seen.add(key)
        unique.append(path.resolve())
    cap = max(1, int(max_refs or 5))
    if len(unique) <= cap:
        return unique
    if len(unique) >= 2:
        return [*unique[: cap - 1], unique[-1]]
    return unique[:cap]
