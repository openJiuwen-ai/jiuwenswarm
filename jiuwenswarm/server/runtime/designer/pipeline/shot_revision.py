# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Compare the user-editable dependencies of one running shot or composition."""

import hashlib
import json
import uuid
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import url2pathname

from jiuwenswarm.server.runtime.designer.pipeline.scene_scope import shot_prop_lines
from jiuwenswarm.server.runtime.designer.pipeline.source_requirements import delivery_facts


def _dependencies(graph: dict, node_id: str) -> dict:
    nodes = {n.get("id"): n for n in graph.get("nodes") or [] if isinstance(n, dict)}
    node = nodes.get(node_id) or {}
    cfg = node.get("config") or {}
    meta = graph.get("metadata") or {}
    analysis = meta.get("script_analysis") or {}
    index = int(cfg.get("clip_index") or 0)
    fields = ("user_edit_prompt", "clip_action", "camera", "setting_id", "scene_node_id", "on_screen",
              "occupancy", "speech_line", "costume_by_id", "wardrobe_lock", "cast_states",
              "duration_sec", "reference_call_mode", "reference_image_plan", "reference_first_frame",
              "speech_by_character", "style_lock", "character_ids", "clothing_parts", "identity_attrs",
              "approved_face_crop", "reference_file", "reference_audio", "audio_settings", "audio_policy",
              "state_beats", "blocking", "start_state", "end_state", "camera_move", "walk_path", "absent_prop_ids",
              "agent_draft_prompt", "attachment_node_order", "required_clip_ids", "video_settings")
    sources = []
    for edge in graph.get("edges") or []:
        if edge.get("target") != node_id:
            continue
        parent = nodes.get(edge.get("source")) or {}
        pcfg = parent.get("config") or {}
        ref = parent.get("output_ref") or {}
        uri = urlparse(str(ref.get("uri") or ""))
        version = None
        if uri.scheme == "file" and not uri.netloc:
            path = Path(url2pathname(uri.path))
            try:
                with path.open("rb") as stream:
                    version = hashlib.file_digest(stream, "sha256").hexdigest()
            except OSError:
                pass
        sources.append((parent.get("id"), edge.get("kind"),
                        ref, version, {k: pcfg[k] for k in fields if k in pcfg}))
    selected = {k: cfg[k] for k in fields if k in cfg}
    identities = set(cfg.get("on_screen") or [])
    identities.update(cfg.get("character_ids") or [])
    identities.update((cfg.get("occupancy") or {}).get("partial") or [])
    cast = [ch for ch in analysis.get("characters") or [] if isinstance(ch, dict) and ch.get("id") in identities]
    facts = delivery_facts(analysis, index, cfg) if index else []
    if index:
        selected["props"] = shot_prop_lines(analysis, cfg, facts)
    return {"shot settings": selected, "ordered inputs": sources, "cast": cast,
            "source requirements": facts, "video settings": meta.get("video_settings")}


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def fingerprint(graph: dict, node_id: str) -> str:
    return _digest(list(_dependencies(graph, node_id).values()))


def begin_attempt(graph, node, cfg):
    from jiuwenswarm.server.runtime.designer.graph_store import DesignerGraphStore

    graph_id, nid = graph.get("graph_id"), node.get("id")
    if not graph_id or not nid:
        return

    def select(stored):
        target = next((n for n in stored["nodes"] if n.get("id") == nid), None)
        if not target:
            return False
        parts = _dependencies(stored, nid)
        attempt = {"id": uuid.uuid4().hex, "dependencies": _digest(list(parts.values())),
                   "input_digests": {key: _digest(value) for key, value in parts.items()}}
        target.setdefault("config", {})["selected_media_attempt"] = attempt
        cfg["selected_media_attempt"] = attempt
        return True

    DesignerGraphStore.update_existing(graph_id, select)


def current_attempt(stored, node_id, attempt):
    node = next((n for n in stored.get("nodes") or [] if n.get("id") == node_id), {})
    selected = (node.get("config") or {}).get("selected_media_attempt")
    return selected == attempt and fingerprint(stored, node_id) == attempt["dependencies"]


def finish_attempt(graph, node, cfg, output):
    from jiuwenswarm.server.runtime.designer.graph_store import DesignerGraphStore

    attempt = cfg.get("selected_media_attempt")
    if not attempt:
        return
    accepted = False
    nid = node["id"]

    def publish(stored):
        nonlocal accepted
        target = next((n for n in stored["nodes"] if n.get("id") == nid), None)
        if not target:
            return False
        accepted = current_attempt(stored, nid, attempt)
        target_cfg = target.setdefault("config", {})
        if accepted:
            target["output_ref"] = output
            for field in ("submitted_request", "render_observation", "reference_manifest", "reference_binding",
                          "last_wan_prompt", "last_approved_prompt", "clip_prompt_preview", "regenerate_packet",
                          "submitted_character_node_order"):
                if field in cfg:
                    target_cfg[field] = cfg[field]
        else:
            history = target_cfg.setdefault("superseded_media", {})
            parts = _dependencies(stored, nid)
            changed = [key for key, value in parts.items() if key in attempt.get("input_digests", {})
                       and _digest(value) != attempt["input_digests"][key]]
            if target_cfg.get("selected_media_attempt") != attempt:
                changed.append("selected generation")
            history[attempt["id"]] = {
                "changed_inputs": changed,
                "output_ref": output, "request": cfg.get("submitted_request"),
                "reference_manifest": cfg.get("reference_manifest", []),
                "reference_binding": cfg.get("reference_binding", ""),
                "render_observation": cfg.get("render_observation", {}),
            }
        return True

    DesignerGraphStore.update_existing(graph["graph_id"], publish)
    if not accepted:
        raise ValueError("Shot inputs or the selected generation changed while rendering; result saved in history.")
