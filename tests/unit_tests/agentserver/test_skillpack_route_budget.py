# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unified routing has a bounded budget, distinct from execution."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.agents.harness.common.rails.symphony import SymphonyOrchestrationRail
from jiuwenswarm.agents.harness.common.rails.symphony.orchestration_rail import SYMPHONY_LLM_CONFIG_REF_KEY
from jiuwenswarm.agents.harness.common.tools import symphony_toolkits as toolkit
from tests.unit_tests.agentserver.test_skillpack_direct_route import (
    _config, _experience_result, _model_ctx, _outer_ctx, _pack, _router,
)


def _routing_session(monkeypatch, plan, *, request_scoped=False):
    router, _ = _router()
    selected = toolkit.LLMConfig(model="route-test")
    monkeypatch.setattr(toolkit, "get_swarm_symphony_service", lambda: SimpleNamespace(plan=plan))
    if request_scoped:
        monkeypatch.setattr(toolkit, "resolve_request_llm_config", {"request-model": selected}.__getitem__)
        monkeypatch.setattr(toolkit.LLMConfig, "from_model", lambda _: pytest.fail("request model must not fall back"))
    else:
        monkeypatch.setattr(toolkit.LLMConfig, "from_model", lambda _: selected)
    context = {"skills": [{"id": "release-note"}, {"id": "risk-check"}]}
    monkeypatch.setattr(toolkit.SymphonyToolkit, "planning_context", AsyncMock(return_value=context))
    outer = _outer_ctx("Write release notes and check risk")
    if request_scoped:
        outer.inputs.run_context.extra[SYMPHONY_LLM_CONFIG_REF_KEY] = "request-model"
    rail = SymphonyOrchestrationRail(config_base=_config(), skillpack_router=router)
    return rail, outer, selected


@pytest.mark.asyncio
@pytest.mark.parametrize("request_scoped", [False, True])
async def test_unified_decision_uses_current_model_before_deadline(monkeypatch, request_scoped):
    async def invoke(*args, **kwargs):
        await asyncio.sleep(.01)
        return _experience_result()

    monkeypatch.setattr(toolkit, "EXPERIENCE_ROUTE_TIMEOUT_S", 1.0)
    plan = AsyncMock(side_effect=invoke)
    rail, outer, selected = _routing_session(monkeypatch, plan, request_scoped=request_scoped)
    await rail.before_invoke(outer)
    await rail.before_model_call(_model_ctx(outer))
    route = rail._outer_states[id(outer)].pack_route
    assert route.token.source == "compose_experience"
    assert route.token.pack_id == "weekly-release-pack"
    plan.assert_awaited_once()
    request = plan.await_args.kwargs
    assert request["llm_config"] is selected
    assert request["capability_type"] == "auto" and request["defer_planning"] is True
    assert [item["id"] for item in request["context"]["experiences"]] == ["weekly-release-pack"]


@pytest.mark.asyncio
@pytest.mark.parametrize("external", [False, True])
async def test_unified_routing_propagates_cancellation_and_times_out_to_ordinary_planning(
    monkeypatch, caplog, external,
):
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def invoke(*args, **kwargs):
        started.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    if not external:
        monkeypatch.setattr(toolkit, "EXPERIENCE_ROUTE_TIMEOUT_S", .1)
    plan = AsyncMock(side_effect=invoke)
    rail, outer, _ = _routing_session(monkeypatch, plan)
    await rail.before_invoke(outer)
    model = _model_ctx(outer)
    task = asyncio.create_task(rail.before_model_call(model))
    await asyncio.wait_for(started.wait(), timeout=3)
    if external:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert "experience routing unavailable" not in caplog.text
    else:
        await asyncio.wait_for(task, timeout=3)
        assert "TimeoutError" in caplog.text
        assert rail._outer_states[id(outer)].pack_route is None
        assert any(tool["name"] == "symphony_compose_graph" for tool in model.inputs.tools)
    assert cancelled.is_set()
    plan.assert_awaited_once()


@pytest.mark.asyncio
async def test_summary_does_not_expose_root_or_routing_instructions(tmp_path):
    pack = _pack()
    pack["content"] = "Execute the secret root steps"
    pack["description"] = "A release report"
    router, _ = _router(pack, skill_root=tmp_path)
    result = await router.unconfirmed_pack_summary(pack["id"])
    assert result["read_only"] is True and result["skill_type"] == "skillpack"
    assert result["members"] == pack["members"]
    assert result["description"] == "A release report"
    assert "routing" not in result and "content" not in result
    assert await router.unconfirmed_pack_summary("release-note") is None
