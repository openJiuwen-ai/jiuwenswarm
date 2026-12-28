# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Director for Designer runs."""

from __future__ import annotations

import json
import logging
from typing import Any

from jiuwenswarm.common.schema.designer_graph import (
    DesignerExecutionGraph,
    DesignerGraphNode,
    is_comfyui_node,
    node_pipeline,
)
from jiuwenswarm.server.runtime.designer.model_tools import (
    call_model_tool,
)
from jiuwenswarm.server.runtime.designer.pipeline.clothing_lock import CLOTHING_PARTS_RULE
from jiuwenswarm.server.runtime.designer.pipeline.content_language import (
    POSITIVE_VISUAL_RULE,
    authoring_language_rule,
    current_content_language,
)
from jiuwenswarm.server.runtime.designer.pipeline.handoff_staging import STAGING_RULE
from jiuwenswarm.server.runtime.designer.pipeline.reference_led import classified_image_slots
from jiuwenswarm.server.runtime.designer.user_references import carry_user_references

logger = logging.getLogger(__name__)

_BGM_LOCK_RULE = (
    "bgm_lock.user_request copies the user's own music words verbatim (empty when they "
    "gave none). Expand vague style words into concrete English fields: style = genre, "
    "instruments = lead + supporting instruments, tempo_bpm = a range such as 110-128 that "
    "fits the energy, key = a tonal center. "
)


def _llm_character_card(
    raw: dict[str, Any],
    index: int,
    prior: list[dict[str, Any]],
) -> dict[str, Any]:
    """Identity card from Director JSON; keeps garment slots the LLM authored earlier."""
    from jiuwenswarm.server.runtime.designer.pipeline.clothing_lock import appearance, normalize_clothing_parts

    cid = str(raw.get("id") or f"char_{index}").strip() or f"char_{index}"
    name = str(raw.get("name") or cid).strip() or cid
    card: dict[str, Any] = {
        "id": cid,
        "name": name,
        "description": str(raw.get("description") or name)[:600],
    }
    earlier = next((c for c in prior if isinstance(c, dict) and c.get("id") == cid), {})
    card["cast_form"] = raw.get("cast_form") or earlier.get("cast_form") or "single"
    if raw.get("cast_group_size") or earlier.get("cast_group_size"):
        card["cast_group_size"] = str(raw.get("cast_group_size") or earlier["cast_group_size"])[:40]
    if attrs := {**appearance(raw), **appearance(earlier)}:
        card["identity_attrs"] = attrs
    parts = normalize_clothing_parts(raw.get("clothing_parts")) or normalize_clothing_parts(earlier.get("clothing_parts"))
    if parts:
        card["clothing_parts"] = parts
    return card


def _merge_analysed_cast(
    cards: list[dict[str, Any]],
    analysed: list[dict[str, Any]],
    verified_ids: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Keep every analysed character in the cast the Director authored.

    The Director writes its own cast cards, and that list can be a strict subset
    of ``script_analysis.characters``. A character it drops is still staged by
    the storyboard, so the clip would be generated with no identity plate and
    the face drifts between shots. Restore the missing ones from the analysis,
    in analysis order, so every staged character keeps one spec.
    """
    if verified_ids is not None:
        by_id = {str(ch.get("id")): ch for ch in analysed}
        authored = {str(ch.get("id")): ch for ch in cards}
        result = []
        for cid in verified_ids:
            if cid not in by_id:
                continue
            # Preserve the original entity, outfit and user order when the
            # storyboard supplies a new description or invents an outfit card.
            card = {**authored.get(cid, {}), **by_id[cid]}
            result.append(card)
        return result
    merged = list(cards)
    present: set[str] = set()
    for card in merged:
        for cid in card.get("character_ids") or [card.get("id")]:
            token = str(cid or "").strip()
            if token:
                present.add(token)
    for entry in analysed:
        if not isinstance(entry, dict):
            continue
        cid = str(entry.get("id") or "").strip()
        if not cid or cid in present:
            continue
        merged.append(_llm_character_card(entry, len(merged) + 1, analysed))
        present.add(cid)
    return merged


def _language_rule() -> str:
    """Keep every user-editable value the Director writes in the content language."""
    return authoring_language_rule(current_content_language())


# Role → tool set for one-pass node agents (no feedback loop).
_ROLE_TOOLS: dict[str, list[str]] = {
    "brief": ["call_model", "read_upstream"],
    "character": ["call_model", "read_upstream", "call_image_model"],
    "scene": ["call_model", "read_upstream", "call_image_model"],
    "storyboard": ["call_model", "read_upstream"],
    "clip": ["call_model", "read_upstream", "call_video_model"],
    "speech": ["call_model", "read_upstream", "call_speech_model"],
    "music": ["call_model", "read_upstream", "call_music_model"],
    "audio": ["call_model", "read_upstream", "call_speech_model", "call_music_model"],
    "compose": ["call_model", "read_upstream", "ffmpeg_compose", "mix_audio"],
}


def _role_key(node: DesignerGraphNode) -> str:
    pipeline = str(node_pipeline(node) or "").strip().lower()
    if pipeline:
        return pipeline
    cfg = node.get("config") or {}
    role = str(cfg.get("role") or node.get("type") or "").strip().lower()
    return role


def _tools_for_node(node: DesignerGraphNode) -> list[str]:
    cfg = node.get("config") or {}
    existing = cfg.get("tools")
    if isinstance(existing, list) and existing:
        return [str(t) for t in existing]
    role = _role_key(node)
    if role in _ROLE_TOOLS:
        return list(_ROLE_TOOLS[role])
    ntype = str(node.get("type") or "").lower()
    if ntype == "image":
        return ["call_model", "read_upstream", "call_image_model"]
    if ntype == "video":
        return ["call_model", "read_upstream", "call_video_model"]
    if "speech" in role or "tts" in role:
        return list(_ROLE_TOOLS["speech"])
    if "music" in role or "bgm" in role:
        return list(_ROLE_TOOLS["music"])
    if "compose" in role or "mix" in role or "film" in role:
        return list(_ROLE_TOOLS["compose"])
    return ["call_model", "read_upstream"]


def _edges_avoiding(edges: list[Any], drop: set[str]) -> list[Any]:
    kept = []
    for e in edges:
        if str(e.get("source") or "") in drop or str(e.get("target") or "") in drop:
            continue
        kept.append(e)
    return kept


def _ensure_audio_nodes_for_intent(graph: DesignerExecutionGraph) -> list[str]:
    """Audio intent currently stays on clip prompts; it never creates canvas nodes."""
    del graph
    return []


def assign_audio_node_agents(graph: DesignerExecutionGraph) -> dict[str, Any]:
    """Record routing for existing audio nodes without creating new ones."""
    from jiuwenswarm.server.runtime.designer.capabilities import detect_audio_backends
    from jiuwenswarm.server.runtime.designer.smart_graph import prune_non_contributing_nodes
    from jiuwenswarm.server.runtime.designer.user_references import (
        is_uploaded_media_node,
    )

    backends = detect_audio_backends()
    can_speech = bool(backends.get("can_speech"))
    can_music = bool(backends.get("can_music"))
    meta = dict(graph.get("metadata") or {})
    routing = dict(meta.get("audio_routing") or {})
    clip_embedded = bool(routing.get("clip_embedded")) or (not can_speech and not can_music)
    if clip_embedded:
        # Only dialogue folds into the shots; the BGM node stays either way.
        drop: set[str] = set()
        if not can_speech:
            for n in graph.get("nodes") or []:
                if not isinstance(n, dict):
                    continue
                if str(n.get("id") or "") == "n_speech" or _role_key(n).lower() in {"speech", "tts"}:
                    drop.add(str(n.get("id") or ""))
        if drop:
            graph["nodes"] = [
                n
                for n in (graph.get("nodes") or [])
                if str(n.get("id") or "") not in drop
            ]
            graph["edges"] = _edges_avoiding(graph.get("edges") or [], drop)
            for n in graph.get("nodes") or []:
                if not isinstance(n, dict):
                    continue
                cfg = dict(n.get("config") or {})
                if str(cfg.get("role") or "") != "clip":
                    continue
                from jiuwenswarm.server.runtime.designer.audio_locks import (
                    stamp_audio_fields_on_clip_config,
                )

                analysis = (
                    meta.get("script_analysis")
                    if isinstance(meta.get("script_analysis"), dict)
                    else {}
                )
                idx = int(cfg.get("clip_index") or 0)
                shot_row = next(
                    (
                        s
                        for s in (analysis.get("clips") or [])
                        if isinstance(s, dict) and int(s.get("clip_index") or 0) == idx
                    ),
                    {},
                )
                cfg = stamp_audio_fields_on_clip_config(
                    cfg,
                    shot=shot_row if isinstance(shot_row, dict) else {},
                    analysis=analysis,
                    meta=meta,
                    clip_embedded=True,
                )
                n["config"] = cfg

            prune_non_contributing_nodes(graph)
        embedded_assigned = ["clip_embedded"]
        for node in graph.get("nodes") or []:
            if not isinstance(node, dict):
                continue
            if is_uploaded_media_node(node):
                continue
            nid = str(node.get("id") or "")
            if nid != "n_music" and _role_key(node).lower() not in {"music", "audio_bed"}:
                continue
            cfg = dict(node.get("config") or {})
            cfg["role"] = "music"
            cfg["skill_id"] = cfg.get("skill_id") or "audio_bed"
            cfg["tools"] = ["call_music_model", "read_upstream", "call_model"]
            if can_music:
                cfg["force_handler"] = False
                cfg["delegate"] = "agent"
                cfg["director_task"] = (
                    cfg.get("director_task")
                    or "Compose ONE BGM bed for the full concatenated film: expand the user's "
                    "style words and bgm_lock into a concrete English sound spec (genre, lead and "
                    "supporting instruments, key, texture, energy build) and pass it to "
                    "call_music_model once. Film length, tempo and the setup/rise/climax/release "
                    "timing at the clip cuts are added by the tool. Never generate per-shot scores."
                )
                cfg["placeholder_until_api"] = False
                embedded_assigned.append(f"{nid}:music_agent")
            else:
                cfg["force_handler"] = True
                cfg["delegate"] = "handler"
                cfg["placeholder_until_api"] = True
                cfg["director_task"] = (
                    "No music API yet. Output a silent/empty placeholder file only. "
                    "Do not invent a score. When the MUSIC_GEN_* slot is "
                    "configured, this node will call_music_model instead."
                )
                embedded_assigned.append(f"{nid}:music_placeholder")
            node["config"] = cfg
        routing["clip_embedded"] = True
        routing["can_speech"] = can_speech
        routing["can_music"] = can_music
        routing["speech_nodes"] = False
        routing["music_nodes"] = any(
            str(n.get("id") or "") == "n_music"
            for n in (graph.get("nodes") or [])
            if isinstance(n, dict)
        )
        routing["can_video_audio"] = bool(backends.get("can_video_audio", True))
        routing["video_audio_model"] = str(backends.get("video_audio_model") or "")
        meta["audio_routing"] = routing
        meta["prefer_clip_native_audio"] = True
        meta["prefer_wan3_clip_audio"] = True  # legacy alias
        if isinstance(meta.get("script_analysis"), dict):
            from jiuwenswarm.server.runtime.designer.audio_locks import ensure_audio_locks_on_analysis

            meta["script_analysis"] = ensure_audio_locks_on_analysis(
                meta["script_analysis"],
                str(graph.get("description") or meta.get("user_prompt") or ""),
            )
            meta["language_lock"] = str(
                meta["script_analysis"].get("language_lock")
                or meta.get("language_lock")
                or "en"
            )
            if isinstance(meta["script_analysis"].get("bgm_lock"), dict):
                meta["bgm_lock"] = meta["script_analysis"]["bgm_lock"]
        graph["metadata"] = meta
        meta["director_audio_assignment"] = {
            "can_speech": can_speech,
            "can_music": can_music,
            "can_video_audio": bool(backends.get("can_video_audio", True)),
            "assigned": embedded_assigned,
            "ensured_nodes": [],
            "backends": backends,
            "clip_embedded": True,
            "prefer_clip_native_audio": True,
            "prefer_wan3_clip_audio": True,  # legacy alias
        }
        return meta["director_audio_assignment"]

    ensured = _ensure_audio_nodes_for_intent(graph)
    assigned: list[str] = []

    for node in graph.get("nodes") or []:
        if is_uploaded_media_node(node):
            continue
        cfg = dict(node.get("config") or {})
        role = _role_key(node).lower()
        nid = str(node.get("id") or "")
        if role in {"speech", "tts"} or nid == "n_speech":
            cfg["role"] = "speech"
            cfg["skill_id"] = cfg.get("skill_id") or "speech_tts"
            cfg["tools"] = ["call_speech_model", "read_upstream"]
            if can_speech:
                cfg["force_handler"] = False
                cfg["delegate"] = "agent"
                cfg["director_task"] = (
                    cfg.get("director_task")
                    or "Write concise spoken lines from brief/storyboard, then call_speech_model "
                    "to synthesize TTS. Keep under 8s; sync to the film's shots. Skip if silent policy."
                )
                assigned.append(f"{nid}:speech_agent")
            else:
                cfg.pop("force_handler", None)
                cfg["delegate"] = "agent"
                cfg["director_task"] = (
                    "No TTS backend — as Speech Agent, write speech timing into shot briefs "
                    "via graph patch / notes; compose will use audible bed."
                )
                assigned.append(f"{nid}:speech_agent_no_backend")
            node["config"] = cfg
        elif role in {"music", "audio", "audio_bed"} or nid == "n_music":
            cfg["role"] = "music"
            cfg["skill_id"] = cfg.get("skill_id") or "audio_bed"
            cfg["tools"] = ["call_music_model", "read_upstream", "call_model"]
            if can_music:
                cfg["force_handler"] = False
                cfg["delegate"] = "agent"
                cfg["director_task"] = (
                    cfg.get("director_task")
                    or "Compose a short non-vocal BGM bed matching mood; call_music_model. "
                    "Keep headroom for speech; ≤8s unless compose needs longer."
                )
                assigned.append(f"{nid}:music_agent")
            else:
                cfg.pop("force_handler", None)
                cfg["delegate"] = "agent"
                cfg["director_task"] = (
                    "No music backend — as Music Agent, stamp mood/BGM style onto shot "
                    "prompts; compose will mux an audible bed."
                )
                assigned.append(f"{nid}:music_agent_no_backend")
            node["config"] = cfg

    meta = dict(graph.get("metadata") or {})
    meta["director_audio_assignment"] = {
        "can_speech": can_speech,
        "can_music": can_music,
        "assigned": assigned,
        "ensured_nodes": ensured,
        "backends": backends,
        "clip_embedded": False,
    }
    graph["metadata"] = meta
    return meta["director_audio_assignment"]


def _extract_json_object(text: str) -> dict[str, Any] | None:
    """Delegate to shared robust parser (fences + first object + trailing text)."""
    from jiuwenswarm.server.runtime.designer.script_analysis import (
        _extract_json_object as _shared_extract_json_object,
    )

    return _shared_extract_json_object(text)


def _storyboard_scenes(
    parsed: dict[str, Any], analysis: dict[str, Any]
) -> list[dict[str, Any]]:
    """Bind storyboard settings to the locations already described in the brief."""
    from jiuwenswarm.server.runtime.designer.script_analysis import _scene_name_is_placeholder

    merged: dict[str, dict[str, Any]] = {}
    for source in (analysis.get("scenes"), parsed.get("scenes")):
        if not isinstance(source, list):
            continue
        for i, sc in enumerate(source, start=1):
            if not isinstance(sc, dict):
                continue
            sid = str(sc.get("id") or f"set_{i}").strip()
            name = str(sc.get("name") or "").strip()
            desc = str(sc.get("description") or "").strip()
            if not name or _scene_name_is_placeholder(name, sid):
                name = desc
            existing = merged.get(sid)
            if not name and existing and str(existing.get("name") or "").strip():
                name = str(existing["name"])
            entry = {**sc, **(existing or {})}
            for field in ("physical_id", "access_path", "enclosure"):
                if isinstance(sc.get(field), str) and sc[field].strip():
                    entry[field] = sc[field].strip()
            if isinstance(sc.get("fixed_features"), list) and sc["fixed_features"]:
                entry["fixed_features"] = [v for v in sc["fixed_features"] if isinstance(v, str)]
            if isinstance(sc.get("anchors"), dict):
                entry["anchors"] = {**(entry.get("anchors") or {}), **sc["anchors"]}
            entry["id"] = sid
            entry["name"] = name
            if desc:
                entry["description"] = desc
            if existing and existing.get("description"):
                entry.update(description=existing["description"], name=existing.get("name") or name)
            merged[sid] = entry
    return list(merged.values())


def _shots_without_named_scene(parsed: dict[str, Any], scenes: list[dict[str, Any]]) -> list[str]:
    """Sorted setting_ids the shots cite without a named scene; empty when all valid."""
    named = {str(sc.get("id") or "") for sc in scenes if str(sc.get("name") or "").strip()}
    missing: list[str] = []
    shots = [s for s in (parsed.get("clips") or []) if isinstance(s, dict)]
    for i, sh in enumerate(shots, start=1):
        sid = str(sh.get("setting_id") or "").strip()
        if not sid:
            sid = next(iter(named)) if len(named) == 1 else f"set_{i}"
        if sid not in named and sid not in missing:
            missing.append(sid)
    return sorted(missing)


def note_user_canvas_edits(graph: DesignerExecutionGraph) -> list[str]:
    """Record add/remove actions so Director treats the user's canvas as fact."""
    meta = dict(graph.get("metadata") or {})
    raw = meta.get("user_canvas_edits")
    edits = [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []
    added = [item for item in edits if str(item.get("op") or "") == "add"]
    removed = [item for item in edits if str(item.get("op") or "") == "remove"]
    connected = [item for item in edits if str(item.get("op") or "") == "connect"]
    disconnected = [item for item in edits if str(item.get("op") or "") == "disconnect"]
    replaced = [item for item in edits if str(item.get("op") or "") == "replace"]
    if not edits:
        if "director_canvas_awareness" in meta:
            meta.pop("director_canvas_awareness", None)
            graph["metadata"] = meta
        return []

    def _brief(item: dict[str, Any]) -> dict[str, str]:
        brief = {
            "node_id": str(item.get("node_id") or ""),
            "label": str(item.get("label") or ""),
            "role": str(item.get("role") or ""),
            "type": str(item.get("type") or ""),
        }
        peer = str(item.get("peer_id") or "").strip()
        if peer:
            brief["peer_id"] = peer
        return brief

    meta["director_canvas_awareness"] = {
        "added": [_brief(item) for item in added[-20:]],
        "removed": [_brief(item) for item in removed[-20:]],
        "connected": [_brief(item) for item in connected[-20:]],
        "disconnected": [_brief(item) for item in disconnected[-20:]],
        "replaced": [_brief(item) for item in replaced[-20:]],
    }
    graph["metadata"] = meta
    notes: list[str] = []
    if added:
        notes.append(
            "canvas_added:" + ",".join(str(item.get("node_id") or "") for item in added[-8:])
        )
    if removed:
        notes.append(
            "canvas_removed:" + ",".join(str(item.get("node_id") or "") for item in removed[-8:])
        )
    if connected:
        notes.append(
            "canvas_connected:"
            + ",".join(
                f"{item.get('node_id') or ''}>{item.get('peer_id') or ''}" for item in connected[-8:]
            )
        )
    if disconnected:
        notes.append(
            "canvas_disconnected:"
            + ",".join(
                f"{item.get('node_id') or ''}>{item.get('peer_id') or ''}"
                for item in disconnected[-8:]
            )
        )
    if replaced:
        notes.append(
            "canvas_replaced:" + ",".join(str(item.get("node_id") or "") for item in replaced[-8:])
        )
    return notes


class Director:
    """Author the brief and storyboard, then compile the production graph.

    team.design replaced the Director conversation with the design leader.
    Live entry points: ``design.director_chain`` (authoring for
    ``designer_graph_autorun``) and :meth:`onboard_user_added_nodes`, called by
    ``designer_adapter._save_graph`` to promote user-drawn canvas nodes.
    """

    def onboard_user_added_nodes(self, graph: DesignerExecutionGraph) -> dict[str, Any]:
        """When the user adds canvas nodes: promote to LLM agents,
        assign tools and preserve the user’s prompt.

        Edges stay as the user drew them. Never deletes user_added orphans.
        Chat credentials are gated at Enter/chat/Play entry — never demote to
        handler when the model is missing.
        """
        from jiuwenswarm.common.design_generation_selection import reuse_catalogue_snapshot
        with reuse_catalogue_snapshot():
            from jiuwenswarm.server.runtime.designer.smart_graph import (
                find_non_contributing_node_ids,
            )

            notes: list[str] = []
            onboarded: list[str] = []
            notes.extend(note_user_canvas_edits(graph))

            from jiuwenswarm.server.runtime.designer.user_references import (
                is_uploaded_media_node,
            )

            for node in graph.get("nodes") or []:
                if not isinstance(node, dict):
                    continue
                cfg = dict(node.get("config") or {})
                nid = str(node.get("id") or "")
                # Uploaded references are routed by image classification, not by
                # the "user drew this node, do not invent edges" rule.
                if not nid or is_uploaded_media_node(node) or not cfg.get("user_added"):
                    continue
                onboarded.append(nid)
                if is_comfyui_node(node):
                    # Imported ComfyUI params go to vLLM-Omni verbatim; no agent rewrites them.
                    cfg["force_handler"] = True
                    cfg["skip_llm"] = True
                    cfg["delegate"] = "handler"
                    node["config"] = cfg
                    notes.append(f"comfyui:{nid}")
                    continue
                role = _role_key(node)
                tools = _tools_for_node(node)
                cfg["kind"] = "agent"
                cfg["tools"] = tools
                cfg["user_added"] = True
                cfg.pop("force_handler", None)
                cfg.pop("skip_llm", None)
                cfg["delegate"] = "agent"
                if not str(cfg.get("director_task") or "").strip():
                    cfg["director_task"] = (
                        f"User-added {role or node.get('type') or 'node'} agent. "
                        f"Use tools {', '.join(tools)}. "
                        "Respect film-wide style_lock, spatial_lock, and "
                        "costume/identity locks. Use only the edges the user connected. "
                        "Do not invent upstream or downstream links."
                    )[:800]
                notes.append(f"agent:{nid}")
                notes.append(f"unwired_until_user:{nid}")

                node["config"] = cfg

            user_added_ids: set[str] = set()
            for n in graph.get("nodes") or []:
                if isinstance(n, dict) and isinstance(n.get("config"), dict) and n["config"].get("user_added"):
                    user_added_ids.add(str(n.get("id") or ""))
            orphans = [nid for nid in find_non_contributing_node_ids(graph) if nid in user_added_ids]
            meta = dict(graph.get("metadata") or {})
            if orphans:
                meta["non_contributing_user_nodes"] = orphans
                meta["contribution_warning"] = (
                    "User-added nodes do not feed the final shot/compose: "
                    + ", ".join(orphans)
                    + ". Connect them into the pipeline if you want them in the film."
                )
            elif onboarded:
                meta.pop("non_contributing_user_nodes", None)
                meta.pop("contribution_warning", None)
            result = {
                "ok": True,
                "onboarded": onboarded,
                "orphans": orphans,
                "notes": notes[:80],
            }
            meta["director_user_node_onboard"] = result
            graph["metadata"] = meta
            return result

    async def author_creative_brief(
        self, graph: DesignerExecutionGraph
    ) -> dict[str, Any]:
        """LLM-author a detailed brief onto n_brief. Failures raise ``DesignerLlmError``."""
        from jiuwenswarm.server.runtime.designer.model_tools import (
            DesignerLlmError,
            LLM_API_ERROR,
            model_text_or_raise,
        )

        from jiuwenswarm.server.runtime.designer.pipeline.source_requirements import AUTHORING_RULE

        meta = dict(graph.get("metadata") or {})
        analysis = (
            dict(meta.get("script_analysis") or {})
            if isinstance(meta.get("script_analysis"), dict)
            else {}
        )
        characters = list(analysis.get("characters") or [])
        scenes = list(analysis.get("scenes") or [])
        audio = (
            dict(analysis.get("audio") or meta.get("audio_intent") or {})
            if isinstance(analysis.get("audio") or meta.get("audio_intent"), dict)
            else {}
        )
        user_prompt = str(graph.get("description") or "")
        brief_md = ""
        source = "llm"
        notes = "Director LLM authored creative brief."
        try:
            system = (
                "You are the Designer Director. Author a detailed creative brief "
                "for a short-form video. Explicit user facts and constraints are authoritative. "
                "When the request is sparse, creatively develop unspecified content into a "
                "specific, coherent concept instead of restating or stretching the premise. "
                "The brief MUST include: Creative concept; Narrative/content arc; a timed shot "
                "plan spanning the full requested duration; and Script/speech plan. "
                "For narrative or celebration content, build setup → development/turn → payoff. "
                "For advertising, build hook → desire/problem → demonstration/proof → payoff/CTA. "
                "Each timed shot must add new action, information, or emotion—no filler, repeated "
                "action, or duplicate camera coverage. In Script/speech plan, write concise exact "
                "dialogue or voiceover lines with speaker and timing. Speech is the default. "
                "Do not choose visual-only storytelling, silent lip-sync, or 无声 unless the "
                "user explicitly asked for mime, a silent film, or no dialogue. Never add "
                "speech when the user requested that. Also cover: character identity locks "
                "(face/hair/body/costume) for every on-screen person, including unnamed groups "
                "that share one look; list that character on every shot where they are visible, "
                "scene geography (spatial lock), motion consistency, time-coherent continuity "
                "(do not undo a completed shot on a later shot), "
                "shot-view coverage for every named moment, audio policy, and one explicit "
                "Visual Style section. Preserve the user's exact visual medium and rendering "
                "details; use the provided style_lock when present. "
                "Preserve all explicit people, places, brand facts, claims, and requested events; "
                "creative enrichment may fill only details the user left unspecified. "
                "Respond with markdown brief only (no JSON wrapper)."
            ) + AUTHORING_RULE + _language_rule()
            result = await call_model_tool(
                prompt=json.dumps(
                    {
                        "user_prompt": user_prompt,
                        "source_requirements": (analysis.get("source_requirements") or {}).get("facts", []),
                        "movable_props": analysis.get("movable_props") or [],
                        "characters": characters,
                        "scenes": scenes,
                        "clips": analysis.get("clips"),
                        "style_lock": analysis.get("style_lock"),
                        "audio": audio,
                        "spatial_lock_by_setting": meta.get("spatial_lock_by_setting") or {},
                        "director_brief_notes": meta.get("director_brief_notes")
                        or ((meta.get("director_plan") or {}).get("brief_notes")),
                    },
                    ensure_ascii=False,
                ),
                system=system,
                max_tokens=32768,
            )
            text = model_text_or_raise(result)
            if len(text) <= 80:
                raise DesignerLlmError(
                    "Chat model returned an empty or too-short creative brief.",
                    code=LLM_API_ERROR,
                )
            brief_md = text if text.lstrip().startswith("#") else f"# Brief\n\n{text}"
            source = "llm"
            notes = "Director LLM authored creative brief."
        except DesignerLlmError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.info("Director author_creative_brief LLM failed", exc_info=True)
            raise DesignerLlmError(
                f"Chat model request failed while authoring the brief: {exc}",
                code=LLM_API_ERROR,
            ) from exc
        if not brief_md:
            raise DesignerLlmError(
                "Designer requires LLM to author the creative brief.",
                code=LLM_API_ERROR,
            )
        from jiuwenswarm.server.runtime.designer.media_model_playbook import (
            ensure_audio_statement,
            ensure_visual_style_statement,
            synchronize_graph_style_from_brief,
        )

        brief_md = ensure_visual_style_statement(
            brief_md,
            analysis.get("style_lock") if isinstance(analysis.get("style_lock"), dict) else {},
        )
        brief_md = ensure_audio_statement(brief_md, meta.get("audio_plan"))

        stamped = False
        for node in graph.get("nodes") or []:
            cfg = dict(node.get("config") or {})
            if _role_key(node) != "brief" and str(node.get("id") or "") != "n_brief":
                continue
            cfg.pop("skip_llm", None)
            cfg["kind"] = "agent"
            node["config"] = cfg
            stamped = True
            break
        meta["approved_brief"] = brief_md
        graph["metadata"] = meta
        synchronize_graph_style_from_brief(graph, brief_md)
        meta = dict(graph.get("metadata") or {})
        meta["director_brief_ack"] = {
            "ok": True,
            "source": source,
            "notes": notes,
            "stamped": stamped,
            "chars": len(brief_md),
        }
        graph["metadata"] = meta
        return dict(meta["director_brief_ack"])

    async def author_storyboard(
        self, graph: DesignerExecutionGraph
    ) -> dict[str, Any]:
        """LLM-author planned_shots; the storyboard table is rendered from them. Failures raise."""
        from jiuwenswarm.server.runtime.designer.handlers.text_nodes import render_storyboard_table
        from jiuwenswarm.server.runtime.designer.model_tools import (
            DesignerLlmError,
            LLM_API_ERROR,
            model_text_or_raise,
        )

        from jiuwenswarm.server.runtime.designer.pipeline.source_requirements import AUTHORING_RULE

        meta = dict(graph.get("metadata") or {})
        analysis = (
            dict(meta.get("script_analysis") or {})
            if isinstance(meta.get("script_analysis"), dict)
            else {}
        )
        characters = list(analysis.get("characters") or [])
        shots = list(analysis.get("clips") or [])
        user_prompt = str(graph.get("description") or "")
        # Keep the enriched timed shot and speech sections available to storyboard authoring.
        approved_brief = str(meta.get("approved_brief") or "")
        source = ""
        notes = "Director LLM authored storyboard."
        try:
            system = (
                "You are the Designer Director. Author the storyboard as structured "
                "shots grouped by setting_id. Reuse the supplied scene IDs. Declare each new setting in scenes "
                "with a place name and description. Set scene_card=false for a text-only setting where the "
                "user requested no scene image generation. FIRST list every "
                "actor as characters[] (id, name, description, identity_attrs) — one identity card "
                "each, including unnamed groups that share one look. Put that id in on_screen "
                "for actors in frame, including close-ups. Use offscreen for actors outside the frame. "
                + CLOTHING_PARTS_RULE
                + "Copy the approved Brief's visual style exactly into style_lock; never "
                "substitute a model or leaf default. "
                "Different setting_id = DIFFERENT place (distinct architecture). "
                "Shots are consecutive time windows. Copy the approved timings, cast, places, "
                "style and action exactly, including explicit exceptions. Describe only this shot's "
                "motion in action. Keep clothing, blocking and camera in their own fields. "
                "Materialize the Brief's Script/speech plan as exact speech_by_character and "
                "speech_line values so later clips can speak them. Speech is the default: "
                "every shot where someone talks needs character_id→exact line in "
                "speech_by_character and the joined speech_line, in language_lock. "
                "Copy lines the Brief already wrote. If the Brief left them out and the user "
                "did not ask for mime, a silent film, or no dialogue, write short exact lines "
                "and put them in those fields. Do not leave speaking shots empty, and do not "
                "substitute silent lip-sync, (silent), or 无声 for words. "
                "Empty speech fields only when nobody speaks in that window, or the user asked "
                "for no dialogue. "
                "Use each storyboard row with the shared room and relevant character sheets. "
                "Include the identity sheet for partial entrances. Voice alone has no visible actor. "
                "Cast absent from a setting must not appear there. "
                "Use the approved scene specs. Crowd/extras persist across same-setting shots "
                "unless they exit. Each shot needs timeline, camera, action, "
                "on_screen, offscreen, cast_actions, featured_cast_ids, setting_id, "
                "crowd_spec {present,density,placement} decided from the shot's meaning "
                "in any language (present=true when unnamed people are visible, false only "
                "when you are confident the shot is empty of them, null when undetermined), "
                "start_state {pose,seats,facing,on_screen,offscreen}, "
                "end_state {pose,seats,facing,exited,speech_done,on_screen}, "
                "continuity_lock, clip_prompt, exiting_character_ids (REQUIRED: name every "
                "character whose body leaves this setting during the shot; an exit written only "
                "in the action prose is lost downstream), "
                "speech_by_character (map character_id→exact spoken line for this shot; "
                "empty {} only when nobody speaks in this window), speech_line (joined fallback). "
                "Write each row as an independently filmable assignment consistent with the approved brief and original request. "
                "Record opening prop_owners, prop_hands, prop_locations and prop_states. Supply timed "
                "changes in chronological state_beats. Include final pose and resting locations. "
                f"{STAGING_RULE}"
                "Make openings explicit including raised objects. Never refer to another shot or use 'same as before'. "
                "Set wardrobe_override only for a shot-specific costume exception. Use story_thread to separate "
                "flashbacks or parallel action. Anchor actors to room landmarks, then describe screen positions "
                "for THIS camera, including crosses, reverse angles and entrances. Distinguish sound cues from speech. "
                "Exactly one shot has emotion=climax. Each shot includes irreversible "
                "(what is newly true at the last frame) and cast_states "
                "keyed by actor ID. Keep each identity_attrs key tied to its original character. "
                "Shots are self-contained continuity windows — do not rely on prior "
                "clip media. "
                + "Film-wide locks: language_lock (e.g. en/zh — ALL dialogue in that "
                "language), bgm_lock {user_request,mood,style,instruments,tempo_bpm,key,"
                "continuity,rule}, include_speech, include_music. "
                + _BGM_LOCK_RULE
                + "Respond JSON only: "
                '{"style_lock":{"look":"...","medium":"..."},'
                '"characters":[{"id":"char_1","name":"...","description":"...","identity_attrs":{},'
                '"clothing_parts":{"top":"...","bottom":"...","outerwear":"","footwear":"...",'
                '"accessories":"","outfit":""}}],'
                '"scenes":[{"id":"set_1","physical_id":"set_1","name":"...","description":"...","anchors":{},"scene_card":null}],'
                '"clips":[{"clip_index":1,"timeline":"<copy this shot timeline from the approved brief>",'
                '"camera":"...","story_thread":"main","state_beats":[{"time":"2s","action":"...",'
                '"prop_owners":{},"prop_hands":{},"prop_locations":{},"prop_states":{},"received_by":{},"released_to":{},"contact_at":{},"visible_parts":{},"pose":"..."}],'
                '"cast_states":{"char_1":{"wardrobe_override":"","visible_parts":"","visible_slots":[],"visible_identity_attributes":[],"excluded_parts":"",'
                '"anchor_id":"","destination_anchor_id":"","mark_index":null,"position":""}},'
                '"action":"...","on_screen":["char_1"],"offscreen":["char_2"],'
                '"featured_cast_ids":["char_1"],"cast_actions":{"char_1":"..."},'
                '"ensemble_cast_ids":["char_1","char_2"],"setting_id":"set_1",'
                '"crowd_spec":{"present":true,"density":"a dozen","placement":"in_frame"},'
                '"clip_strategy":"compose_from_character_specs",'
                '"blocking":{"camera_facing":"north","positions":[{"character_id":"char_1","world_side":"west"}]},'
                '"start_state":{"pose":"...","seats":{},"facing":"...","prop_owners":{},"prop_hands":{},"prop_locations":{},"prop_states":{}},'
                '"end_state":{"pose":"...","exited":[],"speech_done":"...","prop_owners":{},"prop_hands":{},"prop_locations":{},"prop_states":{}},'
                '"continuity_lock":{"forbid":"..."},"clip_prompt":"...",'
                '"exiting_character_ids":[],'
                '"speech_by_character":{"char_1":"exact line"},"speech_line":"..."}],'
                '"language_lock":"<spoken language code, e.g. zh or en>",'
                '"bgm_lock":{"user_request":"<user\'s music words verbatim, or empty>",'
                '"mood":"...","style":"...","instruments":"...","tempo_bpm":"110-128",'
                '"key":"D minor","continuity":"same bed","rule":"non-vocal underscore"},'
                '"include_speech":true,"include_music":true,'
                '"notes":"...","target_clip_count":N}'
            ) + AUTHORING_RULE + _language_rule() + POSITIVE_VISUAL_RULE
            result = await call_model_tool(
                prompt=json.dumps(
                    {
                        "user_prompt": user_prompt,
                        "source_requirements": (analysis.get("source_requirements") or {}).get("facts", []),
                        "movable_props": analysis.get("movable_props") or [],
                        "approved_brief": approved_brief,
                        "style_lock": analysis.get("style_lock"),
                        "characters": characters,
                        "scenes": analysis.get("scenes") or [],
                        "clips": shots,
                        "spatial_lock_by_setting": meta.get("spatial_lock_by_setting") or {},
                        "rule": (
                            "Multi-shot storyboard required when multiple moments exist. "
                            "Write exact speech_by_character and speech_line on every shot "
                            "where someone talks, so later clips can speak those lines."
                        ),
                    },
                    ensure_ascii=False,
                ),
                system=system,
                max_tokens=65536,
            )
            text = model_text_or_raise(result)
            parsed = _extract_json_object(text) or {}
            llm_chars = parsed.get("characters") if isinstance(parsed.get("characters"), list) else []
            if llm_chars:
                cleaned_chars: list[dict[str, Any]] = []
                for i, raw in enumerate(llm_chars, start=1):
                    if not isinstance(raw, dict):
                        continue
                    cleaned_chars.append(_llm_character_card(raw, i, characters))
                if cleaned_chars:
                    source_record = analysis.get("source_requirements") or {}
                    if analysis.get("motion_reference") and not characters and not classified_image_slots(analysis):
                        # A movement guide supplies no identities. The storyboard can
                        # be the first place a moving subject is assigned a sheet.
                        visible = {cid for row in parsed.get("clips") or [] if isinstance(row, dict)
                                   for cid in row.get("on_screen") or [] if isinstance(cid, str)}
                        characters = [card for card in cleaned_chars if card["id"] in visible]
                        source_record["cast_ids"] = [card["id"] for card in characters]
                    else:
                        characters = _merge_analysed_cast(
                            cleaned_chars, characters, source_record.get("cast_ids"),
                        )
                    analysis["characters"] = characters
                    notes = "Director LLM authored cast + storyboard."
            analysis["scenes"] = _storyboard_scenes(parsed, analysis)
            llm_shots = parsed.get("clips") if isinstance(parsed.get("clips"), list) else []
            if llm_shots:
                cleaned: list[dict[str, Any]] = []
                for i, raw in enumerate(llm_shots, start=1):
                    if not isinstance(raw, dict) or not raw or raw.get("clip_index", i) not in (i, str(i)):
                        raise DesignerLlmError(f"Invalid storyboard shot {i}.", code=LLM_API_ERROR)
                    shot = dict(raw)
                    shot["clip_index"] = i
                    action = str(shot.get("action") or shot.get("character_action") or shot.get("clip_prompt") or "").strip()
                    if not action:
                        raise DesignerLlmError(f"Missing action for storyboard shot {i}.", code=LLM_API_ERROR)
                    shot["action"] = action
                    if not str(shot.get("timeline") or "").strip():
                        shot["timeline"] = f"{(i - 1) * 5:.1f}-{i * 5:.1f}s"
                    if isinstance(shot.get("continuity_lock"), dict):
                        shot["continuity_lock"] = {
                            str(k): str(v) for k, v in shot["continuity_lock"].items()
                        }
                    if isinstance(shot.get("speech_by_character"), dict):
                        shot["speech_by_character"] = {
                            str(k): str(v)
                            for k, v in shot["speech_by_character"].items()
                            if str(v).strip()
                        }
                    if shot.get("speech_line"):
                        shot["speech_line"] = str(shot.get("speech_line"))
                    cleaned.append(shot)
                if cleaned:
                    shots = cleaned
                    analysis["clips"] = cleaned
                    from jiuwenswarm.server.runtime.designer.pipeline.scene_scope import canonicalize_settings

                    canonicalize_settings(analysis)
                    from jiuwenswarm.server.runtime.designer.pipeline.source_requirements import apply_sheet_wardrobes

                    apply_sheet_wardrobes(analysis)
                    source = "llm"
                    analysis["source"] = "llm"
                    notes = str(parsed.get("notes") or "Director LLM authored storyboard.")[
                        :1000
                    ]
            # Film-wide audio locks from Director storyboard JSON.
            audio = dict(analysis.get("audio") or {})
            if parsed.get("language_lock"):
                analysis["language_lock"] = str(parsed.get("language_lock"))[:16]
                audio["language_lock"] = analysis["language_lock"]
            bgm_lock = parsed.get("bgm_lock")
            if isinstance(bgm_lock, dict):
                analysis["bgm_lock"] = {
                    str(k): str(v)[:280] for k, v in bgm_lock.items()
                }
                audio["bgm_lock"] = analysis["bgm_lock"]
            if "include_speech" in parsed:
                audio["include_speech"] = bool(parsed.get("include_speech"))
            if "include_music" in parsed:
                audio["include_music"] = bool(parsed.get("include_music"))
            if audio.get("include_speech") and audio.get("include_music"):
                audio["policy"] = "speech_and_music"
            elif audio.get("include_speech"):
                audio["policy"] = "speech"
            elif audio.get("include_music"):
                audio["policy"] = audio.get("policy") or "optional_music"
            analysis["audio"] = audio
            if source != "llm":
                raise DesignerLlmError(
                    "Chat model did not return a usable storyboard.",
                    code=LLM_API_ERROR,
                )
        except DesignerLlmError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.info("Director author_storyboard LLM failed", exc_info=True)
            raise DesignerLlmError(
                f"Chat model request failed while authoring the storyboard: {exc}",
                code=LLM_API_ERROR,
            ) from exc

        from jiuwenswarm.server.runtime.designer.audio_locks import (
            ensure_audio_locks_on_analysis,
            is_spoken_line,
            user_declined_speech,
        )

        analysis = ensure_audio_locks_on_analysis(analysis, user_prompt)
        shots = list(analysis.get("clips") or shots)
        # Crowd is setting-level state established by the storyboard's first
        # shot of each setting; later shots inherit it in clip_policy. No
        # separate per-shot decision pass runs here.
        if shots and not user_declined_speech(user_prompt):
            has_line = any(
                is_spoken_line(str(s.get("speech_line") or ""))
                or (
                    isinstance(s.get("speech_by_character"), dict)
                    and any(is_spoken_line(str(v)) for v in s["speech_by_character"].values())
                )
                for s in shots
                if isinstance(s, dict)
            )
            if not has_line:
                raise DesignerLlmError(
                    "Chat model did not write spoken lines into the storyboard.",
                    code=LLM_API_ERROR,
                )
        characters = list(analysis.get("characters") or characters)
        meta["language_lock"] = str(analysis.get("language_lock") or "en")
        if isinstance(analysis.get("bgm_lock"), dict):
            meta["bgm_lock"] = analysis["bgm_lock"]

        if not shots:
            raise DesignerLlmError(
                "Chat model did not return a usable storyboard.",
                code=LLM_API_ERROR,
            )
        sb_md = render_storyboard_table(shots, characters, current_content_language())

        from jiuwenswarm.server.runtime.designer.media_model_playbook import (
            synchronize_graph_style_from_brief,
        )

        stamped = False
        for node in graph.get("nodes") or []:
            cfg = dict(node.get("config") or {})
            if _role_key(node) != "storyboard" and str(node.get("id") or "") != "n_storyboard":
                continue
            cfg.pop("skip_llm", None)
            cfg["planned_shots"] = shots
            node["config"] = cfg
            stamped = True
            break
        analysis.update(clips=shots, target_clip_count=len(shots))
        meta["script_analysis"] = analysis
        meta["approved_storyboard"] = sb_md
        graph["metadata"] = meta
        synchronize_graph_style_from_brief(graph, str(meta.get("approved_brief") or ""))
        meta = dict(graph.get("metadata") or {})
        meta["director_storyboard_ack"] = {
            "ok": True,
            "source": source,
            "notes": notes,
            "stamped": stamped,
            "shot_count": len(shots),
            "language_lock": meta.get("language_lock"),
            "bgm_lock": bool(meta.get("bgm_lock")),
        }
        graph["metadata"] = meta
        return dict(meta["director_storyboard_ack"])


    def build_execution_graph(self, graph: DesignerExecutionGraph) -> dict[str, Any]:
        """Compile the authored shots without sending a second creative request."""
        from copy import deepcopy

        from jiuwenswarm.server.runtime.designer.handlers.text_nodes import render_storyboard_table
        from jiuwenswarm.server.runtime.designer.smart_graph import (
            apply_runtime_delegate,
            build_smart_video_graph,
        )
        from jiuwenswarm.server.runtime.designer.model_tools import (
            DesignerLlmError,
            LLM_API_ERROR,
        )

        meta = dict(graph.get("metadata") or {})
        analysis = deepcopy(meta.get("script_analysis") or {})
        shots = analysis.get("clips") or []
        if not isinstance(shots, list) or not shots or any(not isinstance(row, dict) or not row for row in shots):
            raise DesignerLlmError("Missing structured storyboard shots.", code=LLM_API_ERROR)
        if any(row.get("clip_index", i) not in (i, str(i)) for i, row in enumerate(shots, 1)):
            raise DesignerLlmError("Invalid storyboard shot order.", code=LLM_API_ERROR)
        scenes = _storyboard_scenes({}, analysis)
        missing = _shots_without_named_scene(analysis, scenes)
        if missing and (scenes or not classified_image_slots(analysis)):
            raise DesignerLlmError(f"Missing storyboard settings: {', '.join(missing)}", code=LLM_API_ERROR)
        analysis["scenes"] = scenes
        analysis["target_clip_count"] = len(shots)
        user_prompt = str(graph.get("description") or meta.get("user_prompt") or "")
        old_id = str(graph.get("graph_id") or "")
        project_id = str(graph.get("project_id") or "project")
        rebuilt = build_smart_video_graph(
            project_id=project_id,
            prompt=user_prompt,
            analysis=analysis,
            title=str(graph.get("title") or "") or None,
            authored=True,
        )
        rebuilt["graph_id"] = old_id or rebuilt.get("graph_id")
        rebuilt["project_id"] = project_id
        rmeta = dict(rebuilt.get("metadata") or {})
        for key in (
            "approved_brief",
            "user_prompt",
            "capability_plan",
            "use_prior_feedback",
            "director_storyboard_ack",
            "prior_feedback",
            "last_improvement_plan",
            "director_skill_excerpt",
            "active_director_skill",
        ):
            if key in meta and meta.get(key) is not None:
                rmeta[key] = meta.get(key)
        rows = rmeta["script_analysis"]["clips"]
        if len(rows) != len(shots):
            raise DesignerLlmError("Storyboard shot count changed during compilation.", code=LLM_API_ERROR)
        rmeta["approved_storyboard"] = render_storyboard_table(
            rows, rmeta["script_analysis"].get("characters") or [], current_content_language()
        )
        rmeta["director_graph_ack"] = {"ok": True, "source": "storyboard", "shot_count": len(rows)}
        rebuilt["metadata"] = rmeta
        carry_user_references(meta, rebuilt)
        rebuilt = apply_runtime_delegate(rebuilt)
        graph.clear()
        graph.update(rebuilt)
        return dict(rmeta["director_graph_ack"])

    def validate_plan_structure(self, graph: DesignerExecutionGraph) -> dict[str, Any]:
        """Bind tools, inputs and output sinks without rewriting authored content."""
        from jiuwenswarm.common.design_generation_selection import reuse_catalogue_snapshot
        from jiuwenswarm.server.runtime.designer.pipeline.storyboard_inputs import reconcile_storyboard_inputs

        with reuse_catalogue_snapshot():
            reconcile_storyboard_inputs(graph)
            self._enforce_leaf_agents(graph)
            audio = assign_audio_node_agents(graph)
            agents = self.ensure_agents_and_prune(graph)
            return {"ok": True, "source": "structural", "audio_assignment": audio, "ensure_agents": agents}

    @staticmethod
    def ensure_agents_and_prune(graph: DesignerExecutionGraph) -> dict[str, Any]:
        """Stamp creative nodes as agents; force_handler uploads stay handlers.

        Chat credentials are gated at Enter/chat/Play. This only stamps topology —
        missing credentials surface on the first ``call_model_tool``.
        """
        from jiuwenswarm.server.runtime.designer.smart_graph import prune_non_contributing_nodes

        notes: list[str] = []
        for node in graph.get("nodes") or []:
            if not isinstance(node, dict):
                continue
            cfg = dict(node.get("config") or {})
            nid = str(node.get("id") or "")
            if not nid:
                continue
            cfg["kind"] = "agent"
            tools = _tools_for_node(node)
            if list(cfg.get("tools") or []) != tools:
                notes.append(f"tools:{nid}")
            cfg["tools"] = tools
            if cfg.get("force_handler"):
                cfg["delegate"] = "handler"
                cfg["skip_llm"] = True
                notes.append(f"force_handler:{nid}")
            else:
                cfg.pop("force_handler", None)
                cfg.pop("skip_llm", None)
                cfg["delegate"] = "agent"
            node["config"] = cfg

        pruned = prune_non_contributing_nodes(graph)
        notes.extend([f"pruned:{x}" for x in pruned])

        # Wire planned shots and audio while preserving explicit additional connections.
        ids = {str(n.get("id") or "") for n in (graph.get("nodes") or []) if isinstance(n, dict)}
        if "n_compose" in ids:
            compose = next(n for n in graph["nodes"] if isinstance(n, dict) and n.get("id") == "n_compose")
            required = (compose.get("config") or {}).get("required_clip_ids")
            edges = [e for e in (graph.get("edges") or []) if isinstance(e, dict)]
            existing = {
                (str(e.get("source") or ""), str(e.get("target") or "")) for e in edges
            }
            for node in graph.get("nodes") or []:
                if not isinstance(node, dict):
                    continue
                nid = str(node.get("id") or "")
                cfg_node = node.get("config") if isinstance(node.get("config"), dict) else {}
                if cfg_node.get("user_added"):
                    continue
                role = _role_key(node)
                is_clip = role == "clip" or nid.startswith("n_clip")
                if is_clip and isinstance(required, list) and nid not in required:
                    continue
                if is_clip or role in {"speech", "music"}:
                    key = (nid, "n_compose")
                    if key not in existing and nid != "n_compose":
                        edges.append(
                            {
                                "id": f"e_{nid}_compose",
                                "source": nid,
                                "target": "n_compose",
                                "kind": "data",
                            }
                        )
                        existing.add(key)
                        notes.append(f"compose_sink:{nid}")
            graph["edges"] = edges
            # Compose inputs list stays in sync.
            for node in graph.get("nodes") or []:
                if str(node.get("id") or "") != "n_compose":
                    continue
                cfg = dict(node.get("config") or {})
                inputs = [
                    str(e.get("source") or "")
                    for e in (graph.get("edges") or [])
                    if str(e.get("target") or "") == "n_compose"
                ]
                cfg["inputs"] = [x for x in inputs if x]
                node["config"] = cfg
                break

        result = {
            "ok": True,
            "notes": notes[:60],
            "pruned": list(pruned),
        }
        meta = dict(graph.get("metadata") or {})
        meta["director_ensure_agents"] = result
        graph["metadata"] = meta
        return result

    def audit_contribution_for_run(self, graph: DesignerExecutionGraph) -> dict[str, Any]:
        """Warn (do not block) when user-added nodes never reach the final compose/shot."""
        from jiuwenswarm.server.runtime.designer.smart_graph import (
            find_non_contributing_node_ids,
        )

        # Re-onboard + soft-wire before auditing so Run sees latest Director decisions.
        try:
            self.onboard_user_added_nodes(graph)
        except Exception:  # noqa: BLE001
            logger.debug("user node onboard during run audit failed", exc_info=True)
        orphans = []
        for nid in find_non_contributing_node_ids(graph):
            for n in graph.get("nodes") or []:
                if not isinstance(n, dict) or str(n.get("id") or "") != nid:
                    continue
                cfg = n.get("config") if isinstance(n.get("config"), dict) else {}
                if cfg.get("user_added"):
                    orphans.append(nid)
                break
        warning = ""
        if orphans:
            warning = (
                "Warning: user-added nodes do not contribute to the final shot/compose ("
                + ", ".join(orphans)
                + "). Connect them into the pipeline if you want them in the film. "
                "Running anyway."
            )
        meta = dict(graph.get("metadata") or {})
        if orphans:
            meta["non_contributing_user_nodes"] = orphans
            meta["contribution_warning"] = warning
        else:
            meta.pop("non_contributing_user_nodes", None)
            meta.pop("contribution_warning", None)
        meta["director_contribution_audit"] = {
            "ok": True,
            "orphans": orphans,
            "warning": warning,
            "blocked": False,
        }
        graph["metadata"] = meta
        return dict(meta["director_contribution_audit"])

    @staticmethod
    def _enforce_leaf_agents(graph: DesignerExecutionGraph) -> list[str]:
        """Every leaf is an LLM agent with tools (uploads stay force_handler)."""
        from jiuwenswarm.common.design_generation_selection import reuse_catalogue_snapshot
        with reuse_catalogue_snapshot():
            notes: list[str] = []
            for node in graph.get("nodes") or []:
                if not isinstance(node, dict):
                    continue
                cfg = dict(node.get("config") or {})
                nid = str(node.get("id") or "")
                if not nid:
                    continue
                cfg["kind"] = "agent"
                tools = _tools_for_node(node)
                if list(cfg.get("tools") or []) != tools:
                    notes.append(f"tools:{nid}")
                cfg["tools"] = tools
                if cfg.get("force_handler"):
                    cfg["delegate"] = "handler"
                    cfg["skip_llm"] = True
                    notes.append(f"force_handler:{nid}")
                else:
                    cfg.pop("force_handler", None)
                    cfg.pop("skip_llm", None)
                    cfg["delegate"] = "agent"
                try:
                    role_key = _role_key(node)
                    if role_key in {"clip", "video", "scene", "character"}:
                        from jiuwenswarm.server.runtime.designer.pipeline.media_prompt_limits import (
                            media_prompt_limit_packet,
                            resolve_prompt_limit,
                        )

                        kind = "video" if role_key in {"clip", "video"} else "image"
                        lim = resolve_prompt_limit(kind)
                        cfg["prompt_char_limit"] = lim.max_chars
                        cfg["prompt_limit_guidance"] = lim.guidance()
                        if "media_prompt_limits" not in cfg:
                            cfg["media_prompt_limits"] = media_prompt_limit_packet()
                except Exception:  # noqa: BLE001
                    pass
                node["config"] = cfg
            return notes

def _set_visible_cast(target: dict, ids: list[str]) -> None:
    visible = list(dict.fromkeys(ids))
    target["character_ids"] = visible
    target["on_screen"] = list(visible)
    for field in ("on_camera_cast_ids", "visible_cast_ids", "compose_cast_ids"):
        if field in target:
            target[field] = list(visible)
    if "featured_cast_ids" in target:
        target["featured_cast_ids"] = [cid for cid in target["featured_cast_ids"] or [] if cid in visible]
    target["offscreen"] = [cid for cid in target.get("offscreen") or [] if cid not in visible]
    if "off_screen_cast_ids" in target:
        target["off_screen_cast_ids"] = list(target["offscreen"])
    occupancy = dict(target.get("occupancy") or {})
    occupancy["must_appear"] = list(visible)
    for key in ("must_not_appear", "offscreen"):
        occupancy[key] = [cid for cid in occupancy.get(key) or [] if cid not in visible]
    target["occupancy"] = occupancy
