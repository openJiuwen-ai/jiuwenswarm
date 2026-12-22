# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Real rusty_v8 PyO3 P0 acceptance tests (PTC-V-01, V-03, V-04, V-05, V-06, V-07, V-11, V-19)."""

from __future__ import annotations

import asyncio
import sys
import threading
import time
from typing import Any

import pytest

from tests._support.ptc_test_gate import ptc_tests_enabled

from jiuwenswarm.agents.harness.ptc.config import PTC_GATEWAY_SUPPORTED

if not ptc_tests_enabled() or not PTC_GATEWAY_SUPPORTED:
    pytest.skip(
        "PTC unit tests require JIUWENSWARM_PTC_ENABLED=true and gateway PTC support",
        allow_module_level=True,
    )

pytestmark = pytest.mark.ptc

from jiuwenswarm.agents.harness.ptc.config import PTCConfig, PTC_NATIVE_RUNTIME_UNAVAILABLE
from jiuwenswarm.agents.harness.ptc.manager import (
    ACTIVE_RUN_EXISTS,
    RUN_NOT_FOUND,
    PTCExecutionContext,
    PTCScriptRunManager,
    ScriptRunStatus,
)
from jiuwenswarm.agents.harness.ptc.rail import PTCRail
from jiuwenswarm.agents.harness.ptc.runtime.inprocess_v8_runtime import InProcessV8Runtime


class _FakeToolInterruptException(Exception):
    """Simulates AgentCore ToolInterruptException triggering ASK."""


_FakeToolInterruptException.__name__ = "ToolInterruptException"


def _make_ctx(
    session_id: str,
    *,
    tool_names: tuple[str, ...],
    executor: Any,
    config: PTCConfig | None = None,
) -> PTCExecutionContext:
    return PTCExecutionContext(
        session_id=session_id,
        tool_names=tool_names,
        all_tools=tuple({"name": n, "category": "test", "description": n} for n in tool_names),
        executor=executor,
        config=config or PTCConfig(enabled=True),
    )


@pytest.mark.asyncio
async def test_ptc_v01_missing_native_runtime_returns_explicit_error(monkeypatch):
    """INV-01 / harmony compatibility: absent native extension returns explicit error."""
    runtime = InProcessV8Runtime()

    def _raise_import_error(name: str):
        raise ImportError(f"No module named {name!r}")

    monkeypatch.setattr("importlib.import_module", _raise_import_error)
    mgr = PTCScriptRunManager(runtime=runtime)

    async def _exec(name: str, args: dict[str, Any]) -> Any:
        return {}

    res = await mgr.start_run(
        "sess-harmony",
        code="return 1;",
        description="check missing runtime",
        ctx=_make_ctx("sess-harmony", tool_names=("echo",), executor=_exec),
    )
    assert res.ok is False
    assert res.error_code == PTC_NATIVE_RUNTIME_UNAVAILABLE
    assert PTC_NATIVE_RUNTIME_UNAVAILABLE in res.rendered_text


@pytest.mark.asyncio
async def test_ptc_v03_native_direct_async_handlers_and_full_manager_flow():
    """PTC-V-03: pre-registered Python async handlers invoked directly from JS await tools.*."""
    import jiuwenswarm_ptc_v8

    # 1) Native layer: register_tool with independent Python async handlers
    native = jiuwenswarm_ptc_v8.NativeV8Session(memory_limit_mb=64, oom_headroom_mb=8)

    async def async_step_a(args: dict[str, Any]) -> dict[str, Any]:
        await asyncio.sleep(0.01)
        return {"val": args["x"] * 2}

    async def async_step_b(args: dict[str, Any]) -> dict[str, Any]:
        await asyncio.sleep(0.01)
        return {"final": args["v"] + 10}

    native.register_tool("step_a", async_step_a)
    native.register_tool("step_b", async_step_b)
    loop = asyncio.get_running_loop()
    done_fut = loop.create_future()
    native.start(
        loop,
        "const a = await tools.step_a({x: 16}); const b = await tools.step_b({v: a.val}); return b.final;",
        "[]",
        lambda outcome: done_fut.set_result(outcome),
    )
    outcome = await done_fut
    await asyncio.to_thread(native.close)
    assert outcome.ok is True
    assert outcome.return_value_json == "42"
    assert outcome.v8_init_ms >= 0.0
    assert outcome.v8_heap_peak_bytes > 0

    # 2) Full PTCScriptRunManager + InProcessV8Runtime + PTCSubCallBridge (5-step loop)
    calls: list[tuple[str, dict[str, Any]]] = []

    async def executor(tool_name: str, args: dict[str, Any]) -> Any:
        calls.append((tool_name, args))
        await asyncio.sleep(0.005)
        if tool_name == "read_file":
            return {"path": args["file_path"], "lines": [f"MATCH:{args['file_path']}", "noise"]}
        return {"ok": True}

    mgr = PTCScriptRunManager(runtime=InProcessV8Runtime())
    code = """
    const files = ["a.py", "b.py", "c.py", "d.py", "e.py"];
    const matches = [];
    for (const f of files) {
      const res = await tools.read_file({ file_path: f });
      matches.push(res.lines.filter(l => l.startsWith("MATCH:"))[0]);
    }
    console.info("info-check", matches.length);
    console.log("scanned", matches.length);
    return { count: matches.length, first: matches[0], last: matches[4] };
    """
    res = await mgr.start_run(
        "sess-v03",
        code=code,
        description="scan 5 files and aggregate",
        ctx=_make_ctx("sess-v03", tool_names=("read_file",), executor=executor),
    )
    assert res.ok is True
    assert res.status == ScriptRunStatus.COMPLETED
    assert len(calls) == 5
    assert "info-check 5" in res.rendered_text
    assert "scanned 5" in res.rendered_text
    assert '"count": 5' in res.rendered_text or '"count":5' in res.rendered_text
    assert mgr.get_active_handler("sess-v03") is None


@pytest.mark.asyncio
async def test_ptc_v04_yield_control_wait_code_and_early_terminate():
    """PTC-V-04: yield_control incremental deltas + wait_code continue and terminate=true."""
    gate = asyncio.Event()

    async def slow_tool(tool_name: str, args: dict[str, Any]) -> Any:
        if args.get("wait"):
            await gate.wait()
        return {"step": args.get("step", 0)}

    mgr = PTCScriptRunManager(runtime=InProcessV8Runtime())
    code = """
    console.log("phase-1");
    await yield_control();
    await tools.step({ step: 1, wait: true });
    console.log("phase-2");
    return "all-done";
    """
    first = await mgr.start_run(
        "sess-v04",
        code=code,
        description="phased workflow with yield",
        yield_time_ms=5000,
        ctx=_make_ctx("sess-v04", tool_names=("step",), executor=slow_tool),
    )
    assert first.ok is True
    assert first.status == ScriptRunStatus.YIELDED
    assert "phase-1" in first.rendered_text
    assert "phase-2" not in first.rendered_text
    assert mgr.get_active_handler("sess-v04") is not None

    gate.set()
    second = await mgr.wait_run("sess-v04", run_id=first.run_id, yield_time_ms=5000)
    assert second.ok is True
    assert second.status == ScriptRunStatus.COMPLETED
    assert "phase-1" not in second.rendered_text  # incremental delta only
    assert "phase-2" in second.rendered_text
    assert "all-done" in second.rendered_text
    assert mgr.get_active_handler("sess-v04") is None

    # Unknown run_id returns RUN_NOT_FOUND
    missing = await mgr.wait_run("sess-v04", run_id="ptc_does_not_exist")
    assert missing.ok is False
    assert missing.error_code == RUN_NOT_FOUND

    # Early termination via wait_code(terminate=True)
    forever_gate = asyncio.Event()

    async def hanging_tool(tool_name: str, args: dict[str, Any]) -> Any:
        await forever_gate.wait()
        return {}

    r_yield = await mgr.start_run(
        "sess-v04-stop",
        code='console.log("before-stop"); await yield_control(); await tools.hang({});',
        description="stop early",
        yield_time_ms=5000,
        ctx=_make_ctx("sess-v04-stop", tool_names=("hang",), executor=hanging_tool),
    )
    assert r_yield.status == ScriptRunStatus.YIELDED
    r_stop = await mgr.wait_run("sess-v04-stop", run_id=r_yield.run_id, terminate=True)
    assert r_stop.status == ScriptRunStatus.CANCELLED
    assert mgr.get_active_handler("sess-v04-stop") is None


@pytest.mark.asyncio
async def test_ptc_v05_infinite_loop_oom_guard_arraybuffer_and_isolate_hygiene():
    """PTC-V-05: infinite loop interrupt, non-blocking event loop, OOM & ArrayBuffer guards, clean Isolate."""
    mgr = PTCScriptRunManager(runtime=InProcessV8Runtime())

    async def noop(name: str, args: dict[str, Any]) -> Any:
        return {}

    # 1) Infinite loop must NOT block host asyncio event loop and must interrupt within < 1s
    heartbeat_gaps: list[float] = []
    stop_hb = False

    async def heartbeat() -> None:
        last = time.monotonic()
        while not stop_hb:
            await asyncio.sleep(0.02)
            now = time.monotonic()
            heartbeat_gaps.append(now - last)
            last = now

    hb_task = asyncio.create_task(heartbeat())
    try:
        res_loop = await mgr.start_run(
            "sess-loop",
            code="while (true) {}",
            description="infinite loop test",
            yield_time_ms=1000,
            ctx=_make_ctx("sess-loop", tool_names=(), executor=noop),
        )
        assert res_loop.status == ScriptRunStatus.YIELDED
        t0 = time.monotonic()
        res_term = await mgr.wait_run("sess-loop", run_id=res_loop.run_id, terminate=True)
        elapsed = time.monotonic() - t0
        assert res_term.status == ScriptRunStatus.CANCELLED
        assert elapsed < 1.5
    finally:
        stop_hb = True
        await hb_task

    assert heartbeat_gaps and max(heartbeat_gaps) < 0.25

    # 2) JS heap OOM soft-termination (64 MB limit + 8 MB headroom) -> host survives!
    small_cfg = PTCConfig(enabled=True, v8_hard_memory_limit_mb=64, v8_oom_headroom_mb=8)
    oom_code = """
    const arr = [];
    while (true) {
      arr.push("x".repeat(1024 * 1024));
    }
    """
    res_oom = await mgr.start_run(
        "sess-oom",
        code=oom_code,
        description="heap oom guard",
        yield_time_ms=10000,
        ctx=_make_ctx("sess-oom", tool_names=(), executor=noop, config=small_cfg),
    )
    assert res_oom.ok is False
    assert res_oom.status == ScriptRunStatus.FAILED
    assert res_oom.metrics.oom_terminated is True
    assert "MemoryLimitError" in res_oom.rendered_text

    # 3) Off-heap ArrayBuffer quota guard -> RangeError, host survives!
    ab_code = """
    try {
      const buf = new Uint8Array(128 * 1024 * 1024);
      return "unexpected-" + buf.length;
    } catch (e) {
      return "caught:" + e.name;
    }
    """
    res_ab = await mgr.start_run(
        "sess-ab",
        code=ab_code,
        description="arraybuffer quota guard",
        ctx=_make_ctx("sess-ab", tool_names=(), executor=noop, config=small_cfg),
    )
    assert res_ab.ok is True
    assert "caught:RangeError" in res_ab.rendered_text

    # 4) Clean per-run Isolate (zero global state leakage) + thread cleanup
    r1 = await mgr.start_run(
        "sess-clean",
        code='globalThis.__leak = "secret"; return globalThis.__leak;',
        description="set global",
        ctx=_make_ctx("sess-clean", tool_names=(), executor=noop),
    )
    assert r1.ok is True
    r2 = await mgr.start_run(
        "sess-clean",
        code="return typeof globalThis.__leak;",
        description="verify clean isolate",
        ctx=_make_ctx("sess-clean", tool_names=(), executor=noop),
    )
    assert r2.ok is True
    assert "undefined" in r2.rendered_text

    # 5) Dangling unresolvable Promise deadlock detection
    r_dead = await mgr.start_run(
        "sess-deadlock",
        code="await new Promise(() => {});",
        description="dangling promise",
        ctx=_make_ctx("sess-deadlock", tool_names=(), executor=noop),
    )
    assert r_dead.ok is False
    assert "DeadlockError" in r_dead.rendered_text
    # Ensure no lingering ptc-v8-isolate threads remain
    v8_threads = [t for t in threading.enumerate() if t.name == "ptc-v8-isolate"]
    assert len(v8_threads) == 0


@pytest.mark.asyncio
async def test_ptc_v06_single_active_run_and_promise_all_concurrency_cap():
    """PTC-V-06: ACTIVE_RUN_EXISTS on concurrent run_code + semaphore caps Promise.all at 8."""
    mgr = PTCScriptRunManager(runtime=InProcessV8Runtime())
    hold = asyncio.Event()

    async def slow(name: str, args: dict[str, Any]) -> Any:
        await hold.wait()
        return {"ok": True}

    first = await mgr.start_run(
        "sess-mutex",
        code="await yield_control(); await tools.slow({});",
        description="first active run",
        yield_time_ms=5000,
        ctx=_make_ctx("sess-mutex", tool_names=("slow",), executor=slow),
    )
    assert first.status == ScriptRunStatus.YIELDED

    second = await mgr.start_run(
        "sess-mutex",
        code="return 1;",
        description="second conflicting run",
        ctx=_make_ctx("sess-mutex", tool_names=("slow",), executor=slow),
    )
    assert second.ok is False
    assert second.error_code == ACTIVE_RUN_EXISTS
    assert second.run_id == first.run_id

    await mgr.cleanup_session("sess-mutex", reason="test_done")

    # Promise.all with 16 concurrent sub-calls must keep active concurrency <= 8
    in_flight = 0
    peak = 0

    async def tracked(name: str, args: dict[str, Any]) -> Any:
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        try:
            await asyncio.sleep(0.03)
            return args["i"]
        finally:
            in_flight -= 1

    res = await mgr.start_run(
        "sess-cap",
        code="const items = await Promise.all(Array.from({length: 16}, (_, i) => tools.work({i}))); return items.length;",
        description="16 parallel calls capped at 8",
        ctx=_make_ctx("sess-cap", tool_names=("work",), executor=tracked),
    )
    assert res.ok is True
    assert "16" in res.rendered_text
    assert 1 < peak <= 8


@pytest.mark.asyncio
async def test_ptc_helpers_map_concurrent_reports_soft_error_as_failed_item():
    """Soft ``[ERROR]:`` tool results must reject before helpers/store see them as successes."""
    mgr = PTCScriptRunManager(runtime=InProcessV8Runtime())

    async def fetch(name: str, args: dict[str, Any]) -> Any:
        return "[ERROR]: budget_exhausted"

    res = await mgr.start_run(
        "sess-soft-error",
        code="""
        const batch = await helpers.mapConcurrent(
          ["https://example.test/page"],
          url => tools.fetch_webpage({ url }),
          8
        );
        return batch;
        """,
        description="classify soft fetch errors",
        ctx=_make_ctx("sess-soft-error", tool_names=("fetch_webpage",), executor=fetch),
    )

    assert res.ok is True
    assert '"ok": []' in res.rendered_text
    assert '"failed":' in res.rendered_text
    assert "budget_exhausted" in res.rendered_text
    assert '"value"' not in res.rendered_text


@pytest.mark.asyncio
async def test_ptc_v07_fail_closed_ask_and_excluded_tools():
    """PTC-V-07: unexpected ASK fails closed without ToolInterruptException; Subagent/Multimodal blocked."""
    mgr = PTCScriptRunManager(runtime=InProcessV8Runtime())

    async def ask_triggering_executor(tool_name: str, args: dict[str, Any]) -> Any:
        if tool_name == "bash":
            raise _FakeToolInterruptException("approval needed")
        return {"ok": True}

    code = """
    const out = {};
    try {
      await tools.bash({ command: "rm -rf /tmp/x" });
    } catch (e) {
      out.askName = e.name;
      out.askCode = e.code;
      out.askTool = e.toolName;
    }
    out.hasTaskTool = typeof tools.task_tool !== "undefined";
    out.hasVqa = typeof tools.visual_question_answering !== "undefined";
    try {
      await tools.tool_call({ name: "task_tool", args: {} });
    } catch (e) {
      out.bypassCode = e.code;
    }
    return out;
    """
    res = await mgr.start_run(
        "sess-v07",
        code=code,
        description="verify fail-closed ask and tool exclusion",
        ctx=_make_ctx("sess-v07", tool_names=("bash", "tool_call"), executor=ask_triggering_executor),
    )
    assert res.ok is True
    assert '"askName": "ToolCallError"' in res.rendered_text
    assert '"askCode": "APPROVAL_REQUIRED_UNSUPPORTED"' in res.rendered_text
    assert '"hasTaskTool": false' in res.rendered_text
    assert '"hasVqa": false' in res.rendered_text
    assert '"bypassCode": "TOOL_NOT_FOUND"' in res.rendered_text


@pytest.mark.asyncio
async def test_ptc_v11_after_invoke_cleans_up_lingering_run():
    """PTC-V-11: PTCRail.after_invoke terminates lingering active Script Run and Isolate."""
    mgr = PTCScriptRunManager(runtime=InProcessV8Runtime())
    rail = PTCRail(profile="work", run_manager=mgr)
    never = asyncio.Event()

    async def hang(name: str, args: dict[str, Any]) -> Any:
        await never.wait()
        return {}

    r = await mgr.start_run(
        "sess-v11",
        code="await yield_control(); await tools.hang({});",
        description="lingering script",
        ctx=_make_ctx("sess-v11", tool_names=("hang",), executor=hang),
    )
    assert r.status == ScriptRunStatus.YIELDED
    assert mgr.get_active_handler("sess-v11") is not None

    class _DummySession:
        session_id = "sess-v11"

    class _DummyCtx:
        session = _DummySession()

    await rail.after_invoke(_DummyCtx())  # type: ignore[arg-type]
    assert mgr.get_active_handler("sess-v11") is None


@pytest.mark.asyncio
async def test_ptc_v19_out_of_order_parallel_4_sessions_and_4mb_result_cap():
    """PTC-V-19: out-of-order Promise.all, 4 concurrent sessions without GIL deadlock, 4MB single-result cap."""
    mgr = PTCScriptRunManager(runtime=InProcessV8Runtime())

    # 1) 8 concurrent calls completing in reverse order must resolve exact matching promises
    async def delayed_echo(name: str, args: dict[str, Any]) -> Any:
        idx = int(args["i"])
        await asyncio.sleep((8 - idx) * 0.01)
        return {"idx": idx}

    r_ooo = await mgr.start_run(
        "sess-ooo",
        code="const res = await Promise.all([0,1,2,3,4,5,6,7].map(i => tools.echo({i}))); return res.map(x => x.idx);",
        description="out of order 8 calls",
        ctx=_make_ctx("sess-ooo", tool_names=("echo",), executor=delayed_echo),
    )
    assert r_ooo.ok is True
    assert "[0, 1, 2, 3, 4, 5, 6, 7]" in r_ooo.rendered_text or "[0,1,2,3,4,5,6,7]" in r_ooo.rendered_text

    # 2) 4 independent sessions running CPU JS + async tool calls concurrently
    async def run_one_session(sid: str, base: int) -> Any:
        async def calc(name: str, args: dict[str, Any]) -> Any:
            await asyncio.sleep(0.01)
            return {"v": args["n"] + base}

        script = """
        let acc = 0;
        for (let i = 0; i < 50000; i++) acc += (i % 7);
        const r = await tools.calc({ n: acc });
        return r.v;
        """
        return await mgr.start_run(
            sid,
            code=script,
            description=f"concurrent session {sid}",
            ctx=_make_ctx(sid, tool_names=("calc",), executor=calc),
        )

    results = await asyncio.gather(*(run_one_session(f"sess-par-{i}", i * 100) for i in range(4)))
    assert all(r.ok and r.status == ScriptRunStatus.COMPLETED for r in results)

    # 3) Single tool result exceeding max_tool_result_bytes (test with 512 KB cap & 700 KB payload)
    async def huge_tool(name: str, args: dict[str, Any]) -> Any:
        return "A" * (700 * 1024)

    cap_cfg = PTCConfig(enabled=True, max_tool_result_bytes=512 * 1024)
    r_cap = await mgr.start_run(
        "sess-4mb",
        code='try { await tools.big({}); return "bad"; } catch (e) { return e.name + ":" + e.code; }',
        description="single result cap test",
        ctx=_make_ctx("sess-4mb", tool_names=("big",), executor=huge_tool, config=cap_cfg),
    )
    assert r_cap.ok is True
    assert "ToolCallError:TOOL_EXECUTION_ERROR" in r_cap.rendered_text


@pytest.mark.asyncio
async def test_ptc_v10_user_stop_cascade_kills_shell_process_tree_and_grandchild(tmp_path):
    """PTC-V-10: user stop cascade-terminates V8 thread, child shell, and grandchild process."""
    import subprocess
    import sys
    import psutil
    from openjiuwen.core.sys_operation.shell_process_registry import (
        register_shell_process,
        resolve_shell_session_id,
    )
    from jiuwenswarm.agents.harness.ptc.manager import (
        cleanup_ptc_session_if_active,
        get_ptc_run_manager,
    )

    mgr = get_ptc_run_manager()
    sid = f"sess-v10-{tmp_path.name}"
    pid_file = tmp_path / "grandchild.pid"
    child_started = asyncio.Event()
    spawned_procs: list[subprocess.Popen[Any]] = []
    seen_shell_sids: list[str | None] = []

    parent_script = (
        "import pathlib, subprocess, sys, time\n"
        f"gc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"pid_file = pathlib.Path({str(pid_file)!r})\n"
        "pending = pid_file.with_suffix('.tmp')\n"
        "pending.write_text(str(gc.pid), encoding='utf-8')\n"
        "pending.replace(pid_file)\n"
        "time.sleep(60)\n"
    )

    async def fake_bash_tool(tool_name: str, args: dict[str, Any]) -> Any:
        bound_sid = resolve_shell_session_id()
        seen_shell_sids.append(bound_sid)
        proc = subprocess.Popen(
            [sys.executable, "-c", parent_script],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        spawned_procs.append(proc)
        register_shell_process(bound_sid or sid, proc)
        # Wait until grandchild PID file is written
        deadline = time.monotonic() + 10.0
        while not pid_file.exists() and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        child_started.set()
        # Hold open until cancelled by user stop
        await asyncio.sleep(60)
        return "done"

    run_task = asyncio.create_task(
        mgr.start_run(
            sid,
            code='await tools.bash({ command: "sleep 60" }); return "unreachable";',
            description="spawn child and grandchild shell tree",
            yield_time_ms=10_000,
            ctx=_make_ctx(sid, tool_names=("bash",), executor=fake_bash_tool),
        )
    )
    try:
        await asyncio.wait_for(child_started.wait(), timeout=10.0)
        assert seen_shell_sids == [sid]
        assert pid_file.exists()
        grandchild_pid = int(pid_file.read_text(encoding="utf-8").strip())
        parent_proc = spawned_procs[0]
        assert parent_proc.poll() is None
        assert psutil.pid_exists(grandchild_pid)

        cleaned = await cleanup_ptc_session_if_active(sid, reason="user_stop")
        assert cleaned is True
        assert mgr.get_active_handler(sid) is None

        res = await asyncio.wait_for(run_task, timeout=10.0)
        assert res.status == ScriptRunStatus.CANCELLED

        # Verify both child and grandchild are gone (allow brief OS reap window)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            parent_dead = parent_proc.poll() is not None
            gc_dead = not psutil.pid_exists(grandchild_pid)
            if parent_dead and gc_dead:
                break
            await asyncio.sleep(0.05)

        assert parent_proc.poll() is not None, "direct child process survived PTC stop"
        assert not psutil.pid_exists(grandchild_pid), "grandchild process survived PTC stop"
    finally:
        if not run_task.done():
            run_task.cancel()
            await asyncio.gather(run_task, return_exceptions=True)
        for p in spawned_procs:
            if p.poll() is None:
                p.kill()
        if pid_file.exists():
            try:
                gc_pid = int(pid_file.read_text(encoding="utf-8").strip())
                if psutil.pid_exists(gc_pid):
                    psutil.Process(gc_pid).kill()
            except Exception:
                pass
