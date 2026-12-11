# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Keep literal, scoped user requirements separate from authored story expansion."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any


EXTRACTION_RULE = (
    "Before inventing details, extract source_requirements from the original user message. "
    "Each has clause (verbatim), property (wardrobe, identity, action, speech, audio, place, "
    "blocking, visibility, style, duration, or topology), subject (exact name), value (verbatim "
    "words from the clause), first_shot and last_shot (one-based inclusive, null for unbounded). "
    "For wardrobe add garment_slot (top, outerwear, bottom, footwear, accessory or outfit) "
    "and replaces_slot only if the original says the new piece replaces another piece; "
    "for handoffs add giver and recipient. Preserve negation and qualifiers. Use film-wide "
    "scope for defaults, one-shot scope for temporary changes, open-ended only when requested. "
    "Use reference_set for a shot-specific selection of character cards, with members (exact cast names). "
    "Record a literal cast_material fact (subject cast, or the character name) for physical materials. "
    "An extra or optional reference is not a complete set. Use partial_visibility for a named subject "
    "whose specified body part alone enters frame. Keep cast material separate from room material. "
    "Use wardrobe_relation for a statement that only explains which earlier garment a change overrides. "
    "Capture the actual new garment as wardrobe, with its exact hue and shot scope. "
    "Do not infer requirements or use the generated brief as a source."
)
REVIEW_RULE = (
    "Independently compare each fact's actor, recipient, value, scope and negations with its "
    "original user clause. Correct the draft if possession reverses, an earlier invented beat "
    "undoes the transfer, a wardrobe edit leaks into a later shot, a reverse camera view changes "
    "the setting, or dialogue moves to another speaker. Keep intentional repeated lines."
)


def source_record(source: str, proposed: Any) -> dict:
    facts = []
    for row in proposed if isinstance(proposed, list) else ():
        if not isinstance(row, dict):
            continue
        clause, value = row.get("clause"), row.get("value")
        if not (isinstance(clause, str) and clause and clause in source and isinstance(value, str) and value):
            continue
        literal = re.search(re.escape(value), clause, re.I)
        if literal:
            value = literal.group()
        elif row.get("property") == "visibility" and (
            set(re.findall(r"\w+", value.casefold())) <= set(re.findall(r"\w+", clause.casefold()))
        ):
            # Use the complete original instruction, including negations and word order.
            value = clause
        else:
            continue
        first, last = row.get("first_shot"), row.get("last_shot")
        if any(n is not None and (type(n) is not int or n < 1) for n in (first, last)):
            continue
        if first and last and first > last:
            continue
        fact = {k: row[k] for k in ("property", "subject", "value", "clause", "giver", "recipient", "garment_slot", "replaces_slot")
                if isinstance(row.get(k), str)}
        fact["value"] = value
        if fact.get("property") == "reference_set":
            members = row.get("members")
            if not isinstance(members, list) or not all(
                isinstance(name, str) and name.strip() and name.casefold() in clause.casefold() for name in members
            ):
                continue
            if not members and not re.search(r"\bno (?:character|cast) (?:cards?|sheets?)\b|不使用角色", clause, re.I):
                continue
            fact["members"] = list(dict.fromkeys(members))
        if not fact.get("property"):
            continue
        if fact.get("giver") and fact.get("recipient"):
            # An exact citation alone would also fit a reversed extraction.
            names = [fact["giver"], fact["recipient"]]
            if any(name.casefold() not in clause.casefold() for name in names):
                continue
            people = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
            active = re.search(rf"\b({people})\s+(?:hands?|gives?|passes?)\s+(?:[^.!?;]*?\s+to\s+)?({people})\b",
                               clause, re.I)
            passive = re.search(rf"\b({people})\s+(?:is|was)\s+(?:handed|given|passed)\b[^.!?;]*?\bby\s+({people})\b",
                                clause, re.I)
            if active or passive:
                giver, recipient = active.groups() if active else reversed(passive.groups())
                fact.update(giver=giver, recipient=recipient)
        fact.update(first_shot=first, last_shot=last)
        if fact not in facts:
            facts.append(fact)
    return {"revision": hashlib.sha256(source.encode()).hexdigest(), "source": source, "facts": facts}


def shot_facts(record: dict, shot: int) -> list[dict]:
    """Resolve scoped properties while preserving independent actions and utterances."""
    selected: dict[tuple, dict] = {}
    for index, fact in enumerate(record.get("facts") or []):
        lo, hi = fact.get("first_shot"), fact.get("last_shot")
        if (lo and shot < lo) or (hi and shot > hi):
            continue
        prop = fact["property"]
        key = (prop, fact.get("subject"), fact.get("garment_slot", "outfit")) if prop == "wardrobe" else (index,)
        prev = selected.get(key)
        if prev and (bool(prev.get("first_shot") or prev.get("last_shot")), prev.get("first_shot") or 0) > (
            bool(lo or hi), lo or 0
        ):
            continue
        if (prev and prop == "wardrobe" and prev.get("first_shot") == lo
                and prev.get("last_shot") == hi and prev.get("message_index") == fact.get("message_index")
                and prev.get("clause") != fact.get("clause")
                and re.search(r"\b(?:override[sd]?|replace[sd]?|instead of)\b|替代|覆盖", fact["value"], re.I)):
            # The replacement relationship supplements the concrete garment already cited.
            # Keep a concrete new garment when the later clause actually names one.
            if re.match(r"(?:one[- ]shot\s+)?(?:sleeve|outfit|wardrobe|it|this)\s+(?:overrides?|replaces?)\b",
                        fact["value"], re.I):
                continue
        selected[key] = fact
    for fact in list(selected.values()):
        if fact.get("property") == "wardrobe" and fact.get("replaces_slot") != fact.get("garment_slot"):
            selected.pop(("wardrobe", fact.get("subject"), fact.get("replaces_slot")), None)
    return list(selected.values())


def source_cast_contract(analysis: dict, shot: int) -> tuple[list[str] | None, set[str]]:
    """Resolve a shot's requested character sheets separately from its partially visible cast."""
    record = analysis.get("source_requirements") or {}
    people = {str(c.get("name") or "").casefold(): c["id"] for c in analysis.get("characters") or []
              if isinstance(c, dict) and c.get("name") and c.get("id")}
    facts = shot_facts(record, shot)
    selected = None
    partial = set()
    for fact in facts:
        cid = people.get(str(fact.get("subject") or "").casefold())
        if cid and fact.get("property") == "partial_visibility":
            partial.add(cid)
        if fact.get("property") == "reference_set" and isinstance(fact.get("members"), list):
            names = [name.casefold() for name in fact["members"]]
            if all(name in people for name in names):
                selected = [people[name] for name in names]

    # Existing projects predate reference_set. Read self-contained shot-local lists only.
    numbers = "one two three four five six seven eight nine ten".split()
    number = rf"(?:{shot}|{numbers[shot-1]})" if 1 <= shot <= len(numbers) else str(shot)
    for clause in re.split(r"[.!?;。！？；\n]", str(record.get("source") or "")):
        order_words = "first second third fourth fifth sixth seventh eighth ninth tenth".split()
        ordinal = order_words[shot-1] if 1 <= shot <= len(order_words) else str(shot)
        command = r"\b(?:use|attach|connect)\s+(?:only\s+)?"
        match = re.search(command + rf"([^;.!?]+?)\s+(?:in|for|to)\s+shot\s+{number}\b", clause, re.I)
        if not match:
            match = re.search(rf"(?:for|in) (?:the )?(?:{ordinal} shot|shot {number})\s*[,：:]?\s*"
                              + command + r"(.+)", clause, re.I)
        if selected is not None or not match:
            continue
        items = match[1]
        if (not re.search(r"\b(?:cards?|sheets?|plates?)\b", items, re.I)
                or re.search(r"\b(?:also|additional|including|except|alongside|every|all)\b", items, re.I)):
            continue
        chosen = []
        for name, cid in people.items():
            mention = re.search(rf"(?<!\w){re.escape(name)}(?!\w)", items, re.I)
            if mention:
                chosen.append((mention.start(), cid))
        if chosen:
            selected = [cid for _, cid in sorted(chosen)]

    # Legacy records express partial visibility as two facts: outside, and a visible body part.
    outside, visible_part = set(), set()
    for f in facts:
        cid = people.get(str(f.get("subject") or "").casefold())
        if not cid:
            continue
        if f["property"] in {"visibility", "blocking"} and re.search(
            r"\b(?:offscreen|off.screen|outside (?:the )?(?:frame|doorway))\b|画外|门外", f["value"], re.I
        ):
            outside.add(cid)
        if re.search(r"\b(?:forearm|sleeve|hand|arm)\b.{0,35}\bvisible\b|可见.{0,12}(?:手|前臂)|前臂.{0,12}入画",
                     f.get("clause", ""), re.I):
            visible_part.add(cid)
    return selected, partial | (outside & visible_part)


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
        elif f.get("property") == "blocking":
            # Older ensemble briefs put the cast's material inside a headcount instruction.
            match = re.search(
                r"\b(?:exactly\s+)?\d+\s+(?:(?:distinct|adult|individual)\s+)*"
                r"(wooden|clay|porcelain|metal|paper|plush)\s+(?:clockmakers|people|characters|figures|puppets|toys|robots)\b",
                f["value"], re.I,
            )
            if match:
                materials.append(match[1])
    return list(dict.fromkeys(materials))


def shot_wardrobe(name: str, cfg: dict, graph: dict | None) -> str:
    analysis = ((graph or {}).get("metadata") or {}).get("script_analysis") or {}
    record = analysis.get("source_requirements") or {}
    try:
        index = int(cfg.get("clip_index") or 1)
    except (TypeError, ValueError):
        return ""
    return ", ".join(dict.fromkeys(
        fact["value"] for fact in shot_facts(record, index)
        if fact.get("property") == "wardrobe" and fact.get("subject", "").casefold() == name.casefold()
    ))


async def reconcile_source_analysis(source: str, analysis: dict) -> None:
    """Independently review the extraction against the literal request before brief authoring."""
    from ..orchestration import _model_json_object

    cast = analysis.get("characters") or []
    proposal = analysis.get("source_requirements") or {}
    system = EXTRACTION_RULE + REVIEW_RULE + (
        " Return JSON {source_requirements: [...], cast_repairs: [...]} with all effective explicit facts. "
        "Source messages are chronological. New user edits supersede old values only in their stated scope. "
        "Each clause must be copied exactly from a single original message, each value literally from its clause. "
        "When a generated cast description contradicts a fact, repair only those fields. Each repair contains "
        "id, source_clause and corrected fields from description, clothing_parts, identity_attrs, costume_lock. "
        "Keep literal garment/color words even when the surrounding text is translated. "
        "Never put shot-specific changes in the default character sheet."
        " Also return non_actor_ids for any cast entries that merely represent an existing actor's "
        "coat, body part or alternative costume. Preserve actual people, groups, and intentional non-human actors."
    )
    messages = [*analysis.pop("_prior_source_messages", []), source]
    payload = {"messages": messages, "proposed": proposal.get("facts") or [], "cast": cast}
    record = source_record("\n".join(messages), [])
    accepted: list[dict] = []
    for attempt in range(2):
        review = await _model_json_object(phase="source fidelity", system=system,
                                          prompt=json.dumps(payload, ensure_ascii=False), max_tokens=12000)
        rows = (review or {}).get("source_requirements")
        if isinstance(rows, list):
            record = source_record("\n".join(messages), rows)
            invalid = [row for row in rows if not source_record("\n".join(messages), [row])["facts"]]
            for fact in record["facts"]:
                indices = [i for i, msg in enumerate(messages) if fact["clause"] in msg]
                if not indices:
                    invalid.append(fact)
                else:
                    fact["message_index"] = indices[-1]
            # A retry may return just its corrections. Retain other previously verified clauses.
            fields = ("message_index", "clause", "property", "subject", "garment_slot", "first_shot", "last_shot")
            reviewed = [f for f in record["facts"] if "message_index" in f]
            revised = {tuple(f.get(k) for k in fields) for f in reviewed}
            accepted = [f for f in accepted if tuple(f.get(k) for k in fields) not in revised]
            accepted.extend(reviewed)
            if not invalid:
                break
            payload["invalid_rows_to_correct"] = invalid
        if attempt:
            # Retain the original messages, and keep unverifiable inferences
            # out of the locks. The independent brief/storyboard review still
            # reads the originals. An optional inferred camera detail must
            # never prevent building an otherwise well-specified film.
            record["unresolved"] = payload.get("invalid_rows_to_correct") or ["unreadable source review"]
            record["facts"] = [f for f in record["facts"] if "message_index" in f]
    record["facts"] = accepted
    review = review or {}
    record["messages"] = messages
    non_actors = {str(cid) for cid in (review.get("non_actor_ids") or [])}
    cast = [ch for ch in cast if str(ch.get("id")) not in non_actors]
    analysis["characters"] = cast
    record["cast_ids"] = [ch["id"] for ch in cast if ch.get("id")]
    analysis["source_requirements"] = record
    by_id = {ch.get("id"): ch for ch in cast if isinstance(ch, dict)}
    for patch in review.get("cast_repairs") or []:
        if not isinstance(patch, dict):
            continue
        char = by_id.get(patch.get("id"))
        clause = patch.get("source_clause")
        if not char or not isinstance(clause, str) or not clause or not any(clause in msg for msg in messages):
            continue
        for key in ("description", "costume_lock"):
            if isinstance(patch.get(key), str):
                char[key] = patch[key]
        for key in ("identity_attrs", "clothing_parts"):
            if isinstance(patch.get(key), dict):
                char[key] = {**(char.get(key) or {}), **patch[key]}
    # Freeze the reviewed solo-sheet wardrobe before any storyboard can add a one-shot costume.
    record["sheet_wardrobes"] = {ch["id"]: dict(ch["clothing_parts"]) for ch in cast
                                 if ch.get("id") and isinstance(ch.get("clothing_parts"), dict) and ch["clothing_parts"]}
