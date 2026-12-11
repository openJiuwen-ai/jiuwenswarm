# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Exercise the model picker, planning and dispatch boundaries together."""
from dataclasses import replace
from pathlib import Path
import re
import subprocess

import imageio_ffmpeg
import pytest

from jiuwenswarm.agents.harness.common.tools import gen_toolkits as toolkit, vllm_omni_gen
from jiuwenswarm.common.video_limits import OPENROUTER, video_limits
from jiuwenswarm.server.runtime.designer.handlers.clip import first_connected_video_file
from jiuwenswarm.server.runtime.designer.pipeline.model_capacity import capacity_for_model, snap_duration


def test_all_openrouter_video_picker_entries_have_route_contracts():
    catalog = Path("jiuwenswarm/channels/web/frontend/src/features/settings/modules/agent/generationModels.ts")
    video_menu = catalog.read_text(encoding="utf-8").split("video_gen: [", 1)[1].split("]", 1)[0]
    assert set(re.findall("'([^']+)'", video_menu)) <= OPENROUTER.keys()


@pytest.mark.parametrize("model", sorted(OPENROUTER))
def test_planner_and_adapter_agree_at_each_openrouter_boundary(model):
    target = toolkit.GenerationTarget("openrouter", "", "", model)
    cap = capacity_for_model(model, target.backend)
    limits = video_limits(model, target.backend)
    request = toolkit.VideoRequest("a" * limits.prompt_chars, "16:9", "720p", cap.default_sec)
    error = lambda **changes: toolkit.video_request_problem(target, replace(request, **changes))
    for seconds in range(cap.min_sec - 1, cap.max_sec + 2):
        assert (error(duration_seconds=seconds) is None) == (seconds in limits.durations)
        assert snap_duration(seconds, cap) in limits.durations
    refs = tuple(f"ref{i}" for i in range(limits.images))
    assert error(reference_image_uris=refs) is None
    assert error(reference_image_uris=refs + ("extra",))
    assert error(prompt=request.prompt + "x")
    assert error(reference_file_path="motion.mp4")


@pytest.mark.parametrize("model,seconds,images,chars", [
    ("wan2.6-t2v", 15, 0, 1500), ("wan2.2-i2v", 5, 0, 800),
    ("wan2.6-r2v-flash", 10, 5, 1500), ("wan2.7-r2v", 15, 5, 5000),
    ("wan3.0-video-prime", 30, 10, 20000), ("doubao-seedance-2-0", 15, 9, 5000),
    ("doubao-seedance-2-5-260628", 30, 30, 10000), ("doubao-seedance-2-5-flash", 30, 10, 10000),
    ("MiniMax-H3", 15, 9, 7000), ("MiniMax-H3-Max", 15, 0, 7000),
])
@pytest.mark.asyncio
async def test_native_limits_fail_before_post_and_preserve_full_valid_payload(monkeypatch, model, seconds, images, chars):
    backend = "dashscope" if model.startswith("wan") else "modelark" if model.startswith("doubao") else "minimax"
    target = toolkit.GenerationTarget(backend, "key", "https://example.invalid", model)
    request = toolkit.VideoRequest("a" * chars, "16:9", "720p", seconds,
                                   reference_image_uris=tuple(f"ref{i}" for i in range(images)))
    submitted = []

    async def submit(_target, payload, _directory):
        submitted.append(payload)
        return "ok"

    monkeypatch.setattr(toolkit, "_" + backend + "_submit_video", submit)
    for invalid in (replace(request, prompt=request.prompt + "z"), replace(request, duration_seconds=seconds + 1),
                    replace(request, reference_image_uris=request.reference_image_uris + ("extra",))):
        assert (await toolkit.submit_video(target, invalid, None)).startswith("[ERROR]")
    assert submitted == []
    assert await toolkit.submit_video(target, request, None) == "ok"
    assert submitted == [request]


def test_unicode_and_operator_limit_cannot_bypass_provider_ceiling(monkeypatch):
    monkeypatch.setenv("VIDEO_GEN_PROMPT_MAX_CHARS", "99999")
    limits = video_limits("runway/gen-4.5", "openrouter")
    assert limits.prompt_chars == 1000
    assert limits.prompt_length("🎬" * 500 + "a") == 1001
    horse = video_limits("alibaba/happyhorse-1.0")
    assert horse.prompt_length("人" * 2500 + "a") > horse.prompt_chars
    monkeypatch.setenv("VIDEO_GEN_PROMPT_MAX_CHARS", "500")
    assert video_limits("wan3.0-video").prompt_chars == 500


def test_edges_and_shared_wan_image_video_budget(tmp_path):
    with pytest.raises(RuntimeError, match="2 connected videos"):
        first_connected_video_file([("a", tmp_path / "a.mp4"), ("b", tmp_path / "b.mp4")])
    target = toolkit.GenerationTarget("dashscope", "", "", "wan2.7-r2v")
    req = toolkit.VideoRequest("scene", "16:9", "720p", 10, reference_file_path="motion.mp4",
                               reference_image_uris=("a", "b", "c", "d"))
    assert toolkit.video_request_problem(target, req) is None
    assert "5 total" in toolkit.video_request_problem(target, replace(req, reference_image_uris=tuple("abcde")))
    assert "duplicated" in toolkit.video_request_problem(target, replace(req, reference_image_uris=tuple("abbaa")))
    assert "10s" in toolkit.video_request_problem(target, replace(req, duration_seconds=11))
    assert toolkit.video_request_problem(target, replace(req, duration_seconds=15, reference_file_path=None)) is None


@pytest.mark.asyncio
async def test_wan3_checks_real_motion_duration_before_upload(tmp_path, monkeypatch):
    path = tmp_path / "motion.mp4"
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-f", "lavfi",
                    "-i", "color=s=32x32:r=24:d=2", "-c:v", "mpeg4", str(path)], check=True)
    target = toolkit.GenerationTarget("dashscope", "", "", "wan3.0-video")
    req = toolkit.VideoRequest("scene", "16:9", "720p", 28, reference_file_path=str(path))
    sent = []

    async def submit(_target, payload, _directory):
        sent.append(payload)
        return "ok"

    monkeypatch.setattr(toolkit, "_dashscope_submit_video", submit)
    assert "30s" in await toolkit.submit_video(target, replace(req, duration_seconds=29), None)
    assert await toolkit.submit_video(target, req, None) == "ok"
    path.write_bytes(b"unreadable")
    assert "verify" in await toolkit.submit_video(target, req, None)
    assert sent == [req]


@pytest.mark.parametrize("changes", [
    {"reference_videos": ["a", "b", "c", "d"]},
    {"reference_images": list("abcdefghi"), "reference_videos": ["x", "y", "z"], "reference_audios": ["voice"]},
    {"extra_params": {"duration": 16}}, {"reference_images": ["a"], "duration": 16},
])
def test_actual_served_model_and_transport_reject_before_post(monkeypatch, changes):
    monkeypatch.setattr(vllm_omni_gen, "fetch_served_model_id", lambda *_: "MiniMaxAI/MiniMax-H3")
    monkeypatch.setattr(vllm_omni_gen, "_http_request", lambda *_a, **_kw: pytest.fail("unexpected POST"))
    args = dict(api_key="", api_base="http://localhost", model="some-alias", size=None,
                resolution=None, duration=5)
    with pytest.raises(ValueError):
        vllm_omni_gen.submit_vllm_omni_video_sync("film", **(args | changes))

@pytest.mark.parametrize("model,seconds,refs,valid", [
    ("google/veo-3.1", 5, 0, False), ("google/veo-3.1", 6, 0, True),
    ("openai/sora-2-pro", 16, 0, True), ("openai/sora-2-pro", 20, 0, True),
    ("kwaivgi/kling-video-o1", 9, 0, False), ("minimax/hailuo-2.3", 7, 0, False),
    ("x-ai/grok-imagine-video", 15, 0, True), ("x-ai/grok-imagine-video", 11, 1, False),
    ("x-ai/grok-imagine-video", 10, 7, True),
])
def test_provider_duration_sets_and_reference_modes(model, seconds, refs, valid):
    target = toolkit.GenerationTarget("openrouter", "", "", model)
    req = toolkit.VideoRequest("scene", "16:9", "720p", seconds, reference_image_uris=tuple(map(str, range(refs))))
    assert (toolkit.video_request_problem(target, req) is None) == valid


def test_vllm_rechecks_total_input_duration_on_the_served_model(monkeypatch):
    from jiuwenswarm.common import video_limits as registry

    monkeypatch.setattr(registry, "_local_clip_seconds", lambda _file: 5.001)
    monkeypatch.setattr(vllm_omni_gen, "fetch_served_model_id", lambda *_: "MiniMaxAI/MiniMax-H3")
    monkeypatch.setattr(vllm_omni_gen, "_http_request", lambda *_a, **_kw: pytest.fail("unexpected POST"))
    with pytest.raises(ValueError, match="total input video duration"):
        vllm_omni_gen.submit_vllm_omni_video_sync("film", api_key="", api_base="http://localhost",
                                                  model="", size=None, resolution=None, duration=6,
                                                  reference_videos=["a.mp4", "b.mp4", "c.mp4"])
