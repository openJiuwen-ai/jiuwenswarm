# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import argparse
import asyncio
import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from jiuwenswarm.channels.process_cli import app, main as main_module, repl
from jiuwenswarm.channels.process_cli.display_context import (
    resolve_cli_work_mode,
)
from jiuwenswarm.channels.process_cli.display_context import (
    select_configured_model_name,
)
from jiuwenswarm.channels.process_cli.main import build_parser


def _args(**overrides) -> argparse.Namespace:
    values = {
        "session": None,
        "cwd": None,
        "project_dir": None,
        "trusted_dir": [],
        "mode": "code.normal",
        "work_mode": "code",
        "output": "human",
        "timeout": None,
        "show_reasoning": False,
        "show_tools": False,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


def test_parser_enters_interactive_mode_without_prompt() -> None:
    args = build_parser().parse_args([])

    assert args.prompt is None
    assert args.output == "human"


def test_forwarded_worker_stdio_is_forced_to_utf8(monkeypatch) -> None:
    calls: list[tuple[str, str]] = []

    class Stream:
        def reconfigure(self, *, encoding: str, errors: str) -> None:
            calls.append((encoding, errors))

    monkeypatch.setattr(main_module.sys, "stdin", Stream())
    monkeypatch.setattr(main_module.sys, "stdout", Stream())
    monkeypatch.setattr(main_module.sys, "stderr", Stream())

    main_module._configure_forwarded_stdio(
        argparse.Namespace(_forwarded_live_input=True)
    )

    assert calls == [("utf-8", "replace")] * 3


def test_worker_environment_declares_utf8_pipe_encoding(monkeypatch) -> None:
    monkeypatch.setenv("PROCESS_CLI_PARENT_VALUE", "preserved")

    env = repl._worker_environment()

    assert env["PROCESS_CLI_PARENT_VALUE"] == "preserved"
    assert env["PYTHONIOENCODING"] == "utf-8"
    assert env["PYTHONUTF8"] == "1"


def test_process_cli_applies_requested_cwd_before_runtime_imports(
    monkeypatch,
    tmp_path: Path,
) -> None:
    launch_dir = tmp_path / "launch"
    requested = tmp_path / "requested"
    launch_dir.mkdir()
    requested.mkdir()
    monkeypatch.chdir(launch_dir)
    args = _args(cwd=str(requested))

    main_module._activate_requested_cwd(args, build_parser())

    assert Path.cwd() == requested.resolve()
    assert args.cwd == str(requested.resolve())


def test_process_cli_rejects_inaccessible_requested_cwd(
    tmp_path: Path,
    capsys,
) -> None:
    args = _args(cwd=str(tmp_path / "missing"))

    with pytest.raises(SystemExit, match="2"):
        main_module._activate_requested_cwd(args, build_parser())

    assert "--cwd 无法访问" in capsys.readouterr().err


def test_process_cli_help_uses_chinese_labels() -> None:
    help_text = build_parser().format_help()

    assert help_text.startswith("用法：")
    assert "位置参数：" in help_text
    assert "选项：" in help_text
    assert "显示帮助信息并退出" in help_text


@pytest.mark.parametrize(
    ("mode", "work_mode", "expected"),
    [
        ("agent.work.normal", "code", "work"),
        ("team.code.plan", "work", "code"),
        ("code.team", "work", "code"),
        ("minimal", "work", "code"),
        ("agent", "code", "code"),
        ("team", "work", "work"),
    ],
)
def test_cli_work_mode_follows_self_describing_mode(
    mode: str,
    work_mode: str,
    expected: str,
) -> None:
    assert resolve_cli_work_mode(mode, work_mode) == expected


def test_invalid_choice_error_is_fully_chinese(capsys) -> None:
    with pytest.raises(SystemExit, match="2"):
        build_parser().parse_args(["--output", "invalid", "task"])

    error = capsys.readouterr().err
    assert "参数 --output 的值无效" in error
    assert "可选值：'human', 'json', 'jsonl'" in error
    assert "invalid choice" not in error


@pytest.mark.asyncio
async def test_interactive_prompt_keeps_existing_text(monkeypatch) -> None:
    prompts: list[str] = []

    def fake_input(prompt: str) -> str:
        prompts.append(prompt)
        return "/exit"

    monkeypatch.setattr("builtins.input", fake_input)

    assert await repl._read_prompt(None) == "/exit"
    assert prompts == ["jiuwenswarm> "]


def test_worker_command_uses_a_fresh_process_entry_and_runtime_session() -> None:
    command = repl._worker_command(
        _args(timeout=30.0, trusted_dir=["D:/trusted"]),
        prompt_file="D:/temp/prompt.txt",
        session_id="process_cli_session_1",
        session_result_file="D:/temp/session.txt",
    )

    assert command[:3] == [
        sys.executable,
        "-m",
        "jiuwenswarm.channels.process_cli.main",
    ]
    assert "--_interactive-worker" in command
    assert "--_forwarded-live-input" in command
    assert command[command.index("--session") + 1] == "process_cli_session_1"
    assert command[command.index("--mode") + 1] == "agent.code.normal"
    assert "--work-mode" not in command
    assert command[command.index("--_prompt-file") + 1] == "D:/temp/prompt.txt"
    assert "inspect this project" not in command
    assert "--_operation" not in command


@pytest.mark.parametrize(
    ("mode", "work_mode", "expected"),
    [
        ("agent", "work", "agent.work.normal"),
        ("agent", "code", "agent.code.normal"),
        ("agent.plan", "work", "agent.work.plan"),
        ("team", "work", "team.work.normal"),
        ("team", "code", "team.code.normal"),
        ("agent.work.normal", "code", "agent.work.normal"),
        ("code.normal", "work", "agent.code.normal"),
    ],
)
def test_worker_mode_preserves_session_profile_without_work_mode_flag(
    mode, work_mode, expected,
) -> None:
    command = repl._worker_command(
        _args(mode=mode, work_mode=work_mode),
        prompt_file="prompt.txt",
        session_id="process_cli_session",
        session_result_file="session.txt",
    )
    parsed = build_parser().parse_args(command[3:])
    assert parsed.mode == expected
    assert resolve_cli_work_mode(parsed.mode, parsed.work_mode) == expected.split(".")[1]
    assert "--work-mode" not in command


def test_worker_command_marks_runtime_invoke_operation() -> None:
    command = repl._worker_command(
        _args(),
        prompt_file="D:/temp/prompt.txt",
        session_id="process_cli_session_1",
        session_result_file="D:/temp/session.txt",
        operation="skills.list",
    )

    assert command[command.index("--_operation") + 1] == "skills.list"


def test_worker_entry_reads_prompt_from_internal_file(monkeypatch, tmp_path) -> None:
    prompt_path = tmp_path / "prompt.txt"
    prompt_path.write_text("prompt from file", encoding="utf-8")
    observed: dict[str, str] = {}

    async def fake_run(args, **_kwargs) -> int:
        observed["prompt"] = args.prompt
        return 0

    monkeypatch.setattr(app, "run", fake_run)
    monkeypatch.setattr(
        sys,
        "argv",
        ["jiuwenswarm-process", "--_prompt-file", str(prompt_path)],
    )

    with pytest.raises(SystemExit, match="0"):
        main_module.main()

    assert observed["prompt"] == "prompt from file"


@pytest.mark.skipif(os.name != "nt", reason="CTRL_BREAK is Windows-only")
def test_windows_worker_sigbreak_runs_async_cleanup_and_exits_130(tmp_path) -> None:
    ready_path = tmp_path / "ready.txt"
    cleanup_path = tmp_path / "cleanup.txt"
    script = textwrap.dedent(
        f"""
        import asyncio
        from pathlib import Path

        from jiuwenswarm.channels.process_cli.main import (
            _WindowsWorkerInterruptController,
        )

        controller = _WindowsWorkerInterruptController(enabled=True)
        controller.install()

        async def operation():
            try:
                Path({str(ready_path)!r}).write_text("ready", encoding="utf-8")
                await asyncio.Event().wait()
            finally:
                Path({str(cleanup_path)!r}).write_text("cleaned", encoding="utf-8")

        try:
            code = asyncio.run(controller.run(operation))
        except asyncio.CancelledError:
            code = 130 if controller.interrupted else 1
        finally:
            controller.restore()
        raise SystemExit(code)
        """
    )
    process = subprocess.Popen(
        [sys.executable, "-c", script],
        cwd=Path.cwd(),
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
    )
    try:
        deadline = time.monotonic() + 10.0
        while not ready_path.exists() and process.poll() is None:
            if time.monotonic() >= deadline:
                pytest.fail("worker did not become ready for CTRL_BREAK")
            time.sleep(0.05)
        assert process.poll() is None

        process.send_signal(signal.CTRL_BREAK_EVENT)
        assert process.wait(timeout=10.0) == 130
        assert cleanup_path.read_text(encoding="utf-8") == "cleaned"
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5.0)


@pytest.mark.asyncio
async def test_runtime_log_drain_accepts_a_line_larger_than_stream_limit() -> None:
    reader = asyncio.StreamReader(limit=64 * 1024)
    reader.feed_data(b"x" * (70 * 1024) + b"\nlast line\n")
    reader.feed_eof()

    tail = await repl._drain_runtime_logs(reader)

    assert tail[-1] == "last line"
    assert tail[-2].endswith("x" * 100)


@pytest.mark.asyncio
async def test_runtime_log_drain_routes_receipt_out_of_model_output() -> None:
    reader = asyncio.StreamReader()
    reader.feed_data(
        (
            repl.FORWARDED_RECEIPT_PREFIX
            + '{"status":"accepted","message":"accepted"}\n'
            + "ordinary worker log\n"
        ).encode()
    )
    reader.feed_eof()
    receipts: list[str] = []

    tail = await repl._drain_runtime_logs(
        reader,
        on_receipt=receipts.append,
    )

    assert receipts == ["accepted"]
    assert list(tail) == ["ordinary worker log"]


@pytest.mark.asyncio
async def test_parent_repl_forwards_steer_before_worker_runtime_is_ready(
    monkeypatch,
) -> None:
    forwarded = asyncio.Event()
    prompts: list[str] = []

    class FakeWriter:
        def __init__(self) -> None:
            self.data = bytearray()
            self.closed = False

        def write(self, data: bytes) -> None:
            self.data.extend(data)
            forwarded.set()

        async def drain(self) -> None:
            return

        def is_closing(self) -> bool:
            return self.closed

        def close(self) -> None:
            self.closed = True

        async def wait_closed(self) -> None:
            return

    class FakeProcess:
        def __init__(self) -> None:
            self.stdin = FakeWriter()
            self.returncode = None

    reads = 0

    async def fake_read_live_prompt(_session, _layout) -> str:
        nonlocal reads
        reads += 1
        prompts.append("live")
        if reads == 1:
            return "worker 启动前的补充要求"
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    monkeypatch.setattr(repl, "_read_live_prompt", fake_read_live_prompt)
    process = FakeProcess()
    layout = repl.LiveTurnLayout("initial")
    task = asyncio.create_task(
        repl._forward_live_input(
            process,
            prompt_session=object(),
            layout=layout,
        )
    )
    await asyncio.wait_for(forwarded.wait(), timeout=1)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)

    assert prompts[0] == "live"
    assert bytes(process.stdin.data) == "worker 启动前的补充要求\n".encode()
    assert process.stdin.closed
    assert layout.supplements[0].text == "worker 启动前的补充要求"


@pytest.mark.asyncio
async def test_live_slash_commands_stay_local_and_cancel_worker(monkeypatch) -> None:
    class FakeWriter:
        def __init__(self) -> None:
            self.data = bytearray()
            self.closed = False

        def write(self, data: bytes) -> None:
            self.data.extend(data)

        async def drain(self) -> None:
            return

        def is_closing(self) -> bool:
            return self.closed

        def close(self) -> None:
            self.closed = True

        async def wait_closed(self) -> None:
            return

    class FakeProcess:
        def __init__(self) -> None:
            self.stdin = FakeWriter()
            self.returncode = None

    lines = iter(("/unknown", "/mode team.code", "/cancel extra", "补充要求", "/cancel"))
    interrupted = []

    async def fake_read_live_prompt(_session, _layout) -> str:
        return next(lines)

    async def fake_interrupt_worker(process) -> None:
        interrupted.append(process)
        process.returncode = 130

    monkeypatch.setattr(repl, "_read_live_prompt", fake_read_live_prompt)
    monkeypatch.setattr(repl, "_interrupt_worker", fake_interrupt_worker)
    process = FakeProcess()
    layout = repl.LiveTurnLayout("initial")
    cancel_requested = asyncio.Event()

    await repl._forward_live_input(
        process,
        prompt_session=object(),
        layout=layout,
        cancel_requested=cancel_requested,
    )

    assert bytes(process.stdin.data) == "补充要求\n".encode()
    assert [supplement.text for supplement in layout.supplements] == ["补充要求"]
    assert len(layout.notices) == 4
    assert "未知命令" in layout.notices[0]
    assert "暂不能执行 /mode" in layout.notices[1]
    assert layout.notices[2] == "用法：/cancel"
    assert cancel_requested.is_set()
    assert interrupted == [process]
    assert process.stdin.closed


@pytest.mark.asyncio
async def test_worker_output_is_relayed_above_the_parent_prompt() -> None:
    reader = asyncio.StreamReader()
    reader.feed_data("模型输出".encode())
    reader.feed_eof()
    layout = repl.LiveTurnLayout("request")

    await repl._relay_worker_output(reader, layout=layout)

    assert layout.output_text == "模型输出"


@pytest.mark.asyncio
async def test_run_worker_owns_prompt_and_pipes_from_spawn_until_exit(
    monkeypatch,
    capsys,
) -> None:
    prompt_session = object()
    read_count = 0
    observed_kwargs: dict[str, object] = {}
    observed_layout: list[repl.LiveTurnLayout] = []

    class ObservedLayout(repl.LiveTurnLayout):
        def __init__(self, request_text: str) -> None:
            super().__init__(request_text)
            observed_layout.append(self)

    class FakeWriter:
        def __init__(self) -> None:
            self.data = bytearray()
            self.received = asyncio.Event()
            self.closed = False

        def write(self, data: bytes) -> None:
            self.data.extend(data)
            self.received.set()

        async def drain(self) -> None:
            return

        def is_closing(self) -> bool:
            return self.closed

        def close(self) -> None:
            self.closed = True

        async def wait_closed(self) -> None:
            return

    class FakeProcess:
        def __init__(self) -> None:
            self.stdin = FakeWriter()
            self.stdout = asyncio.StreamReader()
            self.stderr = asyncio.StreamReader()
            self.returncode = None

        async def wait(self) -> int:
            await self.stdin.received.wait()
            self.stdout.feed_data("worker model output\n".encode())
            self.stdout.feed_eof()
            self.stderr.feed_data(
                (
                    repl.FORWARDED_RECEIPT_PREFIX
                    + '{"status":"accepted","message":"accepted"}\n'
                ).encode()
            )
            self.stderr.feed_eof()
            self.returncode = 0
            return 0

    process = FakeProcess()

    async def fake_create_subprocess_exec(*command, **kwargs):
        observed_kwargs.update(kwargs)
        command_list = list(command)
        result_path = Path(
            command_list[command_list.index("--_session-result-file") + 1]
        )
        result_path.write_text("runtime-session", encoding="utf-8")
        return process

    class FakeApp:
        is_running = False

    class FakePromptSession:
        app = FakeApp()

    live_prompt_session = FakePromptSession()

    async def fake_read_live_prompt(session, layout) -> str:
        nonlocal read_count
        assert session is live_prompt_session
        assert layout.request_text == "initial request"
        read_count += 1
        if read_count == 1:
            return "spawn window steer"
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)
    monkeypatch.setattr(repl, "LiveTurnLayout", ObservedLayout)
    monkeypatch.setattr(repl, "_read_live_prompt", fake_read_live_prompt)
    monkeypatch.setattr(
        repl,
        "_create_live_prompt_session",
        lambda: live_prompt_session,
    )

    result = await repl._run_worker(
        _args(),
        prompt="initial request",
        session_id=None,
        prompt_session=prompt_session,
    )

    assert result == (0, "runtime-session")
    assert bytes(process.stdin.data) == b"spawn window steer\n"
    assert process.stdin.closed
    assert observed_kwargs["stdin"] is asyncio.subprocess.PIPE
    assert observed_kwargs["stdout"] is asyncio.subprocess.PIPE
    assert observed_kwargs["env"]["PYTHONIOENCODING"] == "utf-8"
    assert observed_layout[0].request_text == "initial request"
    assert observed_layout[0].supplements[0].text == "spawn window steer"
    assert observed_layout[0].supplements[0].status == "accepted"
    assert observed_layout[0].output_text == "worker model output\n"
    assert capsys.readouterr().out.count("worker model output") == 1


@pytest.mark.asyncio
async def test_live_cancel_returns_interrupt_code_without_worker_diagnostics(
    monkeypatch,
    capsys,
) -> None:
    class FakeWriter:
        def __init__(self) -> None:
            self.closed = False

        def is_closing(self) -> bool:
            return self.closed

        def close(self) -> None:
            self.closed = True

        async def wait_closed(self) -> None:
            return

    class FakeProcess:
        def __init__(self) -> None:
            self.stdin = FakeWriter()
            self.stdout = asyncio.StreamReader()
            self.stderr = asyncio.StreamReader()
            self.returncode = None
            self.exited = asyncio.Event()

        async def wait(self) -> int:
            await self.exited.wait()
            return self.returncode

    process = FakeProcess()

    async def fake_create_subprocess_exec(*_command, **_kwargs):
        return process

    async def fake_read_live_prompt(_session, _layout) -> str:
        return "/cancel"

    async def fake_interrupt_worker(interrupted_process) -> None:
        assert interrupted_process is process
        process.returncode = -2
        process.stdout.feed_eof()
        process.stderr.feed_eof()
        process.exited.set()

    class FakeApp:
        is_running = False

    class FakePromptSession:
        app = FakeApp()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)
    monkeypatch.setattr(repl, "_read_live_prompt", fake_read_live_prompt)
    monkeypatch.setattr(repl, "_interrupt_worker", fake_interrupt_worker)
    monkeypatch.setattr(repl, "_create_live_prompt_session", FakePromptSession)

    result = await repl._run_worker(
        _args(),
        prompt="initial request",
        session_id="runtime-session",
        prompt_session=object(),
    )

    assert result == (130, "runtime-session")
    assert process.stdin.closed
    assert "正在中断当前任务" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_worker_keeps_prompt_off_argv_and_reports_late_failure(
    monkeypatch,
    capsys,
) -> None:
    prompt = "secret " + ("x" * (40 * 1024))
    observed: dict[str, object] = {}

    class FakeProcess:
        returncode = 1

        def __init__(self) -> None:
            self.stderr = asyncio.StreamReader()
            self.stderr.feed_data(b"worker failed after session creation\n")
            self.stderr.feed_eof()

        async def wait(self) -> int:
            return self.returncode

    async def fake_create_subprocess_exec(*command, **_kwargs):
        command_list = list(command)
        observed["command"] = command_list
        prompt_path = Path(command_list[command_list.index("--_prompt-file") + 1])
        result_path = Path(
            command_list[command_list.index("--_session-result-file") + 1]
        )
        observed["prompt"] = prompt_path.read_text(encoding="utf-8")
        result_path.write_text("runtime-session", encoding="utf-8")
        return FakeProcess()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)

    return_code, session_id = await repl._run_worker(
        _args(),
        prompt=prompt,
        session_id=None,
    )

    assert return_code == 1
    assert session_id == "runtime-session"
    assert observed["prompt"] == prompt
    assert prompt not in observed["command"]
    error = capsys.readouterr().err
    assert "工作进程退出码：1" in error
    assert "worker failed after session creation" in error


@pytest.mark.asyncio
async def test_worker_cancellation_returns_to_repl(monkeypatch) -> None:
    wait_started = asyncio.Event()

    class FakeProcess:
        returncode = None

        def __init__(self) -> None:
            self.stderr = asyncio.StreamReader()

        async def wait(self) -> int:
            wait_started.set()
            await asyncio.Event().wait()
            return 0

    process = FakeProcess()

    async def fake_create_subprocess_exec(*_command, **_kwargs):
        return process

    async def fake_interrupt_worker(interrupted_process) -> None:
        interrupted_process.returncode = 130
        interrupted_process.stderr.feed_eof()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)
    monkeypatch.setattr(repl, "_interrupt_worker", fake_interrupt_worker)

    task = asyncio.create_task(
        repl._run_worker(_args(), prompt="cancel me", session_id=None)
    )
    await wait_started.wait()
    task.cancel()

    assert await task == (130, None)


@pytest.mark.asyncio
async def test_worker_interrupt_has_bounded_terminate_and_kill_fallback(
    monkeypatch,
) -> None:
    calls: list[str] = []

    class StubbornProcess:
        returncode = None

        def send_signal(self, _signal) -> None:
            calls.append("signal")

        def terminate(self) -> None:
            calls.append("terminate")

        def kill(self) -> None:
            calls.append("kill")

        async def wait(self) -> int:
            await asyncio.Event().wait()
            return 0

    monkeypatch.setattr(repl, "_INTERRUPT_GRACE_SECONDS", 0.01)
    monkeypatch.setattr(repl, "_TERMINATE_GRACE_SECONDS", 0.01)
    monkeypatch.setattr(repl, "_KILL_GRACE_SECONDS", 0.01)

    await repl._interrupt_worker(StubbornProcess())

    assert calls == ["signal", "terminate", "kill"]


def test_select_configured_model_name_uses_first_preview_candidate() -> None:
    entries = [
        {"model_client_config": {"model_name": "model-a"}},
        {
            "model_client_config": {"model_name": "model-b"},
            "is_default": True,
        },
    ]

    assert select_configured_model_name(entries) == "model-a"


def test_select_configured_model_name_falls_back_to_first_valid_entry() -> None:
    entries = [
        {"model_client_config": {}},
        {"model_client_config": {"model_name": "model-a"}},
        {"model_client_config": {"model_name": "model-b"}},
    ]

    assert select_configured_model_name(entries) == "model-a"


def test_configured_model_name_reads_cli_config_without_runtime_imports(
    monkeypatch,
    tmp_path,
) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "config.yaml").write_text(
        """\
models:
  defaults:
    - model_client_config:
        model_name: ${MODEL_NAME:-fallback-model}
      is_default: true
""",
        encoding="utf-8",
    )
    (config_dir / ".env").write_text("MODEL_NAME=dotenv-model\n", encoding="utf-8")
    monkeypatch.setenv("JIUWENSWARM_CONFIG_DIR", str(config_dir))

    assert repl._resolve_configured_model_name() == "dotenv-model"


@pytest.mark.parametrize(
    ("mode", "work_mode", "expected"),
    [
        ("code.normal", "code", "agent.code"),
        ("agent", "work", "agent.work"),
        ("agent", "code", "agent.code"),
        ("agent.plan", "code", "agent.code.plan"),
        ("team.code.normal", "work", "team.code"),
    ],
)
def test_display_mode_collapses_mode_and_work_mode(
    mode: str,
    work_mode: str,
    expected: str,
) -> None:
    assert repl._resolve_display_mode(mode, work_mode) == expected


@pytest.mark.asyncio
async def test_repl_runs_every_instruction_in_a_new_worker_and_reuses_session(
    monkeypatch,
    capsys,
) -> None:
    prompts = iter(("first", "second", "/new", "third", "/session", "/exit"))
    calls: list[tuple[str, str | None, str]] = []

    async def fake_read_prompt(_session) -> str:
        return next(prompts)

    async def fake_run_worker(
        args,
        *,
        prompt: str,
        session_id: str | None,
        operation: str = "chat",
    ) -> tuple[int, str]:
        calls.append((prompt, session_id, operation))
        next_session = (
            f"runtime-session-{len(calls)}"
            if operation == "session.create"
            else session_id or f"runtime-session-{len(calls)}"
        )
        args._last_worker_result = {
            "operation": operation,
            "session_id": next_session,
            "mode": args.mode,
        }
        return 0, next_session

    monkeypatch.setattr(repl, "_read_prompt", fake_read_prompt)
    monkeypatch.setattr(repl, "_create_prompt_session", lambda: None)
    monkeypatch.setattr(repl, "_run_worker", fake_run_worker)
    monkeypatch.setattr(
        repl,
        "_resolve_configured_model_name",
        lambda: "gpt-5.6-sol",
    )

    result = await repl.run_repl(_args())

    assert result == 0
    assert calls == [
        ("first", None, "chat"),
        ("second", "runtime-session-1", "chat"),
        ("", "runtime-session-1", "session.create"),
        ("third", "runtime-session-3", "chat"),
    ]
    output = capsys.readouterr().out
    assert ">_ JiuwenSwarm" in output
    assert "模型（配置推断）：  gpt-5.6-sol" in output
    assert "模式（请求推断）：  agent.code" in output
    assert "工作模式" not in output
    assert "进程式 CLI · 本地 Runtime" in output
    assert "每条指令均在独立进程中运行" in output
    assert "runtime-session-3" in output


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["team", "team.code"])
async def test_repl_mode_switch_is_local_and_next_worker_uses_canonical_mode(
    monkeypatch,
    capsys,
    target,
) -> None:
    prompts = iter(("/mode", f"/mode {target}", "/mode agent.work", "hello", "/mode plan", "/exit"))
    calls: list[tuple[str, str, str]] = []

    async def fake_read_prompt(_session) -> str:
        return next(prompts)

    async def fake_run_worker(args, *, prompt: str, session_id: str | None):
        calls.append((prompt, args.mode, args.work_mode))
        return 0, session_id or "runtime-session"

    monkeypatch.setattr(repl, "_read_prompt", fake_read_prompt)
    monkeypatch.setattr(repl, "_create_prompt_session", lambda: None)
    monkeypatch.setattr(repl, "_run_worker", fake_run_worker)
    monkeypatch.setattr(repl, "_resolve_configured_model_name", lambda: "model")
    args = _args()

    assert await repl.run_repl(args) == 0
    assert calls == [("hello", "team.code.normal", "code")]
    assert args.mode == "team.code.normal"
    output = capsys.readouterr().out
    assert "当前模式：agent.code" in output
    assert "已切换模式：team.code" in output
    assert "请新建对应工作／编码环境的会话后再切换" in output
    assert "用法：/mode <agent.work|agent.code|team.work|team.code|minimal>" in output


@pytest.mark.asyncio
async def test_repl_minimal_switch_preserves_worker_mode_and_rejects_plan(
    monkeypatch, capsys,
) -> None:
    prompts = iter(("/mode minimal", "hello", "/plan on", "second", "/exit"))
    calls = []

    async def fake_read_prompt(_session):
        return next(prompts)

    async def fake_run_worker(args, *, prompt, session_id):
        command = repl._worker_command(
            args, prompt_file="prompt.txt", session_id=session_id,
            session_result_file="session.txt",
        )
        parsed = build_parser().parse_args(command[3:])
        calls.append((prompt, parsed.mode, resolve_cli_work_mode(parsed.mode, parsed.work_mode)))
        return 0, session_id or "minimal-session"

    monkeypatch.setattr(repl, "_read_prompt", fake_read_prompt)
    monkeypatch.setattr(repl, "_create_prompt_session", lambda: None)
    monkeypatch.setattr(repl, "_run_worker", fake_run_worker)
    monkeypatch.setattr(repl, "_resolve_configured_model_name", lambda: "model")
    args = _args(mode="agent.code.normal", work_mode="code")

    assert await repl.run_repl(args) == 0
    assert calls == [("hello", "minimal", "code"), ("second", "minimal", "code")]
    assert args.mode == "minimal"
    output = capsys.readouterr().out
    assert "已切换模式：minimal" in output
    assert "minimal 极简模式不支持 /plan。" in output


def test_repl_minimal_switch_keeps_existing_work_environment_boundary():
    from types import SimpleNamespace

    notices = []
    args = _args(mode="agent.work.normal", work_mode="work")
    mode = repl._handle_mode_command(
        args, arguments="minimal", display_mode="agent.work.normal",
        ui=SimpleNamespace(notice=notices.append),
    )
    assert mode == "agent.work.normal"
    assert args.mode == "agent.work.normal"
    assert args.work_mode == "work"
    assert notices == ["请新建对应工作／编码环境的会话后再切换。"]


@pytest.mark.asyncio
async def test_repl_unknown_slash_and_idle_cancel_do_not_start_worker(
    monkeypatch,
    capsys,
) -> None:
    prompts = iter(("/unknown value", "/cancel", "/exit"))

    async def fake_read_prompt(_session) -> str:
        return next(prompts)

    async def fail_run_worker(*_args, **_kwargs):
        pytest.fail("local slash commands must not start a Runtime worker")

    monkeypatch.setattr(repl, "_read_prompt", fake_read_prompt)
    monkeypatch.setattr(repl, "_create_prompt_session", lambda: None)
    monkeypatch.setattr(repl, "_run_worker", fail_run_worker)
    monkeypatch.setattr(repl, "_resolve_configured_model_name", lambda: "model")

    assert await repl.run_repl(_args()) == 0
    output = capsys.readouterr().out
    assert "未知命令：/unknown" in output
    assert "当前没有运行中的任务" in output


@pytest.mark.asyncio
async def test_repl_status_is_local_and_does_not_start_worker(
    monkeypatch,
    capsys,
) -> None:
    prompts = iter(("/status", "/exit"))

    async def fake_read_prompt(_session) -> str:
        return next(prompts)

    async def fail_run_worker(*_args, **_kwargs):
        pytest.fail("/status must not start a Runtime worker")

    monkeypatch.setattr(repl, "_read_prompt", fake_read_prompt)
    monkeypatch.setattr(repl, "_create_prompt_session", lambda: None)
    monkeypatch.setattr(repl, "_run_worker", fail_run_worker)
    monkeypatch.setattr(repl, "_resolve_configured_model_name", lambda: "model")

    assert await repl.run_repl(_args(session="runtime-session")) == 0
    output = capsys.readouterr().out
    assert "model · agent.code · 会话 runtime-sess…" in output


@pytest.mark.asyncio
async def test_repl_skills_list_uses_fresh_runtime_worker_without_changing_session(
    monkeypatch,
    capsys,
) -> None:
    prompts = iter(
        ("/skills list", "/skills", "/skills install demo", "/session", "/exit")
    )
    calls: list[tuple[str, str | None, str]] = []

    async def fake_read_prompt(_session) -> str:
        return next(prompts)

    async def fake_run_worker(
        args,
        *,
        prompt: str,
        session_id: str | None,
        operation: str = "chat",
    ):
        calls.append((prompt, session_id, operation))
        return 0, "must-not-replace-parent-session"

    monkeypatch.setattr(repl, "_read_prompt", fake_read_prompt)
    monkeypatch.setattr(repl, "_create_prompt_session", lambda: None)
    monkeypatch.setattr(repl, "_run_worker", fake_run_worker)
    monkeypatch.setattr(repl, "_resolve_configured_model_name", lambda: "model")

    assert await repl.run_repl(_args(session="runtime-session")) == 0
    assert calls == [
        ("/skills list", "runtime-session", "skills.list"),
        ("/skills list", "runtime-session", "skills.list"),
    ]
    output = capsys.readouterr().out
    assert "用法：/skills list" in output
    assert "当前 Runtime 会话：runtime-session" in output


@pytest.mark.asyncio
async def test_repl_interrupts_only_current_worker_and_continues(
    monkeypatch,
    capsys,
) -> None:
    prompts = iter(("first", "second", "/exit"))
    calls: list[str] = []

    async def fake_read_prompt(_session) -> str:
        return next(prompts)

    async def fake_run_worker(args, *, prompt: str, session_id: str | None):
        calls.append(prompt)
        return (130 if prompt == "first" else 0), session_id

    monkeypatch.setattr(repl, "_read_prompt", fake_read_prompt)
    monkeypatch.setattr(repl, "_create_prompt_session", lambda: None)
    monkeypatch.setattr(repl, "_run_worker", fake_run_worker)
    monkeypatch.setattr(repl, "_resolve_configured_model_name", lambda: "model")

    assert await repl.run_repl(_args()) == 0
    assert calls == ["first", "second"]
    assert "已中断当前指令，可以继续输入" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_repl_interrupts_only_current_prompt_and_continues(
    monkeypatch,
    capsys,
) -> None:
    reads = 0

    async def fake_read_prompt(_session) -> str:
        nonlocal reads
        reads += 1
        if reads == 1:
            raise asyncio.CancelledError
        return "/exit"

    monkeypatch.setattr(repl, "_read_prompt", fake_read_prompt)
    monkeypatch.setattr(repl, "_create_prompt_session", lambda: None)
    monkeypatch.setattr(repl, "_resolve_configured_model_name", lambda: "model")

    assert await repl.run_repl(_args()) == 0
    assert reads == 2
    assert "已取消当前输入，可以继续输入" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_repl_refreshes_display_metadata_between_turns(monkeypatch) -> None:
    prompts = iter(("first", "/exit"))
    models = iter(("initial", "first-turn", "second-turn"))
    seen: list[str] = []

    async def fake_read_prompt(_session) -> str:
        return next(prompts)

    async def fake_run_worker(args, *, prompt: str, session_id: str | None):
        return 0, session_id

    class FakeUI:
        def startup(self, **_kwargs) -> None:
            return

        def status(self, **kwargs) -> None:
            seen.append(kwargs["model_name"])

    monkeypatch.setattr(repl, "_read_prompt", fake_read_prompt)
    monkeypatch.setattr(repl, "_create_prompt_session", lambda: None)
    monkeypatch.setattr(repl, "_run_worker", fake_run_worker)
    monkeypatch.setattr(repl, "_resolve_configured_model_name", lambda: next(models))
    monkeypatch.setattr(repl, "ProcessCliUI", FakeUI)

    assert await repl.run_repl(_args()) == 0
    assert seen == ["first-turn", "second-turn"]


@pytest.mark.asyncio
async def test_repl_session_lifecycle_commands_use_workers_and_update_state(
    monkeypatch,
) -> None:
    prompts = iter(
        (
            "/new --persist",
            "/continue process_cli_original",
            "/fork copied branch",
            "/delete process_cli_forked",
            "/exit",
        )
    )
    calls: list[tuple[str, str | None, str]] = []

    async def fake_read_prompt(_session) -> str:
        return next(prompts)

    async def fake_run_worker(
        args,
        *,
        prompt: str,
        session_id: str | None,
        operation: str = "chat",
    ):
        calls.append((prompt, session_id, operation))
        if operation == "session.create":
            next_session = "process_cli_created"
            mode, work_mode = "agent.work.normal", "work"
        elif operation == "session.switch":
            next_session = "process_cli_original"
            mode, work_mode = "team.code.normal", "code"
        elif operation == "session.fork":
            next_session = "process_cli_forked"
            mode, work_mode = "team.code.normal", "code"
        else:
            next_session = session_id
            mode, work_mode = args.mode, args.work_mode
        args._last_worker_result = {
            "operation": operation,
            "session_id": next_session or "",
            "mode": mode,
            "work_mode": work_mode,
            "project_dir": "D:/restored-project",
        }
        args.mode = mode
        args.work_mode = work_mode
        return 0, next_session

    async def confirm_delete(_target: str) -> bool:
        return True

    monkeypatch.setattr(repl, "_read_prompt", fake_read_prompt)
    monkeypatch.setattr(repl, "_create_prompt_session", lambda: None)
    monkeypatch.setattr(repl, "_run_worker", fake_run_worker)
    monkeypatch.setattr(repl, "_confirm_delete", confirm_delete)
    monkeypatch.setattr(repl, "_resolve_configured_model_name", lambda: "model")
    args = _args(session="process_cli_initial")

    assert await repl.run_repl(args) == 0
    assert calls == [
        ("--persist", "process_cli_initial", "session.create"),
        ("process_cli_original", "process_cli_created", "session.switch"),
        ("copied branch", "process_cli_original", "session.fork"),
        ("process_cli_forked", "process_cli_forked", "session.delete"),
    ]
    assert args.mode == "team.code.normal"
    assert args.work_mode == "code"


@pytest.mark.asyncio
async def test_stateful_worker_result_restores_mode_work_mode_and_project(
    monkeypatch,
) -> None:
    class FakeProcess:
        returncode = 0

        def __init__(self) -> None:
            self.stderr = asyncio.StreamReader()
            self.stderr.feed_eof()

        async def wait(self) -> int:
            return self.returncode

    async def fake_create_subprocess_exec(*command, **_kwargs):
        command_list = list(command)
        result_path = Path(
            command_list[command_list.index("--_worker-result-file") + 1]
        )
        result_path.write_text(
            """{
              "operation": "session.switch",
              "session_id": "process_cli_target",
              "mode": "agent.work.normal",
              "work_mode": "work",
              "project_dir": "D:/restored-project"
            }""",
            encoding="utf-8",
        )
        return FakeProcess()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)
    args = _args(mode="team.code.normal", work_mode="code")

    result = await repl._run_worker(
        args,
        prompt="process_cli_target",
        session_id="process_cli_current",
        operation="session.switch",
    )

    assert result == (0, "process_cli_target")
    assert args.mode == "agent.work.normal"
    assert args.work_mode == "work"
    assert args.project_dir == "D:/restored-project"


@pytest.mark.asyncio
async def test_session_switch_result_clears_previous_project_binding(
    monkeypatch,
) -> None:
    class FakeProcess:
        returncode = 0

        def __init__(self) -> None:
            self.stderr = asyncio.StreamReader()
            self.stderr.feed_eof()

        async def wait(self) -> int:
            return self.returncode

    async def fake_create_subprocess_exec(*command, **_kwargs):
        command_list = list(command)
        result_path = Path(
            command_list[command_list.index("--_worker-result-file") + 1]
        )
        result_path.write_text(
            """{
              "operation": "session.switch",
              "session_id": "process_cli_projectless",
              "mode": "agent.work.normal",
              "work_mode": "work",
              "project_dir": ""
            }""",
            encoding="utf-8",
        )
        return FakeProcess()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)
    args = _args(project_dir="D:/previous-project")

    result = await repl._run_worker(
        args,
        prompt="process_cli_projectless",
        session_id="process_cli_current",
        operation="session.switch",
    )

    assert result == (0, "process_cli_projectless")
    assert args.project_dir == ""


@pytest.mark.asyncio
async def test_successful_stateful_worker_without_result_is_reported_as_failure(
    monkeypatch,
    capsys,
) -> None:
    class FakeProcess:
        returncode = 0

        def __init__(self) -> None:
            self.stderr = asyncio.StreamReader()
            self.stderr.feed_eof()

        async def wait(self) -> int:
            return self.returncode

    async def fake_create_subprocess_exec(*_command, **_kwargs):
        return FakeProcess()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)

    result = await repl._run_worker(
        _args(),
        prompt="process_cli_target",
        session_id="process_cli_current",
        operation="session.switch",
    )

    assert result == (1, "process_cli_current")
    assert "Session" in capsys.readouterr().err


def test_mode_switch_rejects_cross_environment_and_keeps_binding() -> None:
    class NoticeUI:
        def notice(self, _message: str) -> None:
            return

    args = _args(mode="team.code.normal", work_mode="code")

    display_mode = repl._handle_mode_command(
        args,
        arguments="agent.work",
        display_mode="team.code",
        ui=NoticeUI(),
    )

    assert display_mode == "team.code"
    assert args.mode == "team.code.normal"
    assert args.work_mode == "code"


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["agent", "team"])
async def test_repl_role_alias_can_leave_minimal_in_code_environment(monkeypatch, capsys, role):
    prompts = iter((f"/mode {role}", "hello", "/exit"))
    calls = []

    async def fake_read_prompt(_session):
        return next(prompts)

    async def fake_run_worker(args, *, prompt, session_id):
        command = repl._worker_command(
            args, prompt_file="prompt.txt", session_id=session_id,
            session_result_file="session.txt",
        )
        parsed = build_parser().parse_args(command[3:])
        calls.append((prompt, parsed.mode, resolve_cli_work_mode(parsed.mode, parsed.work_mode)))
        return 0, session_id or "alias-session"

    monkeypatch.setattr(repl, "_read_prompt", fake_read_prompt)
    monkeypatch.setattr(repl, "_create_prompt_session", lambda: None)
    monkeypatch.setattr(repl, "_run_worker", fake_run_worker)
    monkeypatch.setattr(repl, "_resolve_configured_model_name", lambda: "model")
    args = _args(mode="minimal", work_mode="code")

    assert await repl.run_repl(args) == 0
    assert calls == [("hello", f"{role}.code.normal", "code")]
    assert args.mode == f"{role}.code.normal"
    assert args.work_mode == "code"
    assert "请新建对应工作／编码环境的会话后再切换" not in capsys.readouterr().out
