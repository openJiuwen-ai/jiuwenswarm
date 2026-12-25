"""Run system plugin tests with the Python environment supplied by the host."""

from __future__ import annotations

import logging
import os
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, TextIO
from unittest.mock import patch

if TYPE_CHECKING:
    import pytest


def _emit_error(stream: TextIO, message: str) -> None:
    """Write a user-facing error without relying on host logger setup."""
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(message)s"))
    record = logging.LogRecord(__name__, logging.ERROR, __file__, 0, message, (), None)
    try:
        handler.emit(record)
    finally:
        handler.close()


def _close_workspace_logs(root: Path) -> None:
    """Release only the temporary log files opened during host imports."""
    for logger in (logging.getLogger(), *logging.Logger.manager.loggerDict.values()):
        if not isinstance(logger, logging.Logger):
            continue
        for handler in logger.handlers[:]:
            if not isinstance(handler, logging.FileHandler):
                continue
            if Path(handler.baseFilename).resolve().is_relative_to(root):
                logger.removeHandler(handler)
                handler.close()


@contextmanager
def _test_workspace() -> Iterator[str]:
    """Close the host's log handles before removing the directory on Windows."""
    with tempfile.TemporaryDirectory(prefix="plugin-check-") as directory:
        try:
            yield directory
        finally:
            _close_workspace_logs(Path(directory).resolve())


class _RequiredChecks:
    """Catch empty selections and skipped checks even when pytest exits with zero."""

    def __init__(self, paths: list[str]) -> None:
        self.paths = {Path(path).resolve() for path in paths}
        self.skipped: list[str] = []

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        if report.skipped:
            self.skipped.append(report.nodeid)

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.skipped:
            self.skipped.append(report.nodeid)

    def pytest_runtest_setup(self, item: pytest.Item) -> None:
        path = item.path.resolve()
        self.paths.discard(path)
        self.paths.difference_update(path.parents)


def main(argv: list[str] | None = None, *, require_all: bool = False) -> int:
    """Run pytest without preparing or changing the host environment."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")

    arguments = list(sys.argv[1:] if argv is None else argv)
    if not arguments:
        _emit_error(sys.stderr, "请提供系统插件的测试目录或测试文件。")
        return 2

    try:
        import pytest
    except ImportError as error:
        _emit_error(sys.stderr, f"当前宿主环境无法加载 pytest：{error}")
        return 2

    checks = _RequiredChecks(arguments) if require_all else None
    # Host modules can read workspace state during test collection, before
    # pytest creates the first tmp_path. Isolate that state for the whole run.
    with (
        _test_workspace() as data_dir,
        patch.dict(os.environ, {
            "JIUWENSWARM_DATA_DIR": data_dir,
            "AGENTOS_GATEWAY_LOG_DIR": str(Path(data_dir) / "logs"),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            "PYTEST_ADDOPTS": "",
        }),
        patch.object(sys, "dont_write_bytecode", True),
    ):
        result = pytest.main(
            [
                "-q", "--tb=short", "-o", "addopts=", "-o", "log_cli=false",
                "-o", "asyncio_mode=auto",
                "-o", "asyncio_default_fixture_loop_scope=function",
                "-p", "pytest_asyncio.plugin",
                "-p", "no:cacheprovider",
                *arguments,
            ],
            plugins=[checks] if checks else [],
        )
    if result != 0 or checks is None:
        return int(result)
    missing = [*checks.skipped, *sorted(str(path) for path in checks.paths)]
    if missing:
        _emit_error(sys.stderr, f"必验项跳过或没有运行：{', '.join(missing)}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
