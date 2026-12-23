"""Maintenance reuses the PCS Gateway without altering normal collection commands."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.personal_context import maintenance_control
from jiuwenswarm.server.personal_context.ws_handler import _execute


@pytest.mark.asyncio
async def test_maintenance_commands_do_not_patch_or_restart_collection() -> None:
    host = SimpleNamespace(
        get_status=AsyncMock(return_value={"collection_enabled": False}),
        get_knowledge_maintenance_status=AsyncMock(return_value={"status": "idle"}),
        start_knowledge_maintenance=AsyncMock(return_value={"status": "running"}),
        stop_knowledge_maintenance=AsyncMock(return_value={"status": "stopping"}),
        patch_runtime_config=AsyncMock(return_value={"collection_enabled": False}),
    )

    async def request(method, **params):
        return await _execute(host, SimpleNamespace(req_method=method, params=params))

    status = ReqMethod.PERSONAL_CONTEXT_RUNTIME_STATUS
    patch = ReqMethod.PERSONAL_CONTEXT_RUNTIME_PATCH_CONFIG
    assert await request(status) == {"collection_enabled": False}
    assert await request(status, maintenance_only=True) == {"status": "idle"}
    assert await request(patch, maintenance_action="start") == {"status": "running"}
    assert await request(patch, maintenance_action="stop") == {"status": "stopping"}
    with pytest.raises(ValueError, match="separate request"):
        await request(patch, maintenance_action="start", patch={"maintenance_enabled": True})
    host.patch_runtime_config.assert_not_awaited()
    configuration = {"maintenance_enabled": True}
    await request(patch, patch=configuration)
    host.patch_runtime_config.assert_awaited_once_with(configuration)
    assert maintenance_control.options({}, profile="agent") == {
        "maintenance_enabled": True, "maintenance_max_directories": 5, "maintenance_max_documents": 50,
    }
    assert maintenance_control.options(configuration, profile="rules")["maintenance_enabled"]
    assert not maintenance_control.options({}, profile="balanced")["maintenance_enabled"]
    with pytest.raises(ValueError, match="maintenance_max_documents"):
        maintenance_control.options({"maintenance_max_documents": True}, profile="agent")


@pytest.mark.asyncio
async def test_optional_scheduler_rechecks_after_failure_and_propagates_cancel():
    wake = asyncio.Event()
    calls = []

    async def check_for_work():
        calls.append(wake.is_set())
        wake.set()
        if len(calls) == 1:
            raise ValueError("optional check failed")
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await maintenance_control.supervise(
            is_enabled=lambda: len(calls) < 2, wake=wake, check_for_work=check_for_work,
        )
    assert calls == [False, False]


def test_public_maintenance_details_keep_safe_diagnostic_codes_only():
    original = {"history": [{"batches": [{"issues": [
        "candidate Context directory page capacity is exceeded C:/private/sandbox",
        "maintenance must preserve original source attribution for page.md",
        "Independent semantic review requires this batch to be corrected together.",
    ]}]}]}
    view = maintenance_control.public_status(original)
    assert view["history"][0]["batches"][0]["issues"] == ["capacity", "sources", "meaning"]
    assert "C:/private/sandbox" in original["history"][0]["batches"][0]["issues"][0]
    assert "C:/private/sandbox" not in str(view)
