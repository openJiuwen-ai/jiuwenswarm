# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for the read-only ``ops.group`` namespace and AgentServer assembly."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from openjiuwen.core.events import Event, ExtensionEventBus, SessionContext
from openjiuwen.core.events.types import OPS_BUILD_EVENT_TYPE

from jiuwenswarm.extensions_v2 import assembly, bootstrap
from .management.support import write_package


class _NullWebUI:
    def register_event_types(self, bus: ExtensionEventBus) -> None:
        del bus

    def register_handlers(self, bus: ExtensionEventBus) -> None:
        del bus


def _ready_bus() -> ExtensionEventBus:
    bus = ExtensionEventBus()
    webui = _NullWebUI()
    bootstrap.register_event_types(bus, webui)  # type: ignore[arg-type]
    bootstrap.register_handlers(bus, webui, request_invocation_guard=lambda ops: False)  # type: ignore[arg-type]
    return bus


def _seed_group(sessions_dir: Path, group_id: str) -> None:
    group_dir = sessions_dir / group_id
    group_dir.mkdir(parents=True, exist_ok=True)
    (group_dir / "group.json").write_text(
        json.dumps(
            {
                "group_id": group_id,
                "session_id": group_id,
                "user_id": "secret-user",
                "channel_id": "web",
                "team_name": f"jiuwen_team_{group_id}",
                "name": "Product Squad",
                "description": "Group desc",
                "avatar": "",
                "members": [
                    {"kind": "agent_group", "id": "finance", "member_name": "m-fin", "display_name": "Finance"},
                    {"kind": "agent_template", "id": "writer", "member_name": "m-w", "display_name": "Writer"},
                ],
                "compiled": {"m-fin": {"secret": "internal-compiled"}},
                "receipts": {},
                "mode": "team.work.normal",
                "configs": {},
                "created_at": 100.0,
                "updated_at": 200.0,
                "status": "ready",
                "history_cleared_at": 50.0,
                "organization_teams": [
                    {
                        "member_name": "m-fin",
                        "team_id": "org-expert-fin",
                        "role": "owner",
                        "organization_id": "org-1",
                        "internal_token": "strip-me",
                    },
                ],
                "organization_plans": [
                    {
                        "plan_id": "plan-1",
                        "owner_member": "m-fin",
                        "members": ["m-fin"],
                        "private_task_baselines": {"org-expert-fin": ["old-task"]},
                        "internal_only": "drop-me",
                    },
                ],
            },
        ),
        encoding="utf-8",
    )
    (group_dir / "executions.json").write_text(
        json.dumps(
            {
                "exec-cleared": {
                    "execution_id": "exec-cleared",
                    "execution_kind": "agent",
                    "member_name": "m-w",
                    "status": "completed",
                    "created_at": 40.0,
                    "title": "Cleared old task",
                },
                "exec-team": {
                    "execution_id": "exec-team",
                    "execution_kind": "team",
                    "member_name": "m-fin",
                    "team_id": "private-fin-team",
                    "team_session_id": "group-run-fin-1",
                    "request_key": "secret-req-key",
                    "run_key": "secret-run-key",
                    "owner": {"pid": 1234},
                    "status": "running",
                    "created_at": 120.0,
                    "title": "Build budget",
                },
                "exec-agent": {
                    "execution_id": "exec-agent",
                    "execution_kind": "agent",
                    "member_name": "m-w",
                    "request_key": "secret-agent-key",
                    "status": "completed",
                    "created_at": 110.0,
                    "title": "Draft summary",
                },
            },
        ),
        encoding="utf-8",
    )
    now = time.time()
    (group_dir / "organization_routes.json").write_text(
        json.dumps(
            {
                "plan-pending": {
                    "plan_id": "plan-pending",
                    "owner_member": "m-fin",
                    "members": ["m-fin"],
                    "status": "pending",
                    "body": "Coordinate Q4 review",
                    "updated_at": now,
                    "owner_pid": 9999,
                    "owner_started_at": 1.0,
                },
            },
        ),
        encoding="utf-8",
    )


def _patch_sessions_dir(monkeypatch, sessions_dir: Path) -> None:
    import jiuwenswarm.server.runtime.group_service as group_service

    monkeypatch.setattr(group_service, "get_agent_sessions_dir", lambda: sessions_dir)


@pytest.mark.asyncio
async def test_group_ops_returns_none_and_empty_for_regular_session(tmp_path: Path, monkeypatch) -> None:
    _patch_sessions_dir(monkeypatch, tmp_path)
    bus = _ready_bus()
    builder = await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    assert builder is not None
    ops = builder.build(None, SessionContext(session_id="web_plain_session"))

    assert await ops.group.info() is None
    assert await ops.group.executions() == []
    assert await ops.group.routes() == []


@pytest.mark.asyncio
async def test_group_ops_requires_valid_session_context() -> None:
    bus = _ready_bus()
    builder = await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    assert builder is not None

    with pytest.raises(RuntimeError, match="SessionContext"):
        await builder.build(None, None).group.info()

    with pytest.raises(ValueError):
        await builder.build(None, SessionContext(session_id="../escape")).group.info()

    ops = builder.build(None, SessionContext(session_id="web_valid"))
    with pytest.raises(ValueError):
        await ops.group.executions(offset=-1)
    with pytest.raises(ValueError):
        await ops.group.executions(limit=-1)


@pytest.mark.asyncio
async def test_group_ops_sanitizes_group_executions_and_routes(tmp_path: Path, monkeypatch) -> None:
    _patch_sessions_dir(monkeypatch, tmp_path)
    _seed_group(tmp_path, "web_group_1")

    bus = _ready_bus()
    builder = await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    assert builder is not None
    ops = builder.build(None, SessionContext(session_id="web_group_1"))

    info = await ops.group.info()
    assert info is not None
    assert info["group_id"] == "web_group_1"
    assert info["name"] == "Product Squad"
    assert "compiled" not in info
    assert "user_id" not in info
    assert info["organization_teams"] == [
        {"member_name": "m-fin", "team_id": "org-expert-fin", "organization_id": "org-1", "role": "owner"},
    ]
    assert info["organization_plans"] == [
        {
            "plan_id": "plan-1",
            "owner_member": "m-fin",
            "members": ["m-fin"],
            "private_task_baselines": {"org-expert-fin": ["old-task"]},
        },
    ]

    executions = await ops.group.executions()
    assert [item["execution_id"] for item in executions] == ["exec-agent", "exec-team"]
    assert "request_key" not in executions[0]
    assert "request_key" not in executions[1]
    assert "run_key" not in executions[1]
    assert "owner" not in executions[1]
    assert executions[1]["team_id"] == "private-fin-team"
    assert executions[1]["team_session_id"] == "group-run-fin-1"
    assert [item["execution_id"] for item in await ops.group.executions(limit=1, offset=1)] == ["exec-team"]

    routes = await ops.group.routes()
    assert routes == info["organization_routes"]
    assert routes == [
        {
            "plan_id": "plan-pending",
            "owner_member": "m-fin",
            "members": ["m-fin"],
            "status": "pending",
            "reply_message_id": None,
        },
    ]
    assert "body" not in routes[0]
    assert "owner_pid" not in routes[0]
    assert "owner_started_at" not in routes[0]


@pytest.mark.asyncio
async def test_group_ops_routes_converge_timed_out_and_dead_owner_consistently(tmp_path: Path, monkeypatch) -> None:
    import jiuwenswarm.agents.swarm.group_route as group_route

    _patch_sessions_dir(monkeypatch, tmp_path)
    _seed_group(tmp_path, "web_group_stale")
    (tmp_path / "web_group_stale" / "organization_routes.json").write_text(
        json.dumps(
            {
                "plan-expired": {
                    "plan_id": "plan-expired",
                    "owner_member": "m-fin",
                    "members": ["m-fin"],
                    "status": "pending",
                    "body": "Should stay private",
                    "updated_at": 100.0,
                },
                "plan-dead-owner": {
                    "plan_id": "plan-dead-owner",
                    "owner_member": "m-fin",
                    "members": ["m-fin"],
                    "status": "pending",
                    "body": "Dead owner body",
                    "updated_at": time.time(),
                    "owner_process": [999999, 1.0],
                },
            },
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(group_route, "_owner_process_alive", lambda item: False)

    bus = _ready_bus()
    builder = await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    assert builder is not None
    ops = builder.build(None, SessionContext(session_id="web_group_stale"))

    info = await ops.group.info()
    routes = await ops.group.routes()
    assert info is not None
    assert routes == info["organization_routes"]
    by_id = {item["plan_id"]: item for item in routes}
    assert by_id["plan-expired"]["status"] == "failed"
    assert by_id["plan-dead-owner"]["status"] == "failed"
    assert all("body" not in item for item in routes)


@pytest.mark.asyncio
async def test_group_ops_propagates_corrupt_group_and_execution_state(tmp_path: Path, monkeypatch) -> None:
    from jiuwenswarm.server.runtime.group_metadata import GroupError

    _patch_sessions_dir(monkeypatch, tmp_path)
    corrupt_group_dir = tmp_path / "web_corrupt_group"
    corrupt_group_dir.mkdir(parents=True, exist_ok=True)
    (corrupt_group_dir / "group.json").write_text("{not valid json", encoding="utf-8")

    _seed_group(tmp_path, "web_corrupt_exec")
    (tmp_path / "web_corrupt_exec" / "executions.json").write_text("{broken", encoding="utf-8")

    bus = _ready_bus()
    builder = await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    assert builder is not None

    corrupt_group_ops = builder.build(None, SessionContext(session_id="web_corrupt_group"))
    with pytest.raises(GroupError) as info_exc:
        await corrupt_group_ops.group.info()
    assert info_exc.value.code == "GROUP_CORRUPT"

    with pytest.raises(GroupError) as exec_group_exc:
        await corrupt_group_ops.group.executions()
    assert exec_group_exc.value.code == "GROUP_CORRUPT"

    with pytest.raises(GroupError) as routes_group_exc:
        await corrupt_group_ops.group.routes()
    assert routes_group_exc.value.code == "GROUP_CORRUPT"

    corrupt_exec_ops = builder.build(None, SessionContext(session_id="web_corrupt_exec"))
    assert (await corrupt_exec_ops.group.info()) is not None
    with pytest.raises(GroupError) as exec_exc:
        await corrupt_exec_ops.group.executions()
    assert exec_exc.value.code == "GROUP_CORRUPT"


GROUP_READER_EXTENSION = """\
class Extension:
    def register(self, registrar):
        registrar.register_event_handler("test.group_read", self.handle, {})

    async def handle(self, event, ops, next_handler):
        info = await ops.group.info()
        return {
            "is_group": info is not None,
            "name": info["name"] if info else "",
            "execution_ids": [item["execution_id"] for item in await ops.group.executions()],
            "route_ids": [item["plan_id"] for item in await ops.group.routes()],
        }


def create_extension():
    return Extension()
"""


@pytest.mark.asyncio
async def test_installed_extension_reads_group_state_via_ops_group(tmp_path: Path, monkeypatch) -> None:
    sessions_dir = tmp_path / "sessions"
    _patch_sessions_dir(monkeypatch, sessions_dir)
    _seed_group(sessions_dir, "web_group_live")

    monkeypatch.setattr(assembly, "_ASSEMBLY", None)
    monkeypatch.setattr(assembly, "resolve_install_dir", lambda: tmp_path / "store")
    instance = await assembly.install_extensions()
    assert instance is not None

    async def _core(event, ops, next_handler):
        del event, ops, next_handler
        return None

    instance.bus.register_event_type("test.group_read", lambda value, pattern: True, _core)
    package = write_package(
        tmp_path / "source",
        package_id="group.reader",
        module_source=GROUP_READER_EXTENSION,
    )
    try:
        reports = await instance.manager.install([package])
        assert len(reports) == 1 and reports[0].status == "SUCCESS"
        result = await instance.bus.trigger(
            Event("test.group_read", {}),
            SessionContext(session_id="web_group_live"),
        )
        assert result == {
            "is_group": True,
            "name": "Product Squad",
            "execution_ids": ["exec-agent", "exec-team"],
            "route_ids": ["plan-pending"],
        }
        plain = await instance.bus.trigger(
            Event("test.group_read", {}),
            SessionContext(session_id="web_regular"),
        )
        assert plain == {
            "is_group": False,
            "name": "",
            "execution_ids": [],
            "route_ids": [],
        }
    finally:
        await assembly.shutdown_extensions()
