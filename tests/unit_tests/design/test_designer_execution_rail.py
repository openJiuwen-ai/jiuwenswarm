from __future__ import annotations

import json
from typing import Any, Awaitable, Callable

import pytest

from jiuwenswarm.agents.harness.design.rails.designer_execution_rail import (
    REPORT_ONLY_REFUSAL,
    DesignerExecutionRail,
)
from jiuwenswarm.server.runtime.design.readiness import UpstreamNotReadyError


class _FakeSpawner:
    def __init__(
        self, run_status: str, *, missing_upstream: list[str] | None = None
    ) -> None:
        self.report_pending = False
        self.calls: list[tuple[list[str] | None, bool]] = []
        self.ready_calls: list[tuple[list[str] | None, bool]] = []
        self._run_status = run_status
        self._missing_upstream = missing_upstream

    def ensure_run_ready(
        self, *, node_ids: list[str] | None = None, cascade: bool = False
    ) -> None:
        self.ready_calls.append((node_ids, cascade))
        if self._missing_upstream:
            raise UpstreamNotReadyError(self._missing_upstream)

    async def run_graph(self, *, node_ids: list[str] | None = None, cascade: bool = False) -> dict[str, Any]:
        self.calls.append((node_ids, cascade))
        return {
            "run_id": "run_1",
            "status": self._run_status,
            "error": "ValueError: upstream not ready: n_brief",
            "node_states": {"n_clip": {"status": self._run_status, "error": "boom"}},
        }


class _FakeAsyncToolRuntime:
    def __init__(self) -> None:
        self.launched: list[Callable[[], Awaitable[Any]]] = []

    def launch(self, task_id: str, coro_factory: Callable[[], Awaitable[Any]], *, tool_name: str, description: str) -> None:
        self.launched.append(coro_factory)


class _FakeLeader:
    def __init__(self) -> None:
        self.async_tool_runtime = _FakeAsyncToolRuntime()


def _rail(spawner: _FakeSpawner, leader: _FakeLeader) -> DesignerExecutionRail:
    rail = DesignerExecutionRail(session_id="design_session")
    rail._spawner = spawner
    rail._agent = leader
    return rail


@pytest.mark.asyncio
async def test_finished_run_reports_once_and_refuses_reruns_until_the_user_replies():
    spawner = _FakeSpawner("failed")
    leader = _FakeLeader()
    tool = _rail(spawner, leader)._build_tool()

    await tool.invoke({})
    summary = await leader.async_tool_runtime.launched[0]()

    assert "只如实" in summary
    assert '"status": "failed"' in summary
    assert '"error": "ValueError: upstream not ready: n_brief"' in summary
    assert spawner.report_pending is True

    assert await tool.invoke({}) == REPORT_ONLY_REFUSAL
    assert len(leader.async_tool_runtime.launched) == 1
    assert spawner.calls == [(None, False)]

    spawner.report_pending = False
    await tool.invoke({"node_id": "n_clip"})
    assert len(leader.async_tool_runtime.launched) == 2


@pytest.mark.asyncio
async def test_partial_run_is_refused_before_launch_when_upstream_has_no_output():
    spawner = _FakeSpawner("failed", missing_upstream=["n_brief"])
    leader = _FakeLeader()
    tool = _rail(spawner, leader)._build_tool()

    result = await tool.invoke({"node_id": "n_storyboard"})
    payload = json.loads(result)

    assert payload["ok"] is False
    assert payload["code"] == "NEEDS_FULL_RUN"
    assert payload["missing_upstream"] == ["n_brief"]
    assert payload["suggested_args"] == {"cascade": False}
    assert "upstream not ready: n_brief" in payload["message"]
    assert "run the whole graph first" in payload["message"]
    assert spawner.ready_calls == [(["n_storyboard"], False)]
    assert spawner.calls == []
    assert leader.async_tool_runtime.launched == []
    assert spawner.report_pending is False


@pytest.mark.asyncio
async def test_blank_node_id_is_rejected_before_any_preflight_or_launch():
    spawner = _FakeSpawner("failed")
    leader = _FakeLeader()
    tool = _rail(spawner, leader)._build_tool()

    result = await tool.invoke({"node_id": "   "})
    payload = json.loads(result)

    assert payload["ok"] is False
    assert payload["code"] == "BAD_REQUEST"
    assert "must not be blank" in payload["message"]
    assert spawner.ready_calls == []
    assert spawner.calls == []
    assert leader.async_tool_runtime.launched == []


@pytest.mark.asyncio
async def test_cascade_without_node_id_is_a_machine_readable_bad_request():
    spawner = _FakeSpawner("failed")
    leader = _FakeLeader()
    tool = _rail(spawner, leader)._build_tool()

    at = await tool.invoke({"cascade": True})
    payload = json.loads(at)

    assert payload["code"] == "BAD_REQUEST"
    assert "cascade requires node_id" in payload["message"]
    assert spawner.ready_calls == []
    assert spawner.calls == []


@pytest.mark.parametrize("lang", ["cn", "en"])
def test_prompt_names_only_the_registered_execution_tool(lang: str) -> None:
    """The "@ = approval" rule must point the leader at the tool this rail registers."""
    import re

    from jiuwenswarm.agents.harness.design.rails import designer_execution_rail as rail

    prompt = rail._PROMPT_CN if lang == "cn" else rail._PROMPT_EN
    assert f"{rail.TOOL_NAME}(node_id=...)" in prompt
    called = set(re.findall(r"`([a-z_]+)\(", prompt))
    assert called == {rail.TOOL_NAME}, called
    assert "designer_run_graph" not in prompt
