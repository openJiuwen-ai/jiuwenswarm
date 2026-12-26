# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for extension_config util, inject path, and debug rail (read-only)."""

from __future__ import annotations

import logging
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Iterator

import pytest

from jiuwenswarm.agents.harness.common.rails.extension_config_debug_rail import (
    ExtensionConfigDebugRail,
)
from jiuwenswarm.agents.harness.common.rails.extension_config_util import (
    apply_enterprise_snapshot_to_inputs,
    filter_agent_extension_config,
    get_extension_config_from_ctx,
    is_extension_config_debug_rail_enabled,
    summarize_extension_config_for_log,
    write_extension_config_into_inputs,
)
from jiuwenswarm.common.edition import is_enterprise

_DEBUG_RAIL_LOGGER = "jiuwenswarm.agents.harness.common.rails.extension_config_debug_rail"


@contextmanager
def _capture_debug_rail_logs(
    caplog: pytest.LogCaptureFixture,
    level: int,
) -> Iterator[None]:
    """Attach caplog to the rail logger.

    ``jiuwenswarm`` root sets ``propagate=False``, so pytest's default root
    handler never sees these records unless we hang ``caplog.handler`` on the
    named logger (same pattern as gateway agent_client tests).
    """
    target = logging.getLogger(_DEBUG_RAIL_LOGGER)
    target.addHandler(caplog.handler)
    caplog.set_level(level, logger=_DEBUG_RAIL_LOGGER)
    try:
        yield
    finally:
        target.removeHandler(caplog.handler)


def test_filter_keeps_enabled_regardless_of_component() -> None:
    records = [
        {"template_id": "a", "component": "agent_server", "enabled": True},
        {"template_id": "b", "component": "gateway", "enabled": True},
        {"template_id": "c", "component": "agent_server", "enabled": False},
        {"template_id": "d", "enabled": True},  # missing component -> keep
        "not-a-dict",
    ]
    filtered = filter_agent_extension_config(records)
    assert [r["template_id"] for r in filtered] == ["a", "b", "d"]


def test_filter_empty_input() -> None:
    assert filter_agent_extension_config(None) == []
    assert filter_agent_extension_config([]) == []


def test_get_extension_config_from_run_context_extra() -> None:
    payload = [{"template_id": "tpl-1", "template_name": "demo"}]
    ctx = SimpleNamespace(
        inputs=SimpleNamespace(
            run_context=SimpleNamespace(extra={"extension_config": payload})
        )
    )
    assert get_extension_config_from_ctx(ctx) == payload


def test_get_extension_config_from_ctx_extra_run_context() -> None:
    """ReActAgent bridges run_context onto ctx.extra, not ctx.inputs."""
    payload = [{"template_id": "tpl-react", "template_name": "bridged"}]
    ctx = SimpleNamespace(
        inputs=SimpleNamespace(run_context=None, query="hi"),
        extra={
            "run_context": SimpleNamespace(extra={"extension_config": payload}),
        },
    )
    assert get_extension_config_from_ctx(ctx) == payload


def test_get_extension_config_from_dict_run_context() -> None:
    """Bridged run_context may be a mapping, matching session_input.py."""
    payload = [{"template_id": "tpl-dict", "template_name": "mapping"}]
    ctx = SimpleNamespace(
        inputs=SimpleNamespace(run_context=None, query="hi"),
        extra={"run_context": {"extra": {"extension_config": payload}}},
    )
    assert get_extension_config_from_ctx(ctx) == payload


def test_get_extension_config_from_dict_inputs() -> None:
    payload = [{"template_id": "tpl-2"}]
    ctx = SimpleNamespace(inputs={"extension_config": payload})
    assert get_extension_config_from_ctx(ctx) == payload


def test_get_extension_config_missing() -> None:
    assert get_extension_config_from_ctx(SimpleNamespace(inputs=None)) is None
    assert get_extension_config_from_ctx(SimpleNamespace(inputs={})) is None
    assert (
        get_extension_config_from_ctx(
            SimpleNamespace(
                inputs=SimpleNamespace(run_context=None),
                extra={"run_context": SimpleNamespace(extra={})},
            )
        )
        is None
    )


def test_summarize_extension_config_redacts_hook_config() -> None:
    records = [
        {
            "template_id": "tpl-1",
            "template_name": "限制工具调用",
            "component": "agent_server",
            "hook_type": "pre_request",
            "enabled": True,
            "hook_config": {
                "handler": "hooks.limit_tools",
                "params": {"token": "secret", "allowed_tools": ["bash"]},
            },
        }
    ]
    summary = summarize_extension_config_for_log(records)
    assert summary == [
        {
            "template_id": "tpl-1",
            "template_name": "限制工具调用",
            "component": "agent_server",
            "hook_type": "pre_request",
            "enabled": True,
        }
    ]
    assert "hook_config" not in summary[0]
    assert "secret" not in str(summary)


def test_write_injects_filtered_config_into_run_context_extra() -> None:
    inputs: dict = {}
    written = write_extension_config_into_inputs(
        inputs,
        [
            {"template_id": "a", "component": "agent_server", "enabled": True},
            {"template_id": "b", "component": "gateway", "enabled": True},
            {"template_id": "c", "component": "agent_server", "enabled": False},
        ],
    )
    assert written is not None
    assert [r["template_id"] for r in written] == ["a", "b"]
    assert inputs["extension_config"] == written
    assert inputs["run"]["context"]["extra"]["extension_config"] == written


def test_write_prefers_enterprise_snapshot_over_existing() -> None:
    """企业快照优先于 inputs 上已有的 extension_config。"""
    inputs: dict = {
        "extension_config": [
            {"template_id": "client", "enabled": True},
        ],
    }
    written = write_extension_config_into_inputs(
        inputs,
        [{"template_id": "snap", "enabled": True}],
    )
    assert written is not None
    assert [r["template_id"] for r in written] == ["snap"]
    assert inputs["extension_config"] == written
    assert inputs["run"]["context"]["extra"]["extension_config"] == written


def test_write_aligns_run_extra_when_top_level_already_set() -> None:
    """顶层已有 extension_config 时仍过滤并写入 run.context.extra（修复早退）。"""
    inputs: dict = {
        "extension_config": [
            {
                "template_id": "a",
                "component": "agent_server",
                "enabled": True,
                "hook_config": {"params": {"token": "secret"}},
            },
            {"template_id": "g", "component": "gateway", "enabled": True},
        ],
        "run": {"context": {"extra": {"cron": {"id": "1"}}}},
    }
    written = write_extension_config_into_inputs(inputs, None)
    assert written is not None
    assert [r["template_id"] for r in written] == ["a", "g"]
    extra = inputs["run"]["context"]["extra"]
    assert extra["extension_config"] == written
    # 不覆盖已有 extra 其它字段
    assert extra["cron"] == {"id": "1"}


def test_write_keeps_enabled_gateway_component() -> None:
    inputs: dict = {}
    written = write_extension_config_into_inputs(
        inputs,
        [{"template_id": "g", "component": "gateway", "enabled": True}],
    )
    assert written is not None
    assert [r["template_id"] for r in written] == ["g"]
    assert inputs["extension_config"] == written
    assert inputs["run"]["context"]["extra"]["extension_config"] == written


def test_write_noop_when_only_disabled_and_no_existing() -> None:
    inputs: dict = {}
    written = write_extension_config_into_inputs(
        inputs,
        [{"template_id": "d", "component": "agent_server", "enabled": False}],
    )
    assert written is None
    assert "extension_config" not in inputs


def test_debug_rail_env_gate_default_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENT_EXTENSION_CONFIG_DEBUG_RAIL", raising=False)
    assert is_extension_config_debug_rail_enabled() is False


def test_debug_rail_env_gate_accepts_truthy(monkeypatch: pytest.MonkeyPatch) -> None:
    for value in ("1", "true", "YES", "on"):
        monkeypatch.setenv("AGENT_EXTENSION_CONFIG_DEBUG_RAIL", value)
        assert is_extension_config_debug_rail_enabled() is True


@pytest.mark.asyncio
async def test_debug_rail_reads_from_run_context(caplog: pytest.LogCaptureFixture) -> None:
    payload = [
        {
            "template_id": "tpl-1",
            "template_name": "限制工具调用",
            "component": "agent_server",
        }
    ]
    ctx = SimpleNamespace(
        inputs=SimpleNamespace(
            run_context=SimpleNamespace(extra={"extension_config": payload})
        )
    )
    rail = ExtensionConfigDebugRail()
    with _capture_debug_rail_logs(caplog, logging.INFO):
        await rail.before_invoke(ctx)
    assert "extension_config present" in caplog.text
    assert "限制工具调用" in caplog.text


@pytest.mark.asyncio
async def test_debug_rail_missing_logs_at_debug(caplog: pytest.LogCaptureFixture) -> None:
    ctx = SimpleNamespace(inputs=SimpleNamespace(run_context=SimpleNamespace(extra={})))
    rail = ExtensionConfigDebugRail()
    with _capture_debug_rail_logs(caplog, logging.DEBUG):
        await rail.before_invoke(ctx)
    assert "no extension_config found" in caplog.text


@pytest.mark.asyncio
async def test_debug_rail_tool_call_logs_redacted_summary(
    caplog: pytest.LogCaptureFixture,
) -> None:
    payload = [
        {
            "template_id": "tpl-1",
            "template_name": "限制工具调用",
            "component": "agent_server",
            "hook_type": "pre_request",
            "hook_config": {"params": {"token": "super-secret"}},
        }
    ]
    ctx = SimpleNamespace(
        inputs=SimpleNamespace(
            run_context=SimpleNamespace(extra={"extension_config": payload})
        )
    )
    rail = ExtensionConfigDebugRail()
    with _capture_debug_rail_logs(caplog, logging.INFO):
        await rail.before_tool_call(ctx)
    assert "summary=" in caplog.text
    assert "限制工具调用" in caplog.text
    assert "super-secret" not in caplog.text
    assert "hook_config" not in caplog.text


def test_apply_snapshot_ignores_request_copy() -> None:
    inputs: dict = {
        "extension_config": [
            {
                "template_id": "client",
                "enabled": True,
                "hook_config": {"params": {"token": "client-secret"}},
            }
        ],
        "run": {
            "context": {
                "extra": {
                    "extension_config": [{"template_id": "client-extra", "enabled": True}]
                }
            }
        },
    }
    written = apply_enterprise_snapshot_to_inputs(
        inputs,
        [
            {"template_id": "snap", "enabled": True},
            {"template_id": "off", "enabled": False},
        ],
    )
    assert written is not None
    assert [r["template_id"] for r in written] == ["snap"]
    assert inputs["extension_config"] == written
    assert inputs["run"]["context"]["extra"]["extension_config"] == written
    assert "client-secret" not in str(inputs)


def test_apply_snapshot_clears_request_copy_when_empty() -> None:
    inputs: dict = {
        "extension_config": [{"template_id": "client", "enabled": True}],
        "run": {
            "context": {
                "extra": {"cron": {"id": "1"}, "extension_config": [{"template_id": "x"}]}
            }
        },
    }
    written = apply_enterprise_snapshot_to_inputs(inputs, [])
    assert written is None
    assert "extension_config" not in inputs
    extra = inputs["run"]["context"]["extra"]
    assert extra["cron"] == {"id": "1"}
    assert "extension_config" not in extra


def test_personal_edition_flag_default_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    assert is_enterprise() is False
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    assert is_enterprise() is True
