# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""PTC file tools must write history for the originating session."""

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from openjiuwen.core.common.exception.codes import StatusCode
from openjiuwen.core.session import get_current_session, with_session
from openjiuwen.harness.tools import filesystem

from jiuwenswarm.agents.harness.ptc.rail import PTCRail
from jiuwenswarm.server.utils import diff_service


def _session(sid):
    return SimpleNamespace(get_session_id=lambda: sid, get_agent_id=lambda: "jiuwenswarm")


class _Filesystem:
    async def read_file(self, path, **kwargs):
        return SimpleNamespace(code=StatusCode.SUCCESS.code, data=SimpleNamespace(content=Path(path).read_bytes()))

    async def write_file(self, path, content, **kwargs):
        Path(path).write_text(content, encoding="utf-8")
        return SimpleNamespace(code=StatusCode.SUCCESS.code)


@pytest.mark.asyncio
async def test_ptc_file_tools_produce_session_turn_diffs(tmp_path, monkeypatch):
    monkeypatch.setattr(filesystem, "get_agent_history_root", lambda: str(tmp_path))
    for name in ("get_agent_workspace_dir", "get_agent_history_dir", "get_user_workspace_dir"):
        monkeypatch.setattr(diff_service, name, lambda: tmp_path)
    operation = SimpleNamespace(fs=lambda: _Filesystem())
    tools = {
        "write_file": filesystem.WriteFileTool(operation),
        "edit_file": filesystem.EditFileTool(operation),
    }

    class _Abilities:
        async def execute(self, ctx, call, session):
            assert get_current_session() is session
            result = await tools[call.name].invoke(json.loads(call.arguments))
            assert result.success, result.error
            return [(result, None)]

    rail = PTCRail(profile="work", language="en")
    session = _session("sess-1")
    ctx = SimpleNamespace(agent=SimpleNamespace(ability_manager=_Abilities()), session=session, extra={})
    first, second = tmp_path / "first.txt", tmp_path / "second.txt"
    await rail._execute_host_tool("write_file", {"file_path": str(first), "content": "one\n"},
                                  session=session, callback_context=ctx)
    await rail._execute_host_tool("edit_file", {"file_path": str(first), "old_string": "one", "new_string": "two"},
                                  session=session, callback_context=ctx)
    await rail._execute_host_tool("write_file", {"file_path": str(second), "content": "three\n"},
                                  session=session, callback_context=ctx)
    assert get_current_session() is None
    history_path = tmp_path / ".agent_history" / "file_ops_jiuwenswarm_sess-1.json"
    operations = json.loads(history_path.read_text(encoding="utf-8"))
    assert [entry["action"] for entry in operations[str(first)]] == ["write", "edit"]
    # Give the recorded operations deterministic turn boundaries.
    for path, entries in operations.items():
        for entry in entries:
            entry["timestamp"] = datetime.fromtimestamp(110 if path == str(first) else 210, timezone.utc).isoformat()
    history_path.write_text(json.dumps(operations), encoding="utf-8")
    monkeypatch.setattr(diff_service.DiffService, "_read_history", lambda self, sid: [
        {"role": "user", "timestamp": 100, "content": "first"},
        {"role": "user", "timestamp": 200, "content": "second"},
    ])
    turns = diff_service.DiffService()._compute_turn_diffs("sess-1", str(tmp_path))
    assert {Path(path).name for path in turns[0]["files"]} == {first.name}
    assert {Path(path).name for path in turns[1]["files"]} == {second.name}


@pytest.mark.asyncio
async def test_ptc_session_context_isolated_and_restored_on_failure():
    rail = PTCRail(profile="work", language="en")
    sessions = [_session("a"), _session("b")]
    parent = _session("parent")

    class _Abilities:
        async def execute(self, ctx, call, session):
            await asyncio.sleep(0)
            assert get_current_session() is session
            raise ValueError("tool failed")

    async def run():
        async def invoke(session):
            ctx = SimpleNamespace(agent=SimpleNamespace(ability_manager=_Abilities()), session=session, extra={})
            with pytest.raises(ValueError, match="tool failed"):
                await rail._execute_host_tool("write_file", {}, session=session, callback_context=ctx)
            assert get_current_session() is parent

        await asyncio.gather(*(invoke(session) for session in sessions))

    await with_session(parent)(run)()
    assert get_current_session() is None
