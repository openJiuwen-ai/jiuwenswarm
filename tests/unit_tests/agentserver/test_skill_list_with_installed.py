# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""skills.list attaches ``plugins`` only for an affirmative ``with_installed`` flag.

The WebSocket entry delivers JSON booleans. The REST entry is text: the Gateway
southbound serialises the flag into the query string and the enterprise Front
process forwards that raw text to the Worker, so the list constructor must not
take ``bool()`` of a non-empty string such as ``"False"``.
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager


def _write_skill(skill_dir: Path, *, name: str) -> None:
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: desc\n---\n# {name}\n",
        encoding="utf-8",
    )


def _names(payload: dict) -> list[str]:
    return [skill["name"] for skill in payload["skills"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", [False, "False", "false", "0", 0, "", "nope", None])
async def test_false_spellings_omit_plugins(manager: SkillManager, flag) -> None:
    result = await manager.handle_skills_list({"with_installed": flag})

    assert "plugins" not in result
    assert set(result) == {"skills"}


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", [True, "True", "true", "1", 1])
async def test_true_spellings_attach_a_plugins_list(manager: SkillManager, flag) -> None:
    result = await manager.handle_skills_list({"with_installed": flag})

    assert isinstance(result["plugins"], list)
    assert result["plugins"] == []


@pytest.mark.asyncio
async def test_skills_match_with_and_without_installed(manager: SkillManager) -> None:
    _write_skill(manager._skills_dir / "kept", name="kept")

    without = await manager.handle_skills_list({"with_installed": "false"})
    with_installed = await manager.handle_skills_list({"with_installed": "true"})

    assert "plugins" not in without
    assert isinstance(with_installed["plugins"], list)
    assert _names(without) == _names(with_installed) == ["kept"]


@pytest.mark.asyncio
async def test_enterprise_omits_plugins_for_query_text_false(
    manager: SkillManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_skill(manager._skills_dir / "kept", name="kept")
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.skill.skill_manager.is_enterprise",
        lambda: True,
    )

    listed = await manager.handle_skills_list({"with_installed": "False", "session_id": "sess"})

    assert "plugins" not in listed
    assert _names(listed) == ["kept"]


@pytest.mark.asyncio
async def test_refresh_marketplaces_text_false_does_not_sync(
    manager: SkillManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    synced = 0

    async def _sync(self) -> None:
        nonlocal synced
        synced += 1

    monkeypatch.setattr(SkillManager, "_sync_marketplace_repos", _sync)

    for flag in ("False", "false", "0", ""):
        await manager.handle_skills_list({"refresh_marketplaces": flag})
    assert synced == 0

    for flag in ("True", "true", "1"):
        await manager.handle_skills_list({"refresh_marketplaces": flag})
    assert synced == 3


@pytest.mark.asyncio
async def test_front_http_query_text_reaches_the_worker_as_text(
    manager: SkillManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The Front process forwards the REST query text untouched to the Worker.

    The request captured at the execution-plane boundary is what the Worker's
    SkillManager receives, so feeding it to the real constructor covers the
    enterprise chain without the IPC hop.
    """
    from jiuwenswarm.server.agent_http_routes import build_http_app
    from jiuwenswarm.server.front.http import FrontHTTPServices
    from jiuwenswarm.server.front.server import AgentServerFront

    _write_skill(manager._skills_dir / "kept", name="kept")
    front = AgentServerFront()
    forwarded: list = []

    async def dispatch(ws, request, send_lock) -> None:
        forwarded.append(request)

    monkeypatch.setattr(front.admission, "dispatch", dispatch)
    app = build_http_app(FrontHTTPServices(front.router))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        for flag in ("False", "true"):
            await client.get(
                "/api/v1/skills",
                params={"with_installed": flag},
                headers={"x-session-id": "sess-1"},
            )

    assert len(forwarded) == 2
    without = await manager.handle_skills_list(dict(forwarded[0].params or {}))
    with_installed = await manager.handle_skills_list(dict(forwarded[1].params or {}))
    assert "plugins" not in without
    assert isinstance(with_installed["plugins"], list)
    assert _names(without) == _names(with_installed) == ["kept"]
