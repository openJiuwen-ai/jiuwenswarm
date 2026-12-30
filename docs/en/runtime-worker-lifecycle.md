# Runtime Worker shutdown, upgrades, and recovery

A resident Worker keeps Runtime loaded across Front restarts for desktop and ordinary services. The application or service owner controls final shutdown. HarmonyOS defaults to `front_loopback`: its Worker exits when the Front disconnects and does not use resident endpoint election or reattachment. Both modes verify actual process exit at final shutdown.

## IPC control traffic during business stalls

Front and Worker schedule IPC heartbeats, receive credits, and delivery acknowledgements on an independent I/O loop. When both peers support receive credits, a full business handoff makes the sender wait for capacity; it does not stop the reader or its heartbeat responder. The handoff retains its 256-message / 64-MiB bounds and preserves message order. Receipt credits do not replace confirmation that a reply reached the Gateway.

Before encoding, each connection limits ordinary pending sends to 256 producers and 64 MiB. Front also bounds admitted request count and payload weight. Overload returns `RUNTIME_QUEUE_FULL`; a request known to be unwritten does not restart the Worker or resubmit execution. These limits do not bound all process memory.

The default receive window reserves eight messages and 1 MiB for cancellation/shutdown, leaving 248 messages and 63 MiB for ordinary sends. Front and transport send admission separately reserve eight producers and 1 MiB for cancellation, and the Worker retains bounded cancellation dispatch/record slots. Requests keep arrival order so cancellation cannot overtake an unregistered original request. Actual cancellation still runs on the Worker business loop and cannot execute immediately while that loop is blocked.

A capacity wait closes its current IPC connection after 180 seconds without consumer progress or after a single send reaches its 600-second capacity-wait budget. Positive credits prove consumption; heartbeats and zero-credit grants cannot extend the wait. Timing and retirement remain on the independent I/O loop. Resident Workers retain accepted replayable output for reconnection; HarmonyOS Front-attached mode keeps its existing exit-on-disconnect behavior. Gateway forwarding still fails on queue overflow and retains its 10-second forwarding timeout.

Windows named pipes, ordinary POSIX Unix sockets, and HarmonyOS loopback share this isolation. Loopback starts its persistent reader after the one-use authentication exchange. Process identity checks, Worker log routing, and each platform's reconnect or exit behavior retain their existing rules. Older peers without the optional capability retain their bounded receive-overload behavior.

The transport timeout remains 30 seconds, and a continuously stalled Worker business loop can still be recovered after 180 seconds. Independent Python threads cannot answer when the whole process cannot schedule them or the transport is unavailable.

Once a Worker reports its business-loop beat, buffered output and I/O-generated pings cannot erase stall context or prove business recovery. Older Workers without beat fields retain legacy liveness behavior. Failure, timeout, or cancellation after a native write begins closes that connection and renegotiates capacity, avoiding a duplicate credit refund when delivery is uncertain. Cancelling a capacity or write-lock wait before writing preserves the healthy connection.

An accepted stream that finishes while disconnected remains recoverable in the same resident Worker until the Front consumes its completion and receives reclamation confirmation. Lost confirmations are retried after reconnecting; ordinary queries cannot reclaim the record early. Recovery keeps the original dispatch_id without repeating Runtime, model, or tool execution. Unknown requests, replaced Worker instances, and expired replay windows still fail explicitly.

After the Front ends a request because its forwarding queue is full, forwarding times out, or sending fails, completion receipts use a separate coalesced sender. This sender bypasses the Gateway forwarding queue and retries missing confirmations over a healthy IPC connection, so completed records cannot permanently exhaust Worker admission capacity. Successful requests still wait for preceding output before acknowledging completion, and a later completion cannot change a failed result to success.

The bounded completion-reply queue, sender, and native-write deadline also belong to the independent I/O loop. Waiting for business capacity or a shared business write lock does not count as a native-write timeout, and these replies do not prove business-loop recovery. Normal shutdown still drains replies within its existing budget.

## Startup and configuration readiness

Front prepares control-plane configuration reads first. The Web application dismisses its loading-config notification after `config.get` succeeds for the current connection and the configuration is applied. Model discovery and execution resources can continue preparing; configuration readiness does not imply Agent execution readiness. Reconnection refreshes the configuration, and a failed read exposes an error and retry action.

After connection, users can open Add model and fill a draft while the existing model list and vendor catalog load. Saving still waits for both to preserve validation, identity, and conflict checks. Background results retain entered fields; initialization failures allow retrying or canceling the draft.

Worker IPC uses v3. The Supervisor validates the HELLO protocol, process birth identity, build identity, and data directory before granting startup permission; old-protocol Workers are not reused directly. Protocol v2 and newer require a verifiable creation timestamp or process start counter. The Worker can preload the SDK after validating its parent launch identity. Configuration migration, Runtime resource construction, and execution still require startup permission.

Bounded `runtime_prewarm` is enabled by default for one configured profile. It creates no Session and sends no model request. Defaults are a 1-second idle delay, two attempts, and budgets of 10 seconds wall time, 5 seconds process CPU, and 256 MB RSS growth. Foreground activity prevents subsequent background steps. Synchronous imports cannot be forcibly preempted; CPU/RSS budgets are observations that stop subsequent work. Set `runtime_prewarm.enabled: false` to disable prewarm. Measure true cold starts with prewarm disabled and report them separately from product-default results.

Enabling or disabling a Rail extension updates the SDK instances registered by the current Worker's session adapters across channels and projects. Each instance owns its Rail object, and the RPC acknowledges success after those updates complete. With no instance yet, only configuration is saved; future instances load the current setting without creating an Agent or Session for a configuration request. An instance update failure returns an error and can be retried; completed registrations remain idempotent.

## On-demand session preparation

`session.prepare` prepares a new session before its first turn. Without a preparation, or after a failed one, the chat builds the session as usual.

**Enabling**: Install a trusted `request.method` policy plugin for the channel. The host has no settings for this feature. A build starts only when the plugin returns `{"value": {"allow_prepare": True}}`. The host owns validation, tenant isolation, queueing and instance management. Disabling the plugin stops new grants and leaves queued jobs untouched.

**Scope**: New sessions in a single-Agent work mode (`agent`, `agent.plan` or `flash`). A session that has already been saved returns `SESSION_EXISTS`, other modes return `status=mode_not_supported`, and a request without a grant returns `status=disabled`.

**Limits**: Per tenant, 2 concurrent builds, 8 waiting jobs and 60 seconds per build. The periodic sweep reclaims unused session instances after 600 idle seconds. Project roots follow the ordinary root lifecycle.

**When the first turn arrives**

- A job still in the queue is removed and the turn builds directly.
- A running build for the same target is awaited and reused. Cancelling the turn does not cancel it.
- A build for a different target is cancelled, or released if it has finished. Requests with a custom Agent or `run_permissions` always count as a different target.
- The host returns a retryable `SESSION_PREPARE_PENDING` while the build the turn needs has timed out without exiting.

**Session data**: Preparation does not write session metadata or save a skill retrieval profile. The first turn saves its actual selection when it takes over. If the retrieval setting changes before that, the session is rebuilt with the latest setting.

## Shutdown, upgrades, and recovery

- In resident mode, a normal Front restart or Supervisor `stop()` detaches and preserves the Worker.
- In HarmonyOS's default `front_loopback` mode, Supervisor `stop()` shuts down and reaps its attached Worker.
- Final desktop exit and upgrade stop the Front, then explicitly drain the current deployment's Worker, including a reattached Worker.
- Closing a macOS window retains the existing hide/background behavior. Quit performs final cleanup.
- Quit during workspace preparation cancels subsequent service startup. Full desktop mode also checks for a resident Worker before AgentServer has started; frontend-only mode leaves its external backend running.
- OS termination, power loss, and interpreter crashes cannot guarantee cleanup. The next launch validates identity and handles old endpoints.

Endpoints are scoped by installation, Python environment, data directory, and runtime profile. HELLO validates code/build identity, installed dependencies, and process creation time. Changed source, dependencies, or native build instances cannot silently reuse old code. Each wheel or native backend build receives a fresh ID, even with identical inputs. Wheels validate contents at build time; startup reads the artifact manifest and observes installed dependencies. Source checkouts continue content validation.

When a HarmonyOS sandbox denies access to global `/proc/stat`, the Worker and Supervisor can validate process identity using the start counter in `/proc/<pid>/stat`, transmitted separately from the creation timestamp. If neither source is readable, startup fails with a HELLO log containing the PID, stage, and traceback. Cleanup also refuses to terminate an unverified target based on its PID alone.

Successful shutdown requires a successful acknowledgement and observed PID exit. Forced termination, missing acknowledgements, and negative acknowledgements report failure. Install helpers also require this update attempt's successful shutdown receipt before replacing backend files. Legacy peers without acknowledgement support use verified process exit as their compatibility condition.

Replacing a resident Worker after a fingerprint mismatch requires validated process ownership, observed exit, and release of the IPC lifetime lease. Once these are confirmed, forced termination or a missing or unsuccessful acknowledgement produces a persistence warning and the Supervisor starts a new Worker. Unconfirmed ownership, exit, or lease release still blocks replacement; a held-lease error still names the shutdown failure, such as forced termination or a missing or unsuccessful acknowledgement. Final application shutdown and shutdown before an upgrade continue to require complete success, including validation of the shutdown result and installer receipt.

On macOS, both native desktop builds and wheel installations may observe clock drift when retiring an older Worker that reports only a wall-clock creation time. Shutdown may proceed over the existing Unix socket if the kernel reports the same peer PID and the usual deployment, user, executable, and socket checks pass.

Instances sharing a data directory retain distinct endpoint and deployment identities through `JIUWENSWARM_RUNTIME_INSTANCE` (preferred) or `HOSTNAME`. Stop commands must retain that instance's environment. Historical Workers owned by another instance are left running.

The final owner command also checks historical endpoints before AgentServer has run startup migration. It retires only Workers with verifiable ownership; an unversioned Python Worker still requires explicit PID selection.

Historical endpoint discovery includes the POSIX temporary-directory fallback used by long workspace paths. Migration shares the current startup election deadline. If failed-Worker retirement is refused or its exit cannot be observed, recovery returns failure, retains the FAILED state and owned process handle for retry, and does not start a replacement.

Desktop process-tree cleanup continues for proven service branches when another branch cannot be inspected; it preserves Worker and unproven branches and reports incomplete cleanup. On macOS, an update helper exiting after READY must leave the shutdown receipt available to the application writer. The helper removes its attempt files only after observing the application's exit.

`jiuwenswarm-stop` manages the state created by `jiuwenswarm-start debug`. Failed cleanup preserves that state for retry; no debug state remains a no-op.

Debug shutdown defaults to separate budgets: 15 seconds for the Front and 35 seconds for the Worker. The Worker budget covers its internal 30-second cleanup deadline plus IPC and process-exit observation. These phases run sequentially; their budgets do not impose a single total command timeout.
An explicit `--timeout N` still assigns N seconds to each phase. `--worker-timeout N` overrides only the Worker phase and can be combined with `--timeout`. Timeout values must be positive and finite.
`make stop`, `make restart-debug`, and `make restart-debug-fast` forward `STOP_ARGS` to the stop command. A failed stop prevents the restart. For example, adjust only the Worker budget:

```bash
make restart-debug-fast STOP_ARGS="--worker-timeout 45"
```

Wheel launchers `jiuwenswarm-start all/app/dev`, named instances, and standalone `jiuwenswarm-app` stop Fronts and then retire their Worker on final exit. `--stop <name>` and a full instance `--restart <name>` also complete final shutdown. Named-instance shutdown loads the selected workspace's bootstrap and runtime environment in a separate lifecycle process. It holds the startup lock through Worker exit confirmation, deleting the PID record only after success and retaining it on failure. Windows service-tree cleanup preserves Worker branches for the final IPC operation. A web-only launcher leaves its external backend running.

Python desktop final exit checks existing Workers and verifiable historical endpoints even before registering its first service. When a Worker process is still booting before IPC exists, final shutdown waits for HELLO within the same deadline and then validates ownership. Command-line observations authorize waiting, never retirement.
When a background thread owns cleanup, the desktop entry point waits for it to finish. The wait ends at the 30-second shutdown deadline plus five seconds for final process cleanup and writing the update receipt. If the wait expires, the desktop logs incomplete shutdown. The installer still requires a successful receipt.

A service manager controlling `jiuwenswarm-agentserver` directly must still distinguish Front restart from application final stop. For final stop, stop its Front first, then use the same installation environment:

```bash
python -m jiuwenswarm.server.supervisor.shutdown --shutdown-worker --timeout 30
```

On Windows, the Front starts its resident Worker in a separate process group. On Ctrl+C, the
application stops the Front first and then asks the Worker over IPC to clean up the Runtime and its
background tasks. A Worker that receives an interrupt directly converts it into a single task
cancellation. The launcher returns 130 when a user interruption completes cleanup. A successful
shutdown still requires the Worker's acknowledgement and observed process exit.

On Windows, `jiuwenswarm-start all/app/dev` allows up to 135 seconds for the Worker to shut down
while already-admitted local memory requests finish. The launcher still checks for a successful
acknowledgement, actual process exit, and release of the IPC lifetime lock.

If first-time Runtime preparation exceeds the default 30-second shutdown budget, the Worker reports incomplete shutdown and exits nonzero. An absent process alone does not establish successful graceful cleanup.

An old Python Worker without deployment identity cannot be attributed to an installation solely from its shared interpreter. Startup isolates that old endpoint and continues, logging the old PID. After checking its interpreter, command line, installation, and data directory, an operator can select it explicitly:

```bash
jiuwenswarm-stop --legacy-worker-pid 12345
# After verifying the old Worker's installation, select it during restart:
make restart-debug STOP_ARGS="--legacy-worker-pid 12345"
```

Selection still verifies the user, interpreter, Worker module, IPC argument, and process creation time; a declared different deployment is refused. Timeout or changed process identity reports failure. Stop its Front first so that another supervisor cannot restart it.

Exhausted startup/IPC retry budgets publish `FAILED`, then retry after 30 seconds. Consecutive failures back off through 60, 120, 240, and at most 300 seconds. Success ends that cooldown cycle; stopping the service cancels background recovery. Permanent configuration, protocol, identity, and Runtime-load errors require correction and explicit reload. Automatic recovery does not replay failed requests or establish that OS memory pressure has been resolved.

On a transient resident IPC disconnect, Front retains submitted streaming waiters and their delivered-event cursors for up to 90 seconds of transport recovery and replay acknowledgement. Reattachment must validate the same Worker instance, PID, and process creation time. Output resumes for the original dispatch and caller scope; task input and tool operations are never resubmitted. The Worker retains stream completion during detachment and enables live delivery only after replay. Front filters replay duplicates using the delivered cursor.

The 90-second budget applies to transport recovery, not normal execution time. Confirmed Worker exit, replacement or unhealthy retirement, exhausted reconnect attempts, an unavailable dispatch, expired undelivered replay, and service stop still fail the original waiter explicitly. Missing output cannot imply success. Non-streaming RPCs retain their delivery acknowledgement and failure semantics; `front_loopback` retains its existing Worker lifetime behavior.

If both IPC send and close fail, Front retains the original recovery waiters. A failed recovery subscription retires that connection before all preserved streams resume. Service stop cleans up waiters and background tasks even when IPC close raises.

### Worker failure messages in conversations

When Front observes that a chat request in an existing conversation failed because the Worker closed or became unstable, it saves the error in conversation history and records an error summary for the sidebar. Live failure delivery does not wait for disk persistence; immediately following history and session-list queries wait for the relevant commit. Switching conversations, refreshing the page, or automatic Worker recovery preserves the failure message and red session indicator. An unopened conversation can restore its indicator from the session list. Starting the next user turn clears the current indicator while retaining the failure message in history.

Repeated delivery of the same request failure does not append another error. Business refusals returned by a live Worker (such as another live AgentServer owning the session), requests with an existing completion boundary, output-only subscriptions, and intentional Front shutdown do not create Worker crash records. If storage is unavailable or the enterprise workspace quota is exhausted, the live error is still returned, but restoration after refresh cannot be guaranteed. A retained failure message does not mean that the interrupted request resumes automatically.

When rewind or partial compaction removes a failed turn, its error summary is rebuilt from the retained history. An earlier retained failure can still restore its indicator. A metadata update queued before rewind cannot restore the user timestamp of a removed turn and hide a retained failure indicator. A new user turn after rewind still clears the current indicator. A delayed error write cannot recreate a removed turn, including when its background thread continues after a timeout. New requests after rewind can still persist their failure messages.

Failures inherited from a parent session remain historical context in a fork. Rewind or partial compaction does not turn them into the fork's current error. New failures in the fork still display their normal error indicators.

## Process identity

IPC protocol 2 HELLO messages must include a valid creation timestamp or process start counter. Missing or null values for both fields reject the handshake. Protocol 1 retains compatibility with missing birth fields and still requires OS ownership checks. Timestamps and start counters retain separate units; booleans and nonpositive values are invalid.

Debug service state and new DingTalk OAuth PID records retain an OS process identity, including start counters on restricted systems. An unreadable identity remains unknown: debug stop refuses the signal, and OAuth cancellation reports incomplete cleanup while retaining pending state and credentials. Legacy timestamp records remain readable where their identity can be verified.

When debug service identity cannot be verified, an explicit `--legacy-worker-pid` can still enter independent Worker ownership validation and cleanup. No signal is sent to the unverified Front, debug state is retained, and a nonzero exit code reports that overall service shutdown remains unconfirmed. If OAuth timeout cleanup fails during identity revalidation or exit waiting, status queries return `authorization_cleanup_failed`, retain pending records and credentials, and do not write an `expired` exit marker. Later queries continue to check the process state.

develop also sends the optional native `process_started` marker to tolerate clock-correction differences between observers. If that API is unavailable, the marker is null and valid ticks remain usable. It cannot replace the creation time or ticks required by protocol 2, or relax legacy timestamp identity checks. Comparable ticks still take priority.

## Automatic continuation of persistent Teams

Normal persistent Teams record execution intent in the existing Session lifecycle resource when work starts. After a Worker exits, its replacement Runtime acquires only orphaned intents for its own deployment that should still execute. No browser connection or user “continue” message is required. Historical busy rows alone never authorize recovery.

Recovery preserves the session, Team and checkpoint through the SDK's no-input start API. A replacement does not impersonate an old dispatch, replay the original Query or tools, or answer approvals. Missing checkpoints or bindings fail instead of creating a new Team.

After `team.recovered`, an executing leader continues and an interrupted approval remains waiting. If the restored leader is idle, the application sends at most one attributed Runtime recovery notice per generation, quoting original human instructions from the existing transcript and asking it to reconcile saved context, tasks, files and effects before continuing. Missing instructions or an exceeded context budget fail explicitly rather than silently losing the task. This is not a new user task or a guarantee of exactly-once arbitrary effects. Unknown results require reconciliation or an explicit boundary.

The Session Coordinator owns recovered work as `TEAM_BACKGROUND` for normal cancellation and close. Paused, cancelled, archived, deleted or ended work is not resurrected. Lifecycle locks, process creation times and recovery tokens fence ownership and wakeups. At most three consecutive admissions are attempted, with 10 and 20 seconds of backoff after the first two failures. Tool activity after ten stable minutes resets the failure count; exhaustion records `recovery_failed`.

`team.snapshot.recovery` and `team.recovery` expose queryable and live facts. `restored` means the runtime was rebuilt; new tool activity is separate progress evidence. Worker `agent_ready` alone is not Team recovery. Pre-upgrade tasks without intent need one normal same-session submission to arm this mechanism. Bounded jobs and organization/group-chat recovery remain outside this scanner.

A recovery stream that ends before emitting an admission event fails explicitly and releases its waiter; it does not imply successful recovery. A final recovery-snapshot read failure does not skip terminal notifications or runtime cleanup.

## Worker output logs and incident evidence

For both resident and `front_loopback` Workers, stdout inherits the launching process's output. Each launch appends stderr directly to a separate `runtime-worker-<UUID>[-<owner>].stderr.log`. Stderr, the latest error log, and Supervisor snapshots default to `<data directory>/logs/worker/` and follow `logging.unified_dir` and `logging.worker.dir`. Historical output can still be read from `worker-logs/` beside the previous IPC path.

A nonempty `JIUWEN_WORKER_LOG_DIR` takes precedence for these diagnostic files. Relative paths in that variable resolve against the Supervisor's current working directory. The IPC endpoint is configured independently.

The Supervisor does not read and relabel individual Worker output lines or create a separate stdout log file. Stderr can contain ordinary INFO records. Diagnose failures using the original log levels, exception tracebacks, and process exit code.

The same directory contains `latest-worker-error.log`, recording the most recent Worker's error diagnostics with its PID, exception type, message, and traceback. Before spawning a new Worker, the Supervisor attempts to remove the previous diagnostic and passes its path through the internal `JIUWEN_WORKER_DIAGNOSTIC_PATH` environment variable, which normally needs no manual configuration. This file is not a permanent per-Worker archive.

Workers using the same log directory share this fixed diagnostic file: starting a new Worker may clear another Worker's diagnostics, and concurrent writes may interleave. Use a separate log directory for each instance when diagnostic isolation is needed. Each launch's separate stderr file remains available for troubleshooting.

The Worker records top-level exceptions, HELLO failures, and ERROR logs, including unhandled asyncio task exceptions. HELLO failure diagnostics are persisted before closing IPC so that the parent can read them when cleanup starts; ordinary ERROR logs retain background writing. Diagnostic write failures do not replace the original exception. When Worker startup fails, the Supervisor reports the diagnostic path and at most the final 16 KiB while reaping the child. Missing or unreadable diagnostics report their unavailability. Ordinary stderr remains in its original file.

Stderr uses the `max_bytes` and `backup_count` of the service that owns its output directory. Use `logging.worker` for the Worker log directory or a dedicated stderr path. The global defaults are 20 MiB and 20 archives. See [log directory ownership](Logs.md#53-changing-where-logs-are-stored). The stderr threshold has a four-byte minimum to preserve complete UTF-8 characters. `backup_count: 0` disables the rotation and retention thread. The Worker's background thread checks every five seconds, copies the output into archives, and truncates the original file without replacing its descriptor. A resident Worker continues rotation after its Front exits. Archive names use the machine's local time at rotation in `runtime-worker-<UUID>[-<owner>].stderr_<local-date>_<local-time>_<nanoseconds>.log`. Each Worker's archives are ordered by their strictly increasing nanosecond suffix. Larger bursts produce multiple archives. The retention budget is the threshold multiplied by the archive count, up to 400 MiB with the defaults. The active file can temporarily exceed the threshold between checks.

The Worker maintenance thread cleans up historical files on its first run and every 60 seconds. With the factory rotation settings, the retention budgets are as follows.

- Worker outputs confirmed closed and their completed archives share a limit of the newest 20 eligible files and 400 MiB.
- `supervisor-<PID>-<timestamp>.txt` snapshots separately retain the newest 20 files and at most 400 MiB.
- Temporary archives left by interrupted rotation are removed once confirmed closed and past the 60-second protection period, preserving their complete source log.
- New Linux/macOS base filenames include an ownership token. Linux derives it from the kernel boot UUID, PID/user namespaces, namespace init start time, and effective UID; macOS uses the kernel boot-session UUID and effective UID. POSIX cleanup requires a matching local token and a complete local handle scan before deleting a base log or temporary archive. It retains foreign tokens, legacy files without tokens, and files whose ownership cannot be established, including logs from previous boots or namespaces; these files remain outside the cleanup budget. A local scan or an old modification time cannot prove that a remote Pod has closed its file. Completed archives remain eligible regardless of their token.
- Files modified within the last 60 seconds are temporarily protected. Windows probes file delete sharing to protect inherited stderr handles without enumerating system processes. POSIX matches numeric real, effective, and saved UIDs before inspecting open files, so unresolved usernames and inaccessible files in other users' processes do not block cleanup. If process ownership or handles remain inaccessible, or the scan exceeds two seconds, base logs are retained with a warning; a partial scan is never treated as proof of closure. Completed archives can still be pruned. Archives that cannot be deleted while open in a viewer are retried later without blocking active-file rotation.

Stderr writes go directly to the inherited descriptor. Output written between copying the archive and truncating the active file can be lost. Maintenance runs outside the business event loop, failures produce warnings, and shutdown waits at most 0.2 seconds for the maintenance thread. When a configured stderr file cannot be validated at startup, rotation stays disabled and emits a warning.

At startup, a real Worker creates `get_worker_logs_dir()/worker-<pid>-<time>.fault.log`. On fatal errors and some handled native exceptions on Windows, `faulthandler` records only the Python stack of the faulting thread. If the Worker cannot open the fault log, it uses stderr and still records only that thread. Startup cleanup keeps the eight most recent fault logs and removes each expired log with its backup.

A dedicated thread checks the current file every five seconds by default. Only when the file exceeds 5 MiB does the thread save the last 5 MiB to `worker-<pid>-<time>.fault.log.1`, replacing the previous backup. It then truncates the current file in place. If archiving fails or the thread detects a write during the copy, it keeps the current file intact and retries on the next check. The file can exceed the threshold between checks or during retries.

Heartbeat processing performs no fault log I/O. Maintenance never requests a stack dump. Analyzing native access violations still requires evidence such as an OS minidump. For business-loop stalls, check `worker_stall_context` in the Supervisor diagnostic snapshot for the stack reported by the Worker heartbeat.

The Worker process owns the fault file. Repeated enabling does not reopen it. On normal exit the Worker disables the fault handler, signals the maintenance thread to stop, and closes the file. Failed startup also releases any opened file.

Supervisor incidents include observation time, Worker instance, available exit code, RSS, thread count and available system memory. No command lines, model inputs or queued business payloads are collected. Evidence failures do not block recovery; these improvements do not prove the underlying heartbeat or crash cause is fixed.
