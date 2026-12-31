# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for the json_repair safety guard (GHSA-xf7x-x43h-rpqh)."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from jiuwenswarm.common import safe_json_repair
from jiuwenswarm.common.safe_json_repair import (
    DEFAULT_MAX_CHARS,
    DEFAULT_TIMEOUT_SECONDS,
    MAX_CHARS_ENV,
    MAX_CONCURRENT_REPAIRS,
    TIMEOUT_ENV,
    safe_repair_json,
    safe_repair_loads,
)


def _clear_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(MAX_CHARS_ENV, raising=False)
    monkeypatch.delenv(TIMEOUT_ENV, raising=False)


def test_safe_repair_loads_keeps_normal_repair_behavior(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_env(monkeypatch)

    assert safe_repair_loads('{"a": 1}') == {"a": 1}
    assert safe_repair_loads('{"a": 1,}') == {"a": 1}
    assert safe_repair_loads('{"a": "unterminated}') == {"a": "unterminated"}


def test_safe_repair_json_keeps_normal_repair_behavior(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_env(monkeypatch)

    repaired_text = safe_repair_json('{"a": 1,}', return_objects=False)
    assert isinstance(repaired_text, str)
    assert json.loads(repaired_text) == {"a": 1}

    repaired_obj = safe_repair_json('{"a": 1,}', return_objects=True)
    assert repaired_obj == {"a": 1}


def test_oversized_input_skips_json_repair_and_returns_failure(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _clear_env(monkeypatch)
    payload = "{" + ("x" * (DEFAULT_MAX_CHARS + 10))
    # 预热日志：pytest live-log 首条记录有一次性 I/O 开销，不计入保护耗时
    logging.getLogger(safe_json_repair.__name__).warning("warmup")
    caplog.clear()

    with patch("json_repair.loads") as mocked_loads:
        started = time.perf_counter()
        result = safe_repair_loads(payload)
        elapsed = time.perf_counter() - started

    mocked_loads.assert_not_called()
    assert result is None
    assert elapsed < 0.5, f"oversized input took {elapsed:.3f}s; expected cheap reject"
    assert any("exceeds max_chars" in record.getMessage() for record in caplog.records)


def test_oversized_repair_json_returns_failure_sentinels(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_env(monkeypatch)
    payload = "{" + ("x" * 128)

    with patch("json_repair.repair_json") as mocked_repair:
        assert safe_repair_json(payload, return_objects=True, max_chars=64) is None
        assert safe_repair_json(payload, return_objects=False, max_chars=64) == ""

    mocked_repair.assert_not_called()


def test_boundary_input_at_limit_is_repaired(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_env(monkeypatch)
    at_limit = '{"a":1,}'
    assert len(at_limit) == 8

    assert safe_repair_loads(at_limit, max_chars=8) == {"a": 1}
    assert safe_repair_loads(at_limit, max_chars=7) is None


def test_timeout_returns_failure_quickly(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _clear_env(monkeypatch)

    def _slow(_content):
        time.sleep(0.6)
        return {"late": True}

    fake_module = SimpleNamespace(loads=_slow, repair_json=lambda *a, **k: _slow(None))
    monkeypatch.setattr(safe_json_repair, "_load_json_repair", lambda: fake_module)

    started = time.perf_counter()
    result = safe_repair_loads("{}", timeout=0.05)
    elapsed = time.perf_counter() - started

    assert result is None
    assert elapsed < 0.4, f"timeout path took {elapsed:.3f}s; expected fail-fast"
    assert any("timeout" in record.getMessage() for record in caplog.records)


def test_repair_exception_is_swallowed_and_logged(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _clear_env(monkeypatch)

    def _boom(_content):
        raise ValueError("bad input")

    fake_module = SimpleNamespace(loads=_boom, repair_json=lambda *a, **k: _boom(None))
    monkeypatch.setattr(safe_json_repair, "_load_json_repair", lambda: fake_module)

    with caplog.at_level(logging.WARNING):
        assert safe_repair_loads("{}") is None
        assert safe_repair_json("{}", return_objects=True) is None
        assert safe_repair_json("{}", return_objects=False) == ""

    assert any("failed: ValueError" in record.getMessage() for record in caplog.records)


def test_non_string_input_returns_failure(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _clear_env(monkeypatch)
    mocked_loader = MagicMock()
    monkeypatch.setattr(safe_json_repair, "_load_json_repair", mocked_loader)

    assert safe_repair_loads(None) is None
    assert safe_repair_json(123, return_objects=False) == ""
    assert safe_repair_json(123, return_objects=True) is None

    mocked_loader.assert_not_called()
    assert any("unsupported input type" in record.getMessage() for record in caplog.records)


def test_env_overrides_limit_and_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(MAX_CHARS_ENV, "64")
    monkeypatch.setenv(TIMEOUT_ENV, "0.5")

    assert safe_json_repair._resolve_max_chars(None) == 64
    assert safe_json_repair._resolve_timeout(None) == 0.5
    assert safe_repair_loads("{" + ("x" * 128)) is None

    # 非正值 / 非法值回退默认，不允许关闭保护
    monkeypatch.setenv(MAX_CHARS_ENV, "0")
    monkeypatch.setenv(TIMEOUT_ENV, "not-a-number")
    assert safe_json_repair._resolve_max_chars(None) == DEFAULT_MAX_CHARS
    assert safe_json_repair._resolve_timeout(None) == DEFAULT_TIMEOUT_SECONDS
    assert safe_json_repair._resolve_max_chars(-1) == DEFAULT_MAX_CHARS
    assert safe_json_repair._resolve_timeout(-1) == DEFAULT_TIMEOUT_SECONDS


def test_env_huge_integer_values_do_not_raise(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_env(monkeypatch)
    huge = "9" * 400
    monkeypatch.setenv(MAX_CHARS_ENV, huge)

    # 超大整数不得因 math.isfinite(int) 转 float 溢出而抛 OverflowError
    assert safe_json_repair._resolve_max_chars(None) == int(huge)
    assert safe_repair_loads('{"a":1,}') == {"a": 1}


def test_fix_json_arguments_uses_safe_wrapper(monkeypatch: pytest.MonkeyPatch) -> None:
    from jiuwenswarm.common.utils import fix_json_arguments

    _clear_env(monkeypatch)
    assert fix_json_arguments('{"a": 1,}') == {"a": 1}

    monkeypatch.setenv(MAX_CHARS_ENV, "16")
    malformed = '{"a": "value-too-long-for-limit",}'
    with patch("json_repair.loads") as mocked_loads:
        result = fix_json_arguments(malformed)

    mocked_loads.assert_not_called()
    assert result == malformed


def test_import_safe_json_repair_is_lazy() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    code = (
        "import sys\n"
        "from jiuwenswarm.common import safe_json_repair\n"
        "assert 'json_repair' not in sys.modules, 'json_repair loaded at import time'\n"
        "assert safe_json_repair.safe_repair_loads('x' * (safe_json_repair.DEFAULT_MAX_CHARS + 1)) is None\n"
        "assert 'json_repair' not in sys.modules, 'json_repair loaded on oversized reject'\n"
    )
    env = dict(os.environ)
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = str(repo_root) + (os.pathsep + existing if existing else "")
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(repo_root),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr


def test_default_max_chars_is_256_kib_and_boundary_is_inclusive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_env(monkeypatch)
    assert DEFAULT_MAX_CHARS == 256 * 1024
    assert MAX_CONCURRENT_REPAIRS == 4

    calls: list[int] = []

    def _fake_loads(content: str) -> dict:
        calls.append(len(content))
        return {"ok": True}

    fake_module = SimpleNamespace(loads=_fake_loads, repair_json=lambda *a, **k: '{"ok":true}')
    monkeypatch.setattr(safe_json_repair, "_load_json_repair", lambda: fake_module)

    at_limit = "{" + ("x" * (DEFAULT_MAX_CHARS - 1))
    over_limit = at_limit + "x"
    assert len(at_limit) == DEFAULT_MAX_CHARS

    assert safe_repair_loads(at_limit) == {"ok": True}
    assert safe_repair_loads(over_limit) is None
    assert calls == [DEFAULT_MAX_CHARS]


@pytest.mark.parametrize("raw", ["inf", "+inf", "-inf", "Infinity", "nan", "-nan"])
def test_env_non_finite_values_fall_back_to_defaults(
    monkeypatch: pytest.MonkeyPatch,
    raw: str,
) -> None:
    monkeypatch.setenv(TIMEOUT_ENV, raw)
    monkeypatch.setenv(MAX_CHARS_ENV, raw)

    assert safe_json_repair._resolve_timeout(None) == DEFAULT_TIMEOUT_SECONDS
    assert safe_json_repair._resolve_max_chars(None) == DEFAULT_MAX_CHARS
    assert safe_json_repair._resolve_timeout(float(raw)) == DEFAULT_TIMEOUT_SECONDS


def test_semaphore_saturation_fails_fast_without_spawning_thread(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _clear_env(monkeypatch)
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(safe_json_repair, "_repair_slots", slots)
    started = threading.Event()
    release = threading.Event()

    def _blocking(_content: str) -> dict:
        started.set()
        release.wait(timeout=10)
        return {"ok": True}

    fake_module = SimpleNamespace(
        loads=_blocking,
        repair_json=lambda *a, **k: _blocking(None),
    )
    monkeypatch.setattr(safe_json_repair, "_load_json_repair", lambda: fake_module)

    first_outcome: dict[str, object] = {}

    def _first_call() -> None:
        first_outcome["value"] = safe_repair_loads("{}", timeout=10.0)

    first = threading.Thread(target=_first_call)
    first.start()
    try:
        assert started.wait(timeout=5)
        logging.getLogger(safe_json_repair.__name__).warning("warmup")
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            began = time.perf_counter()
            assert safe_repair_loads("{}") is None
            elapsed = time.perf_counter() - began
        assert elapsed < 0.5, f"busy reject took {elapsed:.3f}s; expected fail-fast"
        assert any(
            "busy: in-flight repairs reached max_concurrency=" in record.getMessage()
            for record in caplog.records
        )
    finally:
        release.set()
        first.join(timeout=5)

    assert first_outcome["value"] == {"ok": True}
    # 阻塞线程结束后槽位应被释放，后续修复恢复正常。
    assert safe_repair_loads("{}") == {"ok": True}


def test_thread_start_failure_releases_slot(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _clear_env(monkeypatch)
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(safe_json_repair, "_repair_slots", slots)

    class _FailingThread:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def start(self) -> None:
            raise RuntimeError("cannot start thread")

    monkeypatch.setattr(
        safe_json_repair,
        "threading",
        SimpleNamespace(Thread=_FailingThread),
    )
    monkeypatch.setattr(
        safe_json_repair,
        "_load_json_repair",
        lambda: SimpleNamespace(loads=lambda _content: {"ok": True}),
    )

    with caplog.at_level(logging.WARNING):
        assert safe_repair_loads("{}") is None

    assert any("failed: RuntimeError" in record.getMessage() for record in caplog.records)
    assert slots.acquire(blocking=False)
    slots.release()


def test_fix_json_arguments_logs_guard_failure_distinctly(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from jiuwenswarm.common import utils as utils_module

    _clear_env(monkeypatch)
    malformed = '{"a": "unterminated}'

    monkeypatch.setattr(utils_module, "safe_repair_loads", lambda _content: None)
    with caplog.at_level(logging.WARNING):
        assert utils_module.fix_json_arguments(malformed) == malformed
    assert any(
        "error=json_repair_failed_or_null" in record.getMessage()
        for record in caplog.records
    )
    assert not any("repaired_not_object:NoneType" in record.getMessage() for record in caplog.records)

    caplog.clear()
    monkeypatch.setattr(utils_module, "safe_repair_loads", lambda _content: ["not", "dict"])
    with caplog.at_level(logging.WARNING):
        assert utils_module.fix_json_arguments(malformed) == malformed
    assert any(
        "error=repaired_not_object:list" in record.getMessage()
        for record in caplog.records
    )
