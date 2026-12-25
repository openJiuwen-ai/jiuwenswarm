---
id: B_20261222_1534_designer-chat-drafts
title: Keep unsent Designer chat drafts with their canvas session
type: B
author: BarakeelFanseuKamhoua
author_email: padacobarak@gmail.com
modules:
  - jiuwenswarm/channels/web/frontend/src/features/designer
files:
  - jiuwenswarm/channels/web/frontend/src/features/designer/components/DesignerChatPanel.tsx
  - jiuwenswarm/channels/web/frontend/src/features/designer/designerEntry.ts
  - jiuwenswarm/channels/web/frontend/src/features/designer/designerReferences.ts
  - jiuwenswarm/channels/web/frontend/src/stores/chatStore.ts
  - jiuwenswarm/extensions/video_duplex/frontend/taskFullDuplexRuntimeStore.ts
  - jiuwenswarm/channels/web/frontend/tests/designerDuplex.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/designerEntry.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/taskDuplexLifecycle.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/appDesignerMoaRouting.test.mjs
designs: []
design_note: Reuse the existing in-memory chat session lifecycle.
---

## Reproduction

[Issue #8609](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8609) affects the chat panel on a Designer canvas. Type a message in A without submitting it, switch to B, edit the message and return to A. Both canvases showed the last edit. Opening a new task unmounted the panel and discarded the text.

## Cause and fix

The panel owned a single draft regardless of the active graph. The composer now reads the graph's session ID and keeps the text, reference files and pending submission in that chat runtime. Switching sessions remounts the transient controls and releases preview URLs. Returning recreates previews from the original files. Leaving the page via a full reload ends the in-memory draft lifetime.

A failed send keeps the draft for retry. An accepted send clears only the submitted values in the originating session. A late graph response cannot replace the newly selected graph. Existing voice sessions must also finish their save check before binding to a canvas.

## Regression checks

- Switch A to B and back with distinct text and one attachment. Visit New task, return to both canvases, then close and reopen the chat panel.
- Reject one send and complete another while a different session is visible. Check the first draft is preserved on rejection and the second session stays unchanged on acceptance.
- Leave a canvas while a voice startup save is pending. Verify the stale request does not start media.
- Add two same-name images, remove one and switch sessions. Only removed or unmounted chips should release their previews.
- Switch during file conversion, model readiness or graph composition. Verify no leader message is sent, the draft survives and the interruption notice appears only in the original session.
