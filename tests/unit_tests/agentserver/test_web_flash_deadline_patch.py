# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""web_flash nested ``fetch`` timeout must drive agent-core's outer deadline.

Guarded behaviour: ``apply_web_flash_deadline_patch`` wraps
``AbilityManager._timeout_seconds_from_args`` so that
``{"fetch": {"url": ..., "timeout_seconds": 600}}`` resolves to the same
deadline as the flattened form (630s) instead of the 300s default, on the
direct-call path Flash actually uses. Every other tool and every call without
a nested declaration must resolve exactly as before.
"""

from __future__ import annotations

import contextlib
from types import SimpleNamespace
from typing import Any

import openjiuwen.core.single_agent.ability_manager as am_mod
import pytest
from openjiuwen.core.foundation.tool.base import ToolCard
from openjiuwen.core.runner import Runner
from openjiuwen.core.single_agent.ability_manager import (
    DEFAULT_TOOL_CALL_TIMEOUT,
    MAX_TOOL_CALL_TIMEOUT_HARD_LIMIT,
    TOOL_CALL_TIMEOUT_SETTLE_GRACE_S,
    AbilityManager,
)

from jiuwenswarm.agents.harness.flash.tools.web_flash_deadline_patch import (
    TIMEOUT_ARG_KEYS,
    apply_web_flash_deadline_patch,
    project_web_flash_nested_timeout,
    remove_web_flash_deadline_patch,
)

GRACE = TOOL_CALL_TIMEOUT_SETTLE_GRACE_S
HARD = MAX_TOOL_CALL_TIMEOUT_HARD_LIMIT
NESTED_600 = {"fetch": {"url": ["https://x/"], "timeout_seconds": 600}}
FLAT_600 = {"url": ["https://x/"], "timeout_seconds": 600}


@pytest.fixture(autouse=True)
def _isolated_patch():
    """Start every test unpatched and never leak the wrap into other tests."""
    remove_web_flash_deadline_patch()
    yield
    remove_web_flash_deadline_patch()


@pytest.fixture
def web_flash_card() -> ToolCard:
    from jiuwenswarm.agents.harness.flash.tools.web_flash import build_web_flash_tool

    return build_web_flash_tool(agent_id="test").card


def _resolver() -> Any:
    return AbilityManager._timeout_seconds_from_args


def _chain_depth(func: Any) -> int:
    depth = 0
    while func is not None and getattr(func, "__wrapped__", None) is not None:
        depth += 1
        func = func.__wrapped__
    return depth


# ── pure projection ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "key,value",
    [
        (k, v)
        for k, v in [
            ("timeout_ms", 600000),
            ("timeoutMs", 600000),
            ("timeout_seconds", 600),
            ("timeout_sec", 600),
            ("timeout", 600),
            ("timeout", "600"),
        ]
    ],
)
def test_projection_lifts_each_supported_key(key: str, value: Any) -> None:
    arguments = {"fetch": {"url": ["https://x/"], key: value}}

    projected = project_web_flash_nested_timeout("web_flash", arguments)

    assert projected[key] == value
    assert projected is not arguments
    assert arguments == {"fetch": {"url": ["https://x/"], key: value}}


def test_projection_strips_top_level_timeout_keys_so_ms_cannot_shadow() -> None:
    arguments = {
        "timeout_ms": 30000,
        "fetch": {"url": ["https://x/"], "timeout_seconds": 600},
    }

    projected = project_web_flash_nested_timeout("web_flash", arguments)

    assert "timeout_ms" not in projected
    assert projected["timeout_seconds"] == 600
    # non-timeout keys survive
    assert projected["fetch"] is arguments["fetch"]


def test_projection_uses_agent_core_key_order_inside_the_nested_object() -> None:
    arguments = {
        "fetch": {"timeout": 300, "timeout_seconds": 600, "timeout_ms": 120000}
    }

    projected = project_web_flash_nested_timeout("web_flash", arguments)

    assert projected == {"fetch": arguments["fetch"], "timeout_ms": 120000}


@pytest.mark.parametrize(
    "bad",
    [
        0,
        -5,
        "abc",
        "",
        None,
        True,
        False,
        float("nan"),
        float("inf"),
        [600],
        {"v": 600},
    ],
)
def test_projection_ignores_invalid_nested_values(bad: Any) -> None:
    arguments = {"fetch": {"url": ["https://x/"], "timeout_seconds": bad}}

    assert project_web_flash_nested_timeout("web_flash", arguments) is arguments


@pytest.mark.parametrize(
    "arguments",
    [
        {"fetch": "https://x/"},
        {"fetch": ["https://x/"]},
        {"search": {"query": "q", "timeout_seconds": 600}},
        {"url": ["https://x/"], "timeout_seconds": 600},  # flattened: nothing to lift
        {"fetch": {"url": ["https://x/"]}},  # nested without timeout
        {},
    ],
)
def test_projection_returns_input_untouched_when_nothing_to_lift(
    arguments: dict,
) -> None:
    assert project_web_flash_nested_timeout("web_flash", arguments) is arguments


@pytest.mark.parametrize(
    "tool_name", ["bash", "fetch_webpage", "read_file", "", None, 123]
)
def test_projection_only_targets_web_flash(tool_name: Any) -> None:
    arguments = {"fetch": {"url": ["https://x/"], "timeout_seconds": 600}}

    assert project_web_flash_nested_timeout(tool_name, arguments) is arguments


@pytest.mark.parametrize("tool_name", ["web_flash", "Web_Flash", "  web_flash  "])
def test_projection_matches_tool_name_case_insensitively(tool_name: str) -> None:
    assert project_web_flash_nested_timeout(tool_name, NESTED_600) is not NESTED_600


@pytest.mark.parametrize("arguments", [None, "str", 42, ["x"]])
def test_projection_tolerates_non_dict_arguments(arguments: Any) -> None:
    assert project_web_flash_nested_timeout("web_flash", arguments) is arguments


# ── installed patch: real agent-core functions ──────────────────────────────


def test_patch_reports_skip_when_runtime_has_no_resolver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delattr(AbilityManager, "_timeout_seconds_from_args")

    assert apply_web_flash_deadline_patch() is False
    assert not hasattr(AbilityManager, "_timeout_seconds_from_args")


def test_patch_skips_runtime_whose_resolver_has_no_tool_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # agent-core before 83d128a5f: ``_timeout_seconds_from_args(tool_args)``.
    # Forwarding tool_name to it would raise TypeError on every tool call,
    # so the patch must refuse to install and leave the class untouched.
    def _old_resolver(tool_args: Any) -> float | None:
        return None

    monkeypatch.setattr(
        AbilityManager, "_timeout_seconds_from_args", staticmethod(_old_resolver)
    )

    assert apply_web_flash_deadline_patch() is False
    assert _resolver() is _old_resolver
    # that runtime calls its resolver with a single argument and keeps working
    assert _resolver()(NESTED_600) is None
    assert not hasattr(_resolver(), "_jws_web_flash_nested_timeout")


def test_patch_skips_runtime_whose_resolver_takes_tool_name_by_keyword_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _keyword_only_resolver(tool_args: Any, *, tool_name: str) -> float | None:
        return 42.0 if tool_name else None

    monkeypatch.setattr(
        AbilityManager,
        "_timeout_seconds_from_args",
        staticmethod(_keyword_only_resolver),
    )

    # The wrap forwards tool_name by position; a keyword-only original would
    # raise TypeError on every tool call, so it must be left unpatched too.
    assert apply_web_flash_deadline_patch() is False
    assert _resolver() is _keyword_only_resolver
    assert _resolver()(NESTED_600, tool_name="web_flash") == 42.0


def test_patch_skips_without_raising_when_resolver_has_no_introspectable_signature(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # ``inspect.signature(type)`` raises ValueError (no text signature). The
    # skip must still be quiet for the caller: apply() is called unguarded from
    # the adapter constructor, and the skip log itself must not re-raise.
    from jiuwenswarm.common.utils import logger as patch_logger

    monkeypatch.setattr(
        AbilityManager, "_timeout_seconds_from_args", staticmethod(type)
    )

    # ``setup_logger()`` (run at import of common.utils) sets propagate=False on
    # the ``jiuwenswarm`` namespace logger, so records never reach the root
    # handler caplog relies on. Intercept ``debug`` on the module logger
    # directly instead of depending on propagation or the pytest version.
    debug_calls: list[str] = []

    def _record_debug(message: str, *args: Any) -> None:
        debug_calls.append(message % args if args else message)

    monkeypatch.setattr(patch_logger, "debug", _record_debug)

    assert apply_web_flash_deadline_patch() is False

    assert _resolver() is type
    skip_lines = [message for message in debug_calls if "patch skipped" in message]
    assert len(skip_lines) == 1
    assert "no signature available" in skip_lines[0]


def test_without_patch_nested_declaration_is_invisible() -> None:
    # Baseline pin: documents the bug the patch fixes (and keeps the guard
    # meaningful if agent-core ever starts reading nested keys itself).
    declared = _resolver()(NESTED_600, "web_flash")

    assert declared is None


def test_patched_resolver_sees_nested_declaration() -> None:
    assert apply_web_flash_deadline_patch() is True

    assert _resolver()(NESTED_600, "web_flash") == 600.0
    # flattened form and other tools keep their previous result
    assert _resolver()(FLAT_600, "web_flash") == 600.0
    assert _resolver()({"fetch": {"url": ["https://x/"]}}, "web_flash") is None
    assert _resolver()({"fetch": {"timeout_seconds": 600}}, "bash") is None
    # the caller's dict is not mutated
    assert "timeout_seconds" not in NESTED_600


def test_patched_resolver_accepts_keyword_tool_name() -> None:
    apply_web_flash_deadline_patch()

    assert _resolver()(NESTED_600, tool_name="web_flash") == 600.0


def test_patched_deadline_formula_matches_the_flattened_form(
    web_flash_card: ToolCard,
) -> None:
    apply_web_flash_deadline_patch()

    nested = AbilityManager._resolve_call_timeout_for_args(web_flash_card, NESTED_600)
    flat = AbilityManager._resolve_call_timeout_for_args(web_flash_card, FLAT_600)

    assert nested == flat == 600.0 + GRACE


def test_patched_deadline_clamps_like_a_top_level_declaration(
    web_flash_card: ToolCard,
) -> None:
    apply_web_flash_deadline_patch()

    above = AbilityManager._resolve_call_timeout_for_args(
        web_flash_card, {"fetch": {"url": ["https://x/"], "timeout_seconds": 9999}}
    )
    default = AbilityManager._resolve_call_timeout_for_args(
        web_flash_card, {"fetch": {"url": ["https://x/"]}}
    )

    assert above == HARD + GRACE
    # no nested declaration -> the 300s default is unchanged
    assert default == DEFAULT_TOOL_CALL_TIMEOUT


def test_patched_timeout_message_names_the_nested_declaration() -> None:
    apply_web_flash_deadline_patch()

    message = AbilityManager._describe_timeout_layer(
        "web_flash", 600.0 + GRACE, NESTED_600
    )

    assert "declared no timeout" not in message
    assert "declared 600s" in message


def test_patch_is_idempotent() -> None:
    original = _resolver()
    apply_web_flash_deadline_patch()
    once = _resolver()
    assert apply_web_flash_deadline_patch() is True

    assert _resolver() is once
    assert _chain_depth(once) == 1
    assert once.__wrapped__ is original
    remove_web_flash_deadline_patch()
    assert _resolver() is original


# ── direct-call path (what Flash actually uses) ─────────────────────────────


def _direct_call_manager(card: ToolCard) -> Any:
    manager = AbilityManager.__new__(AbilityManager)
    manager._tools = {"web_flash": card}
    manager._mcp_servers = {}
    manager._mcp_tool_allowlists = {}
    return manager


async def _run_direct_call(
    monkeypatch: pytest.MonkeyPatch, card: ToolCard, arguments: dict
) -> tuple[list[float], dict]:
    deadlines: list[float] = []
    invoked: dict[str, Any] = {}

    @contextlib.contextmanager
    def fake_fail_after(seconds: float):
        deadlines.append(seconds)
        yield

    async def fake_invoke_with_context(tool: Any, tool_args: Any, **kwargs: Any) -> Any:
        invoked["args"] = tool_args
        return "ok"

    monkeypatch.setattr(am_mod.anyio, "fail_after", fake_fail_after)
    monkeypatch.setattr(am_mod, "invoke_with_context", fake_invoke_with_context)
    monkeypatch.setattr(
        Runner.resource_mgr, "get_tool", lambda **kwargs: SimpleNamespace(card=card)
    )
    manager = _direct_call_manager(card)
    tool_call = SimpleNamespace(
        id="call-1", name="web_flash", arguments=dict(arguments)
    )

    await manager._execute_single_tool_call(tool_call, session=None)

    assert len(deadlines) == 1
    return deadlines, invoked


@pytest.mark.asyncio
async def test_direct_call_deadline_follows_nested_timeout(
    monkeypatch: pytest.MonkeyPatch, web_flash_card: ToolCard
) -> None:
    apply_web_flash_deadline_patch()

    deadlines, invoked = await _run_direct_call(monkeypatch, web_flash_card, NESTED_600)

    assert deadlines == [600.0 + GRACE]
    # the tool still receives the model's unprojected arguments
    assert invoked["args"] == NESTED_600
    assert "timeout_seconds" not in invoked["args"]


@pytest.mark.asyncio
async def test_direct_call_without_nested_timeout_keeps_the_default(
    monkeypatch: pytest.MonkeyPatch, web_flash_card: ToolCard
) -> None:
    apply_web_flash_deadline_patch()

    deadlines, _ = await _run_direct_call(
        monkeypatch, web_flash_card, {"fetch": {"url": ["https://x/"]}}
    )

    assert deadlines == [DEFAULT_TOOL_CALL_TIMEOUT]


@pytest.mark.asyncio
async def test_direct_call_flattened_timeout_unchanged(
    monkeypatch: pytest.MonkeyPatch, web_flash_card: ToolCard
) -> None:
    apply_web_flash_deadline_patch()

    deadlines, _ = await _run_direct_call(monkeypatch, web_flash_card, FLAT_600)

    assert deadlines == [600.0 + GRACE]


@pytest.mark.asyncio
async def test_direct_call_is_killed_at_the_declared_deadline_not_the_default(
    monkeypatch: pytest.MonkeyPatch, web_flash_card: ToolCard
) -> None:
    """Through the real cancel scope: a 1s nested declaration kills a slow call.

    ``anyio.fail_after`` and the ``TimeoutError`` handling stay real; only the
    tool invocation is replaced by a sleeper. The default (patched to 5s so a
    regression fails fast instead of hanging) must NOT be what kills the
    call, which proves the declared value drives the outer scope.
    """
    apply_web_flash_deadline_patch()
    import anyio

    async def slow_invoke_with_context(tool: Any, tool_args: Any, **kwargs: Any) -> Any:
        await anyio.sleep(3600)

    monkeypatch.setattr(am_mod, "invoke_with_context", slow_invoke_with_context)
    # Another patch (common/mcp_call_timeout_patch) may have replaced
    # ``am_mod.anyio`` with a proxy whose fail_after enforces the deadline
    # inside the invoke wrapper instead of via a cancel scope. This test
    # replaces that wrapper with a sleeper, so it must run against the real
    # cancel scope whatever earlier tests left behind in the process.
    monkeypatch.setattr(am_mod, "anyio", anyio)
    monkeypatch.setattr(
        Runner.resource_mgr,
        "get_tool",
        lambda **kwargs: SimpleNamespace(card=web_flash_card),
    )
    manager = _direct_call_manager(web_flash_card)
    tool_call = SimpleNamespace(
        id="call-2",
        name="web_flash",
        arguments={"fetch": {"url": ["https://x/"], "timeout_seconds": 1}},
    )
    # Shrink only the settle grace so the test finishes quickly; the declared
    # value still flows through the real resolver and the real cancel scope.
    monkeypatch.setattr(am_mod, "TOOL_CALL_TIMEOUT_SETTLE_GRACE_S", 0.0)
    monkeypatch.setattr(am_mod, "DEFAULT_TOOL_CALL_TIMEOUT", 5.0)

    with pytest.raises(Exception) as excinfo:
        await manager._execute_single_tool_call(tool_call, session=None)

    text = str(excinfo.value)
    assert "timed out after 1.0s" in text
    assert "derived from the declared 1s" in text
    assert "declared no timeout" not in text


def test_other_tools_keep_their_deadline_through_the_patched_resolver() -> None:
    apply_web_flash_deadline_patch()
    bash_card = ToolCard(id="bash", name="bash", input_params={"type": "object"})

    # a nested dict that merely *contains* a timeout key is not a declaration
    assert _resolver()({"env": {"timeout": 600}}, "bash") is None
    assert _resolver()({"timeout": 420}, "bash") == 420.0
    assert (
        AbilityManager._resolve_call_timeout_for_args(bash_card, {"timeout": 420})
        == 420.0 + GRACE
    )


def test_card_level_budget_still_wins_over_nested_declaration() -> None:
    apply_web_flash_deadline_patch()
    card = ToolCard(
        id="web_flash_c",
        name="web_flash",
        input_params={"type": "object"},
        properties={"resilience": {"timeout_s": 120}},
    )

    assert AbilityManager._resolve_call_timeout_for_args(card, NESTED_600) == 120.0


def test_timeout_key_table_matches_agent_core_order() -> None:
    assert TIMEOUT_ARG_KEYS == (
        "timeout_ms",
        "timeoutMs",
        "timeout_seconds",
        "timeout_sec",
        "timeout",
    )
    # ... which must itself stay identical to agent-core's tables, in order.
    assert TIMEOUT_ARG_KEYS == (
        am_mod._TIMEOUT_ARG_KEYS_MS + am_mod._TIMEOUT_ARG_KEYS_SECONDS
    )


# ── wiring: the adapter constructor must install the patch ──────────────────


def test_adapter_init_applies_the_deadline_patch(monkeypatch: pytest.MonkeyPatch) -> None:
    """Constructing ``JiuWenSwarmDeepAdapter`` must install the deadline patch.

    Every other test calls ``apply_web_flash_deadline_patch`` directly, so none
    of them can notice the ``__init__`` wiring line being dropped - which would
    silently revert nested declarations to the 300s outer deadline. Monkeypatch
    the patch module's apply function with a recorder and run the real
    constructor, so the wiring itself is pinned (same construction pattern as
    ``test_memory_init_patch.py``).
    """
    import jiuwenswarm.server.runtime.agent_adapter.interface_deep as deep_mod
    from jiuwenswarm.agents.harness.flash.tools import web_flash_deadline_patch

    calls: list[str] = []
    monkeypatch.setattr(
        web_flash_deadline_patch,
        "apply_web_flash_deadline_patch",
        lambda: calls.append("web_flash_deadline"),
    )
    # Same isolation as the memory-init construction tests: stub the other
    # process patches and heavy dependencies, let only the wiring line run.
    monkeypatch.setattr(deep_mod, "is_enterprise", lambda: False)
    monkeypatch.setattr(deep_mod, "ensure_mcp_transport_patches", lambda: None)
    monkeypatch.setattr(
        deep_mod, "apply_deepagent_task_plan_binding_patch", lambda: None
    )
    monkeypatch.setattr(deep_mod, "apply_memory_init_patch", lambda: None)
    monkeypatch.setattr(deep_mod, "apply_context_read_patch", lambda: None)
    monkeypatch.setattr(deep_mod, "get_agent_workspace_dir", lambda: "/tmp/ws")
    monkeypatch.setattr(
        deep_mod, "collapse_nested_agent_workspace_dir", lambda path: path
    )

    adapter = deep_mod.JiuWenSwarmDeepAdapter.__new__(deep_mod.JiuWenSwarmDeepAdapter)
    deep_mod.JiuWenSwarmDeepAdapter.__init__(adapter)

    assert calls == ["web_flash_deadline"]
