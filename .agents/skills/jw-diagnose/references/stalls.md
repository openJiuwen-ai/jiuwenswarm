# Stalls, scheduling, CPU and crashes

## Preserve volatile evidence

1. Record what stopped progressing, the last visible result and its time. Capture `snapshot --scenario stall` immediately. If the process still exists, use `observe --scenario stall --duration 30 --interval 1`. If a watchdog may fire sooner, prioritize existing fault files and the original Worker identity.
2. Compare app progress, transport progress and business progress independently using [the transport guide](transport.md). Capture two or more distinct observations before concluding that a wait persists.
3. Inspect `logs/agent/runtime_diagnostics/worker-*.fault.log`, Worker stderr, `latest-worker-error.log`, Supervisor dumps beside Worker logs, fallback `logs/runtime_diagnostics` and `logs/async_dump`. Keep PID, birth, generation, collection time and role. A Supervisor header can contain Worker statistics while its thread stacks belong to the Supervisor process.
4. Identify loaded code and the earliest diverging operation. A Worker exit or downstream timeout often follows a different triggering fault. Read `jiuwenswarm/server/worker/{diagnostics,stall_context}.py` and `server/supervisor/runtime_supervisor.py`. For a crash check last lifecycle span, fault, stderr, process exit status and OS resource records. An absent PID or exit code alone does not prove OOM.

## Distinguishing tests

| Observation | Next test |
|---|---|
| One thread consumes a core | Compare thread CPU deltas, then sampled Python and native stacks. Check repeated work and whether outputs advance. |
| Host CPU high, measured processes quiet | Check competing load, scheduling delay and available CPU. Verify the target process set is complete. |
| Long business beat age, recent IPC receive | Check synchronous filesystem scans, CPU loops, blocking SDK calls or locks on the Worker business thread. |
| Host IO high | Align per-process reads/writes, disk time deltas, free space and file-operation stacks. Separate competing traffic from target traffic. |
| Low CPU and stable thread stack | Inspect the awaited object, timer, cancellation, network progress and corresponding producer. |
| Tasks wait for executor work | Inspect executor workers, pool capacity and queued work. Check whether all workers synchronously wait for the same loop. |
| Finished execution still looks busy | Inspect pending approvals, other dispatches, snapshots, replay and the UI state reducer. |
| Snapshot or profiler caused a pause | Record the sampling window. Repeat under lower overhead if authorized. |

Inspect thread names and stacks separately from suspended coroutine stacks. A thread sample sees the currently executing frames. Compare Task, future, await chain, cancellation state and last progress across dumps. Look at semaphore permits, queue getters/putters, executor workers, thread/file locks and SQLite transaction owners. For each dependency record waiter, resource, owner, required action and independent evidence. A cycle needs actual ownership evidence. Missing owners require targeted future instrumentation.

The current `jiuwenswarm/common/debug_dump.py` scans GC objects, may pause the target, and writes raw task representations and argv. Prefer existing files. Never broadcast signals to a process tree. On POSIX only consider a manual dump after authorization, matching the live identity and verifying that **this process** installed the handler. Do not assume the Worker uses the Front handler. Windows lacks this signal path. Use existing Worker fault output and Supervisor data where available.

For regression probes see `tests/unit_tests/agentserver/test_worker_loop_liveness.py`, `test_ipc_control_isolation.py` and `test_ipc_backpressure.py`. An earlier example is `B_20261124_1214_skill-index-refresh-event-loop-block`. Check the running implementation before applying any historical explanation.
