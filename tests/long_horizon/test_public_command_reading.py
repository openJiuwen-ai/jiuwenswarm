"""A generated public check must be a command line a registration shell can read."""

from __future__ import annotations

import asyncio
import json
import os

import pytest
from test_clarification import FixtureWorker, frozen, public_payload  # noqa: F401  (fixture)

from jiuwenswarm.long_horizon.clarification import JiuwenClarificationModel, SideCallBudgetExhausted
from jiuwenswarm.long_horizon.clarification.types import PactAcceptanceCriterion
from jiuwenswarm.long_horizon.clarification.verification import PublicVerification

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX shells")

PYTHON_BODY = "from src.api import value\nassert value() == 1, 'public value'\n"
NODE_BODY = "'use strict';\nconst assert = require('node:assert/strict');\nassert.equal(1 + 1, 2);\n"
READ_REFUSAL = "is not a command line a shell can read"


def verification(command: str) -> PublicVerification:
    return PublicVerification.model_validate(public_payload(command=command))


@pytest.mark.parametrize("command", [PYTHON_BODY, NODE_BODY, "echo 'unterminated", "if true; then echo x"])
def test_a_command_no_registration_shell_reads_goes_back_with_the_shell_diagnostic(command):
    with pytest.raises(ValueError) as refused:
        verification(command).validate_shell_reading()

    text = str(refused.value)
    assert READ_REFUSAL in text and "The shell reported: " in text
    # The repair turn quotes the first 600 characters; the guidance is inside them.
    assert "here-document" in text[:600]


@pytest.mark.parametrize(
    "command",
    [
        "python3 - <<'VERIFY'\n" + PYTHON_BODY + "VERIFY",
        "node - <<'VERIFY'\n" + NODE_BODY + "VERIFY",
        "test \"$(python3 -c 'print(1)')\" = 1",
        # Bash reads it, and a registration can run it under Bash; execution records the rest.
        "#!/bin/bash\nset -euo pipefail\ndiff <(printf a) <(printf a)",
        "python -m pytest tests/test_api.py",
    ],
)
def test_commands_a_registration_shell_reads_are_left_to_execution(command):
    verification(command).validate_shell_reading()


class RepairingWorker(FixtureWorker):
    """Answers the first synthesis with a bare script and its repair turn with ``repaired``."""

    def __init__(self, repaired: str | None):
        super().__init__()
        self.repaired = repaired

    async def run(self, **kwargs):
        result = await super().run(**kwargs)
        repair = "Repair the preceding artifact" in kwargs["prompt"]
        command = self.repaired if repair and self.repaired is not None else PYTHON_BODY
        result.final_text = json.dumps(public_payload(command=command))
        return result


def criteria():
    return (PactAcceptanceCriterion(id="ac1", text="Value works"),)


def test_the_generator_repairs_the_command_in_its_own_synthesis_session(frozen, tmp_path):  # noqa: F811
    _, snapshot = frozen
    repaired = "python3 - <<'VERIFY'\n" + PYTHON_BODY + "VERIFY"
    worker = RepairingWorker(repaired)
    model = JiuwenClarificationModel(worker=worker, snapshot=snapshot, output_dir=tmp_path / "model")
    actual, _ = asyncio.run(model.generate_public_verification("Verify value", acceptance_criteria=criteria()))

    assert [check.command for check in actual.checks] == [repaired]
    repairs = [call for call in worker.calls if "Repair the preceding artifact" in call["prompt"]]
    # This worker answers the review's first synthesis with the bare script too: both are repaired.
    assert [call["stage"] for call in repairs] == [
        "public-verification-ac1-synthesis", "public-verification-review-ac1-synthesis",
    ]
    assert all(READ_REFUSAL in call["prompt"] for call in repairs)
    assert all(call["session_id"] is not None and call["tool_policy"] == "none" for call in repairs)


def test_a_generator_that_keeps_the_bare_script_exhausts_its_repairs(frozen, tmp_path):  # noqa: F811
    _, snapshot = frozen
    worker = RepairingWorker(None)
    model = JiuwenClarificationModel(worker=worker, snapshot=snapshot, output_dir=tmp_path / "model")
    with pytest.raises(SideCallBudgetExhausted, match="repair budget exhausted"):
        asyncio.run(model.generate_public_verification("Verify value", acceptance_criteria=criteria()))

    assert len(worker.calls) == 7
    assert all(READ_REFUSAL in call["prompt"] for call in worker.calls[2:])
    assert not list((tmp_path / "model/public-verification-checkpoints").rglob("*.json"))
