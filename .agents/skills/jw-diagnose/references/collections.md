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
| Export new Markdown and JSON files in the run directory | `report --diagnosis-id RUN --lang en --save` |

Use ISO timestamps with an offset or Unix seconds. Naive log timestamps use the collector's local zone. For offline analysis first check the source zone. Wall time aligns sources, monotonic deltas measure a process within one run. Untimed events are listed last and flagged. They cannot establish order against timed events.

## Capture behavior

- Run observation in a separate terminal or managed command session. The command runs in the foreground. Start before the workload. Let it finish or interrupt only the collector. A snapshot polls existing dump files and reads OS counters. It sends no signal and cannot retroactively obtain stacks.
- The default output root is `<data>/diagnostics/jw-diagnose/`. Override with `--output-root PATH` for both writing and replay. Each new directory has its own diagnosis ID, distinct from Runtime run IDs. Manifest and capability records describe the collector. The journal stores structural events and resource samples. End metadata records gaps and interruptions.
- Two rolling segments share the journal budget. Older samples may be lost under heavy traffic. Metadata, explicit report exports, heap samples and profiler output are separate from that budget. Preserve an early baseline in a separate run when needed. Stop before space pressure. Never clear application logs to free space.
- A run without a session ID captures host and runtime context. With `--session-id` the helper also reads session history and Team state at collection end. Host samples cover the whole application. Use an unfiltered run to examine unattributed stalls and a scoped query for a request. A filter cannot recover evidence absent from the collection.
- The reader tails recent uncompressed logs, follows rotation and retries partial lines. File references use byte offsets for logs and line numbers for history. A rotated pathname may be reused. Verify the timestamp and identifiers as well. Trace references use span IDs. SQLite reads have bounded time and WAL copy size. A changed, large or unavailable database is reported as a gap. Never checkpoint or repair a live database.
- Use a trusted local run directory for replay. Treat even sanitized files as local diagnostics. Check retained technical identifiers, locations and timings before sharing. Never export a raw profile or entire journal by default.

## Comparison discipline

Align model, prompt shape, software revision, tool configuration, concurrency, input size, warm-up, observation depth and time window. An extra retry, missing log or different ordering can shift the first observed difference. Check common request boundaries on both sides before assigning cause. Compare RSS after cleanup, CPU per unit work, time to first response, tool completion and user-visible terminal state. A comparison supports a fix only when the original failure path was exercised.
