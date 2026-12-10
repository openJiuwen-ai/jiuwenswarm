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
        if not (isinstance(clause, str) and clause and clause in source and
                isinstance(value, str) and value and value in clause):
            continue
        first, last = row.get("first_shot"), row.get("last_shot")
        if any(n is not None and (type(n) is not int or n < 1) for n in (first, last)):
            continue
        if first and last and first > last:
            continue
        fact = {k: row[k] for k in ("property", "subject", "value", "clause", "giver", "recipient", "garment_slot", "replaces_slot")
                if isinstance(row.get(k), str)}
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
        selected[key] = fact
    for fact in list(selected.values()):
        if fact.get("property") == "wardrobe" and fact.get("replaces_slot") != fact.get("garment_slot"):
            selected.pop(("wardrobe", fact.get("subject"), fact.get("replaces_slot")), None)
    return list(selected.values())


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
