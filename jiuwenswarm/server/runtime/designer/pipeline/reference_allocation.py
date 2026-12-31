# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Allocate final ordered shot references after resolving graph and mode overrides."""

from __future__ import annotations

import hashlib
import io
import json
import tempfile
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

from jiuwenswarm.server.runtime.designer.pipeline.video_limits import video_limits
from jiuwenswarm.server.runtime.designer.pipeline.reference_binding import ClipReferenceError, ReferencePanel, ReferenceSlot, reindex_slots


def reference_limit(model: str, backend: str | None) -> int:
    """Ordinary stills that the selected model and adapter can both retain."""
    return video_limits(model, backend).images


def source_ordered_slots(slots: list[ReferenceSlot], graph: dict, shot: int, cfg: dict | None = None) -> list[ReferenceSlot]:
    """Respect explicit node edits. The structured reference set is applied at delivery."""
    cast = [s for s in slots if s.role == "character"]
    if len(cast) < 2:
        return slots
    by_id = {s.node_id: s for s in cast if s.node_id}
    order = (cfg or {}).get("attachment_node_order")
    if order is None:
        from jiuwenswarm.server.runtime.designer.pipeline.source_requirements import shot_facts

        analysis = (graph.get("metadata") or {}).get("script_analysis") or {}
        facts = shot_facts(analysis.get("source_requirements") or {}, shot)
        members = next((f.get("members") for f in reversed(facts) if f.get("property") == "reference_set"), None)
        labels = {s.label.casefold(): s.node_id for s in cast}
        if members and len(labels) == len(cast) and {m.casefold() for m in members} == labels.keys():
            order = [labels[m.casefold()] for m in members]
    if order is not None:
        if (not isinstance(order, list) or not all(isinstance(n, str) for n in order)
                or len(order) != len(cast) or set(order) != set(by_id)):
            raise ClipReferenceError("The selected cast order does not match the connected individual sheets.")
        ordered = iter(by_id[n] for n in order)
        return [replace(next(ordered) if s.role == "character" else s, index=i)
                for i, s in enumerate(slots, 1)]
    return slots


def _shared_card(members: list[ReferenceSlot], directory: Path, *, separate: bool = False) -> ReferenceSlot:
    # Preserve each entire approved source. Decline arrangements where the
    # provider's resize to 1536 px wide would leave tiny multi-view panels.
    width = 1536 // len(members)
    if width < 384:
        raise ClipReferenceError("Too many people for a legible shared card: " +
                                 ", ".join(slot.label for slot in members))
    # Without a visible gutter two white-background turnarounds look like
    # one continuous sheet. Preserve the minimum legible width of each panel.
    inset = min(width // 48, (width - 384) // 2) if separate else 0
    height = 768
    card = Image.new("RGB", (width * len(members), height), (128, 128, 128))
    panels = []
    for i, slot in enumerate(members):
        data = slot.path.read_bytes()
        with Image.open(io.BytesIO(data)) as im:
            tile = ImageOps.exif_transpose(im).convert("RGB")
            usable = width - 2 * inset
            if usable * tile.height < 192 * tile.width:
                usable = width  # Never reject an otherwise legible sheet to add a gutter.
            tile.thumbnail((usable, height), Image.Resampling.LANCZOS)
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
    from jiuwenswarm.server.runtime.designer.pipeline.request_snapshot import _save

    buf = io.BytesIO()
    crop.save(buf, "PNG")
    return replace(slot, path=directory / _save(directory, buf.getvalue(), ".png"))


def _featured_nodes(cfg: dict, analysis: dict, by_node: dict) -> frozenset[str]:
    """Keep actors who drive the action on separate cards across matching shots."""
    if not any(isinstance(s, dict) and s.get("mark_index") for s in (cfg.get("cast_states") or {}).values()):
        return frozenset()
    featured = set()
    setting = cfg.get("setting_id")
    for row in [cfg, *(analysis.get("clips") or [])]:
        if not isinstance(row, dict) or (row is not cfg and (not setting or row.get("setting_id") != setting)):
            continue
        featured.update((row.get("occupancy") or {}).get("featured") or [])
        for state in (row.get("start_state"), row.get("end_state"), *(row.get("state_beats") or [])):
            if isinstance(state, dict):
                featured.update(v for v in (state.get("prop_owners") or {}).values() if isinstance(v, str))
    if not featured:
        return frozenset()
    featured.update((cfg.get("occupancy") or {}).get("partial") or [])
    featured.update((cfg.get("wardrobe_overrides") or {}).keys())
    return frozenset(nid for nid, ids in by_node.items() if featured.intersection(ids))


def _pack_sizes(cast: list[ReferenceSlot], count: int, featured: frozenset[str]) -> list[int]:
    """Prefer contiguous background panels, never move a person past a solo slot."""
    # A four-person card saves three slots. Try to keep every featured actor
    # separate first. Retain the ordinary packing policy when capacity is tight.
    for reserve in (featured, frozenset()):
        sizes = []
        remaining = len(cast) - count
        end = len(cast)
        while end:
            size = 1
            last = cast[end - 1]
            if remaining and last.node_id not in reserve:
                while size <= min(remaining, 3) and end > size:
                    prev = cast[end - size - 1]
                    if prev.node_id in reserve or prev.index != last.index - size:
                        break
                    size += 1
            sizes.append(size)
            remaining -= size - 1
            end -= size
        if not remaining:
            return sizes[::-1]
    raise ClipReferenceError("Cannot share nonadjacent cards without changing reference order.")


def allocate(slots: list[ReferenceSlot], limit: int, *, shared: bool, directory: Path,
             standalone_node_ids: frozenset[str] = frozenset(),
             featured_node_ids: frozenset[str] = frozenset()) -> list[ReferenceSlot]:
    if len(slots) <= limit:
        return slots
    cast = [s for s in slots if s.role == "character" and not s.panels and s.node_id not in standalone_node_ids]
    k = limit - (len(slots) - len(cast))
    if k < 1 or not shared:
        raise ClipReferenceError(
            f"{len(slots)} references need {len(cast)} cast slots; {max(0, k)} cast slots available. "
            "Cannot bind all required references: " + ", ".join(s.label for s in slots)
        )
    if len(cast) > 4 * k:
        raise ClipReferenceError(f"{len(cast)} characters cannot fit legibly in {k} cast slots.")
    sizes = _pack_sizes(cast, k, featured_node_ids)
    replacements = {}
    packed_indices = set()
    start = 0
    for size in sizes:
        group = cast[start:start + size]
        replacements[group[0].index] = group[0] if size == 1 else _shared_card(
            group, directory, separate=bool(featured_node_ids)
        )
        packed_indices.update(member.index for member in group[1:])
        start += size
    result = [replacements.get(slot.index, slot) for slot in slots
              if slot.index not in packed_indices]
    return [replace(s, index=i) for i, s in enumerate(result, 1)]


def prepare_clip_references(cfg: dict[str, Any], graph: dict, slots: list[ReferenceSlot],
                            overrides: dict) -> list[ReferenceSlot]:
    from jiuwenswarm.server.runtime.designer.handlers.common import canvas_output_dir
    from jiuwenswarm.server.runtime.designer.media_generation import slot_settings

    if cfg.get("unresolved_storyboard_cast"):
        raise ClipReferenceError("Storyboard cast needs a character ID: " + ", ".join(cfg["unresolved_storyboard_cast"]))
    target = slot_settings("video")
    refs = reindex_slots(slots, overrides["reference_images"] or [])
    from jiuwenswarm.server.runtime.designer.pipeline.source_requirements import shot_overrides
    from jiuwenswarm.server.runtime.designer.pipeline.reference_binding import covered_names

    analysis = (graph.get("metadata") or {}).get("script_analysis") or {}
    scoped = shot_overrides(analysis, cfg)
    cfg["wardrobe_overrides"] = scoped
    for i, slot in enumerate(refs):
        if slot.role == "character":
            wardrobe = ", ".join(dict.fromkeys(
                value for name, value in scoped.items() if name.casefold() in covered_names([slot], graph)
            ))
            if wardrobe:
                annotated = replace(slot, wardrobe_override=wardrobe)
                annotated = _approved_identity_crop(annotated, graph, canvas_output_dir(graph))
                refs[i] = annotated
                if annotated.path != slot.path:
                    overrides["reference_images"][i] = str(annotated.path)
    if overrides["first_frame"] and refs:
        raise ClipReferenceError("This mode cannot preserve an exact opening frame alongside reference stills.")
    model = target.model
    limits = video_limits(model, target.backend)
    cfg.pop("discovered_reference_model", None)
    if refs and target.backend == "vllm-omni" and not limits.registered:
        # A deployment may be configured with a blank model or a local alias.
        # The prompt and its numbered references need the served ID before packing.
        from jiuwenswarm.agents.harness.common.tools.vllm_omni_gen import fetch_served_model_id

        discovered = fetch_served_model_id(target.api_base, target.api_key)
        if discovered:
            model = discovered
            limits = video_limits(model, target.backend)
            cfg["discovered_reference_model"] = model
            overrides["model"] = model
        elif not model:
            raise ClipReferenceError("Cannot resolve the served vLLM-Omni model for these reference images.")
    limit = limits.images
    by_node_id = {n.get("id"): (n.get("config") or {}).get("character_ids") or []
                  for n in graph.get("nodes") or [] if isinstance(n, dict)}
    group_ids = set()
    for node in graph.get("nodes") or []:
        if not isinstance(node, dict) or not node.get("id"):
            continue
        other_cfg = node.get("config") or {}
        ids = other_cfg.get("character_ids")
        if (other_cfg.get("combined_cast") or str(other_cfg.get("cast_form")).strip().lower() == "group"
                or (isinstance(ids, list) and len(ids) > 1)):
            group_ids.add(node.get("id"))
    from jiuwenswarm.server.runtime.designer.pipeline.source_requirements import source_cast_contract

    try:
        selected, partial = source_cast_contract(analysis, int(cfg.get("clip_index") or 1), shot_config=cfg, require_bound=True)
    except ValueError as exc:
        raise ClipReferenceError(str(exc)) from exc
    if overrides["first_frame"]:
        # The opening frame itself supplies every subject in image-to-video.
        selected = None
    if selected is not None:
        selected_ids = set(selected)
        by_node = by_node_id
        for slot in refs:
            ids = set(by_node.get(slot.node_id, []))
            if slot.role == "character" and ids & selected_ids and ids - selected_ids:
                raise ClipReferenceError("A group card contains subjects outside the requested reference set.")
        if any(s.role == "other" and not s.node_id for s in refs):
            raise ClipReferenceError("Cannot verify an unbound reference image against the required character cards.")
        refs = [s for s in refs if s.role != "character" or set(by_node.get(s.node_id, [])) & selected_ids]
        if cfg.get("attachment_node_order") is None:
            rank = {cid: index for index, cid in enumerate(selected)}
            ordered = iter(sorted((s for s in refs if s.role == "character"),
                                  key=lambda s: min(rank[cid] for cid in by_node[s.node_id])))
            refs = [next(ordered) if s.role == "character" else s for s in refs]
        refs = [replace(s, index=i) for i, s in enumerate(refs, 1)]
        overrides["reference_images"] = [str(s.path) for s in refs]
    if limits.images and not overrides.get("first_frame"):
        from jiuwenswarm.server.runtime.designer.pipeline.clip_story_state import offscreen_ids, on_screen_ids

        occupancy = cfg.get("occupancy") or {}
        visible = set(on_screen_ids(cfg)) | set(occupancy.get("must_appear") or []) | set(cfg.get("character_ids") or [])
        visible.difference_update(offscreen_ids(cfg))
        visible.update(partial)
        if selected is not None:
            visible = set(selected)
        covered_ids = {cid for slot in refs if slot.role == "character"
                       for nid in ([panel.node_id for panel in slot.panels] if slot.panels else [slot.node_id])
                       for cid in by_node_id.get(nid, [])}
        names = {c["id"]: c.get("name") or c["id"] for c in analysis.get("characters") or []
                 if isinstance(c, dict) and c.get("id")}
        for cid in sorted(visible - covered_ids):
            if names or selected is not None or cid in partial:
                raise ClipReferenceError(f"Required visible subject {names.get(cid, cid)} has no connected character reference.")
    if limits.single_subject_images and any(s.role == "character" and s.node_id in group_ids for s in refs):
        raise ClipReferenceError(f"{target.model} requires an individual image for each character on a group sheet.")
    if model and len(refs) > limit:
        route = f"{target.backend}/{model}"
        if not limit:
            raise ClipReferenceError(f"No ordinary still-reference capacity is established for {route}. "
                                     "Required inputs: " + ", ".join(s.label for s in refs))
        try:
            if limits.single_subject_images:
                raise ClipReferenceError(f"This route requires one character per reference image. "
                                         f"{len(refs)} connected images exceed its {limit} slots.")
            refs = allocate(refs, limit, shared=limits.supports_character_panels, directory=canvas_output_dir(graph),
                            standalone_node_ids=frozenset(group_ids),
                            featured_node_ids=_featured_nodes(cfg, analysis, by_node_id))
        except ClipReferenceError as exc:
            raise ClipReferenceError(f"{route}: {exc}") from exc
        overrides["reference_images"] = [str(s.path) for s in refs]
    if selected is not None:
        submitted_ids = [
            cid for slot in refs if slot.role == "character"
            for nid in ([p.node_id for p in slot.panels] if slot.panels else [slot.node_id])
            for cid in by_node.get(nid, [])
        ]
        if len(submitted_ids) != len(selected) or set(submitted_ids) != set(selected):
            raise ClipReferenceError("Final character references differ from the shot's required card set.")
    cfg["submitted_character_node_order"] = [
        nid for slot in refs if slot.role == "character"
        for nid in ([p.node_id for p in slot.panels] if slot.panels else [slot.node_id]) if nid
    ]
    cfg["reference_manifest"] = [
        {"index": s.index, "role": s.role, "label": s.label, "node_id": s.node_id,
         "wardrobe_override": s.wardrobe_override, "panels": [asdict(p) for p in s.panels]} for s in refs
    ]
    return refs
