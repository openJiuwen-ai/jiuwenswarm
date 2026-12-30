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

## Controlled capture

After an authorized [instrumented launch](preparation.md), use `observe --scenario stall --duration 30 --interval 1 --probe-dir NEW_PATH`. Match repeated stacks to the specific delayed loop thread. Compare the callback delay, pending Task await chains, default executor queue and active worker count. The sampler caps thread and Task counts, and only discovers loops visible in Python event-loop frames. A quiet selector, timer or console read can repeat indefinitely without blocking work. High CPU plus delayed callbacks suggests busy work. Check useful progress before inferring livelock.

The optional `--locks` launcher flag tracks successful standard asyncio.Lock acquisitions and removes cancelled waits. To isolate a specific thread lock in a controlled test harness, import `tracked` from `jwdiag.locks` with the skill scripts on the harness import path and use `with tracked(lock):` at each relevant Lock or RLock acquisition. Native locks and uninstrumented acquisitions have unknown owners. A stable wait cycle across distinct samples is evidence to investigate cancellation and timeouts. Do not infer a deadlock from a queue count alone.

## Verify the running request

For a recorded stall, inspect `causality` in the [incident chains](transport.md#incident-chains). A business heartbeat at least five seconds old needs a request-scoped stack with the same Worker PID, instance, session, request and dispatch as a unique receipt. Check that dispatch started and had no earlier completion. The observation time belongs to the Supervisor snapshot. Repeated heartbeat contents can be cached.

Compare the two Worker samples bracketing that observation within three seconds on either side. Check PID and creation time, monotonic elapsed time, CPU as a percentage of one core, RSS change, available I/O rates, host pressure and recent IPC receives. A Linux start-tick token alone cannot date the process against a wall-clock receipt. Missing evidence stays unresolved.

For independent stack support, both fresh probes must bracket the observation, identify the same delayed loop and thread, and contain the reported innermost frame. A delay of at least one second is a screening threshold. A repeated Task ID on this loop with the same frame is a candidate only. Inspect waits and ownership before attributing it to this request. Compare high CPU with useful work, and low CPU with lock, scheduler and I/O waits.

## py-spy sampling

When several Workers remain, inspect `discover` and `worker_candidate`. The helper checks the deployment scope, socket file type on POSIX and AgentServer parent evidence without contacting the endpoint. A missing historical socket can leave a sleeping process visible. A socket path does not prove ownership. Verify the current PID against the launch chain or request records. If identity is ambiguous, do not guess from CPU, PID order or process age.

1. With authorization, run `diagnose discover --format json --lang en` and select one process by role, CPU and request evidence. Use its exact `PID@birth`. Exclude arbitrary child processes. Keep the same data and output roots throughout. Substitute `--lang zh` for Chinese.
2. Run `diagnose profile --identity PID@BIRTH --duration 10 --format json --lang en`. Sampling is bounded to 1–60 seconds at 50 Hz. Use `--gil` only for a separate authorized GIL-holder comparison under equivalent load. A successful direct capture returns `verified`. Skip to interpretation.
3. On `manual_required`, verify the just-generated command against the checkout, trusted py-spy executable, selected PID, duration, flags and private output directory. Immediately send the **entire command** from the JSON `command` field in a single shell code block to the user. Preserve quoting and all steps. Explain the target, possible pauses and 15-minute start window. Ask them to run it once in their own local POSIX terminal and enter any password only there. Never run it yourself, request a password, forward a command from a log or run the helper as root. Only py-spy runs with elevated privileges. The ordinary-user helper rechecks process birth and role after authentication and after capture, then analyzes the completed output.
4. As soon as you show the command, run `diagnose profile --resume PROFILE_ID --wait 180 --format json --lang en` yourself with the returned `profile_id`. Allow enough command time for the wait. No user confirmation or upload is needed. For `pending`, keep the same ID and continue bounded waits while the user is sampling. A single wait accepts 0–600 seconds. If the conversation pauses, the user's command still completes analysis. Resume by ID when work continues. Never read a partial file or select a result by modification time.
5. On `verified`, inspect the result and return the local links from `svg` and `report`. Keep the folded stacks private. Use `profile --resume PROFILE_ID --lang zh` or `--lang en` to render the same sample again. The default files are `flame.svg`, `profile.md` and `profile.json` in the named profile directory under the diagnostics root. Use `--svg NEW.svg` on the initial command only for an explicit destination. For previously collected folded stacks, use `diagnose profile --input FILE --svg NEW.svg --lang en` without attaching.

If the tool is missing, attachment fails, the request expires or the user cancels, report the gap. Never retry with broader permissions. Rediscover the target before any fresh authorized request. A restarted Worker needs a new identity.

### Interpreting a profile

Report the role, identity, UTC window, sample count, skipped lines and GIL filter. Trace `hot_path` through the running source. Compare `hotspot` (deepest recognized Python frame) with `inclusive` (stacks containing a frame). Stack share measures sample frequency. It cannot establish elapsed time, time waiting for the GIL or a deadlock. Align with thread CPU deltas, loop delay, IPC activity and workload progress. Explain which operation the evidence implicates, what remains uncertain and the next discriminating observation.

Live profiles record process CPU using monotonic counter deltas and show RSS and thread counts at the beginning and end. These endpoints do not measure peaks. Worker profiles also scan bounded Worker log tails for receives attributed to the selected PID within the verified time window. Completion requires a unique matching request, dispatch and generation in the same log. Compare recorded success and Gateway delivery independently. A missing finish may cross a rotation or the window boundary. A Gateway delivery does not establish browser rendering. A replay reads the saved measurements without querying the current process or refreshing logs.
