# Copyright (c) 2026 Chrys. All rights reserved.

"""One observation the registered public methods of a criterion do not make.

A criterion can name two conditions and promise their combination. A command
that enters the interface with one condition satisfied and the other not
asserts a real obligation and still passes on a draft that is wrong exactly
where the two meet. Every registered check of such a review passes, so the
reviewed subset reports no failure and the saved draft is what the invocation
delivers -- whether that draft is right or wrong.

This module asks the side that wrote those commands, once, to re-check them
against the public contract, and turns only what comes back into evidence:

* the question is asked from the frozen baseline and the public contract, never
  from the candidate, so an answer cannot be fitted to the draft in hand;
* a proposal is admitted only for a criterion this review actually reviewed,
  only with wording the criterion itself states, only as a command the
  registration path accepts, only when it is not a command already registered
  for that criterion -- as its review returned it or as the registration path
  runs it -- and only when it stands on its own: an existing project test
  file, which the generation path admits only after the same call proved it
  read it, says nothing about the obligation in question;
* quoting the requirement and running are not enough. A command may cite the
  wording of a real obligation and assert the opposite of what it promises; it
  then fails on every correct implementation and passes on one that ignores
  the obligation. So an admitted proposal is audited, by a side that did not
  write it, against the original public requirement and from the frozen
  baseline -- this one command and this one expected result (``review_prompt``,
  ``approval``). The audit returns the command it stands behind, under the
  schema the independent review of a generated public method already uses, and
  only bytes it returned unchanged are approved;
* an approved proposal becomes an ordinary derived Core check of its criterion.
  Whether the draft fails it is decided by running it, like every other check.

Nothing here decides which draft is delivered. A registered observation that
fails in every run is handed to the author by the ordinary feedback turn, and
the ordinary comparison still requires a later draft to repair it without
breaking a check that passes. A proposal that is refused, one the audit
corrected, found unobservable or answered unusably, an answer that adds
nothing, a question or an audit that cannot be made within the remaining
admission, and an observation that passes all leave the saved draft, the
registered subset and the stop exactly as they were.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from jiuwenswarm.pact_core.runtime import RuntimeContractError, RuntimeStateError

from .ports import ClarificationContext
from .reviewer_execution import NonDegradableIntegrityError
from .side_calls import SideCallFailure, SideCallIntegrityError, recover_side_call_integrity

SCHEMA = "long-horizon/coverage-counterexample/v1"
# The native stage of the question, and the lead of its prompt.
STAGE = "public-coverage-counterexample"
PROMPT_LEAD = "[PUBLIC_COVERAGE_COUNTEREXAMPLE]"
# The native stage of the audit of one proposal, and the lead of its prompt. It
# is a separate stage with its own session: the side that proposed a command is
# never the side that decides whether it may reach the product's author.
REVIEW_STAGE = "public-coverage-counterexample-review"
REVIEW_PROMPT_LEAD = "[PUBLIC_COVERAGE_COUNTEREXAMPLE_REVIEW]"
_BLOCK = re.compile(
    r"<pact-coverage-counterexample>\s*(.*?)\s*</pact-coverage-counterexample>", re.DOTALL | re.IGNORECASE
)
_REVIEW_BLOCK = re.compile(
    r"<pact-coverage-counterexample-review>\s*(.*?)\s*</pact-coverage-counterexample-review>",
    re.DOTALL | re.IGNORECASE,
)
# At most one additional observation per reviewed criterion, and this many in all.
MAX_PROPOSALS = 4
MAX_COMMAND_CHARS = 16000
MAX_QUOTE_CHARS = 2000

# What happened to the question as a whole.
STATUSES = frozenset(
    {
        "sound",
        "registered",
        "no_usable_proposal",
        "not_approved",
        "not_admitted",
        "call_failed",
        "registration_failed",
        "unavailable",
    }
)
# Why one proposal established nothing.
REFUSALS = frozenset(
    {
        "malformed",
        "unreviewed_criterion",
        "not_grounded",
        "unusable_command",
        "references_public_tests",
        "duplicate_command",
        "repeated_criterion",
        "limit_reached",
    }
)
# What the audit of one proposal established about that exact command.
#   approved        the audit returned these bytes unchanged
#   other_command   it stands behind another command instead
#   unavailable     the quoted obligation has no observable public check
#   malformed       no replacement verifier this registration path accepts
#   call_failed     the audit could not be made
#   not_admitted    no admission was left for it
REVIEWS = frozenset({"approved", "other_command", "unavailable", "malformed", "call_failed", "not_admitted"})


def _normalized(text: str) -> str:
    return " ".join(text.split()).casefold()


def prompt(
    contract: Any,
    constraints: Any,
    criteria: dict[str, str],
    commands: dict[str, list[str]],
    passes: dict[str, int],
) -> str:
    """The question, built from the public contract and the registered commands only.

    ``criteria`` maps each independently reviewed criterion to its contract
    wording, ``commands`` to the commands registered for it, and ``passes`` to
    how many runs of those commands passed on the draft in hand. The candidate's
    own files are not part of it: the answer has to come from the contract.
    """
    reviewed = [
        {
            "criterion_id": name,
            "criterion": criteria[name],
            "registered_commands": commands.get(name, []),
            "passed_runs_on_the_current_draft": passes.get(name, 0),
        }
        for name in sorted(criteria)
    ]
    return (
        PROMPT_LEAD
        + "\nEvery public check registered for the criteria below passed on the draft in hand. You wrote those "
        "commands. Re-check each of them against the wording of its own criterion, from the original "
        "requirement and this frozen baseline only. You cannot see the draft, and you must not guess at it.\n"
        "A criterion can state two conditions and promise what happens when they hold together, or state a "
        "boundary alongside an ordinary case. A command that enters the interface with the precondition of the "
        "promised case unsatisfied asserts the other case instead: it passes on an implementation that honors "
        "the promise and on one that ignores it. For each criterion, name the obligations its wording states, "
        "and establish which of them an already registered command actually enters.\n"
        "Return an additional command only for an obligation none of the registered commands enters. It must "
        "run the documented public entry point with inputs that satisfy that obligation's own preconditions and "
        "assert the result the quoted wording promises, so that an implementation ignoring it fails. Assert "
        "nothing the wording does not promise: an internal structure, a message, or one of several "
        "implementations the contract permits is not an obligation. One command may cover several obligations; "
        "if the registered commands already enter every obligation, say so and return no proposal.\n"
        "Registered commands run as /bin/sh command lines from a fresh checkout of a candidate revision. Do not "
        "propose a command that is already registered, a criterion that is not listed, or a check for anything "
        "outside the listed criteria.\n"
        "Return each proposal in one block, otherwise no block at all:\n"
        "<pact-coverage-counterexample>[{\"criterion_id\": \"<one listed id>\", \"observation\": \"<the exact "
        "wording of that criterion which promises the obligation>\", \"command\": \"<the command>\", "
        "\"rationale\": \"<which registered command enters which obligation, and which one none enters>\"}]"
        "</pact-coverage-counterexample>\n\n"
        f"Original requirement:\n{json.dumps(contract, ensure_ascii=False, indent=2)}\n"
        f"Explicit constraints:\n{json.dumps(list(constraints), ensure_ascii=False)}\n"
        f"Independently reviewed criteria and their registered commands:\n"
        f"{json.dumps(reviewed, ensure_ascii=False, indent=2)}\n"
    )


def ask(
    controller: Any,
    output: Path,
    budget: Any,
    state: Any,
    resolved: Any,
    question: str,
    deadline: float,
    *,
    stage: str = STAGE,
) -> tuple[str, str | None]:
    """Put one question to a side call once; return its reply and any failure.

    The assigned view is the frozen baseline of this Work, so the call reads
    what the methods were written from and not the draft being judged. ``stage``
    separates the question from its audit: each has its own stage, session and
    output root, so one is never answered inside the other's session.
    """
    if resolved is None:
        return "", "not_admitted"
    record = controller._stages(state).get("s0")
    if not isinstance(record, dict):
        return "", "unavailable"
    try:
        snapshot = controller._artifacts.load_stage_snapshot(output, record)
    except (OSError, KeyError, TypeError, ValueError, RuntimeContractError, RuntimeStateError):
        # No usable frozen baseline, so there is nothing to ask the question from.
        return "", "unavailable"
    admission = controller._artifacts.make_admission(
        budget,
        deadline=deadline,
        workdir=Path(snapshot.roots[0].view_root),
        adapter_id=f"{controller._plugin.spec.id}-{stage}-{resolved.fingerprint}",
        stop_requested=controller._model_stop_requested,
    )
    context = ClarificationContext(
        profile=resolved.model_context,
        snapshot=snapshot,
        session_id=f"{controller._invocation.invocation_id}-{stage}",
        session_dir=output / stage,
        admission=admission,
        deadline=deadline,
    )
    try:
        text = controller._run_async(controller._plugin.investigate(context, question, stage=stage))
    except SideCallIntegrityError as exc:
        if recover_side_call_integrity(exc, stage=stage, controller=controller, plugin=controller._plugin) is None:
            raise
        return "", "call_failed"
    except NonDegradableIntegrityError:
        # An integrity failure of the assigned view is never degraded here.
        raise
    except controller._artifacts.exhausted:
        return "", "not_admitted"
    except (SideCallFailure, RuntimeContractError, RuntimeStateError, TimeoutError, OSError, ValueError):
        # The question is optional. A side call that cannot be made leaves the
        # registered subset and the saved draft exactly as they were.
        return "", "call_failed"
    return (text if isinstance(text, str) else ""), None


def _rows(text: str) -> list[Any] | None:
    match = _BLOCK.search(text or "")
    if match is None:
        return None
    try:
        value = json.loads(match.group(1))
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, list) else None


def _references_public_tests(command: str) -> bool:
    """Whether the command invokes an existing public test file.

    The generation path admits that only after the same call proved it read the
    file. This question makes no investigation of its own, so an observation it
    adds has to stand on its own: an existing project test is not evidence
    about the obligation none of the registered commands enters.
    """
    from jiuwenswarm.long_horizon.clarification.verification import referenced_public_test_paths

    try:
        return bool(referenced_public_test_paths(command))
    except (TypeError, ValueError, RecursionError):
        return True


def _usable_command(command: str, criterion_id: str) -> bool:
    """Accept only a command the registration path itself would accept."""
    from jiuwenswarm.long_horizon.clarification.verification import (
        PublicVerification,
        validate_public_workspace_dependencies,
    )

    try:
        proposal = PublicVerification.model_validate(
            {
                "schema": "jiuwenswarm/pact-public-verification/v1",
                "status": "ready",
                "reason": "One additional observation for an already reviewed criterion.",
                "checks": [
                    {
                        "id": "coverage1",
                        "command": command,
                        "target_ac_ids": [criterion_id],
                        "rationale": "Enters an obligation of this criterion that no registered command enters.",
                    }
                ],
            }
        )
        proposal.validate_coverage({criterion_id})
        proposal.validate_generated_commands()
        proposal.validate_shell_reading()
        validate_public_workspace_dependencies(command)
    except (TypeError, ValueError, OSError):
        # Every rejection of the registration path is the same answer here.
        return False
    return True


def proposals(
    text: str,
    *,
    criteria: dict[str, str],
    commands: dict[str, list[str]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split a reply into the proposals that establish something and the refusals.

    Each accepted row is ``{"criterion_id", "command", "observation"}``. The
    caller gives it a check id and registers it; nothing is accepted here that
    the caller would have to re-check.
    """
    rows = _rows(text)
    if rows is None:
        return [], []
    accepted: list[dict[str, Any]] = []
    refused: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            refused.append({"criterion_id": None, "reason": "malformed"})
            continue
        criterion = row.get("criterion_id")
        command = row.get("command")
        quote = row.get("observation")
        identity = criterion if type(criterion) is str else None
        if (
            type(criterion) is not str
            or type(command) is not str
            or type(quote) is not str
            or not command.strip()
            or not quote.strip()
            or len(command) > MAX_COMMAND_CHARS
            or len(quote) > MAX_QUOTE_CHARS
        ):
            refused.append({"criterion_id": identity, "reason": "malformed"})
            continue
        # The command as the registration path reads it: surrounding whitespace
        # is not part of it, so one byte string is what is audited, approved,
        # registered, recorded and compared.
        command = command.strip()
        if criterion not in criteria:
            # Only a criterion this review independently reviewed has a method
            # to re-check; an unverified one stays unverified.
            refused.append({"criterion_id": criterion, "reason": "unreviewed_criterion"})
            continue
        if _normalized(quote) not in _normalized(criteria[criterion]):
            # The obligation has to be in the criterion's own wording.
            refused.append({"criterion_id": criterion, "reason": "not_grounded"})
            continue
        if any(command == registered for registered in commands.get(criterion, ())):
            # Running a registered command again is no new observation.
            refused.append({"criterion_id": criterion, "reason": "duplicate_command"})
            continue
        if _references_public_tests(command):
            refused.append({"criterion_id": criterion, "reason": "references_public_tests"})
            continue
        if not _usable_command(command, criterion):
            refused.append({"criterion_id": criterion, "reason": "unusable_command"})
            continue
        if criterion in seen:
            refused.append({"criterion_id": criterion, "reason": "repeated_criterion"})
            continue
        if len(accepted) >= MAX_PROPOSALS:
            refused.append({"criterion_id": criterion, "reason": "limit_reached"})
            continue
        seen.add(criterion)
        accepted.append({"criterion_id": criterion, "command": command, "observation": quote})
    return accepted, refused


_REVIEW_BLOCK_TEMPLATE = (
    '<pact-coverage-counterexample-review>{"schema": "jiuwenswarm/pact-public-verification/v1", "status": '
    '"ready", "reason": "<the substantive correction, or why the submitted command is sound>", "checks": '
    '[{"id": "coverage1", "command": "<the command you stand behind>", "target_ac_ids": ["<the criterion id '
    'above>"], "rationale": "<the public evidence and the observable assertion>"}]}'
    "</pact-coverage-counterexample-review>"
)


def review_prompt(
    contract: Any,
    constraints: Any,
    criterion_id: str,
    criterion: str,
    registered: list[str],
    command: str,
    quote: str,
) -> str:
    """Audit one proposed command and the one result it expects, against the requirement.

    The side that proposed the command does not answer this, and the view is
    the frozen baseline: the question is whether the original requirement
    promises exactly what this command asserts for exactly the inputs it
    supplies -- not whether the draft in hand passes it. The reply is held to
    the instructions the independent review of a generated public method is
    held to, and returns a complete replacement verifier for this criterion.
    """
    from jiuwenswarm.long_horizon.clarification.verification import PUBLIC_VERIFICATION_REVIEW_INSTRUCTIONS

    draft = {
        "schema": "jiuwenswarm/pact-public-verification/v1",
        "status": "ready",
        "reason": "One additional observation proposed for an already reviewed criterion.",
        "checks": [
            {
                "id": "coverage1",
                "command": command,
                "target_ac_ids": [criterion_id],
                "rationale": "Enters an obligation of this criterion that no registered command enters.",
            }
        ],
    }
    return (
        REVIEW_PROMPT_LEAD
        + "\nAnother side agent proposed the additional public check below for the criterion below, claiming that "
        "the commands already registered for that criterion never enter the obligation it quotes. A failure of "
        "this command would be reported to the implementer as a defect of the product, so audit this one command "
        "and this one expected result. The proposal's own claims are not authority, and quoting the requirement "
        "is not either: a command can cite the wording of a real obligation and assert the opposite of what that "
        "wording promises. Such a command fails on every implementation that honors the promise and passes on one "
        "that ignores it.\n"
        "Keep the command byte-identical when its inputs satisfy the preconditions of the quoted obligation and "
        "its asserted result is what that wording promises. Return a corrected command instead when it asserts "
        "the other case, the opposite of the promise, one of several implementations the contract permits but "
        "does not require, or anything the wording does not state. Return status unavailable when the quoted "
        "obligation has no observable public check here. You cannot see the candidate draft and must not guess "
        "at it.\n"
        f"Criterion under audit:\n{json.dumps({'id': criterion_id, 'text': criterion}, ensure_ascii=False)}\n"
        f"Obligation the proposal quotes from that criterion:\n{quote}\n"
        "Commands already registered and independently reviewed for this criterion:\n"
        f"{json.dumps(list(registered), ensure_ascii=False, indent=2)}\n"
        f"Proposed check to audit:\n{json.dumps(draft, ensure_ascii=False, indent=2)}\n"
        f"Original requirement:\n{json.dumps(contract, ensure_ascii=False, indent=2)}\n"
        f"Explicit constraints:\n{json.dumps(list(constraints), ensure_ascii=False)}\n"
        "Return the complete replacement verification object for this criterion as the only content of one "
        f"block, otherwise no block at all:\n{_REVIEW_BLOCK_TEMPLATE}\n\n"
        + PUBLIC_VERIFICATION_REVIEW_INSTRUCTIONS
    )


def approval(text: str, *, criterion_id: str, command: str) -> str:
    """What the audit of this one command established; one of ``REVIEWS``.

    ``approved`` only when the reply is a replacement verifier this
    registration path accepts for this criterion and one of its commands is
    byte-identical to the audited one. A reply that corrects the command, finds
    the obligation unobservable, or comes back in any other shape establishes
    nothing, and the proposal stays a proposal.
    """
    from jiuwenswarm.long_horizon.clarification.verification import PublicVerification

    match = _REVIEW_BLOCK.search(text or "")
    if match is None:
        return "malformed"
    try:
        value = json.loads(match.group(1))
    except (ValueError, RecursionError):
        return "malformed"
    if not isinstance(value, dict):
        return "malformed"
    try:
        replacement = PublicVerification.model_validate(value)
    except (TypeError, ValueError):
        return "malformed"
    if replacement.status != "ready" or not replacement.checks:
        # The audit found no observable public check for the quoted obligation.
        return "unavailable"
    try:
        replacement.validate_coverage({criterion_id})
        replacement.validate_generated_commands()
        replacement.validate_shell_reading()
    except (TypeError, ValueError, OSError):
        return "malformed"
    return "approved" if any(check.command == command for check in replacement.checks) else "other_command"


def command_digest(command: str) -> str:
    return hashlib.sha256(command.encode()).hexdigest()


def approval_record(status: str, command: str) -> dict[str, Any]:
    """What the audit established, bound to the exact bytes it was made about."""
    return {
        "status": status if status in REVIEWS else "malformed",
        "command_sha256": command_digest(command),
    }


def binds(value: Any, command: str) -> bool:
    """Whether a carried approval approves exactly these command bytes."""
    return (
        isinstance(value, dict)
        and value.get("status") == "approved"
        and type(value.get("command_sha256")) is str
        and value["command_sha256"] == command_digest(command)
    )


def record(
    *,
    status: str,
    reviewed: list[str],
    registered: list[str],
    refusals: list[dict[str, Any]],
    asked: bool,
    reviews: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The stage's own record of the question; closed labels, ids and counts."""
    return {
        "schema": SCHEMA,
        "status": status if status in STATUSES else "unavailable",
        "asked": bool(asked),
        "reviewed_criteria": list(reviewed),
        "registered": list(registered),
        "refusals": [
            {
                "criterion_id": row.get("criterion_id") if type(row.get("criterion_id")) is str else None,
                "reason": row["reason"] if row.get("reason") in REFUSALS else "malformed",
            }
            for row in refusals
        ],
        "reviews": [
            {
                "criterion_id": row.get("criterion_id") if type(row.get("criterion_id")) is str else None,
                "status": row["status"] if row.get("status") in REVIEWS else "malformed",
                "command_sha256": row.get("command_sha256") if type(row.get("command_sha256")) is str else None,
            }
            for row in (reviews or ())
        ],
    }


__all__ = [
    "MAX_PROPOSALS",
    "PROMPT_LEAD",
    "REFUSALS",
    "REVIEWS",
    "REVIEW_PROMPT_LEAD",
    "REVIEW_STAGE",
    "SCHEMA",
    "STAGE",
    "STATUSES",
    "approval",
    "approval_record",
    "ask",
    "binds",
    "command_digest",
    "prompt",
    "proposals",
    "record",
    "review_prompt",
]
