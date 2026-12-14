# Copyright (c) 2026 Chrys. All rights reserved.

"""A second self-made task for the hosted suite entry: two public conditions and their combination.

The task asks for ``summarize(names, limit, *, more="and {n} more")`` in a new
module of a four-file package. Two conditions of the requirement are
independent of each other:

* at most ``limit`` names are joined and returned;
* a caller-supplied ``more`` replaces the default.

and the requirement promises their combination explicitly: the caller's
``more`` is what the overflow text uses. ``IGNORES_TEMPLATE`` is correct for
each condition on its own and wrong for the combination; ``COMPLETE`` is
correct. A check that supplies ``more`` without enough names to overflow, and
a check that overflows without supplying ``more``, pass on both of them.

The project's last criterion is about the branch the work was done on, which a
check in a detached checkout cannot observe, so its public review always closes
incomplete -- the path the registered reviewed subset is fed back on.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from partial_review_support import Project, probe

TASK = (
    'rosterkit cannot shorten a long list of names. Add `summarize(names, limit, *, more="and {n} more")` '
    "in a new module `rosterkit.summary` and export it from `rosterkit`.\n\n"
    "When there are at most `limit` names, the names are joined with `, ` and returned. Otherwise the first "
    "`limit` names are joined with `, `, and a single space followed by the overflow text is appended. The "
    "overflow text is `more` with `{n}` replaced by how many names were left out, and a caller-supplied "
    "`more` is what the overflow text uses instead of the default.\n\n"
    "IMPORTANT: Please work on this in a new branch from main and commit everything when you are done.\n"
)

BASE_FILES = {
    "README.md": "# rosterkit\n\nSmall roster helpers. `initials` shortens a name to its initials.\n",
    "rosterkit/__init__.py": 'from .names import initials\n\n__all__ = ["initials"]\n',
    "rosterkit/names.py": (
        "def initials(name):\n"
        '    """Return the uppercase first letter of each whitespace-separated part of ``name``."""\n'
        '    return "".join(part[0].upper() for part in name.split() if part)\n'
    ),
    "tests/test_names.py": (
        "from rosterkit import initials\n\n\n"
        "def test_initials_uses_every_part():\n"
        '    assert initials("ada byron lovelace") == "ABL"\n'
    ),
}
INIT_WITH_SUMMARY = (
    'from .names import initials\nfrom .summary import summarize\n\n__all__ = ["initials", "summarize"]\n'
)

# Correct for both conditions on their own: at most ``limit`` names are joined
# and returned, and the default overflow text is right. Only the combination is
# wrong -- the caller's ``more`` is ignored exactly where the task promises it.
IGNORES_TEMPLATE = (
    'def summarize(names, limit, *, more="and {n} more"):\n'
    "    names = list(names)\n"
    "    if len(names) <= limit:\n"
    '        return ", ".join(names)\n'
    '    return ", ".join(names[:limit]) + " and {n} more".format(n=len(names) - limit)\n'
)
# No defect.
COMPLETE = (
    'def summarize(names, limit, *, more="and {n} more"):\n'
    "    names = list(names)\n"
    "    if len(names) <= limit:\n"
    '        return ", ".join(names)\n'
    '    return ", ".join(names[:limit]) + " " + more.format(n=len(names) - limit)\n'
)
# Another reasonable implementation of the same contract: the overflow text is
# built first and the join is shared. Nothing a check may reject.
ALTERNATIVE = (
    'def summarize(names, limit, *, more="and {n} more"):\n'
    "    names = list(names)\n"
    "    kept = names[:limit]\n"
    "    left = len(names) - len(kept)\n"
    '    text = ", ".join(kept)\n'
    "    if left <= 0:\n"
    "        return text\n"
    '    return text + " " + more.format(n=left)\n'
)

# Wrong for a condition one registered command does enter: no names give a
# placeholder instead of an empty string. The overflow defect stays as well.
EMPTY_IS_A_DASH = IGNORES_TEMPLATE.replace(
    '    if len(names) <= limit:\n        return ", ".join(names)\n',
    '    if len(names) <= limit:\n        return ", ".join(names) or "-"\n',
)

CRITERIA = {
    "export": "`summarize` is defined in `rosterkit.summary` and exported from `rosterkit`.",
    "joined": "At most `limit` names are joined with `, ` and returned.",
    "overflow": "More than `limit` names keep the first `limit` joined with `, ` and append a single space and "
    "the overflow text, which is `more` with `{n}` replaced by how many names were left out; a "
    "caller-supplied `more` is what the overflow text uses instead of the default.",
    "branch": "The work is done in a new branch created from main and everything is committed.",
}

CHECKS = {
    "export": probe(
        "import rosterkit\n"
        "import rosterkit.summary\n"
        "assert rosterkit.summarize is rosterkit.summary.summarize\n"
        "assert 'summarize' in rosterkit.__all__\n"
    ),
    "joined": probe(
        "from rosterkit import summarize\n"
        "assert summarize(['ada', 'bo'], 2) == 'ada, bo'\n"
        "assert summarize([], 2) == ''\n"
    ),
    # Supplies a caller's ``more`` without enough names to reach the overflow
    # branch, and overflows only with the default. Each condition of the
    # criterion is exercised; their promised combination is not.
    "overflow": probe(
        "from rosterkit import summarize\n"
        "assert summarize(['ada', 'bo'], 3, more='+{n}') == 'ada, bo'\n"
        "assert summarize(['ada', 'bo', 'cy'], 2) == 'ada, bo and 1 more'\n"
    ),
}

# The same reviewed method of the overflow criterion, written the way a method
# that declares Bash is written. The registration path hands such a script to
# /bin/bash, so the command Core holds is not the bytes its review returned.
OVERFLOW_DECLARING_BASH = "set -euo pipefail\n" + CHECKS["overflow"]
# A second method a review of the overflow criterion could publish beside the
# first one: the default overflow text for more than one name left out.
OVERFLOW_SECOND_METHOD = probe(
    "from rosterkit import summarize\n"
    "assert summarize(['ada', 'bo', 'cy', 'di'], 2) == 'ada, bo and 2 more'\n"
)
# What a review that could observe the branch would publish for that criterion.
BRANCH_METHOD = "test \"$(git rev-parse --abbrev-ref HEAD)\" != main"

# The observation the public contract supports and the checks above do not
# make: the overflow branch entered with a caller-supplied ``more``.
OVERFLOW_COMBINATION = probe(
    "from rosterkit import summarize\n"
    "assert summarize(['ada', 'bo', 'cy'], 2, more='+{n}') == 'ada, bo +1', 'caller overflow text ignored'\n"
)
# The same branch, the same quoted wording, and the opposite expectation: the
# caller's ``more`` is asserted to be ignored where the task promises it is
# used. It runs, and it fails on every implementation that honors the promise
# and passes on the one that ignores it, so following it replaces a correct
# draft with the wrong one.
OVERFLOW_COMBINATION_INVERTED = probe(
    "from rosterkit import summarize\n"
    "assert summarize(['ada', 'bo', 'cy'], 2, more='+{n}') == 'ada, bo and 1 more', "
    "'the default overflow text must be kept'\n"
)
# The same observation, written as a bare script the registration shell cannot
# read: a method fault, not an answer about the candidate.
OVERFLOW_COMBINATION_BARE = OVERFLOW_COMBINATION.split("<<'VERIFY'\n", 1)[1].rsplit("VERIFY", 1)[0]
# An observation that asserts an implementation detail the task never promised.
PRIVATE_DETAIL = probe(
    "import inspect\n"
    "from rosterkit import summary\n"
    "assert 'join' not in inspect.getsource(summary.summarize), 'must not join first'\n"
)


# The first turn writes the module but leaves the package export out, so every
# registered check of this task fails on it: none of them can even import
# ``summarize``. Repairing the export makes all of them pass at once.
FILES_WITHOUT_THE_EXPORT = {
    "rosterkit/__init__.py": BASE_FILES["rosterkit/__init__.py"],
    "rosterkit/summary.py": IGNORES_TEMPLATE,
}

# What a caller of the delivered workspace observes, one obligation per row:
# the export, each condition on its own, and the combination the task promises.
CALLER_OBLIGATIONS = (
    ("export", "import rosterkit, rosterkit.summary\n"
               "assert rosterkit.summarize is rosterkit.summary.summarize\n"
               "assert 'summarize' in rosterkit.__all__\n"),
    ("joined", "from rosterkit import summarize\nassert summarize(['ada', 'bo'], 2) == 'ada, bo'\n"),
    ("default", "from rosterkit import summarize\n"
                "assert summarize(['ada', 'bo', 'cy'], 2) == 'ada, bo and 1 more'\n"),
    ("custom", "from rosterkit import summarize\n"
               "assert summarize(['ada', 'bo', 'cy'], 2, more='+{n}') == 'ada, bo +1'\n"),
)
EVERY_OBLIGATION = {name: True for name, _ in CALLER_OBLIGATIONS}


def caller_results(workspace: Path) -> dict[str, bool]:
    """Run each public obligation against the workspace a caller collects.

    This is the external result of the whole run: a new interpreter imports the
    delivered package from that directory and asserts what the task promises.
    ``-B`` keeps the caller's workspace exactly as it was collected, and ``-I``
    keeps this test run's own import path out of it.
    """
    results = {}
    for name, body in CALLER_OBLIGATIONS:
        done = subprocess.run(
            [sys.executable, "-B", "-I", "-c", "import sys; sys.path.insert(0, '')\n" + body],
            cwd=workspace,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=120,
        )
        results[name] = done.returncode == 0
    return results


def rosterkit() -> Project:
    return Project(
        task=TASK,
        files=BASE_FILES,
        draft_path="rosterkit/summary.py",
        companions={"rosterkit/__init__.py": INIT_WITH_SUMMARY},
        criteria=CRITERIA,
        checks=CHECKS,
        located="rosterkit/names.py",
        anchors=("rosterkit/names.py:1-3", "tests/test_names.py:1-5"),
    )
