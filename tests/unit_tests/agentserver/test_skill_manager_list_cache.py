"""Off-loop scanning and single-flight dedupe for skills.list.

TUI interrupt/send bursts many concurrent skills.list calls.
_collect_listed_skills moves the synchronous directory scans to worker threads
so the event loop keeps serving the stream, and a single-flight lock makes a
burst share one scan. Listing results are deliberately not cached: a skill
added, removed or edited on disk must be visible on the next listing.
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
    """Count real scans so dedupe behaviour can be asserted."""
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
async def test_concurrent_lists_share_one_scan(manager: SkillManager) -> None:
    """Twenty simultaneous listings must trigger exactly one disk scan."""
    _write_skill(manager._skills_dir / "alpha", name="alpha")
    _write_skill(manager._skills_dir / "beta", name="beta")
    counter = _patch_counting_scan(manager)

    results = await asyncio.gather(*(_listed_names(manager) for _ in range(20)))

    assert all(sorted(names) == ["alpha", "beta"] for names in results)
    # Single-flight: the first caller scans, the rest wait for its result.
    assert counter["scans"] == 1


@pytest.mark.asyncio
async def test_sequential_lists_rescan_so_disk_changes_are_visible(
    manager: SkillManager,
) -> None:
    """No result cache: a skill added on disk shows up on the very next listing."""
    _write_skill(manager._skills_dir / "alpha", name="alpha")
    counter = _patch_counting_scan(manager)

    assert sorted(await _listed_names(manager)) == ["alpha"]

    _write_skill(manager._skills_dir / "beta", name="beta")

    assert sorted(await _listed_names(manager)) == ["alpha", "beta"]
    assert counter["scans"] == 2


@pytest.mark.asyncio
async def test_listed_entries_are_defensive_copies(manager: SkillManager) -> None:
    """Callers mutating a listed skill must not affect the next listing."""
    _write_skill(manager._skills_dir / "alpha", name="alpha")

    first = await manager._collect_listed_skills(refresh_marketplaces=False)
    first[0]["name"] = "tampered"
    first[0]["description"] = "tampered"

    second = await manager._collect_listed_skills(refresh_marketplaces=False)

    assert [skill["name"] for skill in second] == ["alpha"]
    assert second[0]["description"] != "tampered"


@pytest.mark.asyncio
async def test_sync_scan_runs_off_the_event_loop(manager: SkillManager) -> None:
    """A slow synchronous scan must not block the event loop."""
    _write_skill(manager._skills_dir / "alpha", name="alpha")
    original = manager._scan_local_skills
    ticks = {"n": 0}

    def slow_scan(*, language: str | None = None) -> list[dict]:
        # Simulate the ~200ms synchronous directory walk this PR moves off-loop.
        time.sleep(0.2)
        return original(language=language)

    manager._scan_local_skills = slow_scan  # type: ignore[method-assign]

    async def _ticker() -> None:
        while True:
            ticks["n"] += 1
            await asyncio.sleep(0.01)

    ticker = asyncio.ensure_future(_ticker())
    try:
        await _listed_names(manager)
    finally:
        ticker.cancel()
        await asyncio.gather(ticker, return_exceptions=True)

    # Coroutines stayed schedulable during the 0.2s scan (would be 0-1 on-loop).
    assert ticks["n"] >= 5
