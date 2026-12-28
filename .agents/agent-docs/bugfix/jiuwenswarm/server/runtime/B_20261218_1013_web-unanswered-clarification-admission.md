---
id: B_20261218_1013_web-unanswered-clarification-admission
title: Unanswered clarification blocks fresh Web chat input
type: B
author: Chu Phan Hien
author_email: hienchuphan@gmail.com
modules:
  - agent-server
  - session-management
files:
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/server/runtime/agent_adapter/permission_continuation.py
  - jiuwenswarm/server/runtime/agent_adapter/session_assembler.py
  - tests/unit_tests/agentserver/permissions/test_permission_cold_fresh_input.py
designs: []
design_note: Restores existing fresh-input and explicit-answer semantics using the existing continuation recovery path. No independent design or wire contract change.
---

# Unanswered clarification blocks fresh Web chat input

## Symptoms and impact

In an idle Personal Web single-agent chat, an unanswered `ask_user` clarification can indefinitely reject ordinary new messages with `permission_session_busy:retry_after_settlement`. A changed saved permission profile triggers reconciliation before the next turn starts. After a reload, history can display the clarification as a read-only card while the live answer panel is unavailable, leaving the user unable to answer it.

- Issue: [GitCode #8582](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8582)
- Fix: [GitHub #16171](https://github.com/openJiuwen-ai/jiuwenswarm/pull/16171) / [GitCode !12762](https://gitcode.com/openJiuwen/jiuwenswarm/merge_requests/12762)

## Root cause and fix

Permission reconciliation inspects unfinished tool work before admitting fresh input. The worker retains a pending clarification in the Core interruption state even when the UI lacks a live interaction entry. Previously, `unanswered_permission_batch` recognized only permission-owned interruptions (and the separate Smart Permission batch format). An unanswered root clarification has `InterruptKind.ASK_USER` and is owned by `StructuredAskUserRail`, so the pre-admission cleanup did not recognize it. The permission guard rejected the new message before normal fresh-input cleanup could settle the continuation.

The fix opts Web input into exact clarification recognition via `include_ask_user`. Every tool call must be `ask_user`, requests must have the matching kind and owner, and existing guards still require the exact session, a wholly unanswered root batch, and no active work or carried answers. `_restored_permission_fresh_input` and both existing/restored adapter paths in `SessionAssembler` use the same Web predicate. They reuse `discard_restored_permission_batch` to balance the old tool calls and persist the cleared interruption before applying the saved permission profile.

Reusing the existing recovery operation preserves the lifecycle and answer semantics. Clearing arbitrary pending work or relaxing the permission guard would risk discarding active or partially answered interactions. Explicit answers continue the interrupted turn through the existing reply path.

## Regression evidence

The regression test `test_web_fresh_text_supersedes_question_before_profile_reconciliation` in `test_permission_cold_fresh_input.py` creates a real ask-user interruption, updates the saved profile from default to Full Access, then sends a new streaming Web message. The resident, prewarmed, and cold cases assert that the turn completes, Full Access applies, pending interactions and persisted interruption IDs are cleared, and no old tool is executed.

- The original PR reports 166 existing permission/question-recovery tests passing in the initial fix checkout, and all three new Web streaming regressions plus five admission tests passing on its develop-based branch.
- The [review report](https://github.com/openJiuwen-ai/jiuwenswarm/pull/16171#issuecomment-7798855835) for the code fix reports 89 tests passing in the focused file. Reverting its three production files to the baseline caused the resident and prewarmed cases to fail, while the cold case still passed.
- These are recorded results for the code change. This documentation update does not repeat the tests.

## Scope and follow-up

The existing English and Chinese Web chat guides describe fresh-message recovery. The fix applies to idle single-agent Web chats. Team continuation recovery and restoration of the original answer panel require separate verification.

Live verification in the originally affected chat is still pending. Send fresh text after an unanswered clarification, then verify on another turn that submitting an explicit answer resumes the original turn. The release backport is tracked in [GitCode !12784](https://gitcode.com/openJiuwen/jiuwenswarm/merge_requests/12784).
