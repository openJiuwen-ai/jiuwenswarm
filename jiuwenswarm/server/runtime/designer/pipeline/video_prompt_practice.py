# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Initial story-form drafts for Wan, Seedance, and MiniMax-H3.

Locks live on the node. The video call is a concise positive narrative only:
image refs, wardrobe, placement, visibility, action, speech — never forbid lists,
sit/stand examples, or scene-genre hardcodes. Exited cast is omitted until the
storyboard returns them to this setting. These templates seed new drafts;
authored tool-call prompts are preserved by video_call_contract.
"""

from __future__ import annotations

import os
from dataclasses import replace
from typing import Any

from jiuwenswarm.common.schema.designer_graph import (
    NODE_ROLE_CHARACTER,
    node_config,
    node_pipeline,
)
from jiuwenswarm.server.runtime.designer.pipeline.content_language import (
    current_content_language,
    dialogue_language_display,
    join_sentences,
    list_separator,
    localized_lighting,
    localized_time_of_day,
    phrase,
    sentence,
    strip_phrase,
)
from jiuwenswarm.server.runtime.designer.pipeline.source_requirements import _mentions_name, cast_name_index, shot_wardrobe
from jiuwenswarm.server.runtime.designer.pipeline.reference_binding import (
    ReferenceSlot,
    covered_names,
    scene_slot,
)
from jiuwenswarm.server.runtime.designer.pipeline.reference_binding import (
    image_word as reference_image_word,
)

_PHRASES: dict[str, dict[str, str]] = {
    "en": {
        "while": "{first}, while {second}.",
        "says": '{who} says: "{line}".',
        "says_offscreen": '{who}, heard offscreen, says: "{line}".',
        "voice_says": 'A voice says: "{line}".',
        "sound_diegetic_only": (
            "Sound: diegetic sound of this shot only — action sound and room tone; "
            "no music, no score, no underscore, no ambient music bed."
        ),
        "sound_cues_only": (
            "Sound: {cues} only; no music, no score, no underscore, no ambient music bed."
        ),
        "sound_silent": "Sound: silent — no dialogue, no effects, no music.",
        "sound_no_speech": "No one speaks: no dialogue, no monologue, no voiceover.",
        "dialogue_language": "Spoken dialogue is in {name}.",
        "tod_with_lighting": "It is {label}; {lighting}.",
        "tod": "It is {label}.",
        "continue": (
            "This shot opens already past earlier finished moments in the storyboard — "
            "same setting and faces continue from that authored start_state."
        ),
        "scene_description": "Scene description: {desc}.",
        "props_in_view": "Props in view: {props}.",
        "connected_still": "{word} is the connected still {label}, and that subject is visible in this shot.",
        "cast_references": "the cast references",
        "camera": "The camera {cam}.",
        "in_scene_ref": "in the scene from {scene_word}",
        "in_scene_plain": "in the scene",
        "offscreen_heard": "{who} is {in_scene}, outside this camera frame, and is heard.",
        "cast_from": "{who} from {image_word}",
        "cast_name": "{who}",
        "cast_wearing": "wearing {wardrobe}",
        "turnaround_refs": (
            "{images}: each identifies one subject across the views on its sheet; "
            "depict that subject once in the shot."
        ),
        "group_variation": (
            "Within the group, each person differs in gesture, timing, and attention; "
            "no two share the same pose."
        ),
        "cast_seat": "{seat} {in_scene}",
        "cast_in_scene": "{in_scene}",
        "cast_partial": "is {in_scene}, partially visible",
        "shot_brief": "Film shot {idx} only. Camera {camera}. Action: {action}.",
        "shot_brief_scene": "Scene: {scene}.",
        "shot_brief_cast": "Focus cast on screen: {cast}.",
        "shot_brief_default_camera": "medium / eye-level",
    },
    "zh": {
        "while": "{first}，同时{second}。",
        "says": "{who}说：“{line}”。",
        "says_offscreen": "{who}在画外说：“{line}”。",
        "voice_says": "画外音说：“{line}”。",
        "sound_diegetic_only": "声音：仅本镜头的现场音（动作声与环境底噪）；不要配乐、不要背景音乐、不要氛围音床。",
        "sound_cues_only": "声音：仅{cues}；不要配乐、不要背景音乐、不要氛围音床。",
        "sound_silent": "声音：静音，无对白、无音效、无音乐。",
        "sound_no_speech": "人物没有台词、对白或独白。",
        "dialogue_language": "对白使用{name}。",
        "tod_with_lighting": "时间是{label}；{lighting}。",
        "tod": "时间是{label}。",
        "continue": "本镜头开始时，分镜中此前已完成的情节不再重演，同一场景和人物从既定的起始状态继续。",
        "scene_description": "场景描述：{desc}。",
        "props_in_view": "画面中的道具：{props}。",
        "connected_still": "{word} 是相连的静帧「{label}」，该主体在本镜头中可见。",
        "cast_references": "角色参考图",
        "camera": "镜头：{cam}。",
        "in_scene_ref": "位于 {scene_word} 的场景中",
        "in_scene_plain": "位于场景中",
        "offscreen_heard": "{who}{in_scene}，在本镜头画框之外，只闻其声。",
        "cast_from": "{who}（{image_word}）",
        "cast_name": "{who}",
        "cast_wearing": "身穿{wardrobe}",
        "turnaround_refs": "{images} 各格内的不同视图均对应同一主体，镜头里每个主体只出现一次。",
        "group_variation": "组内每个人的手势、节奏与注意力各不相同，没有两个人是同一姿势。",
        "cast_seat": "{seat}，{in_scene}",
        "cast_in_scene": "{in_scene}",
        "cast_partial": "{in_scene}，部分可见",
        "shot_brief": "仅拍第{idx}镜。镜头：{camera}。动作：{action}。",
        "shot_brief_scene": "场景：{scene}。",
        "shot_brief_cast": "出镜角色：{cast}。",
        "shot_brief_default_camera": "中景平视",
    },
}

def _internal_label(text: str) -> bool:
    return text.strip().upper().startswith(("STYLE LOCK:", "WARDROBE LOCK:", "CLOTHING LOCK:", "ALREADY_DONE:"))


def shot_brief_prompt(
    idx: int,
    *,
    camera: str,
    action: str,
    cast_names: list[str] | None = None,
    scene: str = "",
    lang: str | None = None,
) -> str:
    """User-visible clip prompt seeded from the storyboard row; locks stay in config.

    ``scene`` is the place the shot happens in. It is plain text the user may
    edit or delete; the image binding for the scene plate is added at call time.
    """
    lang = lang or current_content_language()
    body = phrase(
        _PHRASES,
        lang,
        "shot_brief",
        idx=idx,
        camera=strip_phrase(camera) or phrase(_PHRASES, lang, "shot_brief_default_camera"),
        action=strip_phrase(action),
    )
    place = strip_phrase(scene)
    if place:
        body = join_sentences([body, phrase(_PHRASES, lang, "shot_brief_scene", scene=place)], lang)
    cast = list_separator(lang).join(str(n).strip() for n in (cast_names or []) if str(n).strip())
    if cast:
        body = join_sentences([body, phrase(_PHRASES, lang, "shot_brief_cast", cast=cast)], lang)
    return body


def clip_scene_label(cfg: dict[str, Any] | None) -> str:
    """Place label of a clip's setting, from its scene specs; "" when none is known."""
    from jiuwenswarm.server.runtime.designer.pipeline.image_prompt_practice import (
        visual_place_name,
    )

    cfg = cfg if isinstance(cfg, dict) else {}
    specs = cfg.get("scene_specs") if isinstance(cfg.get("scene_specs"), dict) else {}
    return visual_place_name(specs.get("scene_name"))


def _video_name(model: str | None) -> str:
    from jiuwenswarm.server.runtime.designer.pipeline.model_capacity import configured_video_model_id

    return (model or configured_video_model_id() or os.getenv("VIDEO_GEN_MODEL_NAME") or "").strip().lower()


def active_video_family(model: str | None = None) -> str:
    """wan | seedance | minimax, from the configured video model."""
    text = _video_name(model)
    if "wan2.6-r2v" in text:
        return "wan2-r2v"
    if "seedance" in text or "doubao-seedance" in text:
        return "seedance"
    if "minimax" in text or "hailuo" in text:
        return "minimax"
    return "wan"


def _image_word(index: int, family: str) -> str:
    return reference_image_word(index, family)


def _analysis(graph: dict[str, Any] | None) -> dict[str, Any]:
    meta = (graph or {}).get("metadata") if isinstance((graph or {}).get("metadata"), dict) else {}
    analysis = meta.get("script_analysis") if isinstance(meta.get("script_analysis"), dict) else {}
    return analysis


def _name_for_id(token: str, graph: dict[str, Any] | None) -> str:
    raw = str(token or "").strip()
    if not raw:
        return ""
    for char in _analysis(graph).get("characters") or []:
        if not isinstance(char, dict):
            continue
        if str(char.get("id") or "") == raw or str(char.get("name") or "") == raw:
            return str(char.get("name") or raw).strip()
    if raw.startswith("char_"):
        return raw[5:].replace("_", " ").strip().title()
    return raw


def on_screen_names(cfg: dict[str, Any], graph: dict[str, Any] | None) -> list[str]:
    names = [str(x).strip() for x in (cfg.get("cast_names") or []) if str(x).strip()]
    if names:
        return names
    ids = [
        str(x).strip()
        for x in (cfg.get("on_screen") or cfg.get("character_ids") or [])
        if str(x).strip()
    ]
    out: list[str] = []
    for token in ids:
        label = _name_for_id(token, graph)
        if label and label not in out:
            out.append(label)
    return out


def _style_phrase(cfg: dict[str, Any]) -> str:
    style = cfg.get("style_lock") if isinstance(cfg.get("style_lock"), dict) else {}
    look = str(style.get("look") or style.get("medium") or "").strip()
    return look


# Serialization labels render_storyboard_table uses to append per-cast actions
# onto the storyboard row's action cell. The per-cast values already render as
# their own cast sentences, so the leading action sentence drops the appendix.
_DOING_BLOCK_LABELS = (" Doing: ", " 动作：")


def _storyboard_action_text(cfg: dict[str, Any], action: str = "") -> str:
    """The storyboard's own action text for this shot, verbatim (directives rejected)."""
    text = str(action or cfg.get("clip_action") or cfg.get("character_action") or "").strip()
    for label in _DOING_BLOCK_LABELS:
        idx = text.find(label)
        if idx > 0:
            text = text[:idx]
    text = text.strip()
    if not text or _internal_label(text):
        return ""
    return text


def _speech_lines(
    cfg: dict[str, Any],
    graph: dict[str, Any] | None,
    names: list[str],
    lang: str = "en",
) -> list[str]:
    spoken: list[str] = []
    by_char = cfg.get("speech_by_character") if isinstance(cfg.get("speech_by_character"), dict) else {}
    on_screen = {name.casefold() for name in names}
    if by_char:
        for key, value in by_char.items():
            line = str(value or "").strip().strip('"“”')
            if not line:
                continue
            who = _name_for_id(str(key), graph) or str(key)
            if who.casefold() in on_screen:
                spoken.append(phrase(_PHRASES, lang, "says", who=who, line=line))
            else:
                spoken.append(phrase(_PHRASES, lang, "says_offscreen", who=who, line=line))
        return spoken
    line = str(cfg.get("speech_line") or "").strip().strip('"“”')
    if not line:
        return []
    if names:
        return [phrase(_PHRASES, lang, "says", who=names[0], line=line)]
    return [phrase(_PHRASES, lang, "voice_says", line=line)]


def _music_line(cfg: dict[str, Any], lang: str = "en", graph: dict[str, Any] | None = None) -> str:
    """A clip never describes a score.

    The film's music is generated once by the music node and mixed in at compose.
    """
    return ""


def _has_authored_speech(cfg: dict[str, Any]) -> bool:
    """True when this shot carries words someone is meant to say."""
    by_char = cfg.get("speech_by_character") if isinstance(cfg.get("speech_by_character"), dict) else {}
    if any(str(value or "").strip().strip('"“”') for value in by_char.values()):
        return True
    return bool(str(cfg.get("speech_line") or "").strip().strip('"“”'))


def _sound_line(cfg: dict[str, Any], lang: str = "en") -> str:
    """The one audio direction every clip gets: diegetic sound, never a score.

    A native-audio video model fills an unspecified track on its own, and it
    reaches for a music bed first — so a clip prompt that says nothing about
    sound ends up scoring itself. When the film's music node then fails, that
    improvised bed is the only music in the cut and reads as BGM that leaked
    into the clips. Naming the negative explicitly keeps the track diegetic.
    The same model also invents dialogue when a shot has no authored lines, so
    a non-silent shot with no speech says so outright.
    """
    if str(cfg.get("audio_policy") or "") == "silent":
        return phrase(_PHRASES, lang, "sound_silent")
    cues = [
        str(c).strip()
        for c in (cfg.get("sfx") if isinstance(cfg.get("sfx"), list) else [])
        if str(c).strip() and not _internal_label(str(c))
    ][:3]
    if cues:
        line = phrase(_PHRASES, lang, "sound_cues_only", cues=list_separator(lang).join(cues))
    else:
        line = phrase(_PHRASES, lang, "sound_diegetic_only")
    if not _has_authored_speech(cfg):
        line = f"{line} {phrase(_PHRASES, lang, 'sound_no_speech')}"
    return line


def exited_ids(cfg: dict[str, Any] | None) -> list[str]:
    """Cast that left this setting and stays gone until storyboard returns them.

    Does NOT include ordinary offscreen (still in-setting) — only exit marks.
    """
    cfg = cfg if isinstance(cfg, dict) else {}
    occ = cfg.get("occupancy") if isinstance(cfg.get("occupancy"), dict) else {}
    raw = (
        list(cfg.get("exited_ids") or [])
        + list(cfg.get("exiting_character_ids") or [])
        + list(cfg.get("exiting") or [])
        + list(occ.get("exited") or [])
    )
    return list(dict.fromkeys([str(x).strip() for x in raw if str(x).strip()]))


def exited_names(cfg: dict[str, Any], graph: dict[str, Any] | None) -> list[str]:
    on = {n.casefold() for n in on_screen_names(cfg, graph)}
    exited = {_name_for_id(cid, graph).casefold() for cid in cfg.get("exited_ids") or []}
    on.update(n.casefold() for n in _partial_names(cfg, graph) if n.casefold() not in exited)
    out: list[str] = []
    for token in exited_ids(cfg):
        label = _name_for_id(token, graph)
        if not label or label.casefold() in on or label.casefold() in {x.casefold() for x in out}:
            continue
        # Storyboard return: listed on_screen wins; otherwise treat as gone.
        out.append(label)
    return out


def _speaker_names(cfg: dict[str, Any], graph: dict[str, Any] | None) -> set[str]:
    by_character = cfg.get("speech_by_character") if isinstance(cfg.get("speech_by_character"), dict) else {}
    return {_name_for_id(str(key), graph).casefold() for key in by_character if str(key).strip()}


def offscreen_names(cfg: dict[str, Any], graph: dict[str, Any] | None) -> list[str]:
    """Still in this setting but not in this camera frame — not exited/gone."""
    occ = cfg.get("occupancy") if isinstance(cfg.get("occupancy"), dict) else {}
    gone = {x.casefold() for x in exited_ids(cfg)}
    gone_names = {n.casefold() for n in exited_names(cfg, graph)}
    ids = [
        str(x).strip()
        for x in (list(cfg.get("offscreen") or []) + list(occ.get("offscreen") or []))
        if str(x).strip()
    ]
    on = {name.casefold() for name in on_screen_names(cfg, graph)}
    out: list[str] = []
    for token in ids:
        if token.casefold() in gone or token in exited_ids(cfg):
            continue
        label = _name_for_id(token, graph)
        if not label:
            continue
        folded = label.casefold()
        if any(folded in names for names in (on, gone, gone_names, {x.casefold() for x in out})):
            continue
        out.append(label)
    return out


def _language_display(code: str) -> str:
    """Map common BCP-47 / short codes to a spoken language name (domain-agnostic)."""
    raw = str(code or "").strip()
    if not raw:
        return ""
    key = raw.lower().replace("_", "-")
    known = {
        "en": "English",
        "en-us": "English",
        "en-gb": "English",
        "zh": "Chinese",
        "zh-cn": "Chinese",
        "zh-tw": "Chinese",
        "ja": "Japanese",
        "ko": "Korean",
        "es": "Spanish",
        "fr": "French",
        "de": "German",
        "ar": "Arabic",
        "hi": "Hindi",
        "pt": "Portuguese",
        "ru": "Russian",
        "it": "Italian",
    }
    if key in known:
        return known[key]
    # Already a language name (e.g. "English") — keep as-is.
    if 2 <= len(raw) <= 41 and raw.isascii() and raw.replace("-", "").replace(" ", "").isalpha():
        return raw[0].upper() + raw[1:]
    return raw


def _has_spoken_dialogue(cfg: dict[str, Any]) -> bool:
    if str(cfg.get("speech_line") or "").strip():
        return True
    by_char = cfg.get("speech_by_character") if isinstance(cfg.get("speech_by_character"), dict) else {}
    return any(str(v or "").strip() for v in by_char.values())


def _language_sentence(cfg: dict[str, Any], content_lang: str = "en") -> str:
    """Positive dialogue-language cue — only when this clip has speech."""
    if not _has_spoken_dialogue(cfg):
        return ""
    lang = str(cfg.get("language_lock") or "").strip()
    if not lang:
        return ""
    name = _language_display(lang)
    if not name or _internal_label(name):
        return ""
    name = dialogue_language_display(lang, name, content_lang)
    return phrase(_PHRASES, content_lang, "dialogue_language", name=name)


def _time_of_day_payload(cfg: dict[str, Any]) -> dict[str, str]:
    tod = cfg.get("time_of_day_lock") if isinstance(cfg.get("time_of_day_lock"), dict) else {}
    bible = cfg.get("scene_specs") if isinstance(cfg.get("scene_specs"), dict) else {}
    label = str((tod or {}).get("time_of_day") or bible.get("time_of_day") or "").strip()
    lighting = _scrub_lock_phrase(
        str((tod or {}).get("lighting") or bible.get("lighting") or "")
    )
    return {"time_of_day": label, "lighting": lighting}


def _time_of_day_sentence(cfg: dict[str, Any], lang: str = "en") -> str:
    """Positive time-of-day / lighting continuity — no LOCK banners."""
    payload = _time_of_day_payload(cfg)
    raw_label = payload.get("time_of_day") or ""
    lighting = strip_phrase(localized_lighting(payload.get("lighting") or "", lang))
    if raw_label and raw_label.lower() != "unspecified":
        label = localized_time_of_day(raw_label, lang)
        if lighting:
            if label.lower() in lighting.lower():
                return sentence(lighting, lang)
            return phrase(_PHRASES, lang, "tod_with_lighting", label=label, lighting=lighting)
        return phrase(_PHRASES, lang, "tod", label=label)
    if lighting:
        return sentence(lighting, lang)
    return ""


def _tod_covered_in_text(text: str, cfg: dict[str, Any], lang: str = "en") -> bool:
    pl = str(text or "").lower()
    payload = _time_of_day_payload(cfg)
    label = (payload.get("time_of_day") or "").lower()
    if label and label != "unspecified":
        if label in pl:
            return True
        shown = localized_time_of_day(label, lang).lower()
        if shown and shown in pl:
            return True
    lighting = (payload.get("lighting") or "").lower()
    for word in (
        "night",
        "dawn",
        "dusk",
        "morning",
        "evening",
        "daylight",
        "afternoon",
        "midnight",
        "sunrise",
        "sunset",
        "twilight",
        "noon",
    ):
        if word in label or word in lighting:
            if word in pl:
                return True
    # Generic lighting already present as scene description.
    if lighting and any(tok in pl for tok in lighting.split()[:4] if len(tok) > 3):
        return True
    return False


def resolve_clip_prompt_budget() -> int:
    """The one character budget a clip prompt is held to.

    The vendor limit is the only real cap; every clipping path uses this same
    number so a prompt is never cut twice at two different lengths.
    """
    try:
        from jiuwenswarm.server.runtime.designer.pipeline.media_prompt_limits import (
            resolve_prompt_limit,
        )

        limit = resolve_prompt_limit("video")
        if limit.max_chars and limit.max_chars > 0:
            return int(limit.max_chars)
    except Exception:  # noqa: BLE001
        pass
    return 2200


_SENTENCE_END = "。！？；.!?;"


def split_sentences(text: str) -> list[str]:
    """Split at sentence terminators, keeping each terminator with its sentence."""
    parts: list[str] = []
    buf: list[str] = []
    for ch in str(text or ""):
        buf.append(ch)
        if ch in _SENTENCE_END:
            parts.append("".join(buf))
            buf = []
    if buf:
        parts.append("".join(buf))
    return [part.strip() for part in parts if part.strip()]


def fit_prompt_to_budget(text: str, budget: int | None = None) -> tuple[str, list[str]]:
    """Trim a prompt at sentence boundaries, never mid-word, and say what was lost.

    Sentences keep their order. The first sentence that does not fit ends the
    prompt: everything from there on is dropped, so a later short sentence can
    never jump back in after an action or camera line was lost.
    Returns (prompt, dropped_sentences).
    """
    limit = int(budget or resolve_clip_prompt_budget())
    text = str(text or "").strip()
    if len(text) <= limit:
        return text, []
    parts = split_sentences(text)
    kept: list[str] = []
    size = 0
    cjk = any("\u4e00" <= ch <= "\u9fff" for ch in text[:200])
    joiner = "" if cjk else " "
    dropped: list[str] = []
    for index, part in enumerate(parts):
        piece = part if not kept else joiner + part
        if size + len(piece) > limit:
            dropped = [tail.strip() for tail in parts[index:]]
            break
        kept.append(part)
        size += len(piece)
    if not kept:
        return text[:limit], [text[limit:]]
    return joiner.join(kept).strip(), dropped


def ensure_story_lock_coverage(
    prompt: str,
    cfg: dict[str, Any] | None,
    *,
    graph: dict[str, Any] | None = None,
    max_chars: int | None = None,
) -> tuple[str, list[str]]:
    """Append missing film-lock *content* as positive story sentences (clip-safe).

    Does not paste LOCK essays — those get scrubbed by story-form practice.
    The full cast bible stays on config + stills, not in Wan prose.
    """
    cfg = cfg if isinstance(cfg, dict) else {}
    content_lang = current_content_language()
    text = str(prompt or "").strip()
    pl = text.lower()
    notes: list[str] = []
    additions: list[str] = []

    lang_sent = _language_sentence(cfg, content_lang)
    if lang_sent:
        lang = str(cfg.get("language_lock") or "").strip()
        display = _language_display(lang).lower()
        shown = dialogue_language_display(lang, display, content_lang)
        mentioned = "spoken dialogue" in pl or "对白" in pl or (
            display and _mentions_name(pl, display)
        ) or (shown != display and shown in pl)
        # Short codes (en/zh) must not match as substrings of other words.
        if not mentioned and lang and len(lang) > 3:
            mentioned = lang.lower() in pl
        if not mentioned and lang and len(lang) <= 3:
            mentioned = bool(
                _mentions_name(pl, lang)
            )
        if not mentioned:
            additions.append(lang_sent)
            notes.append("story_cover_language")

    tod_sent = _time_of_day_sentence(cfg, content_lang)
    tod_lock = cfg.get("time_of_day_lock") if isinstance(cfg.get("time_of_day_lock"), dict) else {}
    tod_locked = str((tod_lock or {}).get("time_of_day") or "").strip()
    plate = bool(str(cfg.get("scene_node_id") or cfg.get("master_scene_node_id") or "").strip())
    tod_needed = tod_sent and (tod_locked or not plate)
    if tod_needed and not _tod_covered_in_text(text, cfg, content_lang):
        additions.append(tod_sent)
        notes.append("story_cover_time_of_day")

    look = _style_phrase(cfg)
    if look and not _internal_label(look):
        look_l = look.lower()
        # Soft style already at end of compose — only fill if wholly missing.
        if look_l not in pl and not any(
            token in pl for token in look_l.replace("-", " ").split() if len(token) > 4
        ):
            additions.append(sentence(look, content_lang))
            notes.append("story_cover_style")

    # Crowd disposition as positive prose (never CROWD LOCK banners).
    # The agent's own hold text is authoritative; we only avoid repeating the
    # exact same sentence, so nothing here classifies prose by keyword.
    crowd = _ensure_crowd_state(cfg)
    hold = _scrub_lock_phrase(str(crowd.get("hold") or ""))
    if hold and hold.lower() not in pl and not _internal_label(hold):
        additions.append(sentence(hold, content_lang))
        notes.append("story_cover_crowd_state")

    # Opening holds when prior shots exist but prose omitted them.
    for hold_line in (cfg.get("pose_holds") or [])[:3]:
        text_h = str(hold_line or "").strip()
        if not text_h or _internal_label(text_h):
            continue
        key = text_h.lower()[:40]
        if key and key not in pl:
            additions.append(sentence(text_h, content_lang))
            notes.append("story_cover_pose_hold")
            break

    if not additions:
        fitted, dropped = fit_prompt_to_budget(text, max_chars)
        return fitted, [*notes, *([f"dropped_tail:{len(dropped)}"] if dropped else [])]
    merged = join_sentences([text.rstrip(), join_sentences(additions, content_lang)], content_lang).strip()
    fitted, dropped = fit_prompt_to_budget(merged, max_chars)
    if dropped:
        notes.append(f"dropped_tail:{len(dropped)}")
    return fitted, notes


def _scrub_lock_phrase(text: str) -> str:
    value = str(text or "").strip()
    if not value:
        return ""
    if not value or _internal_label(value):
        return ""
    return value[:280]


def _continue_line(cfg: dict[str, Any], lang: str = "en") -> str:
    """Positive continue from THIS row's start_state — not prior Wan text."""
    start = cfg.get("start_state") if isinstance(cfg.get("start_state"), dict) else {}
    if start.get("pose") or start.get("facing") or start.get("seats"):
        return ""  # start_state lines cover opening; no generic prior-clip sentence
    if cfg.get("pose_holds") or cfg.get("beat_done") or cfg.get("already_done"):
        return phrase(_PHRASES, lang, "continue")
    return ""


def _ensure_crowd_state(cfg: dict[str, Any]) -> dict[str, Any]:
    state = cfg.get("crowd_state") if isinstance(cfg.get("crowd_state"), dict) else {}
    if state.get("disposition") or state.get("hold"):
        return state
    try:
        from jiuwenswarm.server.runtime.designer.pipeline.clip_story_state import (
            infer_crowd_state,
        )

        state = infer_crowd_state(
            cfg,
            events=[],
        )
        cfg["crowd_state"] = state
    except Exception:  # noqa: BLE001
        state = {}
    return state if isinstance(state, dict) else {}


def _continuity_story_lines(cfg: dict[str, Any], lang: str = "en") -> list[str]:
    """Opening holds from storyboard start_state + crowd + continue cue."""
    lines: list[str] = []
    try:
        from jiuwenswarm.server.runtime.designer.pipeline.storyboard_clip_state import (
            start_end_story_lines,
        )

        for line in start_end_story_lines(cfg, lang):
            text = sentence(line, lang)
            if text and not _internal_label(text):
                lines.append(text)
    except Exception:  # noqa: BLE001
        pass
    holds = [str(x).strip() for x in (cfg.get("pose_holds") or []) if str(x).strip()]
    this_action = str(cfg.get("clip_action") or cfg.get("action") or "")
    try:
        from jiuwenswarm.server.runtime.designer.pipeline.storyboard_clip_state import (
            _is_action_restatement,
        )
    except Exception:  # noqa: BLE001
        _is_action_restatement = None  # type: ignore[assignment]
    start = cfg.get("start_state") if isinstance(cfg.get("start_state"), dict) else {}
    start_pose = strip_phrase(str(start.get("pose") or ""))
    for hold in holds[:4]:
        text = sentence(hold, lang)
        if _is_action_restatement and _is_action_restatement(text, this_action):
            continue
        if start_pose and start_pose in text and any(start_pose in line for line in lines):
            continue
        if text and not _internal_label(text) and text not in lines:
            lines.append(text)

    crowd = _ensure_crowd_state(cfg)
    hold = _scrub_lock_phrase(str(crowd.get("hold") or ""))
    if hold and not _internal_label(hold):
        lines.append(sentence(hold, lang))

    cont = _continue_line(cfg, lang)
    if cont:
        lines.append(cont)
    return lines


def _wardrobe_for(token: str, cfg: dict, graph: dict | None, lang: str = "en") -> str:
    name = _name_for_id(token, graph)
    cid = cast_name_index(_analysis(graph)).get(name.casefold())
    for source in (cfg, (graph or {}).get("metadata") or {}):
        for field in ("costume_by_id", "wardrobe_lock", "costume_lock"):
            record = source.get(field)
            if isinstance(record, dict):
                detail = record.get(cid) or record.get(name)
                if isinstance(detail, str) and detail.strip():
                    return detail.strip()
            elif isinstance(record, str):
                for item in record.replace("；", ";").split(";"):
                    key, sep, detail = item.replace("：", ":").partition(":")
                    if sep and key.strip().casefold() in {name.casefold(), str(cid).casefold()}:
                        return detail.strip()
    # Older project files serialize named records in the production Bible.
    for line in str(((graph or {}).get("metadata") or {}).get("production_specs") or "").splitlines():
        label, _, value = line.partition(":")
        if label.removeprefix("- ").strip() == f"{cid}={name}":
            return value.partition("wardrobe=")[2].partition("]")[0].partition(",")[0].strip()
    return ""


def _cast_look(name: str, cfg: dict, graph: dict | None, *, partial: bool, attached: bool,
               lang: str, match_exposed_skin: bool = False) -> tuple[str, str]:
    """Read one appearance from the cast record, restricted to this shot's visible region."""
    from jiuwenswarm.server.runtime.designer.pipeline.clothing_lock import appearance, normalize_clothing_parts

    analysis = _analysis(graph)
    cid = cast_name_index(analysis).get(name.casefold())
    actor = next((ch for ch in analysis.get("characters") or [] if isinstance(ch, dict) and ch.get("id") == cid), {})
    parts = normalize_clothing_parts(actor.get("clothing_parts"))
    state = (cfg.get("cast_states") or {}).get(cid) or {}
    keys = state.get("visible_identity_attributes")
    identity = str(actor.get("description") or "")
    if partial or isinstance(keys, list) and keys:
        attrs = appearance(actor)
        selected = keys if isinstance(keys, list) else []
        identity = ", ".join(dict.fromkeys(attrs[k] for k in selected if isinstance(k, str) and k in attrs))
        # A missing region selection must not restore a full face or costume.
        tone = attrs.get("complexion") or attrs.get("skin_tone")
        if partial and match_exposed_skin and tone and tone not in identity:
            cue = f"如有皮肤露出，肤色为{tone}" if lang == "zh" else f"any exposed skin matches {tone}"
            identity = list_separator(lang).join(filter(None, (identity, cue)))
    slots = state.get("visible_slots")
    if partial or (state.get("visible_parts") and state.get("excluded_parts")):
        if isinstance(slots, list):
            if not slots:
                return identity, ""
            look = shot_wardrobe(name, cfg, graph, garment_slots=tuple(slots))
            return identity, look or ", ".join(parts[k] for k in slots if isinstance(k, str) and k in parts)
        if partial:
            legacy = "" if attached or state.get("visible_parts") else _wardrobe_for(name, cfg, graph, lang)
            return identity, shot_wardrobe(name, cfg, graph) or legacy
    look = shot_wardrobe(name, cfg, graph) or ", ".join(parts.values())
    return identity, look or ("" if attached else _wardrobe_for(name, cfg, graph, lang))


def clip_wardrobes(cfg: dict[str, Any], graph: dict[str, Any], covered: frozenset[str]) -> dict[str, str] | None:
    """Share the same visible appearance with the clip agent and the delivery prompt."""
    # Legacy graphs can have only numeric cast placeholders with no name mapping.
    # Their existing named locks cannot be matched to a visible person reliably.
    tokens = cfg.get("on_screen") or cfg.get("character_ids") or []
    if (tokens and all(str(t).startswith("char_") for t in tokens)
            and not (cfg.get("cast_names") or _analysis(graph).get("characters")
                     or cfg.get("occupancy") or cfg.get("offscreen"))):
        return None
    gone = {n.casefold() for n in exited_names(cfg, graph)}
    looks = {}
    partial = _partial_names(cfg, graph)
    for name in dict.fromkeys(on_screen_names(cfg, graph) + partial):
        if name.casefold() in gone:
            continue
        _, look = _cast_look(name, cfg, graph, partial=name in partial, attached=name.casefold() in covered,
                             lang=current_content_language())
        if look:
            looks[name] = look
    return looks


_SEAT_ZONES: dict[str, dict[str, str]] = {
    "en": {
        "center": "center frame",
        "left": "frame left",
        "right": "frame right",
        "foreground": "the foreground",
        "background": "the background",
    },
    "zh": {
        "center": "画面中央",
        "left": "画面左侧",
        "right": "画面右侧",
        "foreground": "前景",
        "background": "背景",
    },
}
def _internal_token(value: str) -> bool:
    return "_" in value and all(part.isalnum() for part in value.split("_"))



def _seat_text(value: Any) -> str:
    """Authored seat prose; snake_case placeholders and key=value lock syntax stay in config."""
    text = _scrub_lock_phrase(value) if isinstance(value, str) else ""
    if not text or "=" in text or _internal_token(text):
        return ""
    return text


def _seat_anchor_for(token: str, name: str, cfg: dict[str, Any], graph: dict[str, Any] | None) -> dict[str, Any]:
    blocking = cfg.get("blocking") if isinstance(cfg.get("blocking"), dict) else {}
    for pos in blocking.get("positions") or []:
        if not isinstance(pos, dict):
            continue
        who = str(pos.get("name") or _name_for_id(str(pos.get("character_id") or ""), graph) or "")
        if str(pos.get("character_id") or "") == token or who.casefold() == name.casefold():
            # Blocking pose mirrors cast_actions, which the cast sentence already states.
            return {k: v for k, v in pos.items() if k != "pose"}
    seats = cfg.get("seat_anchors") if isinstance(cfg.get("seat_anchors"), dict) else {}
    anchor = seats.get(token) if isinstance(seats.get(token), dict) else None
    if anchor is None:
        for key, value in seats.items():
            if isinstance(value, dict) and _name_for_id(str(key), graph).casefold() == name.casefold():
                return value
    if isinstance(anchor, dict):
        return anchor
    return {}


def _seat_for(token: str, cfg: dict[str, Any], graph: dict[str, Any] | None, lang: str = "en") -> str:
    """Where one cast member stands, rendered from structured seats; the raw positioning lock stays in config."""
    name = _name_for_id(token, graph) or str(token or "").strip()
    anchor = _seat_anchor_for(token, name, cfg, graph)
    if not anchor:
        return ""
    zh = lang == "zh"
    bits: list[str] = []
    place = _seat_text(anchor.get("pose")) or _seat_text(anchor.get("place")) or _seat_text(anchor.get("seat"))
    zone_key = str(anchor.get("zone") or "").strip().lower()
    zone = _SEAT_ZONES[lang].get(zone_key) or _seat_text(anchor.get("zone"))
    if place:
        bits.append(place)
    elif zone:
        bits.append(f"在{zone}" if zh else f"at {zone}")
    landmark = _seat_text(anchor.get("landmark"))
    if not landmark:
        blocking = cfg.get("blocking") if isinstance(cfg.get("blocking"), dict) else {}
        landmark = _seat_text(blocking.get("landmark"))
    if landmark:
        if zh:
            bits.append(f"靠近{landmark}")
        else:
            bits.append(f"near {landmark}" if landmark.lower().startswith("the ") else f"near the {landmark}")
    screen = _seat_text(anchor.get("screen"))
    if anchor.get("world_side") and (cfg.get("blocking") or {}).get("camera_facing"):
        projected = (cfg.get("screen_axis") or {}).get(anchor.get("character_id"))
        if projected:
            screen = f"{anchor['world_side']} ({projected.replace('_', ' ')})"
    if screen:
        bits.append(screen)

    def _ref_name(value: Any) -> str:
        """Resolve a declared cast ref (id or name) to a display name."""
        raw = str(value or "").strip()
        if not raw:
            return ""
        for char in _analysis(graph).get("characters") or []:
            if not isinstance(char, dict):
                continue
            if str(char.get("id") or "") == raw or str(char.get("name") or "") == raw:
                return str(char.get("name") or "").strip()
        # Unresolvable snake_case lock tokens are config, not prose.
        return "" if _internal_token(raw) else raw

    gaze = _ref_name(anchor.get("looks_at"))
    if gaze and gaze.casefold() != name.casefold():
        bits.append(f"看着{gaze}" if zh else f"looking at {gaze}")
    addressing = _ref_name(anchor.get("talks_to"))
    if addressing and addressing.casefold() != name.casefold():
        bits.append(f"正对{addressing}说话" if zh else f"addressing {addressing}")
    return ("，" if zh else ", ").join(bits)


def _action_for(token: str, cfg: dict[str, Any], graph: dict[str, Any] | None, fallback: str) -> str:
    """This cast member's authored action clause, verbatim.

    Empty when the storyboard action text already covers it (the action
    sentence leads the cast lines). The clause is never re-conjugated:
    gluing "is"/"正在" onto an unknown verb form produced "is sits" and
    "正在seated" macaronics.
    """
    actions = cfg.get("cast_actions") if isinstance(cfg.get("cast_actions"), dict) else {}
    name = _name_for_id(token, graph) or str(token or "").strip()
    beat = _storyboard_action_text(cfg, fallback).rstrip(".")

    def _raw_doing(line: str) -> str:
        text = str(line or "").strip().rstrip(".")
        if not text or _internal_label(text):
            return ""
        if beat and text.casefold() == beat.casefold():
            return ""
        return text[:240]

    for key, value in actions.items():
        if str(key) == token or _name_for_id(str(key), graph).casefold() == name.casefold():
            return _raw_doing(str(value or ""))
    return ""


def _partial_names(cfg: dict[str, Any], graph: dict[str, Any] | None) -> list[str]:
    occ = cfg.get("occupancy") if isinstance(cfg.get("occupancy"), dict) else {}
    ids = [
        str(x).strip()
        for x in (list(occ.get("partial") or []) + list(occ.get("background") or []))
        if str(x).strip()
    ]
    on = {n.casefold() for n in on_screen_names(cfg, graph)}
    explicit = {_name_for_id(cid, graph).casefold() for cid in occ.get("partial") or []}
    out: list[str] = []
    for token in ids:
        label = _name_for_id(token, graph)
        if label and label.casefold() not in on - explicit and label not in out:
            out.append(label)
    return out


def _on_screen_tokens(cfg: dict[str, Any]) -> list[str]:
    names = [str(x).strip() for x in (cfg.get("cast_names") or []) if str(x).strip()]
    if names:
        return names
    return [
        str(x).strip()
        for x in (cfg.get("on_screen") or cfg.get("character_ids") or [])
        if str(x).strip()
    ]


def _cast_form_for(token: str, name: str, graph: dict[str, Any] | None) -> str:
    """The character's declared cast_form (``group`` / ``single``), else ''."""
    for char in _analysis(graph).get("characters") or []:
        if not isinstance(char, dict):
            continue
        cid = str(char.get("id") or "")
        cname = str(char.get("name") or "")
        name_matches = bool(name) and cname.casefold() == name.casefold()
        if cid == token or cname == token or name_matches:
            return str(char.get("cast_form") or "").strip().lower()
    return ""


def _turnaround_cast(graph: dict[str, Any] | None) -> set[str]:
    """Casefolded ids and names of cast whose spec sheet is a front/side/back turnaround."""
    from jiuwenswarm.server.runtime.designer.pipeline.image_prompt_practice import (
        is_turnaround_sheet,
    )

    found: set[str] = set()
    for node in (graph or {}).get("nodes") or []:
        if not isinstance(node, dict) or node_pipeline(node) != NODE_ROLE_CHARACTER:
            continue
        cfg = node_config(node)
        if not is_turnaround_sheet(cfg):
            continue
        tokens = [
            cfg.get("character_id"),
            cfg.get("character_name"),
            *(cfg.get("character_ids") or []),
            *(cfg.get("character_names") or []),
        ]
        found.update(str(t).strip().casefold() for t in tokens if str(t or "").strip())
    return found


def _sheet_names(
    slots: list[ReferenceSlot] | None,
    graph: dict[str, Any] | None = None,
) -> frozenset[str]:
    """Names whose own sheet this call attaches, so their look is drawn not written."""
    return covered_names(slots, graph)


def _story_cast_sentence(
    *,
    who: str,
    image_word: str,
    wardrobe: str,
    seat: str,
    doing: str,
    in_scene: str,
    identity: str = "",
    visibility: str = "full",
    region: str = "",
    lang: str = "en",
    group: bool = False,
) -> str:
    """One cast member in positive story form (no negatives, no genre examples).

    The authored action clause follows verbatim as its own sentence — never
    glued onto an auxiliary verb whose tense would corrupt it.
    """
    zh = lang == "zh"
    subject = phrase(_PHRASES, lang, "cast_from" if image_word else "cast_name", who=who, image_word=image_word)
    if region:
        subject = f"仅可见{subject}的{region}" if zh else f"Only the {region} of {subject} is in frame"
    bits = [subject]
    if identity:
        bits.append(identity)
    if wardrobe:
        bits.append((("可见衣物：" if zh else "visible clothing: ") + wardrobe) if region else
                    phrase(_PHRASES, lang, "cast_wearing", wardrobe=wardrobe))
    if visibility == "full":
        bits.append(phrase(_PHRASES, lang, "cast_seat" if seat else "cast_in_scene", seat=seat, in_scene=in_scene))
    elif not region:
        bits.append(phrase(_PHRASES, lang, "cast_partial", in_scene=in_scene))
    text = ("，" if zh else ", ").join(bits)
    identity = text if text.endswith((".", "。")) else sentence(text, lang)
    out = identity
    if doing:
        if who and not _mentions_name(doing, who):
            # Name binds the clause; a CJK clause takes no space, Latin does.
            sep = "" if doing[:1] and "一" <= doing[0] <= "鿿" else " "
            doing = f"{who}{sep}{doing}"
        out = identity + ("" if zh else " ") + sentence(doing, lang)
    if group and visibility == "full":
        # A group plate holds distinct people; the shot must not read as one
        # synchronized body, so the variation clause rides with the group.
        out += ("" if zh else " ") + sentence(phrase(_PHRASES, lang, "group_variation"), lang)
    return out


def _ensemble_opening(cfg, graph, references, names, partial, lang, slots, family):
    """Bind the opening headcount and action cues to the actual numbered images."""
    states = cfg.get("cast_states") or {}
    if not references or ((cfg.get("occupancy") or {}).get("crowd_lock") or {}).get("present"):
        return []
    people = {(_name_for_id(cid, graph) or cid).casefold(): state
              for cid, state in states.items() if isinstance(state, dict)}
    marks = [people.get(name.casefold(), {}).get("mark_index") for name in names]
    if (not names or any(type(i) is not int or i <= 0 for i in marks)
            or len(set(marks)) != len(names)
            or any(name.casefold() not in references for name in names + partial)):
        return []
    roster = []
    zh = lang == "zh"
    for mark, who in sorted(zip(marks, names)):
        ref = references[who.casefold()]
        _, outfit = _cast_look(who, cfg, graph, partial=False, attached=True, lang=lang)
        roster.append(f"{mark}. {who} ({ref}{', ' + outfit if outfit else ''})")
    title = (f"首帧必须且只能出现{len(names)}名完整人物，按站位编号各一人" if zh else
             f"First frame: exactly {len(names)} distinct people in view, one at each numbered mark")
    lines = [sentence(title + ": " + "; ".join(roster), lang)]
    for slot in slots:
        if not slot.panels:
            continue
        members = [p.label for p in slot.panels]
        if not all(member in names for member in members):
            continue
        image = _image_word(slot.index, family)
        subjects = list_separator(lang).join(members)
        cue = (f"{image}中的{subjects}是不同的人，每人单独占一个站位" if zh else
               f"{image} shows {len(members)} different people together: {subjects}. "
               "Keep each in a separate visible position")
        lines.append(sentence(cue, lang))
    actions = {}
    for cid in states:
        who = _name_for_id(cid, graph)
        if who in names:
            action = _action_for(cid, cfg, graph, "")
            if action:
                actions.setdefault(action, []).append(who)
    for action, actors in actions.items():
        subject = list_separator(lang).join(actors)
        if len(actors) == 1:
            subject += f" ({references[actors[0].casefold()]})"
        else:
            subject += "：" if zh else " (each):"
        lines.append(sentence(f"{subject} {action}", lang))
    for who in partial:
        state = people.get(who.casefold(), {})
        part = state.get("visible_parts")
        if not part:
            return []
        ref = references[who.casefold()]
        outfit = state.get("wardrobe_override")
        identity = ""
        if family in {"wan", "seedance"}:
            identity, _ = _cast_look(who, cfg, graph, partial=True, attached=True, lang=lang,
                                     match_exposed_skin=True)
        if zh:
            rule = f"{who}（{ref}）不占站位，只拍{part}"
            if outfit:
                rule += f"，仅穿{outfit}，忽略参考图的服装"
        else:
            rule = f"{who} ({ref}) stays outside the lineup. Show only {str(part).removesuffix(' only')}"
            if outfit:
                rule += f". Visible wardrobe: {outfit}. Ignore the clothing in {ref}"
        if identity:
            rule += (f"。仅匹配{ref}中{who}的可见特征：{identity}" if zh else
                     f". Match only the visible features of {who} in {ref}: {identity}")
        excluded = state.get("excluded_parts")
        if excluded:
            rule += (f"。始终利用遮挡或画框边缘隐藏{excluded}" if zh else
                     f". Keep these out of view throughout: {excluded}")
        lines.append(sentence(rule, lang))
    return lines


def compose_practice_prompt(
    *,
    cfg: dict[str, Any] | None,
    graph: dict[str, Any] | None = None,
    action: str = "",
    camera: str = "",
    model: str | None = None,
    slots: list[ReferenceSlot] | None = None,
) -> str:
    """Story-form video prompt: only present cast; omit exited until they return.

    With ``slots`` (the images attached to the call) every image number comes
    from the attach order, and a member or scene without an attached image is
    named without one. Without slots the prompt is a seed for a call whose
    files are not known yet, and cast/scene are numbered in Wan attach order.
    The place itself is named by the reference binding appended at call time.
    """
    cfg = cfg if isinstance(cfg, dict) else {}
    model_name = _video_name(model or (cfg.get("discovered_reference_model") if slots is not None else None))
    family = active_video_family(model_name)
    gone_names = {n.casefold() for n in exited_names(cfg, graph)}
    tokens = [
        t
        for t in _on_screen_tokens(cfg)
        if _name_for_id(t, graph).casefold() not in gone_names
    ]
    names = [n for n in on_screen_names(cfg, graph) if n.casefold() not in gone_names]
    lang = current_content_language()
    zh = lang == "zh"
    partial = [who for who in _partial_names(cfg, graph) if who.casefold() not in gone_names]
    visible = {who.casefold() for who in names + partial}
    # Address the same identity in the action, turnaround instructions and
    # final binding. Two turnarounds can occupy a single numbered image.
    cast_references = {}
    for slot in slots or []:
        if slot.role != "character":
            continue
        word = _image_word(slot.index, family)
        if not slot.panels:
            for alias in covered_names([slot], graph):
                cast_references.setdefault(alias, word)
            continue
        for number, panel in enumerate(slot.panels, 1):
            member = replace(slot, label=panel.label, node_id=panel.node_id, panels=())
            panel_word = f"{word}从左到右第{number}格" if zh else f"panel {number} from the left of {word}"
            for alias in covered_names([member], graph):
                cast_references.setdefault(alias, panel_word)
    if slots is None:
        scene_word = _image_word(len(tokens) + 1, family)
        extras: list[tuple[str, str]] = []
    else:
        scene = scene_slot(slots)
        scene_word = _image_word(scene.index, family) if scene is not None else ""
        extras = [
            (_image_word(slot.index, family), slot.label)
            for slot in slots
            if slot.role in {"upload", "other"}
        ]
    in_scene = (
        phrase(_PHRASES, lang, "in_scene_ref", scene_word=scene_word)
        if scene_word
        else phrase(_PHRASES, lang, "in_scene_plain")
    )

    def cast_word(position: int, who: str) -> str:
        if slots is None:
            return _image_word(position, family)
        return cast_references.get(who.casefold(), "")

    # Use one indexed cast description even if all the cards fit individually.
    sentences = _ensemble_opening(cfg, graph, cast_references, names, partial, lang, slots, family)
    numbered = bool(sentences)
    continuous = numbered and (model_name.startswith("wan3.") or family == "seedance")
    # Establish framing and the opening pose before describing changes. Leave
    # other models' ordering and the user's own prompt untouched.
    opening = []
    continuity = _continuity_story_lines(cfg, lang)
    cam = strip_phrase(camera or cfg.get("camera") or "")
    if continuous:
        if cam and not _internal_label(cam):
            opening.append(sentence(("一个连续镜头，保持指定构图：" if zh else
                                     "One continuous shot. Keep this framing throughout: ") + cam, lang))
        pose = strip_phrase(str((cfg.get("start_state") or {}).get("pose") or ""))
        if pose and sentence(pose, lang) in continuity:
            continuity.remove(sentence(pose, lang))
            opening.append(sentence(("开场姿态：" if zh else "Opening hold: ") + pose, lang))
    bible = cfg.get("scene_specs") if isinstance(cfg.get("scene_specs"), dict) else {}
    objects = bible.get("objects") if isinstance(bible.get("objects"), list) else []
    props = [
        _scrub_lock_phrase(str(x))
        for x in objects[:4]
        if str(x).strip() and not _internal_label(str(x))
    ]
    props = [p for p in props if p]
    tod_lock = cfg.get("time_of_day_lock") if isinstance(cfg.get("time_of_day_lock"), dict) else {}
    tod_locked = str((tod_lock or {}).get("time_of_day") or "").strip()
    tod_sent = _time_of_day_sentence(cfg, lang)
    room_in_plate = bool(scene_word)
    # A scene sheet already shows the room; only a locked time of day still
    # needs to be stated, because the hour is not always readable from the plate.
    keep_tod = bool(tod_sent) and (tod_locked or not room_in_plate)
    if keep_tod:
        sentences.append(tod_sent)
    elif not room_in_plate:
        lighting = _scrub_lock_phrase(str(bible.get("lighting") or ""))
        lighting = strip_phrase(localized_lighting(lighting, lang))
        desc_bits = [b for b in (lighting, list_separator(lang).join(props) if props else "") if b]
        if desc_bits:
            sentences.append(
                phrase(_PHRASES, lang, "scene_description", desc=("；" if zh else "; ").join(desc_bits))
            )
    if props and keep_tod and not room_in_plate:
        sentences.append(phrase(_PHRASES, lang, "props_in_view", props=list_separator(lang).join(props)))

    for line in continuity:
        if line and line not in sentences:
            sentences.append(line)

    # The storyboard's own action text always leads the cast lines: it carries
    # the causal order and any enumerated content (props, groups, icons).
    # Per-cast clauses below only anchor it to reference images — they are a
    # complement, never a replacement, so this sentence is never dropped.
    action_text = _storyboard_action_text(cfg, action)
    if gone_names and action_text:
        # Never promote a departed actor's separate stage direction to an action.
        action_text = "; ".join(part.strip() for part in action_text.replace("；", ";").split(";")
                                if not any(_mentions_name(part, name) for name in gone_names))
    if action_text:
        action_sentence = sentence(action_text, lang)
        if action_sentence not in sentences:
            sentences.append(action_sentence)

    from jiuwenswarm.server.runtime.designer.pipeline.storyboard_clip_state import hand_label

    analysis = _analysis(graph)
    cast = cast_name_index(analysis)
    props_by_id = {obj["id"]: obj.get("name") or obj["id"] for obj in analysis.get("movable_props") or []
                   if isinstance(obj, dict) and obj.get("id")}

    from jiuwenswarm.server.runtime.designer.pipeline.scene_scope import absent_props

    excluded = absent_props(cfg)
    places = {}
    for scene in analysis.get("scenes") or []:
        if isinstance(scene, dict) and scene.get("id") == cfg.get("setting_id"):
            sid = scene["id"]
            places[sid] = scene.get("name") or ""
            anchors = scene.get("anchors") or {}
            if isinstance(anchors, dict):
                places.update(anchors)
                places.update({f"{sid}.{key}": value for key, value in anchors.items()})

    def assignments(snapshot: dict, *, endpoint: bool = False) -> list[str]:
        owners = snapshot.get("prop_owners") or {}
        lines = []
        for prop, owner in owners.items():
            if prop in excluded:
                continue
            cid = cast.get(str(owner).casefold())
            who = _name_for_id(cid, graph) if cid else props_by_id.get(owner, places.get(owner, owner))
            if cid and who.casefold() not in visible:
                continue
            ref = cast_references.get(who.casefold()) if cid and who not in partial else ""
            hand = (snapshot.get("prop_hands") or {}).get(prop) if cid else ""
            if hand:
                hand = str(hand).removeprefix(f"{cid} ").strip()
            details = [who, ref, hand_label(hand, zh) if hand else ""]
            # Keep object orientation and location attached to the prop, not its holder.
            label = props_by_id.get(prop, prop)
            if endpoint:
                for key in ("prop_states", "prop_locations"):
                    value = (snapshot.get(key) or {}).get(prop)
                    if value:
                        label += f" ({places.get(value, value)})"
            lines.append(f"{label}: " + " ".join(
                str(places.get(v, v)) for v in details if v
            ))
        if endpoint:
            for key in ("prop_states", "prop_locations"):
                lines.extend(f"{props_by_id.get(prop, prop)}: {places.get(value, value)}" for prop, value in
                             (snapshot.get(key) or {}).items() if prop not in owners and prop not in excluded)
        return lines

    def owners_line(state: str, label: str, destination: list[str]) -> None:
        snapshot = cfg.get(state) or {}
        lines = assignments(snapshot, endpoint=True)
        lines.extend(f"{name} {value}" for name, value in (snapshot.get("fixture_states") or {}).items())
        if lines:
            destination.append(f"{label}: {', '.join(lines)}.")

    from jiuwenswarm.server.runtime.designer.pipeline.storyboard_clip_state import visible_region

    regions = {}
    positions = {}
    for cid, item in (cfg.get("cast_states") or {}).items():
        if not isinstance(item, dict) or _name_for_id(cid, graph) not in names + partial:
            continue
        who = _name_for_id(cid, graph) or cid
        if item.get("position"):
            positions.setdefault(str(item["position"]), []).append((item.get("mark_index"), who))
        dest = item.get("destination_anchor_id")
        if isinstance(dest, str) and dest in places:
            sentences.append(sentence(f"{who} {'终点' if zh else 'destination'}: {places[dest]}", lang))
        part = visible_region(item.get("visible_parts"))
        if part and who in partial:
            regions[who] = part
        elif part and not numbered:
            label = ("仅可见" if zh else "only visible") if item.get("excluded_parts") else ("可见" if zh else "visible")
            sentences.append(sentence(f"{who} {label}: {part}", lang))
        if not numbered and item.get("excluded_parts"):
            sentences.append(sentence(f"{who} {'始终在画外' if zh else 'keep outside frame'}: {item['excluded_parts']}", lang))
    for place, group in positions.items():
        if len(group) > 1 and all(_mentions_name(place, name) for _, name in group):
            sentences.append(sentence(place, lang))
            continue
        if all(type(rank) is int for rank, _ in group):
            group.sort(key=lambda pair: pair[0])
        else:
            group.sort(key=lambda pair: (names + partial).index(pair[1]))
        roster = list_separator(lang).join(name for _, name in group)
        if len(group) > 1:
            roster = ("依次分列" if zh else "Distinct places in order: ") + roster
        sentences.append(sentence(f"{roster}: {place}", lang))

    path = cfg.get("walk_path")
    if isinstance(path, str) and path.strip():
        sentences.append(sentence(path, lang))
    owners_line("start_state", "开场道具归属" if zh else "Opening prop holders", opening if continuous else sentences)
    previous = assignments(cfg.get("start_state") or {}) if continuous else []
    for beat in cfg.get("state_beats") or []:
        if not isinstance(beat, dict):
            continue
        details = [str(beat.get("action") or "")]
        for cid, part in (beat["visible_parts"] if isinstance(beat.get("visible_parts"), dict) else {}).items():
            if visible_region(part) and _name_for_id(cid, graph).casefold() in visible:
                details.append(f"{_name_for_id(cid, graph) or cid}: {part}")
        held = assignments(beat)
        details.extend(item for item in held if item not in previous)
        if continuous:
            previous = held
        detail = ", ".join(filter(None, details))
        if detail:
            sentences.append(sentence(f"{beat.get('time') or ''} {detail}".strip(), lang))
    owners_line("end_state", "结束道具归属" if zh else "Closing prop holders", sentences)

    turnaround = _turnaround_cast(graph)
    turnaround_words: list[str] = []
    for index, token in enumerate([] if numbered else tokens + partial, start=1):
        who = _name_for_id(token, graph) or str(token)
        limited = index > len(tokens)
        if who.casefold() in gone_names or (not limited and who in partial):
            continue
        image_word = "" if limited and slots is None else cast_word(index, who)
        known_turnaround = token.casefold() in turnaround or who.casefold() in turnaround
        if not limited and image_word and known_turnaround and image_word not in turnaround_words:
            turnaround_words.append(image_word)
        identity, wardrobe = _cast_look(who, cfg, graph, partial=limited, attached=bool(image_word and slots), lang=lang)
        sentences.append(
            _story_cast_sentence(
                who=who,
                image_word=image_word,
                identity=identity,
                wardrobe=wardrobe,
                seat="" if limited else _seat_for(token, cfg, graph, lang),
                doing=_action_for(token, cfg, graph, "" if limited else action),
                in_scene=in_scene,
                visibility="partial" if limited else "full",
                region=regions.get(who, ""),
                lang=lang,
                group=_cast_form_for(token, who, graph) == "group",
            )
        )
    if turnaround_words:
        sentences.append(
            phrase(
                _PHRASES,
                lang,
                "turnaround_refs",
                images=list_separator(lang).join(turnaround_words),
            )
        )

    for word, label in extras:
        sentences.append(phrase(_PHRASES, lang, "connected_still", word=word, label=label))

    # Still-in-setting offscreen: only if they speak this shot (heard). Never name exited.
    speakers = _speaker_names(cfg, graph)
    for who in offscreen_names(cfg, graph):
        if who.casefold() in gone_names or who.casefold() in visible:
            continue
        if who.casefold() not in speakers:
            # Omitted from the call — occupancy lock stays on the node.
            continue
        sentences.append(
            phrase(_PHRASES, lang, "offscreen_heard", who=who, in_scene=in_scene)
        )

    if cam and not _internal_label(cam):
        if scene_word and cfg.get("setting_id"):
            sentences.append((f"{scene_word}仅提供空间布局，按本镜头机位投影，只显示视野内的物体。" if zh else
                              f"Use {scene_word} for geography. Reproject fixed landmarks from this camera, "
                              "showing only those in view."))
    if cam and not _internal_label(cam) and not continuous:
        if zh:
            sentences.append(phrase(_PHRASES, lang, "camera", cam=cam))
        elif cam.lower().startswith("the camera"):
            sentences.append(cam + ".")
        else:
            sentences.append(
                f"The camera {cam[0].lower() + cam[1:] if cam[:1].isupper() else cam}."
            )

    sentences.extend(_speech_lines(cfg, graph, names + partial, lang))
    lang_sent = _language_sentence(cfg, lang)
    if lang_sent:
        sentences.append(lang_sent)
    music = _music_line(cfg, lang, graph)
    if music:
        sentences.append(music)
    sound = _sound_line(cfg, lang)
    if sound:
        sentences.append(sound)
    look = _style_phrase(cfg)
    if look and not _internal_label(look):
        sentences.append(sentence(look, lang))

    text = join_sentences([s for s in opening + sentences if s and not _internal_label(s)], lang)
    text = " ".join(text.split()).replace(" .", ".")
    text, _cov_notes = ensure_story_lock_coverage(text, cfg, graph=graph)
    return text


def _prompt_origin(cfg: dict[str, Any] | None) -> str:
    cfg = cfg if isinstance(cfg, dict) else {}
    generate = cfg.get("generate") if isinstance(cfg.get("generate"), dict) else {}
    return str(generate.get("prompt_origin") or "").strip()


def resolve_user_origin_prompt(cfg: dict[str, Any] | None, fallback: str = "") -> str:
    """Resolve toolbar/user prompt authority for media calls.

    Beat authority for user edits is the durable user surface — never the last
    stamped API body (``last_wan_prompt`` / ``last_approved_prompt``). Prefer
    ``user_edit_prompt`` and regenerate_packet (what the toolbar wrote) over
    ``generate.prompt``, which is often a prior practice rewrite and would
    silently drop Film-shot facts (e.g. \"blue car\").

    A non-empty ``user_edit_prompt`` wins even if ``prompt_origin`` lagged behind
    the toolbar write (image + video regenerate).
    """
    cfg = cfg if isinstance(cfg, dict) else {}
    edit = str(cfg.get("user_edit_prompt") or "").strip()
    if edit:
        return edit
    if _prompt_origin(cfg) != "user":
        return ""
    generate = cfg.get("generate") if isinstance(cfg.get("generate"), dict) else {}
    packet = cfg.get("regenerate_packet") if isinstance(cfg.get("regenerate_packet"), dict) else {}
    for candidate in (
        packet.get("prompt"),
        cfg.get("prompt"),
        generate.get("prompt"),
        fallback,
    ):
        text = str(candidate or "").strip()
        if text:
            return text
    return ""


def resolve_still_call_prompt(cfg: dict[str, Any] | None, fallback: str = "") -> str:
    """Still/image call authority: durable user text, else the LLM-supplied prompt.

    No hard-coded practice rewrite. Never prefer ``last_wan`` / ``last_approved``.
    """
    user = resolve_user_origin_prompt(cfg, "")
    if user:
        return user
    return str(fallback or "").strip()
