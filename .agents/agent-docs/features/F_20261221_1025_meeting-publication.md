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
