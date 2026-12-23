# tools

What the agent calls. On the chat path the person is present and writes go behind an
ask; on an unattended turn (one triggered by a document comment) only the closed set
in `UNATTENDED_ALLOWLIST` is offered, and the tools that are not in it refuse such a
turn themselves.

**Purpose.** `CloudDocToolkit` is one instance per session over one provider. It is
assembled from one class per tool group on a shared base:

* `base`: the turn's bindings, document and comment resolution (bound by the turn on
  the unattended path, named by the person on the chat path), the ambiguity rail and
  the rail configuration every group reads.
* `common`: the tool names, the unattended families and the effect classes, and the
  refusal envelope every tool returns.
* `reading`: reading a body (paged, and only what changed since the last read), listing
  comments and replying to one.
* `editing`: `clouddoc_batch_edit`, the chat path's write, with the comment-scope rail,
  the markdown check and the repaired resend.
* `applying`: `clouddoc_apply_for_comment`, the unattended direct apply, bounded by the
  comment's selection and the owner's live grant.
* `regions`: `clouddoc_write_region` and `clouddoc_add_page`, for formats with cells,
  sheets and slides.
* `documents`: listing the watched documents, creating, sharing and trashing one, and
  reading and editing the working-style file.
* `toolkit`: `CloudDocToolkit` itself, which joins the groups and builds the tool list.
* `cards`: the tool cards the host registers.

**Public names.** `CloudDocToolkit`, `ALL_TOOL_NAMES`, `UNATTENDED_ALLOWLIST`,
`UNATTENDED_DENYLIST`, `UNATTENDED_FAMILIES`, `unattended_allowlist_for`,
`EFFECT_CLASSES`.

**Imports.** `providers`, `edits`, `workmode`, `wording`, `settings` and, lazily for the pre-write check, `authority.watch_registry`. Nothing from the
host application.
