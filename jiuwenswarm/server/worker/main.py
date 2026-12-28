# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Runtime Worker entrypoint. Front reaches this process only through IPC."""

from __future__ import annotations

import argparse
import asyncio
import gc
from collections.abc import Callable
import logging
import os
from os import _exit as exit_process
from pathlib import Path
import signal
import sys

from jiuwenswarm.server.worker.diagnostics import write_worker_failure


def _install_stop_handlers(loop: asyncio.AbstractEventLoop, task: asyncio.Task) -> Callable[[], None]:
    """Turn console signals into one cancellation while keeping cleanup alive."""
    previous = {}
    loop_signals = set()
    stopping = False
    console_interrupted = False

    def stop() -> None:
        nonlocal stopping
        if not stopping and not task.done():
            stopping = True
            task.cancel()

    def console_signal(_signum: int, _frame: object) -> None:
        nonlocal console_interrupted
        console_interrupted = True
        if not loop.is_closed():
            loop.call_soon_threadsafe(stop)

    def restore() -> None:
        for signum, handler in previous.items():
            if signum in loop_signals and not loop.is_closed():
                loop.remove_signal_handler(signum)
            if console_interrupted and sys.platform == "win32" and signum == signal.SIGINT:
                # This process is exiting. Keep repeated Ctrl+C ignored during
                # interpreter teardown, after the event loop no longer exists.
                handler = signal.SIG_IGN
            signal.signal(signum, handler)

    try:
        for signum in (signal.SIGINT, signal.SIGTERM):
            previous[signum] = signal.getsignal(signum)
            try:
                loop.add_signal_handler(signum, stop)
            except (NotImplementedError, OSError):
                # Windows event loops have no add_signal_handler support.
                signal.signal(signum, console_signal)
            else:
                loop_signals.add(signum)
    except BaseException:
        restore()
        raise
    return restore


async def _wait_for_worker(task: asyncio.Task) -> None:
    await task


def _configure_worker_diagnostic_logging() -> logging.FileHandler | None:
    """Include ERROR records from Worker and asyncio loggers in diagnostics."""
    target_value = os.environ.get("JIUWEN_WORKER_DIAGNOSTIC_PATH")
    if not target_value:
        return None
    try:
        target = Path(target_value)
        target.parent.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(target, encoding="utf-8")
    except (OSError, ValueError):
        return None
    handler.setLevel(logging.ERROR)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s pid=%(process)d %(name)s: %(message)s"))
    logging.getLogger().addHandler(handler)
    # The package logger intentionally does not propagate to the root logger.
    logging.getLogger("jiuwenswarm").addHandler(handler)
    return handler


def _activate_managed_external_cli_paths() -> None:
    """Expose managed external CLI SDK paths before runtime modules load.

    The frozen app installs the optional external CLI SDKs (``claude_agent_sdk``,
    ``openai_codex``) outside the bundle, and every process importing them must
    append their site-packages directories to ``sys.path`` first. Agent turns,
    including team members backed by those SDKs, execute in this process. The
    call never raises, so an optional SDK problem cannot block worker startup.
    """
    try:
        from jiuwenswarm.common.external_cli_runtime import (
            activate_external_cli_runtime_paths,
        )

        activate_external_cli_runtime_paths()
    except Exception:  # noqa: BLE001 - optional capability must not block startup
        logging.getLogger(__name__).warning(
            "Managed external CLI runtime activation failed at worker startup",
            exc_info=True,
        )


def main() -> None:
    try:
        exit_code = _run_worker()
    except Exception as exc:
        write_worker_failure(exc)
        raise
    if exit_code:
        raise SystemExit(exit_code)


def _tune_worker_gc() -> Callable[[], None] | None:
    """Space out full-heap scans after the dedicated worker loads the SDK."""
    # CPython 3.14 changed generation semantics. Respect custom settings and
    # keep young collection, explicit collections and the reclaimer intact.
    if sys.implementation.name == "cpython" and sys.version_info < (3, 14):
        if gc.isenabled() and gc.get_threshold() == (700, 10, 10):
            gc.set_threshold(700, 10, 100)
            return _collect_idle_cycles
    return None


def _collect_idle_cycles() -> None:
    """Use a quiet gap for a full scan after sustained generation promotion."""
    if gc.isenabled() and gc.get_threshold() == (700, 10, 100) and gc.get_count()[2] >= 30:
        gc.collect(2)


def _run_worker() -> int:
    from jiuwenswarm.common.utils import (
        configure_openjiuwen_core_logging,
        configure_openjiuwen_runtime_logging,
    )

    # 日志引导：须先于任何可能创建 openjiwen logger 的导入执行。
    # 置于 main() 而非模块级：front/supervisor 进程也会 import 本模块，
    # 模块级调用会在导入期加载 openjiuwen，破坏 front 侧导入隔离契约。
    configure_openjiuwen_runtime_logging(service="worker")
    configure_openjiuwen_core_logging()
    from jiuwenswarm.server.worker.output_logs import start_worker_log_rotation

    start_worker_log_rotation()
    logging.basicConfig(level=logging.INFO)
    _configure_worker_diagnostic_logging()
    from jiuwenswarm.common.background_logging import (
        enable_background_logging,
        stop_background_logging,
    )

    enable_background_logging()
    from jiuwenswarm.server.worker.diagnostics import disable_worker_diagnostics, enable_worker_diagnostics

    parser = argparse.ArgumentParser(prog="jiuwenswarm-runtime-worker")
    parser.add_argument(
        "--socket", help="Unix socket or named-pipe path (resident mode)."
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18092)
    parser.add_argument(
        "--stub", action="store_true", help="Speak IPC without loading Runtime."
    )
    parser.add_argument("--stub-ready-delay", type=float, default=0.0)
    parser.add_argument("--stub-exit-on-request", action="store_true")
    parser.add_argument("--identity-from-parent", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    from jiuwenswarm.server.ipc.session import FRONT_LOOPBACK, runtime_ipc_mode

    mode = runtime_ipc_mode()
    if mode == FRONT_LOOPBACK and not args.identity_from_parent:
        parser.error("front_loopback requires a private parent launch payload")
    if mode != FRONT_LOOPBACK and not args.socket:
        parser.error("resident mode requires --socket")
    code_identity_value = None
    session_source = None
    if args.identity_from_parent:
        from jiuwenswarm.server.supervisor.identity import data_scope, read_launch_payload

        payload = read_launch_payload()
        code_identity_value = payload["code_identity"]
    if not args.stub:
        from jiuwenswarm.common.model_client_extensions import load_extra_model_clients

        # Load customer model clients before runtime modules resolve client_provider.
        load_extra_model_clients()
        from jiuwenswarm.server.worker.early_import import start_early_import

        start_early_import()
    if args.identity_from_parent:
        if mode == FRONT_LOOPBACK:
            from jiuwenswarm.server.ipc.loopback import FrontConnectSessionSource, LoopbackParameters

            session_source = FrontConnectSessionSource(
                LoopbackParameters.from_payload(
                    payload.pop("runtime_ipc", None), code_identity=code_identity_value, data_scope=data_scope(),
                ),
            )
        elif payload.get("runtime_ipc") is not None:
            parser.error("runtime IPC mode does not match the parent launch payload")
    if args.stub:
        from jiuwenswarm.server.worker.stub import StubExit, serve_stub

        exit_code = 1
        try:
            asyncio.run(
                serve_stub(
                    args.socket or "",
                    ready_delay=args.stub_ready_delay,
                    exit_on_request=args.stub_exit_on_request,
                    code_identity_value=code_identity_value,
                    session_source=session_source,
                )
            )
            exit_code = 0
        except StubExit as exc:
            write_worker_failure(exc)
        except Exception as exc:
            write_worker_failure(exc)
            raise
        finally:
            if not stop_background_logging():
                exit_process(exit_code)
        return exit_code

    # Lightweight trace preparation: one clock base and a YAML-only config read.
    # The recorder is created after Agent Runtime preloads (see lifecycle.py),
    # so this never imports OpenTelemetry or OpenJiuwen. The clock must start
    # before the external CLI path activation so its cost is in the config phase.
    from jiuwenswarm.runtime_trace.clock import ClockBase
    from jiuwenswarm.runtime_trace.config import load_runtime_trace_settings

    trace_clock = ClockBase()
    trace_settings = load_runtime_trace_settings()
    trace_clock.mark("config")
    trace_state = {
        "settings": trace_settings,
        "clock": trace_clock,
        "instance": None,
        "generation": None,
    }

    enable_worker_diagnostics()
    _activate_managed_external_cli_paths()
    from jiuwenswarm.server.worker.service import WorkerForceExit, serve_worker

    runner = asyncio.Runner()
    loop = runner.get_loop()
    task = loop.create_task(serve_worker(args.socket or "", host=args.host, port=args.port,
                                       code_identity_value=code_identity_value,
                                       session_source=session_source,
                                       before_admission=_tune_worker_gc,
                                       trace_state=trace_state))
    restore_handlers: Callable[[], None] | None = None
    exit_code = 1
    try:
        restore_handlers = _install_stop_handlers(loop, task)
        runner.run(_wait_for_worker(task))
        exit_code = 0
    except asyncio.CancelledError:
        # A signal may arrive before serve_worker enters its cancellation guard.
        exit_code = 0
    except WorkerForceExit as exc:
        write_worker_failure(exc)
        logging.getLogger(__name__).exception("[Worker] fatal exit with unfinished shutdown steps: %s", exc)
        # The parent owns stderr; file-only logging must not hide fatal diagnostics.
        if sys.stderr is not None:
            stderr_handler = logging.StreamHandler(sys.stderr)
            fatal_record = logging.LogRecord(
                __name__, logging.CRITICAL, __file__, 0,
                "[Worker] fatal exit with unfinished shutdown steps: %s", (exc,),
                sys.exc_info(),
            )
            stderr_handler.handle(fatal_record)
        if stop_background_logging():
            logging.shutdown()
        # A cancelled to_thread load may still own non-daemon executor threads.
        # SystemExit waits for those threads and can exceed the shared deadline.
        # Kill registered children first so a stuck wait() is not left behind.
        try:
            from jiuwenswarm.common.owned_subprocess import stop_owned_subprocesses

            stop_owned_subprocesses()
        except Exception:  # noqa: BLE001 - exit must not wait on cleanup failures
            logging.getLogger(__name__).warning("owned subprocess reap failed before force exit", exc_info=True)
        exit_process(1)
    except Exception as exc:
        write_worker_failure(exc)
        raise
    finally:
        try:
            # Also drain SDK-owned tasks, async generators and the executor.
            # Closing the loop directly abandons their asynchronous cleanup.
            runner.close()
        finally:
            try:
                # logging.shutdown acquires every sink's lock at interpreter exit.
                # A stuck disk must not make an otherwise drained Worker immortal.
                if not stop_background_logging():
                    exit_process(exit_code)
            finally:
                try:
                    disable_worker_diagnostics()
                finally:
                    if restore_handlers is not None:
                        restore_handlers()
    return exit_code


if __name__ == "__main__":
    main()
