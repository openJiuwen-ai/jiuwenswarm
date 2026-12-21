# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for jiuwenswarm.agents.harness.common.tools.gen_toolkits.

Every HTTP call is routed through an httpx.MockTransport, so no real network
request (and no real API key) is involved.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any, Callable

import httpx
import pytest
import requests

from jiuwenswarm.agents.harness.common.tools import gen_toolkits as gt

_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
_MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32

_MM_GLOBAL = "https://api.minimax.io/v1"
_MM_CHINA = "https://api.minimaxi.com/v1"
_MM_BAD_KEY = {"base_resp": {"status_code": 2049, "status_msg": "invalid api key"}}
_ARK_INTL = "https://ark.ap-southeast.bytepluses.com/api/v3"
_ARK_CN = "https://ark.cn-beijing.volces.com/api/v3"

Handler = Callable[[httpx.Request], httpx.Response]
_REAL_ASYNC_CLIENT = httpx.AsyncClient  # captured once so repeated patching in one test never stacks


def _patch_client(monkeypatch: pytest.MonkeyPatch, handler: Handler) -> list[httpx.Request]:
    """Route every httpx.AsyncClient built by the module through ``handler``;
    returns the list that records each request made."""
    seen: list[httpx.Request] = []

    def recording(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    class _Patched(_REAL_ASYNC_CLIENT):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            kwargs["transport"] = httpx.MockTransport(recording)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _Patched)
    return seen


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch: pytest.MonkeyPatch):
    """Polling loops must not really wait between polls."""

    async def instant(_seconds: float) -> None:
        return None

    monkeypatch.setattr(gt.asyncio, "sleep", instant)


# Thin adapters that keep the call sites below flat: (backend, api_key, api_base, model, ...).
def _image(backend, api_key, api_base, model, prompt, aspect_ratio, save_dir):
    return gt.generate_image(gt.GenerationTarget(backend, api_key, api_base, model), prompt, aspect_ratio, save_dir)


def _submit(backend, api_key, api_base, model, prompt, ratio, resolution, seconds, audio, first_frame, save_dir):
    request = gt.VideoRequest(prompt, ratio, resolution, seconds, audio, first_frame)
    return gt.submit_video(gt.GenerationTarget(backend, api_key, api_base, model), request, save_dir)


def _check(backend, api_key, api_base, task_id, save_dir):
    return gt.check_video(gt.GenerationTarget(backend, api_key, api_base, ""), task_id, save_dir)


def _body(request: httpx.Request) -> dict[str, Any]:
    return json.loads(request.content.decode())


def _saved_path(result: str) -> Path:
    assert "Saved to: " in result, result
    return Path(result.split("Saved to: ", 1)[1].splitlines()[0].split(", ")[0].strip())


def _ark_error(code: str, message: str = "msg", status: int = 404) -> httpx.Response:
    return httpx.Response(status, json={"error": {"code": code, "message": message}})


# --------------------------------------------------------------------------- #
# Backend detection and dispatch
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize(
    "protocol,base,expected",
    [
        ("minimax", "https://anything.example/v1", "minimax"),  # saved 协议 wins
        ("modelark", "https://anything.example/v1", "modelark"),
        ("", _MM_CHINA, "minimax"),  # otherwise the host decides
        ("", "https://ark.cn-beijing.volces.com/api/coding/v3", "modelark"),
        ("", "https://openrouter.ai/api/v1", None),
        ("", "https://notminimax.io/v1", None),
    ],
)
def test_detect_backend(monkeypatch, protocol, base, expected):
    monkeypatch.setenv("TEST_GEN_PROTOCOL", protocol)
    assert gt.detect_backend("TEST_GEN_PROTOCOL", base) == expected


@pytest.mark.asyncio
async def test_unknown_backend_is_an_error():
    assert "unknown generation backend" in await _image("nope", "k", "b", "m", "p", "1:1", None)
    assert "unknown generation backend" in await _check("nope", "k", "b", "id", None)


# --------------------------------------------------------------------------- #
# MiniMax
# --------------------------------------------------------------------------- #

def _mm_ok_image() -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "data": [{"b64_json": base64.b64encode(_PNG).decode(), "size": "1424x800"}],
            "output_format": "jpeg",
        },
    )


@pytest.mark.asyncio
async def test_minimax_image_success(monkeypatch, tmp_path):
    seen = _patch_client(monkeypatch, lambda r: _mm_ok_image())
    result = await _image("minimax", "sk-x", _MM_GLOBAL, "MiniMax-H3-Image", "a fox", "16:9", str(tmp_path))
    saved = _saved_path(result)
    assert saved.parent == tmp_path and saved.read_bytes() == _PNG
    assert str(seen[0].url) == "https://api.minimax.io/v1/images/generations"
    assert seen[0].headers["authorization"] == "Bearer sk-x"
    body = _body(seen[0])
    assert body["model"] == "MiniMax-H3-Image"
    assert body["response_format"] == "b64_json"
    assert body["size"] == "auto"
    assert body["aspect_ratio"] == "16:9"
    assert body["area"] == "1K"
    assert "width" not in body and "height" not in body


@pytest.mark.asyncio
async def test_minimax_image_explicit_size_sends_wxh_size(monkeypatch, tmp_path):
    seen = _patch_client(monkeypatch, lambda r: _mm_ok_image())
    target = gt.GenerationTarget("minimax", "k", _MM_GLOBAL, "MiniMax-H3-Image")
    await gt.generate_image(target, "fox", "16:9", str(tmp_path), gt.ImageOptions(size="1424x800"))
    body = _body(seen[0])
    assert body["size"] == "1424x800"
    assert "aspect_ratio" not in body and "area" not in body
    assert "width" not in body and "height" not in body


@pytest.mark.asyncio
async def test_minimax_region_failover_and_bad_key(monkeypatch, tmp_path):
    def china_rejects(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_MM_BAD_KEY) if request.url.host == "api.minimaxi.com" else _mm_ok_image()

    seen = _patch_client(monkeypatch, china_rejects)
    result = await _image("minimax", "k", _MM_CHINA, "MiniMax-H3-Image", "p", "1:1", str(tmp_path))
    assert result.startswith("Image generated successfully!")
    assert [r.url.host for r in seen] == ["api.minimaxi.com", "api.minimax.io"]

    seen = _patch_client(monkeypatch, lambda r: httpx.Response(200, json=_MM_BAD_KEY))
    result = await _image("minimax", "k", _MM_GLOBAL, "MiniMax-H3-Image", "p", "1:1", str(tmp_path))
    assert result.startswith("[ERROR]: MiniMax rejected the API key") and len(seen) == 2


@pytest.mark.asyncio
async def test_minimax_image_400_surfaces_api_error_detail(monkeypatch, tmp_path):
    payload = {
        "type": "error",
        "error": {
            "type": "bad_request_error",
            "message": "invalid params, unknown model (2013)",
            "http_code": "400",
        },
    }
    _patch_client(monkeypatch, lambda r: httpx.Response(400, json=payload))
    result = await _image(
        "minimax", "k", _MM_GLOBAL, "some-brand-new-image", "p", "1:1", str(tmp_path)
    )
    assert result.startswith("[ERROR]: MiniMax image generation failed:")
    assert "unknown model" in result
    assert "模型不支持、请求格式未知" not in result


@pytest.mark.asyncio
async def test_minimax_image_custom_model_name_is_sent_without_whitelist(monkeypatch, tmp_path):
    seen = _patch_client(monkeypatch, lambda r: _mm_ok_image())
    await _image("minimax", "k", _MM_GLOBAL, "some-brand-new-image", "p", "1:1", str(tmp_path))
    assert _body(seen[0])["model"] == "some-brand-new-image"


@pytest.mark.asyncio
async def test_minimax_image_references_use_edits_endpoint(monkeypatch, tmp_path):
    ref = tmp_path / "ref.png"
    ref.write_bytes(_PNG)
    seen = _patch_client(monkeypatch, lambda r: _mm_ok_image())
    target = gt.GenerationTarget("minimax", "k", _MM_GLOBAL, "MiniMax-H3-Image")
    await gt.generate_image(
        target, "edit the cat", "16:9", str(tmp_path),
        gt.ImageOptions(reference_image_uris=(str(ref),)),
    )
    assert str(seen[0].url) == "https://api.minimax.io/v1/images/edits"
    body = _body(seen[0])
    assert body["images"][0]["image_url"].startswith("data:image/png;base64,")


@pytest.mark.asyncio
async def test_minimax_image_url_result_is_downloaded_asynchronously(monkeypatch, tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/images/generations":
            return httpx.Response(200, json={"data": [{"url": "https://cdn.example/img.png"}]})
        if str(request.url) == "https://cdn.example/img.png":
            return httpx.Response(200, content=_PNG)
        return httpx.Response(404)

    seen = _patch_client(monkeypatch, handler)
    result = await _image("minimax", "k", _MM_GLOBAL, "MiniMax-H3-Image", "a fox", "16:9", str(tmp_path))
    saved = _saved_path(result)
    assert saved.read_bytes() == _PNG
    assert [str(r.url) for r in seen] == [
        "https://api.minimax.io/v1/images/generations",
        "https://cdn.example/img.png",
    ]


def _mm_video_handler(statuses: list[str], *, error: Any = None) -> Handler:
    remaining = list(statuses)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v2/video_generation":
            return httpx.Response(200, json={"task_id": "T1", "base_resp": {"status_code": 0}})
        if request.url.path == "/v2/query/video_generation/T1":
            status = remaining.pop(0) if len(remaining) > 1 else remaining[0]
            task: dict[str, Any] = {"status": status}
            if status == "succeeded":
                task["content"] = {"url": "https://cdn.example/v.mp4"}
            if error is not None:
                task["error"] = error
            return httpx.Response(200, json={"task": task, "base_resp": {"status_code": 0}})
        if request.url.host == "cdn.example":
            return httpx.Response(200, content=_MP4)
        return httpx.Response(404)

    return handler


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "requested", "expected"),
    [
        ("MiniMax-H3", "1080p", "2K"),
        ("MiniMax-H3-Highspeed", "1080p", "768P"),
        ("MiniMax-H3-Lite", "480p", "480P"),
        ("MiniMax-H3-Max", "2K", "768P"),
        ("minimax/MiniMax-H3-Highspeed-01", "2K", "768P"),
        ("MiniMax H3 Lite", "1080p", "768P"),
    ],
)
async def test_minimax_video_submit_poll_download(monkeypatch, tmp_path, model, requested, expected):
    seen = _patch_client(monkeypatch, _mm_video_handler(["queued", "running", "succeeded"]))
    result = await _submit(
        "minimax", "k", _MM_GLOBAL, model, "fox", "9:16", requested, 15, True,
        "data:image/png;base64,AAA", str(tmp_path),
    )
    assert result.startswith("Video generated successfully!")
    assert (tmp_path / "video_T1.mp4").read_bytes() == _MP4
    body = _body(seen[0])
    assert body["model"] == model
    assert body["resolution"] == expected and body["duration"] == 15 and body["ratio"] == "9:16"
    assert body["content"][1]["role"] == "first_frame"
    assert "authorization" not in seen[-1].headers  # the pre-signed download must not carry the key


async def test_designer_receipt_matches_normalized_minimax_http_body(monkeypatch, tmp_path):
    import hashlib
    from jiuwenswarm.server.runtime.designer import media_generation as mg

    seen = _patch_client(monkeypatch, _mm_video_handler(["succeeded"]))
    target = gt.GenerationTarget("minimax", "test", _MM_GLOBAL, "MiniMax-H3")
    monkeypatch.setattr(mg, "_target", lambda *_: target)
    request = mg.DesignerVideoRequest("Maya holds a disk.", "16:9", "480p", duration=5,
                                      reference_images=("https://example.invalid/card.png",), capture_request=True)
    result = await mg.generate_video(request, save_dir=str(tmp_path))
    body = _body(seen[0])
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    receipt = result["submitted_request"]["transport"]
    assert receipt["sha256"] == hashlib.sha256(encoded).hexdigest()
    assert receipt["settings"]["resolution"] == body["resolution"] == "768P"
    assert "example.invalid" not in str(receipt)


@pytest.mark.parametrize(
    "model,requested,expected",
    [
        ("MiniMax-H3", "480P", "768P"),
        ("MiniMax-H3", "480p", "768P"),
        ("MiniMax-H3", "720P", "768P"),
        ("MiniMax-H3", "1080p", "2K"),
        ("MiniMax-H3", "2K", "2K"),
        ("MiniMax-H3", "", "768P"),
        ("MiniMax-H3-Highspeed", "480P", "480P"),
        ("MiniMax-H3-Highspeed", "480p", "480P"),
        ("MiniMax-H3-Highspeed", "720P", "768P"),
        ("MiniMax-H3-Highspeed", "2K", "768P"),
        ("MiniMax-H3-Lite", "480P", "480P"),
        ("MiniMax-H3-Lite", "2K", "768P"),
        ("MiniMax-H3-Max", "480P", "480P"),
        ("MiniMax-H3-Max", "1080p", "768P"),
        ("MiniMax-H3-Max", "2K", "768P"),
    ],
)
def test_minimax_video_resolution_follows_the_configured_model(model, requested, expected):
    assert gt._minimax_video_resolution(requested, model) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "model,requested,expected",
    [
        ("MiniMax-H3", "480P", "768P"),
        ("MiniMax-H3-Highspeed", "480P", "480P"),
        ("MiniMax-H3-Lite", "480P", "480P"),
        ("MiniMax-H3-Max", "480P", "480P"),
    ],
)
async def test_minimax_video_submit_keeps_supported_480p(monkeypatch, tmp_path, model, requested, expected):
    seen = _patch_client(monkeypatch, _mm_video_handler(["succeeded"]))
    result = await _submit(
        "minimax", "k", _MM_GLOBAL, model, "fox", "16:9", requested, 5, False, None, str(tmp_path),
    )
    assert result.startswith("Video generated successfully!")
    assert _body(seen[0])["resolution"] == expected


@pytest.mark.asyncio
async def test_minimax_video_pending_and_failed(monkeypatch, tmp_path):
    _patch_client(monkeypatch, _mm_video_handler(["running"]))
    pending = await _submit("minimax", "k", _MM_GLOBAL, "m", "p", "16:9", "720p", 5, False, None, str(tmp_path))
    assert "Video job T1 submitted and still running" in pending and "job_id=T1" in pending

    _patch_client(monkeypatch, _mm_video_handler(["failed"], error={"code": "E9", "message": "content policy"}))
    failed = await _submit("minimax", "k", _MM_GLOBAL, "m", "p", "16:9", "720p", 5, False, None, str(tmp_path))
    assert failed == "[ERROR]: video job T1 ended with status failed: E9 content policy"


@pytest.mark.asyncio
async def test_minimax_check_video(monkeypatch, tmp_path):
    _patch_client(monkeypatch, _mm_video_handler(["running"]))
    assert await _check("minimax", "k", _MM_GLOBAL, "T1", str(tmp_path)) == "Video job T1 is still running."
    _patch_client(monkeypatch, _mm_video_handler(["succeeded"]))
    result = await _check("minimax", "k", _MM_GLOBAL, "T1", str(tmp_path))
    assert result.startswith("Video generated successfully!") and (tmp_path / "video_T1.mp4").exists()


def _unreachable(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("[Errno 11001] getaddrinfo failed", request=request)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("backend", "api_base"),
    [("minimax", _MM_CHINA), ("modelark", _ARK_INTL), ("dashscope", "https://dashscope.aliyuncs.com/api/v1")],
)
async def test_check_video_keeps_job_pending_when_provider_unreachable(monkeypatch, tmp_path, backend, api_base):
    _patch_client(monkeypatch, _unreachable)
    result = await _check(backend, "k", api_base, "T1", str(tmp_path))
    assert result.startswith("Video job T1 is still unconfirmed") and "getaddrinfo failed" in result


@pytest.mark.asyncio
async def test_minimax_check_video_keeps_job_pending_when_download_times_out(monkeypatch, tmp_path):
    succeeded = _mm_video_handler(["succeeded"])

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "cdn.example":
            raise httpx.ReadTimeout("timed out", request=request)
        return succeeded(request)

    _patch_client(monkeypatch, handler)
    result = await _check("minimax", "k", _MM_GLOBAL, "T1", str(tmp_path))
    assert result.startswith("Video job T1 is still unconfirmed")


@pytest.mark.asyncio
async def test_minimax_video_submit_polls_past_a_dns_failure(monkeypatch, tmp_path):
    rendering = _mm_video_handler(["running", "succeeded"])
    failures = iter([True])

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/v2/query/") and next(failures, False):
            return _unreachable(request)
        return rendering(request)

    _patch_client(monkeypatch, handler)
    result = await _submit("minimax", "k", _MM_GLOBAL, "m", "p", "16:9", "720p", 5, False, None, str(tmp_path))
    assert result.startswith("Video generated successfully!")


# --------------------------------------------------------------------------- #
# ModelArk
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
async def test_modelark_image_success_always_requests_2k(monkeypatch, tmp_path):
    data = [{"b64_json": base64.b64encode(_PNG).decode()}]
    seen = _patch_client(monkeypatch, lambda r: httpx.Response(200, json={"data": data}))
    result = await _image("modelark", "ak", _ARK_INTL, "seedream-5-0-260128", "a fox", "16:9", str(tmp_path))
    assert _saved_path(result).read_bytes() == _PNG
    assert str(seen[0].url) == f"{_ARK_INTL}/images/generations"
    body = _body(seen[0])
    # the lite model only accepts 2k/3k/4k/WxH, so the tier is always 2k
    assert body["size"] == "2k" and body["watermark"] is False and "16:9" in body["prompt"]


@pytest.mark.asyncio
async def test_modelark_model_not_activated_gives_account_hint_without_retry(monkeypatch, tmp_path):
    seen = _patch_client(monkeypatch, lambda r: _ark_error("ModelNotOpen", "not activated"))
    result = await _image("modelark", "k", _ARK_INTL, "dola-seedream-5-0-pro-260628", "p", "1:1", str(tmp_path))
    assert result.startswith("[ERROR]: ModelArk image generation failed: ModelNotOpen")
    assert "Activate this model" in result and "report it to the user" in result
    assert len(seen) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("base", [_ARK_CN, _ARK_INTL])
@pytest.mark.parametrize("operation", ["image", "submit", "check"])
async def test_modelark_auth_failure_stays_on_configured_region(monkeypatch, tmp_path, base, operation):
    seen = _patch_client(monkeypatch, lambda r: _ark_error("AuthenticationError", "bad key", 401))
    if operation == "image":
        result = await _image("modelark", "k", base, "m", "p", "1:1", str(tmp_path))
    elif operation == "submit":
        result = await _submit("modelark", "k", base, "m", "p", "16:9", "720p", 5, False, None, str(tmp_path))
    else:
        result = await _check("modelark", "k", base, "cgt-1", str(tmp_path))
    assert result.startswith("[ERROR]: ModelArk request failed on the configured region")
    assert len(seen) == 1 and str(seen[0].url).startswith(f"{base}/")


@pytest.mark.asyncio
@pytest.mark.parametrize("base", ["https://proxy.example/api/v3", "https://ark.cn-beijing.volces.com/api/coding/v3"])
async def test_modelark_generation_rejects_non_regular_official_api_before_sending_key(monkeypatch, tmp_path, base):
    seen = _patch_client(monkeypatch, lambda r: pytest.fail("unexpected request"))
    image = await _image("modelark", "k", base, "m", "p", "1:1", str(tmp_path))
    submit = await _submit("modelark", "k", base, "m", "p", "16:9", "720p", 5, False, None, str(tmp_path))
    check = await _check("modelark", "k", base, "cgt-1", str(tmp_path))
    assert all(result.startswith("[ERROR]: Use an official regional Ark") for result in (image, submit, check))
    assert not seen


def _ark_video_handler(statuses: list[str], *, error: Any = None) -> Handler:
    remaining = list(statuses)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/contents/generations/tasks"):
            return httpx.Response(200, json={"id": "cgt-1"})
        if request.url.path.endswith("/contents/generations/tasks/cgt-1"):
            status = remaining.pop(0) if len(remaining) > 1 else remaining[0]
            payload: dict[str, Any] = {"id": "cgt-1", "status": status}
            if status == "succeeded":
                payload["content"] = {"video_url": "https://cdn.example/v.mp4"}
            if error is not None:
                payload["error"] = error
            return httpx.Response(200, json=payload)
        if request.url.host == "cdn.example":
            return httpx.Response(200, content=_MP4)
        return httpx.Response(404)

    return handler


@pytest.mark.asyncio
async def test_modelark_video_submit_poll_download(monkeypatch, tmp_path):
    seen = _patch_client(monkeypatch, _ark_video_handler(["queued", "running", "succeeded"]))
    result = await _submit(
        "modelark", "ak", _ARK_INTL, "dreamina-seedance-2-5-260628", "fox", "16:9", "1080p", 5, True,
        "data:image/png;base64,AAA", str(tmp_path),
    )
    assert result.startswith("Video generated successfully!")
    assert (tmp_path / "video_cgt-1.mp4").read_bytes() == _MP4
    body = _body(seen[0])
    assert body["ratio"] == "adaptive"  # with a first frame the output follows that frame
    assert body["generate_audio"] is True and body["watermark"] is False and body["resolution"] == "1080p"
    assert "authorization" not in seen[-1].headers


@pytest.mark.asyncio
@pytest.mark.parametrize("resolution", ["480p", "720p", "1080p", "4k"])
async def test_modelark_seedance_25_keeps_duration_and_resolution(monkeypatch, tmp_path, resolution):
    seen = _patch_client(monkeypatch, _ark_video_handler(["succeeded"]))
    await _submit(
        "modelark", "ak", _ARK_INTL, "doubao-seedance-2-5-260628", "fox", "16:9", resolution, 25, False,
        None, str(tmp_path),
    )
    assert _body(seen[0])["duration"] == 25
    assert _body(seen[0])["resolution"] == resolution


@pytest.mark.asyncio
async def test_modelark_video_usage_limit_gets_account_hint(monkeypatch, tmp_path):
    error = {"code": "SetLimitExceeded", "message": "usage limit reached"}
    _patch_client(monkeypatch, _ark_video_handler(["failed"], error=error))
    result = await _submit("modelark", "k", _ARK_INTL, "m", "p", "16:9", "720p", 5, False, None, str(tmp_path))
    assert "ended with status failed: SetLimitExceeded" in result
    assert "Safe Experience Mode" in result and "report it to the user" in result


@pytest.mark.asyncio
async def test_modelark_video_pending_tells_agent_not_to_shell_sleep(monkeypatch, tmp_path):
    _patch_client(monkeypatch, _ark_video_handler(["running"]))
    pending = await _submit("modelark", "k", _ARK_INTL, "m", "p", "16:9", "720p", 5, False, None, str(tmp_path))
    assert "Video job cgt-1 submitted and still running" in pending and "do not use shell sleep" in pending
    check = await _check("modelark", "k", _ARK_INTL, "cgt-1", str(tmp_path))
    assert "still running" in check and "do not use shell sleep" in check
    # a 5 s Seedance clip takes ~2.5 min to render; the in-call wait must outlast that
    assert gt._MODELARK_MAX_POLL_SECONDS >= 240


# --------------------------------------------------------------------------- #
# Reference images (MiniMax / ModelArk)
# --------------------------------------------------------------------------- #

_REF_A = "data:image/png;base64,QUFB"
_REF_B = "https://cdn.example/b.png"


def _ref_request(**overrides: Any) -> gt.VideoRequest:
    fields: dict[str, Any] = {
        "prompt": "fox", "aspect_ratio": "16:9", "resolution": "720p", "duration_seconds": 5,
        "reference_image_uris": (_REF_A, _REF_B),
    }
    fields.update(overrides)
    return gt.VideoRequest(**fields)


@pytest.mark.parametrize(
    "first_frame,reference_mode,expected_roles",
    [
        (None, False, ["reference_image", "reference_image"]),
        ("data:image/png;base64,RkY=", False, ["first_frame", "reference_image", "reference_image"]),
        # reference mode folds the first frame into the references
        ("data:image/png;base64,RkY=", True, ["reference_image", "reference_image", "reference_image"]),
        # a first frame that is already a reference is not sent twice
        (_REF_A, False, ["reference_image", "reference_image"]),
    ],
)
def test_video_content_roles(first_frame, reference_mode, expected_roles):
    request = _ref_request(first_frame_data_uri=first_frame, reference_mode=reference_mode)
    frame, refs = gt._video_references(request)
    content = gt._video_content("fox", frame, refs)
    assert content[0] == {"type": "text", "text": "fox"}
    assert [part["role"] for part in content[1:]] == expected_roles


@pytest.mark.asyncio
async def test_minimax_and_modelark_video_send_reference_images(monkeypatch, tmp_path):
    seen = _patch_client(monkeypatch, _mm_video_handler(["succeeded"]))
    await gt.submit_video(gt.GenerationTarget("minimax", "k", _MM_GLOBAL, "MiniMax-H3"), _ref_request(), str(tmp_path))
    assert [part.get("role") for part in _body(seen[0])["content"]] == [None, "reference_image", "reference_image"]

    seen = _patch_client(monkeypatch, _ark_video_handler(["succeeded"]))
    await gt.submit_video(gt.GenerationTarget("modelark", "k", _ARK_INTL, "doubao-seedance-2-0"), _ref_request(), str(tmp_path))
    body = _body(seen[0])
    assert [part.get("role") for part in body["content"]] == [None, "reference_image", "reference_image"]
    assert body["ratio"] == "16:9"  # only a literal first frame makes the ratio adaptive


@pytest.mark.asyncio
async def test_extra_video_options_are_vllm_omni_only():
    target = gt.GenerationTarget("minimax", "k", _MM_GLOBAL, "MiniMax-H3")
    result = await gt.submit_video(target, _ref_request(extra={"seed": 1}), None)
    assert result == "[ERROR]: extra video request options are only supported by vLLM-Omni."


@pytest.mark.asyncio
async def test_modelark_image_explicit_size_and_references(monkeypatch, tmp_path):
    data = [{"b64_json": base64.b64encode(_PNG).decode()}]
    seen = _patch_client(monkeypatch, lambda r: httpx.Response(200, json={"data": data}))
    options = gt.ImageOptions(size="1280*720", reference_image_uris=(_REF_A,))
    await gt.generate_image(gt.GenerationTarget("modelark", "k", _ARK_INTL, "m"), "fox", "16:9", str(tmp_path), options)
    body = _body(seen[0])
    assert body["size"] == "1280x720"
    assert body["image"] == [_REF_A] and body["prompt"] == "fox"


# --------------------------------------------------------------------------- #
# DashScope
# --------------------------------------------------------------------------- #

_DS_CN = "https://dashscope.aliyuncs.com/api/v1"
_DS_INTL = "https://dashscope-intl.aliyuncs.com/api/v1"
_TOKEN_PLAN = "https://token-plan.cn-beijing.maas.aliyuncs.com"
_WORKSPACE = "https://workspace-id.cn-beijing.maas.aliyuncs.com"


@pytest.mark.parametrize(
    "protocol,base,expected",
    [
        ("dashscope", "https://anything.example/v1", "dashscope"),
        ("vllm-omni", "http://127.0.0.1:8091/v1", "vllm-omni"),
        ("", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "dashscope"),
        ("", f"{_TOKEN_PLAN}/compatible-mode/v1", "dashscope"),
        ("", f"{_WORKSPACE}/api/v1", "dashscope"),
        ("", "https://single.maas.aliyuncs.com/v1", None),
        ("", "https://team.workspace.cn-beijing.maas.aliyuncs.com/v1", None),
        ("", "https://coding-intl.dashscope.aliyuncs.com/v1", None),
        ("", "http://127.0.0.1:8091/v1", None),  # a local server is only vLLM-Omni when the 协议 says so
    ],
)
def test_detect_new_backends(monkeypatch, protocol, base, expected):
    monkeypatch.setenv("TEST_GEN_PROTOCOL", protocol)
    assert gt.detect_backend("TEST_GEN_PROTOCOL", base) == expected


@pytest.mark.parametrize(
    "configured,expected",
    [
        ("https://dashscope.aliyuncs.com/compatible-mode/v1", _DS_CN),
        ("https://dashscope-intl.aliyuncs.com/compatible-mode/v1/", _DS_INTL),
        (_DS_INTL, _DS_INTL),
        (_TOKEN_PLAN, f"{_TOKEN_PLAN}/api/v1"),
        (f"{_TOKEN_PLAN}/v1", f"{_TOKEN_PLAN}/api/v1"),
        (f"{_WORKSPACE}:8443/compatible-mode", f"{_WORKSPACE}:8443/api/v1"),
        (f"{_WORKSPACE}/other/path", f"{_WORKSPACE}/api/v1"),
        (f"{_TOKEN_PLAN}/compatible-mode/v1/", f"{_TOKEN_PLAN}/api/v1"),
        (f"{_TOKEN_PLAN}/api/v1", f"{_TOKEN_PLAN}/api/v1"),
        (f"{_WORKSPACE}/apps/anthropic", f"{_WORKSPACE}/api/v1"),
        ("https://coding-intl.dashscope.aliyuncs.com/v1", "https://coding-intl.dashscope.aliyuncs.com/v1"),
        ("", _DS_CN),
    ],
)
def test_dashscope_base(configured, expected):
    assert gt.dashscope_generation_base(configured) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("profile,expected_profile,expected_base", [
    ("", "dashscope", f"{_TOKEN_PLAN}/api/v1"),
    ("dashscope", "dashscope", f"{_TOKEN_PLAN}/api/v1"),
    ("generic", "generic", f"{_TOKEN_PLAN}/v1"),
])
async def test_legacy_image_tool_configures_agent_core(monkeypatch, tmp_path, profile, expected_profile, expected_base):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from openjiuwen.core.foundation import llm
    from jiuwenswarm.agents.harness.common.tools import image_tools
    from jiuwenswarm.common import config

    settings = {"client_provider": "OpenAI", "model_name": "qwen-image-3.0-pro",
                "api_key": "test-key", "api_base": f"{_TOKEN_PLAN}/v1", "endpoint_profile": profile}
    monkeypatch.setattr(config, "get_config", lambda: {"models": {"image_gen": {"model_client_config": settings}}})
    monkeypatch.setattr(image_tools, "get_agent_workspace_dir", lambda: tmp_path)
    client_config = Mock()
    monkeypatch.setattr(llm, "ModelClientConfig", client_config)
    generate = AsyncMock(return_value=SimpleNamespace(images_base64=[base64.b64encode(_PNG)]))
    monkeypatch.setattr(llm, "Model", Mock(return_value=SimpleNamespace(generate_image=generate)))
    result = await image_tools._invoke_model_image_generation("a fox")
    assert Path(result["image_path"]).read_bytes() == _PNG
    assert client_config.call_args.kwargs["endpoint_profile"] == expected_profile
    assert client_config.call_args.kwargs["api_base"] == expected_base


def _ds_video_handler(statuses: list[str], *, rejected_host: str = "") -> Handler:
    remaining = list(statuses)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == rejected_host:
            return httpx.Response(401, json={"code": "InvalidApiKey", "message": "Invalid API-key provided."})
        if request.url.path.endswith("/services/aigc/video-generation/video-synthesis"):
            return httpx.Response(200, json={"output": {"task_id": "ds-1", "task_status": "PENDING"}})
        if request.url.path.endswith("/tasks/ds-1"):
            status = remaining.pop(0) if len(remaining) > 1 else remaining[0]
            output: dict[str, Any] = {"task_id": "ds-1", "task_status": status}
            if status == "SUCCEEDED":
                output["video_url"] = "https://cdn.example/v.mp4"
            if status == "FAILED":
                output.update(code="DataInspectionFailed", message="unsafe")
            return httpx.Response(200, json={"output": output})
        if request.url.host == "cdn.example":
            return httpx.Response(200, content=_MP4)
        return httpx.Response(404)

    return handler


@pytest.mark.asyncio
@pytest.mark.parametrize("native_base", [_DS_CN, f"{_TOKEN_PLAN}/api/v1"])
async def test_dashscope_wan3_reference_video(monkeypatch, tmp_path, native_base):
    seen = _patch_client(monkeypatch, _ds_video_handler(["RUNNING", "SUCCEEDED"]))
    request = _ref_request(size="1280*720", generate_audio=True)
    api_base = native_base.removesuffix("/api/v1") + "/compatible-mode/v1"
    target = gt.GenerationTarget("dashscope", "sk", api_base, "wan3.0-video")
    result = await gt.submit_video(target, request, str(tmp_path))
    assert result.startswith("Video generated successfully!")
    assert (tmp_path / "video_ds-1.mp4").read_bytes() == _MP4
    submit = seen[0]
    assert str(submit.url) == f"{native_base}/services/aigc/video-generation/video-synthesis"
    assert submit.headers["x-dashscope-async"] == "enable"
    body = _body(submit)
    assert body["model"] == "wan3.0-video"
    assert body["input"]["media"] == [
        {"type": "reference_image", "url": _REF_A}, {"type": "reference_image", "url": _REF_B},
    ]
    assert body["parameters"] == {"duration": 5, "audio": True, "resolution": "720P", "ratio": "16:9"}
    assert str(seen[1].url) == f"{native_base}/tasks/ds-1"


@pytest.mark.parametrize(
    "model,first_frame,reference_uris,expected_input,expected_parameters",
    [
        # wan3 with a lone first frame is image-to-video at a resolution tier
        ("wan3.0-video-prime", "data:image/png;base64,RkY=", (), {"img_url": "data:image/png;base64,RkY="},
         {"duration": 5, "audio": False, "resolution": "720P"}),
        # wan3 text-to-video
        ("wan3.0-video", None, (), {}, {"duration": 5, "audio": False, "resolution": "720P", "ratio": "16:9"}),
        # wan2.x references ride reference_urls with a multi-shot layout
        ("wan2.6-r2v", None, (_REF_A,), {"reference_urls": [_REF_A]},
         {"duration": 5, "size": "1280*720", "shot_type": "multi"}),
    ],
)
def test_dashscope_video_body_modes(model, first_frame, reference_uris, expected_input, expected_parameters):
    request = gt.VideoRequest("fox", "16:9", "720p", 5, first_frame_data_uri=first_frame,
                              reference_image_uris=reference_uris)
    body = gt._dashscope_video_body(model, request, None)
    assert body["input"] == {"prompt": "fox", **expected_input}
    assert body["parameters"] == expected_parameters


def test_dashscope_video_size_snaps_480p():
    request = gt.VideoRequest("fox", "16:9", "480p", 5, size="854*480")
    assert gt._dashscope_video_size(request) == "832*480"
    assert gt._dashscope_video_size(gt.VideoRequest("fox", "9:16", "1080p", 5)) == "1080*1920"


@pytest.mark.asyncio
async def test_dashscope_wan3_file_reference_is_uploaded(monkeypatch, tmp_path):
    storyboard = tmp_path / "storyboard.md"
    storyboard.write_text("# shots")
    uploads: list[tuple[str, str, str]] = []

    def fake_upload(model: str, path: str, api_key: str, base: str) -> str:
        uploads.append((model, path, base))
        return "oss://bucket/storyboard.md"

    monkeypatch.setattr(gt, "_dashscope_upload_file", fake_upload)
    seen = _patch_client(monkeypatch, _ds_video_handler(["SUCCEEDED"]))
    request = gt.VideoRequest("fox", "16:9", "720p", 5, reference_file_path=str(storyboard))
    await gt.submit_video(gt.GenerationTarget("dashscope", "sk", _DS_CN, "wan3.0-video"), request, str(tmp_path))
    assert uploads == [("wan3.0-video", str(storyboard), _DS_CN)]
    assert seen[0].headers["x-dashscope-ossresourceresolve"] == "enable"
    assert _body(seen[0])["input"]["media"] == [{"type": "file", "url": "oss://bucket/storyboard.md"}]


@pytest.mark.asyncio
async def test_dashscope_region_failover_pending_and_failed(monkeypatch, tmp_path):
    seen = _patch_client(monkeypatch, _ds_video_handler(["SUCCEEDED"], rejected_host="dashscope.aliyuncs.com"))
    target = gt.GenerationTarget("dashscope", "sk", _DS_CN, "wan3.0-video")
    result = await gt.submit_video(target, _ref_request(), str(tmp_path))
    assert result.startswith("Video generated successfully!")
    assert [r.url.host for r in seen[:2]] == ["dashscope.aliyuncs.com", "dashscope-intl.aliyuncs.com"]
    assert seen[2].url.host == "dashscope-intl.aliyuncs.com"  # polling stays on the region that accepted the key

    _patch_client(monkeypatch, _ds_video_handler(["RUNNING"]))
    pending = await gt.submit_video(target, _ref_request(), str(tmp_path))
    assert "Video job ds-1 submitted and still running" in pending
    assert "still running" in await gt.check_video(target, "ds-1", str(tmp_path))

    _patch_client(monkeypatch, _ds_video_handler(["FAILED"]))
    failed = await gt.check_video(target, "ds-1", str(tmp_path))
    assert failed == "[ERROR]: video job ds-1 ended with status failed: DataInspectionFailed unsafe"


@pytest.mark.asyncio
@pytest.mark.parametrize("native_base", [_DS_CN, f"{_TOKEN_PLAN}/api/v1", f"{_WORKSPACE}/api/v1"])
async def test_dashscope_qwen_image_with_references(monkeypatch, tmp_path, native_base):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/services/aigc/multimodal-generation/generation"):
            content = [{"image": "https://cdn.example/i.png"}]
            return httpx.Response(200, json={"output": {"choices": [{"message": {"content": content}}]}})
        return httpx.Response(200, content=_PNG)

    seen = _patch_client(monkeypatch, handler)
    options = gt.ImageOptions(size="1K", reference_image_uris=(_REF_A,))
    compatible_mode = native_base.removesuffix("/api/v1") + "/compatible-mode/v1"
    target = gt.GenerationTarget(gt.backend_from_protocol("", compatible_mode), "sk", compatible_mode, "qwen-image-3.0")
    result = await gt.generate_image(target, "a fox", "16:9", str(tmp_path), options)
    assert _saved_path(result).read_bytes() == _PNG
    assert str(seen[0].url) == f"{native_base}/services/aigc/multimodal-generation/generation"
    body = _body(seen[0])
    assert body["input"]["messages"][0]["content"] == [{"image": _REF_A}, {"text": "a fox"}]
    assert body["parameters"] == {"size": "1024*1024", "n": 1, "watermark": False}


# --------------------------------------------------------------------------- #
# vLLM-Omni
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
async def test_vllm_omni_video_submit_poll_download(monkeypatch, tmp_path):
    submitted: dict[str, Any] = {}
    statuses = ["in_progress", "completed"]

    def fake_submit(prompt: str, **kwargs: Any) -> str:
        submitted.update(prompt=prompt, **kwargs)
        return "vid-1"

    def fake_query(**kwargs: Any) -> gt.vllm_omni_gen.VllmOmniVideoStatus:
        return gt.vllm_omni_gen.VllmOmniVideoStatus(statuses.pop(0))

    def fake_download(*, output_path: Path, **kwargs: Any) -> Path:
        output_path.write_bytes(_MP4)
        return output_path

    monkeypatch.setattr(gt.vllm_omni_gen, "submit_vllm_omni_video_sync", fake_submit)
    monkeypatch.setattr(gt.vllm_omni_gen, "query_vllm_omni_video_sync", fake_query)
    monkeypatch.setattr(gt.vllm_omni_gen, "download_vllm_omni_video_sync", fake_download)
    target = gt.GenerationTarget("vllm-omni", "", "http://127.0.0.1:8091/v1", "")
    request = _ref_request(first_frame_data_uri="data:image/png;base64,RkY=", extra={"seed": 7})
    result = await gt.submit_video(target, request, str(tmp_path))
    assert (tmp_path / "video_vid-1.mp4").read_bytes() == _MP4 and "Saved to:" in result
    assert submitted["first_frame"] == "data:image/png;base64,RkY="
    assert submitted["reference_images"] == [_REF_A, _REF_B]
    assert submitted["size"] == "1280*720" and submitted["seed"] == 7 and submitted["api_key"] == ""


@pytest.mark.asyncio
async def test_vllm_omni_check_video_reports_failure(monkeypatch):
    monkeypatch.setattr(
        gt.vllm_omni_gen, "query_vllm_omni_video_sync",
        lambda **kwargs: gt.vllm_omni_gen.VllmOmniVideoStatus("failed", "OOM"),
    )
    target = gt.GenerationTarget("vllm-omni", "", "http://127.0.0.1:8091/v1", "")
    assert await gt.check_video(target, "vid-1", None) == "[ERROR]: video job vid-1 ended with status failed: OOM"


@pytest.mark.asyncio
async def test_vllm_omni_check_video_keeps_job_pending_when_server_unreachable(monkeypatch):
    def unreachable(**kwargs: Any) -> gt.vllm_omni_gen.VllmOmniVideoStatus:
        raise requests.ConnectionError("connection refused")

    monkeypatch.setattr(gt.vllm_omni_gen, "query_vllm_omni_video_sync", unreachable)
    target = gt.GenerationTarget("vllm-omni", "", "http://127.0.0.1:8091/v1", "")
    assert (await gt.check_video(target, "vid-1", None)).startswith("Video job vid-1 is still unconfirmed")


@pytest.mark.parametrize(
    ("aspect_ratio", "resolution", "expected"),
    [
        ("9:16", "720P", "720*1280"),
        ("16:9", "768P", "1360*768"),
        ("9:16", "2K", "1440*2560"),
        ("21:9", "1080p", "2192*944"),
        ("4:3", "480P", "736*560"),
        ("16:9", "8K", None),
    ],
)
def test_vllm_omni_size_covers_every_tier_and_ratio(aspect_ratio, resolution, expected):
    assert gt._vllm_omni_size(None, aspect_ratio, resolution) == expected
    assert gt._vllm_omni_size("640*480", aspect_ratio, resolution) == "640*480"


# --------------------------------------------------------------------------- #
# OpenRouter
# --------------------------------------------------------------------------- #

_OR = "https://openrouter.ai/api/v1"
_OR_TARGET = gt.GenerationTarget("openrouter", "sk-or", _OR, "google/gemini-3.1-flash-image")
_OR_VIDEO_TARGET = gt.GenerationTarget("openrouter", "sk-or", _OR, "bytedance/seedance-2.0-fast")


def _or_image_response(*urls: str) -> httpx.Response:
    images = [{"type": "image_url", "image_url": {"url": url}} for url in urls]
    return httpx.Response(200, json={"choices": [{"message": {"content": None, "images": images}}]})


def test_openrouter_is_not_auto_detected():
    """The chat tools keep their own OpenRouter path; only Design opts into the backend."""
    assert gt.detect_backend("TEST_GEN_PROTOCOL", _OR) is None
    assert gt.OPENROUTER not in gt.NATIVE_BACKENDS


@pytest.mark.asyncio
async def test_openrouter_image_sends_references_and_ratio(monkeypatch, tmp_path):
    data_uri = "data:image/png;base64," + base64.b64encode(_PNG).decode()
    seen = _patch_client(monkeypatch, lambda r: _or_image_response(data_uri))
    options = gt.ImageOptions(size="1424x800", reference_image_uris=("data:image/png;base64,AAA", "https://x/ref.png"))
    result = await gt.generate_image(_OR_TARGET, "the fox under a tree", "1:1", str(tmp_path), options)
    saved = _saved_path(result)
    assert saved.parent == tmp_path and saved.read_bytes() == _PNG and saved.suffix == ".png"
    assert str(seen[0].url) == f"{_OR}/chat/completions"
    assert seen[0].headers["authorization"] == "Bearer sk-or"
    body = _body(seen[0])
    assert body["model"] == "google/gemini-3.1-flash-image"
    assert body["modalities"] == ["image", "text"]
    assert body["image_config"] == {"aspect_ratio": "16:9"}  # the explicit size wins over the 1:1 hint
    content = body["messages"][0]["content"]
    assert [part["type"] for part in content] == ["image_url", "image_url", "text"]
    assert content[1]["image_url"]["url"] == "https://x/ref.png"
    assert content[2]["text"].startswith("the fox under a tree")


@pytest.mark.asyncio
async def test_openrouter_image_downloads_remote_url(monkeypatch, tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/chat/completions"):
            return _or_image_response("https://cdn.example/out.png")
        return httpx.Response(200, content=_PNG)

    seen = _patch_client(monkeypatch, handler)
    result = await gt.generate_image(_OR_TARGET, "a fox", "9:16", str(tmp_path))
    assert _saved_path(result).read_bytes() == _PNG
    assert str(seen[1].url) == "https://cdn.example/out.png"
    assert _body(seen[0])["image_config"] == {"aspect_ratio": "9:16"}


@pytest.mark.asyncio
async def test_openrouter_image_errors(monkeypatch, tmp_path):
    _patch_client(monkeypatch, lambda r: httpx.Response(402, json={"error": {"message": "Insufficient credits"}}))
    assert await gt.generate_image(_OR_TARGET, "a fox", "1:1", str(tmp_path)) == (
        "[ERROR]: OpenRouter image generation failed: 402 Insufficient credits"
    )
    _patch_client(monkeypatch, lambda r: httpx.Response(
        200, json={"choices": [{"message": {"content": "I cannot draw that", "images": []}}]}
    ))
    result = await gt.generate_image(_OR_TARGET, "a fox", "1:1", str(tmp_path))
    assert "no images" in result and "I cannot draw that" in result


def _or_video_handler(statuses: list[str], *, error: str = "") -> Handler:
    polls = iter(statuses)

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path.endswith("/videos"):
            return httpx.Response(202, json={"id": "gen-vid-1", "status": "pending"})
        if path.endswith("/content"):
            assert request.headers["authorization"] == "Bearer sk-or"
            return httpx.Response(200, content=_MP4)
        status = next(polls)
        return httpx.Response(200, json={"id": "gen-vid-1", "status": status, "error": error or None})

    return handler


@pytest.mark.asyncio
async def test_openrouter_video_references_poll_download(monkeypatch, tmp_path):
    seen = _patch_client(monkeypatch, _or_video_handler(["in_progress", "completed"]))
    request = gt.VideoRequest(
        "the fox runs", "16:9", "480P", 5, False, "data:image/png;base64,FRAME",
        reference_image_uris=("data:image/png;base64,FOX", "https://x/tree.png"),
    )
    result = await gt.submit_video(_OR_VIDEO_TARGET, request, str(tmp_path))
    assert _saved_path(result).read_bytes() == _MP4
    body = _body(seen[0])
    assert str(seen[0].url) == f"{_OR}/videos"
    assert body["resolution"] == "480p" and body["duration"] == 5 and body["aspect_ratio"] == "16:9"
    assert body["frame_images"] == [
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,FRAME"}, "frame_type": "first_frame"}
    ]
    assert [ref["image_url"]["url"] for ref in body["input_references"]] == [
        "data:image/png;base64,FOX", "https://x/tree.png",
    ]
    assert str(seen[-1].url) == f"{_OR}/videos/gen-vid-1/content?index=0"


@pytest.mark.asyncio
async def test_openrouter_video_reference_mode_folds_frame_into_references(monkeypatch, tmp_path):
    seen = _patch_client(monkeypatch, _or_video_handler(["completed"]))
    request = gt.VideoRequest(
        "p", "16:9", "720p", 5, False, "data:image/png;base64,FRAME",
        reference_image_uris=("data:image/png;base64,FOX",), reference_mode=True,
    )
    await gt.submit_video(_OR_VIDEO_TARGET, request, str(tmp_path))
    body = _body(seen[0])
    assert "frame_images" not in body
    assert len(body["input_references"]) == 2


@pytest.mark.asyncio
async def test_openrouter_video_submit_retries_tls_send_errors(monkeypatch, tmp_path):
    """A TLS record error while sending (anyio raises a bare ssl.SSLError) means no job was created."""
    import ssl

    inner = _or_video_handler(["completed"])
    failures = iter([ssl.SSLError(1, "[SSL: SSLV3_ALERT_BAD_RECORD_MAC] ssl/tls alert bad record mac")])

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            failure = next(failures, None)
            if failure is not None:
                raise failure
        return inner(request)

    seen = _patch_client(monkeypatch, handler)
    result = await gt.submit_video(_OR_VIDEO_TARGET, gt.VideoRequest("p", "16:9", "720p", 5), str(tmp_path))
    assert _saved_path(result).read_bytes() == _MP4
    assert [r.method for r in seen].count("POST") == 2


@pytest.mark.asyncio
async def test_openrouter_persistent_tls_error_is_reported_not_raised(monkeypatch, tmp_path):
    import ssl

    def handler(request: httpx.Request) -> httpx.Response:
        raise ssl.SSLError(1, "[SSL: SSLV3_ALERT_BAD_RECORD_MAC] ssl/tls alert bad record mac")

    seen = _patch_client(monkeypatch, handler)
    result = await gt.submit_video(_OR_VIDEO_TARGET, gt.VideoRequest("p", "16:9", "720p", 5), str(tmp_path))
    assert result.startswith("[ERROR]: OpenRouter video generation request failed: SSLError")
    assert len(seen) == gt._OPENROUTER_POST_ATTEMPTS
    image = await gt.generate_image(_OR_TARGET, "a fox", "1:1", str(tmp_path))
    assert image.startswith("[ERROR]: OpenRouter image generation request failed: SSLError")


@pytest.mark.asyncio
async def test_openrouter_read_timeout_is_not_resubmitted(monkeypatch, tmp_path):
    """After the body was sent the job may exist; resending could start (and bill) a second clip."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    seen = _patch_client(monkeypatch, handler)
    result = await gt.submit_video(_OR_VIDEO_TARGET, gt.VideoRequest("p", "16:9", "720p", 5), str(tmp_path))
    assert result.startswith("[ERROR]: OpenRouter video generation request failed: ReadTimeout")
    assert len(seen) == 1


@pytest.mark.asyncio
async def test_openrouter_video_pending_failed_and_check(monkeypatch, tmp_path):
    _patch_client(monkeypatch, _or_video_handler(["in_progress"] * 100))
    request = gt.VideoRequest("p", "16:9", "480p", 5)
    pending = await gt.submit_video(_OR_VIDEO_TARGET, request, str(tmp_path))
    assert pending.startswith("Video job gen-vid-1 submitted and still in_progress after 300s")

    _patch_client(monkeypatch, _or_video_handler(["failed"], error="content moderated"))
    failed = await gt.submit_video(_OR_VIDEO_TARGET, request, str(tmp_path))
    assert failed == "[ERROR]: video job gen-vid-1 ended with status failed: content moderated"

    _patch_client(monkeypatch, _or_video_handler(["pending", "completed"]))
    assert (await gt.check_video(_OR_VIDEO_TARGET, "gen-vid-1", str(tmp_path))).startswith(
        "Video job gen-vid-1 is still pending."
    )
    assert _saved_path(await gt.check_video(_OR_VIDEO_TARGET, "gen-vid-1", str(tmp_path))).read_bytes() == _MP4


_AUDIO_REJECTED = (
    "The request failed because the output audio may be related to copyright restrictions. Request id: 0217"
)


def _or_audio_handler(first_error: str) -> tuple[Handler, list[dict[str, Any]]]:
    """First job fails with ``first_error``; any later job completes."""
    submitted: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path.endswith("/videos"):
            submitted.append(json.loads(request.content))
            return httpx.Response(202, json={"id": f"job-{len(submitted)}", "status": "pending"})
        if path.endswith("/content"):
            return httpx.Response(200, content=_MP4)
        job_id = path.rsplit("/", 1)[-1]
        if job_id == "job-1":
            return httpx.Response(200, json={"id": job_id, "status": "failed", "error": first_error})
        return httpx.Response(200, json={"id": job_id, "status": "completed"})

    return handler, submitted


@pytest.mark.asyncio
async def test_openrouter_audio_rejection_retries_without_audio(monkeypatch, tmp_path):
    handler, submitted = _or_audio_handler(_AUDIO_REJECTED)
    _patch_client(monkeypatch, handler)
    request = gt.VideoRequest("p", "16:9", "720p", 5, generate_audio=True)
    result = await gt.submit_video(_OR_VIDEO_TARGET, request, str(tmp_path))
    assert _saved_path(result).read_bytes() == _MP4
    assert [body["generate_audio"] for body in submitted] == [True, False]


@pytest.mark.asyncio
async def test_openrouter_other_failures_are_not_retried(monkeypatch, tmp_path):
    handler, submitted = _or_audio_handler("content moderated")
    _patch_client(monkeypatch, handler)
    request = gt.VideoRequest("p", "16:9", "720p", 5, generate_audio=True)
    result = await gt.submit_video(_OR_VIDEO_TARGET, request, str(tmp_path))
    assert result == "[ERROR]: video job job-1 ended with status failed: content moderated"
    assert len(submitted) == 1


@pytest.mark.asyncio
async def test_openrouter_silent_clip_audio_rejection_is_not_retried(monkeypatch, tmp_path):
    handler, submitted = _or_audio_handler(_AUDIO_REJECTED)
    _patch_client(monkeypatch, handler)
    result = await gt.submit_video(_OR_VIDEO_TARGET, gt.VideoRequest("p", "16:9", "720p", 5), str(tmp_path))
    assert result.startswith("[ERROR]: video job job-1 ended with status failed")
    assert len(submitted) == 1


# --------------------------------------------------------------------------- #
# OpenAI Images API (/images/generations + /images/edits)
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize(
    "protocol,base,expected",
    [
        ("openai", "https://az.gptplus5.com/v1", "openai"),
        ("", "https://api.openai.com/v1", "openai"),
        ("openai", "https://openrouter.ai/api/v1", None),
        ("google", "https://az.gptplus5.com/v1", None),
        ("dashscope", "https://az.gptplus5.com/v1", "dashscope"),
    ],
)
def test_image_backend_from_protocol(protocol, base, expected):
    assert gt.image_backend_from_protocol(protocol, base) == expected


@pytest.mark.asyncio
async def test_openai_image_generations_and_edits(monkeypatch, tmp_path):
    seen = _patch_client(
        monkeypatch,
        lambda req: (
            httpx.Response(200, content=_PNG)
            if req.method == "GET"
            else httpx.Response(
                200,
                json={"data": [{"b64_json": base64.b64encode(_PNG).decode()}]},
            )
            if req.url.path.endswith("/images/generations")
            else httpx.Response(200, json={"data": [{"url": "https://cdn.example/edited.png"}]})
        ),
    )
    target = gt.GenerationTarget(gt.OPENAI, "sk-proxy", "https://az.gptplus5.com/v1", "gpt-image-2")

    gen_result = await gt.generate_image(target, "a fox", "16:9", str(tmp_path), gt.ImageOptions(size="1424x800"))
    assert _saved_path(gen_result).read_bytes() == _PNG
    assert str(seen[0].url) == "https://az.gptplus5.com/v1/images/generations"
    gen_body = _body(seen[0])
    assert gen_body == {"model": "gpt-image-2", "prompt": "a fox", "n": 1, "size": "1424x800"}
    assert "response_format" not in gen_body

    ref_a = tmp_path / "a.png"
    ref_b = tmp_path / "b.png"
    ref_a.write_bytes(_PNG)
    ref_b.write_bytes(_PNG)
    edit_result = await gt.generate_image(
        target,
        "merge them",
        "9:16",
        str(tmp_path),
        gt.ImageOptions(size="800x1424", reference_image_uris=(str(ref_a), str(ref_b))),
    )
    assert _saved_path(edit_result).read_bytes() == _PNG
    assert str(seen[1].url) == "https://az.gptplus5.com/v1/images/edits"
    raw_edit = seen[1].content
    assert b'name="image[]"' in raw_edit
    assert b"800x1424" in raw_edit
    assert b"response_format" not in raw_edit


@pytest.mark.asyncio
async def test_openai_image_guards_non_string_b64_and_warns_on_skipped_ref(monkeypatch, tmp_path, caplog):
    target = gt.GenerationTarget(gt.OPENAI, "sk-proxy", "https://az.gptplus5.com/v1", "gpt-image-2")
    _patch_client(monkeypatch, lambda _req: httpx.Response(200, json={"data": [{"b64_json": 12345}]}))
    bad_b64 = await gt.generate_image(target, "a fox", "1:1", str(tmp_path))
    assert bad_b64.startswith("[ERROR]: OpenAI returned no images")

    ref_ok = tmp_path / "ok.png"
    ref_ok.write_bytes(_PNG)
    _patch_client(
        monkeypatch,
        lambda req: (
            httpx.Response(404)
            if req.method == "GET"
            else httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(_PNG).decode()}]})
        ),
    )
    with caplog.at_level("WARNING"):
        partial = await gt.generate_image(
            target,
            "edit",
            "1:1",
            str(tmp_path),
            gt.ImageOptions(reference_image_uris=("https://cdn.example/missing.png", str(ref_ok))),
        )
    assert _saved_path(partial).read_bytes() == _PNG
    assert "skipped unreadable reference" in caplog.text

