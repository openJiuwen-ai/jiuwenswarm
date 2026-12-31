# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Designer image / video generation on the shared generation backends.

Design uses its own model choice from the multimodal catalogue
(``design_generation_selection``), not the Settings > Agent tool switch or the single
model bound there. A process that has no catalogue yet still reads the
``VIDEO_GEN_*`` / ``VISUAL_GEN_*`` environment slots, so existing callers keep
working before settings are migrated. Unlike the chat tool, a clip waits for
its video job: the submit / check_video pair is polled here until the file is
saved or the deadline passes.

Vendor-native endpoints (MiniMax, ModelArk, DashScope, vLLM-Omni) use their own
backends; an OpenRouter endpoint (https://openrouter.ai/api/v1) is driven through
``gen_toolkits.OPENROUTER``, which carries the reference images Design relies on.
Any other endpoint is reported by ``generation_problem`` before generation starts.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import mimetypes
import os
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote, urlparse

from jiuwenswarm.agents.harness.common.tools import gen_toolkits
from jiuwenswarm.server.runtime.designer import video_submission
from jiuwenswarm.agents.harness.common.tools.video_gen_tools import video_gen_enabled
from jiuwenswarm.agents.harness.common.tools.visual_gen_tools import visual_gen_enabled
from jiuwenswarm.server.runtime.designer.pipeline.image_capacity import IMAGE_RATIOS
from jiuwenswarm.server.runtime.designer.pipeline.model_capacity import capacity_for_model, snap_duration

logger = logging.getLogger(__name__)

Kind = Literal["image", "video"]

_ENV_PREFIX: dict[Kind, str] = {"image": "VISUAL_GEN", "video": "VIDEO_GEN"}
_SETTINGS_LABEL: dict[Kind, str] = {"image": "Image generation", "video": "Video generation"}
_VIDEO_POLL_SECONDS = 15.0
_VIDEO_TIMEOUT_SECONDS = 1800.0
# A 50-step MiniMax-H3 render on a self-deployed server can take far longer.
_VLLM_OMNI_VIDEO_TIMEOUT_SECONDS = 7200.0
# Design image generate wait (handlers.common wraps generate_image with this).
_IMAGE_TOOL_TIMEOUT_SECONDS = 600.0
def _is_openrouter(protocol: str, api_base: str) -> bool:
    """True when the slot is saved as OpenRouter or points at an openrouter.ai host."""
    if protocol.strip().lower() == gen_toolkits.OPENROUTER:
        return True
    return ("." + (urlparse(api_base).hostname or "")).endswith(".openrouter.ai")


@dataclass(frozen=True)
class SlotSettings:
    """One generation slot as saved in Settings > Agent."""

    api_key: str
    api_base: str
    model: str
    # A native backend or gen_toolkits.OPENROUTER; None for an unsupported or missing endpoint.
    backend: str | None

    @property
    def complete(self) -> bool:
        if self.backend in gen_toolkits.KEYLESS_BACKENDS:
            return bool(self.api_base)
        return bool(self.api_key and self.api_base and self.model)


_CAPABILITY: dict[Kind, str] = {"image": "visual_gen", "video": "video_gen"}


def _resolve_backend(kind: Kind, protocol: str, api_base: str) -> str | None:
    backend = (
        gen_toolkits.image_backend_from_protocol(protocol, api_base)
        if kind == "image"
        else gen_toolkits.backend_from_protocol(protocol, api_base)
    )
    if backend is None and api_base and _is_openrouter(protocol, api_base):
        backend = gen_toolkits.OPENROUTER
    return backend


def _env_slot_settings(kind: Kind) -> SlotSettings:
    prefix = _ENV_PREFIX[kind]
    api_base = os.environ.get(f"{prefix}_API_BASE", "").strip()
    protocol = os.environ.get(f"{prefix}_PROTOCOL", "")
    return SlotSettings(
        api_key=os.environ.get(f"{prefix}_API_KEY", "").strip(),
        api_base=api_base,
        model=os.environ.get(f"{prefix}_MODEL_NAME", "").strip(),
        backend=_resolve_backend(kind, protocol, api_base),
    )


def _slot_from_model(model: dict, kind: Kind) -> SlotSettings:
    connection = model.get("connection") if isinstance(model.get("connection"), dict) else {}
    api_base = str(connection.get("api_base") or "").strip()
    protocol = str(connection.get("protocol") or "")
    return SlotSettings(
        api_key=str(connection.get("api_key") or "").strip(),
        api_base=api_base,
        model=str(connection.get("model_name") or "").strip(),
        backend=_resolve_backend(kind, protocol, api_base),
    )


def slot_settings(kind: Kind) -> SlotSettings:
    """Connection Design will call for this modality.

    A stored multimodal catalogue wins, including when the agent tool for that
    modality is switched off. Without a catalogue, the environment slot remains.
    """
    from jiuwenswarm.common.design_generation_selection import catalogue_generation_model

    found = catalogue_generation_model(_CAPABILITY[kind])
    if not found.present:
        return _env_slot_settings(kind)
    if found.model is None:
        return SlotSettings("", "", "", None)
    return _slot_from_model(found.model, kind)


def configured_model(kind: Kind) -> str:
    """User-configured model only; never a fallback model id."""
    return slot_settings(kind).model


def _video_timeout_seconds(backend: str | None) -> float:
    """Shared timeout for the worker round, generation tool and job polling."""
    return _VLLM_OMNI_VIDEO_TIMEOUT_SECONDS if backend == gen_toolkits.VLLM_OMNI else _VIDEO_TIMEOUT_SECONDS


def video_tool_timeout_seconds() -> float:
    """Resolve the video budget for the currently selected model."""
    return _video_timeout_seconds(slot_settings("video").backend)


def image_tool_timeout_seconds() -> float:
    """How long one design image generate call may run.

    Matches the ``asyncio.wait_for`` around ``generate_image`` in
    ``handlers.common``.
    """
    return _IMAGE_TOOL_TIMEOUT_SECONDS


def _catalogue_has_model(kind: Kind) -> bool | None:
    """True/False when a catalogue exists, None when Design still uses the env slot."""
    from jiuwenswarm.common.design_generation_selection import catalogue_generation_model

    found = catalogue_generation_model(_CAPABILITY[kind])
    if not found.present:
        return None
    return found.model is not None


def generation_enabled(kind: Kind) -> bool:
    listed = _catalogue_has_model(kind)
    if listed is None:
        return visual_gen_enabled() if kind == "image" else video_gen_enabled()
    return listed


def _endpoint_problem(kind: Kind, settings: SlotSettings, where: str) -> str | None:
    label = _SETTINGS_LABEL[kind]
    if not settings.complete:
        return f"{label} is not configured: set the API URL, API key and model in Settings > {where}."
    if settings.backend is None:
        supported = (
            "MiniMax, BytePlus ModelArk / Volcengine, Alibaba DashScope, "
            "vLLM-Omni, OpenRouter or OpenAI-compatible image"
            if kind == "image"
            else "MiniMax, BytePlus ModelArk / Volcengine, Alibaba DashScope, "
            "vLLM-Omni or OpenRouter"
        )
        return (
            f"{label} for Design needs a {supported} endpoint; {settings.api_base} is not one of them. "
            f"Change it in Settings > {where}."
        )
    return None


def generation_problem(kind: Kind) -> str | None:
    """Why Design cannot generate this media kind, or None when it can."""
    label = _SETTINGS_LABEL[kind]
    listed = _catalogue_has_model(kind)
    if listed is None:
        if not generation_enabled(kind):
            return f"{label} is switched off in Settings > Agent."
        return _endpoint_problem(kind, slot_settings(kind), "Agent")
    if not listed:
        return f"{label} is not configured: add a model in Settings > Models > Multimodal."
    return _endpoint_problem(kind, slot_settings(kind), "Models > Multimodal")


def note_generation_problem(kind: Kind, where: str) -> str | None:
    """Log the Settings gap against the node it blocks, then report it.

    Every media node (first run and regenerate alike) calls this before it
    starts generating, so the operator log names the exact node instead of
    only the final, sanitized node error (#5266). The text is the same one
    ``generation_problem`` returns, so callers can put it straight into the
    node error.
    """
    problem = generation_problem(kind)
    if problem:
        logger.warning("Designer %s generation blocked at %s: %s", kind, where, problem)
    return problem


def _local_path(value: str) -> Path | None:
    if value.startswith("file:"):
        local = unquote(urlparse(value).path)
        if len(local) >= 3 and local[0] == "/" and local[2] == ":":
            local = local[1:]
        candidate = Path(local)
    else:
        candidate = Path(value).expanduser()
    return candidate.resolve() if candidate.is_file() else None


def image_uri(path_or_url: str | None) -> str | None:
    """An http(s) URL / data: URI as-is, a readable local image as a data: URI, else None."""
    value = str(path_or_url or "").strip()
    if not value:
        return None
    if value.startswith(("http://", "https://", "data:")):
        return value
    local = _local_path(value)
    if local is None:
        return None
    mime, _ = mimetypes.guess_type(str(local))
    if not mime or not mime.startswith("image/"):
        mime = "image/png"
    return f"data:{mime};base64,{base64.b64encode(local.read_bytes()).decode('ascii')}"


def _reference_uris(paths: list[str] | None) -> tuple[tuple[str, ...], str | None]:
    """(data URIs / URLs, error) for the readable references."""
    uris = [uri for uri in (image_uri(item) for item in paths or []) if uri]
    if paths and not uris:
        return (), "[ERROR]: reference images were provided but none could be read as local files or URLs."
    if len(uris) < len(paths or []):
        logger.warning("Designer generation skipped %d unreadable reference(s)", len(paths or []) - len(uris))
    return tuple(dict.fromkeys(uris)), None


def _target(kind: Kind, model_override: str | None = None) -> gen_toolkits.GenerationTarget | str:
    problem = generation_problem(kind)
    if problem:
        return f"[ERROR]: {problem}"
    settings = slot_settings(kind)
    model = (model_override or "").strip() or settings.model
    return gen_toolkits.GenerationTarget(settings.backend or "", settings.api_key, settings.api_base, model)


def _saved_path(result: str) -> str | None:
    return next((line.removeprefix("Saved to: ").partition(", ")[0].strip()
                 for line in result.splitlines() if line.startswith("Saved to: ")), None)


def _pending_job(result: str) -> str | None:
    if result.startswith("Video job "):
        job, _, status = result[10:].partition(" ")
        if job and status.startswith(("submitted and still ", "is still ")):
            return job
    return None


async def generate_image(
    prompt: str,
    *,
    size: str | None = None,
    reference_images: list[str] | None = None,
    save_dir: str | None = None,
) -> dict[str, str]:
    """Generate one image; returns ``{"image_path": ...}`` or ``{"error": ...}``."""
    target = _target("image")
    if isinstance(target, str):
        return {"error": target}
    refs, error = _reference_uris(reference_images)
    if error:
        return {"error": error}
    aspect_ratio = gen_toolkits.aspect_ratio_for_size(size, IMAGE_RATIOS, "1:1")
    options = gen_toolkits.ImageOptions(size=size, reference_image_uris=refs)
    logger.info(
        "Designer image generation backend=%s model=%s size=%s references=%d",
        target.backend, target.model, size, len(refs),
    )
    result = await gen_toolkits.generate_image(target, prompt, aspect_ratio, save_dir, options)
    path = None if result.startswith("[ERROR]") else _saved_path(result)
    return {"image_path": path} if path else {"error": result}


@dataclass(frozen=True)
class DesignerVideoRequest:
    """One clip for ``generate_video``; paths may be local files or URLs.

    ``aspect_ratio`` and ``resolution`` come from the canvas video settings; each
    backend derives its own pixel size from them.
    """

    prompt: str
    aspect_ratio: str
    resolution: str
    duration: int = 5
    first_frame: str | None = None
    reference_images: tuple[str, ...] = ()
    reference_file: str | None = None
    audio: bool = False
    reference_mode: bool = False
    model: str | None = None
    capture_request: bool = False


async def generate_video(request: DesignerVideoRequest, *, save_dir: str | None = None) -> dict[str, Any]:
    """Generate one clip and wait for it; returns ``{"video_path": ...}`` or ``{"error": ...}``."""
    target = _target("video", request.model)
    if isinstance(target, str):
        return {"error": target}
    if target.backend == gen_toolkits.VLLM_OMNI and not target.model:
        served = await asyncio.to_thread(gen_toolkits.vllm_omni_gen.fetch_served_model_id, target.api_base, target.api_key)
        if served:
            target = replace(target, model=served)
    refs, error = _reference_uris(list(request.reference_images))
    if error:
        return {"error": error}
    if len(refs) != len(request.reference_images):
        return {"error": "[ERROR]: A clip reference is unreadable or duplicates another attachment. "
                         "The submitted image numbers would change."}
    from jiuwenswarm.server.runtime.designer.pipeline.reference_allocation import reference_limit

    limit = reference_limit(target.model, target.backend)
    if len(refs) > limit:
        if not limit:
            return {"error": f"[ERROR]: No ordinary still-reference capacity is established for "
                             f"{target.backend}/{target.model}; the clip requires {len(refs)}."}
        return {"error": f"[ERROR]: {target.model} accepts {limit} bound reference images on "
                         f"{target.backend}; the clip requires {len(refs)}."}
    if request.first_frame and (refs or request.reference_mode or request.reference_file):
        return {"error": "[ERROR]: The selected adapter would change the opening frame into a soft reference."}
    first_frame = image_uri(request.first_frame)
    if request.first_frame and not first_frame:
        return {"error": f"[ERROR]: first frame {request.first_frame!r} is not a readable image file or URL."}
    transport = {}

    def observe_payload(body: dict) -> None:
        # Hash the adapter's final JSON or multipart description. Never persist raw URLs,
        # headers or inline image data. Arrays retain their wire order.
        encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        fields = body.get("parameters") or body.get("form") or body
        transport.update(sha256=hashlib.sha256(encoded).hexdigest(), model=body.get("model"),
                         settings={k: fields[k] for k in ("duration", "seconds", "size", "resolution", "ratio",
                                                          "aspect_ratio", "audio", "generate_audio", "shot_type",
                                                          "prompt_extend")
                                   if k in fields})
        if target.backend == gen_toolkits.VLLM_OMNI and refs and body.get("model"):
            served = str(body["model"])
            from jiuwenswarm.server.runtime.designer.pipeline.video_prompt_practice import active_video_family

            if (len(refs) > reference_limit(served, target.backend)
                    or active_video_family(served) != active_video_family(target.model)):
                raise ValueError("The served model cannot preserve the selected image budget or binding syntax.")

    video_request = video_submission.VideoRequest(
        prompt=request.prompt,
        aspect_ratio=request.aspect_ratio,
        resolution=request.resolution.strip().lower(),
        duration_seconds=snap_duration(request.duration, capacity_for_model(target.model, target.backend)),
        generate_audio=bool(request.audio),
        first_frame_data_uri=first_frame,
        reference_image_uris=refs,
        reference_mode=request.reference_mode,
        reference_file_path=request.reference_file,
        storyboard_shot=True,
        payload_observer=observe_payload if request.capture_request else None,
    )
    if target.backend != gen_toolkits.VLLM_OMNI:
        problem = video_submission.video_request_problem(target, video_request)
        if problem:
            return {"error": f"[ERROR]: {problem}"}
    logger.info(
        "Designer video generation backend=%s model=%s aspect_ratio=%s resolution=%s first_frame=%s "
        "references=%d reference_mode=%s file=%s",
        target.backend, target.model, request.aspect_ratio, video_request.resolution, bool(first_frame), len(refs),
        request.reference_mode, bool(request.reference_file),
    )
    result = await video_submission.submit_video(target, video_request, save_dir)
    timeout = _video_timeout_seconds(target.backend)
    deadline = time.monotonic() + timeout
    pending = _pending_job(result)
    while pending and time.monotonic() < deadline:
        await asyncio.sleep(_VIDEO_POLL_SECONDS)
        result = await gen_toolkits.check_video(target, pending, save_dir)
        pending = _pending_job(result)
    if pending:
        return {
            "error": f"[ERROR]: video job {pending} did not finish within {int(timeout)}s; last={result}"
        }
    path = None if result.startswith("[ERROR]") else _saved_path(result)
    if not path:
        return {"error": result}
    from jiuwenswarm.server.runtime.designer.ffmpeg_runner import run_off_loop
    from jiuwenswarm.server.runtime.designer.pipeline.delivery_duration import fit_shot_duration

    original = Path(path)
    delivered, timing = await run_off_loop(
        fit_shot_duration, original, video_request.duration_seconds, request.aspect_ratio if first_frame else "",
    )
    output = {"video_path": path if delivered == original else str(delivered)}
    if request.capture_request:
        # Hash the serialized reference URI, including MIME, so the digest is
        # derived from the data submitted even if a source file later changes.
        output["submitted_request"] = {
            "model": target.model, "backend": target.backend, "prompt": video_request.prompt,
            "endpoint_id": hashlib.sha256(target.api_base.rstrip("/").encode()).hexdigest(),
            "resolution": video_request.resolution, "ratio": video_request.aspect_ratio,
            "duration": video_request.duration_seconds, "generate_audio": video_request.generate_audio,
            "reference_mode": video_request.reference_mode,
            "reference_sha256": [hashlib.sha256(uri.encode()).hexdigest() for uri in refs],
            "first_frame_sha256": hashlib.sha256(first_frame.encode()).hexdigest() if first_frame else None,
        }
        if timing:
            output["submitted_request"]["delivery_timing"] = timing
        if transport:
            output["submitted_request"]["transport"] = transport
        if save_dir:
            from jiuwenswarm.server.runtime.designer.pipeline.request_snapshot import snapshot

            try:
                request_id = await asyncio.to_thread(snapshot, Path(save_dir), output["submitted_request"],
                                                     refs, first_frame, request.reference_file)
                output["submitted_request"]["id"] = request_id
            except (OSError, ValueError) as exc:
                output["submitted_request"]["replay_error"] = type(exc).__name__
    return output


async def replay_video(request_id: str, directory: Path) -> dict:
    from jiuwenswarm.server.runtime.designer.pipeline.request_snapshot import restore

    target = slot_settings("video")
    inputs = await asyncio.to_thread(restore, directory, request_id,
                                     hashlib.sha256(target.api_base.rstrip("/").encode()).hexdigest(),
                                     target.model, target.backend)
    return await generate_video(DesignerVideoRequest(**inputs), save_dir=str(directory))


def vllm_omni_endpoint(kind: Kind, api_base: str | None, model: str | None) -> tuple[str, str, str]:
    """(api_key, api_base, model) for a ComfyUI node pinned to vLLM-Omni.

    The node's own URL / model win; the Settings slot fills the gaps only when it
    is itself a vLLM-Omni endpoint, so another vendor's key never reaches the node's server.
    """
    settings = slot_settings(kind)
    if settings.backend != gen_toolkits.VLLM_OMNI:
        settings = SlotSettings("", "", "", None)
    return (
        settings.api_key,
        (api_base or "").strip() or settings.api_base,
        (model or "").strip() or settings.model,
    )
