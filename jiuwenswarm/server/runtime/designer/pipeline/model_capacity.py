# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Duration, resolution, and reference limits for the configured video model.

Canvas settings use the same model contract as the video request adapter.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from jiuwenswarm.server.runtime.designer.pipeline.video_limits import VideoLimits, video_limits
from jiuwenswarm.common.minimax_video_models import MiniMaxH3Variant, minimax_h3_variant


@dataclass(frozen=True)
class VideoModelCapacity:
    model_id: str
    provider: str
    min_sec: int
    max_sec: int
    default_sec: int
    resolutions: tuple[str, ...]
    default_resolution: str
    max_reference_images: int
    supports_reference_images: bool
    ratios: tuple[str, ...] = ("21:9", "16:9", "4:3", "1:1", "3:4", "9:16")

    limits: VideoLimits | None = None

    def as_dict(self) -> dict[str, Any]:
        result = {
            "model_id": self.model_id,
            "provider": self.provider,
            "min_sec": self.min_sec,
            "max_sec": self.max_sec,
            "default_sec": self.default_sec,
            "resolutions": list(self.resolutions),
            "default_resolution": self.default_resolution,
            "max_reference_images": self.max_reference_images,
            "supports_reference_images": self.supports_reference_images,
            "ratios": list(self.ratios),
        }
        if self.limits:
            result.update(
                supported_durations=list(self.limits.durations),
                supports_character_panels=self.limits.supports_character_panels,
                max_reference_videos=self.limits.videos if self.provider == "dashscope" else 0,
                provider_reference_images=self.limits.provider_images,
                provider_reference_videos=self.limits.provider_videos,
                max_total_input_video_seconds=self.limits.total_input_seconds,
                max_prompt_length=self.limits.prompt_chars, prompt_length_unit=self.limits.prompt_unit,
                prompt_limit_source="provider" if self.limits.provider_prompt else "application",
                prompt_advice=self.limits.prompt_advice,
                combined_reference_limit=self.limits.combined_refs, max_seconds_with_video=self.limits.motion_output_max,
                max_seconds_with_stills=self.limits.still_output_max, input_video_seconds=self.limits.input_seconds,
                max_input_plus_output_seconds=self.limits.input_plus_output,
            )
        return result


def capacity_for_model(model_id: str, backend: str | None = None) -> VideoModelCapacity:
    """Resolve toolbar settings and allocation from the receiving model contract."""
    limits = video_limits(model_id, backend)
    key = "".join(c for c in model_id.casefold() if c.isascii() and c.isalnum())
    resolutions = ("480P", "720P", "1080P")
    default = "720P"
    provider = backend or "custom"
    duration = 5
    if "minimaxh3" in key or key.startswith("h3"):
        provider = backend or "minimax"
        variant = minimax_h3_variant(model_id)
        resolutions = ("480P", "768P") if variant else ("768P", "2K")
        default = "768P"
        duration = 6 if variant == MiniMaxH3Variant.MAX else 5
    elif "seedance" in key:
        provider = backend or "volcengine"
        if any(name in key for name in ("fast", "mini", "flash")):
            resolutions = ("480P", "720P")
    elif "wan" in key or not key:
        provider = backend or "dashscope"
        if "wan2" in key:
            resolutions = ("720P", "1080P")
        else:
            default = "1080P"
    if limits.resolutions:
        resolutions = limits.resolutions
        if default not in resolutions:
            default = resolutions[0]
    return VideoModelCapacity(
        model_id=model_id, provider=provider, min_sec=limits.durations[0], max_sec=limits.durations[-1],
        default_sec=limits.nearest_duration(duration), resolutions=resolutions, default_resolution=default,
        max_reference_images=limits.images, supports_reference_images=bool(limits.images),
        ratios=limits.ratios or ("21:9", "16:9", "4:3", "1:1", "3:4", "9:16"), limits=limits,
    )


def configured_video_model_id() -> str:
    """Model name from Settings / env. Empty when nothing is configured."""
    from jiuwenswarm.server.runtime.designer.media_generation import configured_model

    return configured_model("video")


def active_video_capacity() -> VideoModelCapacity:
    """Limits for the video model whose API key and model id are configured."""
    from jiuwenswarm.server.runtime.designer.media_generation import slot_settings

    return capacity_for_model(configured_video_model_id(), slot_settings("video").backend)


def snap_duration(requested: int | float | None, capacity: VideoModelCapacity) -> int:
    """Map a requested clip length onto seconds this model accepts.

    Mirrors ``snap_resolution``: missing or invalid values become the model
    default; otherwise the value is clamped to ``min_sec``–``max_sec``.
    """
    try:
        raw = int(round(float(requested))) if requested is not None else 0
    except (TypeError, ValueError):
        raw = 0
    if raw <= 0:
        return int(capacity.default_sec)
    if capacity.limits:
        return capacity.limits.nearest_duration(raw)
    lo = int(capacity.min_sec)
    hi = int(capacity.max_sec)
    if hi < lo:
        hi = lo
    return max(lo, min(hi, raw))


def snap_resolution(requested: str, capacity: VideoModelCapacity) -> str:
    """Map a free-form resolution onto a tier this model accepts."""
    raw = str(requested or "").strip()
    if not raw:
        return capacity.default_resolution
    token = raw.upper().replace(" ", "")
    allowed = {item.upper().replace(" ", ""): item for item in capacity.resolutions}
    if token in allowed:
        return allowed[token]
    aliases = {
        "1080": "1080P",
        "720": "720P",
        "480": "480P",
        "768": "768P",
        "2K": "2K",
        "4K": "1080P",
        "1K": "720P",
    }
    mapped = aliases.get(token, "")
    if mapped and mapped.upper() in allowed:
        return allowed[mapped.upper()]
    # A request above this model's top tier uses that top tier (4K on H3 is 2K).
    rank = {"480P": 1, "720P": 2, "768P": 3, "1080P": 4, "2K": 5, "4K": 6}
    asked_rank = rank.get(token) or rank.get(mapped) or 0
    if asked_rank:
        ranked = [
            (rank.get(key, 0), label)
            for key, label in allowed.items()
            if rank.get(key, 0)
        ]
        at_or_below = [item for item in ranked if item[0] <= asked_rank]
        if at_or_below:
            return max(at_or_below)[1]
        if ranked:
            return min(ranked)[1]
    return capacity.default_resolution


def ratio_value(ratio: str) -> float | None:
    """Width / height of a "W:H" ratio, or None when it does not parse."""
    parts = str(ratio or "").split(":")
    if len(parts) != 2 or any(not part.strip().replace(".", "", 1).isdecimal() for part in parts):
        return None
    width, height = map(float, parts)
    return width / height if width > 0 and height > 0 else None


def default_ratio(capacity: VideoModelCapacity) -> str:
    return "16:9" if "16:9" in capacity.ratios else capacity.ratios[0]


def snap_ratio(requested: str, capacity: VideoModelCapacity) -> str:
    """Map an aspect ratio onto the closest one this model accepts."""
    raw = str(requested or "").strip()
    if raw in capacity.ratios:
        return raw
    target = ratio_value(raw)
    if target is None:
        return default_ratio(capacity)
    return min(capacity.ratios, key=lambda item: abs((ratio_value(item) or 0.0) - target))
