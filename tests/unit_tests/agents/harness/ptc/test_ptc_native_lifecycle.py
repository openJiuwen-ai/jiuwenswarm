# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Behavior tests for native component preparation, without importing V8."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from jiuwenswarm.agents.harness.ptc import config
from jiuwenswarm.agents.harness.ptc.manager import PTCExecutionContext, PTCScriptRunManager
from jiuwenswarm.agents.harness.ptc.runtime import inprocess_v8_runtime as runtime
from jiuwenswarm.common import ptc_native


async def test_mode_readiness_only_prepares_ptc(monkeypatch, tmp_path):
    prepare = AsyncMock(return_value=tmp_path)
    monkeypatch.setattr(ptc_native, "prepare_native", prepare)

    await config.ensure_ptc_runtime_ready("agent.work.normal")
    prepare.assert_not_awaited()
    await config.ensure_ptc_runtime_ready("ptc.work.normal")
    prepare.assert_awaited_once_with()


async def test_mode_readiness_error_has_stable_localization_key(monkeypatch):
    prepare = AsyncMock(side_effect=ptc_native.NativePreparationError("internal diagnostic"))
    monkeypatch.setattr(ptc_native, "prepare_native", prepare)

    with pytest.raises(config.PTCRequestGateError) as failure:
        await config.ensure_ptc_runtime_ready("ptc.work.normal")

    assert failure.value.code == config.PTC_NATIVE_RUNTIME_UNAVAILABLE
    assert failure.value.status_code == 503
    assert failure.value.wire_fields() == {"detail_key": "chat.ptc.nativeUnavailable"}
    assert "internal diagnostic" not in str(failure.value)


async def test_native_preparation_preserves_first_execution_lazy_import(monkeypatch, tmp_path):
    prepare = AsyncMock(return_value=tmp_path)
    platform_init = Mock()
    load = Mock(return_value=SimpleNamespace(init_v8_platform=platform_init))
    monkeypatch.setattr(runtime, "prepare_native", prepare)
    monkeypatch.setattr(runtime, "load_native_module", load)

    instance = runtime.InProcessV8Runtime()
    await instance.prepare()
    load.assert_not_called()
    platform_init.assert_not_called()

    instance.create_session()
    instance.create_session()
    prepare.assert_awaited_once_with()
    load.assert_called_once_with(tmp_path)
    platform_init.assert_called_once_with()


async def test_failed_first_run_returns_native_error_without_creating_session(monkeypatch):
    prepare = AsyncMock(side_effect=ptc_native.NativePreparationError("internal diagnostic"))
    load = Mock()
    monkeypatch.setattr(runtime, "prepare_native", prepare)
    monkeypatch.setattr(runtime, "load_native_module", load)
    instance = runtime.InProcessV8Runtime()
    manager = PTCScriptRunManager(runtime=instance)
    context = PTCExecutionContext(
        session_id="ptc-preparation",
        tool_names=(),
        all_tools=(),
        executor=AsyncMock(),
        config=config.PTCConfig(enabled=True),
    )

    result = await manager.start_run(
        "ptc-preparation", code="return 1;", description="check preparation", ctx=context,
    )

    assert not result.ok
    assert result.error_code == config.PTC_NATIVE_RUNTIME_UNAVAILABLE
    assert "internal diagnostic" not in result.rendered_text
    assert manager.get_active_handler("ptc-preparation") is None
    load.assert_not_called()
