# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Video generation limits for the model and receiving route.

OpenRouter duration sets are from /api/v1/videos/models (2026-12-10);
delisted UI presets retain the last published OpenRouter comparison values.
Native contracts: Alibaba Model Studio Wan 2.6/2.7 R2V and Wan 3.0 API
references, BytePlus Seedance 2.x model guide and MiniMax video generation v2.
A local prompt budget bounds requests when no hard provider length is published.

https://openrouter.ai/api/v1/videos/models
https://openrouter.ai/blog/insights/image-to-video-models-compared/
https://openrouter.ai/openai/sora-2-pro-20260320
https://www.alibabacloud.com/help/en/model-studio/legacy-wan-reference-to-video-api-reference
https://www.alibabacloud.com/help/en/model-studio/wan-video-to-video-api-reference
https://www.alibabacloud.com/help/en/model-studio/wan3-video-generation-api-reference/
https://docs.byteplus.com/en/docs/ModelArk/seedance-2-5
https://platform.minimax.io/docs/api-reference/video-generation-v2-create
https://docs.dev.runwayml.com/api/
https://docs.grok.com/developers/model-capabilities/video/generation
https://www.alibabacloud.com/help/en/model-studio/happyhorse-reference-to-video-api-reference
"""

from __future__ import annotations

import os
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path


@dataclass(frozen=True)
class VideoLimits:
    durations: tuple[int, ...]
    images: int
    videos: int
    prompt_chars: int
    provider_prompt: bool = False
    prompt_unit: str = "characters"
    combined_refs: int | None = None
    still_output_max: int | None = None
    motion_output_max: int | None = None
    input_seconds: tuple[int, int] | None = None
    input_plus_output: int | None = None
    total_input_seconds: int | None = None
    min_visual_refs: int = 0
    provider_videos: int | None = None
    provider_images: int | None = None
    resolutions: tuple[str, ...] = ()
    ratios: tuple[str, ...] = ()
    registered: bool = True
    prompt_advice: str = ""
    single_subject_images: bool = False
    shared_subject_images: bool = False

    @property
    def supports_character_panels(self) -> bool:
        """The route can carry a still containing more than one bound identity."""
        return self.registered and self.images > 0 and self.shared_subject_images and not self.single_subject_images

    def nearest_duration(self, seconds: float) -> int:
        return min(self.durations, key=lambda value: abs(value - seconds))

    def prompt_length(self, prompt: str) -> int:
        if self.prompt_unit == "UTF-16 code units":
            return len(prompt.encode("utf-16-le")) // 2
        if self.prompt_unit == "weighted characters":
            # HappyHorse allows 2500 Chinese or 5000 non-Chinese characters.
            return len(prompt) + sum("CJK UNIFIED IDEOGRAPH" in unicodedata.name(c, "") for c in prompt)
        return len(prompt)


def span(low: int, high: int) -> tuple[int, ...]:
    return tuple(range(low, high + 1))


# Registry image/video counts describe ordinary bound references, excluding
# a separate first frame. Native provider counts can exceed the adapter budget.
_WAN26 = VideoLimits(span(2, 10), 5, 1, 1500, True, combined_refs=5,
                     input_seconds=(1, 30), provider_images=5, provider_videos=3, min_visual_refs=1,
                     single_subject_images=True)
_WAN27 = replace(_WAN26, durations=span(2, 15), prompt_chars=5000, motion_output_max=10)
_WAN3 = VideoLimits(span(2, 30), 10, 1, 20000, True, input_seconds=(1, 15),
                    input_plus_output=30, total_input_seconds=15, provider_images=10, provider_videos=5,
                    shared_subject_images=True)
_H3 = VideoLimits(span(4, 15), 9, 0, 7000, True, input_seconds=(2, 15), total_input_seconds=15,
                  provider_images=9, provider_videos=3, shared_subject_images=True)
_H3_MAX = replace(_H3, durations=span(5, 15), images=0, provider_images=9)
_SEED_PROMPT_ADVICE = "BytePlus recommends up to 500 Chinese characters or 1000 English words."
_SEED20 = VideoLimits(span(4, 15), 9, 0, 5000, input_seconds=(2, 15), total_input_seconds=15, provider_images=9, provider_videos=3,
                      prompt_advice=_SEED_PROMPT_ADVICE, shared_subject_images=True)
_SEED25 = VideoLimits(span(4, 30), 30, 0, 10000, input_seconds=(2, 30), total_input_seconds=30, provider_images=30, provider_videos=10,
                      prompt_advice=_SEED_PROMPT_ADVICE, shared_subject_images=True)
_CUSTOM = VideoLimits(span(2, 30), 0, 0, 4000, registered=False)

# OpenRouter routes have their own duration and reference contracts.
OPENROUTER = {
    "bytedance/seedance-2.0-fast": replace(_SEED20, durations=span(4, 15), videos=0,
        resolutions=('480P', '720P'), ratios=('1:1', '3:4', '9:16', '4:3', '16:9', '21:9', '9:21')),
    "bytedance/seedance-2.0": replace(_SEED20, durations=span(4, 15), videos=0,
        resolutions=('480P', '720P', '1080P', '4K'), ratios=('1:1', '3:4', '9:16', '4:3', '16:9', '21:9', '9:21')),
    "bytedance/seedance-2.0-mini": replace(_SEED20, durations=span(4, 15), videos=0,
        resolutions=('480P', '720P'), ratios=('1:1', '3:4', '9:16', '4:3', '16:9', '21:9', '9:21')),
    "bytedance/seedance-2.5": replace(_SEED25, durations=span(4, 30), videos=0,
        resolutions=('480P', '720P', '1080P'), ratios=('16:9', '4:3', '1:1', '3:4', '9:16', '21:9')),
    "bytedance/seedance-1-5-pro": VideoLimits(span(4, 12), 0, 0, 5000,
        resolutions=('480P', '720P', '1080P')),
    "google/veo-3.1": VideoLimits((4, 6, 8), 0, 0, 4000,
        resolutions=('720P', '1080P', '4K'), ratios=('16:9', '9:16')),
    "google/veo-3.1-fast": VideoLimits((4, 6, 8), 0, 0, 4000,
        resolutions=('720P', '1080P', '4K'), ratios=('16:9', '9:16')),
    "google/veo-3.1-lite": VideoLimits((4, 6, 8), 0, 0, 4000,
        resolutions=('720P', '1080P'), ratios=('16:9', '9:16')),
    "openai/sora-2-pro": VideoLimits((4, 8, 12, 16, 20), 0, 0, 4000,
        resolutions=("720P", "1080P"), ratios=("16:9", "9:16")),
    "kwaivgi/kling-v3.0-pro": VideoLimits(span(3, 15), 0, 0, 2500,
        resolutions=("720P",), ratios=("16:9", "9:16", "1:1")),
    "kwaivgi/kling-v3.0-std": VideoLimits(span(3, 15), 0, 0, 2500,
        resolutions=('720P',)),
    "kwaivgi/kling-video-o1": VideoLimits((5, 10), 0, 0, 2500,
        resolutions=('720P',)),
    "alibaba/wan-3.0-prime": replace(_WAN3, durations=span(2, 30), videos=0, images=0,
        resolutions=('480P', '720P', '1080P'), ratios=('16:9', '4:3', '1:1', '3:4', '9:16', '21:9')),
    "alibaba/wan-3.0": replace(_WAN3, durations=span(2, 30), videos=0,
        resolutions=('480P', '720P', '1080P'), ratios=('16:9', '4:3', '1:1', '3:4', '9:16', '21:9')),
    "alibaba/wan-2.7": replace(_WAN27, durations=span(2, 10), videos=0, min_visual_refs=0,
        resolutions=('720P', '1080P')),
    "alibaba/wan-2.6": replace(_WAN26, durations=(5, 10), videos=0, images=0, min_visual_refs=0,
        resolutions=('720P', '1080P')),
    "alibaba/happyhorse-1.1": VideoLimits(span(3, 15), 9, 0, 5000, True, "weighted characters", shared_subject_images=True,
        resolutions=('720P', '1080P'), ratios=('16:9', '9:16', '1:1', '4:3', '3:4', '21:9', '9:21')),
    "alibaba/happyhorse-1.0": VideoLimits(span(3, 15), 9, 0, 5000, True, "weighted characters", shared_subject_images=True,
        resolutions=('720P', '1080P'), ratios=('16:9', '9:16', '1:1', '4:3', '3:4', '21:9', '9:21')),
    "minimax/hailuo-3-max": replace(_H3_MAX, durations=span(5, 15), videos=0,
        resolutions=('768P', '480P'), ratios=('21:9', '16:9', '4:3', '1:1', '3:4', '9:16')),
    "minimax/hailuo-3": replace(_H3, durations=span(5, 15), videos=0,
        resolutions=('2K',), ratios=('21:9', '16:9', '4:3', '1:1', '3:4', '9:16')),
    "minimax/hailuo-2.3": VideoLimits((6, 10), 0, 0, 2000,
        resolutions=('1080P',), ratios=('16:9',)),
    "x-ai/grok-imagine-video-1.5": VideoLimits(span(1, 15), 0, 0, 4000,
        resolutions=('480P', '720P', '1080P'), ratios=('16:9', '9:16', '1:1', '4:3', '3:4', '3:2', '2:3', '21:9', '5:2')),
    "x-ai/grok-imagine-video": VideoLimits(span(1, 15), 7, 0, 4000, still_output_max=10, shared_subject_images=True,
        resolutions=('480P', '720P'), ratios=('16:9', '9:16', '1:1', '4:3', '3:4', '3:2', '2:3', '21:9', '5:2')),
    "runway/gen-4.5": VideoLimits(span(2, 10), 0, 0, 1000, True, "UTF-16 code units",
        resolutions=('720P',), ratios=('16:9', '9:16')),
    "black-forest-labs/flux-3-video": VideoLimits(span(5, 20), 0, 0, 4000,
        resolutions=('720P', '1080P', '2K', '4K'), ratios=('21:9', '16:9', '4:3', '1:1', '3:4', '9:16', '2:1', '9:21')),
}

def _native_limits(model: str) -> VideoLimits:
    key = "".join(c for c in model.lower() if c.isascii() and c.isalnum())
    if "minimaxh3" in key or key.startswith("h3"):
        return _H3_MAX if "h3max" in key else _H3
    if "wan26r2v" in key:
        return _WAN26
    if "wan27r2v" in key:
        return _WAN27
    if "wan30video" in key:
        return _WAN3
    if key.startswith(("wan27t2v", "wan27i2v")):
        return VideoLimits(span(2, 15), 0, 0, 5000, True)
    if key.startswith(("wan26t2v", "wan26i2v")):
        return VideoLimits(span(2, 15), 0, 0, 1500, True)
    if key.startswith(("wan25t2v", "wan25i2v")):
        return VideoLimits((5, 10), 0, 0, 1500, True)
    if key.startswith(("wan22t2v", "wan22i2v", "wan21t2v", "wan21i2v")):
        return VideoLimits((5,), 0, 0, 800, True)
    if "seedance25" in key:
        if model.casefold() == "doubao-seedance-2-5-260628":
            return replace(_SEED25, resolutions=("480P", "720P", "1080P", "4K"))
        return replace(_SEED25, images=10, provider_images=10, provider_videos=5) if "flash" in key else _SEED25
    if "seedance20" in key:
        return _SEED20
    if "seedance15" in key:
        return OPENROUTER["bytedance/seedance-1-5-pro"]
    if "hailuo" in key:
        return VideoLimits((6, 10), 0, 0, 2000)
    return _CUSTOM


def video_limits(model: str, backend: str | None = None) -> VideoLimits:
    """Return the permitted envelope including any operator prompt ceiling."""
    name = model.strip().casefold()
    if name == "alibaba/wan3.0-video":
        name = "alibaba/wan-3.0"
    if backend == "openrouter" or (backend is None and name in OPENROUTER):
        limits = OPENROUTER.get(name, _CUSTOM)
    else:
        limits = _native_limits(name)
    if backend == "vllm-omni":
        frame_only = "fl2va" in name or "t2va" in name
        limits = replace(limits, images=0 if frame_only else min(9, limits.images),
                         videos=0 if frame_only or limits is _H3_MAX else min(3, limits.provider_videos or 0))
    image_ceiling = os.getenv("VIDEO_GEN_MAX_REFERENCE_IMAGES", "").strip()
    if image_ceiling.isascii() and image_ceiling.isdecimal() and len(image_ceiling) <= 6:
        limits = replace(limits, images=min(limits.images, int(image_ceiling)))
    for key in ("VIDEO_GEN_PROMPT_MAX_CHARS", "VIDEO_PROMPT_MAX_CHARS"):
        try:
            override = int(os.environ.get(key, ""))
        except ValueError:
            continue
        if override > 0:
            if not limits.provider_prompt or override < limits.prompt_chars:
                limits = replace(limits, prompt_chars=override)
            break
    return limits


def _local_clip_seconds(path: Path) -> float:
    import subprocess

    import imageio_ffmpeg

    if not path.is_file():
        raise ValueError("Attach the original local reference video so its duration can be verified before upload.")
    if path.suffix.casefold() not in (".mp4", ".mov") or any(c in str(path) for c in "\r\n"):
        raise ValueError("This reference video must be an MP4 or MOV file.")
    # The ordinary ffmpeg banner rounds to hundredths. The concat demuxer emits
    # container duration in microseconds as metadata on the first decoded frame.
    quoted = path.resolve().as_posix().replace("'", "'\\''")
    try:
        probe = subprocess.run(
            [imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-hide_banner", "-f", "concat", "-safe", "0",
             "-protocol_whitelist", "pipe,file", "-segment_time_metadata", "1", "-i", "pipe:0",
             "-map", "0:v:0", "-frames:v", "1", "-vf", "metadata=print:key=lavf.concatdec.duration",
             "-f", "null", "-"], input=f"file 'file:{quoted}'\n".encode(), capture_output=True, timeout=15,
        )
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError("Could not read the reference video duration.") from exc
    duration = probe.stderr.partition(b"lavf.concatdec.duration=")[2].split()
    if probe.returncode or not duration or not duration[0].isdigit():
        raise ValueError("Could not verify a video stream and duration in the reference.")
    return int(duration[0]) / 1_000_000


def check_motion_durations(model: str, limits: VideoLimits, files: list[str], output_seconds: float) -> None:
    """Raise before uploading motion that exceeds a per-clip or shared time budget."""
    if not limits.input_seconds or not files:
        return
    low, high = limits.input_seconds
    total = 0.0
    for filename in files:
        seconds = _local_clip_seconds(Path(filename))
        if not low <= seconds <= high:
            raise ValueError(f"{model} accepts reference clips of {low} to {high}s; received {seconds:g}s.")
        total += seconds
    if limits.total_input_seconds and total > limits.total_input_seconds:
        raise ValueError(f"{model} limits total input video duration to {limits.total_input_seconds}s.")
    if limits.input_plus_output and total + output_seconds > limits.input_plus_output:
        raise ValueError(f"{model} limits reference plus output duration to {limits.input_plus_output}s.")
