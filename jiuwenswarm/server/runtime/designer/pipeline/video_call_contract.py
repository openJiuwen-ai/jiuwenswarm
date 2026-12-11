# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Deterministic preparation of authored video prompts, without semantic review."""

from __future__ import annotations

from typing import Any

from jiuwenswarm.server.runtime.designer.pipeline.content_language import current_content_language

CLIP_AUDIO_CLAUSE_KEY = "clip_audio_clause"

_CLIP_AUDIO_CLAUSES: dict[str, dict[str, str]] = {
    "en": {
        "silent": "Sound: silent — no dialogue, no effects, no music.",
        "no_music": "No music, no score, no underscore, no ambient music bed.",
    },
    "zh": {
        "silent": "声音：静音，无对白、无音效、无音乐。",
        "no_music": "不要配乐、不要背景音乐、不要氛围音床。",
    },
}


def _resolve_clip_audio_policy(
    cfg: dict[str, Any] | None,
    graph: dict[str, Any] | None = None,
) -> str:
    cfg_map = cfg if isinstance(cfg, dict) else {}
    policy = str(cfg_map.get("audio_policy") or "").strip().lower()
    if policy:
        return policy
    meta = (graph or {}).get("metadata") if isinstance(graph, dict) else None
    if isinstance(meta, dict):
        intent = meta.get("audio_intent")
        if isinstance(intent, dict) and str(intent.get("policy") or "").strip():
            return str(intent["policy"]).strip().lower()
        analysis = meta.get("script_analysis")
        if isinstance(analysis, dict):
            audio = analysis.get("audio")
            if isinstance(audio, dict) and str(audio.get("policy") or "").strip():
                return str(audio["policy"]).strip().lower()
    return ""


def render_clip_audio_clause(
    cfg: dict[str, Any] | None,
    graph: dict[str, Any] | None = None,
    *,
    lang: str | None = None,
) -> str:
    """Deterministic clip audio constraint: silent on silent films, otherwise no music."""
    chosen_lang = lang or current_content_language()
    bucket = _CLIP_AUDIO_CLAUSES.get(chosen_lang, _CLIP_AUDIO_CLAUSES["en"])
    if _resolve_clip_audio_policy(cfg, graph) == "silent":
        return bucket["silent"]
    return bucket["no_music"]


def strip_clip_audio_clause(prompt: str, cfg: dict[str, Any]) -> str:
    """``prompt`` without a standalone clip audio paragraph this node previously appended."""
    text = str(prompt or "").strip()
    previous = str(cfg.get(CLIP_AUDIO_CLAUSE_KEY) or "").strip()
    if not previous or not text:
        return text
    paragraphs = [part.strip() for part in text.split("\n\n") if part.strip()]
    kept = [part for part in paragraphs if part != previous]
    if len(kept) == len(paragraphs):
        return text
    return "\n\n".join(kept)


def append_clip_audio_clause(
    prompt: str,
    *,
    cfg: dict[str, Any],
    graph: dict[str, Any] | None = None,
    lang: str | None = None,
) -> str:
    """Append the deterministic no-music / silent clause idempotently (zero regex)."""
    text = strip_clip_audio_clause(prompt, cfg)
    clause = render_clip_audio_clause(cfg, graph, lang=lang)
    if not clause or clause.casefold() in text.casefold():
        cfg.pop(CLIP_AUDIO_CLAUSE_KEY, None)
        return text
    cfg[CLIP_AUDIO_CLAUSE_KEY] = clause
    return f"{text}\n\n{clause}".strip()


def prepare_video_prompt(
    prompt: str,
    *,
    cfg: dict[str, Any] | None = None,
    graph: dict[str, Any] | None = None,
) -> str:
    """Preserve authored prose and append explicitly assigned dialogue if absent.

    This checks the prompt's type and presence, not its narrative, language,
    wardrobe, staging, or similarity to storyboard prose. Dialogue uses exact
    containment only; it never causes replacement of the authored prompt.
    """
    cfg = cfg if isinstance(cfg, dict) else {}
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("Video prompt must be a non-empty string")
    text = prompt.strip()
    metadata = (graph or {}).get("metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    analysis = metadata.get("script_analysis")
    analysis = analysis if isinstance(analysis, dict) else {}
    names = {
        str(c.get("id")): str(c.get("name") or c.get("id"))
        for c in analysis.get("characters") or []
        if isinstance(c, dict) and c.get("id")
    }
    audio = metadata.get("audio_intent") or analysis.get("audio_intent") or {}
    if (cfg.get("include_speech") is False or
            (cfg.get("include_speech") is not True and audio.get("policy") in {"diegetic_only", "silent"}
             and audio.get("include_speech") is False)):
        return text
    by_character = cfg.get("speech_by_character")
    if by_character is not None and not isinstance(by_character, dict):
        raise ValueError("speech_by_character must be an object")
    dialogue = list((by_character or {}).items())
    if not dialogue:
        line = cfg.get("speech_line")
        if line is None:
            line = ""
        if not isinstance(line, str):
            raise ValueError("Video dialogue must be a string")
        # speech_line_from_by_character serializes entries as "id: line | id: line".
        parts = [part.partition(": ") for part in line.split(" | ")]
        if parts and all(separator and speaker in names for speaker, separator, _ in parts):
            dialogue = [(speaker, words) for speaker, _, words in parts]
        else:
            dialogue = [("", line)]
    for speaker, line in dialogue:
        if not isinstance(line, str):
            raise ValueError("Video dialogue must be a string")
        line = line.strip()
        if not line or line in text:
            continue
        who = names.get(str(speaker), str(speaker))
        if current_content_language() == "zh":
            label = f"{who}：" if who else ""
            text += f'\n\n对白：{label}“{line}”'
        else:
            label = f"{who}: " if who else ""
            text += f'\n\nDialogue: {label}"{line}"'
    return text
