# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from pathlib import Path
from types import SimpleNamespace

import pytest

from openjiuwen.core.single_agent.ability_manager import AbilityManager
from jiuwenswarm.server.runtime.agent_adapter import interface_deep


@pytest.mark.asyncio
async def test_single_agent_marker_tracks_task_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = object.__new__(interface_deep.JiuWenSwarmDeepAdapter)
    owner = "single-agent-aigc-test"
    abilities = AbilityManager(owner_id=owner)
    adapter._instance = SimpleNamespace(ability_manager=abilities)
    adapter._aigc_marker_workspace = None
    monkeypatch.setattr(adapter, "_tool_owner_id", lambda: owner)
    monkeypatch.setattr(adapter, "_ensure_cron_tools_registered", lambda _: None)
    monkeypatch.setattr(interface_deep, "get_config", lambda: {})

    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    first_file, second_file = first / "report.md", second / "report.md"
    for report in (first_file, second_file):
        report.write_text("# Report\n", encoding="utf-8")

    try:
        await adapter._update_session_tools("session", None, "desktop", task_workspace=str(first))
        card = abilities.get("aigc_mark_file")
        assert card is not None
        assert abilities.get("aigc_verify_file") is None
        original = abilities.resolve_tool(card)
        assert original is not None
        result = await original.invoke({"file_path": str(first_file)})
        assert result.success, result.error

        await adapter._update_session_tools("session", None, "desktop", task_workspace=str(first))
        assert abilities.resolve_tool(card) is original

        await adapter._update_session_tools("session", None, "desktop", task_workspace=str(second))
        card = abilities.get("aigc_mark_file")
        assert card is not None
        current = abilities.resolve_tool(card)
        assert current is not None
        assert not (await current.invoke({"file_path": str(first_file)})).success
        result = await current.invoke({"file_path": str(second_file)})
        assert result.success, result.error
        assert "内容由AI生成" in second_file.read_text(encoding="utf-8")
    finally:
        abilities.teardown_tools()
