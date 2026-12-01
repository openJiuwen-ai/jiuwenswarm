# A2UI Generated UI

A2UI is an optional generated UI capability in JiuwenSwarm, natively supported only by the Web channel. It lets an agent return standardized UI messages for forms, confirmations, structured details, comparisons, and similar workflows, then lets the Web frontend render those messages as interactive components.

## Module Location

Backend A2UI code lives under `jiuwenswarm/server/runtime/a2ui/`. The capability belongs to the AgentServer runtime response path and is not a top-level shared package under `jiuwenswarm/`.

Frontend rendering code lives under `jiuwenswarm/channels/web/frontend/src/features/a2ui/`. The Web frontend only enters A2UI code when rendering assistant messages or sending interaction events.

## Relationships

| Module | Integration point | Responsibility |
| --- | --- | --- |
| `server/runtime/a2ui` | Backend A2UI implementation | Config parsing, Web channel policy, protocol prompts, response parsing, schema validation, repair/finalization |
| `agents/harness/common/rails` | Response prompt rail | Inject the A2UI runtime prompt only for Web channel requests when enabled; remove it for non-Web channels or when disabled |
| `server/runtime/agent_adapter` | Agent input/output adapter | Convert A2UI client events into model-readable prompts and finalize complete assistant responses only for the Web channel |
| `gateway/message_handler` | Message output path | Keep a compatibility hook; non-Web channels do not run A2UI fallback or renderer logic |
| `gateway/channel_manager/web` | Web config API | Expose the A2UI top-level toggle without exposing protocol internals |
| `channels/web/frontend/src/features/a2ui` | Web A2UI feature | Parse `<a2ui-json>` blocks, register renderers, render components, wrap action events, fill visible choice defaults |
| `channels/web/frontend/src/hooks/useWebSocket.ts` | Generic transport hook | Provide `sendStructuredChatContent` without importing A2UI feature code |

## End-To-End Flow

1. A Web user sends a natural-language message.
2. The Agent prompt rail injects the A2UI runtime prompt when the request is from the Web channel and A2UI is enabled.
3. The model may return normal text plus a `<a2ui-json>...</a2ui-json>` block for suitable UI workflows.
4. The AgentServer finalizer validates the complete assistant response and invokes the repair prompt when needed.
5. The Web frontend parses the A2UI block from the assistant message and renders components.
6. When the user clicks a button or submits a form, the frontend wraps the A2UI client event as structured chat content.
7. The backend converts the event into a model-readable prompt for the Web channel and continues the conversation.

Non-Web channels do not enter this A2UI path: no A2UI prompt injection, no A2UI client-event prompt conversion, no A2UI response finalization, and no A2UI text fallback. They continue to use the normal text/Markdown conversation path.

## Configuration

Default configuration lives in `jiuwenswarm/resources/config.yaml`:

```yaml
a2ui:
  enabled: false
  protocol_version: "0.8"
  stream_validation_enabled: true
  non_web_fallback_enabled: false
```

A2UI can be controlled through:

- Web config panel: the `A2UI` top-level toggle.
- User workspace config: `a2ui.enabled` in `config.yaml`.
- Environment variable: `JIUWENSWARM_A2UI_ENABLED=false` or `true`.

A2UI is disabled by default. It must be explicitly enabled before the Web channel injects the A2UI prompt and runs response finalization.

`non_web_fallback_enabled` is kept only for compatibility with older configs. A2UI is currently Web-only, so non-Web channels always bypass A2UI.

Legacy `JIUWENCLAW_A2UI_*` environment variables are not supported after this PR update on June 4, 2026. Use the `JIUWENSWARM_A2UI_*` prefix for all A2UI runtime overrides.

## Declarative Charts

The A2UI 0.8 project Catalog adds `Chart` on top of the Basic components for structured data workflows such as sales trends, task statistics, resource monitoring, and product comparisons. A Chart remains a component inside `surfaceUpdate`; it does not add a top-level message, HTTP/WebSocket API, or client event.

Supported chart types:

- `line`: line charts;
- `bar`: horizontal bar charts;
- `column`: vertical column charts;
- `pie`: pie charts (proportions of a whole, exactly one series);
- `scatter`: scatter plots (x/y point distributions);
- `area`: area charts (filled lines).

`bar`, `column`, and `area` also accept the top-level `stacked: true` modifier.

### Fields and Limits

| Field | Contract |
| --- | --- |
| `type` | Required: `line`, `bar`, `column`, `pie`, `scatter`, or `area` |
| `title` | Optional `{ "literalString": "..." }` or `{ "path": "/report/title" }` |
| `categories` | Required `{ "literalArray": ["..."] }` or `{ "path": "/report/categories" }`; must be an empty array for scatter |
| `series` | Required `{ "literalArray": [{ "name": "...", "data": [1, 2] }] }` or `{ "path": "/report/series" }`; pie takes exactly one series, and scatter points are `[x, y]` pairs |
| `stacked` | Optional boolean, default false; supported only for `bar`, `column`, and `area` |
| `xAxis` / `yAxis` | Optional objects supporting only `show: boolean` and a literal/path `title`; ignored by pie |
| `legend` | Optional boolean or `{ "show": true, "position": "top" }`; position may also be `bottom`. Defaults to visible at the top |
| `height` | Optional pixel height; defaults to 320 and accepts 200–640 |

Both frontend and backend enforce these limits:

- At most 8 series (exactly 1 for pie, with 0 as a valid empty state), 2000 categories, 2000 points per series, and 10000 total numeric points per chart;
- Titles are limited to 256 characters; categories, series names, and axis titles are limited to 128 characters;
- Values must be finite, not booleans, with absolute value no greater than `1e15`. Decimal numeric strings such as `"123"`, `"-1.5"`, or `"1e3"` are also accepted (full-string match, no surrounding whitespace, at most 32 characters) and normalized to numbers by the frontend;
- Points of `line`, `bar`, `column`, and `area` may be null: lines and areas render a gap, bars and columns render a missing bar; pie and scatter reject null;
- Series names must be non-empty and unique; except for scatter, every non-empty series must have exactly as many points as categories;
- A Chart with no plottable points (empty categories, zero series, all-empty series data, or all-null series) is a valid empty state. Invalid paths, missing data, length mismatches, and limit violations reject the current Chart without truncation or implicit point filling.

### Literal Multi-Series Example

The following object can be the properties of a `Chart` component in `surfaceUpdate.components`:

```json
{
  "type": "line",
  "title": { "literalString": "Quarterly Sales" },
  "categories": { "literalArray": ["Q1", "Q2", "Q3", "Q4"] },
  "series": {
    "literalArray": [
      { "name": "Enterprise", "data": [120, 168, 204, 260] },
      { "name": "Team", "data": [80, 112, 146, 190] }
    ]
  },
  "xAxis": { "show": true, "title": { "literalString": "Quarter" } },
  "yAxis": { "show": true, "title": { "literalString": "Revenue" } },
  "legend": { "show": true, "position": "top" },
  "height": 360
}
```

Use `bar` for a horizontal bar chart, `column` for a vertical column chart, or `area` for a filled line chart (optionally with `stacked: true`).

A pie chart reuses categories as slice labels with exactly one series; a scatter plot takes an empty `categories` array and `[x, y]` point pairs per series:

```json
{
  "type": "pie",
  "title": { "literalString": "Region share" },
  "categories": { "literalArray": ["North", "South", "East", "West"] },
  "series": { "literalArray": [{ "name": "Share", "data": [40, 25, 20, 15] }] }
}
```

```json
{
  "type": "scatter",
  "title": { "literalString": "Latency vs errors" },
  "categories": { "literalArray": [] },
  "series": {
    "literalArray": [
      { "name": "API", "data": [[12, 3], [20, 7], [8, 1]] },
      { "name": "Web", "data": [[5, 2], [30, 9]] }
    ]
  }
}
```

### Data Binding and Updates

`title`, `categories`, `series`, and axis titles can read from the owning surface data model. Bound `series` data has the same shape as the `literalArray` content:

```json
{
  "type": "column",
  "title": { "path": "/report/title" },
  "categories": { "path": "/report/categories" },
  "series": { "path": "/report/series" }
}
```

When a later `dataModelUpdate` changes `/report` for the same surface, the Web frontend validates the new values, rebuilds the chart view, and reuses the chart instance. Data models remain isolated between messages and surfaces. Complete authoritative literal and path + `dataModelUpdate` messages live under `jiuwenswarm/server/runtime/resources/a2ui/examples/0.8/`.

### Security, Degradation, and Export

Chart does not expose raw ECharts `option`, arbitrary HTML, JavaScript, functions, executable `formatter`, `renderItem`, remote scripts, or chart-click actions. Titles, categories, and series names are handled only as text; tooltip and legend interactions do not send backend actions.

The Web frontend uses official ECharts modules with dynamic imports. Empty data does not load the chart runtime. Invalid input produces a local error, while a runtime loading or rendering failure for valid data produces a textual summary without affecting other components on the surface. Charts support themes, container resizing, accessible text summaries, and history restoration.

Long-image sharing uses the existing `data-share-image-render-state` protocol to wait for the first completed render. Completion or a bounded two-second fallback ends the wait; empty and error states also finish waiting, so a runtime that never emits its completion event cannot block export indefinitely.

### Release Compatibility

Chart requires coordinated releases: deploy the Web frontend with the Chart renderer first, then deploy the backend that generates Charts. Older Web versions may render unknown components as empty content. Mixed old/new frontend deployments and runtime Catalog capability negotiation are not supported in this first version. The existing A2UI toggle and non-Web channel behavior remain unchanged. Group chat channels render Markdown only: group members never receive the A2UI prompt, and any A2UI payload in a member message is degraded to a bounded text summary before publication.

## Dependency Versioning

The backend SDK dependency is pinned as `a2ui-agent-sdk==0.2.1` for repeatable builds. Upgrades should update the dependency lock, rerun protocol validation tests, and verify the Web renderer build in the same change.

Web Charts use the official `echarts@6.1.0` package (Apache-2.0), with resolved dependencies locked in `package-lock.json`. Upgrades should recheck browser compatibility, dependency security, the allowlisted option adapter, and asynchronous build output.

## Boundary Rules

- A2UI is optional. Disabling it, or failing to read its config, must not break the normal text/Markdown path.
- A2UI channel support is centralized in `jiuwenswarm.server.runtime.a2ui.integration.is_a2ui_channel`; currently only `web` returns true.
- Backend host code should call only the thin `jiuwenswarm.server.runtime.a2ui.integration` facade, not protocol, repair, or schema internals.
- The WebSocket hook stays generic and must not import A2UI types or renderers.
- Web A2UI logic stays under `channels/web/frontend/src/features/a2ui/` instead of spreading into generic components or transport code.
- Non-Web channels do not perceive A2UI and do not need renderer, schema, client-event, or fallback knowledge.

## Test Coverage

Related tests live in:

- `tests/unit_tests/a2ui/`
- `tests/system_tests/test_a2ui_system_flow.py`
- `tests/ui_e2e/a2ui_chart_report.py` (a deterministic real-browser fixture, not a full model/Gateway conversation)
- `jiuwenswarm/channels/web/frontend/scripts/test-a2ui-action-defaults.mjs`

Common verification commands:

```powershell
uv run pytest tests/unit_tests/a2ui tests/system_tests/test_a2ui_system_flow.py -q
cd jiuwenswarm\channels\web\frontend
npm run build
npm run test:a2ui-chart
node scripts/test-a2ui-action-defaults.mjs
```

Run the deterministic real-browser Chart suite from the repository root (local Chrome/Chromium and frontend dependencies required):

```bash
uv run python tests/ui_e2e/a2ui_chart_report.py --report-dir .local/a2ui-chart/browser
```

The suite records the actual browser version and local performance observations; it does not establish Chrome/Chromium 107 coverage or a real model/Gateway conversation.
