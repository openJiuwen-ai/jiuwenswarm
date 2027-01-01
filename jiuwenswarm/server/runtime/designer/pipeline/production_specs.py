# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Film-wide production lock bible — stamped into brief/storyboard and leaf prompts.

Domain-agnostic: style, landmarks, lighting, crowd, speech, axis.
Media requests bind the shared specifications to the authored shot.
"""

from __future__ import annotations

from typing import Any


def _style_block(style_lock: dict[str, Any] | None) -> str:
    s = style_lock if isinstance(style_lock, dict) else {}
    if not s:
        return "STYLE LOCK: match user brief medium; no mid-film restyle."
    bits = []
    for k in ("medium", "look", "lens", "palette", "forbid"):
        v = str(s.get(k) or "").strip()
        if v:
            bits.append(f"{k}={v}")
    return "STYLE LOCK: " + "; ".join(bits) if bits else "STYLE LOCK: coherent film medium."


def _spatial_block(spatial: dict[str, Any] | None) -> str:
    sp = spatial if isinstance(spatial, dict) else {}
    lines: list[str] = []
    for k in (
        "setting",
        "architecture",
        "static_rule",
        "crowd_rule",
        "light",
        "landmark_rule",
        "forbid_bleed",
    ):
        v = str(sp.get(k) or "").strip()
        if v:
            lines.append(f"- {k}: {v}")
    lms = sp.get("landmarks") or sp.get("landmark_placements") or []
    if isinstance(lms, list) and lms:
        if lms and isinstance(lms[0], dict):
            bits = [
                f"{x.get('name')}@{x.get('where') or x.get('zone') or 'fixed'}"
                for x in lms
                if isinstance(x, dict) and x.get("name")
            ]
            if bits:
                lines.append("- landmark_placements: " + "; ".join(bits[:8]))
        else:
            lines.append("- landmarks: " + ", ".join(str(x) for x in lms[:8] if str(x).strip()))
    lighting = sp.get("lighting_lock") if isinstance(sp.get("lighting_lock"), dict) else {}
    if lighting:
        lines.append(
            "- lighting_lock: "
            + "; ".join(f"{k}={v}" for k, v in lighting.items() if str(v).strip())
        )
    return "SPATIAL / LIGHTING / CROWD LOCKS:\n" + ("\n".join(lines) if lines else "- per brief")


def _speech_table(shots: list[dict[str, Any]], characters: list[dict[str, Any]]) -> str:
    by_id = {
        str(c.get("id")): str(c.get("name") or c.get("id"))
        for c in characters
        if isinstance(c, dict) and c.get("id")
    }
    rows = ["| Shot | On camera | Speech (exact) | Motion |", "| --- | --- | --- | --- |"]
    for sh in shots:
        if not isinstance(sh, dict):
            continue
        idx = int(sh.get("clip_index") or 0) or "?"
        on = [str(x) for x in (sh.get("on_camera_cast_ids") or sh.get("character_ids") or []) if str(x)]
        names = ", ".join(by_id.get(c, c) for c in on) or "—"
        speech = str(sh.get("speech_line") or "").strip() or "(silent)"
        motion = str(sh.get("action") or sh.get("motion_detail") or "")
        rows.append(f"| {idx} | {names} | {speech} | {motion} |")
    return "LANGUAGE / SPEECH LOCK (use these exact lines at leaf nodes):\n" + "\n".join(rows)


def build_production_specs(
    analysis: dict[str, Any] | None,
    *,
    user_prompt: str = "",
) -> str:
    """Compact LOCK BIBLE for brief + storyboard + leaf context."""
    a = analysis if isinstance(analysis, dict) else {}
    style = a.get("style_lock") if isinstance(a.get("style_lock"), dict) else {}
    spatial = a.get("spatial_lock") if isinstance(a.get("spatial_lock"), dict) else {}
    axis = a.get("axis_lock") if isinstance(a.get("axis_lock"), dict) else {}
    shots = [s for s in (a.get("clips") or []) if isinstance(s, dict)]
    characters = [c for c in (a.get("characters") or []) if isinstance(c, dict)]

    cast_lines: list[str] = []
    for ch in characters:
        cid = str(ch.get("id") or "")
        name = str(ch.get("name") or cid)
        desc = str(ch.get("description") or ch.get("costume_lock") or "")
        attrs = ch.get("identity_attrs") if isinstance(ch.get("identity_attrs"), dict) else {}
        from jiuwenswarm.server.runtime.designer.pipeline.clothing_lock import normalize_clothing_parts

        attrs = dict(attrs)
        parts = normalize_clothing_parts(ch.get("clothing_parts"))
        if parts:
            attrs["wardrobe"] = ", ".join(str(value) for value in parts.values() if value)
        elif ch.get("costume_lock"):
            attrs["wardrobe"] = ch["costume_lock"]
        micro = ", ".join(
            f"{k}={v}"
            for k, v in attrs.items()
            if k in {"sex", "age_band", "facial_hair", "glasses", "wardrobe"} and str(v).strip()
        )
        cast_lines.append(f"- {cid}={name}: {desc}" + (f" [{micro}]" if micro else ""))

    intent = str(user_prompt or a.get("user_prompt") or "").strip()
    parts = [
        "=== PRODUCTION LOCK BIBLE (obey on EVERY leaf; do not invent overrides) ===",
        (
            "USER INTENT (lock cue — keep character / wardrobe / place / language / "
            "opening blocking; Wan still films only THIS storyboard window): "
            + (intent if intent else "see brief")
        ),
        "PLOT RULE: each clip's MOTION is only its storyboard row / timeline window. "
        "Apply film-wide locks and this shot’s cast, clothing, positions, language, speech, "
        "style and landmarks. Keep shot-specific overrides within their shot. Do not paste "
        "later shots or the full remaining plot into this Wan call.",
        _style_block(style),
        (
            "AXIS LOCK: "
            + str(axis.get("rule") or "180-degree screen L/R stable across pans/cuts.")
            + (
                " canonical="
                + ", ".join(f"{k}@{v}" for k, v in (axis.get("canonical_screen_axis") or {}).items())
                if isinstance(axis.get("canonical_screen_axis"), dict)
                else ""
            )
        ),
        "CAST IDENTITY LOCKS (one body per id):",
        "\n".join(cast_lines) if cast_lines else "- per brief",
        _spatial_block(spatial),
        _speech_table(shots, characters),
        "LANDMARK RULE: named landmarks keep the SAME screen-side "
        "and place vs the scene specs across all same-setting clip specs and clips — "
        "never teleport a landmark mid-film.",
        "CROWD RULE: if extras exist, keep the SAME silhouette layout across "
        "same-setting shots (do not empty then reinvent a new crowd).",
        "EXIT RULE: once a character leaves a setting, omit them from later same-setting "
        "prompts until the storyboard returns them — never spawn cast from nowhere.",
        "LEAF PROTOCOL: (1) read_upstream brief + storyboard (2) copy locks above into "
        "your visual prompt (3) then call image/video tools — never tool-first. "
        "Clip video calls: positive story form only — no negatives, no examples.",
        "=== END LOCK BIBLE ===",
    ]
    record = a.get("source_requirements") or {}
    if record.get("facts"):
        import json

        parts.append("Literal user requirements by scope: " + json.dumps(record["facts"], ensure_ascii=False))
    text = "\n".join(parts)
    return text


_SPATIAL_LOCK_KEYS = {
    "setting",
    "architecture",
    "static_rule",
    "crowd_rule",
    "light",
    "lighting_lock",
    "landmarks",
    "landmark_placements",
    "landmark_rule",
    "forbid_bleed",
}


def leaf_lock_packet(
    *,
    role: str,
    clip_index: int = 0,
    analysis: dict[str, Any] | None = None,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Per-node lock packet injected into leaf agent JSON context."""
    a = analysis if isinstance(analysis, dict) else {}
    m = meta if isinstance(meta, dict) else {}
    style = (
        a.get("style_lock")
        if isinstance(a.get("style_lock"), dict)
        else m.get("style_lock") if isinstance(m.get("style_lock"), dict) else {}
    )
    spatial = (
        a.get("spatial_lock")
        if isinstance(a.get("spatial_lock"), dict)
        else m.get("spatial_lock") if isinstance(m.get("spatial_lock"), dict) else {}
    )
    shots = {
        int(s.get("clip_index") or 0): s
        for s in (a.get("clips") or [])
        if isinstance(s, dict)
    }
    shot = shots.get(int(clip_index or 0)) if clip_index else None
    shot = shot if isinstance(shot, dict) else {}
    bible = str(m.get("production_specs") or a.get("production_specs") or "").strip()
    if role == "clip" and shot:
        from jiuwenswarm.server.runtime.designer.pipeline.handoff_staging import staging_lines
        from jiuwenswarm.server.runtime.designer.pipeline.scene_scope import shot_prop_lines
        from jiuwenswarm.server.runtime.designer.pipeline.source_requirements import delivery_facts

        facts = delivery_facts(a, clip_index, shot)
        sid = shot.get("setting_id")
        spatial = (m.get("spatial_lock_by_setting") or {}).get(sid) or shot.get("spatial_lock") or {}
        bible = build_production_specs({
            "clips": [shot], "style_lock": style, "spatial_lock": spatial,
            "source_requirements": {"facts": facts},
            "characters": [c for c in a.get("characters") or [] if c.get("id") in {
                *(shot.get("on_screen") or shot.get("character_ids") or []),
                *((shot.get("occupancy") or {}).get("partial") or [])}],
        })
        objects = shot_prop_lines(a, shot, facts) + staging_lines(a, shot)
        if objects:
            bible += "\n" + "\n".join(objects)
    elif not bible:
        bible = build_production_specs(a, user_prompt=str(m.get("user_prompt") or ""))
    return {
        "must_read_before_tools": True,
        "role": str(role or ""),
        "clip_index": int(clip_index or 0) or None,
        "style_lock": style,
        "spatial_lock": {k: v for k, v in (spatial or {}).items() if k in _SPATIAL_LOCK_KEYS},
        "speech_line": str(shot.get("speech_line") or ""),
        "motion_detail": str(shot.get("motion_detail") or ""),
        "wardrobe_lock": str(shot.get("wardrobe_lock") or ""),
        "camera_framing_rule": str(shot.get("camera_framing_rule") or ""),
        "on_camera_cast_ids": list(shot.get("on_camera_cast_ids") or shot.get("character_ids") or []),
        "off_camera_cast_ids": list(shot.get("off_camera_cast_ids") or []),
        "blocking": shot.get("blocking") if isinstance(shot.get("blocking"), dict) else {},
        "production_specs_excerpt": bible,
    }


def append_specs_to_markdown(md: str, bible: str) -> str:
    body = (md or "").rstrip()
    b = (bible or "").strip()
    if not b:
        return body
    if "PRODUCTION LOCK BIBLE" in body:
        return body
    return body + "\n\n## Production Lock Bible\n\n" + b + "\n"
