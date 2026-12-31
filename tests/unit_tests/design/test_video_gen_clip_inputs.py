# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from jiuwenswarm.server.runtime.designer import video_submission as gt
from jiuwenswarm.server.runtime.designer import media_generation as mg


def _png(path: Path, payload: bytes = b"png") -> str:
    path.write_bytes(payload)
    return str(path)


def _wan_body(model: str, *, file_url: str | None = None, **fields: Any) -> dict[str, Any]:
    """The Wan request body for designer inputs (local paths are data URIs by then)."""
    first_frame = fields.pop("first_frame", None)
    refs = fields.pop("reference_images", ())
    request = gt.VideoRequest(
        prompt="shot",
        aspect_ratio=fields.pop("aspect_ratio", "16:9"),
        resolution=fields.pop("resolution", ""),
        duration_seconds=fields.pop("duration", 5),
        first_frame_data_uri=mg.image_uri(first_frame),
        reference_image_uris=tuple(mg.image_uri(item) for item in refs),
        **fields,
    )
    body = gt._dashscope_video_body(model, request, file_url)
    return {"model": body["model"], **body["input"], **body["parameters"]}


def test_local_image_becomes_data_uri(tmp_path: Path) -> None:
    url = mg.image_uri(_png(tmp_path / "shot1.png"))
    assert url is not None and url.startswith("data:image/png;base64,")
    assert mg.image_uri(str(tmp_path / "missing.png")) is None
    assert mg.image_uri("https://cdn.example/a.png") == "https://cdn.example/a.png"


def test_wan3_references_include_the_first_frame(tmp_path: Path) -> None:
    frame = _png(tmp_path / "shot1.png")
    extra = _png(tmp_path / "character.png", b"png-extra")
    params = _wan_body("wan3.0-video", first_frame=frame, reference_images=[frame, extra])
    assert params["model"] == "wan3.0-video"
    assert "img_url" not in params and "shot_type" not in params and "size" not in params
    assert params["resolution"] == "720P"
    assert [item["type"] for item in params["media"]] == ["reference_image", "reference_image"]


def test_wan3_preserves_image_storyboard_only(tmp_path: Path) -> None:
    image = _png(tmp_path / "reference.png")
    model = "wan3.0-video"
    shot = _wan_body(model, reference_images=[image], storyboard_shot=True)
    assert shot["prompt_extend"] is False
    assert shot["media"] == [{"type": "reference_image", "url": mg.image_uri(image)}]
    assert "prompt_extend" not in _wan_body(model, reference_images=[image])
    assert "prompt_extend" not in _wan_body(model, storyboard_shot=True)
    assert "prompt_extend" not in _wan_body(model, first_frame=image, storyboard_shot=True)
    document = _wan_body(model, reference_images=[image], storyboard_shot=True, file_url="oss://bucket/brief.pdf")
    assert "prompt_extend" not in document
    assert document["media"][-1]["type"] == "file"


def test_wan3_lone_first_frame_is_image_to_video(tmp_path: Path) -> None:
    params = _wan_body("wan3.0-video", first_frame=_png(tmp_path / "shot1.png"))
    assert "img_url" not in params
    assert params["media"] == [{"type": "first_frame", "url": "data:image/png;base64,cG5n"}]
    assert params["resolution"] == "720P" and params["audio"] is False
    assert "shot_type" not in params and "size" not in params and "ratio" not in params


def test_wan3_first_frame_uses_requested_resolution(tmp_path: Path) -> None:
    params = _wan_body(
        "wan3.0-video", size="480*854", resolution="1080p", first_frame=_png(tmp_path / "shot1.png")
    )
    assert "size" not in params and "ratio" not in params
    assert params["resolution"] == "1080P"


def test_wan3_uses_media_for_character_scene_and_storyboard(tmp_path: Path) -> None:
    refs = [_png(tmp_path / f"{name}.png", name.encode()) for name in ("clip_image", "character", "scene")]
    params = _wan_body("wan3.0-video", reference_images=refs, file_url="oss://bucket/storyboard.md")
    assert "img_url" not in params and "reference_urls" not in params and "shot_type" not in params
    assert params["audio"] is False
    media = params["media"]
    assert [item["type"] for item in media] == ["reference_image"] * 3 + ["file"]
    assert all(item["url"].startswith("data:image/png;base64,") for item in media[:-1])
    assert media[-1]["url"] == "oss://bucket/storyboard.md"


def test_wan3_storyboard_with_image_reference_is_not_img_url(tmp_path: Path) -> None:
    frame = _png(tmp_path / "clip_image.png")
    params = _wan_body(
        "wan3.0-video", first_frame=frame, reference_images=[frame], file_url="oss://bucket/storyboard.md"
    )
    assert "img_url" not in params
    assert [item["type"] for item in params["media"]] == ["reference_image", "file"]


def test_wan3_compose_score_can_enable_audio() -> None:
    params = _wan_body("wan3.0-video", generate_audio=True)
    assert params["audio"] is True and "img_url" not in params


def test_non_wan3_model_keeps_img_url_for_a_lone_first_frame(tmp_path: Path) -> None:
    params = _wan_body("custom-video-model", first_frame=_png(tmp_path / "shot1.png"))
    assert "img_url" in params and "reference_urls" not in params and "media" not in params


def test_text_only_default_resolution() -> None:
    params = _wan_body("wan3.0-video")
    assert params["resolution"] == "720P" and "img_url" not in params


def test_reference_mode_480p_uses_resolution(tmp_path: Path) -> None:
    params = _wan_body(
        "wan3.0-video",
        size="854*480",
        resolution="480p",
        reference_images=[_png(tmp_path / "character.png")],
        reference_mode=True,
    )
    assert params["resolution"] == "480P" and "size" not in params and "media" in params


def test_text_only_480p_uses_resolution() -> None:
    params = _wan_body("wan3.0-video", size="854*480", resolution="480p")
    assert params["resolution"] == "480P" and "size" not in params and "img_url" not in params


# --------------------------------------------------------------------------- #
# media_generation: Settings slot, reference loading and waiting for the clip
# --------------------------------------------------------------------------- #

@pytest.fixture()
def dashscope_video_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VIDEO_GEN_ENABLED", "true")
    monkeypatch.setenv("VIDEO_GEN_API_KEY", "sk-test")
    monkeypatch.setenv("VIDEO_GEN_API_BASE", "https://dashscope-intl.aliyuncs.com/api/v1")
    monkeypatch.setenv("VIDEO_GEN_MODEL_NAME", "wan3.0-video")
    monkeypatch.setenv("VIDEO_GEN_PROTOCOL", "dashscope")


def test_generation_problem_explains_each_gap(monkeypatch: pytest.MonkeyPatch, dashscope_video_slot: None) -> None:
    assert mg.generation_problem("video") is None
    monkeypatch.setenv("VIDEO_GEN_PROTOCOL", "bytedance")
    monkeypatch.setenv("VIDEO_GEN_API_BASE", "https://openrouter.ai/api/v1")
    assert mg.generation_problem("video") is None
    assert mg.slot_settings("video").backend == gt.OPENROUTER
    # Any other OpenAI-compatible gateway is rejected before generation, not at the first call.
    monkeypatch.setenv("VIDEO_GEN_API_BASE", "https://gateway.example.com/v1")
    assert mg.slot_settings("video").backend is None
    assert "is not one of them" in (mg.generation_problem("video") or "")
    monkeypatch.setenv("VIDEO_GEN_PROTOCOL", "openrouter")
    assert mg.generation_problem("video") is None
    monkeypatch.setenv("VIDEO_GEN_PROTOCOL", "bytedance")
    monkeypatch.setenv("VIDEO_GEN_API_BASE", "https://openrouter.ai/api/v1")
    monkeypatch.setenv("VIDEO_GEN_API_KEY", "")
    assert "not configured" in (mg.generation_problem("video") or "")
    monkeypatch.setenv("VIDEO_GEN_ENABLED", "false")
    assert "switched off" in (mg.generation_problem("video") or "")


def test_vllm_omni_slot_needs_only_the_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VIDEO_GEN_ENABLED", "true")
    monkeypatch.setenv("VIDEO_GEN_API_KEY", "")
    monkeypatch.setenv("VIDEO_GEN_MODEL_NAME", "")
    monkeypatch.setenv("VIDEO_GEN_API_BASE", "http://127.0.0.1:8091/v1")
    monkeypatch.setenv("VIDEO_GEN_PROTOCOL", "vllm-omni")
    assert mg.generation_problem("video") is None


@pytest.mark.parametrize(("protocol", "seconds"), [("dashscope", 1800), ("vllm-omni", 7200)])
async def test_polling_uses_the_video_tool_timeout(
    monkeypatch: pytest.MonkeyPatch, dashscope_video_slot: None, protocol: str, seconds: int
) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    monkeypatch.setenv("VIDEO_GEN_PROTOCOL", protocol)
    pending = "Video job test is still running."
    monkeypatch.setattr(mg.video_submission, "submit_video", AsyncMock(return_value=pending))
    check = AsyncMock(return_value=pending)
    monkeypatch.setattr(mg.gen_toolkits, "check_video", check)
    monkeypatch.setattr(mg, "_VIDEO_POLL_SECONDS", 0)
    clock = iter([0, seconds - 1, seconds])
    monkeypatch.setattr(mg, "time", SimpleNamespace(monotonic=lambda: next(clock)))

    request = mg.DesignerVideoRequest(prompt="shot", aspect_ratio="16:9", resolution="720P")
    result = await mg.generate_video(request)
    assert mg.video_tool_timeout_seconds() == seconds
    assert f"did not finish within {seconds}s" in result["error"]
    check.assert_awaited_once()


def test_generate_video_waits_for_the_job(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, dashscope_video_slot: None
) -> None:
    submitted: list[tuple[gt.GenerationTarget, gt.VideoRequest]] = []
    checks = iter(["Video job ds-1 is still running.", f"Video generated successfully!\nSaved to: {tmp_path}/v.mp4"])

    async def fake_submit(target: gt.GenerationTarget, request: gt.VideoRequest, save_dir: str | None) -> str:
        submitted.append((target, request))
        return "Video job ds-1 submitted and still running after 300s - generation can take several minutes."

    async def fake_check(target: gt.GenerationTarget, task_id: str, save_dir: str | None) -> str:
        assert task_id == "ds-1" and save_dir == str(tmp_path)
        return next(checks)

    async def instant(_seconds: float) -> None:
        return None

    monkeypatch.setattr(mg.video_submission, "submit_video", fake_submit)
    monkeypatch.setattr(mg.gen_toolkits, "check_video", fake_check)
    monkeypatch.setattr(mg.asyncio, "sleep", instant)
    character = _png(tmp_path / "character.png")
    request = mg.DesignerVideoRequest(
        prompt="shot 1",
        duration=5,
        aspect_ratio="9:16",
        resolution="720P",
        reference_images=(character,),
        reference_file=str(tmp_path / "storyboard.md"),
        audio=True,
        reference_mode=True,
        model="wan3.0-video-prime",
    )
    result = asyncio.run(mg.generate_video(request, save_dir=str(tmp_path)))
    assert result == {"video_path": f"{tmp_path}/v.mp4"}
    target, video_request = submitted[0]
    assert target.backend == "dashscope" and target.model == "wan3.0-video-prime"
    assert video_request.aspect_ratio == "9:16" and video_request.resolution == "720p"
    assert video_request.reference_mode and video_request.generate_audio
    assert video_request.reference_image_uris[0].startswith("data:image/png;base64,")
    assert video_request.reference_file_path == str(tmp_path / "storyboard.md")


def test_generate_video_keeps_polling_while_provider_is_unreachable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, dashscope_video_slot: None
) -> None:
    checks = iter([
        "Video job ds-1 is still unconfirmed - the provider could not be reached "
        "(ConnectError('[Errno 11001] getaddrinfo failed')). Call check_video_status again to keep waiting.",
        f"Video generated successfully!\nSaved to: {tmp_path}/v.mp4",
    ])

    async def fake_submit(*_args: Any) -> str:
        return "Video job ds-1 submitted and still running after 300s - generation can take several minutes."

    async def fake_check(*_args: Any) -> str:
        return next(checks)

    async def instant(_seconds: float) -> None:
        return None

    monkeypatch.setattr(mg.video_submission, "submit_video", fake_submit)
    monkeypatch.setattr(mg.gen_toolkits, "check_video", fake_check)
    monkeypatch.setattr(mg.asyncio, "sleep", instant)
    request = mg.DesignerVideoRequest(prompt="shot", aspect_ratio="16:9", resolution="720P")
    assert asyncio.run(mg.generate_video(request, save_dir=str(tmp_path))) == {"video_path": f"{tmp_path}/v.mp4"}


def test_generate_video_reports_backend_errors_and_bad_references(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, dashscope_video_slot: None
) -> None:
    async def failing_submit(*_args: Any) -> str:
        return "[ERROR]: DashScope video generation submit failed: InvalidParameter: bad size"

    monkeypatch.setattr(mg.video_submission, "submit_video", failing_submit)
    result = asyncio.run(mg.generate_video(mg.DesignerVideoRequest(prompt="shot", aspect_ratio="16:9", resolution="720P")))
    assert result == {"error": "[ERROR]: DashScope video generation submit failed: InvalidParameter: bad size"}

    missing = mg.DesignerVideoRequest(
        prompt="shot",
        aspect_ratio="16:9",
        resolution="720P",
        reference_images=(str(tmp_path / "gone.png"),),
    )
    assert "none could be read" in asyncio.run(mg.generate_video(missing))["error"]


@pytest.mark.parametrize(
    "model,requested,expected",
    [
        ("MiniMax-H3-Max", 4, 5),
        ("MiniMax-H3", 4, 4),
        ("MiniMax-H3", 30, 15),
        ("MiniMax-H3-Highspeed", 4, 4),
        ("MiniMax-H3-Lite", 4, 4),
        ("MiniMax-H3-Lite", 30, 15),
        ("doubao-seedance-2-5-260628", 25, 25),
        ("wan3.0-video", 1, 2),
    ],
)
def test_generate_video_snaps_duration_to_the_called_model(
    monkeypatch: pytest.MonkeyPatch, dashscope_video_slot: None, model: str, requested: int, expected: int
) -> None:
    submitted: list[gt.VideoRequest] = []

    async def fake_submit(target: gt.GenerationTarget, request: gt.VideoRequest, save_dir: str | None) -> str:
        submitted.append(request)
        return "Video generated successfully!\nSaved to: /tmp/v.mp4"

    monkeypatch.setattr(mg.video_submission, "submit_video", fake_submit)
    request = mg.DesignerVideoRequest(
        prompt="shot", aspect_ratio="16:9", resolution="720P", duration=requested, model=model
    )
    asyncio.run(mg.generate_video(request))
    assert submitted[0].duration_seconds == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("backend,model,tier,seconds", [
    ("minimax", "MiniMax-H3", "480p", 5),
    ("modelark", "doubao-seedance-2-5-260628", "480p", 25),
    ("modelark", "doubao-seedance-2-5-260628", "4k", 25),
    ("dashscope", "wan3.0-video", "720p", 5),
])
async def test_designer_receipt_matches_the_wire_without_altering_shared_submission(
    monkeypatch, tmp_path, backend, model, tier, seconds,
):
    import hashlib
    import json
    from tests.unit_tests.agents import test_gen_toolkits as native
    from jiuwenswarm.server.runtime.designer import media_generation as mg

    handlers = {"minimax": native._mm_video_handler, "modelark": native._ark_video_handler,
                "dashscope": native._ds_video_handler}
    bases = {"minimax": native._MM_GLOBAL, "modelark": native._ARK_INTL,
             "dashscope": "https://dashscope.aliyuncs.com/api/v1"}
    seen = native._patch_client(monkeypatch, handlers[backend](["SUCCEEDED" if backend == "dashscope" else "succeeded"]))
    target = gt.GenerationTarget(backend, "test", bases[backend], model)
    monkeypatch.setattr(mg, "_target", lambda *_: target)
    monkeypatch.setattr(mg, "_VIDEO_POLL_SECONDS", 0)
    request = mg.DesignerVideoRequest("Maya holds a disk.", "16:9", tier, duration=seconds,
                                      reference_images=("https://example.invalid/card.png",), capture_request=True)
    result = await mg.generate_video(request, save_dir=str(tmp_path))
    body = native._body(seen[0])
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    receipt = result["submitted_request"]["transport"]
    assert receipt["sha256"] == hashlib.sha256(encoded).hexdigest()
    params = body.get("parameters", body)
    assert receipt["settings"]["duration"] == params["duration"] == seconds
    expected = {"minimax": "768P", "modelark": tier, "dashscope": "720P"}
    assert receipt["settings"]["resolution"] == params["resolution"] == expected[backend]
    assert "example.invalid" not in str(receipt)
    assert not hasattr(mg.gen_toolkits.VideoRequest, "payload_observer")
