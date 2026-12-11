# Copyright (c) 2026 Chrys. All rights reserved.

"""A derived check whose shell cannot read its command is a method fault, not candidate behavior.

The runs below go through the real check runner and its wrapper. Every command that the
shell reads keeps its own result, however the process it starts ends.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess

import pytest
from test_check_checkout_isolation import derived, detached_checkout, run_sealed

from jiuwenswarm.lh import check_prerequisites
from jiuwenswarm.lh.method_routing import method_diagnosis

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX shells")

# A script in another language, handed to the shell as it is.
PYTHON_BODY = "import sys\nvalue = sum([1, 2])\nassert value == 4, 'sum of the probe values'\n"
NODE_BODY = (
    "'use strict';\nconst assert = require('node:assert/strict');\n"
    "assert.equal([1, 2].length, 3, 'probe length');\n"
)


def heredoc(program: str, body: str) -> str:
    return f"{program} - <<'PROBE'\n{body}PROBE"


def unread(row: dict) -> dict | None:
    witness = row.get("method_prerequisite")
    return witness if isinstance(witness, dict) and witness.get("kind") == "shell_syntax" else None


def run(tmp_path, git_repo_factory, commands: dict[str, str]) -> dict[str, dict]:
    repo = git_repo_factory(tmp_path / "repo")
    (repo / "broken.py").write_text("def answer(:\n    return 1\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-qm", "candidate"], cwd=repo, check=True, capture_output=True)
    checkout = tmp_path / "verification"
    candidate = detached_checkout(repo, checkout)
    rows = run_sealed(tmp_path, checkout, candidate, [derived(name, command) for name, command in commands.items()])
    return {row["name"]: row for row in rows}


def test_a_script_handed_to_the_shell_is_recorded_as_a_method_fault(tmp_path, git_repo_factory):
    rows = run(tmp_path, git_repo_factory, {"bare": PYTHON_BODY, "interpreted": heredoc("python3", PYTHON_BODY)})

    bare, interpreted = rows["bare"], rows["interpreted"]
    assert bare["status"] == "failed" and bare["exit_code"] != 0
    witness = unread(bare)
    assert witness is not None and witness["value"] == "/bin/sh"
    # The diagnostic is the shell's own, printed by the run itself.
    assert witness["diagnostic"] and witness["diagnostic"] in bare["stderr_tail"]
    # The same script given to its interpreter reaches its assertion and fails there.
    assert interpreted["status"] == "failed" and "method_prerequisite" not in interpreted
    assert "sum of the probe values" in interpreted["stderr_tail"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_same_holds_for_a_script_of_another_runtime(tmp_path, git_repo_factory):
    rows = run(tmp_path, git_repo_factory, {"bare": NODE_BODY, "interpreted": heredoc("node", NODE_BODY)})

    assert unread(rows["bare"]) is not None
    assert rows["interpreted"]["status"] == "failed" and "method_prerequisite" not in rows["interpreted"]
    assert "probe length" in rows["interpreted"]["stderr_tail"]


def test_commands_the_shell_reads_keep_their_own_result(tmp_path, git_repo_factory):
    rows = run(
        tmp_path,
        git_repo_factory,
        {
            # The assertion process ends itself with the status a shell gives a syntax error.
            "exits_two": "python3 -c 'import sys; sys.exit(2)'",
            # The candidate's own code does not parse; the command that imports it does.
            "candidate_syntax": "python3 -c 'import broken'",
            # An ordinary shell assertion that fails.
            "shell_assertion": "test \"$(printf 'a b')\" = 'a c'",
            # A shell script that wraps an interpreter and passes.
            "wrapper": "set -e\nresult=$(python3 -c 'print(2 + 2)')\ntest \"$result\" = 4",
            # It stops with its own status before the text its shell cannot read.
            "exits_first": "exit 3\nvalue = sum([1, 2])",
        },
    )

    assert rows["exits_two"]["exit_code"] == 2 and "method_prerequisite" not in rows["exits_two"]
    assert rows["candidate_syntax"]["status"] == "failed" and "SyntaxError" in rows["candidate_syntax"]["stderr_tail"]
    assert "method_prerequisite" not in rows["candidate_syntax"]
    assert rows["shell_assertion"]["status"] == "failed" and "method_prerequisite" not in rows["shell_assertion"]
    assert rows["wrapper"]["status"] == "passed" and "method_prerequisite" not in rows["wrapper"]
    assert rows["exits_first"]["exit_code"] == 3 and "method_prerequisite" not in rows["exits_first"]


@pytest.mark.skipif(not os.path.exists("/bin/bash"), reason="no /bin/bash")
def test_a_script_registered_for_bash_is_read_by_bash(tmp_path, git_repo_factory):
    script = "#!/bin/bash\nset -euo pipefail\nif [ -f src/README.md ]; then\n  echo present\n"
    registered = shlex.join(["exec", "/bin/bash", "-c", script])
    rows = run(tmp_path, git_repo_factory, {"bash": registered})

    witness = unread(rows["bash"])
    assert witness is not None and witness["value"] == "/bin/bash"


def test_a_statement_only_script_that_reads_as_shell_keeps_its_result(tmp_path, git_repo_factory):
    # Every line reads as a shell command: what fails is a command lookup, which the shell
    # cannot tell from a program the candidate was supposed to deliver.
    rows = run(tmp_path, git_repo_factory, {"statements": "import sys\nassert 1 == 2"})

    assert rows["statements"]["status"] == "failed" and "method_prerequisite" not in rows["statements"]


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({}, True),
        ({"exit_code": 1}, False),
        ({"exit_code": None}, False),
        ({"status": "passed"}, False),
        ({"source": "supplied"}, False),
        ({"stderr_tail": "something else"}, False),
    ],
)
def test_the_witness_needs_the_shell_status_and_its_diagnostic(change, expected):
    refused = {"shell": "/bin/sh", "exit_code": 2, "diagnostic": "/bin/sh: 2: Syntax error: \"(\" unexpected"}
    row = {"source": "derived", "status": "failed", "exit_code": 2,
           "stderr_tail": "/bin/sh: 1: probe: not found\n/bin/sh: 2: Syntax error: \"(\" unexpected\n", **change}

    assert (check_prerequisites._shell_syntax(row, refused) is not None) is expected
    assert check_prerequisites._shell_syntax(row, None) is None


def test_only_the_suite_registration_of_a_bash_script_is_read_by_bash():
    script = "set -o pipefail\nfalse | true"
    assert check_prerequisites._read_by(shlex.join(["exec", "/bin/bash", "-c", script])) == ("/bin/bash", script)
    assert check_prerequisites._read_by(shlex.join(["exec", "/usr/bin/bash", "-eu", "-c", script])) == (
        "/usr/bin/bash", script
    )
    for command in (script, "exec bash -c 'true'", "exec /bin/bash -c 'true'; echo after", "bash -c 'true'"):
        assert check_prerequisites._read_by(command) == ("/bin/sh", command)


def test_the_method_route_decides_the_recorded_refusal_as_a_method_prerequisite():
    from types import SimpleNamespace

    candidate = object()
    definition = {"name": "suite-ac1-check1", "command": "probe", "fingerprint": "f1", "disposition": "pending"}
    witness = {"kind": "shell_syntax", "value": "/bin/sh", "diagnostic": "/bin/sh: 1: Syntax error"}
    row = {**definition, "source": "derived", "status": "failed", "exit_code": 2, "method_prerequisite": witness}
    state = SimpleNamespace(
        candidate=candidate,
        checks=[definition],
        verification=SimpleNamespace(candidate=candidate, status="failed", check_results=[row]),
    )

    assert method_diagnosis(state) == ({"suite-ac1-check1": witness}, False)
