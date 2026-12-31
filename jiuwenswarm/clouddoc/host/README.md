# host

Where co-scribe meets the agent runtime. Together with `settings`, this is the only
part of the package allowed to import the rest of `jiuwenswarm` and `openjiuwen`;
everything below it is plain Python over the platform contract.

**Purpose.**

| Module | What it is |
|---|---|
| `turn` | which turn this is, read from the request binding: unattended or not, for which document, comment and watch level |
| `permissions` | the scene decision for an unattended turn: a tool outside the closed set is refused, not parked behind a prompt nobody can answer |
| `agent` | the adapter's per-session state: the toolkit, the authorization snapshot, the closed-set strip, tool registration |
| `file_guard` | the rail that keeps generic file tools off co-scribe's own files and platform-CLI writes off the documents it governs, and tells the model which names are cloud documents |
| `bridge` | the toolkit's tool cards as openjiuwen local functions |
| `gateway` | the Gateway's side: one watcher per configured connection, the adoption policy's watches, start and stop |

The core calls these at three files, a few lines each. The agent adapter
(`server/runtime/agent_adapter/interface_deep.py`) holds a `CloudDocSessionTools`,
calls `update` at the end of every request's tool refresh, builds the file guard
into its rail table, and hands `turn_snapshot` to each place it builds the
permission rail. The permission rail (`agents/harness/common/rails/interrupt/interrupt_helpers.py`)
calls `unattended_scene` first in its scene hook. The Gateway's bundled plugin
(`extensions/co_scribe/extension.py`) starts and stops the `CloudDocService` in
`gateway`, whose watchers dispatch the unattended turns.

**Public names.** `CloudDocFileGuardRail`, `unattended_scene`,
`resolve_unattended_turn`, `set_fallback_snapshot`, `is_unattended_turn`,
`turn_doc_id`, `turn_comment_id`, `turn_mode`, `turn_progress`,
`CloudDocSessionTools`, `to_openjiuwen`, `CloudDocService`, `switched_on`,
`watchers_enabled`, `issue_by_policy`.

**Imports.** every package below; the host's rail base classes, configuration,
permission table and request contextvars; `openjiuwen` rail, tool and message types.
