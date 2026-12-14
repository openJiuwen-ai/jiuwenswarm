# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Separate fixed geography from transferable storyboard objects."""

import re


def movable_names(analysis: dict) -> set[str]:
    names = set()
    for prop in analysis.get("movable_props") or []:
        if not isinstance(prop, dict):
            continue
        aliases = prop.get("aliases")
        for name in [prop.get("name"), *(aliases if isinstance(aliases, list) else [])]:
            if isinstance(name, str) and name.strip():
                names.add(name.strip())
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
              for n in names]
    dynamic = re.compile("|".join(tokens), re.I)
    if not dynamic.search(text):
        return text
    return ", ".join(piece.strip() for piece in re.split(r"[。；;，,\n]|(?<=\.)\s+", text)
                     if piece.strip() and not dynamic.search(piece))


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
    specs["objects"] = [obj for obj in specs.get("objects") or []
                        if fixed_description(str(obj), names) == str(obj)]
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
