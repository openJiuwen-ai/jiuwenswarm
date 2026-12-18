# Session measurement notification example

The package subscribes to `session.measure`, logs changes, and provides `/session_measure`. The host supplies SessionContext and existing observations. No Adapter changes, model credentials, UI code or ui.render calls are needed.

Place this directory's four files at the root of a ZIP and install it using the existing AgentServer extension installer. Run `/session_measure` in an existing conversation. The command returns `session_id`, the measurement `receipt`, read-only `usage`, retained native-user `turns`, and recorded `notifications` for that host-bound identity.

For example, a first available reading can report `{"changed":["context","turns"]}` with context `{ "tokens":120, "window":1000, "percent":12 }` and turns=2. These numbers are illustrative; actual data comes from the session. If an automatic notification already arrived or readings did not change, the receipt is `{"changed":[]}` and no new event is emitted. Missing observations also produce no notification, not fabricated zero usage. The command reports the independent usage query under `usage` and the event payloads under `notifications`.

Native accepted usage snapshots publish automatically. A plugin may explicitly call no-argument `await ops.session.measure()` inside a live host-bound Handler. `usage()` and `turns()` only query data and never cause measurement notifications. Forward the notification with `await next_handler(event)`. To inspect details, query usage directly.

The example keeps the latest 64 notifications and clears them on reload. The native and command paths share a baseline per tenant, session directory and session ID, even when the native update omits the channel or user. Look for `session.measure session=` in logs. `tests/unit_tests/extensions_v2/test_session_measure.py` exercises real ZIP installation and Registry/Ops/EventBus round trips with controlled history; it does not require a model or frontend.


## Choosing a subscription

- Keep `context.usage.updated` for per-request token and cache totals. Existing handlers can continue reading `event.event_input.request_id`.
- Use `session.measure` for changes to the context window and committed turn count. Check `event.event_input["changed"]` and read the percentage with `event.event_input["context"].get("percent")`.

For two accepted requests with the same window and turn count, the first reading triggers a measurement. The second request still reaches the per-request listener even if only the request ID and input tokens change. If the window fill then increases from 120 to 240 tokens with the same turn count, the next measurement reports `["context"]`. The two events run independently.
