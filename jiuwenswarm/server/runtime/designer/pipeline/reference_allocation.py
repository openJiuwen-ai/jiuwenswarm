# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Allocate final ordered shot references after resolving graph and mode overrides."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import tempfile
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

from .model_capacity import capacity_for_model
from .reference_binding import ClipReferenceError, ReferencePanel, ReferenceSlot, reindex_slots


# OpenRouter's frame_images capability does not establish input_references support.
# These are ordinary still references, never a shared-character qualification.
_OPENROUTER_STILLS = {
    "alibaba/happyhorse-1.0": 9, "alibaba/happyhorse-1.1": 9,
    "alibaba/wan-2.7": 5, "alibaba/wan-3.0": 10, "alibaba/wan3.0-video": 10,
    "bytedance/seedance-2.0": 9, "bytedance/seedance-2.0-mini": 9,
    "bytedance/seedance-2.0-fast": 9, "bytedance/seedance-2.5": 30,
    "minimax/hailuo-3": 9, "x-ai/grok-imagine-video": 7,
}


def reference_limit(model: str, backend: str | None) -> int:
    """Known upper bound for *reference mode* (an opening frame is a separate role)."""
    key = re.sub(r"[^a-z0-9]", "", model.casefold())
    if not key:
        return 0
    if backend == "openrouter":
        return _OPENROUTER_STILLS.get(model.strip().casefold(), 0)
    if backend == "vllm-omni":
        # Deployment transport supports 9. Explicit frame-only variants still win.
        if "fl2va" in key or "h3max" in key:
            return 0
        if "ref2va" in key:
            return 9
    if "wan2" in key:
        return 5 if "wan26r2v" in key or "wan27r2v" in key else 0
    if "wan3" in key:
        return 9 if backend == "vllm-omni" else 10
    if "fl2va" in key:
        return 0
    if "minimaxh3" in key or "seedance20" in key or "seedance25" in key:
        limit = capacity_for_model(model).max_reference_images
        return min(9, limit) if backend == "vllm-omni" else limit
    # A catalog fallback used for toolbar defaults is not evidence that an
    # unknown receiving model supports character references.
    return 0


def source_ordered_slots(slots: list[ReferenceSlot], graph: dict, shot: int) -> list[ReferenceSlot]:
    """Apply a literal card-order list before any explicit node-level attachment edits."""
    from .reference_binding import covered_names

    record = (((graph.get("metadata") or {}).get("script_analysis") or {}).get("source_requirements") or {})
    cast = [s for s in slots if s.role == "character"]
    if len(cast) < 2:
        return slots
    clauses = re.finditer(
        r"(?:\b(?:attachment|binding|cast)\s+order|(?:cards?|sheets?|references?)\s*,?\s*"
        r"in\s+(?:this|the)\s+(?:exact\s+)?order)\s*[:：]\s*([^.;!?\n]+)",
        str(record.get("source") or ""), flags=re.I,
    )
    for match in reversed(list(clauses)):
        source = str(record["source"])
        prefix = re.split(r"[.!?;\n]", source[:match.start()])[-1]
        scope = re.findall(r"\bshot\s+(\d+)\b", prefix, re.I)
        if scope and int(scope[-1]) != shot:
            continue
        positions = []
        for slot in cast:
            aliases = covered_names([slot], graph)
            pattern = "|".join(re.escape(name) for name in aliases if name)
            name = re.search(r"(?<!\w)(?:" + pattern + r")(?!\w)", match[1], re.I) if pattern else None
            if not name:
                break
            positions.append((name.start(), slot))
        if len(positions) == len(cast) and len({pos for pos, _ in positions}) == len(cast):
            ordered = iter(s for _, s in sorted(positions, key=lambda row: row[0]))
            return [replace(next(ordered) if s.role == "character" else s, index=i)
                    for i, s in enumerate(slots, 1)]
    return slots


def _shared_card(members: list[ReferenceSlot], directory: Path) -> ReferenceSlot:
    # Preserve each entire approved source. Decline arrangements where the
    # provider's resize to 1536 px wide would leave tiny multi-view panels.
    width = 1536 // len(members)
    if width < 384:
        raise ClipReferenceError("Too many people for a legible shared card: " +
                                 ", ".join(slot.label for slot in members))
    height = 768
    card = Image.new("RGB", (width * len(members), height), (128, 128, 128))
    panels = []
    for i, slot in enumerate(members):
        data = slot.path.read_bytes()
        with Image.open(io.BytesIO(data)) as im:
            tile = ImageOps.exif_transpose(im).convert("RGB")
            tile.thumbnail((width, height), Image.Resampling.LANCZOS)
        if min(tile.size) < 192:
            raise ClipReferenceError(f"Reference for {slot.label} is too small to share.")
        left = width * i + (width - tile.width) // 2
        top = (height - tile.height) // 2
        card.paste(tile, (left, top))
        panels.append(ReferencePanel(slot.node_id or "", slot.label, hashlib.sha256(data).hexdigest(),
                                     (left, top, left + tile.width, top + tile.height), slot.wardrobe_override))
    digest = hashlib.sha256(json.dumps([asdict(p) for p in panels], sort_keys=True).encode()).hexdigest()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"cast-{digest[:24]}.png"
    if not path.is_file():
        with tempfile.NamedTemporaryFile(dir=directory, suffix=".png", delete=False) as f:
            temp = Path(f.name)
        try:
            card.save(temp, format="PNG")
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)
    return ReferenceSlot(0, "character", ", ".join(s.label for s in members), path, panels=tuple(panels))


def _approved_identity_crop(slot: ReferenceSlot, graph: dict, directory: Path) -> ReferenceSlot:
    """Use an approved normalized face crop only for its exact original pixels."""
    node = next((n for n in graph.get("nodes") or [] if n.get("id") == slot.node_id), {})
    region = (node.get("config") or {}).get("approved_face_crop") or {}
    if not isinstance(region, dict) or not region.get("source_sha256"):
        return slot
    data = slot.path.read_bytes()
    if hashlib.sha256(data).hexdigest() != region["source_sha256"]:
        return slot
    box = region.get("box")
    if not isinstance(box, (list, tuple)) or len(box) != 4 or not all(isinstance(v, (int, float)) for v in box):
        return slot
    x, y, right, bottom = box
    if not (0 <= x < right <= 1 and 0 <= y < bottom <= 1):
        return slot
    with Image.open(io.BytesIO(data)) as original:
        im = ImageOps.exif_transpose(original).convert("RGB")
        crop = im.crop((round(x * im.width), round(y * im.height), round(right * im.width), round(bottom * im.height)))
    if min(crop.size) < 192:
        return slot
    from .request_snapshot import _save

    buf = io.BytesIO()
    crop.save(buf, "PNG")
    return replace(slot, path=directory / _save(directory, buf.getvalue(), ".png"))


def allocate(slots: list[ReferenceSlot], limit: int, *, shared: bool, directory: Path) -> list[ReferenceSlot]:
    if len(slots) <= limit:
        return slots
    cast = [s for s in slots if s.role == "character"]
    k = limit - (len(slots) - len(cast))
    if k < 1 or not shared:
        raise ClipReferenceError(
            f"{len(slots)} references need {len(cast)} cast slots; {max(0, k)} cast slots available. "
            "Cannot bind all required references: " + ", ".join(s.label for s in slots)
        )
    overflow = cast[k - 1:]
    card = _shared_card(overflow, directory)
    result = []
    for slot in slots:
        if slot == overflow[0]:
            result.append(card)
        elif slot not in overflow:
            result.append(slot)
    return [replace(s, index=i) for i, s in enumerate(result, 1)]


def prepare_clip_references(cfg: dict[str, Any], graph: dict, slots: list[ReferenceSlot],
                            overrides: dict) -> list[ReferenceSlot]:
    from ..handlers.common import canvas_output_dir
    from ..media_generation import slot_settings

    target = slot_settings("video")
    refs = reindex_slots(slots, overrides["reference_images"] or [])
    from .source_requirements import shot_facts
    from .reference_binding import covered_names

    analysis = (graph.get("metadata") or {}).get("script_analysis") or {}
    facts = shot_facts(analysis.get("source_requirements") or {}, int(cfg.get("clip_index") or 1))
    scoped = {f.get("subject", "").casefold(): f["value"] for f in facts
              if f["property"] == "wardrobe" and (f.get("first_shot") or f.get("last_shot"))}
    for i, slot in enumerate(refs):
        if slot.role == "character":
            wardrobe = next((v for k, v in scoped.items() if k in covered_names([slot], graph)), "")
            if wardrobe:
                annotated = replace(slot, wardrobe_override=wardrobe)
                annotated = _approved_identity_crop(annotated, graph, canvas_output_dir(graph))
                refs[i] = annotated
                if annotated.path != slot.path:
                    overrides["reference_images"][i] = str(annotated.path)
    if overrides["first_frame"] and refs:
        raise ClipReferenceError("This mode cannot preserve an exact opening frame alongside reference stills.")
    # Restricted to a specifically opted-in hosted H3 qualification run. A
    # successful local layout test cannot qualify a model or deployment.
    trial = os.getenv("DESIGNER_H3_PANEL_TRIAL") == "1"
    shared = trial and target.backend == "minimax" and target.model.casefold() == "minimax-h3"
    limit = reference_limit(target.model, target.backend)
    if target.model and len(refs) > limit:
        route = f"{target.backend}/{target.model}"
        if not limit:
            raise ClipReferenceError(f"No ordinary still-reference capacity is established for {route}. "
                                     "Required inputs: " + ", ".join(s.label for s in refs))
        try:
            refs = allocate(refs, limit, shared=shared, directory=canvas_output_dir(graph))
        except ClipReferenceError as exc:
            raise ClipReferenceError(f"{route}: {exc}") from exc
        overrides["reference_images"] = [str(s.path) for s in refs]
    cfg["reference_manifest"] = [
        {"index": s.index, "role": s.role, "label": s.label, "node_id": s.node_id,
         "wardrobe_override": s.wardrobe_override, "panels": [asdict(p) for p in s.panels]} for s in refs
    ]
    return refs
