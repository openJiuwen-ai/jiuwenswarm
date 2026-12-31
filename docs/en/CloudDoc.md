# Cloud-document co-editing (co-scribe)

Co-scribe lets the agent work inside shared Google Docs and Feishu documents,
spreadsheets and slides as a collaborator:

- **In chat**, the agent reads and edits the documents you list.
- **In the document**, a collaborator mentions the agent in a comment. The agent
  answers in that comment's thread and, where it is allowed to, edits the passage
  the comment is anchored to. Nobody needs to be online for this.

In the default `mandate` mode every write is recorded in a receipt ledger, and in
the document the changed passage is highlighted so people can see what the agent did.

## Before you start

You need an account for the agent on each platform, with **edit** rights on every
document it should work in. A document the account can only comment on is not
taken on: the agent checks its access on the first poll and leaves such a document
alone.

- **Google**: a service account and its JSON key. Share each document with the
  service account's email as an editor. Google connections also need the Python
  packages `google-api-python-client` and `google-auth` in the same environment.
- **Feishu**: an app with the docs, sheets, slides and drive permissions, added to
  each document as an editor, and `lark-cli` with the app registered as a profile
  (`lark-cli config init --app-id <app id> --app-secret-stdin --name <profile>`).
  The key file is a JSON object with `app_id`, `bot_open_id` (the bot's open id;
  this is the address people mention) and, if the profile name differs from the app
  id, `profile`.

Keep key files outside the agent's workspace, in a directory named `clouddoc-keys`:
the agent's generic file tools cannot write there.

## Configure

Everything lives in the `clouddoc` section of `config.yaml`:

```yaml
clouddoc:
  enabled: true
  connections:
    - credentials_file: /path/to/clouddoc-keys/google-sa.json
      documents:
        - https://docs.google.com/document/d/1AbC.../edit
    - credentials_file: /path/to/clouddoc-keys/feishu-bot.json
      documents:
        - https://example.feishu.cn/docx/doxcnXyZ...
  auto_watch_on_adopt: apply_scoped
```

- `connections`: one entry per account. A document belongs to one connection only;
  if it is listed twice, the first listing wins and a warning is logged.
- `auto_watch_on_adopt`: `off` (the default) means the agent works on the listed
  documents from chat only. `apply_scoped` also lets it answer mentions in those
  documents and edit the passage a comment is anchored to. Setting it is your
  signature for every document listed; it has no end date and lasts until you set
  it back to `off`, which withdraws those watches at the next restart. A document
  you remove from the list loses its watch the same way.
- `mode`: `mandate` (the default) keeps receipts and the in-document path; `direct`
  edits without receipts and never answers comments.
- `model_name`: the model for comment turns; empty uses the deployment default. It
  must be a model that needs no signed-in user.
- `poll_interval_seconds`, `turn_timeout_seconds`, `session_max_turns`,
  `dispatch_rate_max`, `dispatch_rate_window_seconds` and `rail` tune polling, the
  length of a comment turn, session rotation, the loop brake and the write limits.
  The defaults suit most deployments; `dispatch_rate_max: 0` turns the loop brake off.

Comment turns rely on the permission system to refuse every tool outside their
set, so the watchers start only while `permissions.enabled` is on or
`permissions.always_on_components` names at least one component (the shipped
default, `host_guard`, is enough).

Restart the service after turning the feature on or changing connections,
documents or `auto_watch_on_adopt`. The watcher reads `enabled` and `mode` on every
poll, so turning the feature off takes effect without a restart.

## Use it

In a listed document, select a passage, add a comment and mention the agent (the
service account's email on Google, the bot on Feishu), for example "@agent tighten
this paragraph". The agent posts a short acknowledgement, works, and replies in the
thread with what it changed.

- It only edits the passage the comment is anchored to. Asked to change something
  else, it says so in the thread.
- It does not answer comments written by itself or by other agents listed in
  `agent_roster`.
- A comment that starts with `co-scribe 约定` holds the document's own conventions;
  the agent reads it on every turn and does not treat it as a request.

## How it is put together

- The **Gateway** loads the bundled `co-scribe` application plugin. When
  `clouddoc.enabled` is on, the plugin starts one watcher per connection and stops
  them on shutdown, cancelling any turn still running. While the feature is off the
  plugin reads one setting and starts nothing. A Gateway `extensions.enabled`
  allow-list matches the plugin by its name, `Co-scribe`.
- A comment that mentions the agent becomes a turn on the AgentServer, in a session
  of its own per document. That turn gets only the tools for reading the document,
  listing and replying to comments and editing the anchored passage; anything else
  is refused, never left waiting for an approval nobody can give.
- Chat turns get the full set of `clouddoc_*` tools. With tool permissions enabled,
  the write tools are set to ask before they run.
