# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Separate fixed geography from transferable storyboard objects."""

import re


def active_prop_ids(cfg: dict, cast: dict[str, str], pictured: set[str] | None) -> set[str]:
    """Use timed states as well as endpoints, excluding inventory carried offscreen."""
    present = set()
    for snapshot in [cfg.get("start_state"), *(cfg.get("state_beats") or []), cfg.get("end_state")]:
        if not isinstance(snapshot, dict):
            continue
        owners = snapshot.get("prop_owners") or {}
        if not isinstance(owners, dict):
            continue
        for field in ("prop_owners", "prop_locations", "prop_states", "prop_hands"):
            values = snapshot.get(field)
            if isinstance(values, dict):
                for key in values:
                    cid = cast.get(str(owners.get(key, "")).casefold())
                    if not cid or pictured is None or cid in pictured:
                        present.add(key)
    return present


def prop_names(prop: dict) -> list[str]:
    aliases = prop.get("aliases")
    names = [prop.get("name"), *(aliases if isinstance(aliases, list) else [])]
    return [s.strip() for s in names if isinstance(s, str) and s.strip()]


def matches_prop(fact: dict, prop: dict) -> bool:
    from .source_requirements import _mentions_name

    subject = str(fact.get("subject") or "").casefold()
    clause = str(fact.get("clause") or "")
    return bool(subject) and (subject == str(prop.get("id") or "").casefold() or any(
        subject == name.casefold() or _mentions_name(name, subject) and _mentions_name(clause, name)
        for name in prop_names(prop)
    ))


def shot_prop_lines(analysis: dict, cfg: dict, facts: list[dict]) -> list[str]:
    """Bind appearance and literal quantities to the objects in this shot."""
    from .source_requirements import _mentions_name, cast_name_index, pictured_ids

    catalog = analysis.get("movable_props") or []
    if not catalog:
        return []
    cast = cast_name_index(analysis)
    present = active_prop_ids(cfg, cast, pictured_ids(cast, cfg))
    lines = []
    for prop in catalog:
        if not isinstance(prop, dict) or prop.get("id") not in present:
            continue
        key = prop["id"]
        names = prop_names(prop)
        details = [*names[:1], str(prop.get("description") or "").strip()]
        literal_count = False
        for fact in facts:
            if fact.get("property") not in {"topology", "prop", "object"}:
                continue
            if matches_prop(fact, prop):
                clause = str(fact.get("clause") or "")
                literal = str(fact.get("value") or "")
                details.append(literal if any(_mentions_name(literal, name) for name in names) else clause)
                literal_count |= bool(re.search(r"\b(?:exactly|only|single|one|two|three|\d+)\b|唯一|仅有|只有", literal, re.I))
        quantity = prop.get("quantity")
        if type(quantity) is int and quantity > 0 and not literal_count:
            details.append(f"quantity={quantity}")
        if any(details):
            lines.append(f"{key}: " + ", ".join(dict.fromkeys(filter(None, details))))
    return lines


def movable_names(analysis: dict) -> set[str]:
    names = set()
    for prop in analysis.get("movable_props") or []:
        if not isinstance(prop, dict):
            continue
        names.update(prop_names(prop))
    # Older boards sometimes include a labelled inventory in the place description.
    for scene in analysis.get("scenes") or []:
        if isinstance(scene, dict):
            inventory = re.findall(
                r"(?:唯一道具[为是：:]|随身道具[为是：:]|(?:portable|transferable|handheld) prop\s*[:：])([^。；;\n]+)",
                str(scene.get("description") or ""), re.I,
            )
            names.update(s.strip() for s in inventory if s.strip())
    for row in analysis.get("clips") or []:
        if not isinstance(row, dict):
            continue
        for state in [row.get("start_state"), row.get("end_state"), *(row.get("state_beats") or [])]:
            if isinstance(state, dict) and isinstance(state.get("prop_owners"), dict):
                for key in state["prop_owners"]:
                    if str(key).startswith("prop_") and not str(key)[5:].isdigit():
                        names.add(str(key)[5:].replace("_", " "))
    return names


def fixed_description(text: str, names: set[str]) -> str:
    """Drop movable-object clauses without treating a key as part of a keyboard."""
    if not names:
        return text
    tokens = [re.escape(n) if re.search(r"[\u3400-\u9fff]", n) else rf"(?<!\w){re.escape(n)}(?!\w)"
              for n in sorted(names, key=len, reverse=True) if n]
    if not tokens:
        return text
    dynamic = re.compile("|".join(tokens), re.I)
    if not dynamic.search(text):
        return text
    fixed = []
    for clause in re.split(r"[。；;，,\n]|(?<=\.)\s+", text):
        if not dynamic.search(clause):
            if clause.strip():
                fixed.append(clause.strip())
            continue
        # Keep neighboring furnishings in mixed lists. Do not orphan an accessory
        # or pronoun that originally belonged to the removed item.
        masked = dynamic.sub("\0", clause)
        for part in re.split(r"\s+(?:and|alongside|beside|next to)\s+|以及|[与和及、]", masked, flags=re.I):
            part = part.strip()
            if part and "\0" not in part and not re.match(
                r"^(?:its|their|attached|matching|with|a chain)\b|^(?:它的|其|配套|附带)", part, re.I
            ):
                fixed.append(part)
    return ", ".join(fixed)


def fixed_objects(objects: list, names: set[str]) -> list:
    """Apply the room filter to both the prose and the structured furniture list."""
    kept = []
    for obj in objects:
        piece = fixed_description(str(obj), names)
        if piece and (isinstance(obj, str) or piece == str(obj)):
            kept.append(piece if isinstance(obj, str) else obj)
    return kept


def scene_records(analysis: dict) -> dict[str, dict]:
    names = movable_names(analysis)
    result = {}
    for scene in analysis.get("scenes") or []:
        if not isinstance(scene, dict):
            continue
        sid = str(scene.get("id") or scene.get("setting_id") or "").strip()
        if sid:
            result[sid] = {**scene, "description": fixed_description(str(scene.get("description") or ""), names)}
    return result


def scoped_scene_prompt(text: str, cfg: dict, analysis: dict) -> str:
    """Use the authoritative environment when free-form agent prose can mix sets or props."""
    from .image_prompt_practice import compose_scene_specs_prompt

    sid = str(cfg.get("setting_id") or "")
    scenes = scene_records(analysis)
    scene = scenes.get(sid)
    names = movable_names(analysis)
    if not scene or (len(scenes) == 1 and not names):
        return text
    if len(scenes) == 1 and not scene.get("description") and fixed_description(text, names) == text:
        return text
    specs = dict(cfg.get("scene_specs") or {})
    place = scene.get("description") or scene.get("name")
    if not place:
        return text
    specs.update(scene_name=scene.get("name"), description=place, architecture=place)
    specs["objects"] = fixed_objects(specs.get("objects") or [], names)
    local = {**cfg, "scene_specs": specs, "spatial_lock": {"setting": sid, "architecture": place}}
    result = compose_scene_specs_prompt(cfg=local)
    # The short place label only includes the first sentence. Keep later landmarks.
    from .image_prompt_practice import visual_place_name

    for clause in re.split(r"[。;；]|(?<=\.)\s+", place):
        detail = visual_place_name(clause)
        if detail and detail not in result and not re.search(r"角色|人物|演员|\b(?:cast|characters?|actors?)\b", detail, re.I):
            result += " " + detail + "."
    if names:
        result += " Show fixed furnishings only. Leave portable story objects and their accessories out of this empty set."
    return result
