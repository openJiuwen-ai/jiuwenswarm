# Custom chat parameter example

Package ID: `example.chat-params`. Put manifest.json, extension.py, README.md and README_EN.md
at the ZIP root and install through the existing `extensions.v2.install` management entry.
The source example is not installed automatically. No UI changes or ui.render are required.

Add this object to the existing chat.send params (or use it as the HTTP request body for
`/api/v1/chat/completions`, with the existing authentication and session access setup):

```json
{
  "session_id": "session-a",
  "query": "Generate this week's report",
  "extension_params": {
    "example.report": {"style": "brief", "max_items": 3, "include_summary": false}
  }
}
```

`style` is brief or detailed (default brief), `max_items` is an integer from 1 to 20
(default 5), and `include_summary` is a boolean (default true). Defaults also apply when
the entire extension_params field is omitted. Other plugin namespaces are preserved.

The chat.params USER validates and normalizes these fields, then calls next. CORE returns
a candidate; the host binds the final result after the entire chain returns. The plugin's
existing prompt.context USER reads the host-bound metadata.chat_params and adds a report
prompt block. The block follows the current prompt language. Parameters are not arbitrary
model API arguments and do not override the session, content, model or permissions.
If another USER removes individual report fields after next returns, the prompt consumer
uses the defaults above for missing fields. A removed or empty namespace adds no report block.

### Try `ops.request.params()` with `/report_preview`

Install version 1.1.1 on a server that supports `ops.request.params()`. In a single-agent chat
in the personal Web edition, type `/rep` to see `/report_preview` with “Preview the settings for this report”.
Select the command and send it to see the settings. The handler in `extension.py` registers the command.
The optional `display.commands` entry in `manifest.json` supplies its description.

To verify custom parameters, change `query` in
the example above to `/report_preview` and keep `extension_params` in that request.
The `server.run_command` handler calls `await ops.request.params()` before model execution
and prints only the three supported report options.

```json
{"style": "brief", "max_items": 3, "include_summary": false}
```

Send `/report_preview` again without the extension field. The current request receives the
defaults `brief / 5 / true`. Any plugin handler within the live, confirmed request may use
the same Ops method independently of `prompt.context`. Completed requests are unavailable.

`CHAT_PARAMS_READY session=... request=...` logs the USER invocation. Verify the final
Adapter input as well: a log line alone does not prove the prompt was consumed.
`max_items=0` produces CHAT_PARAMS_DENIED / EXAMPLE_REPORT_INVALID_COUNT before Adapter or
model execution. Invalid style or summary uses the corresponding example reason code.

Each request gets its own snapshot; parameters are not persisted in session metadata or
inherited by the next turn. See [S_24](../../../.agents/agent-docs/specs/jiuwenswarm/extensions_v2/S_24_chat-params.md)
for supported inputs and failure semantics. The public Runtime acceptance test installs
the real ZIP and inspects real Adapter input, replacing the external model with a probe.
