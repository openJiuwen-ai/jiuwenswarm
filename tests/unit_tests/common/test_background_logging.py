# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Slow sinks must not block log producers, exhaust memory, or prevent exit."""

import io
import logging
import threading
import time

import pytest

from jiuwenswarm.common.background_logging import BackgroundLogWriter


@pytest.mark.parametrize("location,message", [
    ("callback/framework.py", "Registered callback: sample"),
    ("resources_manager/tag_manager.py", "Added GLOBAL tag to resource. sample"),
])
def test_core_assembly_details_are_debug_only(location, message):
    from jiuwenswarm.common.background_logging import _CoreAssemblyDiagnostics

    # Direct Logger instances keep the test isolated from the global registry.
    logger = logging.Logger("runner", logging.INFO)  # noqa: LOG001
    rule = _CoreAssemblyDiagnostics(logger)
    source = f"D:/sdk/openjiuwen/core/runner/{location}"
    record = logging.LogRecord("runner", logging.INFO, source, 1, message, (), None)
    assert not rule.filter(record)

    rule = _CoreAssemblyDiagnostics(logging.Logger("runner", logging.DEBUG))  # noqa: LOG001
    assert rule.filter(record)
    assert record.levelno == logging.DEBUG

    for filename, level, text in [
        (source, logging.WARNING, message),
        (source, logging.INFO, "Permission audit"),
        ("D:/extension/framework.py", logging.INFO, message),
    ]:
        record = logging.LogRecord("runner", level, filename, 1, text, (), None)
        assert rule.filter(record)
        assert record.levelno == level


def test_late_sdk_logger_and_reconfigured_handlers_use_background_queue(monkeypatch):
    from types import SimpleNamespace

    from openjiuwen.core.common.logging import LogManager

    from jiuwenswarm.common import background_logging

    output = io.StringIO()
    target = logging.Logger("late-sdk", logging.INFO)
    target.handlers = [logging.StreamHandler(output)]
    sdk_logger = SimpleNamespace(_logger=target)
    monkeypatch.setattr(LogManager, "get_logger", classmethod(lambda cls, name: sdk_logger))
    writer = BackgroundLogWriter()
    monkeypatch.setattr(background_logging, "_writer", writer)
    background_logging.install_core_logging_queue()
    installed = LogManager.get_logger.__func__
    try:
        background_logging.install_core_logging_queue()
        assert LogManager.get_logger.__func__ is installed
        assert LogManager.get_logger("late-sdk") is sdk_logger
        assert target.handlers[0].writer is writer
        target.info("first")
        # Core logging reload can replace a logger's sinks after first use.
        target.handlers[0].close()
        target.handlers = [logging.StreamHandler(output)]
        LogManager.get_logger("late-sdk")
        target.info("after reload")
    finally:
        assert writer.stop()
    assert output.getvalue() == "first\nafter reload\n"


def test_core_logging_hook_preserves_non_stdlib_backends(monkeypatch):
    from openjiuwen.core.common.logging import LogManager

    from jiuwenswarm.common import background_logging

    custom_logger = object()
    monkeypatch.setattr(LogManager, "get_logger", classmethod(lambda cls, name: custom_logger))
    background_logging.install_core_logging_queue()
    assert LogManager.get_logger("custom") is custom_logger


def test_background_sink_filters_keep_session_context():
    from contextvars import ContextVar

    session = ContextVar("background_log_test_session", default="missing")
    output = io.StringIO()
    handler = logging.StreamHandler(output)
    handler.setFormatter(logging.Formatter("%(session_id)s %(message)s"))

    def enrich(record):
        record.session_id = session.get()
        return True

    handler.addFilter(enrich)
    target = logging.Logger("context-test", logging.INFO)
    target.handlers = [handler]
    writer = BackgroundLogWriter()
    writer.wrap(target)
    token = session.set("session-one")
    try:
        target.info("first")
        session.set("session-two")
        target.info("second")
    finally:
        session.reset(token)
        assert writer.stop()
    assert output.getvalue() == "session-one first\nsession-two second\n"


def test_blocked_sink_has_bounded_queue_and_shutdown():
    started = threading.Event()
    release = threading.Event()
    messages = []

    class SlowHandler(logging.Handler):
        def emit(self, record):
            started.set()
            release.wait(5)
            messages.append(record.getMessage())

    writer = BackgroundLogWriter(capacity=2)
    target = logging.Logger("slow-test", logging.INFO)
    target.addHandler(SlowHandler())
    writer.wrap(target)
    try:
        target.info("first")
        assert started.wait(1)
        began = time.monotonic()
        for index in range(1000):
            target.info("queued %s", index)
        assert time.monotonic() - began < 1
        assert writer.queue.qsize() == 2
        assert writer.dropped == 998
        assert not writer.stop(timeout=0.02)
    finally:
        release.set()
        assert writer.stop(timeout=2)
    assert messages == ["first", "Worker log queue full: dropped=998", "queued 0", "queued 1"]


def test_background_fanout_preserves_levels_filters_and_tracebacks():
    output = io.StringIO()
    info_output = io.StringIO()
    warning_handler = logging.StreamHandler(output)
    warning_handler.setLevel(logging.WARNING)
    info_handler = logging.StreamHandler(info_output)
    info_handler.addFilter(lambda record: "excluded" not in record.getMessage())
    target = logging.Logger("fanout-test", logging.INFO)
    target.handlers = [warning_handler, info_handler]
    writer = BackgroundLogWriter()
    writer.wrap(target)
    try:
        target.info("info")
        target.info("excluded")
        try:
            raise ValueError("test traceback")
        except ValueError:
            target.exception("failed")
    finally:
        assert writer.stop(timeout=2)
    assert "info\n" not in output.getvalue()
    assert "ValueError: test traceback" in output.getvalue()
    assert "info\n" in info_output.getvalue()
    assert "excluded" not in info_output.getvalue()


def test_reconfigured_logger_drains_before_closing_old_sink():
    class Sink(logging.Handler):
        def __init__(self):
            super().__init__()
            self.messages = []
            self.was_closed = False

        def emit(self, record):
            assert not self.was_closed
            self.messages.append(record.getMessage())

        def close(self):
            self.was_closed = True
            super().close()

    sink = Sink()
    target = logging.Logger("reload-test", logging.INFO)
    target.handlers = [sink]
    writer = BackgroundLogWriter()
    writer.wrap(target)
    target.info("before reload")
    target.handlers[0].close()
    target.handlers = []
    assert writer.stop(timeout=2)
    assert sink.messages == ["before reload"]
    # 退役 handler 不再由后台线程 close()（与启动期 uvicorn/logging 重配的
    # handler 关闭存在锁争用，曾致 NFS 上 25s 停顿）：排空由 writer 保证，
    # 关闭交给引用释放后的 GC，因此这里只断言消息已落 sink
    assert not sink.was_closed


def test_shared_sink_is_kept_until_all_loggers_retire():
    output = io.StringIO()
    sink = logging.StreamHandler(output)
    first = logging.Logger("first", logging.INFO)
    second = logging.Logger("second", logging.INFO)
    first.handlers = [sink]
    second.handlers = [sink]
    writer = BackgroundLogWriter()
    writer.wrap(first)
    writer.wrap(second)
    first.handlers[0].close()
    first.handlers[0].close()
    second.info("still owned")
    assert writer.stop(timeout=2)
    assert "still owned" in output.getvalue()


def test_worker_flushes_repeat_counts_before_stopping_queue(monkeypatch):
    from jiuwenswarm.common import background_logging, runtime_log_filter

    output = io.StringIO()
    logger = logging.getLogger("team")
    limiter = runtime_log_filter.RuntimeLogFilter()
    monkeypatch.setattr(logger, "handlers", [logging.StreamHandler(output)])
    monkeypatch.setattr(logger, "filters", [limiter])
    monkeypatch.setattr(logger, "level", logging.INFO)
    monkeypatch.setattr(logger, "propagate", False)
    monkeypatch.setattr(runtime_log_filter, "_FILTER", limiter)
    writer = BackgroundLogWriter()
    monkeypatch.setattr(background_logging, "_writer", writer)
    writer.wrap(logger)
    message = "DbSessions.read() exceeded the 30s watchdog"
    for _ in range(2):
        logger.error(message)
    assert background_logging.stop_background_logging()
    assert "total=2 suppressed=1" in output.getvalue()


def test_failed_emit_reports_counts_without_stopping_healthy_sinks(capsys):
    class BrokenHandler(logging.Handler):
        def emit(self, record):
            raise OSError("api_key=secret-in-exception")

    output = io.StringIO()
    target = logging.Logger("broken-sink", logging.INFO)
    target.handlers = [BrokenHandler(), logging.StreamHandler(output)]
    writer = BackgroundLogWriter()
    writer.wrap(target)
    for index in range(101):
        target.info("record %s", index)
    assert writer.stop(timeout=2)
    diagnostic = capsys.readouterr().err
    assert writer.sink_failures == {"emit": 101, "close": 0}
    assert len(output.getvalue().splitlines()) == 101
    assert "operation=emit handler=BrokenHandler error=OSError count=1\n" in diagnostic
    assert "count=100\n" in diagnostic
    assert len(diagnostic.splitlines()) == 2
    assert "secret-in-exception" not in diagnostic


def test_failed_overflow_summary_and_close_are_reported(capsys):
    started = threading.Event()
    release = threading.Event()
    output = io.StringIO()

    class BrokenSummaryHandler(logging.Handler):
        def emit(self, record):
            if "Worker log queue full" in record.getMessage():
                raise OSError("summary failed")
            started.set()
            release.wait(5)

        def close(self):
            super().close()
            raise OSError("close failed")

    target = logging.Logger("broken-summary", logging.INFO)
    target.handlers = [BrokenSummaryHandler(), logging.StreamHandler(output)]
    writer = BackgroundLogWriter(capacity=1)
    writer.wrap(target)
    try:
        target.info("first")
        assert started.wait(1)
        target.info("second")
        target.info("dropped")
    finally:
        release.set()
        assert writer.stop(timeout=2)
    diagnostic = capsys.readouterr().err
    assert writer.dropped == 1
    # 退役 handler 不再由后台线程 close()：close 失败无从发生，仅统计 emit 失败
    assert writer.sink_failures == {"emit": 1, "close": 0}
    assert "operation=emit" in diagnostic
    assert output.getvalue().splitlines() == ["first", "Worker log queue full: dropped=1", "second"]


@pytest.mark.parametrize("missing_stream", [False, True])
def test_unavailable_diagnostic_stream_does_not_stop_fanout(monkeypatch, missing_stream):
    from jiuwenswarm.common import background_logging

    class BrokenHandler(logging.Handler):
        def emit(self, record):
            raise OSError("emit failed")

    class BrokenStderr:
        def write(self, text):
            raise OSError("stderr failed")

    output = io.StringIO()
    target = logging.Logger("broken-stderr", logging.INFO)
    target.handlers = [BrokenHandler(), logging.StreamHandler(output)]
    writer = BackgroundLogWriter()
    writer.wrap(target)
    with monkeypatch.context() as context:
        context.setattr(background_logging.sys, "stderr", None if missing_stream else BrokenStderr())
        target.info("survives")
        assert writer.stop(timeout=2)
    assert output.getvalue() == "survives\n"
    assert writer.sink_failures["emit"] == writer.diagnostic_failures == 1


def test_level_reload_updates_queued_sinks(monkeypatch):
    """A level change in the log panel reaches the file sinks behind the Worker's queue."""
    from jiuwenswarm.common import utils

    root = utils.setup_logger("INFO")
    gateway_logger = logging.getLogger("jiuwenswarm.app")
    gateway_logger.info("initialize gateway log sink")
    file_handlers = dict(utils._jiuwen_file_handlers)
    console = next(
        handler for handler in root.handlers
        if getattr(handler.formatter, "_fmt", None) == utils._CONSOLE_LOG_FORMAT
    )
    gateway_file = file_handlers["gateway"].baseFilename
    channel_file = file_handlers["channel"].baseFilename
    writer = BackgroundLogWriter()
    try:
        with monkeypatch.context() as patch:
            patch.setattr(root, "handlers", root.handlers[:])
            writer.wrap(root)
            # Only the gateway log is lowered to DEBUG; the other files keep INFO.
            utils.update_log_levels(console_level="ERROR", gateway="DEBUG")
            (proxy,) = root.handlers
            # The queue lets a record through by the lowest level of the sinks it wraps.
            assert proxy.level == min(sink.level for sink in proxy.handlers)
            assert console in proxy.handlers
            assert console.level == logging.ERROR
            assert file_handlers["gateway"].level == logging.DEBUG
            assert file_handlers["channel"].level == logging.INFO
            gateway_logger.debug("queued gateway debug line")
            logging.getLogger("jiuwenswarm.channels.web").debug("queued channel debug line")
    finally:
        stopped = writer.stop()
        utils.update_log_levels()
    assert stopped
    with open(gateway_file, "r", encoding="utf-8") as stream:
        assert "queued gateway debug line" in stream.read()
    with open(channel_file, "r", encoding="utf-8") as stream:
        assert "queued channel debug line" not in stream.read()
