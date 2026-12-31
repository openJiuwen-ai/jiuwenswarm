# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Designer video submission with ordered references and model-specific limits.

Use the common provider clients and job polling. Keep shot semantics, request
receipts and the prohibition on silent audio fallback local to Designer.
"""

from __future__ import annotations

import asyncio
import ssl
from dataclasses import dataclass
from typing import Any, Callable

import httpx
import requests

from jiuwenswarm.agents.harness.common.tools import gen_toolkits as providers
from jiuwenswarm.agents.harness.common.tools.gen_toolkits import (
    DASHSCOPE, MINIMAX, MODELARK, OPENROUTER, VLLM_OMNI, GenerationTarget,
)
from jiuwenswarm.agents.harness.common.tools.ssl_config import get_requests_verify
from jiuwenswarm.server.runtime.designer import video_omni
from jiuwenswarm.server.runtime.designer.pipeline.video_limits import check_motion_durations, video_limits


@dataclass(frozen=True)
class VideoRequest(providers.VideoRequest):
    storyboard_shot: bool = False
    payload_observer: Callable[[dict], None] | None = None


def _has_motion_reference(request: VideoRequest) -> bool:
    return str(request.reference_file_path or "").split("?", 1)[0].lower().endswith((".mp4", ".mov", ".webm", ".mkv"))


def video_request_problem(target: GenerationTarget, request: VideoRequest) -> str | None:
    """Validate the final prompt and attachment roles before any upload or POST."""
    limits = video_limits(target.model, target.backend)
    length = limits.prompt_length(request.prompt)
    if length > limits.prompt_chars:
        return (f"{target.model} prompt uses {length} {limits.prompt_unit}, exceeding "
                f"{limits.prompt_chars}. Shorten the prompt and preserve the reference bindings.")
    if request.duration_seconds not in limits.durations:
        return f"{target.model} cannot render {request.duration_seconds}s. Supported seconds: {limits.durations}."
    if len(set(request.reference_image_uris)) != len(request.reference_image_uris) or any(
        not uri for uri in request.reference_image_uris
    ):
        return "A bound reference image is empty or duplicated; its image number would change."
    frame, refs = providers._video_references(request)
    if refs and limits.still_output_max and request.duration_seconds > limits.still_output_max:
        return f"{target.model} allows at most {limits.still_output_max}s with reference images."
    if target.backend in (DASHSCOPE, MINIMAX, MODELARK) and frame and (refs or request.reference_file_path):
        return "A first frame and ordinary references cannot be mixed on this route."
    if len(refs) > limits.images:
        return f"{target.model} accepts {limits.images} bound reference images on {target.backend}; got {len(refs)}."
    motion = _has_motion_reference(request)
    if len(refs) + int(motion) < limits.min_visual_refs:
        return f"{target.model} needs at least {limits.min_visual_refs} ordinary image or video reference."
    if motion and (target.backend != DASHSCOPE or not limits.videos):
        return f"The {target.backend} adapter cannot submit the connected video in its required role."
    if request.reference_file_path and not motion and not (target.backend == DASHSCOPE and providers._is_wan3(target.model)):
        return f"The {target.backend} adapter cannot submit the connected file in its required role."
    if limits.combined_refs and len(refs) + int(motion) > limits.combined_refs:
        return f"{target.model} accepts {limits.combined_refs} total image and video references."
    if motion and limits.motion_output_max and request.duration_seconds > limits.motion_output_max:
        return f"{target.model} allows at most {limits.motion_output_max}s of output with video input."
    return None


async def submit_video(target: GenerationTarget, request: VideoRequest, save_dir: str | None) -> str:
    if request.extra and target.backend != VLLM_OMNI:
        return "[ERROR]: extra video request options are only supported by vLLM-Omni."
    if target.backend != VLLM_OMNI:
        problem = video_request_problem(target, request)
        if not problem and _has_motion_reference(request):
            try:
                await asyncio.to_thread(check_motion_durations, target.model, video_limits(target.model, target.backend),
                                        [request.reference_file_path], request.duration_seconds)
            except ValueError as exc:
                problem = str(exc)
        if problem:
            return f"[ERROR]: {problem}"
    elif request.reference_file_path:
        return "[ERROR]: Use the vLLM-Omni reference_videos input for a motion reference."
    if target.backend == MINIMAX:  # H3 has no audio switch
        return await _minimax_submit_video(target, request, save_dir)
    if target.backend == MODELARK:
        return await _modelark_submit_video(target, request, save_dir)
    if target.backend == DASHSCOPE:
        return await _dashscope_submit_video(target, request, save_dir)
    if target.backend == VLLM_OMNI:
        return await _vllm_omni_submit_video(target, request, save_dir)
    if target.backend == OPENROUTER:
        return await _openrouter_submit_video(target, request, save_dir)
    return f"[ERROR]: unknown generation backend: {target.backend!r}"


async def _minimax_submit_video(target: GenerationTarget, request: VideoRequest, save_dir: str | None) -> str:
    # Shared MiniMax delivery is safe after validation. Its wire body is
    # covered by a receipt-vs-HTTP test so drift cannot go unnoticed.
    if request.payload_observer:
        frame, refs = providers._video_references(request)
        ratio = request.aspect_ratio
        request.payload_observer({
            "model": target.model,
            "content": providers._video_content(request.prompt, frame, refs),
            "resolution": providers._minimax_video_resolution(request.resolution, target.model),
            "duration": int(request.duration_seconds),
            "ratio": ratio if ratio in providers._MINIMAX_VIDEO_RATIOS else "16:9",
        })
    return await providers.submit_video(target, request, save_dir)


async def _modelark_submit_video(target: GenerationTarget, request: VideoRequest, save_dir: str | None) -> str:
    api_key, api_base, model = target.api_key, target.api_base, target.model
    try:
        api_base = providers.normalize_ark_api_base(api_base)
    except ValueError as exc:
        return f"[ERROR]: {exc}"
    prompt, aspect_ratio, resolution = request.prompt, request.aspect_ratio, request.resolution
    duration_seconds = request.duration_seconds
    generate_audio = request.generate_audio
    frame, refs = providers._video_references(request)
    content = providers._video_content(prompt, frame, refs)
    res = (resolution or "").strip().lower()
    supported_tiers = video_limits(model, MODELARK).resolutions
    allowed = {tier.lower() for tier in supported_tiers} if supported_tiers else providers._MODELARK_VIDEO_RESOLUTIONS
    body = {
        "model": model,
        "content": content,
        "resolution": res if res in allowed else "720p",
        # With a first frame the output must follow that frame's aspect ratio.
        "ratio": (
            "adaptive" if frame else (aspect_ratio if aspect_ratio in providers._MODELARK_VIDEO_RATIOS else "16:9")
        ),
        "duration": int(duration_seconds),
        "generate_audio": bool(generate_audio),
        "watermark": False,
    }
    if request.payload_observer:
        request.payload_observer(body)
    headers = {"Authorization": f"Bearer {api_key}"}
    try:
        async with httpx.AsyncClient(timeout=60, verify=get_requests_verify()) as client:
            _, resp, payload, error = await providers._modelark_post(
                client, api_base, "/contents/generations/tasks", headers, body
            )
            if error:
                return error
            if resp is None or resp.status_code not in (200, 201, 202) or providers._modelark_error_detail(payload):
                detail = providers._modelark_error_detail(payload) or (resp.status_code if resp else "no response")
                return f"[ERROR]: ModelArk video generation submit failed: {detail}"
            task_id = str((payload or {}).get("id") or "")
            if not task_id:
                return f"[ERROR]: ModelArk video submit returned no task id: {str(payload)[:300]}"

            return providers._pending_submit_message(task_id, "queued", 0)
    except httpx.HTTPError as exc:
        return f"[ERROR]: ModelArk video generation request failed: {exc!r}"


def _dashscope_video_body(model: str, request: VideoRequest, file_url: str | None) -> dict[str, Any]:
    """Map the request onto Wan's input: references, a lone first frame, or text only."""
    frame, refs = providers._video_references(request)
    if refs and frame:
        refs, frame = [*refs, frame], None
    size = providers._dashscope_video_size(request)
    resolution = providers._dashscope_resolution_tier(request).upper()
    inputs: dict[str, Any] = {"prompt": request.prompt}
    parameters: dict[str, Any] = {
        "duration": int(request.duration_seconds),
    }
    if providers._is_wan3(model):
        parameters["audio"] = bool(request.generate_audio)
        parameters["resolution"] = resolution
        # Wan rewrites prompts by default. Preserve the storyboard's numbered
        # image bindings and timed actions. Document inputs require rewriting.
        if request.storyboard_shot and refs and not file_url:
            parameters["prompt_extend"] = False
        if not frame or refs or file_url:
            ratios = ("21:9", "16:9", "4:3", "1:1", "3:4", "9:16")
            parameters["ratio"] = providers.aspect_ratio_for_size(request.size, ratios, request.aspect_ratio)
        if refs or file_url:
            media = [{"type": "reference_image", "url": url} for url in refs]
            if file_url:
                media.append({"type": "reference_video" if _has_motion_reference(request) else "file", "url": file_url})
            inputs["media"] = media
        elif frame:
            inputs["media"] = [{"type": "first_frame", "url": frame}]
    elif model.lower().startswith("wan2.7-r2v") and (refs or file_url):
        media = [{"type": "reference_image", "url": url} for url in refs]
        if file_url:
            media.append({"type": "reference_video", "url": file_url})
        inputs["media"] = media
        parameters.update(resolution=resolution, ratio=request.aspect_ratio)
    elif refs or (file_url and _has_motion_reference(request)):
        inputs["reference_urls"] = [*refs, *([file_url] if file_url else [])]
        parameters["size"] = size
        if providers._wan2_supports_shot_type(model):
            parameters["shot_type"] = "single" if request.storyboard_shot else "multi"
        if request.storyboard_shot and model.lower().startswith("wan2.6-r2v-flash"):
            parameters["audio"] = request.generate_audio
    elif frame:
        inputs["img_url"] = frame
        parameters["resolution"] = resolution
        if providers._wan2_supports_shot_type(model):
            parameters["shot_type"] = "single"
    else:
        parameters["size"] = size
    return {"model": model, "input": inputs, "parameters": parameters}


async def _dashscope_submit_video(target: GenerationTarget, request: VideoRequest, save_dir: str | None) -> str:
    bases = providers._dashscope_candidate_bases(target.api_base)
    headers = {"Authorization": f"Bearer {target.api_key}", "X-DashScope-Async": "enable"}
    file_url = None
    if request.reference_file_path:
        if str(request.reference_file_path).startswith(("https://", "http://", "oss://")):
            file_url = request.reference_file_path
        else:
            try:
                file_url = await asyncio.to_thread(
                    providers._dashscope_upload_file, target.model, request.reference_file_path, target.api_key, bases[0]
                )
            except Exception as exc:  # pylint: disable=broad-exception-caught  # SDK-specific exception types
                return f"[ERROR]: uploading reference file {request.reference_file_path} to DashScope failed: {exc}"
    if file_url and file_url.startswith("oss://"):
        headers["X-DashScope-OssResourceResolve"] = "enable"
    body = _dashscope_video_body(target.model, request, file_url)
    if request.payload_observer:
        request.payload_observer(body)
    try:
        async with httpx.AsyncClient(timeout=60, verify=get_requests_verify()) as client:
            _, resp, payload, error = await providers._dashscope_post(
                client, bases, "/services/aigc/video-generation/video-synthesis", headers, body
            )
            if error:
                return error
            if resp is None or resp.status_code != 200 or providers._dashscope_error_detail(payload):
                detail = providers._dashscope_error_detail(payload) or (resp.status_code if resp else "no response")
                return f"[ERROR]: DashScope video generation submit failed: {detail}"
            task_id = str(((payload or {}).get("output") or {}).get("task_id") or "")
            if not task_id:
                return f"[ERROR]: DashScope video submit returned no task id: {str(payload)[:300]}"

            return providers._pending_submit_message(task_id, "queued", 0)
    except httpx.HTTPError as exc:
        return f"[ERROR]: DashScope video generation request failed: {exc!r}"


async def _vllm_omni_submit_video(target: GenerationTarget, request: VideoRequest, save_dir: str | None) -> str:
    frame, refs = providers._video_references(request)
    try:
        video_id = await asyncio.to_thread(
            video_omni.submit_vllm_omni_video_sync,
            request.prompt,
            api_key=target.api_key,
            api_base=target.api_base,
            model=target.model,
            size=providers._vllm_omni_size(request.size, request.aspect_ratio, request.resolution),
            duration=request.duration_seconds,
            resolution=request.resolution,
            first_frame=frame,
            reference_images=refs or None,
            **({"payload_observer": request.payload_observer} if request.payload_observer else {}),
            **dict(request.extra or {}),
        )
    except (requests.RequestException, ValueError, OSError) as exc:
        return f"[ERROR]: vLLM-Omni video generation submit failed: {exc}"
    return providers._pending_submit_message(video_id, "queued", 0)


async def _openrouter_submit_video(target: GenerationTarget, request: VideoRequest, save_dir: str | None) -> str:
    base = target.api_base.strip().rstrip("/")
    headers = {"Authorization": f"Bearer {target.api_key}"}
    body = providers._openrouter_video_body(target.model, request)
    if request.payload_observer:
        request.payload_observer(body)
    try:
        async with httpx.AsyncClient(timeout=60, verify=get_requests_verify()) as client:
            result = await providers._openrouter_run_video(client, base, headers, body, save_dir)
            return result
    except (httpx.HTTPError, ssl.SSLError) as exc:
        return f"[ERROR]: OpenRouter video generation request failed: {exc!r}"
