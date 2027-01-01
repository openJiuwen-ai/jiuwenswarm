# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Structured clothing / wardrobe locks for cast consistency across clip specs + clips.

costume_lock must name garment slots (top/shirt, bottom/trousers, footwear, outerwear,
accessories) with style + color — not a vague one-liner — and the same lock is injected
into both image and video prompts.
"""

from __future__ import annotations

from typing import Any

_SLOT_KEYS = ("top=", "bottom=", "outfit=")
CLOTHING_SLOTS = ("outfit", "top", "bottom", "outerwear", "footwear", "accessories")
CLOTHING_PARTS_RULE = (
    "Every characters[] entry MUST carry clothing_parts — garment slots outfit (one-piece "
    "dress/suit/robe), top, bottom, outerwear, footwear, accessories — each with style and "
    "color, keeping user-specified garments verbatim; leave a slot empty when it does not apply. "
    "Use one layer per slot. Describe permanent appearance in description, with stable visible details "
    "in identity_attrs as separate key-to-text entries (e.g. surface, markings, hair). "
    "Use only established details. Keep clothing separate. "
)


def appearance(raw: dict) -> dict[str, str]:
    attrs = raw.get("identity_attrs")
    if not isinstance(attrs, dict):
        return {}
    excluded = {*CLOTHING_SLOTS, "wardrobe", "occlusion_rule"}
    return {k: v.strip() for k, v in attrs.items() if isinstance(k, str) and k not in excluded
            and isinstance(v, str) and v.strip() and v != "unspecified"}


def _has_clothing_slots(text: str) -> bool:
    return any(key in text for key in _SLOT_KEYS)


def normalize_clothing_parts(raw: Any) -> dict[str, str]:
    """Garment slots authored by the LLM (any language) as a clean slot→text map."""
    if not isinstance(raw, dict):
        return {}
    parts: dict[str, str] = {}
    for slot in CLOTHING_SLOTS:
        value = raw.get(slot)
        if isinstance(value, (list, tuple)):
            items = [" ".join(str(v).split()) for v in value]
            text = ", ".join(item for item in items if item)
        else:
            text = " ".join(str(value or "").split())
        # Slot values are joined with ";" / "=" in costume_lock.
        text = text.replace("=", " ").replace(";", ",").strip(" ,，;；.。")
        if text:
            parts[slot] = text[:160]
    return parts


def wearable_phrase(text: str, *, name: str = "", lang: str = "en") -> str:
    """Readable garment phrase from a costume_lock: no "Name:" prefix or slot keys."""
    from jiuwenswarm.server.runtime.designer.pipeline.content_language import (
        clause_separator,
    )

    raw = str(text or "").replace("：", ":").strip()
    if name and raw.partition(":")[0].casefold() == name.strip().casefold():
        raw = raw.partition(":")[2]
    values = []
    for part in raw.replace("；", ";").split(";"):
        slot, _, value = part.partition("=")
        label = value if slot.strip() in CLOTHING_SLOTS else part
        if label.strip():
            values.append(label.strip())
    return clause_separator(lang).join(values).strip(" ,，;；.。")


def extract_clothing_parts(text: str) -> dict[str, str]:
    """Decode saved slot records only. Free-form clothing stays in the original text."""
    parts = {}
    for field in text.replace("；", ";").split(";"):
        key, _, value = field.partition("=")
        slot = key.rpartition(":")[2].strip()
        if slot in CLOTHING_SLOTS and value.strip():
            parts[slot] = value.strip()
    return normalize_clothing_parts(parts)


def format_clothing_slots(parts: dict[str, str] | None, *, fallback: str = "") -> str:
    """Render garment slots as a stable lock string."""
    parts = {k: str(v).strip() for k, v in (parts or {}).items() if str(v).strip()}
    order = ("outfit", "top", "bottom", "outerwear", "footwear", "accessories")
    bits = [f"{key}={parts[key]}" for key in order if key in parts]
    if bits:
        return "; ".join(bits)
    fb = " ".join((fallback or "").split())
    return fb[:280] if fb else ""


def clothing_hold_rule() -> str:
    return (
        "CLOTHING HOLD: keep exact garment types, styles, sleeve/collar cuts, fabrics, "
        "and colors for top/shirt, trousers/skirt/bottom, outerwear, footwear, and "
        "accessories — FORBIDDEN: swap colors, change sleeve length, redesign collar, "
        "switch jeans↔trousers, invent a new jacket, or restyle wardrobe mid-film."
    )


def detailed_costume_lock_for_character(ch: dict[str, Any] | None) -> str:
    """Build a garment-level costume_lock string for one character."""
    if not isinstance(ch, dict):
        return ""
    name = str(ch.get("name") or ch.get("id") or "character").strip()
    existing_parts = normalize_clothing_parts(ch.get("clothing_parts"))
    parts = existing_parts or extract_clothing_parts(str(ch.get("costume_lock") or ""))
    if not parts and str(ch.get("costume_lock") or "").strip():
        # Already structured (top=...; bottom=...).
        raw = str(ch.get("costume_lock") or "")
        if "=" in raw and _has_clothing_slots(raw):
            return raw if raw.lower().startswith(name.lower()) else f"{name}: {raw}"[:480]
    slots = format_clothing_slots(parts, fallback=str(ch.get("description") or ch.get("costume_lock") or name))
    if not slots:
        slots = f"canonical film wardrobe for {name} — keep exact top/bottom/shoes colors+styles"
    return f"{name}: {slots}"[:480]


def enrich_character_clothing(ch: dict[str, Any]) -> str:
    """Stamp clothing_parts + detailed costume_lock onto a character dict. Returns lock."""
    if not isinstance(ch, dict):
        return ""
    attrs = ch.get("identity_attrs") if isinstance(ch.get("identity_attrs"), dict) else {}
    parts = normalize_clothing_parts(ch.get("clothing_parts")) or extract_clothing_parts(str(ch.get("costume_lock") or ""))
    if parts:
        ch["clothing_parts"] = parts
    lock = detailed_costume_lock_for_character(ch)
    if lock:
        ch["costume_lock"] = lock[:480]
        if isinstance(attrs, dict):
            attrs = dict(attrs)
            attrs["wardrobe"] = format_clothing_slots(parts, fallback=lock)[:280]
            ch["identity_attrs"] = attrs
    return lock


def costume_lock_for_ids(
    characters: list[dict[str, Any]] | None,
    character_ids: list[str] | None,
) -> str:
    """Join detailed clothing locks for the on-screen cast."""
    id_to = {
        str(c.get("id")): c
        for c in (characters or [])
        if isinstance(c, dict) and c.get("id")
    }
    parts: list[str] = []
    for cid in character_ids or []:
        ch = id_to.get(str(cid))
        if not ch:
            continue
        lock = detailed_costume_lock_for_character(ch)
        if lock:
            parts.append(lock)
    return "; ".join(parts)[:720]


def clothing_lock_clause(
    costume_lock: str,
    *,
    for_clip: bool = False,
) -> str:
    """Prompt block injected into clip specs and clips."""
    text = " ".join((costume_lock or "").split())
    if not text:
        return ""
    where = "this clip (match Image 1 + character specs)" if for_clip else "this clip spec"
    return (
        f"CLOTHING LOCK ({where}): {text[:720]}\n"
        + clothing_hold_rule()
    )


def ensure_cfg_clothing_lock(
    cfg: dict[str, Any],
    *,
    characters: list[dict[str, Any]] | None = None,
) -> str:
    """Ensure node config has a detailed costume_lock; return it."""
    if not isinstance(cfg, dict):
        return ""
    existing = str(cfg.get("costume_lock") or "").strip()
    cids = [str(x) for x in (cfg.get("character_ids") or cfg.get("on_screen") or []) if str(x)]
    detailed = ""
    if characters and cids:
        detailed = costume_lock_for_ids(characters, cids)
    # Upgrade vague locks (no garment slots) when we can detail them.
    needs_upgrade = bool(detailed) and (
        not existing
        or (
            "top=" not in existing
            and "bottom=" not in existing
            and "outfit=" not in existing
            and len(existing) < 40
        )
    )
    if needs_upgrade:
        cfg["costume_lock"] = detailed[:720]
        identity = cfg.get("identity_refs") if isinstance(cfg.get("identity_refs"), dict) else {}
        identity = dict(identity)
        identity["costume_lock"] = detailed[:720]
        cfg["identity_refs"] = identity
        return detailed[:720]
    if existing:
        # Still attach hold-friendly structured copy when missing slots but text is rich.
        has_top_or_bottom = "top=" in existing or "bottom=" in existing
        if characters and cids and not has_top_or_bottom:
            upgraded = costume_lock_for_ids(characters, cids)
            if upgraded and _has_clothing_slots(upgraded):
                cfg["costume_lock"] = upgraded[:720]
                return upgraded[:720]
        return existing[:720]
    if detailed:
        cfg["costume_lock"] = detailed[:720]
        return detailed[:720]
    return ""
