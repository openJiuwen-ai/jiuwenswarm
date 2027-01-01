# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Prompt-length limits for configured image/video backends (domain-agnostic).

Resolves limits from the user's VISUAL_GEN / VIDEO_GEN model + provider hints.
Never forces a specific model. Unknown backends get a soft advisory only.

Video guidance uses the enforced route budget. Image guidance includes
estimates for token-based models. Neither check truncates the supplied text.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Literal


Kind = Literal["image", "video"]


@dataclass(frozen=True)
class PromptLimit:
    """Resolved prompt budget for one media tool call."""

    kind: Kind
    model: str
    provider: str
    max_chars: int | None
    """Hard or documented character budget. None = no known hard cap."""

    unit: str
    """'chars' or 'tokens' (tokens already converted into max_chars)."""

    known: bool
    """True when matched a documented family/model entry."""

    soft: bool
    """True when this is only advisory (unknown model / soft family default)."""

    source: str
    """Short provenance note for logs / Director gate."""

    advice: str = ""

    def guidance(self) -> str:
        label = "IMAGE" if self.kind == "image" else "VIDEO"
        tool = "call_image_model" if self.kind == "image" else "call_video_model"
        model_bit = self.model or "configured backend"
        if self.max_chars and self.max_chars > 0:
            tone = self.source if self.kind == "video" else ("soft advisory" if self.soft or not self.known else "documented")
            unit = self.unit if self.kind == "video" else "characters"
            return (
                f"{label} PROMPT LIMIT ({tone}, model={model_bit}): keep every "
                f"{tool} prompt within {self.max_chars} {unit}. Dense shot-ready "
                "prose only — no lock banners, forbid lists, or padding."
            ) + (f" {self.advice}" if self.advice else "")
        return (
            f"{label} PROMPT LIMIT (no documented hard cap for model={model_bit}): "
            f"write a full production-ready {tool} prompt; stay concise and avoid padding."
        )


# (kind, pattern, max_chars, unit_note, source)
# Patterns match normalized model id OR provider OR api_base substring.
# Order: more specific first within each family.
_REGISTRY: tuple[tuple[str, str, int, str, str], ...] = (
    # —— Image ——
    ("image", "h3-image|minimax,image", 32000, "chars", "MiniMax H3-Image docs"),
    (
        "image",
        "qwen-image-3.0|qwen-image-max|qwen-image-plus|qwen-image-edit",
        18000,
        "≈4500 tokens×4",
        "Qwen-Image 3.x / DashScope (~4500 tokens)",
    ),
    ("image", "qwen-image-2", 5200, "≈1300 tokens×4", "Qwen-Image 2.x (~1300 tokens)"),
    (
        "image",
        "qwen-image|qwen,image|dashscope,image",
        3200,
        "≈800 tokens×4",
        "Qwen-Image legacy / DashScope (~800 tokens|chars)",
    ),
    ("image", "dall-e-3|dalle-3|gpt-image|openai,image", 4000, "chars", "OpenAI image API common cap"),
    (
        "image",
        "flux|blackforest|bfl.|schnell",
        1200,
        "≈300 tokens×4",
        "FLUX.1 ~300-token encoder",
    ),
    ("image", "stable-diffusion|stablediffusion|sdxl|sd3|stability", 800, "chars", "SD/SDXL common prompt practice"),
    ("image", "ideogram", 2000, "chars", "Ideogram common API practice"),
    ("image", "recraft|imagen|gemini,image|nano-banana|nanobanana|seedream", 4000, "chars", "common hosted image APIs"),
    ("image", "midjourney", 2000, "chars", "Midjourney prompt practice"),

)

# Soft defaults when nothing matches — advisory only, never forces a vendor.
_SOFT_DEFAULT: dict[Kind, int] = {"image": 4000, "video": 4000}


def _env_int(*names: str) -> int | None:
    for name in names:
        raw = (os.environ.get(name) or "").strip()
        if not raw:
            continue
        try:
            value = int(raw)
        except ValueError:
            continue
        if value > 0:
            return value
    return None


def _norm(text: str) -> str:
    return " ".join(str(text or "").split())


def _slot_env(kind: Kind, field: str) -> str:
    prefix = "VISUAL_GEN" if kind == "image" else "VIDEO_GEN"
    return os.environ.get(f"{prefix}_{field}") or ""


def _provider_blob(*, kind: Kind, model: str = "", provider: str = "", api_base: str = "") -> str:
    provider = provider or _slot_env(kind, "PROVIDER")
    api_base = api_base or _slot_env(kind, "API_BASE")
    protocol = _slot_env(kind, "PROTOCOL")
    model = model or _configured_model(kind)
    return " ".join(_norm(x) for x in (model, provider, api_base, protocol) if _norm(x))


def _configured_model(kind: Kind) -> str:
    from jiuwenswarm.server.runtime.designer.media_generation import configured_model

    return configured_model(kind)


def _match_registry(kind: Kind, blob: str) -> tuple[int, str, str] | None:
    text = blob or ""
    if not text:
        return None
    for reg_kind, pattern, max_chars, unit, source in _REGISTRY:
        if reg_kind != kind:
            continue
        if any(all(term in text.casefold() for term in group.split(",")) for group in pattern.split("|")):
            return max_chars, unit, source
    return None


def resolve_prompt_limit(
    kind: Kind,
    *,
    model: str | None = None,
    provider: str | None = None,
    api_base: str | None = None,
) -> PromptLimit:
    """Resolve prompt budget for the configured (or passed) media backend."""
    kind_l: Kind = "image" if str(kind).lower().startswith("image") else "video"
    model_s = _norm(model or _configured_model(kind_l))
    blob = _provider_blob(
        kind=kind_l,
        model=model_s,
        provider=_norm(provider or ""),
        api_base=_norm(api_base or ""),
    )
    override = _env_int(
        *(
            ("VISUAL_GEN_PROMPT_MAX_CHARS", "IMAGE_PROMPT_MAX_CHARS")
            if kind_l == "image"
            else ("VIDEO_GEN_PROMPT_MAX_CHARS", "VIDEO_PROMPT_MAX_CHARS")
        )
    )
    provider_s = _norm(provider or _slot_env(kind_l, "PROVIDER"))

    if kind_l == "video":
        from jiuwenswarm.server.runtime.designer.pipeline.video_limits import video_limits

        limits = video_limits(model_s)
        source = "provider limit" if limits.provider_prompt else "application budget"
        if override == limits.prompt_chars:
            source = "env override"
        return PromptLimit(kind_l, model_s, provider_s, limits.prompt_chars, limits.prompt_unit,
                           limits.registered or bool(override), False, source, limits.prompt_advice)

    if override:
        return PromptLimit(
            kind=kind_l,
            model=model_s,
            provider=provider_s,
            max_chars=override,
            unit="chars",
            known=True,
            soft=False,
            source="env override",
        )

    hit = _match_registry(kind_l, blob)
    if hit:
        max_chars, unit, source = hit
        return PromptLimit(
            kind=kind_l,
            model=model_s,
            provider=provider_s,
            max_chars=max_chars,
            unit=unit,
            known=True,
            soft=False,
            source=source,
        )

    soft_max = _SOFT_DEFAULT[kind_l]
    return PromptLimit(
        kind=kind_l,
        model=model_s or "(unspecified)",
        provider=provider_s,
        max_chars=soft_max,
        unit="chars",
        known=False,
        soft=True,
        source="soft default for unknown backend",
    )


def image_prompt_limit_guidance(
    *,
    model: str | None = None,
    provider: str | None = None,
) -> str:
    return resolve_prompt_limit("image", model=model, provider=provider).guidance()


def video_prompt_limit_guidance(
    *,
    model: str | None = None,
    provider: str | None = None,
) -> str:
    return resolve_prompt_limit("video", model=model, provider=provider).guidance()


def media_prompt_limit_packet() -> dict[str, Any]:
    """Structured limits for Director lock gate / leaf JSON context."""
    image = resolve_prompt_limit("image")
    video = resolve_prompt_limit("video")
    return {
        "image": {
            "model": image.model,
            "provider": image.provider,
            "max_chars": image.max_chars,
            "known": image.known,
            "soft": image.soft,
            "source": image.source,
            "guidance": image.guidance(),
        },
        "video": {
            "model": video.model,
            "provider": video.provider,
            "max_chars": video.max_chars,
            "known": video.known,
            "soft": video.soft,
            "source": video.source,
            "guidance": video.guidance(),
        },
    }


def prompt_over_limit(text: str, limit: PromptLimit) -> bool:
    """Advisory check for logs/notes — the pipeline never truncates prompts."""
    if not limit.max_chars or limit.max_chars <= 0:
        return False
    if limit.kind == "video":
        from jiuwenswarm.server.runtime.designer.pipeline.video_limits import video_limits

        return video_limits(limit.model).prompt_length(str(text or "")) > limit.max_chars
    return len(str(text or "")) > int(limit.max_chars)
