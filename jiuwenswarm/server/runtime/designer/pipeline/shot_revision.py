# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Compare the user-editable dependencies of one running shot or composition."""

import hashlib
import json
import uuid
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import url2pathname

from .source_requirements import shot_facts


def fingerprint(graph: dict, node_id: str) -> str:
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
              "approved_face_crop", "reference_file", "reference_audio", "audio_settings")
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
    cast = [ch for ch in analysis.get("characters") or [] if isinstance(ch, dict) and ch.get("id") in identities]
    facts = [f for f in shot_facts(analysis.get("source_requirements") or {}, index)
             if not f.get("subject") or f["subject"] in {ch.get("name") for ch in cast}
             or f.get("first_shot") == index] if index else []
    payload = [selected, sources, cast, facts, meta.get("video_settings")]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def begin_attempt(graph, node, cfg):
    from ..graph_store import DesignerGraphStore

    graph_id, nid = graph.get("graph_id"), node.get("id")
    if not graph_id or not nid:
        return

    def select(stored):
        target = next((n for n in stored["nodes"] if n.get("id") == nid), None)
        if not target:
            return False
        attempt = {"id": uuid.uuid4().hex, "dependencies": fingerprint(stored, nid)}
        target.setdefault("config", {})["selected_media_attempt"] = attempt
        cfg["selected_media_attempt"] = attempt
        return True

    DesignerGraphStore.update_existing(graph_id, select)


def current_attempt(stored, node_id, attempt):
    node = next((n for n in stored.get("nodes") or [] if n.get("id") == node_id), {})
    selected = (node.get("config") or {}).get("selected_media_attempt")
    return selected == attempt and fingerprint(stored, node_id) == attempt["dependencies"]


def finish_attempt(graph, node, cfg, output):
    from ..graph_store import DesignerGraphStore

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
                          "last_wan_prompt", "last_approved_prompt", "clip_prompt_preview", "regenerate_packet"):
                if field in cfg:
                    target_cfg[field] = cfg[field]
        else:
            history = target_cfg.setdefault("superseded_media", {})
            history[attempt["id"]] = {"output_ref": output, "request": cfg.get("submitted_request")}
        return True

    DesignerGraphStore.update_existing(graph["graph_id"], publish)
    if not accepted:
        raise ValueError("Shot inputs or the selected generation changed while rendering; result saved in history.")
