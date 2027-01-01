# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Compatibility helpers for an individual storyboard assignment."""

from __future__ import annotations

from typing import Any

from jiuwenswarm.common.schema.designer_graph import node_pipeline


def _clip_nodes(graph: dict[str, Any]) -> list[dict[str, Any]]:
    nodes = []
    for n in graph.get("nodes") or []:
        if not isinstance(n, dict):
            continue
        if node_pipeline(n) == "clip":
            nodes.append(n)
    return sorted(
        nodes,
        key=lambda n: int((n.get("config") or {}).get("clip_index") or 0) or 99,
    )


def wan_prompt_from_clip_node(node: dict[str, Any] | None) -> str:
    if not isinstance(node, dict):
        return ""
    cfg = node.get("config") if isinstance(node.get("config"), dict) else {}
    for key in ("last_wan_prompt", "clip_prompt_preview", "agent_authored_prompt_text"):
        text = str(cfg.get(key) or "").strip()
        if text and key != "agent_authored_prompt_text":
            return text
    gen = cfg.get("generate") if isinstance(cfg.get("generate"), dict) else {}
    return str(gen.get("prompt") or cfg.get("prompt") or "").strip()


def _short_action(text: str) -> str:
    return " ".join((text or "").split())[:200]


def _action_from_clip_node(node: dict[str, Any] | None) -> str:
    if not isinstance(node, dict):
        return ""
    cfg = node.get("config") if isinstance(node.get("config"), dict) else {}
    for key in ("clip_action", "character_action", "action"):
        text = str(cfg.get(key) or "").strip()
        if text:
            return _short_action(text)
    return _short_action(wan_prompt_from_clip_node(node))


def collect_prior_clip_prompts(
    graph: dict[str, Any],
    *,
    clip_index: int,
    max_clips: int = 6,
) -> list[dict[str, Any]]:
    """Legacy API. Completed nodes are never sources for another shot."""
    return []


def stamp_wan_prompt_handoff(
    graph: dict[str, Any],
    *,
    clip_index: int,
    prompt: str,
    node_id: str = "",
    clip_action: str = "",
    speech_line: str = "",
) -> list[str]:
    """Save Wan prompt on this clip only (debug/regenerate).

    Continuity is storyboard start/end — do NOT stamp prior Wan onto later clips.
    """
    notes: list[str] = []
    text = (prompt or "").strip()
    if not text and not clip_action:
        return notes
    matches = [n for n in _clip_nodes(graph) if (
        n.get("id") == node_id if node_id else (n.get("config") or {}).get("clip_index") == clip_index)]
    if len(matches) != 1:
        return notes
    src = matches[0]
    key = str(src["id"])
    src_cfg = src.get("config") if isinstance(src, dict) else {}
    action = _short_action(clip_action or _action_from_clip_node(src) or text)
    cfg = dict(src_cfg or {})
    if text:
        cfg["last_wan_prompt"] = text
        cfg["clip_prompt_preview"] = text
    if action:
        cfg.setdefault("clip_action", action)
    src["config"] = cfg
    notes.append(f"{key}: saved this shot's submitted prompt")
    return notes


def same_scene_prompt_gate_clause(
    *,
    clip_index: int = 0,
    this_action: str = "",
    this_camera: str = "",
    this_speech: str = "",
    already_done: list[str] | None = None,
    has_prior: bool = False,
) -> str:
    """LLM instruction: agree with this storyboard row; continue; do not unasked-repeat."""
    lines = [
        "SAME-SCENE CONSISTENCY GATE (write the Wan prompt to this contract):",
        f"1) THIS storyboard shot {int(clip_index or 0) or 'N'} is the plot authority "
        f"— action: {_short_action(this_action) or '(this row)'}"
        + (f"; camera: {str(this_camera).strip()}" if str(this_camera or "").strip() else "")
        + (f"; speech: {str(this_speech).strip()}" if str(this_speech or "").strip() else "")
        + ".",
        "2) The Wan prompt MUST agree with that row (blocking, who is on screen, what "
        "happens in THIS window). Do not film another shot's action.",
    ]
    lines.append("Do not repeat unrelated events. Keep the lines explicitly assigned to this row.")
    lines.append(
        "Keep clothing, language, occupancy, and seat locks. Identity/place from attached media."
    )
    return "\n".join(lines)


def this_shot_assignment_clause(
    *,
    clip_index: int,
    action: str = "",
    camera: str = "",
    speech_line: str = "",
    already_done: list[str] | None = None,
) -> str:
    lines = [
        f"YOUR ASSIGNMENT (storyboard shot {int(clip_index or 0)} — film ONLY this part):",
        f"- Action: {_short_action(action) or '(follow this shot clip spec + storyboard shot)'}",
    ]
    if str(camera or "").strip():
        lines.append(f"- Camera: {str(camera).strip()}")
    if str(speech_line or "").strip():
        lines.append(f"- Speech this shot: {str(speech_line).strip()}")
    lines.append(
        "Use the storyboard shot assigned to you above. Do not invent another shot's action."
    )
    return "\n".join(lines)


def handoff_clause_for_prompt(
    prior: list[dict[str, Any]] | None,
    *,
    this_clip_index: int = 0,
    this_action: str = "",
    this_camera: str = "",
    this_speech: str = "",
    already_done: list[str] | None = None,
) -> str:
    """Accept older signatures without reading any other shot."""
    return this_shot_assignment_clause(
        clip_index=this_clip_index, action=this_action, camera=this_camera, speech_line=this_speech,
    ) + "\nUse the current storyboard row to agree on blocking and explicitly repeated dialogue."
