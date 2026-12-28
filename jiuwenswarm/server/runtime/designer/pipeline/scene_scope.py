# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Separate fixed geography from transferable storyboard objects."""


def separate_cast_inventory(analysis: dict) -> None:
    """Collapse self-owned singletons only when a cast ID or alias resolves unambiguously."""
    from jiuwenswarm.server.runtime.designer.pipeline.source_requirements import cast_name_index

    cast = cast_name_index(analysis)
    catalog = analysis.get("movable_props") or []
    candidates = {p["id"]: {cast[n.casefold()] for n in prop_names(p) if n.casefold() in cast}
                  for p in catalog if isinstance(p, dict) and p.get("id") and p.get("quantity", 1) == 1}
    if not any(candidates.values()) and not candidates.keys() & set(cast.values()):
        return
    rows = [row for row in analysis.get("clips") or [] if isinstance(row, dict)]
    snapshots = [s for row in rows for s in (row, row.get("start_state"), *(row.get("state_beats") or []),
                                              row.get("end_state")) if isinstance(s, dict)]
    duplicates = {pid for pid in candidates if pid in cast.values()}
    holders = {}
    for state in snapshots:
        owners = state.get("prop_owners")
        for pid, holder in owners.items() if isinstance(owners, dict) else ():
            if isinstance(holder, str) and holder in cast.values():
                holders.setdefault(pid, set()).add(holder)
    duplicates.update(pid for pid, ids in holders.items() if len(ids) == 1 and candidates.get(pid) == ids)
    if not duplicates:
        return
    analysis["movable_props"] = [p for p in catalog if isinstance(p, dict) and p.get("id") not in duplicates]
    for state in snapshots:
        for field in ("prop_owners", "prop_locations", "prop_states", "prop_hands", "received_by", "released_to",
                      "opening_prop_owners", "closing_prop_owners", "opening_prop_hands", "closing_prop_hands"):
            if isinstance(state.get(field), dict):
                state[field] = {key: v for key, v in state[field].items() if key not in duplicates}


def canonicalize_settings(analysis: dict) -> None:
    """Group camera coverage by physical location before creating any graph nodes."""
    scenes = [s for s in analysis.get("scenes") or [] if isinstance(s, dict) and s.get("id")]
    if not scenes:
        return
    groups = {}
    remap = {}
    explicit = {r.get("setting_id") for r in analysis.get("reference_reads") or [] if isinstance(r, dict)}
    explicit_groups = {}
    for scene in scenes:
        if scene["id"] in explicit and isinstance(scene.get("physical_id"), str):
            explicit_groups.setdefault(scene["physical_id"].strip(), set()).add(scene["id"])
    for scene in scenes:
        sid = scene["id"]
        place = scene.get("physical_id")
        group = ("id", place.strip() if isinstance(place, str) and place.strip() else sid)
        if sid in explicit and (group[1] in explicit or len(explicit_groups.get(group[1], ())) > 1):
            group = ("id", sid)
        groups.setdefault(group, []).append(scene)
    for group, variants in groups.items():
        if len(variants) == 1:
            continue
        main = next((s for s in variants if s["id"] == group[1]), variants[0])
        for variant in variants:
            if variant["id"] != main["id"]:
                remap[variant["id"]] = main["id"]
    if not remap:
        return
    analysis["scenes"] = [s for s in scenes if s["id"] not in remap]
    for rows in (analysis.get("clips"), analysis.get("reference_reads"),
                 (analysis.get("source_requirements") or {}).get("facts")):
        for row in rows or []:
            if isinstance(row, dict) and row.get("setting_id") in remap:
                row["setting_id"] = remap[row["setting_id"]]


def absent_props(cfg: dict) -> set[str]:
    ids = cfg.get("absent_prop_ids")
    return {key for key in ids if isinstance(key, str)} if isinstance(ids, list) else set()


def _visible_inventory(cfg: dict, cast: dict[str, str], pictured: set[str] | None):
    """Resolve holders through sparse beats, including props inside a carried container."""
    absent = absent_props(cfg)
    owners = {}
    for state in [cfg.get("start_state"), *(cfg.get("state_beats") or []), cfg.get("end_state")]:
        if not isinstance(state, dict):
            continue
        if isinstance(state.get("prop_owners"), dict):
            owners.update(state["prop_owners"])
        hidden = set(absent)
        for key, owner in owners.items():
            cid = cast.get(str(owner).casefold())
            if pictured is not None and cid and cid not in pictured:
                hidden.add(key)
        hidden.update(key for key, owner in owners.items() if isinstance(owner, str) and owner in hidden)
        for field in ("prop_owners", "prop_locations", "prop_states", "prop_hands", "received_by", "released_to"):
            if isinstance(state.get(field), dict):
                yield state, field, state[field].keys() - hidden


def scope_clip_inventory(analysis: dict, cfg: dict) -> None:
    """Keep world ownership on the storyboard and expose only visible inventory to the worker."""
    from jiuwenswarm.server.runtime.designer.pipeline.source_requirements import cast_name_index, pictured_ids

    cast = cast_name_index(analysis)
    for state, field, visible in _visible_inventory(cfg, cast, pictured_ids(cast, cfg)):
        state[field] = {k: v for k, v in state[field].items() if k in visible}
    for snapshot in (cfg.get("start_state"), *(cfg.get("state_beats") or []), cfg.get("end_state")):
        if isinstance(snapshot, dict) and snapshot.get("fixture_states"):
            snapshot["fixture_states"] = fixed_fixtures(snapshot, analysis)


def active_prop_ids(cfg: dict, cast: dict[str, str], pictured: set[str] | None) -> set[str]:
    """Use timed states as well as endpoints, excluding inventory carried offscreen."""
    return {key for _, _, visible in _visible_inventory(cfg, cast, pictured) for key in visible}


def prop_names(prop: dict) -> list[str]:
    aliases = prop.get("aliases")
    names = [prop.get("name"), *(aliases if isinstance(aliases, list) else [])]
    return [s.strip() for s in names if isinstance(s, str) and s.strip()]


def prop_targets(fact: dict, catalog: list[dict]) -> set[str]:
    """Bind an explicit ID or an unambiguous catalog label."""
    subject = str(fact.get("prop_id") or fact.get("subject") or "").strip().casefold()
    exact = {p["id"] for p in catalog if subject == str(p["id"]).casefold()}
    if exact:
        return exact
    matches = {p["id"] for p in catalog if any(subject == name.casefold() for name in prop_names(p))}
    if not matches and subject:
        from jiuwenswarm.server.runtime.designer.pipeline.source_requirements import _mentions_name

        matches = {p["id"] for p in catalog if any(
            _mentions_name(name, subject) or _mentions_name(subject, name) for name in prop_names(p)
        )}
    return matches if len(matches) == 1 else set()


def shot_prop_lines(analysis: dict, cfg: dict, facts: list[dict]) -> list[str]:
    """Bind appearance and literal quantities to the objects in this shot."""
    from jiuwenswarm.server.runtime.designer.pipeline.source_requirements import _mentions_name, cast_name_index, pictured_ids

    catalog = [p for p in analysis.get("movable_props") or [] if isinstance(p, dict) and p.get("id")]
    if not catalog:
        return []
    cast = cast_name_index(analysis)
    present = active_prop_ids(cfg, cast, pictured_ids(cast, cfg))
    descriptions = [(fact, prop_targets(fact, catalog)) for fact in facts
                    if fact.get("property") in {"topology", "prop", "object"}]
    lines = []
    for prop in catalog:
        if prop["id"] not in present:
            continue
        key = prop["id"]
        names = prop_names(prop)
        details = [*names[:1], str(prop.get("description") or "").strip()]
        for fact, targets in descriptions:
            if key in targets:
                clause = str(fact.get("clause") or "")
                literal = str(fact.get("value") or "")
                details.append(literal if any(_mentions_name(literal, name) for name in names) else clause)
        quantity = prop.get("quantity")
        if type(quantity) is int and quantity > 0:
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
    return names


def cast_labels(analysis: dict) -> set[str]:
    from jiuwenswarm.server.runtime.designer.pipeline.source_requirements import cast_name_index

    people = cast_name_index(analysis)
    # Internal IDs such as "a" and "m" can also be articles or units of distance.
    return {name for name, cid in people.items() if name != cid.casefold() or len(name) > 1}


def fixed_description(text: str, names: set[str], cast: set[str] | None = None) -> str:
    """Leave dynamic entities out of a plate using the actual catalog."""
    from jiuwenswarm.server.runtime.designer.pipeline.source_requirements import _mentions_name

    excluded = names | (cast or set())
    if not excluded:
        return text
    parts = text.translate(str.maketrans({ch: "," for ch in "。；;，.\n"})).split(",")
    return ", ".join(part.strip() for part in parts if part.strip()
                     and not any(_mentions_name(part, name) for name in excluded))


def fixed_objects(objects: list, names: set[str], cast: set[str] | None = None) -> list:
    """Apply the room filter to both the prose and the structured furniture list."""
    kept = []
    for obj in objects:
        piece = fixed_description(str(obj), names, cast)
        if piece and (isinstance(obj, str) or piece == str(obj)):
            kept.append(piece if isinstance(obj, str) else obj)
    return kept


def fixed_fixtures(snapshot: dict, analysis: dict, *, plate: bool = False) -> dict[str, str]:
    """Keep furniture, excluding cast and portable inventory from the set's physical state."""
    fixtures = snapshot.get("fixture_states")
    if not isinstance(fixtures, dict) or not fixtures:
        return {}
    cast = cast_labels(analysis)
    catalog = [p for p in analysis.get("movable_props") or [] if isinstance(p, dict) and p.get("id")]
    movable = {name for prop in catalog for name in prop_names(prop)}
    result = {}
    for item, state in fixtures.items():
        if not isinstance(item, str) or not isinstance(state, str):
            continue
        targets = prop_targets({"subject": item}, catalog)
        if targets and not plate and targets.isdisjoint(snapshot.get("prop_states") or {}):
            # Older boards may have recorded the only state of an object here.
            if targets.intersection(snapshot.get("prop_owners") or {}):
                result[item] = fixed_description(state, set(), cast)
            continue
        if targets or fixed_description(item, movable, cast) != item:
            continue
        detail = fixed_description(state, movable, cast)
        if detail or plate:
            result[item] = detail
    return result


def scene_records(analysis: dict) -> dict[str, dict]:
    cast = cast_labels(analysis)
    names = movable_names(analysis)
    result = {}
    for scene in analysis.get("scenes") or []:
        if not isinstance(scene, dict):
            continue
        sid = str(scene.get("id") or scene.get("setting_id") or "").strip()
        if sid:
            description = str(scene.get("description") or "")
            features = scene.get("fixed_features")
            if isinstance(features, list) and features:
                description = ". ".join(v for v in features if isinstance(v, str) and v.strip())
            place = fixed_description(description, names, cast)
            result[sid] = {**scene, "description": place or (scene.get("name") if description else "")}
    return result


def scoped_scene_prompt(text: str, cfg: dict, analysis: dict) -> str:
    """Use the authoritative environment when free-form agent prose can mix sets or props."""
    from jiuwenswarm.server.runtime.designer.pipeline.image_prompt_practice import compose_scene_specs_prompt

    sid = str(cfg.get("setting_id") or "")
    scenes = scene_records(analysis)
    scene = scenes.get(sid) or (next(iter(scenes.values())) if len(scenes) == 1 and not sid else None)
    if not scene:
        return text
    names = movable_names(analysis)
    has_portable = bool(names)
    cast = cast_labels(analysis)
    specs = dict(cfg.get("scene_specs") or {})
    place = scene.get("description") or scene.get("name")
    if not place:
        return text
    from jiuwenswarm.server.runtime.designer.pipeline.content_language import current_content_language

    zh = current_content_language() == "zh"
    rows = [row for row in analysis.get("clips") or [] if isinstance(row, dict)
            and row.get("setting_id") == (sid or scene.get("id"))]
    opening = (rows[0].get("start_state") or {}) if rows else {}
    from jiuwenswarm.server.runtime.designer.pipeline.reference_led import ROLE_PRODUCT, classified_image_slots

    # Shot fixture descriptions can stage the uploaded product on its empty set.
    product_plate = any(ROLE_PRODUCT in (slot.get("roles") or []) and slot.get("setting_id") in ("", None, sid)
                        for slot in classified_image_slots(analysis))
    fixtures = fixed_fixtures(opening, analysis, plate=True) if isinstance(opening, dict) and not product_plate else {}
    specs["enclosure"] = scene.get("enclosure")
    specs.update(scene_name=scene.get("name"), description=place, architecture=place)
    specs["objects"] = fixed_objects(scene.get("fixed_features") or specs.get("objects") or [], names, cast)
    local = {**cfg, "scene_specs": specs, "spatial_lock": {"setting": sid, "architecture": place}}
    result = compose_scene_specs_prompt(cfg=local)
    # The short place label only includes the first sentence. Keep later landmarks.
    from jiuwenswarm.server.runtime.designer.pipeline.image_prompt_practice import visual_place_name

    for clause in place.translate(str.maketrans("。;；", "...")).split("."):
        detail = visual_place_name(clause)
        if detail and detail not in result:
            result += " " + detail + "."
    visible = ", ".join(f"{item} {state}".strip() for item, state in fixtures.items() if state or item not in result)
    if visible:
        result += (f" 开场可见状态为{visible}，只画可见表面。" if zh else
                   f" Opening view shows {visible}. Show only exposed surfaces.")
    path = fixed_description(str(scene.get("access_path") or ""), names, cast)
    if path:
        result += " " + path
    if rows:
        result += (" 从场景内单一机位拍摄，只呈现视野内的固定物体，出入口和通道留空。" if zh else
                   " Use one viewpoint within the setting. Keep entrances and floor paths clear. "
                   "Show only landmarks in the field of view.")
    if has_portable:
        result += (" 仅画固定陈设，留空可携带的道具和配件。" if zh else
                   " Show fixed furnishings only. Leave portable story objects and their accessories out of this empty set.")
    return result
