---
id: F_20261221_1025_meeting-publication
title: Team meeting publication and speech grant driver
type: F
author: unknown
author_email: hienchuphan@gmail.com
modules:
  - team-agent
files:
  - jiuwenswarm/extensions/meeting/messages.py
  - jiuwenswarm/extensions/meeting/publication.py
  - jiuwenswarm/extensions/meeting/prompts.py
  - jiuwenswarm/extensions/meeting/grant_driver.py
  - jiuwenswarm/agents/harness/common/prompt/priority_registry.py
  - jiuwenswarm/common/i18n/catalog/en.yaml
  - jiuwenswarm/common/i18n/catalog/zh.yaml
  - tests/unit_tests/test_meeting_grant_driver.py
  - tests/unit_tests/test_meeting_tool_rendering.py
designs: []
design_note: Component extracted from the existing meeting implementation; no separate D document.
migration_source: .agents/agent-docs/features/F_20261221_1025_meeting-publication.md
migration_revision: 4dd3c9845fdbc98fc713da0a824d262af811831d
migration_blob: 6452ad8c3869dd1e94cb09e0a10e791884b34cb1
migration_sha256: 42e3092958194b8865e2ffcfada22c2a3c4b0791e1de7947f0c19d16d57721f8
---

# Team meeting publication and speech grant driver

## Scope and implementation

- Base: upstream develop `96362ce9dd`. Original feature reference: `codex/meeting-feature` at `6308fb5db8`.
- Port the established Team message admission and publication rules, native member meeting tools, Leader addressed-member controls, prompt guidance and SDK grant driver. The existing grant driver accepts an injected consumer and has no ASR or TTS dependency.
- Retain the original publication identity, durable lease, explicit playback completion, interruption barrier and input acknowledgement behavior. The message implementation queues complete content together with the spoken summary, then resolves publication from the persisted grant.
- Preserve the original English model-visible text and supply the equivalent Chinese catalog entries using the runtime member language. SDK errors continue to surface through the existing error boundary.
- The Swarm composition and browser routes will be wired in later components. This component provides the tested application-side queue and publication primitives and does not enable meeting mode in the existing application.

## Evidence

The pinned Agent Core commit `5c6e67e39c773981b38f86527ab1a70bf5045de6` was inspected through its repository: the meeting public exports, coordinator signatures and speech schemas used here are present. No dependency pin is changed. The local test environment uses installed openjiuwen 0.1.22 at `e6a3ba71c96318babaa9cf34a52434a6bf7febe1`, so the exact pinned dependency should be exercised in CI.

`pytest -o addopts='' --asyncio-mode=auto tests/unit_tests/test_meeting_grant_driver.py tests/unit_tests/test_meeting_tool_rendering.py tests/unit_tests/common/test_i18n_translate.py tests/unit_tests/common/test_i18n_language_defaults.py` completed with **70 passed**. The grant tests use a real in-memory Team database and a simulated audio consumer; they verify stale-token rejection, Leader and human interruption barriers, and release of the following grant. The tool tests verify message content, spoken summary, rejection of empty speech, and bilingual rendering.

Live Team activation, participant rail mounting, delivery across the Gateway and actual playback remain integration work. No TTS PR is needed to review this component.


## Review follow-up (2026-12-21)

PR #16416 received a passing automated review with four medium-priority suggestions across two review reports. The follow-up applies the same `MAX_CONTENT_CHARS` boundary to group meeting messages, declares the interrupt callback's async signature, and aligns the playback consumer validation with its five required callbacks. The driver and rail ordering contracts are documented next to the implementation.

New tests exercise real Team message persistence for direct, multicast, broadcast, and group-chat publication, with failure injection after the text commit. They verify recovery reuses the same message IDs, writes one group history entry, and only releases speech on confirmed playback. They also cover failed/abandoned audio, oversized group input, the rail's model/tool guard callbacks, earlier permission decisions, and final-text handling. The test driver now drains its background task before closing the database, addressing the reported teardown race.

The SDK context keys and priority used by the publication rail are covered by callback-level regression tests. Live rail ordering with the full Team runtime remains part of the lifecycle integration.

Validation: `pytest -q -o addopts='' -o log_cli=false --asyncio-mode=auto --basetemp=tmp/meeting-review-final-ut tests/unit_tests/test_meeting_grant_driver.py tests/unit_tests/test_meeting_tool_rendering.py tests/unit_tests/common/test_i18n_translate.py tests/unit_tests/common/test_i18n_language_defaults.py` completed with **83 passed** in the existing local environment. A shorter temporary directory was needed for Core group-history paths on Windows. Exact pinned-Core CI remains pending.

## OpenLibing follow-up (2026-12-21)

The CodeCheck report for GitCode !12910 at `014b2c105d` identified 46 unresolved findings across the three meeting implementation files: 23 long lines, 13 compound conditions, five same-line protocol method definitions, four external protected-member accesses, and one production assertion. The follow-up wraps the reported lines, splits guards while retaining their predicates and order, keeps publication and grant validity checks explicit, encapsulates rail control setup and member access, and makes the existing retry invariant check explicit in optimized Python too. The queue transitions, message identities, public tool schemas, localized messages and callback ordering are preserved.

The same four targeted test modules listed above passed before and after the implementation changes (**83 passed** each) using the local Python 3.13 environment with Core `22d431aa305966a8c6366185986198e8f4e1cf12`. Two targeted regression tests verify the scoped interruption callback's member identity and input validation, and the Leader speech tool's argument validation and forwarding. The final four-module run passed **85 tests** with both the locally installed Core and the PR's pinned Core source `5c6e67e39c773981b38f86527ab1a70bf5045de6`. The pinned source was loaded via `PYTHONPATH` with the existing environment's remaining dependencies. A fresh OpenLibing run and Linux CI verification are still required.

## Replacement PR (2026-12-21)

The complete component and review follow-up were carried onto upstream develop `21109669476d1295aa37c0e4d0667ae43de442d9` to obtain a fresh CI run after the original PR's result aggregation failed. The new base pins Core `22d431aa305966a8c6366185986198e8f4e1cf12`, which matches the locally installed Core. The four targeted test modules passed again with **85 passed** on the replacement candidate. Meeting lifecycle integration and the independent CI infrastructure investigation remain outside this component.

## Replacement PR review follow-up (2026-12-21)

PR #16475 suggested validating every addressed-member state after trimming and deduplicating the names, and simplifying the nested interruption condition in consumer detachment. The tool now rejects unavailable, disabled, out-of-scope, or invalid member state with a bilingual error before changing the priority list or notifying the consumer. The detachment predicate retains its original short-circuit and acknowledgement order.

Five additional test cases verify normalized names, deduplication, input validation, and rejection without side effects for unavailable, unknown, mismatched, and disabled member states. The four targeted test modules passed with **90 tests** using the exact pinned Core `22d431aa305966a8c6366185986198e8f4e1cf12`. A short Windows pytest temporary root (`--basetemp` set to a short directory under the repository root) accommodated the existing group-history fixture paths.
