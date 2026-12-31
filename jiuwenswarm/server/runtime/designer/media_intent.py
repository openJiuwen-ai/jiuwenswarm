# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Read the video format a user asked for in their first prompt.

A short structured LLM call reads aspect ratio, resolution, and total runtime,
including indirect wording ("抖音竖版", "a minute and a half"). Literal format tokens
below only fill fields the model call could not answer. Fields the user did
not state stay ``None``; ``media_settings_from_intent`` turns those into the
video model's defaults. The runtime is a planning target for the storyboard
only and is not stored as a canvas setting.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, replace

from jiuwenswarm.server.runtime.designer.media_settings import (
    ImageSettings,
    VideoSettings,
    snap_image_ratio,
)
from jiuwenswarm.server.runtime.designer.pipeline.image_capacity import (
    ImageModelCapacity,
    active_image_capacity,
)
from jiuwenswarm.server.runtime.designer.pipeline.model_capacity import (
    VideoModelCapacity,
    active_video_capacity,
    default_ratio,
    snap_ratio,
    snap_resolution,
)

logger = logging.getLogger(__name__)

INTENT_RATIOS = ("21:9", "16:9", "3:2", "4:3", "1:1", "3:4", "2:3", "9:16")
INTENT_RESOLUTIONS = ("480p", "720p", "768p", "1080p", "2k", "4k")
_MAX_FILM_SEC = 3600


@dataclass(frozen=True)
class MediaIntent:
    aspect_ratio: str | None = None
    resolution: str | None = None
    film_duration_sec: int | None = None
    generate_scene_cards: bool | None = None


def _numbers(text: str):
    """Yield decimal measurements and the following unit, keeping whole numeric tokens."""
    from itertools import groupby

    body = str(text or "").casefold()
    start = 0
    for numeric, group in groupby(body, lambda ch: ch.isdecimal() or ch == "."):
        part = "".join(group)
        end = start + len(part)
        if numeric and len(part) <= 10 and part.replace(".", "", 1).isdecimal():
            yield part, body[end:].lstrip()
        start = end


def prompt_ratio(text: str) -> str | None:
    from jiuwenswarm.server.runtime.designer.pipeline.source_requirements import _mentions_name

    for width, tail in _numbers(text):
        if tail.startswith((":", "：", "x")):
            right = tail[1:].lstrip()
            height = right[:len(right) - len(right.lstrip("0123456789"))]
            candidate = f"{width}:{height}"
            if candidate in INTENT_RATIOS:
                return candidate
    labels = {
        "9:16": ("vertical", "tiktok", "reels", "shorts", "portrait video", "竖屏", "竖版", "竖向"),
        "21:9": ("cinemascope", "ultrawide", "ultra-wide", "宽银幕"),
        "1:1": ("square frame", "square video", "square format", "方形", "正方形"),
        "16:9": ("horizontal", "landscape video", "widescreen", "横屏", "横版"),
    }
    return next((ratio for ratio, cues in labels.items() if any(_mentions_name(text, c) for c in cues)), None)


def prompt_resolution(text: str) -> str | None:
    for number, tail in _numbers(text):
        candidate = number + tail[:1]
        if candidate in INTENT_RESOLUTIONS and not (tail[1:2].isascii() and tail[1:2].isalnum()):
            return candidate
    return None


def prompt_duration_sec(text: str) -> int | None:
    durations, compact = [], []
    for number, tail in _numbers(text):
        unit = tail.lstrip("-– ").partition(" ")[0].strip(".,;:!?")
        if unit.startswith("分钟") or unit in {"minutes", "minute", "mins", "min"}:
            seconds = round(float(number) * 60)
        elif unit.startswith("秒") or unit in {"seconds", "second", "secs", "sec"}:
            seconds = round(float(number))
        elif unit == "s" and 2 <= float(number) <= 120:
            compact.append(round(float(number)))
            continue
        else:
            continue
        if 1 <= seconds <= _MAX_FILM_SEC:
            durations.append(seconds)
    return max(durations or compact, default=None)


def literal_media_intent(prompt: str) -> MediaIntent:
    return MediaIntent(
        aspect_ratio=prompt_ratio(prompt),
        resolution=prompt_resolution(prompt),
        film_duration_sec=prompt_duration_sec(prompt),
    )


def _intent_system() -> str:
    return (
        "You read a video request and report the requested output format and scene assets. "
        "Output ONLY one JSON object: "
        '{"aspect_ratio": null, "resolution": null, "film_duration_sec": null, "generate_scene_cards": null}. '
        "Set generate_scene_cards=false only when the user excludes all generated scene sheets "
        "or restricts visuals to existing uploads. Keep null for individual location exceptions. "
        f"aspect_ratio is one of {list(INTENT_RATIOS)} or null. "
        f"resolution is one of {list(INTENT_RESOLUTIONS)} or null. "
        "film_duration_sec is the total runtime in whole seconds or null. "
        "Use null unless the user states the value or names a format that fixes it: "
        "vertical / 竖屏 / TikTok / Reels / Shorts / phone full screen = 9:16; "
        "横屏 / landscape = 16:9; cinemascope / 宽银幕 = 21:9; square = 1:1. "
        "'a minute and a half' = 90; 'half a minute' = 30. "
        "Never infer a format from the story, subject, or genre."
    )


def _parse_llm_intent(text: str) -> MediaIntent:
    from jiuwenswarm.server.runtime.designer.script_analysis import _extract_json_object

    parsed = _extract_json_object(text) or {}
    ratio = str(parsed.get("aspect_ratio") or "").strip()
    resolution = str(parsed.get("resolution") or "").strip().lower()
    raw_duration = parsed.get("film_duration_sec")
    duration = None
    if isinstance(raw_duration, (int, float)) and not isinstance(raw_duration, bool):
        duration = int(round(raw_duration))
        if not 1 <= duration <= _MAX_FILM_SEC:
            duration = None
    return MediaIntent(
        aspect_ratio=ratio if ratio in INTENT_RATIOS else None,
        resolution=resolution if resolution in INTENT_RESOLUTIONS else None,
        film_duration_sec=duration,
        generate_scene_cards=False if parsed.get("generate_scene_cards") is False else None,
    )


def _merge(primary: MediaIntent, fallback: MediaIntent) -> MediaIntent:
    return replace(
        primary,
        aspect_ratio=primary.aspect_ratio or fallback.aspect_ratio,
        resolution=primary.resolution or fallback.resolution,
        film_duration_sec=primary.film_duration_sec or fallback.film_duration_sec,
    )


async def extract_media_intent(prompt: str, *, timeout_sec: float = 30.0) -> MediaIntent:
    """Format the user asked for. Model call first, literal tokens for unanswered fields."""
    text = str(prompt or "").strip()
    fallback = literal_media_intent(text)
    if not text:
        return fallback
    from jiuwenswarm.server.runtime.designer.model_tools import call_model_tool, model_text_or_raise

    try:
        result = await asyncio.wait_for(
            call_model_tool(
                prompt=json.dumps({"user_prompt": text[:3000]}, ensure_ascii=False),
                system=_intent_system(),
                max_tokens=512,
            ),
            timeout=timeout_sec,
        )
        llm = _parse_llm_intent(model_text_or_raise(result))
    except Exception:  # noqa: BLE001
        logger.info("Media intent model call failed; using prompt patterns only", exc_info=True)
        return fallback
    return _merge(llm, fallback)


def media_settings_from_intent(
    intent: MediaIntent,
    capacity: VideoModelCapacity | None = None,
    image_capacity: ImageModelCapacity | None = None,
) -> tuple[VideoSettings, ImageSettings]:
    """Canvas settings for a new graph. Unstated fields take the model defaults.

    Stills start at the video ratio so scene plates frame like the clips; the
    two settings are edited separately afterwards.
    """
    cap = capacity or active_video_capacity()
    image_cap = image_capacity or active_image_capacity()
    video = VideoSettings(
        aspect_ratio=snap_ratio(intent.aspect_ratio, cap) if intent.aspect_ratio else default_ratio(cap),
        resolution=snap_resolution(intent.resolution or "", cap),
    )
    return video, ImageSettings(
        aspect_ratio=snap_image_ratio(video.aspect_ratio),
        resolution=image_cap.default_resolution,
    )
