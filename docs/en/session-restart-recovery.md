# Timing, concurrency and cancellation boundaries of session recovery

After a Front loop stall, frame freshness uses the IPC decode time. Draining queued pongs does not refresh it. A recent request completion received before probe registration can prove liveness once, only on the same connection and generation after matching an actually issued fresh request. At most 256 correlation metadata entries are retained, without business payloads. Normal heartbeat and business-loop stall thresholds remain unchanged.

A connection exception during probe sending, or a failed send on an already closed connection or a connection with a reader error, reports `connection_closed`. Other send errors retain `write_failed`, keeping disconnection and write failure distinguishable.

History prechecks before recovery admission acquire locks without waiting. A busy lock defers to the bounded recovery path, rather than occupying shared I/O threads. Recovery concurrency and its waiting queue remain bounded.

Reusing an earlier `HISTORY_RESTORE_LIMIT` requires validating its original history source. An ordinary validation exception discards that cached conclusion and lets the admitted history restore check again. Cancellation continues to propagate.

Repeated terminal receipts and automatic compression audit rows do not count as later model activity. Real late tool results still stay with their original calls, and genuinely oversized tool groups still reject recovery. Original history is neither rewritten nor truncated.

Context snapshot serialization and fsync, including the recovery hint, stage as hidden temporary files in the sessions root, outside individual session directories and without holding their lifecycle locks. Staging follows the sessions volume, supporting a separate sessions mount or a read-only parent. Temporary files are excluded from directory-based session inventory. Publication rechecks the session generation, history file identity and covered history boundary. Normal JSONL appends may continue; replacement, truncation, archive or deletion rejects a stale snapshot. The reference in the native checkpoint remains the sole commit authority. For `HISTORY_IO_FAILED` on history reads or commits, internal logs retain the original storage exception and session ID while the public error remains stable.

Cancellation during unarchive registration also marks an already persisted operation failed and wakes recovery. Execution ownership remains held until accepted file operations finish. Failure marking only affects the matching operation_id.

Small snapshots can reuse the existing native checkpoint reference when the complete payload, including the history and voice recovery boundaries, matches the verified published file. Checkpoint writes enter the Worker quota in arrival order. Snapshot cleanup runs after releasing that quota and retains Session-local ordering.

After the personal-edition Worker is ready, it prepares one default Web Work session while idle for a subsequent ordinary session creation. Session metadata is written when the slot is claimed. Disposing an unclaimed slot removes its temporary workspace. Set `JIUWENSWARM_AGENT_PREWARM=0` to disable prewarming or `1` to use the existing shared-resource prewarming mode.

A ready Worker does not prove session recovery. Acceptance also checks old history in new inference, durable new turns, preserved team members and tasks, and process cleanup. Continued session use does not authorize automatic replay of external tool side effects interrupted by a crash.
