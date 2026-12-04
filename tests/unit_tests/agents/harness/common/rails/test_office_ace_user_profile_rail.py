# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""OfficeAceUserProfileRail：模型调用前不等网络、空画像负缓存、invoke 内内容不变。"""

from __future__ import annotations

import asyncio
import os
import time

import pytest

from jiuwenswarm.agents.harness.common.rails.office_ace_user_profile import (
    OfficeAceUserProfileRail,
    UserProfileConfig,
    UserProfileFetcher,
)
from jiuwenswarm.agents.harness.common.rails.office_ace_user_profile import (
    fetcher as fetcher_module,
)
from jiuwenswarm.agents.harness.common.rails.office_ace_user_profile.section import (
    SECTION_NAME,
)


class _Builder:
    def __init__(self) -> None:
        self.sections: dict = {}

    def add_section(self, section) -> None:
        self.sections[SECTION_NAME] = section

    def remove_section(self, name) -> None:
        self.sections.pop(name, None)


class _Agent:
    def __init__(self) -> None:
        self.system_prompt_builder = _Builder()


def _config(**overrides) -> UserProfileConfig:
    values = dict(
        enabled=True,
        endpoint="http://profile.invalid",
        api_key="mock-key",
        user_id="u1",
        fetch_interval_minutes=10,
        timeout_seconds=5.0,
    )
    values.update(overrides)
    return UserProfileConfig(**values)


def _rail(tmp_path, fetch, **overrides):
    rail = OfficeAceUserProfileRail(_config(**overrides), cache_dir=tmp_path)
    agent = _Agent()
    rail.init(agent)
    calls = []

    async def fake_fetch_once():
        calls.append(time.monotonic())
        return await fetch(rail._fetcher)

    rail._fetcher.fetch_once = fake_fetch_once
    return rail, agent.system_prompt_builder, calls


def _section_text(builder) -> str | None:
    section = builder.sections.get(SECTION_NAME)
    if section is None:
        return None
    return str(getattr(section, "content", section))


@pytest.mark.asyncio
async def test_empty_profile_is_not_refetched_every_turn(tmp_path):
    async def fetch(fetcher: UserProfileFetcher):
        fetcher.note_no_content()

    rail, builder, calls = _rail(tmp_path, fetch)
    await rail.before_invoke(None)
    for _ in range(5):
        await rail.before_model_call(None)
    await rail.after_invoke(None)
    await rail.before_invoke(None)
    await rail.before_model_call(None)

    assert len(calls) == 1
    assert _section_text(builder) is None


@pytest.mark.asyncio
async def test_slow_cloud_does_not_block_model_call(tmp_path):
    release = asyncio.Event()

    async def fetch(fetcher: UserProfileFetcher):
        await release.wait()
        fetcher._write_cache_atomic("late profile")
        return "late profile"

    rail, builder, _ = _rail(tmp_path, fetch, first_wait_seconds=0.05)
    await rail.before_invoke(None)
    started = time.monotonic()
    await rail.before_model_call(None)
    assert time.monotonic() - started < 1.0
    assert _section_text(builder) is None

    release.set()
    await rail._refresh_task
    # 同一次 invoke 内不变
    await rail.before_model_call(None)
    assert _section_text(builder) is None

    # 下一次 invoke 生效
    await rail.after_invoke(None)
    await rail.before_invoke(None)
    await rail.before_model_call(None)
    assert "late profile" in _section_text(builder)


@pytest.mark.asyncio
async def test_fast_first_fetch_is_used_in_the_same_turn(tmp_path):
    async def fetch(fetcher: UserProfileFetcher):
        fetcher._write_cache_atomic("quick profile")
        return "quick profile"

    rail, builder, _ = _rail(tmp_path, fetch, first_wait_seconds=1.0)
    await rail.before_invoke(None)
    await rail.before_model_call(None)

    assert "quick profile" in _section_text(builder)


@pytest.mark.asyncio
async def test_stale_cache_is_used_while_refreshing(tmp_path):
    (tmp_path / "user-profile.md").write_text("old profile", encoding="utf-8")
    old = time.time() - 3600
    os.utime(tmp_path / "user-profile.md", (old, old))
    release = asyncio.Event()

    async def fetch(fetcher: UserProfileFetcher):
        await release.wait()

    rail, builder, calls = _rail(tmp_path, fetch)
    await rail.before_invoke(None)
    await rail.before_model_call(None)

    assert "old profile" in _section_text(builder)
    for _ in range(5):  # 让后台任务（含 wait_for 内层任务）开始执行
        await asyncio.sleep(0)
    assert len(calls) == 1
    release.set()
    await rail._refresh_task


@pytest.mark.asyncio
async def test_sync_mode_keeps_old_behaviour(tmp_path):
    async def fetch(fetcher: UserProfileFetcher):
        fetcher._write_cache_atomic("sync profile")
        return "sync profile"

    rail, builder, calls = _rail(tmp_path, fetch, background_refresh=False)
    await rail.before_model_call(None)

    assert "sync profile" in _section_text(builder)
    assert rail._refresh_task is None
    assert len(calls) == 1


def test_failures_back_off_exponentially(tmp_path, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(fetcher_module.time, "monotonic", lambda: now[0])
    fetcher = UserProfileFetcher(_config(), cache_dir=tmp_path)

    assert fetcher.refresh_due()
    fetcher.note_failure()
    assert not fetcher.refresh_due()
    now[0] += 30
    assert fetcher.refresh_due()
    fetcher.note_failure()
    now[0] += 30
    assert not fetcher.refresh_due()
    now[0] += 30
    assert fetcher.refresh_due()


def test_no_content_waits_a_full_interval(tmp_path, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(fetcher_module.time, "monotonic", lambda: now[0])
    fetcher = UserProfileFetcher(_config(fetch_interval_minutes=10), cache_dir=tmp_path)

    fetcher.note_no_content()
    now[0] += 599
    assert not fetcher.refresh_due()
    now[0] += 2
    assert fetcher.refresh_due()
