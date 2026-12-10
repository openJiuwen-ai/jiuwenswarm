"""skills.list 候选集的短 TTL 缓存与后台线程扫描行为.

TUI 打断/发送会并发打出大量 skills.list；_collect_listed_skills 把同步
文件扫描挪到后台线程、以 5s TTL 缓存合并并发请求，并在 reload_state()
等写路径主动失效。本文件锁定这些行为不回退。
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest

from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager


def _write_skill(skill_dir: Path, *, name: str, description: str = "desc") -> None:
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n---\n# {name}\n",
        encoding="utf-8",
    )


def _patch_counting_scan(manager: SkillManager) -> dict:
    """统计真实扫描次数，便于断言缓存命中/失效."""
    original = manager._scan_local_skills
    counter = {"scans": 0}

    def counting_scan(*, language: str | None = None) -> list[dict]:
        counter["scans"] += 1
        return original(language=language)

    manager._scan_local_skills = counting_scan  # type: ignore[method-assign]
    return counter


async def _listed_names(manager: SkillManager) -> list[str]:
    skills = await manager._collect_listed_skills(refresh_marketplaces=False)
    return [skill["name"] for skill in skills]


@pytest.mark.asyncio
async def test_concurrent_lists_within_ttl_share_one_scan(manager: SkillManager) -> None:
    _write_skill(manager._skills_dir / "alpha", name="alpha")
    _write_skill(manager._skills_dir / "beta", name="beta")
    counter = _patch_counting_scan(manager)

    first = await _listed_names(manager)
    second = await _listed_names(manager)

    assert sorted(first) == ["alpha", "beta"]
    assert sorted(second) == sorted(first)
    # TTL 内第二次请求命中缓存，不再触发文件扫描
    assert counter["scans"] == 1


@pytest.mark.asyncio
async def test_cache_expires_after_ttl(manager: SkillManager, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_skill(manager._skills_dir / "alpha", name="alpha")
    counter = _patch_counting_scan(manager)

    class _FakeTime:
        def __init__(self) -> None:
            self.now = 1000.0

        def monotonic(self) -> float:
            return self.now

        def __getattr__(self, name: str):
            return getattr(time, name)

    fake_time = _FakeTime()
    monkeypatch.setattr("jiuwenswarm.server.runtime.skill.skill_manager.time", fake_time)

    await _listed_names(manager)
    assert counter["scans"] == 1

    fake_time.now += 6.0  # 超过 _SKILLS_LIST_CACHE_TTL（5s）
    await _listed_names(manager)
    assert counter["scans"] == 2


@pytest.mark.asyncio
async def test_reload_state_invalidates_list_cache(manager: SkillManager) -> None:
    _write_skill(manager._skills_dir / "alpha", name="alpha")
    counter = _patch_counting_scan(manager)

    await _listed_names(manager)
    assert counter["scans"] == 1

    manager.reload_state()  # 安装/导入等写路径都会走这里，必须让缓存失效
    await _listed_names(manager)
    assert counter["scans"] == 2


@pytest.mark.asyncio
async def test_edition_flip_invalidates_list_cache(
    manager: SkillManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_skill(manager._skills_dir / "alpha", name="alpha")
    counter = _patch_counting_scan(manager)

    await _listed_names(manager)
    assert counter["scans"] == 1

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.skill.skill_manager.is_enterprise",
        lambda: True,
    )
    await _listed_names(manager)
    # 企业版候选集不同（跳过 builtin/marketplace），模式翻转后不得命中旧缓存
    assert counter["scans"] == 2


@pytest.mark.asyncio
async def test_cached_list_returns_defensive_copies(manager: SkillManager) -> None:
    _write_skill(manager._skills_dir / "alpha", name="alpha")
    _patch_counting_scan(manager)

    first = await manager._collect_listed_skills(refresh_marketplaces=False)
    assert first, "precondition: 缓存命中路径需至少一条 skill 供污染验证"
    first[0]["name"] = "polluted"
    first.append({"name": "injected"})

    second = await manager._collect_listed_skills(refresh_marketplaces=False)
    names = [skill["name"] for skill in second]
    assert "alpha" in names
    assert "polluted" not in names
    assert "injected" not in names


@pytest.mark.asyncio
async def test_refresh_marketplaces_bypasses_cache(
    manager: SkillManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_skill(manager._skills_dir / "alpha", name="alpha")
    counter = _patch_counting_scan(manager)

    async def _no_sync() -> None:
        return None

    monkeypatch.setattr(manager, "_sync_marketplace_repos", _no_sync)

    await manager._collect_listed_skills(refresh_marketplaces=True)
    await manager._collect_listed_skills(refresh_marketplaces=True)
    # 显式刷新语义：绕过缓存，每次都重扫
    assert counter["scans"] == 2


@pytest.mark.asyncio
async def test_sync_scan_runs_off_the_event_loop(manager: SkillManager) -> None:
    def slow_scan(*, language: str | None = None) -> list[dict]:
        time.sleep(0.2)  # 模拟一次 ~200ms 的同步文件扫描
        return []

    manager._scan_local_skills = slow_scan  # type: ignore[method-assign]

    ticks = 0

    async def _ticker() -> None:
        nonlocal ticks
        for _ in range(50):
            await asyncio.sleep(0.02)
            ticks += 1

    ticker_task = asyncio.ensure_future(_ticker())
    await manager._collect_listed_skills(refresh_marketplaces=False)
    ticks_during_scan = ticks
    await ticker_task

    # 扫描在后台线程执行：0.2s 同步扫描期间事件循环仍可调度协程
    # （若回退为事件循环内同步扫描，此值会是 0-1）
    assert ticks_during_scan >= 3
