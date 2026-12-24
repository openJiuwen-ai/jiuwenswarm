# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""In-process asyncio-driven V8 runtime wrapping ``jiuwenswarm_ptc_v8`` (PyO3 + rusty_v8).

Invariants upheld:
- INV-01: ``jiuwenswarm_ptc_v8`` is imported lazily on the first ``create_session()``
  call only; non-PTC flows never import it or initialize the V8 platform.
- INV-02: Each ``Script Run`` gets a brand-new ``InProcessV8Session`` and
  single-use ``v8::OwnedIsolate`` destroyed deterministically in ``close()``.
- INV-06: Main ``asyncio`` event loop is never blocked; all pre-registered Python
  async handlers run as standard ``asyncio.Task`` instances on the host loop;
  ``close()`` joins the V8 thread via ``asyncio.to_thread`` and clears all
  callback references.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from pathlib import Path
from typing import Any

from jiuwenswarm.agents.harness.ptc.config import (
    PTC_NATIVE_RUNTIME_UNAVAILABLE,
    PTC_NATIVE_UNAVAILABLE_MESSAGE,
)
from jiuwenswarm.common.ptc_native import NativePreparationError, load_native_module, prepare_native
from jiuwenswarm.agents.harness.ptc.runtime.base import (
    ConsoleSink,
    PTCProgramStore,
    PTCStoreError,
    PTCStoreErrorCode,
    PTCSubCallError,
    PTCSubCallInvoker,
    ScriptErrorInfo,
    ScriptExecutionOutcome,
    ScriptExecutionRequest,
    SessionMetrics,
    ToolCallErrorCode,
    YieldCallback,
)

logger = logging.getLogger(__name__)


class PTCNativeRuntimeUnavailableError(RuntimeError):
    """Raised when ``jiuwenswarm_ptc_v8`` native extension is absent in this environment."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.code = PTC_NATIVE_RUNTIME_UNAVAILABLE


class InProcessV8Runtime:
    """Process-level singleton factory lazily loading ``jiuwenswarm_ptc_v8``."""

    def __init__(self, *, native_module: Any = None) -> None:
        self._native_mod: Any = native_module
        self._init_lock = threading.Lock()
        self._platform_initialized = False
        self._component_path: Path | None = None

    async def prepare(self) -> None:
        """Prepare the packaged runtime without importing native code."""
        if self._native_mod is not None:
            return
        try:
            self._component_path = await prepare_native()
        except NativePreparationError as exc:
            logger.warning("[PTC] native component preparation failed", exc_info=True)
            raise PTCNativeRuntimeUnavailableError(PTC_NATIVE_UNAVAILABLE_MESSAGE) from exc

    def _ensure_native_module(self) -> Any:
        if self._native_mod is not None and self._platform_initialized:
            return self._native_mod
        with self._init_lock:
            if self._native_mod is None:
                try:
                    self._native_mod = load_native_module(self._component_path)
                except (ImportError, OSError, NativePreparationError) as exc:
                    logger.warning("[PTC] native component load failed", exc_info=True)
                    raise PTCNativeRuntimeUnavailableError(PTC_NATIVE_UNAVAILABLE_MESSAGE) from exc
            if not self._platform_initialized:
                init_fn = getattr(self._native_mod, "init_v8_platform", None)
                if callable(init_fn):
                    init_fn()
                self._platform_initialized = True
            return self._native_mod

    def create_session(
        self,
        *,
        memory_limit_mb: int = 256,
        oom_headroom_mb: int = 16,
        max_tool_result_bytes: int = 4_194_304,
    ) -> "InProcessV8Session":
        native_mod = self._ensure_native_module()
        return InProcessV8Session(
            native_mod,
            memory_limit_mb=memory_limit_mb,
            oom_headroom_mb=oom_headroom_mb,
            max_tool_result_bytes=max_tool_result_bytes,
        )


class InProcessV8Session:
    """Single-run asyncio coroutine driver owning one ``NativeV8Session``."""

    def __init__(
        self,
        native_mod: Any,
        *,
        memory_limit_mb: int = 256,
        oom_headroom_mb: int = 16,
        max_tool_result_bytes: int = 4_194_304,
    ) -> None:
        self._native_mod = native_mod
        self._memory_limit_mb = memory_limit_mb
        self._oom_headroom_mb = oom_headroom_mb
        self._max_tool_result_bytes = max_tool_result_bytes
        self._native: Any | None = None
        self._bridge: PTCSubCallInvoker | None = None
        self._console_sink: ConsoleSink | None = None
        self._yield_cb: YieldCallback | None = None
        self._store: PTCProgramStore | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._done_future: asyncio.Future[ScriptExecutionOutcome] | None = None
        self._in_flight_tasks: dict[str, asyncio.Task[None]] = {}
        self._closed = False
        self._terminating = False
        self._last_metrics = SessionMetrics()

    async def start(
        self,
        request: ScriptExecutionRequest,
        bridge: PTCSubCallInvoker,
        *,
        console_sink: ConsoleSink | None = None,
        yield_cb: YieldCallback | None = None,
        store: PTCProgramStore | None = None,
    ) -> ScriptExecutionOutcome:
        loop = asyncio.get_running_loop()
        self._loop = loop
        self._bridge = bridge
        self._console_sink = console_sink
        self._yield_cb = yield_cb
        self._store = store if request.store_enabled else None
        self._max_tool_result_bytes = request.max_tool_result_bytes
        self._done_future = loop.create_future()

        mem_mb = request.memory_limit_mb or self._memory_limit_mb
        headroom_mb = request.oom_headroom_mb or self._oom_headroom_mb
        native = self._native_mod.NativeV8Session(
            memory_limit_mb=mem_mb,
            oom_headroom_mb=headroom_mb,
            max_array_buffer_bytes=mem_mb * 1024 * 1024,
        )
        self._native = native

        native.register_tool_dispatcher(list(request.tool_names), self._on_tool_invoke)
        native.register_console_handler(self._on_console_output)
        native.register_yield_handler(self._on_yield_control)
        if self._store is not None:
            native.register_store_handlers(
                self._on_store_write,
                self._on_store_load,
                request.store_max_key_length,
                request.store_max_value_bytes,
            )

        all_tools_json = json.dumps(list(request.all_tools), ensure_ascii=False)
        native.start(
            loop,
            request.code,
            all_tools_json,
            self._on_native_done,
        )

        try:
            return await self._done_future
        except asyncio.CancelledError:
            await self.terminate("cancelled")
            raise
        finally:
            await self._cancel_in_flight_tasks()

    def _on_tool_invoke(self, call_id: str, tool_name: str, arguments_json: str) -> None:
        """Runs on the host asyncio event loop via ``call_soon_threadsafe``."""
        if self._terminating or self._closed or self._loop is None:
            return
        task = self._loop.create_task(
            self._invoke_and_deliver(call_id, tool_name, arguments_json),
            name=f"ptc-subcall-{call_id}",
        )
        self._in_flight_tasks[call_id] = task
        task.add_done_callback(lambda _t, cid=call_id: self._in_flight_tasks.pop(cid, None))

    def _on_store_write(
        self,
        call_id: str,
        key: str,
        value_json: str,
        desc: str | None,
    ) -> None:
        if self._terminating or self._closed:
            return
        if self._loop is None or self._store is None:
            return
        task = self._loop.create_task(
            self._store_write_and_deliver(call_id, key, value_json, desc),
            name=f"ptc-store-write-{call_id}",
        )
        self._in_flight_tasks[call_id] = task
        task.add_done_callback(lambda _t, cid=call_id: self._in_flight_tasks.pop(cid, None))

    def _on_store_load(self, call_id: str, key: str) -> None:
        if self._terminating or self._closed:
            return
        if self._loop is None or self._store is None:
            return
        task = self._loop.create_task(
            self._store_load_and_deliver(call_id, key),
            name=f"ptc-store-load-{call_id}",
        )
        self._in_flight_tasks[call_id] = task
        task.add_done_callback(lambda _t, cid=call_id: self._in_flight_tasks.pop(cid, None))

    async def _store_write_and_deliver(
        self,
        call_id: str,
        key: str,
        value_json: str,
        desc: str | None,
    ) -> None:
        native = self._native
        store = self._store
        if native is None or store is None or self._closed:
            return
        try:
            await store.stage(key, value_json, desc)
        except asyncio.CancelledError:
            self._safe_deliver_store(
                native,
                call_id,
                error_code=PTCStoreErrorCode.CANCELLED.value,
                error_name="Error",
                error_message="PTC store write cancelled",
            )
            raise
        except PTCStoreError as exc:
            self._safe_deliver_store(
                native,
                call_id,
                error_code=exc.code.value,
                error_name=exc.error_name,
                error_message=str(exc),
            )
        except Exception as exc:  # noqa: BLE001
            self._safe_deliver_store(
                native,
                call_id,
                error_code=PTCStoreErrorCode.STORAGE_FAILED.value,
                error_name="Error",
                error_message=str(exc),
            )
        else:
            self._safe_deliver_store(native, call_id)

    async def _store_load_and_deliver(self, call_id: str, key: str) -> None:
        native = self._native
        store = self._store
        if native is None or store is None or self._closed:
            return
        try:
            found, value_json = await store.read(key)
        except asyncio.CancelledError:
            self._safe_deliver_store(
                native,
                call_id,
                error_code=PTCStoreErrorCode.CANCELLED.value,
                error_name="Error",
                error_message="PTC store load cancelled",
            )
            raise
        except PTCStoreError as exc:
            self._safe_deliver_store(
                native,
                call_id,
                error_code=exc.code.value,
                error_name=exc.error_name,
                error_message=str(exc),
            )
        except Exception as exc:  # noqa: BLE001
            self._safe_deliver_store(
                native,
                call_id,
                error_code=PTCStoreErrorCode.STORAGE_FAILED.value,
                error_name="Error",
                error_message=str(exc),
            )
        else:
            self._safe_deliver_store(native, call_id, found=found, value_json=value_json)

    async def _invoke_and_deliver(
        self,
        call_id: str,
        tool_name: str,
        arguments_json: str,
    ) -> None:
        native = self._native
        bridge = self._bridge
        if native is None or bridge is None or self._closed:
            return

        try:
            args = json.loads(arguments_json) if arguments_json else {}
            if not isinstance(args, dict):
                raise PTCSubCallError(
                    "Tool arguments must be a JSON object",
                    code=ToolCallErrorCode.INVALID_ARGUMENTS,
                    tool_name=tool_name,
                )
        except PTCSubCallError as exc:
            self._safe_deliver(native, call_id, False, None, exc.to_payload())
            return
        except Exception as exc:  # noqa: BLE001
            self._safe_deliver(
                native,
                call_id,
                False,
                None,
                PTCSubCallError(
                    f"Invalid tool arguments JSON: {exc}",
                    code=ToolCallErrorCode.INVALID_ARGUMENTS,
                    tool_name=tool_name,
                ).to_payload(),
            )
            return

        try:
            result = await bridge.invoke_tool(tool_name, args, call_id=call_id)
        except asyncio.CancelledError:
            self._safe_deliver(
                native,
                call_id,
                False,
                None,
                PTCSubCallError(
                    "Sub-call cancelled",
                    code=ToolCallErrorCode.CANCELLED,
                    tool_name=tool_name,
                ).to_payload(),
            )
            raise
        except PTCSubCallError as exc:
            self._safe_deliver(native, call_id, False, None, exc.to_payload())
            return
        except Exception as exc:  # noqa: BLE001
            self._safe_deliver(
                native,
                call_id,
                False,
                None,
                PTCSubCallError(
                    str(exc) or type(exc).__name__,
                    code=ToolCallErrorCode.TOOL_EXECUTION_ERROR,
                    tool_name=tool_name,
                ).to_payload(),
            )
            return

        # Defense Layer 3: enforce single tool result UTF-8 byte ceiling (default 4 MB).
        try:
            result_json = json.dumps(result, ensure_ascii=False, default=str)
        except Exception as exc:  # noqa: BLE001
            self._safe_deliver(
                native,
                call_id,
                False,
                None,
                PTCSubCallError(
                    f"Tool result is not JSON serializable: {exc}",
                    code=ToolCallErrorCode.TOOL_EXECUTION_ERROR,
                    tool_name=tool_name,
                ).to_payload(),
            )
            return

        encoded_size = len(result_json.encode("utf-8"))
        if encoded_size > self._max_tool_result_bytes:
            limit_mb = self._max_tool_result_bytes / (1024 * 1024)
            self._safe_deliver(
                native,
                call_id,
                False,
                None,
                PTCSubCallError(
                    f"Tool result exceeds {limit_mb:.1f}MB limit "
                    f"({encoded_size} bytes > {self._max_tool_result_bytes} bytes). "
                    "Paginate or filter before returning.",
                    code=ToolCallErrorCode.TOOL_EXECUTION_ERROR,
                    tool_name=tool_name,
                ).to_payload(),
            )
            return

        self._safe_deliver(native, call_id, True, result_json, None)

    def _safe_deliver(
        self,
        native: Any,
        call_id: str,
        ok: bool,
        result_json: str | None,
        error: dict[str, Any] | None,
    ) -> None:
        if self._closed:
            return
        try:
            native.deliver_tool_result(call_id, ok, result_json, error)
        except Exception:  # noqa: BLE001 - late delivery race after close is harmless
            logger.debug("[PTC] ignored late deliver_tool_result for call_id=%s", call_id)

    def _safe_deliver_store(
        self,
        native: Any,
        call_id: str,
        *,
        found: bool = False,
        value_json: str | None = None,
        error_code: str | None = None,
        error_name: str | None = None,
        error_message: str | None = None,
    ) -> None:
        if self._closed:
            return
        try:
            native.deliver_store_result(
                call_id,
                error_code is None,
                found,
                value_json,
                error_code,
                error_name,
                error_message,
            )
        except Exception:  # noqa: BLE001
            logger.debug("[PTC] ignored late deliver_store_result for call_id=%s", call_id)

    def _on_console_output(self, stream: str, text: str) -> None:
        if self._console_sink is not None and not self._closed:
            try:
                self._console_sink(stream, text)
            except Exception:  # noqa: BLE001
                logger.warning("[PTC] console_sink raised", exc_info=True)

    def _on_yield_control(self, seq: int) -> None:
        if self._yield_cb is not None and not self._closed:
            try:
                self._yield_cb(seq)
            except Exception:  # noqa: BLE001
                logger.warning("[PTC] yield_cb raised", exc_info=True)

    def _on_native_done(self, native_outcome: Any) -> None:
        metrics = SessionMetrics(
            v8_init_ms=float(getattr(native_outcome, "v8_init_ms", 0.0) or 0.0),
            v8_heap_peak_bytes=int(getattr(native_outcome, "v8_heap_peak_bytes", 0) or 0),
            oom_terminated=bool(getattr(native_outcome, "oom_terminated", False)),
        )
        self._last_metrics = metrics

        has_return = False
        return_value: Any = None
        raw_ret = getattr(native_outcome, "return_value_json", None)
        if raw_ret is not None:
            has_return = True
            try:
                return_value = json.loads(raw_ret)
            except Exception:  # noqa: BLE001
                return_value = raw_ret

        error_info: ScriptErrorInfo | None = None
        if not bool(getattr(native_outcome, "ok", False)):
            error_info = ScriptErrorInfo(
                name=str(getattr(native_outcome, "error_name", None) or "Error"),
                message=str(getattr(native_outcome, "error_message", None) or "Script failed"),
                stack=getattr(native_outcome, "error_stack", None),
            )

        outcome = ScriptExecutionOutcome(
            ok=bool(getattr(native_outcome, "ok", False)),
            return_value=return_value,
            has_return_value=has_return,
            error=error_info,
            oom_terminated=metrics.oom_terminated,
            unawaited_store_ops=bool(getattr(native_outcome, "unawaited_store_ops", False)),
            metrics=metrics,
        )
        if self._done_future is not None and not self._done_future.done():
            self._done_future.set_result(outcome)

    async def _cancel_in_flight_tasks(self) -> None:
        tasks = list(self._in_flight_tasks.values())
        self._in_flight_tasks.clear()
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def terminate(self, reason: str, grace_ms: int = 500) -> None:
        self._terminating = True
        native = self._native
        if native is not None:
            try:
                native.terminate(reason)
            except Exception:  # noqa: BLE001
                logger.debug("[PTC] native.terminate failed", exc_info=True)
        await self._cancel_in_flight_tasks()

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._terminating = True
        await self._cancel_in_flight_tasks()
        native = self._native
        self._native = None
        if native is not None:
            try:
                raw_metrics = native.metrics()
                if isinstance(raw_metrics, dict):
                    self._last_metrics = SessionMetrics(
                        v8_init_ms=float(raw_metrics.get("v8_init_ms", self._last_metrics.v8_init_ms)),
                        v8_heap_peak_bytes=max(
                            self._last_metrics.v8_heap_peak_bytes,
                            int(raw_metrics.get("v8_heap_peak_bytes", 0)),
                        ),
                        oom_terminated=bool(
                            raw_metrics.get("oom_terminated", self._last_metrics.oom_terminated)
                        ),
                    )
            except Exception:  # noqa: BLE001
                pass
            await asyncio.to_thread(native.close)
        self._bridge = None
        self._console_sink = None
        self._yield_cb = None
        self._store = None
        self._loop = None

    def metrics(self) -> SessionMetrics:
        native = self._native
        if native is not None and not self._closed:
            try:
                raw = native.metrics()
                if isinstance(raw, dict):
                    return SessionMetrics(
                        v8_init_ms=float(raw.get("v8_init_ms", 0.0)),
                        v8_heap_peak_bytes=int(raw.get("v8_heap_peak_bytes", 0)),
                        oom_terminated=bool(raw.get("oom_terminated", False)),
                    )
            except Exception:  # noqa: BLE001
                pass
        return self._last_metrics


__all__ = [
    "InProcessV8Runtime",
    "InProcessV8Session",
]
