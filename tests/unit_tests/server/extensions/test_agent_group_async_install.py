# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Exercise synchronous group installation through its asynchronous callers."""

import asyncio
from collections.abc import Iterable
from pathlib import Path
from threading import get_ident
from unittest.mock import AsyncMock, Mock

import pytest

from jiuwenswarm.agents.harness.common.memory import team_memory_members
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.runtime import service
from jiuwenswarm.server.runtime import extension_package_manager as catalog
from jiuwenswarm.server.runtime.agent_adapter.management_requests import ManagementRequests
from jiuwenswarm.server.runtime.design import context, team_bridge
from jiuwenswarm.server.runtime.designer import graph_store
from tests.unit_tests.server.extensions.test_extension_package_manager import _seed_valid_agent_group


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["import", "startup", "hub", "design_round", "design_rerun", "concurrent_design"])
async def test_group_memory_restore_runs_off_event_loop(
    entry: str, extension_workspace: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop_thread = get_ident()
    calls = []

    def restore(group: str, _templates: Iterable[str]) -> None:
        calls.append((group, get_ident()))

    monkeypatch.setattr(team_memory_members, "restore_expert_group_memory", restore)
    source = _seed_valid_agent_group(tmp_path / "source/agent/workspace", "designer", under="resources")
    if entry != "import":
        monkeypatch.setattr(catalog, "get_equipment_resources_agent_groups_dir", lambda: source.parent)

    if entry == "import":
        request = AgentRequest(
            request_id="import", channel_id="web", req_method=ReqMethod.AGENT_GROUPS_IMPORT_LOCAL,
            params={"path": str(source)},
        )
        handle = ManagementRequests(None)._handle_package_catalog_request
        responses = await asyncio.gather(handle(request), handle(request))
        assert [r.payload for r in responses if r.ok] == [{"id": "designer"}]
        assert [r.payload["code"] for r in responses if not r.ok] == ["AGENT_GROUP_DUPLICATE"]
    elif entry == "startup":
        monkeypatch.setattr(service, "_acquire_process_runtime_extensions", AsyncMock(return_value=False))
        await service.AgentRuntime()._ensure_extensions()
    elif entry == "hub":
        await catalog.install_agent_group_with_hub({"id": "designer"})
    else:
        monkeypatch.setattr(graph_store, "DesignerGraphStore", Mock())
        monkeypatch.setattr(context, "get_design_context_registry", Mock())
        monkeypatch.setattr(context, "get_graph_coordinator", Mock())
        monkeypatch.setattr(team_bridge, "ensure_worker_base_spec", AsyncMock())
        bridge = team_bridge.DesignTeamBridge()
        graph = {"graph_id": "g", "metadata": {"session_id": "s"}}
        if entry == "design_round":
            await bridge.bind_round(request=Mock(channel_id="web"), session_id="s")
        elif entry == "design_rerun":
            await team_bridge.ensure_design_context(graph)
        else:
            await asyncio.gather(
                bridge.bind_round(request=Mock(channel_id="web"), session_id="s"),
                team_bridge.ensure_design_context(graph),
            )

    assert catalog.is_agent_group_installed("designer")
    assert [group for group, _ in calls] == ["designer"]
    assert calls[0][1] != loop_thread
