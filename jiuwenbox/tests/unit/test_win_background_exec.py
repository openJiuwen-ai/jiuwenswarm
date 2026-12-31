# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Windows 后台 exec 语义单元测试 (issue #6135).

覆盖 box-server 侧 exec_background / status 同步 / kill 的簿记逻辑,
runner 侧 bg_status / bg_kill 请求处理器簿记, 以及后台退出码单收尾者
(_bg_finalize_exit) 的幂等/认领/句柄单关语义 — 全部走桩, 不触真实
Win32 API; 真路径覆盖由 Windows 实跑测试/E2E 承担.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest

from jiuwenbox.models.sandbox import KillBackgroundJobResult
from jiuwenbox.server.runtime.process import (
    BackgroundJob,
    RuntimeBackgroundExecRequest,
)


def _make_runtime() -> Any:
    from jiuwenbox.server.runtime.process import ProcessRuntime

    return ProcessRuntime()


def _bg_request(job_id: str = "job-1") -> RuntimeBackgroundExecRequest:
    return RuntimeBackgroundExecRequest(
        job_id=job_id,
        command=["bash", "-lc", "echo hi"],
        env=None,
        workdir=None,
        stdin_data=b"",
    )


class _FakeRunnerRuntime:
    """给 WindowsSandboxRuntime 打桩: 替换 runner IPC 往返与平台判断."""

    def __init__(self, responses: dict[str, Any] | None = None,
                 raise_exc: Exception | None = None) -> None:
        self.runtime = _make_runtime()
        self.runtime._win_runners["sb-1"] = {
            "control_port": 55555,
            "control_token": "tok",
            "process_handle": 1,
        }
        self.responses = responses or {}
        self.raise_exc = raise_exc
        self.calls: list[tuple[str, dict]] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        runtime = self.runtime
        test = self

        def fake_roundtrip(control_port, request_type, payload, body_bytes,
                           want_body, read_timeout=None, control_token=None):
            test.calls.append((request_type, payload))
            if test.raise_exc is not None:
                raise test.raise_exc
            response = test.responses.get(request_type, {"ok": True})
            return response, b""

        monkeypatch.setattr(runtime, "_win_roundtrip_blocking", staticmethod(fake_roundtrip))


class TestExecBackgroundWindows:
    def test_start_registers_job_and_returns_running(self, monkeypatch):
        fake = _FakeRunnerRuntime({
            "exec_background": {
                "ok": True, "started": True, "pid": 4321, "running": True,
                "log_path": "C:\\logs\\bg-job-1.log",
            },
        })
        fake.install(monkeypatch)

        async def run():
            return await fake.runtime._exec_background_windows("sb-1", _bg_request())

        result = asyncio.run(run())
        assert result.started is True
        assert result.running is True
        assert result.pid == 4321
        job = fake.runtime._background_jobs_for_sandbox("sb-1")["job-1"]
        assert job.pid == 4321
        assert job.exit_code is None
        # runner 返回的 log_path 不得丢弃 (输出取回依据).
        assert job.log_path == "C:\\logs\\bg-job-1.log"

    def test_start_failure_returns_started_false(self, monkeypatch):
        fake = _FakeRunnerRuntime({
            "exec_background": {"ok": False, "error": "background job 'job-1' already exists"},
        })
        fake.install(monkeypatch)

        async def run():
            return await fake.runtime._exec_background_windows("sb-1", _bg_request())

        result = asyncio.run(run())
        assert result.started is False
        assert "already exists" in (result.error_message or "")

    def test_runner_missing_returns_started_false(self, monkeypatch):
        runtime = _make_runtime()  # 无 runner 注册
        result = asyncio.run(
            runtime._exec_background_windows("sb-x", _bg_request()),
        )
        assert result.started is False
        assert result.error_message

    def test_ipc_failure_returns_started_false(self, monkeypatch):
        fake = _FakeRunnerRuntime(raise_exc=OSError("conn refused"))
        fake.install(monkeypatch)

        async def run():
            return await fake.runtime._exec_background_windows("sb-1", _bg_request())

        result = asyncio.run(run())
        assert result.started is False
        assert "runner IPC failure" in (result.error_message or "")


class TestSyncBackgroundJobWindows:
    def test_running_job_sync_keeps_exit_code_none(self, monkeypatch):
        fake = _FakeRunnerRuntime({
            "bg_status": {"ok": True, "pid": 4321, "running": True},
        })
        fake.install(monkeypatch)
        job = BackgroundJob(job_id="job-1", sandbox_id="sb-1",
                            command=["cmd"], pid=None, workdir=None)
        assert fake.runtime._sync_background_job_windows("sb-1", job) is True
        assert job.pid == 4321
        assert job.exit_code is None

    def test_finished_job_sync_records_exit_code(self, monkeypatch):
        fake = _FakeRunnerRuntime({
            "bg_status": {"ok": True, "pid": 4321, "running": False, "exit_code": 7},
        })
        fake.install(monkeypatch)
        job = BackgroundJob(job_id="job-1", sandbox_id="sb-1",
                            command=["cmd"], pid=4321, workdir=None)
        assert fake.runtime._sync_background_job_windows("sb-1", job) is True
        assert job.exit_code == 7
        assert job.finished_at is not None

    def test_not_ok_answer_counts_as_verified(self, monkeypatch):
        """runner 答复 (not-ok, 如 job not found) 也算核实成功, 记录不动."""
        fake = _FakeRunnerRuntime({
            "bg_status": {"ok": False, "error": "job 'job-1' not found"},
        })
        fake.install(monkeypatch)
        job = BackgroundJob(job_id="job-1", sandbox_id="sb-1",
                            command=["cmd"], pid=4321, workdir=None)
        assert fake.runtime._sync_background_job_windows("sb-1", job) is True
        assert job.exit_code is None

    def test_ipc_failure_leaves_job_untouched(self, monkeypatch):
        fake = _FakeRunnerRuntime(raise_exc=OSError("down"))
        fake.install(monkeypatch)
        job = BackgroundJob(job_id="job-1", sandbox_id="sb-1",
                            command=["cmd"], pid=4321, workdir=None)
        assert fake.runtime._sync_background_job_windows("sb-1", job) is False
        assert job.exit_code is None

    def test_runner_missing_returns_false(self):
        runtime = _make_runtime()
        job = BackgroundJob(job_id="job-1", sandbox_id="sb-x",
                            command=["cmd"], pid=4321, workdir=None)
        assert runtime._sync_background_job_windows("sb-x", job) is False


class TestKillBackgroundJobWindows:
    def test_kill_success(self, monkeypatch):
        fake = _FakeRunnerRuntime({
            "bg_kill": {"ok": True, "killed": True, "reason": "terminated"},
            "bg_status": {"ok": True, "pid": 4321, "running": False, "exit_code": 1},
        })
        fake.install(monkeypatch)
        job = BackgroundJob(job_id="job-1", sandbox_id="sb-1",
                            command=["cmd"], pid=4321, workdir=None)
        fake.runtime._background_jobs_for_sandbox("sb-1")["job-1"] = job

        async def run():
            return await fake.runtime._kill_background_job_windows(
                "sb-1", job, asyncio.get_running_loop(),
            )

        result = asyncio.run(run())
        assert isinstance(result, KillBackgroundJobResult)
        assert result.killed is True
        assert result.reason == "terminated"
        # bg_kill 响应不携带退出码; kill 后经 bg_status 查询取真实退出码
        # (stub bg_status 带 exit_code=1), 与 Linux 路径语义对齐.
        assert result.exit_code == 1
        assert ("bg_kill", {"job_id": "job-1"}) in fake.calls

    def test_kill_ipc_failure_reports_permission_denied(self, monkeypatch):
        fake = _FakeRunnerRuntime(raise_exc=OSError("down"))
        fake.install(monkeypatch)
        job = BackgroundJob(job_id="job-1", sandbox_id="sb-1",
                            command=["cmd"], pid=4321, workdir=None)

        async def run():
            return await fake.runtime._kill_background_job_windows(
                "sb-1", job, asyncio.get_running_loop(),
            )

        result = asyncio.run(run())
        assert result.killed is False
        assert result.reason == "permission_denied"

    def test_kill_runner_missing(self, monkeypatch):
        runtime = _make_runtime()
        job = BackgroundJob(job_id="job-1", sandbox_id="sb-x",
                            command=["cmd"], pid=4321, workdir=None)

        async def run():
            return await runtime._kill_background_job_windows(
                "sb-x", job, asyncio.get_running_loop(),
            )

        result = asyncio.run(run())
        assert result.killed is False
        assert result.reason == "permission_denied"


class _ResponseRecorder:
    """桩掉 win_exec._send_response, 直接捕获响应 dict."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import jiuwenbox.supervisor.win_exec as we

        self.sent: dict[str, Any] = {}
        monkeypatch.setattr(
            we, "_send_response", lambda _conn, payload: self.sent.update(payload),
        )


class _FakeKernel32:
    """桩掉 get_kernel32, 记录关键 Win32 调用 (轮询/关闭/终止/管道)."""

    def __init__(self, exit_code: int = 259, terminate_ok: int = 1) -> None:
        self.exit_code = exit_code
        self.terminate_ok = terminate_ok
        self.closed: list[int] = []
        self.terminated: list[int] = []
        self.get_calls = 0

    def GetExitCodeProcess(self, _handle, byref_out):
        self.get_calls += 1
        byref_out._obj.value = self.exit_code
        return 1

    def CloseHandle(self, handle):
        self.closed.append(handle.value or 0)
        return 1

    def TerminateProcess(self, handle, _code):
        self.terminated.append(handle.value or 0)
        return self.terminate_ok

    def CreatePipe(self, readref, writeref, _sa, _size):
        readref._obj.value = 111
        writeref._obj.value = 222
        return 1

    def CreateFileW(self, *_args):
        return 333

    def SetFilePointer(self, *_args):
        return 0

    def SetHandleInformation(self, *_args):
        return 1

    def WaitForSingleObject(self, _handle, _ms):
        return 0


def _bg_record(proc_handle: int = 111, job_handle: int = 42,
               exit_code: int | None = None) -> dict[str, Any]:
    return {
        "job_id": "job-1", "pid": 111, "proc_handle": proc_handle,
        "job_handle": job_handle, "command": ["cmd"], "log_path": "x.log",
        "started_at": 0.0, "finished_at": None, "exit_code": exit_code,
        "finalizing": False,
    }


class TestRunnerBgHandlers:
    """runner 侧 bg_status / bg_kill 处理器簿记 (桩掉收尾与响应发送)."""

    def _make_state(self):
        from jiuwenbox.supervisor.win_exec import _WinRunnerState

        return _WinRunnerState()

    def test_bg_status_running_then_finished(self, monkeypatch):
        import jiuwenbox.supervisor.win_exec as we

        state = self._make_state()
        record = _bg_record(proc_handle=999, job_handle=0)
        state.bg_jobs["job-1"] = record
        monkeypatch.setattr(
            we, "_bg_finalize_exit", lambda s, r, exited_hint=False: None,
        )
        rec = _ResponseRecorder(monkeypatch)
        we._handle_bg_status_request(None, {"job_id": "job-1"}, state)
        assert rec.sent["running"] is True
        assert "exit_code" not in rec.sent
        # registry 条目永不替换 (原地更新协议).
        assert state.bg_jobs["job-1"] is record

        monkeypatch.setattr(
            we, "_bg_finalize_exit", lambda s, r, exited_hint=False: 5,
        )
        rec2 = _ResponseRecorder(monkeypatch)
        we._handle_bg_status_request(None, {"job_id": "job-1"}, state)
        assert rec2.sent["running"] is False
        assert rec2.sent["exit_code"] == 5
        assert state.bg_jobs["job-1"] is record

    def test_bg_status_unknown_job(self, monkeypatch):
        import jiuwenbox.supervisor.win_exec as we

        state = self._make_state()
        rec = _ResponseRecorder(monkeypatch)
        we._handle_bg_status_request(None, {"job_id": "nope"}, state)
        assert rec.sent["ok"] is False

    def test_bg_kill_uses_job_tree(self, monkeypatch):
        import jiuwenbox.supervisor.win_exec as we

        state = self._make_state()
        state.bg_jobs["job-1"] = _bg_record(proc_handle=999, job_handle=42)
        monkeypatch.setattr(
            we, "_bg_finalize_exit", lambda s, r, exited_hint=False: None,
        )
        killed = {}
        monkeypatch.setattr(
            "jiuwenbox.supervisor.win_job.terminate_job_tree",
            lambda handle: killed.setdefault("handle", handle),
        )
        fake_k = _FakeKernel32()
        monkeypatch.setattr(we, "get_kernel32", lambda: fake_k)
        rec = _ResponseRecorder(monkeypatch)
        we._handle_bg_kill_request(None, {"job_id": "job-1"}, state)
        assert killed.get("handle") == 42
        assert rec.sent["killed"] is True
        assert rec.sent["reason"] == "terminated"
        # kill 即收尾者: 认领取走句柄 -> 提交退出码 -> 关句柄 -> 清认领.
        record = state.bg_jobs["job-1"]
        assert record["exit_code"] == 1
        assert record["finished_at"] is not None
        assert record["proc_handle"] == 0
        assert record["job_handle"] == 0
        assert record.get("finalizing") is False
        assert fake_k.closed == [999, 42]

    def test_bg_kill_finalize_in_progress_reports_honestly(self, monkeypatch):
        import jiuwenbox.supervisor.win_exec as we

        state = self._make_state()
        record = _bg_record()
        record["finalizing"] = True  # 模拟他人 (monitor) 正在收尾
        state.bg_jobs["job-1"] = record
        monkeypatch.setattr(
            we, "_bg_finalize_exit", lambda s, r, exited_hint=False: None,
        )
        monkeypatch.setattr(we, "_BG_KILL_BUSY_RETRY_INTERVAL", 0.001)
        rec = _ResponseRecorder(monkeypatch)
        we._handle_bg_kill_request(None, {"job_id": "job-1"}, state)
        assert rec.sent["ok"] is False
        assert rec.sent["reason"] == "finalize_in_progress"
        # 句柄未被认领取走.
        assert record["proc_handle"] == 111
        assert record["job_handle"] == 42

    def test_bg_kill_terminate_failure_restores_handles(self, monkeypatch):
        import ctypes

        import jiuwenbox.supervisor.win_exec as we

        state = self._make_state()
        record = _bg_record(proc_handle=999, job_handle=0)
        state.bg_jobs["job-1"] = record
        monkeypatch.setattr(
            we, "_bg_finalize_exit", lambda s, r, exited_hint=False: None,
        )
        fake_k = _FakeKernel32(terminate_ok=0)
        monkeypatch.setattr(we, "get_kernel32", lambda: fake_k)
        # ctypes.get_last_error 为 Windows CPython 独有; Linux 单测入口
        # 无此属性, mock 之并锁住失败文案格式 (评审 Must Fix).
        monkeypatch.setattr(ctypes, "get_last_error", lambda: 87, raising=False)
        rec = _ResponseRecorder(monkeypatch)
        we._handle_bg_kill_request(None, {"job_id": "job-1"}, state)
        assert rec.sent["ok"] is False
        assert rec.sent["reason"] == "TerminateProcess failed: WinError 87"
        # 句柄归还, 恢复可终止状态.
        assert record["proc_handle"] == 999
        assert record.get("finalizing") is False
        assert fake_k.terminated == [999]

    def test_bg_kill_already_exited(self, monkeypatch):
        import jiuwenbox.supervisor.win_exec as we

        state = self._make_state()
        state.bg_jobs["job-1"] = _bg_record(proc_handle=0, job_handle=0, exit_code=0)
        rec = _ResponseRecorder(monkeypatch)
        we._handle_bg_kill_request(None, {"job_id": "job-1"}, state)
        assert rec.sent["killed"] is False
        assert rec.sent["reason"] == "already_exited"
        assert rec.sent["exit_code"] == 0


class TestBgFinalizeExit:
    """_bg_finalize_exit 单收尾者语义 (fake kernel32, 不触真实 Win32 API)."""

    def _make_state(self):
        from jiuwenbox.supervisor.win_exec import _WinRunnerState

        return _WinRunnerState()

    def test_finalize_commits_once_and_single_close(self, monkeypatch):
        import jiuwenbox.supervisor.win_exec as we

        fake = _FakeKernel32(exit_code=7)
        monkeypatch.setattr(we, "get_kernel32", lambda: fake)
        state = self._make_state()
        record = _bg_record()
        state.bg_jobs["job-1"] = record
        assert we._bg_finalize_exit(state, record) == 7
        assert record["exit_code"] == 7
        assert record["finished_at"] is not None
        assert record["proc_handle"] == 0
        assert record["job_handle"] == 0
        assert record.get("finalizing") is False
        # proc + job 句柄各关一次, 由收尾者单方关闭.
        assert fake.closed == [111, 42]
        # 幂等: 二次调用走快路径, 不再轮询/关句柄.
        assert we._bg_finalize_exit(state, record) == 7
        assert fake.closed == [111, 42]
        assert fake.get_calls == 1

    def test_finalize_still_active_vs_exited_hint(self, monkeypatch):
        import jiuwenbox.supervisor.win_exec as we

        fake = _FakeKernel32(exit_code=259)  # STILL_ACTIVE
        monkeypatch.setattr(we, "get_kernel32", lambda: fake)
        state = self._make_state()
        record = _bg_record()
        state.bg_jobs["job-1"] = record
        # 无 hint (status 轮询): 259 视为仍在运行, 不关句柄, 认领释放.
        assert we._bg_finalize_exit(state, record) is None
        assert record["exit_code"] is None
        assert record.get("finalizing") is False
        assert fake.closed == []
        # hint=True (monitor 路径, Wait 已证明退出): 259 按真实退出码收尾.
        assert we._bg_finalize_exit(state, record, exited_hint=True) == 259
        assert record["exit_code"] == 259
        assert fake.closed == [111, 42]

    def test_finalize_claim_blocks_concurrent_finalizer(self, monkeypatch):
        import jiuwenbox.supervisor.win_exec as we

        fake = _FakeKernel32(exit_code=3)
        monkeypatch.setattr(we, "get_kernel32", lambda: fake)
        state = self._make_state()
        record = _bg_record()
        state.bg_jobs["job-1"] = record
        record["finalizing"] = True  # 模拟他人 (monitor) 正在收尾
        assert we._bg_finalize_exit(state, record) is None
        assert fake.get_calls == 0
        assert fake.closed == []


class TestRunnerExecBackgroundRequest:
    """runner 侧 exec_background 处理器: 失败清理与 stdin 后置语义."""

    def test_spawn_failure_cleans_up(self, monkeypatch):
        """spawn 失败: 释放 job_id 占位 + 关 Job/日志/管道句柄, 不写 stdin."""
        import jiuwenbox.supervisor.win_exec as we

        state = TestRunnerBgHandlers._make_state(TestRunnerBgHandlers())
        monkeypatch.setattr(we, "_get_runner_primary_token", lambda: 1)

        def _fail_spawn(*_args, **_kwargs):
            raise OSError("spawn fail")

        monkeypatch.setattr(we, "_create_process_as_user", _fail_spawn)
        monkeypatch.setattr(
            "jiuwenbox.supervisor.win_job.create_background_job", lambda: 54321,
        )
        monkeypatch.setattr(
            "jiuwenbox.supervisor.win_job.assign_process_by_pid", lambda h, p: None,
        )
        fake_k = _FakeKernel32()
        monkeypatch.setattr(we, "get_kernel32", lambda: fake_k)
        rec = _ResponseRecorder(monkeypatch)
        with pytest.raises(OSError):
            we._handle_exec_background_request(
                None, {"job_id": "job-x", "command": ["cmd"], "stdin_size": 0},
                ".", b"", state,
            )
        # 顶层兜底才发错误响应, 处理器自身不发.
        assert rec.sent == {}
        # 占位已释放.
        assert "job-x" not in state.bg_jobs
        # Job 句柄不泄漏 + 日志/管道句柄全关 (无 stdin -> 写端也关);
        # 含 spawn 内层 finally 关闭的 primary token 副本 (1).
        assert set(fake_k.closed) == {1, 54321, 333, 111, 222}

    def test_stdin_written_after_response(self, monkeypatch):
        """stdin 透传在响应发出之后、由独立线程执行 (写端所有权移交)."""
        import threading

        import jiuwenbox.supervisor.win_exec as we

        state = TestRunnerBgHandlers._make_state(TestRunnerBgHandlers())
        monkeypatch.setattr(we, "_get_runner_primary_token", lambda: 1)
        monkeypatch.setattr(we, "_create_process_as_user", lambda *a, **k: (777, 888))
        monkeypatch.setattr(
            "jiuwenbox.supervisor.win_job.create_background_job", lambda: 54321,
        )
        monkeypatch.setattr(
            "jiuwenbox.supervisor.win_job.assign_process_by_pid", lambda h, p: None,
        )
        fake_k = _FakeKernel32()
        monkeypatch.setattr(we, "get_kernel32", lambda: fake_k)

        written: dict = {}
        evt = threading.Event()

        def fake_write_stdin(handle, data, job_id):
            written.update({"handle": handle, "data": data, "job": job_id})
            evt.set()

        monkeypatch.setattr(we, "_bg_write_stdin", fake_write_stdin)
        rec = _ResponseRecorder(monkeypatch)
        we._handle_exec_background_request(
            None, {"job_id": "job-s", "command": ["cmd"], "stdin_size": 3},
            ".", b"abc", state,
        )
        # 启动响应不依赖 stdin 写入 (handler 同步路径内已发出).
        assert rec.sent.get("ok") is True
        assert rec.sent.get("started") is True
        assert rec.sent.get("pid") == 777
        assert evt.wait(timeout=2.0)
        assert written["data"] == b"abc"
        assert written["job"] == "job-s"
        assert written["handle"] == 222
        record = state.bg_jobs["job-s"]
        assert record["pid"] == 777
        # 写端所有权移交 writer 线程, handler 不关写端 (222 不出现在关闭列表).
        assert 222 not in fake_k.closed


class TestStopBackgroundJobsWindows:
    def _make_jobs(self, runtime):
        job = BackgroundJob(job_id="job-1", sandbox_id="sb-1",
                            command=["cmd"], pid=1, workdir=None)
        runtime._background_jobs_for_sandbox("sb-1")["job-1"] = job
        return job

    def test_stop_returns_once_all_exited(self, monkeypatch):
        fake = _FakeRunnerRuntime({
            "bg_kill": {"ok": True, "killed": True, "reason": "terminated"},
            "bg_status": {"ok": True, "pid": 1, "running": False, "exit_code": 1},
        })
        fake.install(monkeypatch)
        job = self._make_jobs(fake.runtime)

        async def run():
            await fake.runtime._stop_background_jobs_windows(
                "sb-1", {"job-1": job}, timeout=5.0,
            )

        asyncio.run(run())
        assert job.exit_code == 1

    def test_stop_runner_unreachable_returns_promptly(self, monkeypatch):
        fake = _FakeRunnerRuntime(raise_exc=OSError("down"))
        fake.install(monkeypatch)
        job = self._make_jobs(fake.runtime)
        t0 = time.monotonic()

        async def run():
            await fake.runtime._stop_background_jobs_windows(
                "sb-1", {"job-1": job}, timeout=5.0,
            )

        asyncio.run(run())
        # runner 不可达立即放弃等待, 不拖满超时 (评审 P3).
        assert time.monotonic() - t0 < 1.0
        assert job.exit_code is None
