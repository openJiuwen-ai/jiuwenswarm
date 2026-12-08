# Current-session tags example

Create a ZIP with `manifest.json`, `extension.py`, `README.md` and `README_EN.md` at its root. Install it through existing extension management; package ID: `example.session-tags`. In an existing accessible session, send:

```text
/session_tag add pending
/session_tag read
/session_tag remove pending
/session_tag read
```

Results are `{"tags":["pending"],"changed":true}`, `{"tags":["pending"]}`, `{"tags":[],"changed":true}`, then `{"tags":[]}`. Other labels remain unchanged. Repeating an add or removing an absent label returns `changed=false`.

The native host request supplies the trusted SessionContext and identity. This package subscribes to `server.run_command` and calls `ops.session.tags()` or `ops.session.tag(label, action=...)`; these dispatch `session.tags` and `session.tag`. Its query/change handlers continue to the default CORE via `next_handler`. The package does not collect context, write metadata, or invoke UI rendering.

Labels are NFC-normalized, trimmed and case-sensitive: 1–64 characters each, at most 32 per session. Control characters are rejected. Labels are shared session data, not authorization. Errors return `{"error":"CODE"}`; wrong/missing identity, lifecycle barriers and corrupted data do not become empty collections.

Change `event.event_input["tag"]` in `on_change`, or return `{"deny":"reason"}` before next. The action and target identity are protected. After CORE commits, fabricated success/denial outputs cannot replace its actual receipt.

Only current-session read/add/remove are implemented. List queries and filtering are out of scope. Independently inspect `tags` in the session's `metadata.json`; uninstall/reinstall the example and read again to verify session-owned persistence.
