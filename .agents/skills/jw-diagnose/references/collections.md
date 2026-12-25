# Collections, replay and comparison

Use the repository-root invocation in SKILL.md. Examples below use English. Substitute `--lang zh` for a Chinese result.

| Goal | Arguments after the script path |
|---|---|
| Locate the default deployment | `discover --format json --lang en` |
| Snapshot existing evidence and current counters | `snapshot --scenario stall --lookback 900 --lang en` |
| Follow a bounded reproduction | `observe --scenario ipc --duration 60 --interval 1 --lang en` |
| Follow a long test | `observe --scenario memory --duration 7200 --interval 15 --budget-mib 64 --lang en` |
| Inspect without starting a service | `session --data-dir PATH --session-id SID --lang en` |
| Follow one request | `timeline --diagnosis-id RUN --session-id SID --request-id RID --limit 100 --lang en` |
| Restrict the interval | `analyze --diagnosis-id RUN --since START --until END --lang en` |
| Compare runs or sessions | `compare --kind run --baseline A --target B --lang en` or `--kind session` |
| Render a second language | `report --diagnosis-id RUN --lang zh` |
| Export Markdown, JSON and a self-contained SVG in the run directory | `report --diagnosis-id RUN --lang en --save` |

Use ISO timestamps with an offset or Unix seconds. Naive log timestamps use the collector's local zone. For offline analysis first check the source zone. Wall time aligns sources, monotonic deltas measure a process within one run. Untimed events are listed last and flagged. They cannot establish order against timed events.

## Capture behavior

- Run observation in a separate terminal or managed command session. The command runs in the foreground. Start before the workload. Let it finish or interrupt only the collector. A snapshot polls existing dump files and reads OS counters. It sends no signal and cannot retroactively obtain stacks.
- The default output root is `<data>/diagnostics/jw-diagnose/`. Override with `--output-root PATH` for both writing and replay. Each new directory has its own diagnosis ID, distinct from Runtime run IDs. Manifest and capability records describe the collector. The journal stores structural events and resource samples. End metadata records gaps and interruptions.
- For observation, the first incident gets up to one third of the journal budget, capped at 4 MiB. Two rolling segments share the remainder. Older samples may be lost under heavy traffic. Metadata, report exports, heap samples and profiler output are separate. `--storage-mib` (default 1024) checks existing collection files plus the requested budget and 4 MiB headroom before admitting a new run. No previous collection is deleted. Preserve an early baseline in a separate run when needed. Stop before space pressure. Never clear application logs to free space.
- A run without a session ID captures host and runtime context. With `--session-id` the helper also reads session history and Team state at collection end. Host samples cover the whole application. Use an unfiltered run to examine unattributed stalls and a scoped query for a request. A filter cannot recover evidence absent from the collection.
- The reader tails recent uncompressed logs, follows rotation and retries partial lines. File references use byte offsets for logs and line numbers for history. A rotated pathname may be reused. Verify the timestamp and identifiers as well. Trace references use span IDs. SQLite reads have bounded time and WAL copy size. A changed, large or unavailable database is reported as a gap. Never checkpoint or repair a live database.
- Use a trusted local run directory for replay. Treat even sanitized files as local diagnostics. Check retained technical identifiers, locations and timings before sharing. Never export a raw profile or entire journal by default.

## First incident and overhead

The observer checks CPU, memory jumps and pressure, disk space, Worker identity, heartbeats, loop delay, lock waits, queue depth, file limits and delivery failures. A trigger increases cadence to 0.5 s for `--trigger-window` seconds (default 10), then returns to the baseline. The duration is a hard observation boundary. It keeps the first trigger plus bounded pre/post samples in `incident.jsonl`. Inspect the actual counts, drops and time coverage before drawing conclusions. Use `report --diagnosis-id RUN --incident --lang en` for this copy. Later bursts are in the rotating journal. A trigger during startup can be normal. Start another run after warm-up if necessary.

The first sample discovers the deployment. The observer checks known births at every sample. At the next sample after five seconds it rechecks tracked processes and newly appearing PIDs. It repeats the full scan at the first discovery refresh after 15 seconds or sooner on process loss. Short-lived children may be missed. A previously unrelated PID reused between scans or a process that changes its executable may require a full refresh. Detailed counters are normally sampled every 15 s. External contenders are identified only by PID and birth. IO counters, open files, handles and thread CPU are OS-dependent. Disk timings are host counter deltas. `observer` measures sampling-loop CPU as a percentage of one core and sampled RSS, excluding post-processing, separately instrumented target processes and startup imports. Compare equivalent runs with probes off and on.

## Long observations

For a completed or interrupted `observe` run with an end record, inspect `coverage` on full replay. It summarizes the whole deployment across journal rotations. Compare collected and retained sample counts, elapsed and requested duration, the largest monotonic sampling gap and the start of the retained tail. A late interval exceeds 1.5 times the requested baseline interval. Trigger counts are numbers of samples and can overlap. Disk rates are interval averages from consecutive host counters. Missing measurements and counter resets do not contribute a rate.

Worker summaries keep the 16 most recently observed process identities. Check evictions, missing Worker samples and the sample count in each five-minute window. Offsets start at the first sample. Empty windows are absent. Even the first and last partial windows have counts. Compare minima across equivalent workloads and verify heap retention separately. Missing workers can reflect collection failures. Reports with a narrower time range, a request, a different session scope or `--incident` omit deployment-wide coverage. Detailed findings and charts still use the retained evidence.

## Saved charts

`report --save` writes a local SVG next to the Markdown report. Keep both together. Use `--incident` or the same request and time filters as the analysis. The chart uses the scoped samples before the visible event limit. Host and Worker readings use independent vertical scales and a shared time axis. One point is a snapshot. Lines connect observations and do not establish continuity between samples. Check the numeric report for missing counters. Queue lines stay separate by Worker and generation. Parent PIDs show process ancestry. Protocol links count observed handoffs. The longest measured hop selects the request shown in the timing bars. Hops may overlap, so do not sum their durations. Lock edges require a cooperative probe.

## Comparison discipline

Align model, prompt shape, software revision, tool configuration, concurrency, input size, warm-up, observation depth and time window. An extra retry, missing log or different ordering can shift the first observed difference. Check common request boundaries on both sides before assigning cause. Compare RSS after cleanup, CPU per unit work, time to first response, tool completion and user-visible terminal state. A comparison supports a fix only when the original failure path was exercised.

## Maintainer acceptance

After explicit authorization to start a fresh isolated application, use the opt-in pytest case from the repository root. Activate the project environment first. Set `JW_DIAGNOSE_SOAK_SECONDS` in the test environment to a duration between 60 and 86300, for example 7200 for a two-hour run. Then run `python -B -m pytest --no-cov tests/unit_tests/test_jw_diagnose_p0.py -k default_launch_soak_and_overhead`. The test uses a temporary home, ephemeral loopback ports and installed launch commands. It checks process roles, observer cost and bilingual replay, then retires only test-owned processes. This measures an idle local deployment. Use equivalent real workloads separately for performance comparisons.

## Comparing business steps

For `compare --kind session` or `compare --kind run`, inspect `stages` before interpreting the first raw timeline difference. Each side groups observed steps by request, actor or dispatch, round and attempt. Within each actor or method, equivalent sequences cancel irrespective of random IDs and interleaving. Remaining sequences are compared by occurrence and show the first changed step with evidence references. Review the raw order separately for serial dependencies. An added attempt can indicate a retry. A missing step can also reflect a truncated log.

Median timings include matched tool calls, Worker receive-to-finish intervals and completed session spans. Compare sample counts and coverage before attributing a regression. CPU is expressed as a percentage of one core, memory in bytes and IO as bytes per second in JSON. The helper skips resource deltas for roles with multiple process identities or missing counters. Use a retained collection ID as a baseline and keep its workload and observation settings with the test.
