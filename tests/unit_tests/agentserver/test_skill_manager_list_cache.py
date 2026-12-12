"""Short TTL cache and off-loop scanning for skills.list.

TUI interrupt/send bursts many concurrent skills.list calls.
_collect_listed_skills moves the synchronous scans to worker threads, merges
repeats through a 5s TTL cache, dedupes concurrent callers with a single-flight
lock, and drops the cache on every state write. This file pins that behaviour.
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
    """Count real scans so cache hits and invalidations can be asserted."""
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
    # The second call within the TTL is served from cache, no rescan.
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

    fake_time.now += 6.0  # past _SKILLS_LIST_CACHE_TTL (5s)
    await _listed_names(manager)
    assert counter["scans"] == 2


@pytest.mark.asyncio
async def test_reload_state_invalidates_list_cache(manager: SkillManager) -> None:
    _write_skill(manager._skills_dir / "alpha", name="alpha")
    counter = _patch_counting_scan(manager)

    await _listed_names(manager)
    assert counter["scans"] == 1

    manager.reload_state()  # install/import write paths must invalidate the cache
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
    # Enterprise has a different candidate set (no builtin/marketplace): an
    # edition flip must not reuse the previous edition's cache.
    assert counter["scans"] == 2


@pytest.mark.asyncio
async def test_cached_list_returns_defensive_copies(manager: SkillManager) -> None:
    _write_skill(manager._skills_dir / "alpha", name="alpha")
    _patch_counting_scan(manager)

    first = await manager._collect_listed_skills(refresh_marketplaces=False)
    assert first, "precondition: need at least one cached skill to tamper with"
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
    # Explicit refresh bypasses the cache and always rescans.
    assert counter["scans"] == 2


@pytest.mark.asyncio
async def test_sync_scan_runs_off_the_event_loop(manager: SkillManager) -> None:
    def slow_scan(*, language: str | None = None) -> list[dict]:
        time.sleep(0.2)  # simulate a ~200ms synchronous directory scan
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

    # Scans run in a worker thread: coroutines stay schedulable during the
    # 0.2s synchronous scan (would be 0-1 if it ran on the event loop).
    assert ticks_during_scan >= 3


@pytest.mark.asyncio
async def test_truly_concurrent_lists_share_one_scan(manager: SkillManager) -> None:
    """Twenty simultaneous listings must trigger exactly one disk scan."""
    _write_skill(manager._skills_dir / "alpha", name="alpha")
    counter = _patch_counting_scan(manager)

    results = await asyncio.gather(
        *(_listed_names(manager) for _ in range(20))
    )

    assert all(sorted(names) == ["alpha"] for names in results)
    # Single-flight: the first caller scans, the rest wait for its result.
    assert counter["scans"] == 1


@pytest.mark.asyncio
async def test_save_state_invalidates_list_cache(manager: SkillManager) -> None:
    """Any state write (install/toggle/remove) must drop the cached listing."""
    _write_skill(manager._skills_dir / "alpha", name="alpha")
    counter = _patch_counting_scan(manager)

    await _listed_names(manager)
    assert counter["scans"] == 1

    manager._save_state()
    await _listed_names(manager)
    assert counter["scans"] == 2
