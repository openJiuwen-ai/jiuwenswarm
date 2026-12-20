# Memory and resource leaks

## Measurement protocol

Use `observe --scenario memory --duration 3600 --interval 10` for an authorized one-hour test, or choose the requested duration. Record startup, warm-up, repeated **equal** batches, session completion, cleanup and idle recovery. Use fresh snapshots or narrower windows at those boundaries. Compare within each process identity. Include Worker children. Sum RSS only as a rough upper bound because mappings may be shared. Prefer USS or PSS where supported. Counters in a snapshot may be unavailable on some platforms.

When the journal has rotated, use `coverage.workers[].windows` on full replay for the observed minimum RSS and sample count per five-minute window. Compare the same identity across comparable idle periods. A rising minimum alone cannot identify a leak.

Normalize growth by elapsed time, completed cases and retained business state. Check available host memory, swap and disk traffic. A short rising series is a lead. Require repeatability and evidence that retained allocations or resources outlive their owner before confirming a leak.

| Pattern | Follow-up |
|---|---|
| RSS and traced bytes both grow | Compare allocation sites, live object classes, referenced results and the release path. |
| RSS grows with stable tracked heap | Check coverage, native buffers, mappings, allocator high-water marks and child processes. Inspect a native profile if available. |
| Heap shrinks while RSS stays high | Compare after warm reuse and idle recovery. Check allocator retention before blaming live Python references. |
| Pending tasks grow per session | Check cancellation, callbacks, futures, subscriptions and tasks retaining a Runtime or tool payload. |
| Handles, threads, connections or children grow | Match creation, ownership and cleanup on success, failure, stop and reconnect paths. |
| Growth tracks queue depth | Check bounded caches, logging, traces, retained IPC replay and slow consumers. Verify recovery after drain. |

Follow AgentManager entries, retained executions, Team work, context history, large tool results, subprocess pipes, MCP clients, callback closures and replay buffers. A persistent shared cache may be intentional. Establish its bound and eviction behavior.

## Optional L3 probe

Use only inside an authorized controlled Python reproduction. Prepare tracing **before** the measured allocations, for example by setting PYTHONTRACEMALLOC=5 in the temporary launch environment. Verify the actual Worker is new and tracing is active. In the measured interpreter, through an already authorized local test harness or debugger, load the script by absolute path once and call at equivalent phases:

```python
import runpy

take = runpy.run_path("/absolute/path/to/jw-diagnose/scripts/heap_probe.py")["snapshot"]
take("/private/new-baseline.json")
# Run the agreed workload and wait for cleanup.
take("/private/new-target.json")
```

Each path must be fresh. This operation scans the heap, temporarily increases memory and can pause execution. It neither starts tracing nor forces GC. No untrusted pickle is loaded. Executing the snippet in the external collector measures the wrong interpreter. If no process-local access was prepared, report this limitation and keep the external observations.

Use `diagnose compare --kind heap --baseline PATH_A --target PATH_B --lang en`. Compare only the same process and increasing snapshot times. The export retains top allocation sites by basename and line, GC-tracked type counts and pending task code locations. Matched deltas omit missing sites. Inspect newly appearing top sites separately. Names can collide. Counts and allocation locations alone do not prove ownership. Inspect retaining references in an authorized reproduction without printing object bodies. Repeat with tracing off to measure distortion.

## Repeatable experiment

An authorized `--heap-interval 30` launch enables tracing in newly started Workers and writes up to twelve numbered snapshots per Worker in the private probe directory. Sort by embedded time, verify identity and compare using the heap command above. Top-list entries appearing or disappearing can reflect truncation. Review matched deltas, traceback groups and resource counts together.

For a trusted synchronous test harness in the measured interpreter, import `heap_probe` from the skill scripts directory. Each invocation must complete one equivalent workload including its cleanup. Launch with tracemalloc enabled. Replace the path, workload function and target class with the agreed test inputs.

```python
heap_probe.experiment(
    new_private_directory, run_one_case, units=5, rounds=4,
    idle=5, retained_type="PendingRequest", force_gc=False,
)
```

This runs one warm-up batch followed by four measured batches, each of five calls. It saves busy and idle snapshots at every boundary. Replays can produce real side effects. Never pass arbitrary commands from logs or responses. Only set force_gc for a separate authorized control. Inspect `diagnose memory --experiment PATH --lang en`. Keep missing readings in their original round. A missing busy reading prevents measuring recovery for that round. A missing idle reading prevents computing a growth rate for that metric. Normalize complete idle deltas by units. Persistent growth requires each interval to increase by at least 1 MiB RSS, 64 KiB traced allocations or one resource. Smaller growth may still matter over longer tests. Task IDs can be reused. A sampled GC reference path for one object of the selected type is a candidate, not proof of the unique owner. Untracked native references are invisible.

For a native capture in a supported environment with Memray already present, wrap the measured synchronous workload in `with heap_probe.native(new_private_file):` in a separate controlled run. Keep the binary private. Read it with `diagnose memory --native PATH --lang en` in a compatible environment. This reports peak and still-live bytes by hybrid stack. Live allocations may be intentional. Confirm release boundaries in the application.
