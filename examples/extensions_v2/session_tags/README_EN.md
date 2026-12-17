# Current-session tags example

Create a ZIP with `manifest.json`, `extension.py`, `README.md` and `README_EN.md` at its root. Install it through existing extension management; package ID: `example.session-tags`, example version 1.1.0. In an existing accessible session, send:

```text
/session_tag add pending
/session_tag read
/session_tag rename pending completed
/session_tag read
/session_tag remove completed
/session_tag read
```

Add returns `{"tags":["pending"],"changed":true}`. Rename returns `{"tags":["completed"],"changed":true}`; read reflects the current label. Remove returns `{"tags":[],"changed":true}`, followed by an empty read. Other labels remain unchanged. Repeating an add or removing an absent label returns `changed=false`.

The native host request supplies the trusted SessionContext and identity. This package subscribes to `server.run_command` and calls `ops.session.tags()` or `ops.session.tag(label, action=...)`; these dispatch `session.tags` and `session.tag`. Its query/change handlers continue to the default CORE via `next_handler`. The package does not collect context, write metadata, or invoke UI rendering.

Labels are NFC-normalized, trimmed and case-sensitive: 1–64 characters each, at most 32 per session. Control characters are rejected. Labels are shared session data, not authorization. Errors return `{"error":"CODE"}`; wrong/missing identity, lifecycle barriers and corrupted data do not become empty collections.

In `on_change`, construct new input to rewrite valid `tag`, `action` and `new_tag` fields, or return `{"deny":"reason"}` before next. Ops consume the event chain's final result. The default CORE performs storage operations; USER handlers may handle the request or adjust its result. Ops retain the host-bound session. The current chain does not rematch handlers; call Ops again to start a new matching chain.

Tag events do not require private invocation frames. Cancellation follows normal asynchronous call semantics: an existing storage thread may still finish its write. Read again when confirmation is needed.

Only current-session read/add/remove/atomic rename are implemented. List queries and filtering are out of scope. Independently inspect `tags` in the session's `metadata.json`; uninstall/reinstall the example and read again to verify session-owned persistence.

Call `await ops.session.tag("pending", action="rename", new_tag="completed")` for one atomic replacement in the original position. It needs no spare capacity at the 32-label limit. A missing source raises TAG_NOT_FOUND; a destination occupied by another label raises TAG_ALREADY_EXISTS. Neither error writes metadata. The same normalized name returns changed=false, provided the source exists. Repeating the original rename after success raises TAG_NOT_FOUND; read back before retrying.

Use `/session_tag rename "pending work" "completed work"` for names containing spaces. Exactly two quoted arguments are required; malformed/missing arguments return EXPECTED_RENAME_OLD_AND_NEW. Existing add/remove parsing is unchanged. Upgrade an existing 1.0.0 example through normal management, or uninstall then install 1.1.0; session data remains.
