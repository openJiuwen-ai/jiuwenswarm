# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Outer tool-call deadline follows a nested web_flash ``fetch`` timeout.

``web_flash`` lets the model declare the fetch timeout inside the action object
(``{"fetch": {"url": ..., "timeout_seconds": 600}}``). agent-core's
``AbilityManager._timeout_seconds_from_args`` only reads top-level argument keys,
so the nested declaration was invisible to the outer deadline, which fell back to
``DEFAULT_TOOL_CALL_TIMEOUT`` (300s) and killed long fetches at exactly 300s
("outer tool-call deadline; the arguments declared no timeout").

Contract sources: ``agents/harness/flash/tools/web_flash.py`` ``normalize_web_action``
(nested wins, top-level fills the gap) and agent-core ``_timeout_seconds_from_args``
(ms keys > seconds keys > bare ``timeout``).
"""

# pylint: disable=protected-access

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from openjiuwen.core.runner import Runner

from jiuwenswarm.agents.harness.common.rails.progressive_tool_rail import (
    ProgressiveToolRail,
    _outer_deadline_args,
)
from jiuwenswarm.agents.harness.common.tools.invoke_tool_tool import (
    InvokeToolInput,
)

# ---------------------------------------------------------------------------
# _outer_deadline_args (pure projection)
# ---------------------------------------------------------------------------


def test_nested_fetch_timeout_is_projected_onto_the_top_level_copy():
    arguments = {
        "fetch": {"url": ["https://x/"], "max_chars": 20000, "timeout_seconds": 600}
    }

    projected = _outer_deadline_args("web_flash", arguments)

    assert projected["timeout_seconds"] == 600
    # everything else is carried through untouched
    assert projected["fetch"] is arguments["fetch"]
    # the real arguments passed to the tool are never mutated
    assert "timeout_seconds" not in arguments


def test_nested_fetch_timeout_wins_over_a_top_level_declaration():
    # normalize_web_action runs the fetch with the nested 600s; the outer deadline
    # must follow the same value, otherwise it kills the call at 30s + grace.
    arguments = {
        "timeout_seconds": 30,
        "fetch": {"url": ["https://x/"], "timeout_seconds": 600},
    }

    projected = _outer_deadline_args("web_flash", arguments)

    assert projected["timeout_seconds"] == 600
    assert arguments["timeout_seconds"] == 30


def test_nested_seconds_are_not_shadowed_by_a_top_level_ms_key():
    # agent-core reads ms keys first; the stale top-level ms key must be dropped
    # from the resolver copy so the nested declaration really wins.
    arguments = {
        "timeout_ms": 30_000,
        "fetch": {"url": ["https://x/"], "timeout_seconds": 600},
    }

    projected = _outer_deadline_args("web_flash", arguments)

    assert "timeout_ms" not in projected
    assert projected["timeout_seconds"] == 600


def test_nested_timeout_keys_resolve_in_agent_core_order_ms_then_seconds_then_bare():
    arguments = {
        "fetch": {
            "url": ["https://x/"],
            "timeout": 900,
            "timeout_seconds": 600,
            "timeout_ms": 120_000,
        }
    }

    assert _outer_deadline_args("web_flash", arguments)["timeout_ms"] == 120_000

    del arguments["fetch"]["timeout_ms"]
    assert _outer_deadline_args("web_flash", arguments)["timeout_seconds"] == 600

    del arguments["fetch"]["timeout_seconds"]
    assert _outer_deadline_args("web_flash", arguments)["timeout"] == 900


def test_nested_timeout_keeps_the_original_key_and_value_type():
    arguments = {"fetch": {"url": ["https://x/"], "timeout": "600"}}

    projected = _outer_deadline_args("web_flash", arguments)

    # same key, same raw value: agent-core keeps its bare-timeout ms-threshold logic
    assert projected["timeout"] == "600"


@pytest.mark.parametrize(
    "invalid",
    [0, -5, "abc", None, True, False, float("nan"), float("inf"), [600], {"v": 600}],
)
def test_invalid_nested_timeout_leaves_arguments_untouched(invalid):
    arguments = {"fetch": {"url": ["https://x/"], "timeout_seconds": invalid}}

    assert _outer_deadline_args("web_flash", arguments) is arguments


def test_invalid_nested_value_falls_back_to_the_top_level_declaration():
    # Tool side rejects nested timeout_seconds=0 (schema minimum 1) before running;
    # the resolver copy just keeps the top-level declaration for agent-core to read.
    arguments = {
        "timeout_seconds": 600,
        "fetch": {"url": ["https://x/"], "timeout_seconds": 0},
    }

    assert _outer_deadline_args("web_flash", arguments) is arguments


@pytest.mark.parametrize(
    "arguments",
    [
        {"fetch": "https://x/", "timeout_seconds": 600},
        {"fetch": ["https://x/"]},
        {"url": ["https://x/"], "timeout_seconds": 600},
        {"fetch": {"url": ["https://x/"]}},
        {"search": {"query": "x", "timeout_seconds": 600}},
        {},
    ],
)
def test_shapes_without_a_nested_fetch_declaration_are_returned_unchanged(arguments):
    assert _outer_deadline_args("web_flash", arguments) is arguments


@pytest.mark.parametrize(
    "tool_name",
    ["read_file", "bash", "task_tool", "deepresearch_execute", "", None, 123],
)
def test_only_web_flash_gets_the_projection(tool_name):
    arguments = {"fetch": {"url": ["https://x/"], "timeout_seconds": 600}}

    assert _outer_deadline_args(tool_name, arguments) is arguments


def test_web_flash_tool_name_matching_is_case_insensitive_and_trims():
    arguments = {"fetch": {"url": ["https://x/"], "timeout_seconds": 600}}

    assert _outer_deadline_args(" WEB_FLASH ", arguments)["timeout_seconds"] == 600


@pytest.mark.parametrize("arguments", [None, "fetch", 600, ["fetch"]])
def test_non_dict_arguments_are_returned_unchanged(arguments):
    assert _outer_deadline_args("web_flash", arguments) is arguments


# ---------------------------------------------------------------------------
# Integration: rail -> real agent-core resolver -> anyio.fail_after
# ---------------------------------------------------------------------------


def _web_flash_card():
    return SimpleNamespace(
        name="web_flash",
        id="web_flash_test_agent",
        description="d",
        input_params={},
        properties={},
    )


async def _invoke_web_flash(arguments):
    """Run the rail's target-tool path with the real agent-core resolver.

    Returns ``(fail_after_seconds, invoke_args)``: the deadline handed to
    ``anyio.fail_after`` and the arguments object the tool actually received.
    """
    target = SimpleNamespace(invoke=AsyncMock(return_value={"ok": True}))
    rail = ProgressiveToolRail(eager_tools=["tools_search", "invoke_tool"])
    rail._cached_deferred_tool_infos = [_web_flash_card()]

    with (
        patch.object(Runner.resource_mgr, "get_tool", return_value=target),
        patch(
            "jiuwenswarm.agents.harness.common.rails.progressive_tool_rail.anyio.fail_after"
        ) as fail_after,
    ):
        result = await rail._invoke_target_tool(
            None,
            InvokeToolInput(tool_name="web_flash", arguments=arguments),
        )

    assert result["success"] is True
    fail_after.assert_called_once()
    return fail_after.call_args.args[0], target.invoke.call_args.args[0]


@pytest.mark.asyncio
async def test_outer_deadline_follows_nested_fetch_timeout():
    from openjiuwen.core.single_agent.ability_manager import (
        MAX_TOOL_CALL_TIMEOUT_HARD_LIMIT,
        TOOL_CALL_TIMEOUT_SETTLE_GRACE_S,
    )

    arguments = {"fetch": {"url": ["https://x/"], "timeout_seconds": 600}}

    deadline, invoke_args = await _invoke_web_flash(arguments)

    # Same formula agent-core applies to a top-level declaration: min(declared, hard) + grace.
    assert (
        deadline
        == min(600.0, MAX_TOOL_CALL_TIMEOUT_HARD_LIMIT)
        + TOOL_CALL_TIMEOUT_SETTLE_GRACE_S
    )
    # the tool still receives the unprojected arguments (the rail's own shallow
    # copy of the model's arguments; the projection never leaks into it)
    assert invoke_args == arguments
    assert "timeout_seconds" not in invoke_args
    assert invoke_args["fetch"] is arguments["fetch"]


@pytest.mark.asyncio
async def test_nested_fetch_timeout_above_the_hard_limit_is_clamped_like_a_top_level_one():
    from openjiuwen.core.single_agent.ability_manager import (
        MAX_TOOL_CALL_TIMEOUT_HARD_LIMIT,
        TOOL_CALL_TIMEOUT_SETTLE_GRACE_S,
    )

    deadline, _ = await _invoke_web_flash(
        {"fetch": {"url": ["https://x/"], "timeout_seconds": 9999}}
    )

    assert (
        deadline == MAX_TOOL_CALL_TIMEOUT_HARD_LIMIT + TOOL_CALL_TIMEOUT_SETTLE_GRACE_S
    )


@pytest.mark.asyncio
async def test_outer_deadline_without_any_timeout_declaration_keeps_the_300s_default():
    from openjiuwen.core.single_agent.ability_manager import DEFAULT_TOOL_CALL_TIMEOUT

    deadline, _ = await _invoke_web_flash({"fetch": {"url": ["https://x/"]}})

    assert deadline == DEFAULT_TOOL_CALL_TIMEOUT


@pytest.mark.asyncio
async def test_flat_top_level_timeout_behaviour_is_unchanged():
    from openjiuwen.core.single_agent.ability_manager import (
        TOOL_CALL_TIMEOUT_SETTLE_GRACE_S,
    )

    deadline, _ = await _invoke_web_flash(
        {"url": ["https://x/"], "timeout_seconds": 600}
    )

    assert deadline == 600.0 + TOOL_CALL_TIMEOUT_SETTLE_GRACE_S


@pytest.mark.asyncio
async def test_outer_deadline_error_message_names_the_nested_declaration():
    from openjiuwen.core.single_agent.ability_manager import AbilityManager

    arguments = {"fetch": {"url": ["https://x/"], "timeout_seconds": 600}}
    resolver_args = _outer_deadline_args("web_flash", arguments)

    message = AbilityManager._describe_timeout_layer("web_flash", 630.0, resolver_args)

    assert "declared no timeout" not in message


def test_projection_helper_is_pure_for_nan_inputs():
    # float("nan") comparisons are always False; make sure no NaN leaks into the copy
    arguments = {"fetch": {"url": ["https://x/"], "timeout_seconds": float("nan")}}

    assert _outer_deadline_args("web_flash", arguments) is arguments
