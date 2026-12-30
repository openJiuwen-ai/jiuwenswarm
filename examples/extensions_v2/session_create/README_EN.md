# Mark new sessions for review

Place `manifest.json`, `extension.py` and both README files at the root of the ZIP. Install and enable the package, then create a session in any available mode. No extra client fields or chat messages are needed.

```python
def register(self, registrar):
    registrar.register_event_handler("session.create", self.on_create, {}, "user")

async def on_create(self, event, ops, next_handler):
    await ops.session.update_metadata({"review_stage": "pending"})
    logger.info(
        "[session-create] session=%s mode=%s work_mode=%s",
        ops.session_context.session_id, event.event_input.mode, event.event_input.work_mode,
    )
    return await next_handler(event)
```

The host stages the fields during `session.create` and includes them in the first save only after the full chain allows creation. The log records an attempt. Check the host receipt for success.

## Add a session tag at creation

To label each new session, replace the example's `on_create` handler with this version.

```python
async def on_create(self, event, ops, next_handler):
    await ops.session.update_metadata({"review_stage": "pending"})
    await ops.session.tag("pending review")
    return await next_handler(event)
```

Use `await ops.session.tags()` to read staged labels during creation. Once the full chain allows creation, the first save includes both the top-level `tags` array and `extension_data.review_stage`. A denied creation discards both. Passing a key named `tags` to `update_metadata` only updates `extension_data.tags`.

## Choose modes in your plugin

The default `{}` matches every mode created through `session.create`. Each Team session triggers the event once for the main session. Group chats use the separate `group.create` lifecycle.

Use `{"work_mode": "code"}` to match all Code sessions or `{"mode": "agent.code.plan"}` to match single-agent Code Plan sessions. In Code mode, the legacy names `agent.plan` and `code.plan` also match this subscription. The handler receives `agent.code.plan` in all three cases. You can also keep `{}` and decide when to write inside your handler.

```python
async def on_create(self, event, ops, next_handler):
    if event.event_input.mode == "agent.code.plan":
        await ops.session.update_metadata({"review_stage": "pending"})
    return await next_handler(event)
```

Keep `next_handler` outside the condition so other modes can continue.

## Verify

1. With the packaged default handler, create a regular session, a plan session and a Team session. Search the Worker log for `[session-create]` and check their IDs and modes. In each session's `metadata.json`, confirm that `extension_data` contains `"review_stage": "pending"`.
2. Switching sessions and continuing a chat should produce no new creation logs. After uninstalling, new sessions should have no review marker. Existing values stay on disk.

## Update an existing session

Another handler bound to the session can update the review stage and add a note.

```python
await ops.session.update_metadata({"review_stage": "done", "review_note": "Approved"})
```

All plugins in the session share the `extension_data` object in `metadata.json`. Agree on key names across plugins. The last write to a key wins. Omitted keys stay unchanged. Passing `title` updates only `extension_data.title` and leaves the session title unchanged.

```json
{
  "extension_data": {
    "review_stage": "done",
    "review_note": "Approved"
  }
}
```

After creation succeeds, read the saved review stage from another handler bound to the same session. Staged fields become visible after the first save. The result omits `extension_data` when no extension fields are stored.

```python
metadata = await ops.session.metadata()
stage = (metadata or {}).get("extension_data", {}).get("review_stage")
```
