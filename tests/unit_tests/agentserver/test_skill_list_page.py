"""skills.list_page filters the same candidate set as skills.list."""

from __future__ import annotations

from pathlib import Path

import pytest

from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.extensions.runtime_management_extension.pod_rest_map import REST_ROUTES
from jiuwenswarm.server.dispatch import HANDLERS
from jiuwenswarm.server.handlers.skills import handle_skills_request
from jiuwenswarm.server.runtime.agent_adapter.management_routes import _SKILL_ROUTES
from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager, SkillRpcError


def _write_skill(
    skill_dir: Path,
    *,
    name: str,
    description: str = "desc",
    author: str = "",
    tags: str = "",
) -> None:
    skill_dir.mkdir(parents=True, exist_ok=True)
    extra = ""
    if author:
        extra += f"author: {author}\n"
    if tags:
        extra += f"tags: [{tags}]\n"
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n{extra}---\n# {name}\n",
        encoding="utf-8",
    )


def _names(payload: dict) -> list[str]:
    return [skill["name"] for skill in payload["skills"]]


async def _use_skills(manager: SkillManager, skills: list[dict]):
    async def _collect(*, refresh_marketplaces: bool = False) -> list[dict]:
        assert refresh_marketplaces is False
        return skills

    manager._collect_listed_skills = _collect  # type: ignore[method-assign]


def test_list_page_route_keeps_the_full_list_url() -> None:
    assert ReqMethod.SKILLS_LIST_PAGE.value == "skills.list_page"
    assert REST_ROUTES["skills.list"] == ("GET", "/skills")
    assert REST_ROUTES["skills.list_page"] == ("GET", "/skills/query")
    assert HANDLERS[ReqMethod.SKILLS_LIST_PAGE] is handle_skills_request
    assert _SKILL_ROUTES[ReqMethod.SKILLS_LIST_PAGE] == "handle_skills_list_page"


@pytest.mark.asyncio
async def test_default_page_matches_the_full_list_total(manager: SkillManager) -> None:
    for index in range(25):
        _write_skill(manager._skills_dir / f"skill-{index:02d}", name=f"skill-{index:02d}")

    listed = await manager.handle_skills_list({"page": 9, "query": "missing"})
    paged = await manager.handle_skills_list_page({"page": "1", "page_size": "5"})
    full = await manager.handle_skills_list({})

    assert _names(listed) == _names(full)
    assert paged["total"] == len(full["skills"])
    assert paged["page"] == 1
    assert paged["page_size"] == 5
    assert _names(paged) == [f"skill-{index:02d}" for index in range(5)]
    second = await manager.handle_skills_list_page({"page": 2, "page_size": 20})
    overflow = await manager.handle_skills_list_page({"page": 3, "page_size": 20})
    assert _names(second) == [f"skill-{index:02d}" for index in range(20, 25)]
    assert overflow["skills"] == []
    assert overflow["total"] == 25


@pytest.mark.asyncio
async def test_pages_cover_the_filtered_skills_once(manager: SkillManager) -> None:
    await _use_skills(manager, [
        {"name": "c", "display_name": "c", "description": "keep"},
        {"name": "a", "display_name": "a", "description": "drop"},
        {"name": "b", "display_name": "b", "description": "keep"},
    ])
    first = await manager.handle_skills_list_page({"query": "keep", "page_size": 1, "page": 1})
    second = await manager.handle_skills_list_page({"query": "keep", "page_size": 1, "page": 2})
    beyond = await manager.handle_skills_list_page({"query": "keep", "page_size": 1, "page": 3})
    assert _names(first) == ["b"]
    assert _names(second) == ["c"]
    assert beyond["skills"] == []
    assert beyond["total"] == 2
    assert _names(first) + _names(second) == ["b", "c"]


@pytest.mark.asyncio
async def test_query_matches_name_display_name_and_description_only(manager: SkillManager) -> None:
    _write_skill(
        manager._skills_dir / "search-target",
        name="search-target",
        description="Find-By-Description",
        author="author-token",
        tags="tag-token",
    )
    manager._state["local_skills"].append({
        "name": "search-target",
        "source": "local",
        "display_name": "Visible Title",
    })

    by_name = await manager.handle_skills_list_page({"query": "SEARCH-target"})
    by_display = await manager.handle_skills_list_page({"query": "visible"})
    by_description = await manager.handle_skills_list_page({"query": "find-by"})
    by_author = await manager.handle_skills_list_page({"query": "author-token"})
    by_tag = await manager.handle_skills_list_page({"query": "tag-token"})
    blank = await manager.handle_skills_list_page({"query": "   "})

    assert _names(by_name) == ["search-target"]
    assert _names(by_display) == ["search-target"]
    assert _names(by_description) == ["search-target"]
    assert by_author["skills"] == []
    assert by_tag["skills"] == []
    assert blank["total"] == 1


@pytest.mark.asyncio
async def test_source_and_skill_type_filters_match_together(manager: SkillManager) -> None:
    await _use_skills(manager, [
        {"name": "built", "source": "builtin", "source_type": "builtin", "skill_type": "skill"},
        {"name": "pre", "source": "hub", "source_type": "prebuilt", "skill_type": "skill"},
        {"name": "loc", "source": "local", "source_type": "user", "skill_type": "skill"},
        {"name": "usr", "source": "clawhub", "source_type": "user", "origin": "hub:1", "skill_type": "skill"},
        {"name": "both", "source": "local", "source_type": "builtin", "skill_type": "swarm_skill"},
    ])

    assert _names(await manager.handle_skills_list_page({"source": "builtin"})) == ["both", "built"]
    assert _names(await manager.handle_skills_list_page({"source": "prebuilt"})) == ["pre"]
    assert _names(await manager.handle_skills_list_page({"source": "local"})) == ["both", "loc"]
    assert _names(await manager.handle_skills_list_page({"source": "user"})) == ["usr"]
    assert _names(await manager.handle_skills_list_page({
        "source": "local",
        "skill_type": "swarm_skill",
    })) == ["both"]


@pytest.mark.asyncio
async def test_skill_type_filter_treats_plain_skill_as_the_default(manager: SkillManager) -> None:
    await _use_skills(manager, [
        {"name": "plain", "skill_type": "skill"},
        {"name": "empty", "skill_type": ""},
        {"name": "missing"},
        {"name": "team", "skill_type": "swarm_skill"},
        {"name": "media", "skill_type": "multimodal_skill"},
        {"name": "pack", "skill_type": "skillpack"},
        {"name": "other", "skill_type": "mystery"},
    ])

    assert _names(await manager.handle_skills_list_page({"skill_type": "skill"})) == [
        "empty", "missing", "plain",
    ]
    assert _names(await manager.handle_skills_list_page({"skill_type": "swarm_skill"})) == ["team"]
    assert _names(await manager.handle_skills_list_page({"skill_type": "multimodal_skill"})) == ["media"]
    assert _names(await manager.handle_skills_list_page({"skill_type": "skillpack"})) == ["pack"]
    assert "other" in _names(await manager.handle_skills_list_page({}))


@pytest.mark.asyncio
async def test_sorts_by_display_name_then_name_origin_and_path(manager: SkillManager) -> None:
    await _use_skills(manager, [
        {"name": "zeta", "display_name": "b", "origin": "m", "path": "p2"},
        {"name": "alpha", "display_name": "B", "origin": "m", "path": "p1"},
        {"name": "mid", "display_name": "A", "origin": "", "path": ""},
        {"name": "same", "display_name": "Same", "origin": "b", "path": "1"},
        {"name": "same", "display_name": "same", "origin": "a", "path": "2"},
    ])
    ascending = await manager.handle_skills_list_page({})
    descending = await manager.handle_skills_list_page({"order": "desc"})
    assert [(item["name"], item.get("origin")) for item in ascending["skills"]] == [
        ("mid", ""),
        ("alpha", "m"),
        ("zeta", "m"),
        ("same", "a"),
        ("same", "b"),
    ]
    assert [(item["name"], item.get("origin")) for item in descending["skills"]] == [
        ("same", "b"),
        ("same", "a"),
        ("zeta", "m"),
        ("alpha", "m"),
        ("mid", ""),
    ]


@pytest.mark.asyncio
async def test_invalid_page_params_do_not_scan(manager: SkillManager) -> None:
    async def _forbidden(*, refresh_marketplaces: bool = False) -> list[dict]:
        raise AssertionError("scanned")

    manager._collect_listed_skills = _forbidden  # type: ignore[method-assign]
    for params in (
        {"page": 0},
        {"page_size": 101},
        {"page": True},
        {"page": 1.5},
        {"page": "1.0"},
        {"skill_type": "pack"},
        {"query": "x" * 201},
        {"sort": "updated"},
        {"source": ["local"]},
    ):
        with pytest.raises(SkillRpcError) as caught:
            await manager.handle_skills_list_page(params)
        assert caught.value.code == "invalid_params"


@pytest.mark.asyncio
async def test_list_page_ignores_refresh_and_plugins(manager: SkillManager, monkeypatch: pytest.MonkeyPatch) -> None:
    called = False

    async def _sync(self) -> None:
        nonlocal called
        called = True

    monkeypatch.setattr(SkillManager, "_sync_marketplace_repos", _sync)
    _write_skill(manager._skills_dir / "kept", name="kept")
    result = await manager.handle_skills_list_page({
        "refresh_marketplaces": True,
        "with_installed": True,
        "session_id": "sess",
    })
    assert called is False
    assert "plugins" not in result
    assert _names(result) == ["kept"]

    await manager.handle_skills_list({"refresh_marketplaces": True})
    assert called is True


@pytest.mark.asyncio
async def test_enterprise_page_skips_uninstalled_builtin_and_marketplace(
    manager: SkillManager,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _write_skill(manager._skills_dir / "kept-local", name="kept-local")
    _write_skill(tmp_path / "builtin_missing" / "skill-creator", name="skill-creator")
    _write_skill(
        manager._skills_dir / "_marketplace" / "hub" / "skills" / "market-extra",
        name="market-extra",
    )
    manager._state["marketplaces"] = [{
        "name": "hub",
        "url": "https://example.invalid/hub",
        "enabled": True,
    }]

    open_source = await manager.handle_skills_list({})
    assert {"kept-local", "skill-creator", "market-extra"} <= set(_names(open_source))

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.skill.skill_manager.is_enterprise",
        lambda: True,
    )
    listed = await manager.handle_skills_list({})
    paged = await manager.handle_skills_list_page({"with_installed": True})
    assert _names(listed) == ["kept-local"]
    assert _names(paged) == ["kept-local"]
    assert "plugins" not in paged
