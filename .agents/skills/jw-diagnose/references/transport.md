# Process identity and communication

## Launch and ownership

Read `jiuwenswarm/start_services.py::_build_commands` and `_run`. Plain startup uses all mode, launches App with --keep-worker and serves built Web assets. App supervises Gateway and AgentServer, with optional recovery assistance. Front and Runtime Supervisor share the AgentServer process. Supervisor can attach to a resident Worker. Tools can be additional children of that Worker. Check observed listeners and active startup records, since default ports may be reassigned.

Match PID and birth first. Verify the Worker socket under the selected root's run directory or the deployment-specific fallback for a long Unix path. A separate PID can be a resident, a replacement or an overlapping shutdown. Compare worker_instance, generation, attachment time and retirement records. If a process is hidden by permissions, record missing coverage. Never open a fresh Supervisor connection to inspect a live Worker.

## Follow both directions

| Boundary | Evidence to match |
|---|---|
| Browser and Web proxy | Browser console, network timing, HTTP status, WebSocket open/close, reconnect and first visible change |
| Web to Gateway | Proxy route, attempted send, Gateway receipt, connection identity and outbound queue |
| Gateway to Front | Request ID, Front receipt, routing, rejection or admission |
| Front to Supervisor | request_forwarding, request_received, request_sent, dispatch identity |
| Supervisor to Worker | IPC receive, request_queued, runtime_dispatch_started, generation |
| Worker to Front | Published event, sequence, wire_delivered, delivery_ack_received, completion_sent, completed |
| Front to browser | Gateway receipt, actual client receive, reducer decision, history reconciliation and rendered state |
| Tool or provider | Local start, connection or pool wait, first byte/event, inter-event gaps, retry and local terminal state |

Not every route traverses every component. Check `tests/unit_tests/agentserver/test_request_delivery_diagnostics.py` for current request handoffs. Keep dispatch, session, round, connection and sequence distinct. Match response and retry to the same attempt. Treat measured adjacent gaps as intervals that may contain queueing and application work. A successful Gateway handoff proves only that boundary. HTTP success can precede an SSE failure. To examine subprocess pipes, check that stdout and stderr are drained while the producer waits.

## IPC and backpressure

Default resident IPC uses a Unix socket on POSIX or a named pipe on Windows. Inspect `jiuwenswarm/server/ipc/{session,stream,flow_control,send_budget}.py`. Distinguish pending message count from bytes and priority messages from business output. Check the direction relative to the process that reported it.

Compare consecutive values of `receive_pending`, `send_pending`, their byte counts, `forward_queued`, `forward_seconds`, `last_rx_age`, `worker_loop_beat_age` and `event_loop_lag_seconds`. Check negotiated receive credits and ACK progress. Inspect the oldest queued item and the consumer's progress. A single nonempty queue is normal during bursts. A live control thread may answer heartbeats while the business loop is blocked.

For interrupted flows check wrong-generation rejection, route replacement, replay cursors and duplicate delivery. Verify the final state after reconnect. Historical cases include `B_20261204_1057_control-thread-isolation` and `B_20261214_1425_session-burst-backpressure`. Look up the evidence and version in the bugfix index only after reconstructing the incident.

## Incident chains

Run `timeline --diagnosis-id RUN --request-id RID --lang en --format json` on an existing capture. Use `session --session-id SID --lang zh --format json` for a live investigation with session history. The same analysis is available in `analyze` and `report`. The visible event limit applies after reconstruction.

Read `causality.chains` by dispatch. Check the last recorded progress, first visible deviation and subsequent outcomes against their references. An earlier event may be missing. The helper keeps the latest 40 chains and renders up to 12 in text. Inspect `omitted` and narrow the selection when necessary. Check `causality.gaps` even when the list is empty.

- `observed` identifies an abnormal boundary. A later failure or recovery on the same route may have an independent cause.
- `wire` requires one Worker send, Supervisor rejection and negative Worker ACK in order for one wire ID and peer generation. For an earlier failed Front or Supervisor send, verify the same sequence on the send and rejection. A retry, missing generation or conflicting sequence can prevent this match.
- `probe` joins a [Worker stall](stalls.md#verify-the-running-request) to two fresh, independent loop stack observations. It corroborates the frame. Inspect the code and progress counters to establish why it stopped.

Keep local Supervisor epochs separate from peer generations. A diagnostic can show an active forward for a different request from the stalled task. Gateway timing in that snapshot can describe the last completed send. Use the request-specific Front slow-send log to distinguish lock wait from WebSocket write time.

Only use overlapping tool intervals and measured model spans as context. Verify actor, operation and ownership. Shared request IDs across attempts suppress these joins. A child agent's error does not establish the terminal outcome of the parent request. Check transport delivery, history and browser rendering independently.

## Automated evidence

Inspect `timeline --diagnosis-id RUN --request-id RID --format json`. The transport section separates dispatch, generation, Worker instance, round and attempt. ACK lookup uses wire ID and generation. A missing required ACK means unseen within this window. Inspect replay, route replacement and ignored ACKs. INFO logs can suppress intermediate streaming frames, so a sequence gap cannot by itself prove a loss. Report explicit delivery failure separately from missing observations. Cross-check lifecycle events against Worker process samples.

Resolve identifier ambiguity against the entire retained capture before narrowing the time window. Other attempts can share a request ID. Hiding those attempts must not turn a request-only record into proof about a particular dispatch. Only events within the selected window contribute timings, outcomes and counts.

Read each route's `outcomes` independently. A successful dispatch says the handler returned. A Worker cancellation can also return `ok=True`. A false completion flag means no positive receipt was reported at completion. Check late acknowledgements and explicit forwarding errors. A positive flag may represent just one frame. The Supervisor can acknowledge a duplicate without forwarding it again. Inspect `wire_ack`, `forwarding` and explicit client render events separately. Opposite frame outcomes can describe a stream with mixed results. Contradictory terminal flags require checking dispatch and generation. Compare references before claiming that two observations describe the same frame.

With an authorized `--ipc` launch, per-connection counts use actual ReceiveCredits operations from installation onward. Compare received, consumed, reserved and denied rates with remaining message and byte windows. Legacy channels may lack credit control. Supervisor queue slopes show net growth. Use the loopback port pairs in `local_sockets` as topology evidence only.

For an explicitly supplied local HAR, add `--har PATH` to timeline, analyze or report. Use a restricted capture of the affected use case. Each entry is a separate browser attempt. The importer keeps timing, status, a technical request ID when available, connection identity and WebSocket frame directions. Socket setup and HTTP wait include the observed browser phases. A WebSocket frame interval may include unrelated frames. SSE event timing needs explicit application records such as `sse.first_event`. HAR alone cannot establish browser rendering. If the HAR is outside a saved run's window, use a live query with explicit bounds.
