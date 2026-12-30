# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Optional Local rejoin failures must not prevent normal Team enrollment."""

import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from jiuwenswarm.agents.harness.common.memory import team_memory_members as members
from jiuwenswarm.common import memory_config, paths
from jiuwenswarm.server.runtime import memory_local_service


@pytest.fixture
def rejoin(tmp_path, monkeypatch):
    install = pytest.importorskip("jiuwen_memory_entry.local.install")
    config = {"memory": {"builtin": {"provider": "jiuwen", "jiuwen": {"mode": "local", "install_id": "swarm"}}}}
    ctx = SimpleNamespace(config=config, mode="team.code.normal", memory_group="review", memory_team="team",
                          memory_experts=("leader",), memory_project="", extras={})
    client = SimpleNamespace(enroll_collective=AsyncMock())

    @asynccontextmanager
    async def lease(*args, **kwargs):
        yield client, None, ("local", "project", "user")

    monkeypatch.setattr(paths, "get_agent_root_dir", lambda: tmp_path)
    monkeypatch.setattr(memory_config, "bundled_memory_enabled", lambda: True)
    monkeypatch.setattr(members, "_membership_client", lease)
    home = Mock(return_value=tmp_path)
    select = Mock(return_value=SimpleNamespace(state="connected", connector_id="current"))
    restore = Mock(return_value=True)
    monkeypatch.setattr(memory_local_service, "resolve_local_memory_home", home)
    monkeypatch.setattr(install, "select_install", select)
    monkeypatch.setattr(members, "_rejoin_departed_members", restore)
    path = members._local_rejoin_path("swarm", "team")
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(["current", ["review:leader", "review:old"]]), encoding="utf-8")
    return SimpleNamespace(ctx=ctx, path=path, enroll=client.enroll_collective, restore=restore, home=home, select=select)


async def _prepare(env):
    assert await members.prepare_team_memory(env.ctx, active_config=env.ctx.config)
    assert env.ctx.extras["team.memory_members_ready"] is True
    env.enroll.assert_awaited_once()
    env.enroll.reset_mock()


@pytest.mark.asyncio
async def test_connector_change_discards_old_authorization(rejoin, caplog):
    rejoin.select.return_value.connector_id = "new-connector"
    await _prepare(rejoin)
    assert not rejoin.path.exists()
    assert "connector changed" in caplog.text
    rejoin.select.return_value.connector_id = "current"
    await _prepare(rejoin)
    rejoin.restore.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("data", [
    b"{", b"\xff", b"null", b"[]", b'{"current":1,"other":2}', b'[1,[]]',
    b'["current","review:leader"]', b'["current",[null]]',
])
async def test_invalid_rejoin_is_discarded_without_blocking_enrollment(rejoin, caplog, data):
    rejoin.path.write_bytes(data)
    await _prepare(rejoin)
    assert not rejoin.path.exists()
    assert "invalid pending roster" in caplog.text
    rejoin.restore.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["home", "select", "read", "unlink"])
async def test_transient_rejoin_error_keeps_pending_roster_for_retry(rejoin, monkeypatch, caplog, failure):
    original = rejoin.path.read_bytes()
    with monkeypatch.context() as patch:
        if failure in ("home", "select"):
            patch.setattr(getattr(rejoin, failure), "side_effect", RuntimeError("private details"))
        else:
            method = "read_bytes" if failure == "read" else "unlink"
            patch.setattr(type(rejoin.path), method, Mock(side_effect=PermissionError("private details")))
        await _prepare(rejoin)
    assert "Local Team memory" in caplog.text
    assert "private details" not in caplog.text
    assert rejoin.path.read_bytes() == original
    if failure != "unlink":
        rejoin.restore.assert_not_called()
    rejoin.restore.reset_mock()
    await _prepare(rejoin)
    rejoin.restore.assert_called_once()
    assert rejoin.restore.call_args.args[-1] == ("review:leader",)
    assert not rejoin.path.exists()


def test_corrupt_roster_does_not_block_explicit_removal(rejoin):
    rejoin.path.write_bytes(b"{}")
    members._cancel_local_rejoin(rejoin.ctx.config, "team", "review:leader")
    assert not rejoin.path.exists()
