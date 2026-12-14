# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Keep literal, scoped user requirements separate from authored story expansion."""

from __future__ import annotations

import hashlib
import re
from typing import Any


EXTRACTION_RULE = (
    "Before inventing details, extract source_requirements from the original user message. "
    "Each has clause (verbatim), property (wardrobe, identity, action, speech, audio, place, "
    "blocking, visibility, style, duration, or topology), subject (exact name), value (verbatim "
    "words from the clause), first_shot and last_shot (one-based inclusive, null for unbounded). "
    "Use wardrobe only for a concrete garment on a named cast member. Tag instructions to keep "
    "clothes unchanged as wardrobe_relation, never as the garment or a change. "
    "For wardrobe add garment_slot (top, outerwear, bottom, footwear, accessory or outfit) "
    "and replaces_slot only if the original says the new piece replaces another piece; "
    "for scene-specific blocking add setting_id matching the scene ID. For handoffs add giver and recipient. "
    "Preserve negation and qualifiers. Use film-wide "
    "scope for defaults, one-shot scope for temporary changes, open-ended only when requested. "
    "Use reference_set for a shot-specific selection of character cards, with members (exact cast names). "
    "Record a literal cast_material fact (subject cast, or the character name) for physical materials. "
    "An extra or optional reference is not a complete set. Use partial_visibility for a named subject "
    "whose specified body part alone enters frame. Keep cast material separate from room material. "
    "Use wardrobe_relation for a statement that only explains which earlier garment a change overrides. "
    "Capture the actual new garment as wardrobe, with its exact hue and shot scope. "
    "Keep film-wide identity and clothing on the original cast entries. For a translated display name, "
    "include source_name on that character with the original spelling. Keep costume changes on the shot. "
    "A sleeve, hand or alternate outfit belongs to its character ID. Keep independent nonhuman actors. "
    "Do not infer requirements or use the generated brief as a source."
)
REVIEW_RULE = (
    "Independently compare each fact's actor, recipient, value, scope and negations with its "
    "original user clause. Correct the draft if possession reverses, an earlier invented beat "
    "undoes the transfer, a wardrobe edit leaks into a later shot, a reverse camera view changes "
    "the setting, or dialogue moves to another speaker. Keep intentional repeated lines."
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
    """Latin-script names must be whole names; Chinese labels can adjoin other characters."""
    if not name:
        return False
    left = r"(?<![a-z0-9_])" if name[0].isascii() and name[0].isalnum() else ""
    right = r"(?![a-z0-9_])" if name[-1].isascii() and name[-1].isalnum() else ""
    return bool(re.search(left + re.escape(name) + right, text, re.I))


def _recover_clause(source: str, value: str) -> str:
    """Recover a missing citation only when a literal phrase identifies one source sentence."""
    if not value.strip():
        return ""
    sentences = re.findall(r"(?:[^.!?。！？\n]|\.(?=\d))+[.!?。！？]*", source)
    hits = [s.strip() for s in sentences if value.casefold() in s.casefold()]
    return hits[0] if len(hits) == 1 else ""


def _reference_members(clause: str, supplied: Any, people: dict[str, str]) -> list[str] | None:
    """Recover a complete list from a card instruction, preserving its source order."""
    if re.search(r"\b(?:except|excluding|without|also|additional|do not|don't|optional)\b", clause, re.I):
        return None
    if re.search(r"\bno (?:character|cast) (?:cards?|sheets?)\b|不使用角色", clause, re.I):
        return [] if not supplied else None
    names = list(supplied) if isinstance(supplied, list) else []
    if any(not isinstance(n, str) or not n.strip() for n in names):
        return None
    if re.search(r"\bboth (?:character|cast) (?:cards|sheets)\b", clause, re.I):
        cast_ids = list(dict.fromkeys(people.values()))
        if len(cast_ids) == 2:
            if not names:
                return cast_ids
            if len(names) == 2 and {people.get(n.casefold()) for n in names} == set(cast_ids):
                return names
        return None
    explicit_list = re.match(r"(?:use|attach|connect)\s+only\b", clause, re.I) or re.search(
        r"\b(?:attachment|binding|cast) order\b", clause, re.I
    )
    if names and not (explicit_list and people) and all(_mentions_name(clause, n) for n in names):
        mentioned = {cid for alias, cid in people.items() if _mentions_name(clause, alias)}
        if mentioned <= {people.get(n.casefold()) for n in names}:
            return sorted(dict.fromkeys(names), key=lambda n: clause.casefold().find(n.casefold()))
    # Without structured members, accept only an enumerated list of known actors.
    match = re.match(r"(?:use|attach|connect)\s+(?:only\s+)?(.+)", clause.strip(), re.I)
    if not match or not people:
        return None
    items = re.split(r"\b(?:attachment|binding|cast) order\s*[:：]?\s*", match[1], flags=re.I)[-1]
    items = re.sub(r"(?:,\s*followed by|\s+and)\s+(?:the\s+)?(?:(?!\band\b|\bcards?\b)[^,.!?;])+?"
                   r"\bplate\b.*$", "", items, flags=re.I)
    members = []
    for part in re.split(r",\s*(?:and\s+)?|\s+and\s+", items.rstrip(".! "), flags=re.I):
        name = re.sub(r"(?:['’]s)?(?:\s+(?:character\s+)?(?:card|sheet)s?)?$", "", part.strip(), flags=re.I)
        if name.casefold() not in people:
            return None
        members.append(name)
    return members or None


def _shot_place_clause(source: str, clause: str, value: str, row: dict) -> str:
    """Use an adjacent explicit shot heading to ground a place named outside its sentence."""
    shot = row.get("first_shot")
    if type(shot) is not int or shot < 1 or row.get("last_shot") != shot or source.count(clause) != 1:
        return ""
    words = "one two three four five six seven eight nine ten".split()
    number = rf"(?:{shot}|{words[shot-1]})" if shot <= len(words) else str(shot)
    paragraph = source[:source.index(clause)].rstrip().split("\n")[-1]
    if re.fullmatch(rf"Shot\s+{number}\s*[,：:]\s*{re.escape(value)}(?:,\s*[^.!?]+)?[.!?]", paragraph, re.I):
        return paragraph
    return ""


def _handoff_context(source: str, clause: str, row: dict, people: dict[str, str]) -> str:
    """Resolve a pronoun only from an adjacent single-actor action in the same paragraph."""
    giver, recipient = row.get("giver"), row.get("recipient")
    if not all(isinstance(n, str) and n for n in (giver, recipient)) or giver.casefold() == recipient.casefold():
        return clause
    if (_mentions_name(clause, giver) or not re.match(r"(?:she|he|they)\s", clause, re.I)
            or not re.search(rf"\b(?:to|into)\s+{re.escape(recipient)}(?:['’]s|\b)", clause, re.I)
            or source.count(clause) != 1 or giver.casefold() not in people):
        return clause
    prefix = source[:source.index(clause)]
    match = re.search(r"([^.!?。！？\n]+[.!?。！？])[ \t]*$", prefix)
    if match:
        prior = match[1].strip()
        named = {cid for name, cid in people.items() if _mentions_name(prior, name)}
        if named == {people[giver.casefold()]} and re.match(
            rf"(?:(?:then|only|now)\s+)*{re.escape(giver)}(?:['’]s\s+(?:hand|arm|forearm)\b|\s+\w+)", prior, re.I
        ):
            return source[match.start(1):source.index(clause) + len(clause)].lstrip()
    return clause


def source_record(source: str, proposed: Any, *, people: dict[str, str] | None = None,
                  track_unresolved: bool = False) -> dict:
    facts, rejected = [], []
    for row in proposed if isinstance(proposed, list) else ():
        if track_unresolved:
            rejected.append(row)
        if not isinstance(row, dict):
            continue
        clause, value = row.get("clause"), row.get("value")
        if not clause and isinstance(value, str):
            clause = _recover_clause(source, value)
            if clause and row.get("property") == "wardrobe":
                subject = str(row.get("subject") or "")
                segments = [s for s in re.split(r"[,;，；]|\b(?:while|whereas)\b", clause, flags=re.I)
                            if value.casefold() in s.casefold()]
                if (subject and not any(_mentions_name(s, subject) for s in segments)) or re.search(
                    r"\b(?:not|never|without|instead of)\b|不穿|并非", clause, re.I
                ):
                    clause = ""
        if not (isinstance(clause, str) and clause and clause in source and isinstance(value, str) and value):
            continue
        prop = row.get("property")
        if not isinstance(prop, str) or not prop.strip():
            continue
        if prop == "place" and value.casefold() not in clause.casefold():
            clause = _shot_place_clause(source, clause, value, row)
            if not clause:
                continue
        if prop == "handoff":
            clause = _handoff_context(source, clause, row, people or {})
        members = None
        if prop == "reference_set":
            members = _reference_members(clause, row.get("members"), people or {})
            if members is None:
                continue
            value = clause
        literal = re.search(re.escape(value), clause, re.I)
        if literal:
            value = literal.group()
        elif prop in {"visibility", "blocking", "audio"} and (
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
        fact = {k: row[k] for k in ("property", "subject", "value", "clause", "giver", "recipient", "garment_slot", "replaces_slot", "setting_id")
                if isinstance(row.get(k), str)}
        fact.update(value=value, clause=clause)
        if members is not None:
            fact["members"] = members
        if not fact.get("property"):
            continue
        if fact.get("giver") and fact.get("recipient"):
            # An exact citation alone would also fit a reversed extraction.
            names = [fact["giver"], fact["recipient"]]
            if any(not _mentions_name(clause, name) for name in names):
                continue
            participants = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
            active = re.search(rf"\b({participants})\s+(?:hands?|gives?|passes?)\s+(?:[^.!?;]*?\s+to\s+)?({participants})\b",
                               clause, re.I)
            passive = re.search(rf"\b({participants})\s+(?:is|was)\s+(?:handed|given|passed)\b[^.!?;]*?\bby\s+({participants})\b",
                                clause, re.I)
            placement = re.search(rf"\b({participants})\s+(?:places?|puts?|slides?)\b[^.!?;]*?\b(?:into|in|onto)\s+"
                                  rf"({participants})['’]s\s+(?:open\s+)?(?:hand|palm)\b", clause, re.I)
            if active or passive or placement:
                giver, recipient = (active or placement).groups() if active or placement else reversed(passive.groups())
                fact.update(giver=giver, recipient=recipient)
        fact.update(first_shot=first, last_shot=last)
        if fact not in facts:
            facts.append(fact)
        if track_unresolved:
            rejected.pop()
    record = {"revision": hashlib.sha256(source.encode()).hexdigest(), "source": source, "facts": facts}
    if rejected:
        record["unresolved"] = rejected
    return record


def _bind_cast_ids(facts: list[dict], people: dict[str, str]) -> None:
    for fact in facts:
        for role in ("subject", "giver", "recipient"):
            cid = people.get(fact.get(role, "").casefold())
            if cid:
                fact.setdefault(role + "_id", cid)
        if (fact.get("property") == "reference_set" and isinstance(fact.get("members"), list)
                and all(isinstance(n, str) and n.casefold() in people for n in fact["members"])):
            fact.setdefault("member_ids", [people[n.casefold()] for n in fact["members"]])


def _literal_requirements(source: str, people: dict[str, str]) -> list[dict]:
    """Recover only literal, unambiguous shot sections and explicit costume changes."""
    rows = []
    headers = list(re.finditer(r"(?im)^\s*(?:#{1,6}\s*)?(?:shot\s+|镜头\s*)([1-9]\d*)\s*(?:[:：—–-]|$)", source))
    for pos, header in enumerate(headers):
        idx = int(header[1])
        section = source[header.end():headers[pos + 1].start() if pos + 1 < len(headers) else None].strip()
        if not section:
            continue
        scope = {"first_shot": idx, "last_shot": idx}
        rows.append(dict(scope, property="shot_instruction", subject="shot", value=section, clause=section))
        for clause in re.split(r"(?<=[.!?。！？])\s*|\n", section):
            clause = clause.strip()
            names = [name for name in people if _mentions_name(clause, name)]
            if len(names) != 1:
                continue
            name = names[0]
            change = re.search(rf"(?<!\w){re.escape(name)}\s+(?:has\s+)?(?:changed?|changes)\s+into\s+"
                               r"([^.;!?]+?)(?=\s+(?:and|before|while)\s+|[.;!?]|$)", clause, re.I)
            if change and not re.search(r"\b(?:if|never|not|unless|without)\b", clause, re.I):
                rows.append(dict(scope, property="wardrobe", subject=name, value=change[1], clause=clause))
            if re.search(r"\b(?:never (?:enter|appear)|remain\w* (?:completely )?outside the frame)\b", clause, re.I):
                rows.append(dict(scope, property="visibility", subject=name, value=clause, clause=clause))
    return rows


def initialize_source_record(source: str, analysis: dict, rows: Any) -> None:
    """Bind the facts and cast returned by the original analysis in one pass."""
    people = cast_name_index(analysis)
    record = source_record(source, rows, people=people)
    if record["facts"]:
        record["extraction"] = "cited"
    else:
        record = source_record(source, _literal_requirements(source, people), people=people)
        record["extraction"] = "literal" if record["facts"] else "source_only"
    cast = analysis.get("characters") or []
    record["messages"] = [source]
    record["cast_ids"] = [ch["id"] for ch in cast if ch.get("id")]
    record["cast_bindings"] = {ch["id"]: list(ch["aliases"]) for ch in cast if ch.get("id") and ch.get("aliases")}
    record["sheet_wardrobes"] = {ch["id"]: dict(ch["clothing_parts"]) for ch in cast
                                 if ch.get("id") and ch.get("clothing_parts")}
    _bind_cast_ids(record["facts"], people)
    analysis["source_requirements"] = record


def resolved_source_record(analysis: dict) -> dict:
    """Recover cited facts from older graphs. Unmatched proposals are never generation prerequisites."""
    record = analysis.get("source_requirements") or {}
    if record.get("source") and not record.get("extraction") and not record.get("facts") and not record.get("unresolved"):
        people = cast_name_index(analysis)
        recovered_rows = _literal_requirements(record["source"], people)
        record["facts"] = source_record(record["source"], recovered_rows, people=people)["facts"]
        _bind_cast_ids(record["facts"], people)
        record["extraction"] = "literal" if record["facts"] else "source_only"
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


def wardrobe_continuity_rule(value: str) -> bool:
    """Legacy analysis sometimes labels consistency rules as replacement garments."""
    return bool(re.search(
        r"^(?:no (?:costume|outfit|wardrobe|clothing) changes?\b|"
        r"(?:nobody|no one|neither (?:character|person)) (?:changes?|alters?)\b|"
        r"(?:wardrobe|appearance|clothing|outfits?|costumes?|clothes)\b.{0,45}"
        r"\b(?:unchanged|identical|the same|consistent)\b|"
        r"(?:服装|衣着|造型|着装|外貌).{0,20}(?:保持不变|始终一致|不变|保持一致))",
        value.strip(), re.I,
    ))


def shot_facts(record: dict, shot: int) -> list[dict]:
    """Resolve scoped properties while preserving independent actions and utterances."""
    selected: dict[tuple, dict] = {}
    for index, fact in enumerate(record.get("facts") or []):
        lo, hi = fact.get("first_shot"), fact.get("last_shot")
        if (lo and shot < lo) or (hi and shot > hi):
            continue
        prop = fact["property"]
        if prop == "wardrobe" and wardrobe_continuity_rule(str(fact.get("value") or "")):
            continue
        subject = fact.get("subject_id") or fact.get("subject")
        key = (prop, subject, fact.get("garment_slot", "outfit")) if prop == "wardrobe" else (index,)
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


def pictured_ids(people: dict[str, str], cfg: dict) -> set[str] | None:
    from .clip_story_state import on_screen_ids, partial_cast_ids

    if "on_screen" not in cfg and "character_ids" not in cfg and not (cfg.get("occupancy") or {}).get("must_appear"):
        return None
    ids = on_screen_ids(cfg) + partial_cast_ids(cfg)
    ids.extend(cid for cid, state in (cfg.get("cast_states") or {}).items()
               if isinstance(state, dict) and state.get("visible_parts") and state.get("excluded_parts"))
    return {people.get(token.casefold(), token) for token in ids}


def _legacy_partial(facts: list[dict], people: dict[str, str]) -> set[str]:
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
    return outside & visible_part


def delivery_facts(analysis: dict, index: int, cfg: dict) -> list[dict]:
    """Filter visual facts, preserving deliberate exclusions, dialogue and partial appearances."""
    facts = shot_facts(_scene_record(analysis, index, cfg), index)
    people = cast_name_index(analysis)
    pictured = pictured_ids(people, cfg)
    if pictured is None:
        return facts
    pictured.update(_legacy_partial(facts, people))
    for fact in facts:
        if fact["property"] == "partial_visibility":
            cid = fact.get("subject_id") or people.get(fact.get("subject", "").casefold())
            if cid:
                pictured.add(cid)
    from .scene_scope import active_prop_ids, matches_prop

    catalog = [p for p in analysis.get("movable_props") or [] if isinstance(p, dict) and p.get("id")]
    present = active_prop_ids(cfg, people, pictured) if catalog else set()
    scoped = []
    for fact in facts:
        if catalog and fact["property"] in {"topology", "prop", "object"}:
            targets = {prop["id"] for prop in catalog if matches_prop(fact, prop)}
            if targets and targets.isdisjoint(present):
                continue
        cid = fact.get("subject_id") or people.get(fact.get("subject", "").casefold())
        if cid and cid not in pictured and fact["property"] in {"blocking", "wardrobe", "identity", "cast_material"}:
            continue
        scoped.append(fact)
    return scoped


def source_cast_contract(analysis: dict, shot: int, *, shot_config: dict | None = None, require_bound: bool = False) -> tuple[list[str] | None, set[str]]:
    """Resolve a shot's requested character sheets separately from its partially visible cast."""
    record = _scene_record(analysis, shot, shot_config or {})
    people = cast_name_index(analysis)
    facts = shot_facts(record, shot)
    selected = None
    from .clip_story_state import partial_cast_ids

    partial = {people.get(token.casefold(), token) for token in partial_cast_ids(shot_config)}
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
        if fact.get("property") == "reference_set" and isinstance(fact.get("members"), list):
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
            if require_bound and re.search(r"\b(?:use|attach|connect)\s+only\b", match[0], re.I):
                literal_members = _reference_members("Use only " + items, None, people)
                if literal_members is None:
                    raise ValueError("Unresolved required character cards: " + items)
                selected = [people[name.casefold()] for name in literal_members]
            else:
                selected = list(dict.fromkeys(cid for _, cid in sorted(chosen)))

    # A reviewer can omit a card row entirely. Read explicit list commands in a
    # numbered shot section, without confusing screen order with attachment order.
    if selected is None:
        for message in record.get("messages") or [record.get("source") or ""]:
            section = None
            for sentence in re.split(r"[.!?。！？\n]", message):
                sentence = sentence.strip()
                heading = re.match(r"(?:cut to\s+)?shot\s+(\d+|" + "|".join(numbers) + r")\b", sentence, re.I)
                if heading:
                    token = heading[1].casefold()
                    section = int(token) if token.isdigit() else numbers.index(token) + 1
                    sentence = re.split(r"[:：]", sentence, maxsplit=1)[-1].strip()
                if (section != shot or not re.match(r"(?:use|attach|connect)\b", sentence, re.I)
                        or not re.search(r"\b(?:cards?|sheets?)\b", sentence, re.I)
                        or not re.search(r"\bonly\b|\battachment order\b", sentence, re.I)):
                    continue
                names = _reference_members(sentence, None, people)
                if names is None:
                    if require_bound:
                        raise ValueError("Unresolved required character cards: " + sentence)
                else:
                    selected = [people[n.casefold()] for n in names]

    return selected, partial | _legacy_partial(facts, people)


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
        if fact["property"] != "wardrobe" or not (fact.get("first_shot") or fact.get("last_shot")):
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
        value = state.get("wardrobe_override")
        if cid in people.values() and isinstance(value, str) and value.strip() and not wardrobe_continuity_rule(value):
            scoped.setdefault(cid, [value.strip()])
    return {key: ", ".join(dict.fromkeys(values)) for key, values in scoped.items()}


def shot_wardrobe(name: str, cfg: dict, graph: dict | None) -> str:
    analysis = ((graph or {}).get("metadata") or {}).get("script_analysis") or {}
    try:
        index = int(cfg.get("clip_index") or 1)
    except (TypeError, ValueError):
        return ""
    aliases = cast_aliases(analysis, {name.casefold()})
    for key, value in shot_overrides(analysis, cfg).items():
        if key.casefold() in aliases:
            return value
    return ", ".join(dict.fromkeys(
        fact["value"] for fact in delivery_facts(analysis, index, cfg)
        if fact.get("property") == "wardrobe" and (
            fact.get("subject", "").casefold() in aliases or str(fact.get("subject_id") or "").casefold() in aliases
        )
    ))
