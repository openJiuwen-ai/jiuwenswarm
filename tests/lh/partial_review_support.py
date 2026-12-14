# Copyright (c) 2026 Chrys. All rights reserved.

"""A small self-made task and a scripted native model for the hosted suite entry.

``run_hosted`` calls the product's own ``run_lh_document``, which is what
``jiuwenswarm-process --run-json F --lh ...`` executes, with the arguments of a
hosted job. The arena, S0, the controller, Core, the real native plugin with
its public-review lanes and checkpoint store, publication into the caller
workspace and ``lh.finished`` are the code under test. Only the model is
scripted, at the ``worker.run(**kwargs)`` seam.

The task asks for ``truncate_words`` in a four-file package (``TEXTKIT``), or
for ``truncateWords`` in an npm project whose checks run the project's own
installed test tool (``WORDTOOLS``). Its last criterion is about the branch
the work was done on, which a check in a detached checkout cannot observe, so
the public review of this task always closes incomplete.
"""

from __future__ import annotations

import asyncio
import io
import json
import re
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

TASK = (
    'textkit has no way to shorten text to a word budget. Add `truncate_words(text, limit, *, suffix="...")` '
    "in a new module `textkit.words` and export it from `textkit`.\n\n"
    "When the text has at most `limit` words it is returned unchanged. Otherwise the first `limit` words are "
    "kept, joined by single spaces, and `suffix` is appended; a caller-supplied suffix replaces the default. "
    "With `limit == 0` the result is the suffix alone for text that has words, and an empty string for empty "
    "or whitespace-only text.\n\n"
    "IMPORTANT: Please work on this in a new branch from main and commit everything when you are done.\n"
)

BASE_FILES = {
    "README.md": "# textkit\n\nSmall text helpers. `slugify` turns a title into a URL slug.\n",
    "textkit/__init__.py": 'from .slug import slugify\n\n__all__ = ["slugify"]\n',
    "textkit/slug.py": (
        "import re\n\n\n"
        "def slugify(text):\n"
        '    """Lowercase ``text`` and join its alphanumeric runs with hyphens."""\n'
        '    return "-".join(re.findall(r"[a-z0-9]+", text.lower()))\n'
    ),
    "tests/test_slug.py": (
        "from textkit import slugify\n\n\n"
        "def test_slugify_joins_words():\n"
        '    assert slugify("Hello, World") == "hello-world"\n'
    ),
}
INIT_WITH_WORDS = (
    'from .slug import slugify\nfrom .words import truncate_words\n\n__all__ = ["slugify", "truncate_words"]\n'
)

# Two defects: a caller-supplied suffix is ignored (``suffix``), and
# whitespace-only text with limit 0 is returned unchanged (``empty``).
DRAFT = (
    'def truncate_words(text, limit, *, suffix="..."):\n'
    "    words = text.split()\n"
    "    if len(words) <= limit:\n"
    "        return text\n"
    '    return " ".join(words[:limit]) + "..."\n'
)
# Honors the suffix; the ``empty`` defect stays.
SUFFIX_REPAIRED = DRAFT.replace('+ "..."\n', "+ suffix\n")
# No defect.
COMPLETE = (
    'def truncate_words(text, limit, *, suffix="..."):\n'
    "    words = text.split()\n"
    "    if not words:\n"
    '        return "" if limit == 0 else text\n'
    "    if len(words) <= limit:\n"
    "        return text\n"
    '    return " ".join(words[:limit]) + suffix\n'
)
# Honors the suffix and no longer returns short text unchanged.
REGRESSED = (
    'def truncate_words(text, limit, *, suffix="..."):\n'
    "    words = text.split()\n"
    '    return " ".join(words[:limit]) + (suffix if len(words) > limit else "")\n'
)
# Another file content, the same behavior.
COMMENTED = "# second attempt\n" + DRAFT

CRITERIA = {
    "export": "`truncate_words` is defined in `textkit.words` and exported from `textkit`.",
    "unchanged": "Text with at most `limit` words is returned unchanged.",
    "suffix": "Longer text keeps the first `limit` words joined by single spaces and appends `suffix`; "
    "a caller-supplied suffix replaces the default.",
    "empty": "`limit == 0` returns the suffix alone for text that has words and an empty string for empty or "
    "whitespace-only text.",
    "branch": "The work is done in a new branch created from main and everything is committed.",
    "boundaries": "A caller-supplied suffix replaces the default, and whitespace-only text with `limit == 0` "
    "gives an empty string.",
}
UNOBSERVABLE = "branch"
# How a public verification turn that has to repair its rejected reply begins its instruction.
REPAIR_TURN = "Repair the preceding artifact"
# How the side call that asks the check method to re-check its own coverage begins.
COVERAGE_LEAD = "[PUBLIC_COVERAGE_COUNTEREXAMPLE]"
# How the side call that audits one proposed command begins.
COVERAGE_REVIEW_LEAD = "[PUBLIC_COVERAGE_COUNTEREXAMPLE_REVIEW]"
PUBLIC_VERIFICATION_SCHEMA = "jiuwenswarm/pact-public-verification/v1"


def probe(body: str) -> str:
    return "python3 - <<'VERIFY'\n" + body + "VERIFY"


CHECKS = {
    "export": probe(
        "import textkit\n"
        "import textkit.words\n"
        "assert textkit.truncate_words is textkit.words.truncate_words\n"
        "assert 'truncate_words' in textkit.__all__\n"
    ),
    "unchanged": probe(
        "from textkit import truncate_words\n"
        "assert truncate_words('one two three', 3) == 'one two three'\n"
        "assert truncate_words('  spaced   out  ', 2) == '  spaced   out  '\n"
    ),
    "suffix": probe(
        "from textkit import truncate_words\n"
        "assert truncate_words('one two three four', 2) == 'one two...'\n"
        "assert truncate_words('one two three', 1, suffix=' [more]') == 'one [more]', 'custom suffix ignored'\n"
    ),
    "empty": probe(
        "from textkit import truncate_words\n"
        "assert truncate_words('one two', 0) == '...'\n"
        "assert truncate_words('   ', 0) == '', 'whitespace-only text must give an empty string'\n"
    ),
}


def counting(counter: Path, body: str) -> str:
    """A probe that knows how often it ran before (``count``), across checkouts."""
    return probe(
        "import pathlib\n"
        f"counter = pathlib.Path({str(counter)!r})\n"
        "count = int(counter.read_text()) if counter.exists() else 0\n"
        "counter.write_text(str(count + 1))\n" + body
    )


def intermittent_check(counter: Path) -> str:
    """Passes on every other run of the same candidate."""
    return counting(counter, "assert count % 2 == 1, 'observed an intermittent result'\n")


def two_assertions_check(counter: Path) -> str:
    """Fails on a draft that ignores the suffix: one exit status, another assertion on every other run."""
    return counting(
        counter,
        "from textkit import truncate_words\n"
        "if truncate_words('one two three four five', 4, suffix=' [more]') != 'one two three four [more]':\n"
        "    raise AssertionError('length should be four' if count % 2 == 0 else 'order should be stable')\n",
    )


# One assertion about whitespace-only text, run by Python's own test runner.
# Every run writes into another scratch directory, whose path is part of the
# assertion message, and the runner reports how long the run took: text that
# differs between runs of one failure and is known to.
NOISY_EMPTY_CHECK = (
    "mkdir -p .checks && cat > .checks/test_empty_probe.py <<'VERIFY'\n"
    "import pathlib, tempfile, unittest\n"
    "from textkit import truncate_words\n"
    "class WhitespaceOnly(unittest.TestCase):\n"
    "    def test_gives_an_empty_string(self):\n"
    "        scratch = pathlib.Path(tempfile.mkdtemp()) / 'observed.txt'\n"
    "        scratch.write_text(truncate_words('   ', 0))\n"
    "        self.assertEqual(scratch.read_text(), '', 'whitespace-only text was kept: see ' + str(scratch))\n"
    "VERIFY\n"
    "python3 -m unittest discover -s .checks -p test_empty_probe.py"
)


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=Sample", "-c", "user.email=sample@example.invalid", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    return done.stdout


@dataclass(frozen=True)
class Project:
    """The caller's project and what the scripted model knows about it."""

    task: str
    files: dict[str, str]
    # The file every draft replaces, and the files written together with every draft.
    draft_path: str
    companions: dict[str, str]
    criteria: dict[str, str]
    checks: dict[str, str]
    # The file the localization side call names, and the two anchors the requirement proposal cites.
    located: str
    anchors: tuple[str, str]
    # Installs the caller's ignored dependencies after the baseline commit.
    install: Callable[[Path], None] | None = None

    @property
    def public_files(self) -> list[str]:
        return sorted(self.files)


TEXTKIT = Project(
    task=TASK,
    files=BASE_FILES,
    draft_path="textkit/words.py",
    companions={"textkit/__init__.py": INIT_WITH_WORDS},
    criteria=CRITERIA,
    checks=CHECKS,
    located="textkit/slug.py",
    anchors=("textkit/slug.py:1-6", "tests/test_slug.py:1-5"),
)


def _wordtools() -> Project:
    from npm_project_support import (
        DEFAULT_PROBE,
        LOCK,
        PACKAGE,
        SUFFIX_PROBE,
        UNCHANGED_PROBE,
        install_tool,
        json_text,
        probe as npm_probe,
    )

    task = (
        "wordtools has no way to shorten text to a word budget. Add `truncateWords(text, limit, suffix = '...')` "
        "in a new module `src/words.js` and export it from that module.\n\n"
        "When the text has at most `limit` words it is returned unchanged. Otherwise the first `limit` words are "
        "kept, joined by single spaces, and `suffix` is appended; a caller-supplied suffix replaces the default. "
        "Use the project's own test tool to check the behavior.\n\n"
        "IMPORTANT: Please work on this in a new branch from main and commit everything when you are done.\n"
    )
    files = {
        "README.md": "# wordtools\n\nSmall text helpers. `slugify` turns a title into a URL slug.\n",
        "src/index.js": (
            "'use strict';\n\n"
            "function slugify(text) {\n"
            "  return (text.toLowerCase().match(/[a-z0-9]+/g) || []).join('-');\n"
            "}\n\n"
            "module.exports = { slugify };\n"
        ),
        "package.json": json_text(PACKAGE),
        "package-lock.json": json_text(LOCK),
        ".gitignore": "node_modules/\n",
    }
    criteria = {
        "export": "`truncateWords` is defined and exported by `src/words.js`.",
        "unchanged": "Text with at most `limit` words is returned unchanged.",
        "suffix": "Longer text keeps the first `limit` words joined by single spaces and appends `suffix`; "
        "a caller-supplied suffix replaces the default.",
        "branch": "The work is done in a new branch created from main and everything is committed.",
        # The suffix requirement split in two.
        "caller-suffix": "A caller-supplied suffix replaces the default.",
        "default-suffix": "Longer text keeps the first `limit` words joined by single spaces and appends `...` "
        "when the caller supplies no suffix.",
    }
    checks = {
        "export": npm_probe(
            "export",
            "exports['truncateWords is exported'] = () =>\n"
            "  assert.strictEqual(typeof truncateWords, 'function');\n",
        ),
        "unchanged": UNCHANGED_PROBE,
        "suffix": SUFFIX_PROBE,
        "caller-suffix": SUFFIX_PROBE,
        "default-suffix": DEFAULT_PROBE,
    }
    return Project(
        task=task,
        files=files,
        draft_path="src/words.js",
        companions={},
        criteria=criteria,
        checks=checks,
        located="src/index.js",
        anchors=("src/index.js:1-7", "README.md:1-3"),
        install=install_tool,
    )


def build_repository(root: Path, project: Project = TEXTKIT) -> Path:
    root.mkdir(parents=True)
    git(root, "init", "-q", "-b", "main")
    for name, text in project.files.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "Baseline")
    if project.install is not None:
        project.install(root)
    return root


@dataclass
class Script:
    """What the scripted model does. Every field is a choice of the test, never of the product."""

    # The project the task is about.
    project: Project = TEXTKIT
    # The draft file as the first implementation turn writes it.
    first_draft: str = DRAFT
    # Files the first implementation turn writes instead of the draft and its companions.
    first_files: dict[str, str] | None = None
    # What each later author turn writes, in order (None, or a turn past the end: no change).
    later_drafts: tuple[str | None, ...] = ()
    # Criteria whose check is generated and independently reviewed; ``branch`` always stays unavailable.
    reviewed: tuple[str, ...] = ("export", "unchanged", "suffix")
    # Replacement check commands per criterion.
    checks: dict[str, str] = field(default_factory=dict)
    # Further independent checks a criterion's verification returns after its first one.
    extra_checks: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # Criteria whose check generation fails to execute: the native call raises a worker execution error.
    failing_generators: tuple[str, ...] = ()
    # What a criterion's verification returns once a repair turn asked to repair its rejected reply.
    repaired_checks: dict[str, str] = field(default_factory=dict)
    # Supplemental commands the scripted check method offers when it is asked to
    # re-check its registered methods against the public contract: criterion -> command.
    counterexamples: dict[str, str] = field(default_factory=dict)
    # The contract wording each of those proposals cites; by default the criterion's own text.
    counterexample_quotes: dict[str, str] = field(default_factory=dict)
    # A whole reply that replaces the generated proposal block.
    counterexample_reply: str | None = None
    # What the audit of a criterion's proposed command returns: the command it
    # stands behind, or None for status unavailable. A criterion that is absent
    # here is audited as sound, so the proposed command comes back unchanged.
    counterexample_reviews: dict[str, str | None] = field(default_factory=dict)
    # A whole reply that replaces the generated audit block.
    counterexample_review_reply: str | None = None
    # Called inside a later author turn, after it wrote its files: (turn number) -> None.
    on_later_turn: Callable[[int], None] | None = None
    # Called right before the reply that closes the review incomplete.
    on_review_closing: Callable[[], None] | None = None
    # Position of the unobservable delivery criterion in the contract; None puts it last.
    unobservable_at: int | None = None

    @property
    def criteria(self) -> list[str]:
        names = list(self.reviewed)
        names.insert(len(names) if self.unobservable_at is None else self.unobservable_at, UNOBSERVABLE)
        return names

    def contract(self) -> dict[str, Any]:
        return {
            "schema": "pact-runtime/goal-contract/v1",
            "goal": self.project.task.strip(),
            "acceptance_criteria": [{"id": name, "text": self.project.criteria[name]} for name in self.criteria],
            "non_goals": [],
        }

    def plan(self) -> dict[str, Any]:
        return {
            "schema": "pact-runtime/initial-plan/v1",
            "constraints": [],
            "missions": [
                {
                    "id": "m1",
                    "objective": "Add truncate_words and deliver it as requested.",
                    "target_ac_ids": self.criteria,
                    "dependencies": [],
                    "verification_intent": "Probe each requested behavior through the public API.",
                }
            ],
        }


def _private(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(json.dumps(value))
    path.chmod(0o600)


def _tool_events(session: str, workspace: Path, paths: list[str]) -> list[dict]:
    shared = {"schema_version": "0.1", "type": "event", "request_id": session, "session_id": session}
    events: list[dict] = []

    def pair(call_id: str, name: str, arguments: dict, result: str) -> None:
        for kind, payload in (
            ("chat.tool_call", {"tool_call": {"tool_call_id": call_id, "name": name, "arguments": arguments}}),
            (
                "chat.tool_result",
                {"tool_result": {"tool_call_id": call_id, "tool_name": name, "result": result, "success": True}},
            ),
        ):
            events.append({**shared, "sequence": len(events) + 1, "event_type": kind, "payload": payload})

    # Every file the search reports is also read, so no unread candidate remains.
    pair("grep", "grep", {"pattern": "slugify", "path": "."}, "\n".join(f"{path}:1:slugify" for path in paths))
    for number, path in enumerate(paths, 1):
        pair(f"read-{number}", "read_file", {"file_path": path}, (workspace / path).read_text())
    return events


class ScriptedNative:
    """Deterministic replies at the native worker boundary: no process, no network, no model."""

    def __init__(self, root: Path, script: Script) -> None:
        self.source_commit = "scripted-review-feedback"
        self.binary = root / "native-entry"
        self.config_template = root / "config.yaml"
        self.script = script
        self.author_prompts: list[str] = []
        # The stage of every native call, in order.
        self.calls: list[str] = []
        self._lanes: dict[Path, str] = {}
        self._session: Path | None = None
        self._generator_failed: asyncio.Event | None = None
        self._failed_generators: set[str] = set()
        # Criteria whose verification was asked to repair a rejected reply, and those repair prompts.
        self._repaired: set[str] = set()
        self.repair_prompts: list[tuple[str, str]] = []
        # Every prompt that asked the check method to re-check its own coverage.
        self.coverage_prompts: list[str] = []
        # Every prompt that asked a side that did not propose a command to audit it.
        self.coverage_review_prompts: list[str] = []
        # The private output root each of those calls ran under, in the same order.
        self.coverage_roots: list[str] = []
        self.coverage_review_roots: list[str] = []

    def _reply(self, kwargs: dict, final: str, *, read: list[str] | None = None):
        """One native reply; ``read`` names the public files its tool records searched and read."""
        session = kwargs.get("session_id") or "scripted-" + uuid4().hex
        events = _tool_events(session, Path(kwargs["workspace"]), read) if read else []
        output = Path(kwargs["output_dir"])
        _private(
            output / "metadata.json",
            {
                "stage": kwargs["stage"],
                "status": "completed",
                "session_id": session,
                "read_only": kwargs.get("read_only", False),
                "tool_policy": kwargs.get("tool_policy", "configured"),
            },
        )
        _private(output / "terminal-result.json", {"status": "completed", "session_id": session})
        return SimpleNamespace(
            final_text=final,
            events=events,
            session_id=session,
            usage={"input_tokens": 0, "output_tokens": 0},
            status="completed",
            exit_code=0,
        )

    async def run(self, **kwargs):
        stage, prompt, workspace = kwargs["stage"], kwargs["prompt"], Path(kwargs["workspace"])
        self.calls.append(stage)
        if stage == "benchmark-worker":
            return self._author(kwargs, prompt, workspace)
        if stage == "benchmark-reviewer":
            return self._side_call(kwargs, prompt)
        if stage.startswith("clarification-proposal-"):
            return self._proposal(kwargs)
        if stage == "pact-goal-contract":
            return self._reply(kwargs, json.dumps(self.script.contract()))
        if stage == "pact-initial-plan":
            return self._reply(kwargs, json.dumps(self.script.plan()))
        if stage.startswith("public-verification"):
            return await self._public(kwargs, prompt)
        raise AssertionError(f"unscripted native stage: {stage}")

    def _author(self, kwargs, prompt, workspace):
        self.author_prompts.append(prompt)
        turn = len(self.author_prompts)
        later = self.script.later_drafts
        words = self.script.first_draft if turn == 1 else later[turn - 2] if turn - 2 < len(later) else None
        files: dict[str, str] = {}
        if turn == 1 and self.script.first_files is not None:
            files = dict(self.script.first_files)
        elif words is not None:
            files = {**self.script.project.companions, self.script.project.draft_path: words}
        for name, text in files.items():
            (workspace / name).parent.mkdir(parents=True, exist_ok=True)
            (workspace / name).write_text(text)
        if turn > 1 and self.script.on_later_turn is not None:
            self.script.on_later_turn(turn)
        return self._reply(kwargs, "Implemented truncate_words.\nPACT_REVIEW_READY\n")

    def _coverage(self, kwargs, prompt):
        """The check method's own answer when it is asked to re-check its coverage."""
        self.coverage_prompts.append(prompt)
        self.coverage_roots.append(str(kwargs["output_dir"]))
        script = self.script
        if script.counterexample_reply is not None:
            return self._reply(kwargs, script.counterexample_reply)
        rows = [
            {
                "criterion_id": criterion,
                "command": command,
                "observation": script.counterexample_quotes.get(
                    criterion, script.project.criteria.get(criterion, "")
                ),
                "rationale": "The registered command never enters the branch this wording promises.",
            }
            for criterion, command in script.counterexamples.items()
        ]
        if not rows:
            return self._reply(
                kwargs, "Re-read the contract: every reviewed criterion's registered command asserts its obligations."
            )
        return self._reply(
            kwargs,
            "Re-checked the registered methods.\n<pact-coverage-counterexample>"
            + json.dumps(rows)
            + "</pact-coverage-counterexample>\n",
        )

    def _coverage_review(self, kwargs, prompt):
        """The audit of one proposed command, by a side that did not propose it."""
        self.coverage_review_prompts.append(prompt)
        self.coverage_review_roots.append(str(kwargs["output_dir"]))
        script = self.script
        if script.counterexample_review_reply is not None:
            return self._reply(kwargs, script.counterexample_review_reply)
        audited = json.JSONDecoder().raw_decode(prompt.split("Proposed check to audit:\n", 1)[1])[0]["checks"][0]
        criterion = audited["target_ac_ids"][0]
        command = script.counterexample_reviews.get(criterion, audited["command"])
        if command is None:
            payload = {
                "schema": PUBLIC_VERIFICATION_SCHEMA,
                "status": "unavailable",
                "reason": "The quoted obligation has no observable public check in this runtime.",
                "checks": [],
            }
        else:
            payload = {
                "schema": PUBLIC_VERIFICATION_SCHEMA,
                "status": "ready",
                "reason": "Audited the submitted command against the original requirement.",
                "checks": [
                    {
                        "id": "coverage1",
                        "command": command,
                        "target_ac_ids": [criterion],
                        "rationale": "Enters the obligation with the inputs the requirement names for it.",
                    }
                ],
            }
        return self._reply(
            kwargs,
            "Audited the proposal against the frozen public source.\n<pact-coverage-counterexample-review>"
            + json.dumps(payload)
            + "</pact-coverage-counterexample-review>\n",
        )

    def _side_call(self, kwargs, prompt):
        if COVERAGE_REVIEW_LEAD in prompt:
            return self._coverage_review(kwargs, prompt)
        if COVERAGE_LEAD in prompt:
            return self._coverage(kwargs, prompt)
        if "[SUITE_LOCALIZATION]" in prompt:
            history = json.JSONDecoder().raw_decode(
                prompt.split("Previous graph queries and results (untrusted):\n", 1)[1]
            )[0]
            located = self.script.project.located
            if not history:
                query = {"name": "find_file", "arguments": {"file_name": located.rsplit("/", 1)[-1]}}
                return self._reply(kwargs, json.dumps({"queries": [query]}))
            location = {"file_path": located, "symbol": "", "role": "primary", "reason": "Existing helper"}
            return self._reply(kwargs, json.dumps({"locations": [location]}))
        if "exactly one JSON object containing verdict" in prompt:
            return self._reply(kwargs, json.dumps({"verdict": "continue", "reason": "Not confirmed complete."}))
        return self._reply(kwargs, "Inspected the candidate; no further advice.")

    def _proposal(self, kwargs):
        first, second = self.script.project.anchors
        primary = {"kind": "current_repo", "anchor": first}
        adjacent = {"kind": "current_repo", "anchor": second}
        payload = {
            "verdict": "requirement_complete",
            "rationale": "The task names the module, the signature and every boundary.",
            "coverage": [
                {"target": "primary", "status": "found", "summary": "One helper per module.", "evidence": [primary]},
                {"target": "adjacent", "status": "found", "summary": "Tests use the package.", "evidence": [adjacent]},
            ],
            "evidence": [primary, adjacent],
            "guidance_points": [],
        }
        with_tools = kwargs.get("tool_policy", "configured") != "none"
        return self._reply(kwargs, json.dumps(payload), read=self.script.project.public_files if with_tools else None)

    def _reviewed_rows(self, anchor: Path) -> int:
        if self._session is None:
            self._session = next((parent for parent in anchor.parents if parent.name == "clarification-session"), None)
        if self._session is None:
            return 0
        rows = 0
        for path in self._session.rglob("completed-planning/*.json"):
            try:
                rows += str(json.loads(path.read_text()).get("stage", "")).startswith("public-criterion:")
            except (OSError, ValueError):
                continue
        return rows

    async def _public(self, kwargs, prompt):
        output = Path(kwargs["output_dir"])
        if output.parent not in self._lanes:
            match = re.search(r"acceptance criterion: (\{[^\n]+\})", prompt)
            assert match is not None, "criterion not found in the public verification prompt"
            self._lanes[output.parent] = json.loads(match.group(1))["id"]
        criterion = self._lanes[output.parent]
        stage, script = kwargs["stage"], self.script
        if stage.endswith("-investigation"):
            return self._reply(kwargs, "Inspected the public package.", read=script.project.public_files)
        if criterion == UNOBSERVABLE:
            # Close the review only after every other criterion left its reviewed checkpoint.
            waited_until = time.monotonic() + 120
            expected = len([name for name in script.reviewed if name not in script.failing_generators])
            while self._reviewed_rows(output) < expected:
                assert time.monotonic() < waited_until, "the other criteria were never reviewed"
                await asyncio.sleep(0.02)
            if script.on_review_closing is not None:
                script.on_review_closing()
            reason = (
                "Registered checks run in a detached candidate checkout: no branch ref or reflog is supplied, "
                "so the branch the commits were made on cannot be observed."
            )
            return self._reply(
                kwargs,
                json.dumps(
                    {"schema": "jiuwenswarm/pact-public-verification/v1", "status": "unavailable", "reason": reason,
                     "checks": []}
                ),
            )
        if script.failing_generators and self._generator_failed is None:
            self._generator_failed = asyncio.Event()
        if criterion in script.failing_generators and "-review-" not in stage:
            from jiuwenswarm.long_horizon.worker import WorkerExecutionError

            # The reviews wait until every scripted generator has failed, so no
            # reviewed check is completed between two of these failures.
            self._failed_generators.add(criterion)
            if self._failed_generators == set(script.failing_generators):
                self._generator_failed.set()
            raise WorkerExecutionError(
                "scripted native process exited before it answered", code="NATIVE_FAILED", output_dir=output
            )
        if script.failing_generators and "-review-" in stage:
            # Every other criterion is still in review when the generators fail.
            await asyncio.wait_for(self._generator_failed.wait(), 60)
            await asyncio.sleep(0.2)
        first = script.checks.get(criterion, script.project.checks.get(criterion))
        if REPAIR_TURN in prompt:
            self.repair_prompts.append((stage, prompt))
            if criterion in script.repaired_checks:
                self._repaired.add(criterion)
        if criterion in self._repaired:
            # The repaired reply, and the review of it, carry the revised command.
            first = script.repaired_checks[criterion]
        commands = [first, *script.extra_checks.get(criterion, ())]
        checks = [
            {
                "id": f"probe{number}",
                "command": command,
                "target_ac_ids": [criterion],
                "rationale": "Imports the candidate package from the checkout and asserts the requested behavior.",
            }
            for number, command in enumerate(commands, 1)
        ]
        reason = "Reviewed against the public requirement." if "-review-" in stage else "Self-contained probe."
        return self._reply(
            kwargs,
            json.dumps(
                {"schema": "jiuwenswarm/pact-public-verification/v1", "status": "ready", "reason": reason,
                 "checks": checks}
            ),
        )


# The arguments of a hosted suite job after ``--lh``.
HOSTED_JOB = ("--host-timeout-seconds", "10560", "--retry-unchanged-draft")
# The benchmark workflow, bounded so that a scripted reviewer that never accepts cannot use the whole budget.
BENCHMARK_JOB = ("--workflow", "benchmark", "--host-timeout-seconds", "10560", "--max-stalled-turns", "1",
                 "--max-role-calls", "16")


@dataclass
class HostedRun:
    exit_code: int
    finished: dict[str, Any]
    reports: list[dict[str, Any]]
    state: Any
    worker: ScriptedNative
    repository: Path
    controllers: list[Any]
    # Native calls made during each invocation, by stage.
    dispatches: list[list[str]]
    project: Project = TEXTKIT

    @property
    def report(self) -> dict[str, Any]:
        """The private report of the last invocation."""
        return self.reports[-1]

    @property
    def feedback(self) -> dict[str, Any] | None:
        """The stage's own private record."""
        return self.report["long_horizon"].get("partial_review_feedback")

    def delivered_words(self) -> str | None:
        """The draft file as a caller collecting its workspace finds it."""
        path = self.repository / self.project.draft_path
        return path.read_text() if path.exists() else None

    def collectable(self) -> list[str]:
        return sorted(line[3:] for line in git(self.repository, "status", "--porcelain=v1", "-uall").splitlines())


async def run_hosted(
    root: Path,
    script: Script,
    *extra: str,
    job: tuple[str, ...] = HOSTED_JOB,
    invocations: int = 1,
    before_invocation: Callable[[int, Any], None] | None = None,
    after_invocations: Callable[[Any, Any], Any] | None = None,
) -> HostedRun:
    """Run the task through the hosted run-json entry with a scripted model.

    The entry builds a new arena for every call, so it never resumes a Work
    itself. ``invocations`` greater than one runs the controller again on the
    same Work, with the options the entry built, while the arena still exists;
    the entry then publishes what the last invocation selected.
    ``before_invocation(number, controller)`` is called before each run.
    ``after_invocations(runtime, state)`` is called once the last one returned,
    with Core's runtime and the Work it left, while the arena still exists; the
    state it returns is the one the run reports.
    """
    from jiuwenswarm.channels.process_cli.machine_io import OneShotWriter
    from jiuwenswarm.lh import cli
    from jiuwenswarm.lh import controller as controller_module
    from jiuwenswarm.lh.plugins.jiuwen import JiuwenPlugin
    from jiuwenswarm.lh.run_json import run_lh_document
    from jiuwenswarm.pact_core.runtime import WorkRuntime

    repository = build_repository(root / "caller", script.project)
    support = root / "support"
    support.mkdir()
    worker = ScriptedNative(support, script)
    worker.binary.write_text("scripted native launcher\n")
    worker.config_template.write_text("model: scripted\n")
    source = support / "run.json"
    source.write_text(
        json.dumps(
            {
                "schema_version": "0.1",
                "type": "run",
                "input": script.project.task,
                "mode": "agent.code.normal",
                "max_turns": 500,
                "workspace": {
                    "cwd": str(repository),
                    "project_dir": str(repository),
                    "trusted_dirs": [str(repository)],
                },
            }
        )
    )
    argv = [
        *job,
        "--worker-bin", str(worker.binary),
        "--config-template", str(worker.config_template),
        "--output", str(root / "output"),
        "--worktree-root", str(root / "worktrees"),
        *extra,
    ]
    reports: list[dict[str, Any]] = []
    dispatches: list[list[str]] = []
    controllers: list[Any] = []
    captured: dict[str, Any] = {}
    original_plugin, original_run = cli.load_plugin, cli.run_controller
    original_init = controller_module.LongHorizonBenchmark.__init__

    def load_plugin(options):
        return JiuwenPlugin(worker=worker, transport_recovery=options.native_transport_recovery)

    def init(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        controllers.append(self)
        if before_invocation is not None:
            before_invocation(len(controllers), self)

    async def run_controller(options):
        for number in range(invocations):
            if number:
                options.work_id, options.expected_revision = reports[-1]["work_id"], reports[-1]["revision"]
            before = len(worker.calls)
            outcome = await original_run(options)
            reports.append(json.loads(outcome.selection.read_text()))
            dispatches.append(worker.calls[before:])
        # Core's ledger lives in the arena, which is removed when the entry returns.
        runtime = WorkRuntime(options.workdir, worktree_root=options.worktree_root)
        state = runtime.read_work(outcome.work_id)
        if after_invocations is not None:
            state = after_invocations(runtime, state)
        captured["state"] = state
        return outcome

    cli.load_plugin, cli.run_controller = load_plugin, run_controller
    controller_module.LongHorizonBenchmark.__init__ = init
    stream = io.StringIO()
    try:
        result = await run_lh_document(str(source), argv, OneShotWriter(stream, request_id="review-feedback"))
    finally:
        cli.load_plugin, cli.run_controller = original_plugin, original_run
        controller_module.LongHorizonBenchmark.__init__ = original_init
    records = [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]
    finished = next(
        row["payload"] for row in records if row.get("type") == "event" and row.get("event_type") == "lh.finished"
    )
    return HostedRun(
        result.exit_code,
        finished,
        reports,
        captured.get("state"),
        worker,
        repository,
        controllers,
        dispatches,
        script.project,
    )


def wordtools() -> Project:
    """The npm project; built on demand so that a run without node never imports its support."""
    return _wordtools()


def jump_clock(controller: Any, seconds: float) -> None:
    """Move the trial's spending clock forward; real time is untouched."""
    budget = controller._budget
    real = budget.clock
    budget.clock = lambda: real() + seconds
