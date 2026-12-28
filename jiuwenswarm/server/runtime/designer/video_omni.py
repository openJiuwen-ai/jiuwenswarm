# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Designer vLLM-Omni request binding. Use the served model before loading media."""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any, Callable, Mapping

from jiuwenswarm.agents.harness.common.tools import vllm_omni_gen as omni
from jiuwenswarm.server.runtime.designer.pipeline.video_limits import check_motion_durations, video_limits

logger = logging.getLogger(__name__)


def submit_vllm_omni_video_sync(
    prompt: str,
    /,
    *,
    api_key: str,
    api_base: str,
    model: str,
    size: str | None,
    duration: int | float,
    resolution: str | None,
    first_frame: str | None = None,
    reference_images: list[str] | None = None,
    reference_videos: list[str] | None = None,
    reference_audios: list[str] | None = None,
    fps: int | None = None,
    negative_prompt: str | None = None,
    extra_params: Mapping[str, Any] | None = None,
    payload_observer: Callable[[dict], None] | None = None,
    **extra_fields: Any,
) -> str:
    """Create a vLLM-Omni video job (``POST /v1/videos``) and return its id.

    ``fps`` replaces the pinned provider fps; ``extra_params`` merges over the
    spec-built ``extra_params`` JSON; ``extra_fields`` are top-level request
    fields (sampling / model params) that override the spec-built ones.
    """
    if reference_audios and not (first_frame or reference_images or reference_videos):
        raise ValueError("vLLM-Omni references need at least one image or video; audio-only is not supported.")
    overrides = omni._checked_extra_fields(extra_fields)
    base = (api_base or "").strip().rstrip("/")
    if not base:
        raise ValueError("VIDEO_GEN_API_BASE is required for the vLLM-Omni backend.")
    headers = omni._auth_headers(api_key)

    # Request 1 of 2: discover the actually served model. It drives both the
    # ``model`` field (the server 400s on a mismatch) and the spec registry.
    served_model_id = omni.fetch_served_model_id(base, api_key)
    model_to_send = served_model_id or (model or "").strip() or None
    spec = omni.match_video_spec(served_model_id)
    if served_model_id and spec is None:
        logger.info(
            "[vLLM-Omni] served model %s is not registered; no extra_params built",
            served_model_id,
        )

    limits = video_limits(model_to_send or "", "vllm-omni")
    if limits.prompt_length(prompt) > limits.prompt_chars:
        raise ValueError(f"Video prompt exceeds {limits.prompt_chars} {limits.prompt_unit} for {model_to_send}.")
    counted_images = len(reference_images or [])
    total_images = counted_images + bool(first_frame)
    n_videos = len(reference_videos or [])
    n_audios = len(reference_audios or [])
    if (total_images > omni._MAX_REFERENCE_IMAGES or n_videos > omni._MAX_REFERENCE_VIDEOS
            or n_audios > omni._MAX_REFERENCE_AUDIOS or total_images + n_videos + n_audios > omni._MAX_TOTAL_REFERENCES):
        raise ValueError("vLLM-Omni accepts 9 images, 3 videos, 3 audio clips and 12 total references.")
    if limits.registered:
        if counted_images > limits.images or n_videos > limits.videos:
            raise ValueError(f"{model_to_send} accepts {limits.images} reference images and {limits.videos} videos.")
        if duration not in limits.durations:
            raise ValueError(f"{model_to_send} cannot render {duration}s. Supported seconds: {limits.durations}.")
        check_motion_durations(model_to_send or "", limits, reference_videos or [], duration)
    elif not limits.durations[0] <= duration <= limits.durations[-1]:
        raise ValueError(f"Unregistered video model: the local clip budget is {limits.durations[0]}–{limits.durations[-1]}s.")
    if {"duration", "seconds", "num_frames"} & (overrides.keys() | (extra_params or {}).keys()):
        raise ValueError("Use the duration argument to set clip length.")

    images = omni._load_video_references(first_frame, reference_images)
    videos = omni._load_media_references(
        list(reference_videos or []),
        limit=omni._MAX_REFERENCE_VIDEOS,
        default_mime="video/mp4",
        max_bytes=None,
    )
    audios = omni._load_media_references(
        list(reference_audios or []),
        limit=omni._MAX_REFERENCE_AUDIOS,
        default_mime="audio/mpeg",
        max_bytes=None,
    )
    requested = bool(first_frame or reference_images or reference_videos or reference_audios)
    if requested and not (images or videos or audios):
        raise ValueError(
            "reference files were provided but none could be read as local files or URLs."
        )
    if audios and not (images or videos):
        raise ValueError(
            "vLLM-Omni references need at least one image or video; audio-only is not supported."
        )
    if len(images) != total_images or len(videos) != n_videos or len(audios) != n_audios:
        raise ValueError("The served video adapter cannot retain every bound reference.")
    reference_count = len(images) + len(videos) + len(audios)
    inputs = omni.VllmOmniVideoInputs(
        size=size,
        duration=duration,
        resolution=resolution,
        has_references=reference_count > 0,
        fps=fps,
        model_id=served_model_id or model,
    )
    form = spec.build(inputs) if spec else omni._build_generic_video_form(inputs)

    fields: dict[str, str] = {
        "prompt": prompt,
        "fps": str(fps or omni._VIDEO_FPS),
        **form.fields,
    }
    if negative_prompt:
        fields["negative_prompt"] = negative_prompt
    fields.update({key: omni._form_value(value) for key, value in overrides.items()})
    if model_to_send:
        fields["model"] = model_to_send
    merged_extra_params = {**(form.extra_params or {}), **(extra_params or {})}
    if merged_extra_params:
        # Without explicit extra fields there is no seed / quality: reproducibility
        # and cache policies stay server-side.
        fields["extra_params"] = json.dumps(merged_extra_params, ensure_ascii=False)
    reference_fields, files = omni._video_reference_parts(images, videos, audios)
    fields.update(reference_fields)
    if payload_observer:
        payload_observer({"model": model_to_send, "form": fields,
                          "uploads": [(role, mime, hashlib.sha256(data).hexdigest())
                                      for role, (_, data, mime) in files]})

    logger.info(
        "[vLLM-Omni] video create model=%s spec=%s fields=%s refs=%d uploads=%d",
        model_to_send,
        spec.key if spec else None,
        sorted(fields),
        reference_count,
        len(files),
    )
    response = omni._http_request(
        "POST",
        f"{base}/videos",
        headers=headers,
        data=fields,
        files=files or None,
        timeout=omni._CREATE_TIMEOUT_SECONDS,
    )
    if not response.ok:
        raise ValueError(
            f"vLLM-Omni video create failed {response.status_code}: {omni._error_message(response)}"
        )
    body = response.json()
    video_id = str(body.get("id") or "").strip()
    if not video_id:
        raise ValueError(f"vLLM-Omni video create response missing id: {body}")
    return video_id
