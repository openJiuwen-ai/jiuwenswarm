# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Bound Worker log buffering and keep sink IO off the business loop."""

from __future__ import annotations

import copy
import functools
import logging
import queue
import sys
import threading
from contextvars import copy_context
from logging.handlers import QueueHandler
from typing import Any


class BackgroundLogWriter:
    """A daemon sink owner with nonblocking admission and bounded shutdown."""

    def __init__(self, capacity: int = 512) -> None:
        self.queue: queue.Queue = queue.Queue(maxsize=capacity)
        self.dropped = 0
        self.sink_failures: dict[str, int] = {"emit": 0, "close": 0}
        self.diagnostic_failures = 0
        self._stopping = threading.Event()
        self._handlers: set[logging.Handler] = set()
        self._owners: dict[logging.Handler, int] = {}
        self._retired: set[logging.Handler] = set()
        self._lock = threading.Lock()
        self._thread = threading.Thread(
            target=self._run, name="worker-log-writer", daemon=True,
        )
        self._thread.start()

    def wrap(self, logger: logging.Logger) -> None:
        handlers = tuple(logger.handlers)
        if not handlers or all(isinstance(handler, _QueuedHandler) for handler in handlers):
            return
        targets = tuple(handler for handler in handlers if not isinstance(handler, _QueuedHandler))
        self._own(targets)
        proxy = _QueuedHandler(self, targets)
        proxy.setLevel(min(handler.level for handler in targets))
        logger.handlers = [handler for handler in handlers if isinstance(handler, _QueuedHandler)] + [proxy]

    def unwrap(self, logger: logging.Logger, handlers: tuple[logging.Handler, ...]) -> None:
        """Remove sink handlers from a logger that may hold them inside a queue proxy.

        A proxy that wrapped only removed handlers is dropped. One that also
        wraps other sinks is replaced by a proxy for those sinks, so they keep
        being written from the background thread.
        """
        removed = set(handlers)
        for proxy in logger.handlers[:]:
            if not isinstance(proxy, _QueuedHandler):
                if proxy in removed:
                    logger.removeHandler(proxy)
                continue
            if not any(target in removed for target in proxy.handlers):
                continue
            kept = tuple(target for target in proxy.handlers if target not in removed)
            logger.removeHandler(proxy)
            proxy.close()
            if kept:
                self._own(kept)
                replacement = _QueuedHandler(self, kept)
                replacement.setLevel(min(target.level for target in kept))
                logger.addHandler(replacement)

    def _own(self, targets: tuple[logging.Handler, ...]) -> None:
        with self._lock:
            self._handlers.update(targets)
            for handler in targets:
                self._owners[handler] = self._owners.get(handler, 0) + 1
                self._retired.discard(handler)

    def submit(self, handlers: tuple[logging.Handler, ...], record: logging.LogRecord) -> None:
        with self._lock:
            if self._stopping.is_set():
                return
            try:
                self.queue.put_nowait((handlers, record, copy_context()))
            except queue.Full:
                # Falling back to synchronous emission would recreate the stall.
                self.dropped += 1

    def retire(self, handlers: tuple[logging.Handler, ...]) -> None:
        with self._lock:
            for handler in handlers:
                owners = self._owners.get(handler, 0) - 1
                if owners > 0:
                    self._owners[handler] = owners
                else:
                    self._owners.pop(handler, None)
                    self._retired.add(handler)

    def stop(self, timeout: float = 2.0) -> bool:
        with self._lock:
            self._stopping.set()
        self._thread.join(timeout=max(0.0, timeout))
        return not self._thread.is_alive()

    def _run(self) -> None:
        reported_drops = 0
        while not self._stopping.is_set() or not self.queue.empty():
            try:
                handlers, record, context = self.queue.get(timeout=0.05)
            except queue.Empty:
                self._close_retired()
                continue
            try:
                context.run(self._emit, handlers, record)
                if self.dropped > reported_drops:
                    summary = logging.LogRecord(
                        "jiuwenswarm.server.worker.logging", logging.WARNING,
                        __file__, 0, "Worker log queue full: dropped=%s", (self.dropped,), None,
                    )
                    reported_drops = self.dropped
                    context.run(self._emit, handlers, summary)
            finally:
                self.queue.task_done()
            if self.queue.empty():
                self._close_retired()
        with self._lock:
            self._retired.update(self._handlers)
        self._close_retired()

    def _emit(self, handlers: tuple[logging.Handler, ...], record: logging.LogRecord) -> None:
        for handler in handlers:
            if record.levelno >= handler.level:
                try:
                    handler.handle(record)
                except Exception as exc:
                    self._report_sink_failure("emit", handler, exc)

    def _report_sink_failure(self, operation: str, handler: logging.Handler, exc: Exception) -> None:
        count = self.sink_failures[operation] + 1
        self.sink_failures[operation] = count
        if count != 1 and count % 100:
            return
        # The logging queue may contain the failing handler. Use only safe
        # metadata on this background thread to avoid recursion or secret leaks.
        stream = sys.stderr
        if stream is None:
            self.diagnostic_failures += 1
            return
        try:
            stream.write(
                f"[WorkerLogging] sink failure operation={operation} "
                f"handler={type(handler).__name__} error={type(exc).__name__} count={count}\n"
            )
        except Exception:
            # Keep a visible counter even when the fallback stream is broken.
            self.diagnostic_failures += 1

    def _close_retired(self) -> None:
        with self._lock:
            retired = self._retired
            self._retired = set()
            self._handlers.difference_update(retired)
        # 退役 handler 不在后台线程 close()：与启动期 uvicorn/logging 重配的
        # handler 关闭存在锁争用（NFS 上 close 慢，曾致 25s 停顿与探针超时）。
        # retired 已脱离活跃管线且逐条 flush 过，引用释放后由 GC 关闭即可。
        del retired


class _QueuedHandler(QueueHandler):
    def __init__(self, writer: BackgroundLogWriter, handlers: tuple[logging.Handler, ...]) -> None:
        super().__init__(writer.queue)
        self.writer = writer
        self.handlers = handlers
        self._retired = False

    def prepare(self, record: logging.LogRecord) -> logging.LogRecord:
        # QueueHandler normally formats tracebacks on the emitting thread.
        # This queue is process-local, so retain exception details for sinks.
        return copy.copy(record)

    def enqueue(self, record: logging.LogRecord) -> None:
        self.writer.submit(self.handlers, record)

    def close(self) -> None:
        if not self._retired:
            self._retired = True
            self.writer.retire(self.handlers)
        super().close()


_writer: BackgroundLogWriter | None = None


class _CoreAssemblyDiagnostics(logging.Filter):
    """Keep repetitive Core assembly details at DEBUG without filtering audit logs."""

    def __init__(self, logger: logging.Logger) -> None:
        super().__init__()
        self._logger = logger
        from jiuwenswarm.common.eval_mode import is_eval_mode

        self._evaluation = is_eval_mode()

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno != logging.INFO or not isinstance(record.msg, str):
            return True
        message = record.msg
        source = record.pathname.replace("\\", "/")
        if self._evaluation and "/openjiuwen/core/runner/" in source:
            if "[PermissionEngine]" not in message and "audit" not in record.name.lower():
                return False
        if not message.startswith(("Registered callback: ", "Added GLOBAL tag to resource. ")):
            return True
        is_detail = (
            message.startswith("Registered callback: ")
            and source.endswith("/openjiuwen/core/runner/callback/framework.py")
        ) or (
            message.startswith("Added GLOBAL tag to resource. ")
            and source.endswith("/openjiuwen/core/runner/resources_manager/tag_manager.py")
        )
        if not is_detail:
            return True
        if not self._logger.isEnabledFor(logging.DEBUG):
            return False
        record.levelno = logging.DEBUG
        record.levelname = "DEBUG"
        return True


def enable_background_logging() -> None:
    """Enable only in the Runtime Worker entrypoint."""
    global _writer
    if _writer is None:
        _writer = BackgroundLogWriter()
    wrap_log_handlers()


def wrap_log_handlers(logger: logging.Logger | None = None) -> None:
    """Also wrap handlers installed by Runtime/core logging configuration."""
    if _writer is None:
        return
    if logger is not None:
        _writer.wrap(logger)
        return
    _writer.wrap(logging.getLogger())
    for candidate in list(logging.Logger.manager.loggerDict.values()):
        if isinstance(candidate, logging.Logger):
            _writer.wrap(candidate)


def unwrap_log_handlers(logger: logging.Logger, handlers: tuple[logging.Handler, ...]) -> None:
    """Remove sink handlers from a logger before the sinks are replaced or closed."""
    if _writer is None:
        for handler in handlers:
            logger.removeHandler(handler)
        return
    _writer.unwrap(logger, handlers)


def install_core_logging_queue() -> None:
    """Include SDK loggers created lazily after Worker preparation."""
    from openjiuwen.core.common.logging import LogManager

    original = LogManager.get_logger.__func__
    if getattr(original, "jiuwen_background_logging", False):
        return

    def configure_stdlib_logger(logger: logging.Logger) -> None:
        if not any(isinstance(rule, _CoreAssemblyDiagnostics) for rule in logger.filters):
            logger.addFilter(_CoreAssemblyDiagnostics(logger))
        wrap_log_handlers(logger)

    def configure_sdk_logger(logger: Any) -> None:
        candidate = getattr(logger, "_logger", None)
        if isinstance(candidate, logging.Logger):
            configure_stdlib_logger(candidate)

    configure_stdlib_logger(logging.getLogger("openjiuwen.core.runner.callback.framework"))
    for sdk_logger in LogManager.get_all_loggers().values():
        configure_sdk_logger(sdk_logger)

    @functools.wraps(original)
    def get_logger(cls: type, log_type: str) -> Any:
        logger = original(cls, log_type)
        configure_sdk_logger(logger)
        return logger

    get_logger.jiuwen_background_logging = True
    LogManager.get_logger = classmethod(get_logger)


def stop_background_logging(timeout: float = 2.0) -> bool:
    """Return false if a sink is still blocked after the flush deadline."""
    if _writer is None:
        return True
    from jiuwenswarm.common.runtime_log_filter import flush_runtime_log_filter

    flush_runtime_log_filter()
    return _writer.stop(timeout)
