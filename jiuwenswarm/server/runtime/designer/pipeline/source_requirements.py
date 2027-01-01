# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Keep literal, scoped user requirements separate from authored story expansion."""

from __future__ import annotations

import hashlib
from typing import Any


EXTRACTION_RULE = (
    "Before inventing details, extract source_requirements from the original user message. "
    "Each has clause (verbatim), property (wardrobe, identity, action, speech, audio, place, "
    "blocking, visibility, style, duration, or topology), subject (exact name), value (verbatim "
    "words from the clause), first_shot and last_shot (one-based inclusive, null for unbounded). "
    "Use wardrobe only for a concrete garment on a named cast member. Tag instructions to keep "
    "clothes unchanged as wardrobe_relation, never as the garment or a change. "
    "For wardrobe add garment_slot (top, outerwear, bottom, footwear, accessories or outfit) "
    "and replaces_slot only if the original says the new piece replaces another piece; "
    "for scene-specific blocking add setting_id matching the scene ID. For handoffs add giver and recipient. "
    "Cite the subject in wardrobe and partial_visibility clauses, extending the quote if necessary. "
    "Preserve negation and qualifiers. Do not emit denied attributes as positive facts. Use film-wide "
    "scope for defaults, one-shot scope for temporary changes, open-ended only when requested. "
    "Use reference_set for a shot-specific selection of character cards, with members (exact cast names). "
    "Record a literal cast_material fact (subject cast, or the character name) for physical materials. "
    "Use reference_exclusion with members for explicitly prohibited cards. Never put a negation "
    "in reference_set. Keep requested reference order independent of screen order. "
    "Mark the original character-sheet garment baseline=true even if only worn in one shot. "
    "Provide prop_id for facts about individual movable objects. "
    "An extra or optional reference is not a complete set. Use partial_visibility for a named subject "
    "whose specified body part alone enters frame. Keep cast material separate from room material. "
    "Cite each garment separately, excluding any underlayer from its value. Use wardrobe_relation "
    "for references to earlier outfits, not a new baseline. Only changes replace a definition. "
    "Capture the actual new garment as wardrobe, with its exact hue and shot scope. "
    "Keep film-wide identity and clothing on the original cast entries. For a translated display name, "
    "include source_name on that character with the original spelling. Keep costume changes on the shot. "
    "A sleeve, hand or alternate outfit belongs to its character ID. Keep independent nonhuman actors. "
    "Do not infer requirements or use the generated brief as a source."
)
AUTHORING_RULE = (
    " Keep each source clause's actor, recipient, scope and negations. Preserve the direction "
    "of transfers, shot-specific wardrobe, place across camera changes, speaker assignments "
    "and intentionally repeated lines. Copy each supplied character wardrobe verbatim in its original "
    "language. Do not repeat appearance or costume in camera, position or action prose. "
    "Use cast_states for shot changes. Keep wardrobe slots distinct from visible body regions."
)


def cast_name_index(analysis: dict) -> dict[str, str]:
    """Resolve only unambiguous cast names; reviewed source spellings survive localization."""
    candidates: dict[str, set[str]] = {}
    bindings = (analysis.get("source_requirements") or {}).get("cast_bindings") or {}
    for ch in analysis.get("characters") or []:
        if not isinstance(ch, dict) or not ch.get("id"):
            continue
        cid = str(ch["id"])
        for name in [cid, ch.get("name"), *(ch.get("aliases") or []), *bindings.get(cid, [])]:
            if isinstance(name, str) and name.strip():
                candidates.setdefault(name.strip().casefold(), set()).add(cid)
    return {name: next(iter(ids)) for name, ids in candidates.items() if len(ids) == 1}


def cast_aliases(analysis: dict, names: set[str]) -> set[str]:
    index = cast_name_index(analysis)
    ids = {index[name] for name in names if name in index}
    return names | {name for name, cid in index.items() if cid in ids}


def _mentions_name(text: str, name: str) -> bool:
    """Match complete labels, including names adjacent to unspaced East Asian text."""
    if not name:
        return False

    def boundary(ch: str) -> bool:
        from unicodedata import name

        return (ch.isalnum() or ch == "_") and not name(ch, "").startswith(("CJK", "HIRAGANA", "KATAKANA"))

    folded = text.casefold()
    label = name.casefold()
    return any(
        (not i or not boundary(label[0]) or not boundary(folded[i - 1]))
        and (i + len(label) == len(folded) or not boundary(label[-1]) or not boundary(folded[i + len(label)]))
        for i in range(len(folded)) if folded.startswith(label, i)
    )


def source_record(source: str, proposed: Any, *, people: dict[str, str] | None = None,
                  track_unresolved: bool = False) -> dict:
    facts, rejected = [], []
    for row in proposed if isinstance(proposed, list) else ():
        if track_unresolved:
            rejected.append(row)
        if not isinstance(row, dict):
            continue
        clause, value = row.get("clause"), row.get("value")
        prop = row.get("property")
        if not isinstance(prop, str) or not prop.strip():
            continue
        if not isinstance(clause, str) or not clause.strip() or clause not in source:
            continue
        if prop in {"wardrobe", "partial_visibility"} and not _mentions_name(clause, str(row.get("subject") or "")):
            continue
        if row.get("negated") is True and prop != "reference_exclusion":
            continue
        members = None
        if prop in {"reference_set", "reference_exclusion"}:
            members = row.get("members")
            if not isinstance(members, list) or any(
                not isinstance(n, str) or not n.strip() or not _mentions_name(clause, n) for n in members
            ):
                continue
            value = clause
        if not isinstance(value, str) or not value.strip():
            continue
        if value not in clause:
            pos = clause.casefold().find(value.casefold())
            if pos < 0 or clause[pos:pos + len(value)].casefold() != value.casefold():
                continue
            value = clause[pos:pos + len(value)]
        if any(row.get(k) and not _mentions_name(clause, str(row[k])) for k in ("giver", "recipient")):
            continue
        first, last = row.get("first_shot"), row.get("last_shot")
        if any(n is not None and (type(n) is not int or n < 1) for n in (first, last)):
            continue
        if first and last and first > last:
            continue
        fact = {k: row[k] for k in ("property", "subject", "value", "clause", "giver", "recipient", "garment_slot", "replaces_slot", "setting_id", "prop_id")
                if isinstance(row.get(k), str)}
        fact.update(value=value, clause=clause)
        for key in ("garment_slot", "replaces_slot"):
            if fact.get(key) == "accessory":
                fact[key] = "accessories"
        if members is not None:
            fact["members"] = members
        if prop == "wardrobe" and row.get("baseline") is True:
            fact["baseline"] = True
        fact.update(first_shot=first, last_shot=last)
        if fact not in facts:
            facts.append(fact)
        if track_unresolved:
            rejected.pop()
    record = {"revision": hashlib.sha256(source.encode()).hexdigest(), "source": source, "facts": facts}
    if rejected:
        record["unresolved"] = rejected
    if people:
        _bind_cast_ids(facts, people)
    return record


def _bind_cast_ids(facts: list[dict], people: dict[str, str]) -> None:
    for fact in facts:
        for role in ("subject", "giver", "recipient"):
            cid = people.get(fact.get(role, "").casefold())
            if cid:
                fact.setdefault(role + "_id", cid)
        if (fact.get("property") in {"reference_set", "reference_exclusion"} and isinstance(fact.get("members"), list)
                and all(isinstance(n, str) and n.casefold() in people for n in fact["members"])):
            fact.setdefault("member_ids", [people[n.casefold()] for n in fact["members"]])


def apply_sheet_wardrobes(analysis: dict) -> None:
    """Use one baseline per character and slot before briefing or constructing nodes."""
    from jiuwenswarm.server.runtime.designer.pipeline.clothing_lock import enrich_character_clothing

    record = analysis.get("source_requirements") or {}
    sheets = record.setdefault("sheet_wardrobes", {})
    by_id = {ch["id"]: ch for ch in analysis.get("characters") or [] if isinstance(ch, dict) and ch.get("id")}
    for cid, ch in by_id.items():
        if ch.get("clothing_parts"):
            sheets.setdefault(cid, dict(ch["clothing_parts"]))
    defined = set()
    for fact in record.get("facts") or []:
        cid, slot = fact.get("subject_id"), fact.get("garment_slot")
        if fact.get("property") != "wardrobe" or cid not in by_id or not slot or fact.get("setting_id"):
            continue
        if (fact.get("first_shot") or fact.get("last_shot")) and not fact.get("baseline"):
            continue
        key = (cid, slot, fact.get("message_index", 0))
        if key in defined and not fact.get("replaces_slot"):
            continue
        defined.add(key)
        if fact.get("replaces_slot"):
            sheets.setdefault(cid, {}).pop(fact["replaces_slot"], None)
        parts = sheets.setdefault(cid, {})
        value = fact["value"]
        # Split a multi-layer citation only when both exact spans are already known.
        item = parts.get(slot)
        if (item and item in value and any(other != slot and layer and layer in value and layer not in item
                                           for other, layer in parts.items())):
            value = item
        parts[slot] = value
    for cid, ch in by_id.items():
        if sheets.get(cid):
            ch["clothing_parts"] = dict(sheets[cid])
            enrich_character_clothing(ch)


def initialize_source_record(source: str, analysis: dict, rows: Any) -> None:
    """Bind the facts and cast returned by the original analysis in one pass."""
    people = cast_name_index(analysis)
    record = source_record(source, rows, people=people)
    record["extraction"] = "cited" if record["facts"] else "source_only"
    cast = analysis.get("characters") or []
    record["messages"] = [source]
    record["cast_ids"] = [ch["id"] for ch in cast if ch.get("id")]
    record["cast_bindings"] = {ch["id"]: list(ch["aliases"]) for ch in cast if ch.get("id") and ch.get("aliases")}
    analysis["source_requirements"] = record
    apply_sheet_wardrobes(analysis)


def resolved_source_record(analysis: dict) -> dict:
    """Recover cited facts from older graphs. Unmatched proposals are never generation prerequisites."""
    record = analysis.get("source_requirements") or {}
    unresolved = record.get("unresolved") or []
    if not unresolved:
        return record
    messages = record.get("messages") or [record.get("source", "")]
    people = cast_name_index(analysis)
    recovered = []
    for row in unresolved:
        if isinstance(row, dict) and isinstance(row.get("unbound_character"), str) and row["unbound_character"].casefold() in people:
            continue
        for index in reversed(range(len(messages))):
            facts = source_record(messages[index], [row], people=people)["facts"]
            if facts:
                fact = facts[0]
                fact["message_index"] = index
                recovered.append(fact)
                break
    _bind_cast_ids(recovered, people)
    facts = [dict(f) for f in record.get("facts") or [] if isinstance(f, dict)]
    _bind_cast_ids(facts, people)
    for fact in recovered:
        if fact not in facts:
            facts.append(fact)
    # Resolve older messages before newer edits in the same shot and garment slot.
    facts.sort(key=lambda fact: fact.get("message_index", 0))
    record = {**record, "facts": facts, "unresolved": []}
    analysis["source_requirements"] = record
    return record


def shot_facts(record: dict, shot: int) -> list[dict]:
    """Resolve scoped properties while preserving independent actions and utterances."""
    selected: dict[tuple, dict] = {}
    for index, fact in enumerate(record.get("facts") or []):
        lo, hi = fact.get("first_shot"), fact.get("last_shot")
        if (lo and shot < lo) or (hi and shot > hi):
            continue
        prop = fact["property"]
        subject = fact.get("subject_id") or fact.get("subject")
        key = (prop, subject, fact.get("garment_slot", "outfit")) if prop == "wardrobe" else (index,)
        prev = selected.get(key)
        if prev and (bool(prev.get("first_shot") or prev.get("last_shot") or prev.get("setting_id")), prev.get("first_shot") or 0) > (
            bool(lo or hi or fact.get("setting_id")), lo or 0
        ):
            continue
        if prev and (prev.get("baseline") or prev.get("replaces_slot")) and not fact.get("replaces_slot") and (
            prev.get("first_shot"), prev.get("last_shot"), prev.get("message_index"), prev.get("setting_id")
        ) == (lo, hi, fact.get("message_index"), fact.get("setting_id")):
            continue
        if prop == "wardrobe" and fact.get("baseline"):
            value = record.get("sheet_wardrobes", {}).get(subject, {}).get(fact.get("garment_slot"))
            if value:
                fact = {**fact, "value": value}
        selected[key] = fact
    for fact in list(selected.values()):
        if fact.get("property") == "wardrobe" and fact.get("replaces_slot") != fact.get("garment_slot"):
            selected.pop(("wardrobe", fact.get("subject_id") or fact.get("subject"), fact.get("replaces_slot")), None)
    return list(selected.values())


def _scene_record(analysis: dict, index: int, cfg: dict) -> dict:
    """Apply explicit setting restrictions before choosing garment slots."""
    record = resolved_source_record(analysis)
    rows = {int(row.get("clip_index") or pos): row for pos, row in enumerate(analysis.get("clips") or [], 1)
            if isinstance(row, dict)}
    setting = cfg.get("setting_id") or rows.get(index, {}).get("setting_id")
    if not setting:
        return record

    def in_scene(fact: dict) -> bool:
        if fact.get("setting_id"):
            return fact["setting_id"] == setting
        # Older extracts expressed a recurring seat as a continuous shot range.
        # Only anchor blocking when both ends identify the same physical set.
        lo, hi = fact.get("first_shot"), fact.get("last_shot")
        if fact.get("property") == "blocking" and lo and hi and lo < index < hi:
            first = rows.get(lo, {}).get("setting_id")
            if first and first == rows.get(hi, {}).get("setting_id"):
                return first == setting
        return True

    return {**record, "facts": [fact for fact in record.get("facts") or [] if in_scene(fact)]}


def _partial_entrances(shot: dict) -> set[str]:
    from jiuwenswarm.server.runtime.designer.pipeline.storyboard_clip_state import visible_region

    outside = set(shot.get("offscreen") or [])
    partial = set()
    states = shot.get("cast_states") or {}
    numbered = any(isinstance(s, dict) and s.get("mark_index") for s in states.values())
    for cid, state in states.items():
        if not isinstance(state, dict):
            continue
        # A visible limb can be tagged on_screen by the planner. The explicit
        # body-region limits take precedence over that coarse presence flag.
        limited = (numbered and state.get("excluded_parts") and state.get("visible_identity_attributes") == []
                   and not state.get("mark_index"))
        if state.get("presence") == "partial" or (
            visible_region(state.get("visible_parts"))
            and (cid in outside or state.get("presence") == "offscreen" or limited)
        ):
            partial.add(cid)
    return partial


def pictured_ids(people: dict[str, str], cfg: dict) -> set[str] | None:
    from jiuwenswarm.server.runtime.designer.pipeline.clip_story_state import on_screen_ids, partial_cast_ids

    if "on_screen" not in cfg and "character_ids" not in cfg and not (cfg.get("occupancy") or {}).get("must_appear"):
        return None
    ids = on_screen_ids(cfg) + partial_cast_ids(cfg)
    ids.extend(_partial_entrances(cfg))
    return {people.get(token.casefold(), token) for token in ids}


def delivery_facts(analysis: dict, index: int, cfg: dict) -> list[dict]:
    """Filter visual facts, preserving deliberate exclusions, dialogue and partial appearances."""
    facts = shot_facts(_scene_record(analysis, index, cfg), index)
    people = cast_name_index(analysis)
    pictured = pictured_ids(people, cfg)
    from jiuwenswarm.server.runtime.designer.pipeline.scene_scope import absent_props, active_prop_ids, prop_targets

    absent = absent_props(cfg)
    if pictured is not None:
        for fact in facts:
            if fact["property"] == "partial_visibility":
                cid = fact.get("subject_id") or people.get(fact.get("subject", "").casefold())
                if cid:
                    pictured.add(cid)

    catalog = [p for p in analysis.get("movable_props") or [] if isinstance(p, dict) and p.get("id")]
    present = {p["id"] for p in catalog} - absent
    if catalog and pictured is not None:
        present = active_prop_ids(cfg, people, pictured)
    limited = {people.get(token.casefold(), token) for token in (cfg.get("occupancy") or {}).get("partial") or []
               if isinstance(token, str)}
    limited.update(cid for cid, state in (cfg.get("cast_states") or {}).items()
                   if isinstance(state, dict) and state.get("visible_parts") and state.get("excluded_parts"))
    limited.update(f.get("subject_id") or people.get(f.get("subject", "").casefold())
                   for f in facts if f.get("property") == "partial_visibility")
    scoped = []
    for fact in facts:
        # A film-wide object instruction can be tagged as an action ("keep it
        # closed"). Scope it by its subject without losing authored exclusions,
        # actor actions or an explicit shot-local transfer.
        inventory_action = (fact["property"] == "action" and not fact.get("subject_id")
                            and not fact.get("first_shot") and not fact.get("last_shot")
                            and str(fact.get("subject") or "").casefold() not in people)
        if catalog and (inventory_action or fact["property"] in {"topology", "prop", "object"}):
            targets = prop_targets(fact, catalog)
            if targets and targets.isdisjoint(present):
                continue
        cid = fact.get("subject_id") or people.get(fact.get("subject", "").casefold())
        if cid and cid in limited and fact["property"] == "wardrobe":
            state = (cfg.get("cast_states") or {}).get(cid)
            slots = state.get("visible_slots") if isinstance(state, dict) else None
            if isinstance(slots, list) and fact.get("garment_slot", "outfit") not in slots:
                continue
        if fact["property"] == "cast_material" and not cid and fact.get("subject", "").casefold() != "cast":
            continue
        if pictured is not None and cid and cid not in pictured and fact["property"] in {
            "blocking", "wardrobe", "identity", "cast_material",
        }:
            continue
        scoped.append(fact)
    return scoped


def source_cast_contract(analysis: dict, shot: int, *, shot_config: dict | None = None, require_bound: bool = False) -> tuple[list[str] | None, set[str]]:
    """Resolve a shot's requested character sheets separately from its partially visible cast."""
    record = _scene_record(analysis, shot, shot_config or {})
    people = cast_name_index(analysis)
    facts = shot_facts(record, shot)
    selected = None
    excluded = set()
    from jiuwenswarm.server.runtime.designer.pipeline.clip_story_state import partial_cast_ids, on_screen_ids

    partial = {people.get(token.casefold(), token) for token in partial_cast_ids(shot_config)}
    partial.update(_partial_entrances(shot_config or {}))
    for fact in facts:
        named_id = people.get(str(fact.get("subject") or "").casefold())
        cid = fact.get("subject_id") or named_id
        if fact.get("property") == "partial_visibility":
            if require_bound and named_id and named_id != cid:
                raise ValueError(f"Conflicting cast binding for partially visible character: {fact.get('subject')}.")
            if cid in people.values():
                partial.add(cid)
            elif require_bound:
                raise ValueError(f"Unresolved partially visible character: {fact.get('subject')}.")
        if fact.get("property") in {"reference_set", "reference_exclusion"} and isinstance(fact.get("members"), list):
            previous = selected
            names = [name.casefold() for name in fact["members"]]
            bound = fact.get("member_ids")
            if isinstance(bound, list) and len(bound) == len(names) and all(cid in people.values() for cid in bound):
                if require_bound and any(name in people and people[name] != cid for name, cid in zip(names, bound)):
                    raise ValueError("Conflicting cast bindings for the required character cards.")
                selected = list(dict.fromkeys(bound))
            elif all(name in people for name in names):
                selected = list(dict.fromkeys(people[name] for name in names))
            elif require_bound:
                raise ValueError("Unresolved required character card: " + ", ".join(n for n in names if n not in people))

            else:
                continue
            if fact["property"] == "reference_exclusion":
                excluded.update(selected)
                selected = previous
    if excluded:
        if selected is None:
            selected = list(dict.fromkeys([*on_screen_ids(shot_config), *sorted(partial)]))
        selected = [cid for cid in selected if cid not in excluded]
    return selected, partial


def sheet_materials(record: dict, names: set[str], first_appearance: int | None = None) -> list[str]:
    """Use film defaults or the actor's first appearance for its baseline sheet."""
    materials = []
    for f in record.get("facts") or []:
        first, last = f.get("first_shot"), f.get("last_shot")
        if (first or last) and (first_appearance is None or (first and first_appearance < first)
                                or (last and first_appearance > last)):
            continue
        if f.get("property") == "cast_material" and f.get("subject", "").casefold() in names | {"cast"}:
            materials.append(f["value"])
    return list(dict.fromkeys(materials))


def shot_overrides(analysis: dict, cfg: dict) -> dict[str, str]:
    """Resolve exceptions by cast ID across translations, before image packing."""
    index = int(cfg.get("clip_index") or 1)
    people = cast_name_index(analysis)
    scoped = {}
    pictured = pictured_ids(people, cfg)
    rows = analysis.get("clips") or []
    appearances = {}
    for pos, row in enumerate(rows, 1):
        if isinstance(row, dict):
            for cid in pictured_ids(people, row) or ():
                appearances.setdefault(cid, []).append(int(row.get("clip_index") or pos))
    for fact in delivery_facts(analysis, index, cfg):
        if fact["property"] != "wardrobe" or fact.get("baseline") or not (fact.get("first_shot") or fact.get("last_shot") or fact.get("setting_id")):
            continue
        subject = str(fact.get("subject") or "").casefold()
        cid = fact.get("subject_id") or people.get(subject)
        if not cid or cid not in people.values():
            continue
        lo, hi = fact.get("first_shot") or 1, fact.get("last_shot") or len(rows)
        if rows and lo < hi and not fact.get("replaces_slot") and not fact.get("setting_id"):
            seen = appearances.get(cid)
            if seen and lo <= min(seen) and hi >= max(seen):
                # A default across all appearances is still used by shot_wardrobe.
                continue
        if cid:
            scoped.setdefault(cid, []).append(fact["value"])
    for cid, state in (cfg.get("cast_states") or {}).items():
        if not isinstance(state, dict) or (pictured is not None and cid not in pictured):
            continue
        if state.get("visible_slots") == [] and (state.get("visible_parts") or cid in ((cfg.get("occupancy") or {}).get("partial") or [])):
            continue
        value = state.get("wardrobe_override")
        if cid in people.values() and isinstance(value, str) and value.strip():
            scoped.setdefault(cid, [value.strip()])
    return {key: ", ".join(dict.fromkeys(values)) for key, values in scoped.items()}


def shot_wardrobe(
    name: str, cfg: dict, graph: dict | None, *, garment_slots: tuple[str, ...] = (),
) -> str:
    analysis = ((graph or {}).get("metadata") or {}).get("script_analysis") or {}
    try:
        index = int(cfg.get("clip_index") or 1)
    except (TypeError, ValueError):
        return ""
    aliases = cast_aliases(analysis, {name.casefold()})
    facts = [fact for fact in delivery_facts(analysis, index, cfg)
             if fact.get("property") == "wardrobe" and (
                 fact.get("subject", "").casefold() in aliases or str(fact.get("subject_id") or "").casefold() in aliases
             )]
    if not any(not f.get("baseline") and (f.get("first_shot") or f.get("last_shot") or f.get("setting_id")) for f in facts):
        for cid, state in (cfg.get("cast_states") or {}).items():
            if cid.casefold() in aliases and isinstance(state, dict):
                override = state.get("wardrobe_override")
                if isinstance(override, str) and override.strip():
                    return override.strip()
    return ", ".join(dict.fromkeys(
        f["value"] for f in facts if not garment_slots or f.get("garment_slot", "outfit") in garment_slots
    ))
