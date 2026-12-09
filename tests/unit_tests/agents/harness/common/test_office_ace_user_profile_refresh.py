# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Profile refresh frequency and prompt behavior through the real rail hook."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from jiuwenswarm.agents.harness.common.rails.office_ace_user_profile import (
    OfficeAceUserProfileRail,
)
from jiuwenswarm.agents.harness.common.rails.office_ace_user_profile import fetcher as module
from jiuwenswarm.agents.harness.common.rails.office_ace_user_profile.fetcher import UserProfileConfig
from jiuwenswarm.agents.harness.common.rails.office_ace_user_profile.section import SECTION_NAME


class PromptBuilder:
    def __init__(self):
        self.sections = {}

    def remove_section(self, name):
        self.sections.pop(name, None)

    def add_section(self, section):
        self.sections[section.name] = section


@pytest.fixture
def harness(tmp_path, monkeypatch):
    clock = SimpleNamespace(now=1000.0)
    monkeypatch.setattr(module, "monotonic", lambda: clock.now)
    monkeypatch.setattr(module, "is_cloud_deployment", lambda: False)

    def build(**overrides):
        config = dict(enabled=True, endpoint="https://profile.test", api_key="test-key",
                      user_id="user-1", space_id="space-1", timeout_seconds=1.0)
        config.update(overrides)
        rail = OfficeAceUserProfileRail(UserProfileConfig(**config), cache_dir=tmp_path)
        builder = PromptBuilder()
        rail.init(SimpleNamespace(system_prompt_builder=builder))
        return rail, builder

    return build, clock


def install_http(monkeypatch, handler):
    original = httpx.AsyncClient
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kwargs: original(
        transport=httpx.MockTransport(handler), **kwargs,
    ))


async def call_and_settle(rail):
    """一次模型调用，并等后台拉取结束。"""
    await rail.before_model_call(None)
    if (task := rail._fetcher._refresh_state.task) is not None:
        await asyncio.wait({task}, timeout=1)


@pytest.mark.asyncio
@pytest.mark.parametrize("cloud", [False, True])
async def test_cold_profile_is_available_to_first_model_and_fresh_cache_skips_network(
    harness, monkeypatch, cloud,
):
    build, _ = harness
    monkeypatch.setattr(module, "is_cloud_deployment", lambda: cloud)
    rail, builder = build()
    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(200, json={"content": "Prefer concise answers."})

    install_http(monkeypatch, handle)
    for _ in range(5):
        await rail.before_model_call(None)
        section = builder.sections[SECTION_NAME]
        assert "Prefer concise answers." in section.content["cn"]
        assert "Prefer concise answers." in section.content["en"]
    assert len(calls) == 1
    request = calls[0]
    if cloud:
        assert request.url.path == "/v1/core/internal/spaces/space-1/memory-user-profile/user-1"
        assert request.headers["Authorization"] == "Bearer test-key"
    else:
        assert request.url.path == "/v1/appapi/memory/user-profile"
        assert request.headers["Authorization"] == "OfficeAceToken test-key"
        assert request.headers["X-Chat-User-Id"] == "user-1"
    assert rail._fetcher.cache_path.read_text(encoding="utf-8") == "Prefer concise answers."


@pytest.mark.asyncio
async def test_fresh_empty_file_is_valid_cache(harness, monkeypatch):
    build, _ = harness
    rail, builder = build()
    rail._fetcher.cache_path.write_text("", encoding="utf-8")

    def unexpected(_request):
        pytest.fail("fresh empty cache must not cause HTTP requests")

    install_http(monkeypatch, unexpected)
    for _ in range(5):
        await rail.before_model_call(None)
    assert rail._fetcher.read_cache() == ""
    assert SECTION_NAME not in builder.sections


@pytest.mark.asyncio
@pytest.mark.parametrize("status,body", [(200, {"content": ""}), (200, {"content": "  "}), (404, {})])
async def test_no_profile_uses_normal_interval_and_preserves_old_content(
    harness, monkeypatch, status, body,
):
    build, clock = harness
    rail, builder = build()
    rail._fetcher.cache_path.write_text("old profile", encoding="utf-8")
    os.utime(rail._fetcher.cache_path, (0, 0))
    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(status, json=body)

    install_http(monkeypatch, handle)
    for _ in range(5):
        await call_and_settle(rail)
    assert len(calls) == 1
    assert "old profile" in builder.sections[SECTION_NAME].content["cn"]
    assert rail._fetcher.cache_path.read_text(encoding="utf-8") == "old profile"
    assert rail._fetcher.cache_path.stat().st_mtime == 0
    clock.now += 599
    await call_and_settle(rail)
    assert len(calls) == 1
    clock.now += 1
    await call_and_settle(rail)
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_empty_cold_profile_is_checked_once_then_new_profile_can_appear(harness, monkeypatch):
    build, clock = harness
    rail, builder = build()
    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(200, json={"content": "" if len(calls) == 1 else "new profile"})

    install_http(monkeypatch, handle)
    for _ in range(10):
        await rail.before_model_call(None)
    assert len(calls) == 1
    assert SECTION_NAME not in builder.sections
    clock.now += 600
    await rail.before_model_call(None)
    assert len(calls) == 2
    assert "new profile" in builder.sections[SECTION_NAME].content["cn"]


@pytest.mark.asyncio
@pytest.mark.parametrize("status,body", [
    (400, {}), (401, {}), (403, {}), (429, {}), (503, {}),
    (200, {}), (200, {"content": None}), (200, {"content": "x" * (256 * 1024 + 1)}),
])
async def test_errors_use_short_cooldown_and_recover(harness, monkeypatch, status, body):
    build, clock = harness
    rail, builder = build()
    calls = []

    def handle(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(status, json=body)
        return httpx.Response(200, json={"content": "recovered"})

    install_http(monkeypatch, handle)
    for _ in range(5):
        await rail.before_model_call(None)
    assert len(calls) == 1
    assert SECTION_NAME not in builder.sections
    clock.now += 29
    await rail.before_model_call(None)
    assert len(calls) == 1
    clock.now += 1
    await rail.before_model_call(None)
    assert len(calls) == 2
    assert "recovered" in builder.sections[SECTION_NAME].content["cn"]


@pytest.mark.asyncio
async def test_timeout_preserves_stale_profile_and_does_not_repeat_next_round(harness, monkeypatch):
    build, clock = harness
    rail, builder = build(timeout_seconds=0.02)
    rail._fetcher.cache_path.write_text("old profile", encoding="utf-8")
    os.utime(rail._fetcher.cache_path, (0, 0))
    calls = []

    async def handle(request):
        calls.append(request)
        await asyncio.Event().wait()

    install_http(monkeypatch, handle)
    await rail.before_model_call(None)
    assert not rail._fetcher._refresh_state.task.done()  # 有旧画像时不等网络。
    assert "old profile" in builder.sections[SECTION_NAME].content["cn"]
    for _ in range(5):
        await call_and_settle(rail)
    assert len(calls) == 1
    clock.now += 30
    await call_and_settle(rail)
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_unresponsive_cloud_costs_one_bounded_wait_and_recovers(harness, monkeypatch):
    build, clock = harness
    monkeypatch.setattr(module, "_COLD_WAIT_SECONDS", 0.05)
    rail, builder = build(timeout_seconds=0.2)
    waits, calls, healthy = [], [], []

    async def handle(request):
        calls.append(request)
        if not healthy:
            await asyncio.Event().wait()
        return httpx.Response(200, json={"content": "recovered"})

    async def counted_wait(tasks, timeout):
        waits.append(timeout)
        return await original_wait(tasks, timeout=timeout)

    original_wait = asyncio.wait
    install_http(monkeypatch, handle)
    monkeypatch.setattr(module.asyncio, "wait", counted_wait)
    for round_no in range(1, 4):
        await rail.before_model_call(None)
        clock.now += 10  # 拉取还在进行，后面的调用不再等
        await rail.before_model_call(None)
        await original_wait({rail._fetcher._refresh_state.task}, timeout=1)
        assert len(calls) == round_no
        clock.now += 30
    assert waits == [pytest.approx(0.05)]
    assert SECTION_NAME not in builder.sections

    healthy.append(True)
    await rail.before_model_call(None)
    await original_wait({rail._fetcher._refresh_state.task}, timeout=1)
    await rail.before_model_call(None)
    assert "recovered" in builder.sections[SECTION_NAME].content["cn"]
    assert len(waits) == 1 and not rail._fetcher._refresh_state.slow


@pytest.mark.asyncio
async def test_slow_profile_is_used_by_a_later_call(harness, monkeypatch):
    build, _ = harness
    monkeypatch.setattr(module, "_COLD_WAIT_SECONDS", 0.01)
    rail, builder = build()
    release = asyncio.Event()

    async def handle(_request):
        await release.wait()
        return httpx.Response(200, json={"content": "late profile"})

    install_http(monkeypatch, handle)
    await rail.before_model_call(None)
    assert SECTION_NAME not in builder.sections
    release.set()
    await asyncio.wait({rail._fetcher._refresh_state.task}, timeout=1)
    await rail.before_model_call(None)
    assert "late profile" in builder.sections[SECTION_NAME].content["cn"]


@pytest.mark.asyncio
async def test_concurrent_rails_share_one_cold_empty_request(harness, monkeypatch):
    build, _ = harness
    rails = [build()[0] for _ in range(6)]
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def handle(request):
        calls.append(request)
        entered.set()
        await release.wait()
        return httpx.Response(200, json={"content": ""})

    install_http(monkeypatch, handle)
    tasks = [asyncio.create_task(rail.before_model_call(None)) for rail in rails]
    await asyncio.wait_for(entered.wait(), 1)
    assert not any(task.done() for task in tasks)  # 首轮保留必要等待。
    release.set()
    await asyncio.gather(*tasks)
    assert len(calls) == 1
    for rail in rails:
        await rail.before_model_call(None)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_identity_and_credential_changes_do_not_reuse_negative_cache(harness, monkeypatch):
    build, _ = harness
    rail, _ = build()
    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(200, json={"content": ""})

    install_http(monkeypatch, handle)
    await rail.before_model_call(None)
    for key, value in [("api_key", "new-key"), ("space_id", "space-2"),
                       ("user_id", "user-2"), ("endpoint", "https://other.test")]:
        setattr(rail._fetcher.config, key, value)
        await rail.before_model_call(None)
    assert len(calls) == 5


@pytest.mark.asyncio
async def test_new_local_profile_is_used_during_error_cooldown(harness, monkeypatch):
    build, _ = harness
    rail, builder = build()
    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(503)

    install_http(monkeypatch, handle)
    await rail.before_model_call(None)
    rail._fetcher.cache_path.write_text("updated by local sync", encoding="utf-8")
    await rail.before_model_call(None)
    assert len(calls) == 1
    assert "updated by local sync" in builder.sections[SECTION_NAME].content["cn"]


@pytest.mark.asyncio
async def test_stale_profile_refreshes_and_keeps_prompt_size_limit(harness, monkeypatch):
    build, _ = harness
    rail, builder = build(max_chars=5)
    rail._fetcher.cache_path.write_text("old profile", encoding="utf-8")
    os.utime(rail._fetcher.cache_path, (0, 0))
    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(200, json={"content": "new profile"})

    install_http(monkeypatch, handle)
    await call_and_settle(rail)
    assert "old p\n\n[...已截断...]" in builder.sections[SECTION_NAME].content["cn"]
    await rail.before_model_call(None)
    assert len(calls) == 1
    assert "new p\n\n[...已截断...]" in builder.sections[SECTION_NAME].content["cn"]
    assert "old profile" not in builder.sections[SECTION_NAME].content["cn"]
    assert rail._fetcher.cache_path.read_text(encoding="utf-8") == "new profile"


@pytest.mark.asyncio
async def test_cancelled_waiter_does_not_cancel_shared_fetch(harness, monkeypatch):
    build, _ = harness
    owner, _ = build()
    waiter, _ = build()
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def handle(request):
        calls.append(request)
        entered.set()
        await release.wait()
        return httpx.Response(200, json={"content": ""})

    install_http(monkeypatch, handle)
    first = asyncio.create_task(owner.before_model_call(None))
    await asyncio.wait_for(entered.wait(), 1)
    second = asyncio.create_task(waiter.before_model_call(None))
    await asyncio.sleep(0)
    second.cancel()
    with pytest.raises(asyncio.CancelledError):
        await second
    assert not first.done()
    release.set()
    await first
    await waiter.before_model_call(None)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_network_failure_cooldown_keeps_existing_retry_budget(harness, monkeypatch):
    build, clock = harness
    rail, _ = build()
    calls = []

    async def no_backoff(_delay):
        pass

    def handle(request):
        calls.append(request)
        raise httpx.ConnectError("simulated network failure", request=request)

    install_http(monkeypatch, handle)
    # 替换 fetcher 的 asyncio 引用，不改动事件循环本身的 sleep。
    monkeypatch.setattr(module, "asyncio", SimpleNamespace(
        get_running_loop=asyncio.get_running_loop, create_task=asyncio.create_task,
        wait=asyncio.wait, wait_for=asyncio.wait_for, TimeoutError=asyncio.TimeoutError,
        sleep=no_backoff,
    ))
    for _ in range(5):
        await rail.before_model_call(None)
    assert len(calls) == 3  # 一次拉取保留原有网络异常最多三次尝试。
    clock.now += 30
    await rail.before_model_call(None)
    assert len(calls) == 6


@pytest.mark.asyncio
@pytest.mark.parametrize("interval", [-1, 0, 1])
async def test_interval_floor_is_shared_by_file_freshness_and_empty_result_cooldown(
    harness, monkeypatch, interval,
):
    build, clock = harness
    rail, _ = build(fetch_interval_minutes=interval)
    written_at = 1_700_000_000.0
    monkeypatch.setattr(module, "time", SimpleNamespace(time=lambda: written_at + clock.now - 1000))
    rail._fetcher.cache_path.write_text("", encoding="utf-8")
    os.utime(rail._fetcher.cache_path, (written_at, written_at))
    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(200, json={"content": ""})

    install_http(monkeypatch, handle)
    assert rail._fetcher.is_cache_fresh()
    clock.now += 59
    await rail.before_model_call(None)
    assert not calls
    clock.now += 1
    assert not rail._fetcher.is_cache_fresh()
    await call_and_settle(rail)
    assert len(calls) == 1
    clock.now += 59
    await call_and_settle(rail)
    assert len(calls) == 1
    clock.now += 1
    await call_and_settle(rail)
    assert len(calls) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("response_kind", ["plain_empty", "plain_profile", "json_array"])
async def test_response_formats_have_correct_refresh_interval(harness, monkeypatch, response_kind):
    build, clock = harness
    rail, builder = build()
    calls = []

    def handle(request):
        calls.append(request)
        if response_kind == "json_array":
            return httpx.Response(200, json=[])
        text = "  " if response_kind == "plain_empty" else "plain profile"
        return httpx.Response(200, text=text, headers={"content-type": "text/plain"})

    install_http(monkeypatch, handle)
    for _ in range(5):
        await rail.before_model_call(None)
    assert len(calls) == 1
    if response_kind == "plain_profile":
        assert "plain profile" in builder.sections[SECTION_NAME].content["cn"]
        assert rail._fetcher.cache_path.read_text(encoding="utf-8") == "plain profile"
        os.utime(rail._fetcher.cache_path, (0, 0))
    else:
        assert SECTION_NAME not in builder.sections
        assert not rail._fetcher.cache_path.exists()
    interval = 30 if response_kind == "json_array" else 600
    clock.now += interval - 1
    await rail.before_model_call(None)
    assert len(calls) == 1
    clock.now += 1
    await rail.before_model_call(None)
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_failed_atomic_write_still_injects_and_reuses_profile_in_memory(harness, monkeypatch):
    build, clock = harness
    rail, builder = build()
    calls, writes = [], []

    def handle(request):
        calls.append(request)
        return httpx.Response(200, json={"content": "memory-only profile"})

    def fail_write(path, text):
        writes.append(path)
        raise PermissionError("simulated read-only cache directory")

    install_http(monkeypatch, handle)
    # 从实际文件写入边界触发 OSError，不替换被测的异常处理逻辑。
    monkeypatch.setattr(module.UserProfileFetcher, "_atomic_write_text", staticmethod(fail_write))
    for _ in range(5):
        await rail.before_model_call(None)
        assert "memory-only profile" in builder.sections[SECTION_NAME].content["cn"]
    assert len(calls) == len(writes) == 1
    assert not rail._fetcher.cache_path.exists()
    clock.now += 599
    await rail.before_model_call(None)
    assert len(calls) == 1
    clock.now += 1
    await rail.before_model_call(None)
    assert len(calls) == len(writes) == 2


@pytest.mark.asyncio
async def test_failed_write_does_not_fall_back_to_older_file(harness, monkeypatch):
    build, _ = harness
    rail, builder = build()
    rail._fetcher.cache_path.write_text("old profile", encoding="utf-8")
    os.utime(rail._fetcher.cache_path, (0, 0))

    def fail_write(path, text):
        raise PermissionError("simulated read-only cache directory")

    install_http(monkeypatch, lambda request: httpx.Response(200, json={"content": "new profile"}))
    monkeypatch.setattr(module.UserProfileFetcher, "_atomic_write_text", staticmethod(fail_write))
    await call_and_settle(rail)
    await rail.before_model_call(None)
    assert "new profile" in builder.sections[SECTION_NAME].content["cn"]


@pytest.mark.asyncio
async def test_expired_local_update_wins_over_older_memory_content(harness, monkeypatch):
    build, clock = harness
    rail, builder = build()
    cloud = SimpleNamespace(content="profile v1", ready=asyncio.Event())
    cloud.ready.set()

    async def handle(request):
        await cloud.ready.wait()
        return httpx.Response(200, json={"content": cloud.content})

    install_http(monkeypatch, handle)
    await call_and_settle(rail)

    rail._fetcher.cache_path.write_text("profile v2 by local sync", encoding="utf-8")
    os.utime(rail._fetcher.cache_path, (0, 0))
    clock.now += 600
    cloud.content = "profile v3"
    cloud.ready.clear()
    await rail.before_model_call(None)
    assert "profile v2 by local sync" in builder.sections[SECTION_NAME].content["cn"]

    cloud.ready.set()
    await call_and_settle(rail)
    await rail.before_model_call(None)
    assert "profile v3" in builder.sections[SECTION_NAME].content["cn"]


@pytest.mark.asyncio
async def test_read_cache_oserror_falls_back_without_repeated_requests(harness, monkeypatch):
    build, _ = harness
    rail, builder = build()
    rail._fetcher.cache_path.write_text("unreadable profile", encoding="utf-8")
    original_read = Path.read_text
    calls = []

    def fail_read(path, *args, **kwargs):
        if path == rail._fetcher.cache_path:
            raise PermissionError("simulated unreadable cache")
        return original_read(path, *args, **kwargs)

    def handle(request):
        calls.append(request)
        return httpx.Response(200, json={"content": "recovered profile"})

    install_http(monkeypatch, handle)
    monkeypatch.setattr(Path, "read_text", fail_read)
    assert rail._fetcher.read_cache() is None
    for _ in range(5):
        await rail.before_model_call(None)
        assert "recovered profile" in builder.sections[SECTION_NAME].content["cn"]
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_direct_fetch_cannot_change_another_requests_failure_cooldown(harness, monkeypatch):
    build, clock = harness
    rail, builder = build()
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def handle(request):
        calls.append(request)
        index = len(calls)
        if index == 1:
            entered.set()
            await release.wait()
            return httpx.Response(503)
        if index == 2:
            return httpx.Response(200, json={"content": ""})
        return httpx.Response(200, json={"content": "recovered profile"})

    install_http(monkeypatch, handle)
    owner = asyncio.create_task(rail.before_model_call(None))
    await asyncio.wait_for(entered.wait(), 1)
    assert await rail._fetcher.fetch_once() is None
    release.set()
    await owner
    assert len(calls) == 2
    clock.now += 30
    await rail.before_model_call(None)
    assert len(calls) == 3
    assert "recovered profile" in builder.sections[SECTION_NAME].content["cn"]


@pytest.mark.asyncio
async def test_refresh_key_does_not_resolve_filesystem_paths_each_round(harness, monkeypatch):
    build, _ = harness
    rail, _ = build()
    calls = []

    def unexpected_resolve(*args, **kwargs):
        pytest.fail("refresh keys must not resolve filesystem paths on the model-call path")

    def handle(request):
        calls.append(request)
        return httpx.Response(200, json={"content": ""})

    install_http(monkeypatch, handle)
    # 只在 hook 调用期间禁止 resolve，避免影响 pytest 自身的路径处理。
    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "resolve", unexpected_resolve)
        for _ in range(5):
            await rail.before_model_call(None)
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("status,body,expected", [
    (200, {"content": "public profile"}, "public profile"),
    (404, {}, None),
    (503, {}, None),
])
async def test_fetch_once_preserves_public_return_contract(harness, monkeypatch, status, body, expected):
    build, _ = harness
    rail, _ = build()
    install_http(monkeypatch, lambda _request: httpx.Response(status, json=body))
    assert await rail._fetcher.fetch_once() == expected
