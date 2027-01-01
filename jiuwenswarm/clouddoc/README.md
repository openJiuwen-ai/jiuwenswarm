# clouddoc: co-scribe, the native cloud-document co-editing feature

Co-scribe lets the agent act as a collaborator inside shared Google and Feishu
documents, sheets and slides: attended from a chat, or unattended when a
collaborator @-mentions it in a comment, under a per-document watch the owner
grants and can revoke, with a receipt for every write.

The feature arrives in this package one module at a time, bottom-up. Outside the
package, only the agent adapter, the permission rail and the Gateway's `co_scribe`
plugin call into it, all through `host` (`tests/unit_tests/clouddoc/test_clouddoc_regressions.py`
holds that list), and no cloud-document turn runs until the plugin starts the watchers.

| Module | Status | What it holds |
|---|---|---|
| `wording`, `settings` | landed | text normalisation; the one place below `host` that reads the deployment's configuration |
| `providers` | landed | the platform contract, the text map, shared format helpers, both platform implementations, the factory and the router |
| `edits`, `receipts`, `workmode` | landed | range and result rails, the receipt ledger, the working-style file |
| `authority`, `state` | landed | watch grants and the audit journal; the watcher's state |
| `tools` | landed | the tools the agent calls |
| `watch` | landed | the unattended path |
| `host` | landed | where the agent runtime and the Gateway call in: the turn's authorization, the permission scene, the session's tools, the file guard, the watchers' start |

Imports go one way, bottom to top in that table; `tests/unit_tests/clouddoc/test_clouddoc_regressions.py`
enforces it.
