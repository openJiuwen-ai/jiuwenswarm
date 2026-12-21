---
id: B_20261221_1716_automatic-tts-opt-in
title: Make automatic chat speech playback opt-in
type: B
author: unknown
author_email: hienchuphan@gmail.com
modules:
  - web-ui
files:
  - jiuwenswarm/channels/web/frontend/src/features/voice/automaticTtsPreference.ts
  - jiuwenswarm/channels/web/frontend/src/features/taskFullDuplex/mediaPreferences.ts
  - jiuwenswarm/channels/web/frontend/src/utils/browserBooleanPreference.ts
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/voice/definition.ts
  - jiuwenswarm/channels/web/frontend/src/features/settings/registry/types.ts
  - jiuwenswarm/channels/web/frontend/src/features/settings/services/settingsSourceContract.ts
  - jiuwenswarm/channels/web/frontend/src/features/settings/services/SettingsSourceProvider.tsx
  - jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts
  - jiuwenswarm/channels/web/frontend/src/utils/tts.ts
  - jiuwenswarm/channels/web/frontend/tests/sessionInput.test.mjs
designs: []
design_note: Targeted correction of existing automatic reading behavior reported in issue #16481.
---

# Make automatic chat speech playback opt-in

## Symptom and cause

[Issue #16481](https://github.com/openJiuwen-ai/jiuwenswarm/issues/16481) reports that a normal chat final triggers the speech synthesis RPC and plays successful audio without user activation. The previous `handleTtsPlayback` implementation guarded only text validity, existing audio and subsequent user input. Provider configuration could therefore enable automatic reading implicitly.

Before the fix, two temporary probes using the real WebSocket event handler and simulated speech responses reproduced the unwanted request and playback. A real provider was not contacted.

## Fix and contract

The Voice settings page now includes a declarative automatic-reading switch, initially off. Browser storage supplies the preference; a signed-in account has its own key, while signed-out usage has a separate local key. Missing or inaccessible storage reads as disabled. The preference does not depend on provider credentials.

The ordinary-chat final/media synthesis helper checks the preference before submitting `tts.synthesize`. Preference changes and hook teardown cancel pending client requests and stop automatic playback. A response that arrives after cancellation is discarded even when the preference was enabled again. Storage events and account changes update open settings and active playback. Existing per-message manual reading and the speech RPC contract are preserved.

## Regression evidence

Initial base: upstream develop `21109669476d1295aa37c0e4d0667ae43de442d9`; final base: `dc7c74de8c76033148cbe6d01c94141cc415238b` (independent Design-mode changes). Windows, Node v26.7.0. Under the actual Settings item renderer and WebSocket event path, mocked transport/audio tests exercise default-off, opting in, one synthesis request, successful playback, stopping and disabling further requests, rejecting in-flight audio after disable/re-enable, and separate account preferences.

- `npm run test:session-input` — 148 passed.
- `npm run test:i18n-locales` — 9 passed.
- `npm run test:settings-panel` — 73 passed, 2 existing failures on experimental keys and navigation targets in unchanged files.
- User documentation is updated in English and Chinese. Live provider playback and visual browser verification remain pending.
- Scoped document synchronization generated a repository-wide index format rewrite and unrelated changes. The generated churn was excluded; the read-only repository check reports existing broken references and stale indexes outside this fix.

## Related work

PR #16205 adds the provider configuration UI and key handling. This fix can merge independently and addresses automatic playback from #16481.
## Compliance and review follow-up

The initial mirrored CI report for PR #16483 passed review, static checks, tests, package build and issue linkage. OpenLibing reported a 23% similarity on two standard browser API snippets in the new TTS preference module. The follow-up extracts the existing screen-sharing preference's browser-local boolean read/write and listener-set pattern into a shared utility used by both features. Each preference retains its storage key and default-off behavior; explicitly disabling now stores the same boolean string representation as screen sharing. The shared utility uses one storage-event listener per preference with subscribers, and synchronously notifies its same-tab listeners. TTS retains separate account-key resolution and account-change subscription.

The review also requested direct cross-tab and account-switch cancellation assertions. The tests exercise remote enable/disable, storage clear, delayed audio after re-enabling, an account switch during synthesis and return to the original account, and the existing screen-sharing switch's independent persistence. The full session-input suite passes 150 tests. The broader task-full-duplex suite shows the same 16 passes and 17 failures on both the new work and the clean prior commit 2fcc18e9e8; the failing harnesses have missing mocked exports or existing voice-panel receipt errors.
