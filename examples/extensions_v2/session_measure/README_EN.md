# Session measurement notification example

The package subscribes to `session.measure`, logs changes, and provides `/session_measure`. The host supplies SessionContext and existing observations. No Adapter changes, model credentials, UI code or ui.render calls are needed.

Place this directory's four files at the root of a ZIP and install it using the existing AgentServer extension installer. Run `/session_measure` in an existing conversation. The command returns `session_id`, the measurement `receipt`, read-only `usage`, retained native-user `turns`, and recorded `notifications` for that host-bound identity.

For example, a first available reading can report `{"changed":["context","turns"]}` with `{"context_tokens":120,"context_window_tokens":1000,"usage_percent":12,"turns":2}` in the notification. The separate usage query still returns `{"tokens":120,"window":1000,"percent":12}` in `usage.context`. These numbers are illustrative; actual data comes from the session. If an automatic notification already arrived or readings did not change, the receipt is `{"changed":[]}` and no new event is emitted. Missing observations also produce no notification, not fabricated zero usage. The command returns independent query results in `usage` and event inputs in `notifications`.

Native accepted usage snapshots publish automatically. A plugin may explicitly call no-argument `await ops.session.measure()` inside a live host-bound Handler. `usage()` and `turns()` only query data and never cause measurement notifications. Forward the notification with `await next_handler(event)`. To inspect details, query usage directly.

The example keeps the latest 64 notifications and clears them on reload. The native and command paths share a baseline per tenant, session directory and session ID, even when the native update omits the channel or user. Look for `session.measure session=` in logs. `tests/unit_tests/extensions_v2/test_session_measure.py` exercises real ZIP installation and Registry/Ops/EventBus round trips with controlled history; it does not require a model or frontend.

## Migrate an existing subscription

The host has removed `context.usage.updated`. Register `session.measure` and update the handler before reloading the package. Read the session ID from `ops.session_context.session_id` and inspect `event.event_input["changed"]`. When `changed` includes `"context"`, read the top-level fields `context_tokens`, `context_window_tokens` and `usage_percent` for occupied tokens, capacity and percentage. Unknown readings are null. Read the committed turn count from `event.event_input.get("turns")`. Native notifications also carry the request fields from the previous event. Read them as mapping keys instead of attributes.

After a chat round, run `/session_measure` and look in `notifications` for an entry with a `request_id`. This example shows just the request fields.

```json
{
  "session_id": "A", "request_id": "r1", "model": "main",
  "input_tokens": 320, "output_tokens": 40, "total_tokens": 360,
  "cache_tokens": 80, "cache_hit_rate": "25.0%",
  "context_window_tokens": 1000, "usage_percent": 12.04
}
```

The 320 input tokens include 80 cache hits. A request can span multiple model calls. The current window occupancy is in `context_tokens`. Team sums only paired leader calls and uses the outer request ID. The hit rate is null for zero input or missing readings. Explicit checks retain the two window fields and omit the other eight. A native reading of 12.04 means 12.04%. The query still reports a rounded 12. Changes in request counters alone do not trigger a notification, so notifications cannot reconstruct a complete bill or count turns.
