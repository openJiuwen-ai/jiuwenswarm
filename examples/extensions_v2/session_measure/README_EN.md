# Session measurement notification example

The package subscribes to `session.measure`, logs context window changes, and provides `/session_measure`. The host supplies SessionContext and existing observations. No Adapter changes, model credentials, UI code or ui.render calls are needed.

Place this directory's four files at the root of a ZIP and install it using the existing AgentServer extension installer. Run `/session_measure` in an existing conversation. The command returns `session_id`, the measurement `receipt`, and recorded `notifications` for that host-bound identity.

For example, a first explicit check can produce `{"context_tokens":120,"context_window_tokens":1000,"usage_percent":12,"changed":["context"]}`. Rechecking the same snapshot preserves the adapter's capacity and percentage. It returns `{"changed":[]}` without another notification. A missing reading also produces an empty receipt. Older notifications represent past observations.

The command calls `ops.session.measure()` once. The separate `usage` field was removed to avoid a second history read. Use `notifications` for observations received by the example, or call `ops.session.usage()` directly when you only need the current usage.

The host checks incoming usage snapshots automatically only while a USER or BUILTIN handler subscribes to `session.measure`. A live handler can still call `await ops.session.measure()` without a subscription. The host compares and publishes the same window readings, so a change in the native percentage triggers `context` even when the token count is missing. Automatic checks use the bound snapshot and skip history reads. An explicit check without a bound snapshot may read history through the existing usage query. Forward the notification with `await next_handler(event)`.

The example keeps the latest 64 notifications and clears them on reload. The native and command paths share a baseline per tenant, session directory and session ID, even when the native update omits the channel or user. Look for `session.measure session=` in logs. `tests/unit_tests/extensions_v2/test_session_measure.py` exercises real ZIP installation and Registry/Ops/EventBus round trips with controlled history; it does not require a model or frontend.


## Choosing a subscription

- Keep `context.usage.updated` for per-request token and cache totals. Existing handlers can continue reading `event.event_input.request_id`.
- Use `session.measure` for changes to the context token count, window capacity, or usage percentage. Check `event.event_input["changed"]` and read the percentage with `event.event_input["usage_percent"]`.

Automatic notifications also include the current request. An example payload follows.

```json
{
  "session_id": "A", "request_id": "r1", "model": "main",
  "input_tokens": 320, "output_tokens": 40, "total_tokens": 360,
  "cache_tokens": 80, "cache_hit_rate": "25.0%",
  "context_tokens": 120, "context_window_tokens": 1000, "usage_percent": 12.04,
  "changed": ["context"]
}
```

Use `event.event_input.get("request_id")` to identify native request details. Explicit checks omit those fields. Both notification paths use top-level window fields. The independent `ops.session.usage()` query still returns its nested `context` object.

The first reading of 120/1000 triggers a notification. A new user turn with the same window reaches only the per-request listener. When the reading rises to 240/1000, the next measurement reports `["context"]`. To read the turn count separately, call `await ops.session.turns()`.

Each session waits for the previous notification to finish before measuring again. During a burst, the host keeps only the latest consecutive pending automatic update and checks it for changes when its turn arrives. Explicit checks keep their own place in the queue. Different sessions can run in parallel. Subscribe to `context.usage.updated` for per-request accounting.
