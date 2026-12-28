# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Register user-attached image / video / audio as Designer bootstrap sources.

Original files stay the visual/audio authority. Analysis and prompts only
assign ordered slots (image 1 / video 1 / audio 1); they do not replace the
media with a text summary.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from jiuwenswarm.common.schema.designer_graph import (
    NODE_ROLE_BRIEF,
    NODE_ROLE_CHARACTER,
    NODE_ROLE_CLIP,
    NODE_ROLE_SCENE,
    NODE_TYPE_AUDIO,
    NODE_TYPE_IMAGE,
    NODE_TYPE_VIDEO,
    DesignerGraphValidationError,
    apply_graph_patch,
    node_pipeline,
)
from jiuwenswarm.server.runtime.attachments.upload_storage import (
    safe_upload_filename,
    unique_upload_path,
)

logger = logging.getLogger(__name__)

DEFAULT_ROLE = "reference"
REFERENCE_NODE_PREFIX = "n_ref_"
# Roles that describe look-and-feel only. Everything else may carry a subject
# whose identity the cast cards must preserve instead of redesigning.
STYLE_ONLY_ROLES = frozenset(
    {"style", "composition", "mood", "palette", "background", "environment", "scene"}
)
KIND_IMAGE = "image"
KIND_VIDEO = "video"
KIND_AUDIO = "audio"
SUPPORTED_KINDS = frozenset({KIND_IMAGE, KIND_VIDEO, KIND_AUDIO})
MAX_REFS_BY_KIND = {KIND_IMAGE: 5, KIND_VIDEO: 1, KIND_AUDIO: 1}
MAX_INLINE_BYTES = 6 * 1024 * 1024

_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".jfif"}
_VIDEO_SUFFIXES = {".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v"}
_AUDIO_SUFFIXES = {".mp3", ".wav", ".aac", ".flac", ".ogg", ".m4a"}
_MIME_SUFFIX = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/bmp": ".bmp",
    "video/mp4": ".mp4",
    "video/quicktime": ".mov",
    "video/webm": ".webm",
    "video/x-matroska": ".mkv",
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/aac": ".aac",
    "audio/flac": ".flac",
    "audio/ogg": ".ogg",
    "audio/mp4": ".m4a",
}



class UserReferenceError(ValueError):
    """Raised when bootstrap references cannot be materialized."""

    def __init__(self, message: str, *, code: str = "BAD_REQUEST") -> None:
        super().__init__(message)
        self.code = code


def graph_user_references(graph: dict[str, Any] | None) -> list[dict[str, Any]]:
    meta = (graph or {}).get("metadata") if isinstance(graph, dict) else None
    raw = (meta or {}).get("user_references") if isinstance(meta, dict) else None
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict)]


def prompt_slot_roster(
    refs: list[dict[str, Any]] | None,
    *,
    character_node: dict[str, Any] | None = None,
) -> str:
    """Ordered slot labels for prompts; never include paths or internal ids."""
    counts = {KIND_IMAGE: 0, KIND_VIDEO: 0, KIND_AUDIO: 0}
    lines: list[str] = []
    cast_ids = _config_ids(character_node or {}, "character_id", "character_ids")
    for item in refs or []:
        kind = str(item.get("kind") or "").strip().lower()
        if kind not in SUPPORTED_KINDS:
            continue
        slot = counts.get(kind, 0) + 1
        counts[kind] = slot
        filename = str(item.get("filename") or f"{kind}-{slot}").strip()
        matches = item.get("character_matches")
        if cast_ids and isinstance(matches, dict):
            cues = [
                cue for cid, cue in matches.items()
                if cid in cast_ids and isinstance(cue, str) and cue
            ]
            if cues:
                lines.append(f"{kind} {slot} = {filename}. Use only this subject: {', '.join(cues)}.")
                continue
        lines.append(
            f"{kind} {slot} = {filename}, generic reference "
            "(visual/audio authority; take compatible visible traits)"
        )
    return "\n".join(lines)


def analysis_prompt_with_references(prompt: str, refs: list[dict[str, Any]] | None) -> str:
    text = (prompt or "").strip()
    roster = prompt_slot_roster(refs)
    if not roster:
        return text
    prefix = text or "根据参考素材创作"
    return (
        f"{prefix}\n\n"
        "REFERENCE_MEDIA (not a story event; do not turn into a shot):\n"
        "Use each file in its requested role. For a supplied soundtrack set audio.include_music=true. "
        "Slots in attachment order:\n"
        f"{roster}"
    )


def user_reference_paths(graph: dict[str, Any] | None, *, kind: str) -> list[Path]:
    wanted = str(kind or "").strip().lower()
    suffixes = {
        KIND_IMAGE: _IMAGE_SUFFIXES,
        KIND_VIDEO: _VIDEO_SUFFIXES,
        KIND_AUDIO: _AUDIO_SUFFIXES,
    }.get(wanted, set())
    paths: list[Path] = []
    seen: set[str] = set()
    for item in graph_user_references(graph):
        if str(item.get("kind") or "").strip().lower() != wanted:
            continue
        path = _existing_file(str(item.get("path") or item.get("uri") or ""))
        if path is None or path.suffix.lower() not in suffixes:
            continue
        key = str(path.resolve())
        if key in seen:
            continue
        seen.add(key)
        paths.append(path.resolve())
    return paths


def user_reference_image_paths(graph: dict[str, Any] | None) -> list[Path]:
    return user_reference_paths(graph, kind=KIND_IMAGE)


def wired_user_reference_images(ctx: Any, node: dict[str, Any] | None) -> list[Path]:
    """Upload images that actually arrive on this node's incoming edges."""
    from jiuwenswarm.server.runtime.designer.handlers.clip import edge_image_flow

    flow = edge_image_flow(ctx, node if isinstance(node, dict) else None)
    if not flow:
        return []
    graph = ctx.graph if isinstance(getattr(ctx, "graph", None), dict) else None
    wanted = {str(path.resolve()) for path in user_reference_image_paths(graph)}
    found: list[Path] = []
    seen: set[str] = set()
    for _role, _label, path in flow:
        try:
            key = str(path.resolve())
        except OSError:
            continue
        if key not in wanted or key in seen:
            continue
        seen.add(key)
        found.append(path.resolve())
    return found


def identity_reference_image_paths(
    graph: dict[str, Any] | None, *, visible_cast: set[str] | None = None,
) -> list[Path]:
    """Uploads that may depict a subject, so cast cards must not redesign them."""
    excluded: set[str] = set()
    for item in graph_user_references(graph):
        if str(item.get("kind") or "").strip().lower() != KIND_IMAGE:
            continue
        style_only = str(item.get("role") or DEFAULT_ROLE).strip().lower() in STYLE_ONLY_ROLES
        matches = item.get("character_matches")
        cast_ids = set(matches) if isinstance(matches, dict) else set()
        if not cast_ids and item.get("character_id"):
            cast_ids.add(str(item["character_id"]))
        subject = str(item.get("subject") or "").strip().lower()
        character_ref = subject == "character" or (
            not subject and bool(cast_ids)
        )
        # Visible-cast scoping only applies to people. Product, scene, and
        # motion uploads remain available to every clip that needs them.
        unscoped = (
            visible_cast is None
            or not character_ref
            or not cast_ids
            or visible_cast.intersection(cast_ids)
        )
        if not style_only and unscoped:
            continue
        candidate = _existing_file(str(item.get("path") or item.get("uri") or ""))
        if candidate is not None:
            excluded.add(str(candidate.resolve()))
    return [p for p in user_reference_image_paths(graph) if str(p) not in excluded]


def _reference_records_by_path(graph: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Upload record behind each existing file, keyed by resolved path."""
    records: dict[str, dict[str, Any]] = {}
    for item in graph_user_references(graph):
        candidate = _existing_file(str(item.get("path") or item.get("uri") or ""))
        if candidate is None:
            continue
        records[str(candidate.resolve())] = item
    return records


def _still_nodes(graph: dict[str, Any] | None, role: str) -> list[dict[str, Any]]:
    return [
        node
        for node in (graph or {}).get("nodes") or []
        if isinstance(node, dict) and node_pipeline(node) == role and str(node.get("id") or "")
    ]


def _unlabelled_reference_owner(graph: dict[str, Any] | None) -> str:
    """Role that owns an upload nothing has classified, when that is unambiguous.

    A cast card is the first consumer of a user photo — the reported failure is a
    face that does not match. An unlabelled upload only reaches a scene card when
    the graph has no cast card at all.
    """
    characters = _still_nodes(graph, NODE_ROLE_CHARACTER)
    if len(characters) == 1:
        return NODE_ROLE_CHARACTER
    if characters:
        return ""
    if len(_still_nodes(graph, NODE_ROLE_SCENE)) == 1:
        return NODE_ROLE_SCENE
    return ""


def identity_reference_images_for_node(ctx: Any, node: dict[str, Any] | None) -> list[Path]:
    """Identity uploads that belong to this still when no edge ever delivered one.

    ``attach_user_reference_nodes`` draws an upload → still edge only after the
    supervisor has classified the image. When that judgment is missing (model
    unavailable, older graph, upload added to the canvas afterwards) the still
    used to fall back to pure text-to-image and silently invented the face or
    the place. Prefer the ids the node already declares, then the single still
    of this role, so the user's own subject is never dropped without a trace.
    """
    if not isinstance(node, dict) or not isinstance(getattr(ctx, "graph", None), dict):
        return []
    graph = ctx.graph
    role = node_pipeline(node)
    if role not in {NODE_ROLE_CHARACTER, NODE_ROLE_SCENE}:
        return []
    identity = identity_reference_image_paths(graph)
    if not identity:
        return []
    records = _reference_records_by_path(graph)
    if role == NODE_ROLE_CHARACTER:
        declared = _config_ids(node, "character_id", "character_ids")
        pinned_key = "character_id"
        foreign_subjects = {"scene", "object"}
    else:
        declared = _config_ids(node, "setting_id", "setting_ids")
        pinned_key = "setting_id"
        foreign_subjects = {"character", "object"}
    single_still = len(_still_nodes(graph, role)) == 1
    owner = _unlabelled_reference_owner(graph)
    matched: list[Path] = []
    by_role: list[Path] = []
    for path in identity:
        record = records.get(str(path)) or {}
        subject = str(record.get("subject") or "").strip().lower()
        if subject in foreign_subjects:
            continue
        pinned = str(record.get(pinned_key) or "").strip()
        matches = record.get("character_matches")
        if role == NODE_ROLE_CHARACTER and isinstance(matches, dict) and matches:
            if declared.intersection(matches):
                matched.append(path)
            continue
        if declared and pinned:
            if pinned in declared:
                matched.append(path)
            continue  # the upload names a different person / place
        if not single_still:
            continue  # several stills of this role: never guess which one owns it
        if subject or owner == role:
            by_role.append(path)
    return matched or by_role


def user_reference_video_path(graph: dict[str, Any] | None) -> Path | None:
    paths = user_reference_paths(graph, kind=KIND_VIDEO)
    if len(paths) > 1:
        from jiuwenswarm.server.runtime.designer.pipeline.reference_binding import ClipReferenceError

        raise ClipReferenceError(f"This clip has {len(paths)} uploaded reference videos. Select one for the clip.")
    return paths[0] if paths else None


def user_reference_audio_path(graph: dict[str, Any] | None) -> Path | None:
    paths = user_reference_paths(graph, kind=KIND_AUDIO)
    return paths[0] if paths else None


async def classify_reference_images(
    prompt: str,
    refs: list[dict[str, Any]] | None,
    analysis: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Ask the model what each uploaded image is, before any edge is chosen.

    A person, a place, a product, and a motion frame are different destinations.
    Default binding is use-as-is (verbatim); this call only returns that judgment.
    """
    slots: list[dict[str, Any]] = []
    images: list[str] = []
    for item in refs or []:
        if str(item.get("kind") or "").strip().lower() != KIND_IMAGE:
            continue
        path = str(item.get("path") or item.get("uri") or "").strip()
        if not path:
            continue
        slots.append(item)
        images.append(path)
    if not images:
        return []
    roster = [
        f"image {index} = {str(item.get('filename') or f'image-{index}')}"
        for index, item in enumerate(slots, start=1)
    ]
    cast_roster: list[dict[str, Any]] = []
    set_roster: list[dict[str, Any]] = []
    if isinstance(analysis, dict):
        for item in analysis.get("characters") or []:
            if not isinstance(item, dict):
                continue
            cast_roster.append(
                {
                    "id": str(item.get("id") or "").strip(),
                    "name": str(item.get("name") or "").strip(),
                    "match_terms": [
                        str(t).strip()
                        for t in (item.get("match_terms") or [])
                        if str(t).strip()
                    ],
                }
            )
        for item in analysis.get("scenes") or []:
            if not isinstance(item, dict):
                continue
            set_roster.append(
                {
                    "id": str(item.get("id") or "").strip(),
                    "name": str(item.get("name") or "").strip(),
                }
            )
    system = (
        "You inspect each attached reference image together with the user's full "
        "request, and judge what the user wants done with that exact image. "
        "DEFAULT for every role is use-as-is: binding='verbatim'. Only choose "
        "binding='condition' when the user clearly asks to restyle, redraw, "
        "decompose, or generate new character specs / set plate from the image. "
        "Output ONLY one JSON object: "
        '{"reference_reads":[{"slot":1,"subject":"object","roles":["product_hero"],'
        '"binding":"verbatim","video_binding":"multi_ref_story",'
        '"style_authority":false,"set_lock":false,'
        '"motion_source":false,"medium":"","look":"","palette":"",'
        '"character_matches":{},"setting_id":"","rationale":""}]}. '
        "One read per image; slot numbers follow the roster order. "
        "roles is a list. Use character_identity for a person who will perform, "
        "scene_source for a place, product_hero for an item that must stay as itself, "
        "motion_source only when this image is the opening image for a "
        "true animate-this-frame job, style_source when only the medium and palette "
        "should be copied. subject remains character, scene, or object for compatibility.\n"
        "Decide these fields from the user's intent and wording in ANY language — "
        "reason about meaning, never match fixed phrases or slogan banks:\n"
        "- video_binding (required, job-level intent; put the same value on each read): "
        "'multi_ref_story' (DEFAULT) for advertise / act / film / dinner / celebrate / "
        "product shot / story with identity or set references — clips use R2V and keep "
        "references relevant to the shot and its visible cast. "
        "'animate_image' ONLY when the user wants that image itself animated as the "
        "video's opening frame (e.g. animate this picture / painting / photo as the clip). "
        "Story verbs alone must NOT select animate_image (use multi_ref_story instead).\n"
        "- binding: prefer 'verbatim' (file itself is the reference card; no "
        "image-gen pass). Use 'condition' ONLY for an explicit restyle / redraw / "
        "new sheet / new plate request. Advertise / act / dinner / product shot while "
        "keeping the look = character_identity|scene_source|product_hero + verbatim + "
        "video_binding=multi_ref_story. Add motion_source only together with "
        "video_binding=animate_image when the image IS the one to animate.\n"
        "- set_lock: true when this image must stay the exact environment geometry of "
        "the film (the user is staging the story or ad inside this place). For a "
        "scene used as-is this is usually true.\n"
        "- style_authority: true when the film's medium/look should follow this "
        "image's rendering (typical for as-is character/scene/product). "
        "Leave it false only when the user named a competing medium in text "
        "(e.g. a photoreal live-action ad over a cartoon image) so their words win.\n"
        "- character_matches: for each person depicted and identified, map the exact cast roster id "
        "to a short cue locating that person in this image (position or distinguishing feature). "
        "One group photo can match several ids. Include only matched people; never guess who is who. "
        "Use an empty cue when the user identifies the person but no visual cue is available. "
        "For a place copy its roster id to setting_id.\n"
        "- medium/look/palette: if you can see the picture, name its medium (e.g. "
        "anime, cartoon, photoreal, oil painting), its look, and palette. Leave them "
        "empty if you cannot see pixels — do NOT guess a medium from topic words.\n"
        "- rationale: one short clause explaining the binding and video_binding."
    )
    payload = {
        "user_prompt": (prompt or "")[:2000],
        "images": roster,
        "analysis_characters": cast_roster,
        "analysis_scenes": set_roster,
    }
    try:
        from jiuwenswarm.server.runtime.designer.model_tools import (
            call_model_tool,
            model_text_or_raise,
        )
        from jiuwenswarm.server.runtime.designer.script_analysis import (
            _extract_json_object,
            _reference_reads,
        )

        body = json.dumps(payload, ensure_ascii=False)

        async def _ask(*, with_images: bool) -> list[dict[str, Any]]:
            result = await call_model_tool(
                prompt=body,
                system=system if with_images else (
                    system + " No image pixels are attached to this call. Match only people "
                    "the user explicitly identifies in the upload. Use only cues supplied by the user."
                ),
                max_tokens=1024,
                images=images if with_images else None,
            )
            if result.get("unavailable") or result.get("ok") is False or result.get("fallback"):
                logger.info("reference image classification failed: %s", result.get("error"))
                return []
            parsed = _extract_json_object(model_text_or_raise(result)) or {}
            return _reference_reads(parsed if isinstance(parsed, dict) else {})

        reads = await _ask(with_images=True)
        if reads:
            return reads
        reads = await _ask(with_images=False)
        if not reads:
            logger.info("reference image classification returned no route for %s", roster)
        return reads
    except Exception as exc:  # noqa: BLE001
        logger.info("reference image classification failed: %s", exc)
        return []


def attach_user_references_to_graph(
    graph: dict[str, Any],
    refs: list[dict[str, Any]],
) -> dict[str, Any]:
    stored = [_public_record(item, index) for index, item in enumerate(refs, start=1)]
    meta = dict(graph.get("metadata") or {})
    meta["user_references"] = stored
    graph["metadata"] = meta
    _refresh_brief_reference_roster(graph, stored)
    attach_user_reference_nodes(graph)
    return graph


def carry_user_references(
    source_meta: dict[str, Any] | None,
    rebuilt: dict[str, Any] | None,
) -> list[str]:
    """Re-seed uploads onto a rebuilt graph.

    ``build_smart_video_graph`` starts from a fresh metadata dict, so a
    Director redesign or shot re-expansion would otherwise drop the user's
    attachments and their canvas nodes.
    """
    if not isinstance(rebuilt, dict):
        return []
    if isinstance(source_meta, dict) and "user_reference_revision" in source_meta:
        rebuilt.setdefault("metadata", {})["user_reference_revision"] = source_meta["user_reference_revision"]
    refs = (source_meta or {}).get("user_references") if isinstance(source_meta, dict) else None
    refs = [item for item in refs if isinstance(item, dict)] if isinstance(refs, list) else []
    if not refs:
        return []
    attach_user_references_to_graph(rebuilt, refs)
    return user_reference_node_ids(rebuilt)


def user_reference_node_ids(graph: dict[str, Any] | None) -> list[str]:
    """Canvas nodes that stand for a user upload (never regenerated)."""
    out: list[str] = []
    for node in (graph or {}).get("nodes") or []:
        if not isinstance(node, dict):
            continue
        cfg = node.get("config") if isinstance(node.get("config"), dict) else {}
        if str(cfg.get("user_reference_id") or "").strip():
            out.append(str(node.get("id") or ""))
    return [nid for nid in out if nid]


def is_user_reference_node(node: dict[str, Any] | None) -> bool:
    """True for immutable canvas nodes backed by a user upload."""
    if not isinstance(node, dict):
        return False
    cfg = node.get("config") if isinstance(node.get("config"), dict) else {}
    return bool(str(cfg.get("user_reference_id") or "").strip())


def is_uploaded_media_node(node: dict[str, Any] | None) -> bool:
    """Identify upload-mode media, including inputs awaiting their first file."""
    if not isinstance(node, dict):
        return False
    cfg = node.get("config") if isinstance(node.get("config"), dict) else {}
    if is_user_reference_node(node):
        return True
    return str(cfg.get("interaction_mode") or "").strip() == "upload" and node.get("type") in (
        NODE_TYPE_IMAGE,
        NODE_TYPE_VIDEO,
        NODE_TYPE_AUDIO,
    )


def user_reference_node_file(node: dict[str, Any] | None) -> Path | None:
    """Resolve the uploaded file behind a reference node."""
    cfg = (node or {}).get("config") if isinstance(node, dict) else None
    cfg = cfg if isinstance(cfg, dict) else {}
    candidate = _existing_file(str(cfg.get("user_reference_path") or ""))
    if candidate is not None:
        return candidate.resolve()
    upload = cfg.get("upload") if isinstance(cfg.get("upload"), dict) else {}
    candidate = _existing_file(str(upload.get("uri") or ""))
    if candidate is not None:
        return candidate.resolve()
    ref_uri = ""
    output_ref = (node or {}).get("output_ref") if isinstance(node, dict) else None
    if isinstance(output_ref, dict):
        ref_uri = str(output_ref.get("uri") or "")
    candidate = _existing_file(ref_uri)
    return candidate.resolve() if candidate is not None else None


def _config_ids(node: dict[str, Any], *keys: str) -> set[str]:
    cfg = node.get("config") if isinstance(node.get("config"), dict) else {}
    found: set[str] = set()
    for key in keys:
        raw = cfg.get(key)
        if isinstance(raw, list):
            found.update(str(item).strip() for item in raw if str(item).strip())
        elif str(raw or "").strip():
            found.add(str(raw).strip())
    return found


def _reference_route(graph: dict[str, Any], item: dict[str, Any], image_slot: int) -> dict[str, Any]:
    """Route one image from the supervisor's look at that file, not from its kind."""
    analysis = (graph.get("metadata") or {}).get("script_analysis")
    reads = analysis.get("reference_reads") if isinstance(analysis, dict) else None
    if isinstance(reads, list):
        for read in reads:
            if not isinstance(read, dict):
                continue
            try:
                slot = int(read.get("slot") or 0)
            except (TypeError, ValueError):
                continue
            if slot == image_slot:
                return read
    subject = str(item.get("subject") or "").strip().lower()
    if subject in {"character", "scene", "object"}:
        return {
            "slot": image_slot,
            "subject": subject,
            "character_matches": item.get("character_matches") or {},
            "character_id": str(item.get("character_id") or "").strip(),
            "setting_id": str(item.get("setting_id") or "").strip(),
        }
    return {}


def _image_destinations(
    route: dict[str, Any],
    *,
    cast_nodes: list[dict[str, Any]],
    scene_nodes: list[dict[str, Any]],
    clips: list[dict[str, Any]],
) -> list[str]:
    """Person → character sheet, place → scene card, prop → clip generation."""
    subject = str(route.get("subject") or "").strip().lower()
    if subject == "character":
        matches = route.get("character_matches")
        if isinstance(matches, dict) and matches:
            return [
                str(node["id"]) for node in cast_nodes
                if _config_ids(node, "character_id", "character_ids").intersection(matches)
            ]
        wanted = str(route.get("character_id") or "").strip()
        matched = [
            str(node.get("id"))
            for node in cast_nodes
            if wanted and wanted in _config_ids(node, "character_id", "character_ids")
        ]
        if matched:
            return matched
        if not wanted and len(cast_nodes) == 1 and str(cast_nodes[0].get("id") or ""):
            return [str(cast_nodes[0].get("id"))]
        return []
    if subject == "scene":
        wanted = str(route.get("setting_id") or "").strip()
        matched = [
            str(node.get("id"))
            for node in scene_nodes
            if wanted and wanted in _config_ids(node, "setting_id")
        ]
        if matched:
            return matched
        if not wanted and len(scene_nodes) == 1 and str(scene_nodes[0].get("id") or ""):
            return [str(scene_nodes[0].get("id"))]
        if wanted:
            return [n["id"] for n in clips if (n.get("config") or {}).get("setting_id") == wanted]
        return [] if scene_nodes else [n["id"] for n in clips]
    if subject == "object":
        return [n["id"] for n in clips]
    return []


def _reference_node_ids(graph: dict[str, Any]) -> dict[str, str]:
    return {
        node["config"]["user_reference_id"]: node["id"]
        for node in graph.get("nodes") or [] if is_user_reference_node(node)
    }


def _reference_node_id(item: dict[str, Any], order: int) -> str:
    node_id = str(item.get("node_id") or "")
    if node_id.startswith("n_ref_") and node_id[6:].isascii() and node_id[6:].isdecimal():
        return node_id
    ref_id = str(item.get("id") or "")
    return f"n_{ref_id}" if ref_id.startswith("ref_") and ref_id[4:].isascii() and ref_id[4:].isdecimal() else f"{REFERENCE_NODE_PREFIX}{order:02d}"


def _use_originals(graph: dict, replacements: dict[str, str]) -> None:
    """Replace generated cards with their uploaded sources before execution."""
    nodes = [node for node in graph["nodes"] if node["id"] not in replacements]
    graph["nodes"] = nodes
    uploads = {n["id"] for n in nodes if is_user_reference_node(n)}
    masters = graph.get("metadata", {}).get("scene_masters") or {}
    for sid, nid in masters.items():
        masters[sid] = replacements.get(nid, nid)
    for node in nodes:
        cfg = node.get("config") or {}
        for packet in (cfg, cfg.get("identity_refs") or {}):
            for field in ("inputs", "character_node_ids", "attachment_node_order"):
                ids = packet.get(field)
                if isinstance(ids, list) and all(isinstance(n, str) for n in ids):
                    packet[field] = list(dict.fromkeys(replacements.get(n, n) for n in ids))
            for field in ("scene_node_id", "master_scene_node_id"):
                if packet.get(field) in replacements:
                    packet[field] = replacements[packet[field]]
    # Automatic and manually connected copies are one input.
    kept = []
    seen = set()
    for edge in graph["edges"]:
        if edge["target"] in replacements:
            continue
        source = replacements.get(edge["source"], edge["source"])
        key = source, edge["target"], edge.get("kind", "data")
        if key in seen and source in uploads:
            continue
        seen.add(key)
        kept.append({**edge, "source": source})
    graph["edges"] = kept


def attach_user_reference_nodes(graph: dict[str, Any]) -> list[str]:
    """Bind uploads by their classified purpose, preserving unclassified canvas edits."""
    from jiuwenswarm.server.runtime.designer.pipeline.reference_led import (
        BINDING_VERBATIM, ROLE_CHARACTER, ROLE_SCENE, ROLE_STYLE, classified_image_slots,
    )

    refs = graph_user_references(graph)
    if not refs:
        return []
    nodes = [n for n in (graph.get("nodes") or []) if isinstance(n, dict)]
    edges = [e for e in (graph.get("edges") or []) if isinstance(e, dict)]
    node_ids = _reference_node_ids(graph)
    pairs = {(e["source"], e["target"]) for e in edges if e.get("kind", "data") == "data"}
    meta = graph.get("metadata") or {}
    analysis = meta.get("script_analysis") or {}
    slots = {s["slot"]: s for s in classified_image_slots(analysis) if s.get("slot")}
    replacements: dict[str, str] = {}
    by_id = {n["id"]: n for n in nodes}
    audio = analysis.get("audio") or meta.get("audio_intent") or {}
    brief_ids = [n["id"] for n in nodes if node_pipeline(n) == NODE_ROLE_BRIEF]
    clips = [n for n in nodes if node_pipeline(n) == NODE_ROLE_CLIP]
    generated = [n for n in nodes if not is_uploaded_media_node(n) and not n.get("config", {}).get("user_added")]
    cast_nodes = [n for n in generated if node_pipeline(n) == NODE_ROLE_CHARACTER]
    scene_nodes = [n for n in generated if node_pipeline(n) == NODE_ROLE_SCENE]
    cast_ids = {n["id"] for n in cast_nodes}
    scene_ids = {n["id"] for n in scene_nodes}
    audio_files = [r for r in refs if r.get("kind") == KIND_AUDIO]
    node_type_by_kind = {
        KIND_IMAGE: NODE_TYPE_IMAGE,
        KIND_VIDEO: NODE_TYPE_VIDEO,
        KIND_AUDIO: NODE_TYPE_AUDIO,
    }
    added: list[str] = []
    image_slot = 0
    for order, item in enumerate(refs, start=1):
        kind = str(item.get("kind") or KIND_IMAGE).strip().lower()
        node_type = node_type_by_kind.get(kind)
        path = _existing_file(str(item.get("path") or item.get("uri") or ""))
        if node_type is None or path is None:
            continue
        ref_id = str(item.get("id") or f"ref_{order:02d}")
        # Display slots can move. Patches and saved runs address the original node.
        node_id = node_ids.get(ref_id) or _reference_node_id(item, order)
        subject = ""
        route: dict[str, Any] = {}
        if kind == KIND_IMAGE:
            image_slot += 1
            route = _reference_route(graph, item, image_slot)
            if image_slot in slots:
                slots[image_slot].update(node_id=node_id, path=str(path.resolve()))
        subject = str(route.get("subject") or "").strip().lower()
        if subject:
            item["subject"] = subject
            if route.get("character_matches"):
                item["character_matches"] = route["character_matches"]
            if str(route.get("character_id") or "").strip():
                item["character_id"] = str(route.get("character_id")).strip()
            if str(route.get("setting_id") or "").strip():
                item["setting_id"] = str(route.get("setting_id")).strip()
        resolved = path.resolve()
        filename = str(item.get("filename") or resolved.name)
        mime = str(item.get("mime_type") or _guess_mime(kind, resolved.suffix))
        if node_id not in by_id:
            by_id[node_id] = {
                "id": node_id, "type": node_type, "label": f"Reference {order}: {filename}",
                "layout": {"x": -300.0, "y": float(120 + (order - 1) * 180), "width": 220, "height": 140},
                "config": {"role": node_type, "inputs": [], "director_task": "Use this original uploaded file."},
            }
            nodes.append(by_id[node_id])
            added.append(node_id)
        upload = by_id[node_id]
        cfg = upload.setdefault("config", {})
        cfg.pop("user_added", None)
        cfg.pop("kind", None)
        cfg.update(
            delegate="handler", force_handler=True, skip_llm=True, read_only=True, immutable_source=True,
            user_reference_id=ref_id, user_reference_kind=kind, user_reference_path=str(resolved),
            interaction_mode="upload",
            upload={**(cfg.get("upload") or {}), "filename": filename, "asset_id": ref_id, "mime_type": mime},
            materials=[{"id": ref_id, "filename": filename, "mime_type": mime, "uri": resolved.as_uri()}],
        )
        if subject:
            cfg["user_reference_subject"] = subject
        upload["output_ref"] = {"kind": node_type, "uri": resolved.as_uri(), "mime_type": mime, "label": filename}
        targets = list(brief_ids)
        if kind == KIND_AUDIO and (
            item.get("role") in {"music", "soundtrack"} or
            (audio.get("include_music") and len(audio_files) == 1 and item.get("role", DEFAULT_ROLE) == DEFAULT_ROLE)
        ):
            plan = meta.get("audio_plan") or {}
            music = plan.get("music") or {}
            score = by_id.get(music.get("node"))
            if score and node_pipeline(score) == "music":
                replacements[score["id"]] = node_id
            targets.extend(n["id"] for n in nodes if node_pipeline(n) == "compose")
            if music:
                music.update(requested=True, supported=True, rendered=True, node=node_id, notes="")
                plan["note"] = meta["audio_support_note"] = ""
                meta.setdefault("audio_routing", {}).update(music_nodes=False, music_supported=True)
        if kind == KIND_IMAGE and route and not (cfg.get("character_ids") or cfg.get("setting_id")):
            slot = slots.get(image_slot, {})
            bindings = slot.get("bindings") or {}
            matched = _image_destinations(route, cast_nodes=cast_nodes, scene_nodes=scene_nodes, clips=clips)
            if slot.get("roles") == [ROLE_STYLE]:
                item["role"] = "style"
            elif bindings.get(ROLE_CHARACTER) == BINDING_VERBATIM and subject == "character" and matched:
                cards = [by_id[n]["config"] for n in matched]
                cfg["character_ids"] = [cid for card in cards for cid in card.get("character_ids") or []]
                cfg["character_matches"] = slot.get("character_matches") or {}
                replacements.update(dict.fromkeys(matched, node_id))
            elif bindings.get(ROLE_SCENE) == BINDING_VERBATIM and subject == "scene" and scene_ids.intersection(matched):
                plate = by_id[matched[0]]["config"]
                cfg.update(setting_id=plate.get("setting_id"), scene_specs=plate.get("scene_specs"))
                replacements[matched[0]] = node_id
            else:
                targets.extend(matched)
        for target in targets:
            edge_id = f"e_{node_id}_{target}"
            if (node_id, target) in pairs:
                continue
            edges.append(
                {"id": edge_id, "source": node_id, "target": target, "kind": "data"}
            )
            pairs.add((node_id, target))
            target_cfg = by_id[target].setdefault("config", {})
            inputs = target_cfg.setdefault("inputs", [])
            if node_id not in inputs:
                inputs.append(node_id)
            if target in cast_ids:
                target_cfg["character_source_reference"] = ref_id
    graph["nodes"] = nodes
    graph["edges"] = edges
    _use_originals(graph, replacements)
    meta = dict(graph.get("metadata") or {})
    meta["user_reference_nodes"] = user_reference_node_ids(graph)
    graph["metadata"] = meta
    return added


_REFERENCE_ROSTER_MARKER = (
    "User attached reference media; original files are visual/audio authority. Slots:"
)


def _refresh_brief_reference_roster(graph: dict[str, Any], refs: list[dict[str, Any]]) -> None:
    """Keep Brief's reference ids and injected slot roster aligned with metadata."""
    ids = [str(item.get("id") or "").strip() for item in refs if str(item.get("id") or "").strip()]
    roster = prompt_slot_roster(refs)
    for node in graph.get("nodes") or []:
        if not isinstance(node, dict) or node_pipeline(node) != NODE_ROLE_BRIEF:
            continue
        cfg = dict(node.get("config") or {})
        if ids:
            cfg["user_reference_ids"] = ids
        else:
            cfg.pop("user_reference_ids", None)
        task = str(cfg.get("director_task") or "")
        marker_at = task.find(_REFERENCE_ROSTER_MARKER)
        if marker_at >= 0:
            task = task[:marker_at].rstrip()
        if roster:
            cfg["director_task"] = f"{task} {_REFERENCE_ROSTER_MARKER}\n{roster}".strip()
        elif marker_at >= 0:
            if task:
                cfg["director_task"] = task
            else:
                cfg.pop("director_task", None)
        node["config"] = cfg
        break


def _remap_image_slots(
    meta: dict[str, Any], before: list[dict[str, Any]], kept: list[dict[str, Any]],
) -> None:
    """Classifier slots count images only, independently of canvas node IDs."""
    old = [ref for ref in before if ref.get("kind") == KIND_IMAGE]
    images = [ref for ref in kept if ref.get("kind") == KIND_IMAGE]
    if [r.get("id") for r in old] == [r.get("id") for r in images]:
        return
    if not isinstance(meta.get("script_analysis"), dict):
        return
    analysis = dict(meta["script_analysis"])
    positions = {item.get("id"): i for i, item in enumerate(images, 1)}

    def remap(rows: list, *, intent: bool = False) -> list[dict]:
        result = []
        for row in rows:
            try:
                slot = int(row.get("slot") or 0) if isinstance(row, dict) else 0
            except (TypeError, ValueError, OverflowError):
                slot = 0
            if not 1 <= slot <= len(old):
                logger.debug("Discarding malformed reference classification (source images: %d)", len(old))
                continue
            new_slot = positions.get(old[slot - 1].get("id"))
            if new_slot is None:
                logger.debug("Dropping classification for deleted image slot %d", slot)
                continue
            updated = {**row, "slot": new_slot}
            if intent:
                updated["node_id"] = images[new_slot - 1]["node_id"]
            result.append(updated)
        return result

    reads = remap(analysis.get("reference_reads") or [])
    analysis["reference_reads"] = reads
    intent = analysis.get("creative_intent")
    if isinstance(intent, dict) and isinstance(intent.get("slots"), list):
        slots = remap(intent["slots"], intent=True)
        if slots:
            from jiuwenswarm.server.runtime.designer.pipeline.reference_led import (
                video_binding_from_reads,
            )

            analysis["creative_intent"] = {
                **intent, "slots": slots, "video_binding": video_binding_from_reads(reads),
            }
        else:
            analysis.pop("creative_intent", None)
    meta["script_analysis"] = analysis


def _prune_clip_sources(
    nodes: list[dict[str, Any]], dropped: set[str], before: list[dict[str, Any]], kept: list[dict[str, Any]],
) -> None:
    """Older clip plans cache absolute paths, which take precedence over node IDs."""
    from jiuwenswarm.server.runtime.designer.pipeline.reference_binding import reference_path_key

    def image_keys(refs: list[dict[str, Any]]) -> set[str]:
        keys: set[str] = set()
        for ref in refs:
            if ref.get("kind") != KIND_IMAGE:
                continue
            for field in ("path", "uri"):
                if ref.get(field):
                    keys.add(reference_path_key(str(ref[field])))
        return keys

    # An upload can still be referenced under a second ID.
    removed = image_keys(before) - image_keys(kept)

    def deleted(node_id: Any, path: Any) -> bool:
        return str(node_id or "") in dropped or bool(
            removed and path and reference_path_key(str(path)) in removed
        )

    for node in nodes:
        cfg = node.get("config") or {}
        plan = cfg.get("reference_image_plan")
        if isinstance(plan, list):
            cfg["reference_image_plan"] = [
                row for row in plan
                if not isinstance(row, dict) or not deleted(row.get("node_id"), row.get("path"))
            ]
        if deleted(cfg.get("reference_first_frame_node"), cfg.get("reference_first_frame")):
            cfg.pop("reference_first_frame", None)
            cfg.pop("reference_first_frame_node", None)
            if cfg.get("reference_call_mode") == "i2v":
                cfg.pop("reference_call_mode")


def remove_user_references(
    graph: dict[str, Any] | None, *, ref_ids: set[str], previous: dict[str, Any] | None = None,
) -> list[str]:
    """Remove only the requested uploads. Never recycle a surviving node's ID."""
    if not graph or not ref_ids:
        return []
    source = previous or graph
    refs = graph_user_references(source)
    removed = [r["id"] for r in refs if r.get("id") in ref_ids]
    if not removed:
        return []
    # Canvas edits may already have pruned the deleted nodes and metadata.
    # Read their identities and the old image ordering from the stored graph.
    ids = _reference_node_ids(source)
    dropped = {
        ids.get(item["id"]) or _reference_node_id(item, index)
        for index, item in enumerate(refs, 1) if item.get("id") in ref_ids
    }
    kept = []
    for item in graph_user_references(graph):
        ref_id = item.get("id")
        if ref_id in ref_ids:
            continue
        node_id = ids.get(ref_id) or _reference_node_id(item, len(kept) + 1)
        kept.append({**item, "node_id": node_id, "order": len(kept) + 1})
    nodes = graph.get("nodes") or []
    graph["nodes"] = [n for n in nodes if n["id"] not in dropped]
    graph["edges"] = [
        edge for edge in graph.get("edges") or []
        if edge["source"] not in dropped and edge["target"] not in dropped
    ]
    for node in graph["nodes"]:
        cfg = node.get("config") or {}
        for key, deleted in (("inputs", dropped), ("user_reference_ids", ref_ids)):
            if isinstance(cfg.get(key), list):
                cfg[key] = [entry for entry in cfg[key] if not isinstance(entry, str) or entry not in deleted]
        if str(cfg.get("character_source_reference") or "") in ref_ids:
            cfg.pop("character_source_reference")
    meta = graph["metadata"]
    music = (meta.get("audio_plan") or {}).get("music") or {}
    if music.get("node") in dropped:
        music.update(node="", rendered=False, supported=False)
        meta.setdefault("audio_routing", {})["music_supported"] = False
    _prune_clip_sources(graph["nodes"], dropped, refs, kept)
    meta["user_references"] = kept
    meta["user_reference_nodes"] = user_reference_node_ids(graph)
    _remap_image_slots(meta, refs, kept)
    _refresh_brief_reference_roster(graph, kept)
    return removed


def apply_reference_aware_patch(graph: dict[str, Any], patch: Any) -> dict[str, Any]:
    """Validate and apply the whole patch before pruning removed uploads on save."""
    if isinstance(patch, dict):
        entries = patch.get("remove_node_ids", patch.get("remove_nodes"))
        if isinstance(entries, list):
            ids = [entry.get("id") if isinstance(entry, dict) else entry for entry in entries]
            patch = {**patch, "remove_node_ids": ids}
    updated = apply_graph_patch(graph, patch)
    removed = set((patch or {}).get("remove_node_ids") or [])
    if removed:
        removed = {nid.strip() for nid in removed}
        ref_ids = {
            n["config"]["user_reference_id"] for n in graph["nodes"]
            if n["id"] in removed and is_user_reference_node(n)
        }
        if ref_ids:
            updated["metadata"]["user_references"] = [
                r for r in graph_user_references(graph) if r.get("id") not in ref_ids
            ]
    return updated


def reconcile_user_reference_removals(
    graph: dict[str, Any], previous: dict[str, Any], *, reference_upload: bool = False,
) -> None:
    """Reconcile patch and canvas edits once, under the graph store lock."""
    before = graph_user_references(previous)
    incoming = graph_user_references(graph)
    meta = graph["metadata"]
    revision = previous["metadata"].get("user_reference_revision", 0)
    old_ids = [r.get("id") for r in before if r.get("id")]
    new_ids = [r.get("id") for r in incoming if r.get("id")]
    if old_ids != new_ids:
        # Client timestamps can advance on an unrelated edit to a stale snapshot.
        # A full canvas save cannot introduce uploads, even with a matching revision.
        added = set(new_ids) - set(old_ids)
        stale_revision = meta.get("user_reference_revision", 0) != revision
        missing_references = bool(before) and "user_references" not in meta
        unauthorized_addition = bool(added) and not reference_upload
        if stale_revision or missing_references or unauthorized_addition:
            raise DesignerGraphValidationError("Reference list changed. Reload the canvas before saving.")
        revision += 1
        removed = set(old_ids) - set(new_ids)
        if removed:
            remove_user_references(graph, ref_ids=removed, previous=previous)
    if revision:
        meta["user_reference_revision"] = revision


def reapply_user_reference_routes(
    graph: dict[str, Any] | None,
    previous: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Put a classified upload back on its clip, character, or scene edge.

    A later save can rewrite the graph from an older copy and drop those edges.
    The judgment already stored on the upload or the previous graph is enough
    to draw them again.
    """
    if not isinstance(graph, dict) or not graph_user_references(graph):
        return graph
    meta = dict(graph.get("metadata") or {})
    refs = [
        dict(item) if isinstance(item, dict) else item
        for item in (meta.get("user_references") or [])
    ]
    previous_refs = {
        str(item.get("id") or ""): item
        for item in graph_user_references(previous)
        if str(item.get("id") or "")
    }
    for item in refs:
        if not isinstance(item, dict):
            continue
        if str(item.get("subject") or "").strip().lower() in {"character", "scene", "object"}:
            continue
        prev = previous_refs.get(str(item.get("id") or ""))
        if not isinstance(prev, dict):
            continue
        subject = str(prev.get("subject") or "").strip().lower()
        if subject not in {"character", "scene", "object"}:
            continue
        item["subject"] = subject
        if prev.get("character_matches"):
            item["character_matches"] = prev["character_matches"]
        if str(prev.get("character_id") or "").strip():
            item["character_id"] = str(prev.get("character_id")).strip()
        if str(prev.get("setting_id") or "").strip():
            item["setting_id"] = str(prev.get("setting_id")).strip()
    meta["user_references"] = refs
    analysis = meta.get("script_analysis") if isinstance(meta.get("script_analysis"), dict) else {}
    analysis = dict(analysis)
    if "reference_reads" not in analysis and list(previous_refs) == [r.get("id") for r in refs if isinstance(r, dict)]:
        prev_meta = previous.get("metadata") if isinstance(previous, dict) else {}
        prev_analysis = (
            prev_meta.get("script_analysis") if isinstance(prev_meta, dict) else {}
        )
        prev_reads = prev_analysis.get("reference_reads") if isinstance(prev_analysis, dict) else None
        if isinstance(prev_reads, list) and prev_reads:
            analysis["reference_reads"] = prev_reads
            meta["script_analysis"] = analysis
    graph["metadata"] = meta
    attach_user_reference_nodes(graph)
    return graph


def normalize_user_references(
    raw: Any,
    *,
    dest_dir: Path | None,
) -> list[dict[str, Any]]:
    """Copy / decode attachments into dest_dir and return ordered source records.

    When ``dest_dir`` is None, return lightweight preview records (no disk copy)
    suitable for LLM analysis before the project directory exists.
    """
    if raw in (None, ""):
        return []
    if not isinstance(raw, list):
        raise UserReferenceError("references must be an array")
    preview_only = dest_dir is None
    if not preview_only:
        dest_dir = Path(dest_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
    counts = {KIND_IMAGE: 0, KIND_VIDEO: 0, KIND_AUDIO: 0}
    out: list[dict[str, Any]] = []
    for index, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            continue
        kind = _infer_kind(item)
        if kind is None:
            raise UserReferenceError(
                f"reference {index} must be an image, video, or audio file"
            )
        limit = MAX_REFS_BY_KIND[kind]
        if counts.get(kind, 0) >= limit:
            raise UserReferenceError(
                f"at most {limit} {kind} reference(s) can be attached"
            )
        if preview_only:
            record = _preview_reference(item, kind=kind, index=index)
        else:
            record = _materialize_reference(
                item, kind=kind, dest_dir=dest_dir, index=index
            )
        counts[kind] += 1
        out.append(record)
    return out


def materialize_user_references_for_analysis(raw: Any) -> list[dict[str, Any]]:
    """Decode / copy attachments to a temp dir so classify always gets a path.

    Enter historically used ``dest_dir=None`` preview records. Base64-only
    uploads then had an empty ``path``, so classify/stamp were skipped and the
    classic quality graph regenerated the image. Analysis must materialize.
    """
    if raw in (None, "", []):
        return []
    dest = Path(tempfile.mkdtemp(prefix="jiuwenswarm-designer-refs-"))
    return normalize_user_references(raw, dest_dir=dest)


def image_reference_records(refs: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Image slots that have a non-empty path (ready for classify / stamp)."""
    out: list[dict[str, Any]] = []
    for item in refs or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("kind") or "").strip().lower() != KIND_IMAGE:
            continue
        if str(item.get("path") or "").strip():
            out.append(item)
    return out


def rebase_creative_intent_paths(
    analysis: dict[str, Any] | None,
    refs: list[dict[str, Any]] | None,
) -> dict[str, Any] | None:
    """Point ``creative_intent.slots`` at project-materialized image paths.

    Classify may have stamped temp paths from
    ``materialize_user_references_for_analysis``; after Enter copies uploads
    into the project ``.designer/refs`` folder, slot paths must follow.
    """
    if not isinstance(analysis, dict):
        return analysis
    intent = analysis.get("creative_intent")
    if not isinstance(intent, dict):
        return analysis
    slots = intent.get("slots")
    if not isinstance(slots, list) or not slots:
        return analysis
    images = image_reference_records(refs)
    if not images:
        return analysis
    for index, slot in enumerate(slots):
        if not isinstance(slot, dict) or index >= len(images):
            continue
        path = str(images[index].get("path") or "").strip()
        if path:
            slot["path"] = path
    return analysis


def _preview_reference(item: dict[str, Any], *, kind: str, index: int) -> dict[str, Any]:
    """In-memory reference slot for analysis (no materialize / mkdir)."""
    path_raw = str(item.get("path") or "").strip()
    uri = str(item.get("uri") or "").strip()
    filename = str(item.get("filename") or Path(path_raw or uri).name or f"{kind}-{index}")
    path = Path(path_raw) if path_raw else Path()
    if not path_raw and uri.startswith("file:"):
        try:
            from urllib.request import url2pathname

            parsed = urlparse(uri)
            path = Path(url2pathname(unquote(parsed.path)))
            path_raw = str(path)
        except Exception:  # noqa: BLE001
            path_raw = ""
    return {
        "id": str(item.get("id") or f"ref_{index:02d}"),
        "kind": kind,
        "role": str(item.get("role") or DEFAULT_ROLE),
        "filename": filename,
        "mime_type": str(item.get("mime_type") or item.get("mimeType") or ""),
        "path": path_raw,
        "uri": uri or (path.resolve().as_uri() if path_raw and path.exists() else ""),
        "size_bytes": int(item.get("size_bytes") or 0),
        "order": index,
        "preview": True,
    }


def _public_record(item: dict[str, Any], index: int) -> dict[str, Any]:
    path = Path(str(item.get("path") or ""))
    uri = str(item.get("uri") or "").strip() or (path.resolve().as_uri() if path.exists() else "")
    record = {
        "id": str(item.get("id") or f"ref_{index:02d}"),
        "kind": str(item.get("kind") or KIND_IMAGE),
        "role": str(item.get("role") or DEFAULT_ROLE),
        "filename": str(item.get("filename") or path.name or f"ref_{index:02d}"),
        "mime_type": str(item.get("mime_type") or ""),
        "path": str(path.resolve()) if str(path) else "",
        "uri": uri,
        "size_bytes": int(item.get("size_bytes") or 0),
        "order": index,
    }
    node_id = str(item.get("node_id") or "")
    if node_id.startswith("n_ref_") and node_id[6:].isascii() and node_id[6:].isdecimal():
        record["node_id"] = item["node_id"]
    subject = str(item.get("subject") or "").strip().lower()
    if subject in {"character", "scene", "object"}:
        record["subject"] = subject
    character_id = str(item.get("character_id") or "").strip()
    setting_id = str(item.get("setting_id") or "").strip()
    if item.get("character_matches"):
        record["character_matches"] = item["character_matches"]
    if character_id:
        record["character_id"] = character_id
    if setting_id:
        record["setting_id"] = setting_id
    return record


def _infer_kind(item: dict[str, Any]) -> str | None:
    explicit = str(item.get("kind") or item.get("type") or "").strip().lower()
    if explicit in SUPPORTED_KINDS:
        return explicit
    mime = str(item.get("mime_type") or item.get("mimeType") or "").strip().lower()
    if mime.startswith("image/"):
        return KIND_IMAGE
    if mime.startswith("video/"):
        return KIND_VIDEO
    if mime.startswith("audio/"):
        return KIND_AUDIO
    name = str(item.get("filename") or item.get("path") or item.get("uri") or "").lower()
    suffix = Path(name.split("?", 1)[0]).suffix
    if suffix in _IMAGE_SUFFIXES:
        return KIND_IMAGE
    if suffix in _VIDEO_SUFFIXES:
        return KIND_VIDEO
    if suffix in _AUDIO_SUFFIXES:
        return KIND_AUDIO
    return None


def _materialize_reference(
    item: dict[str, Any],
    *,
    kind: str,
    dest_dir: Path,
    index: int,
) -> dict[str, Any]:
    filename = str(item.get("filename") or f"{kind}-{index}").strip() or f"{kind}-{index}"
    mime = str(item.get("mime_type") or item.get("mimeType") or "").strip()
    source = _existing_file(
        str(item.get("path") or item.get("uri") or item.get("local_path") or "")
    )
    payload = _decode_inline_bytes(item)
    if source is None and payload is None:
        raise UserReferenceError(f"reference {index} is missing a readable file")
    suffix = Path(filename).suffix.lower()
    if not suffix:
        suffix = _MIME_SUFFIX.get(mime.lower()) or {
            KIND_IMAGE: ".png",
            KIND_VIDEO: ".mp4",
            KIND_AUDIO: ".mp3",
        }[kind]
        filename = f"{filename}{suffix}"
    if source is not None and payload is None and _same_directory(source.parent, dest_dir):
        resolved = source.resolve()
        return {
            "id": f"ref_{index:02d}",
            "kind": kind,
            "role": str(item.get("role") or DEFAULT_ROLE).strip() or DEFAULT_ROLE,
            "filename": resolved.name,
            "mime_type": mime or _guess_mime(kind, resolved.suffix),
            "path": str(resolved),
            "uri": resolved.as_uri(),
            "size_bytes": resolved.stat().st_size,
            "order": index,
        }
    safe_name = safe_upload_filename(filename, fallback=f"{kind}-{index}{suffix}")
    dest = unique_upload_path(dest_dir / safe_name)
    if payload is not None:
        dest.write_bytes(payload)
    elif source is not None:
        dest.write_bytes(source.read_bytes())
    else:
        raise UserReferenceError("reference has neither inline data nor a source file")
    resolved = dest.resolve()
    return {
        "id": f"ref_{index:02d}",
        "kind": kind,
        "role": str(item.get("role") or DEFAULT_ROLE).strip() or DEFAULT_ROLE,
        "filename": resolved.name,
        "mime_type": mime or _guess_mime(kind, resolved.suffix),
        "path": str(resolved),
        "uri": resolved.as_uri(),
        "size_bytes": resolved.stat().st_size,
        "order": index,
    }


def _same_directory(left: Path, right: Path) -> bool:
    try:
        left_resolved = left.resolve()
        right_resolved = right.resolve()
    except OSError:
        return False
    if os.name == "nt":
        return os.path.normcase(str(left_resolved)) == os.path.normcase(str(right_resolved))
    return left_resolved == right_resolved


def _existing_file(raw: str) -> Path | None:
    value = (raw or "").strip()
    if not value or value.startswith("blob:") or value.startswith("designer://"):
        return None
    if value.startswith("file:"):
        parsed = urlparse(value)
        path = unquote(parsed.path)
        if len(path) >= 3 and path[0] == "/" and path[2] == ":":
            path = path[1:]
        candidate = Path(path)
    else:
        candidate = Path(value)
    try:
        if candidate.is_file():
            return candidate
    except OSError:
        return None
    return None


def _decode_inline_bytes(item: dict[str, Any]) -> bytes | None:
    raw = item.get("base64_data") or item.get("base64Data") or item.get("data")
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    header, sep, encoded = text.partition(",")
    if sep and header.casefold().startswith("data:") and header.casefold().endswith(";base64"):
        text = encoded
    try:
        payload = base64.b64decode(text, validate=False)
    except ValueError as exc:
        raise UserReferenceError("reference payload is not valid base64") from exc
    if len(payload) > MAX_INLINE_BYTES:
        raise UserReferenceError(
            f"inline reference exceeds {MAX_INLINE_BYTES // (1024 * 1024)}MB; "
            "upload a local file path instead"
        )
    return payload or None


def _guess_mime(kind: str, suffix: str) -> str:
    lowered = (suffix or "").lower()
    for mime, mapped in _MIME_SUFFIX.items():
        if mapped == lowered:
            return mime
    return {
        KIND_IMAGE: "image/png",
        KIND_VIDEO: "video/mp4",
        KIND_AUDIO: "audio/mpeg",
    }.get(kind, "application/octet-stream")
