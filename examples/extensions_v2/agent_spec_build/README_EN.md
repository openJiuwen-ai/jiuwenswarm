# Agent build example

Place `manifest.json`, `extension.py` and both README files at the root of a ZIP. Install and enable it through extension management. Start a Work or Code session or run a full reload. This sets a limit of 100 iterations and a task-loop timeout of 1800 seconds. `ReviewRail` logs invocation starts. Calling `demo_text_length` on `你好abc` returns 5.

Remove both factory assignments for a settings-only extension. Use `{"mode": "code"}` in place of `{}` for Code only. Call `await next_handler(event)` once, edit its output and return that same object. Supply synchronous factories callable without arguments. Each tool name must match its dictionary key.

Choose the `DeepAgentSpec` fields to edit in your handler. For example, set `output.spec.card.name = "review_agent"` after receiving the output to rename the main agent while keeping its ID. Disable the package and reload to restore its name. Values must still be valid, and tool names must avoid collisions with built-in tools. Enable only trusted packages.

Disable the example and verify the defaults on the next full build. Specs may contain model credentials. Avoid logging or forwarding the full object.
