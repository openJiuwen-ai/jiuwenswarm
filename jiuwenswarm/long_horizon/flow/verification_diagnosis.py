# Copyright (c) 2026 Chrys. All rights reserved.

"""Interpret executable check evidence for partial-review feedback.

Ported from LH c7a6938, scoped to the portable, single-check diagnostics.
No commands in a check or its output are executed by this module.
"""

from __future__ import annotations

import ast
import os
import re
from typing import Any

SCHEMA = "long-horizon/check-evidence/v1"

# What a runner names in its output.  These patterns identify the runner so its
# counts and stage lines can be read; they never decide a result by themselves.
_RUNNER_PATTERNS = (
    ("pytest", re.compile(r"(?:^|[\s;&|])pytest(?:\s|$)|python[\d.]*\s+-m\s+pytest\b")),
    ("unittest", re.compile(r"python[\d.]*\s+-m\s+unittest\b|\bunittest\s+(?:discover|run)\b")),
    ("node-test", re.compile(r"\bnode\s+(?:--test|--test-reporter)\b")),
    ("jest", re.compile(r"(?:^|[\s;&|])jest(?:\s|$)")),
    ("vitest", re.compile(r"(?:^|[\s;&|])vitest(?:\s|$)")),
    ("mocha", re.compile(r"(?:^|[\s;&|])mocha(?:\s|$)")),
    ("npm-test", re.compile(r"\b(?:npm|pnpm|yarn)\s+(?:run\s+)?test\b")),
    ("go-test", re.compile(r"\bgo\s+test\b")),
    ("cargo-test", re.compile(r"\bcargo\s+test\b")),
)

_PYTEST_COUNT = re.compile(r"(?<![\w.])(\d+)\s+(passed|failed|error|errors|skipped|xfailed|xpassed)\b")
_PYTEST_COLLECTED = re.compile(r"(?<![\w.])(\d+)\s+items?\s+collected\b|collected\s+(\d+)\s+items?\b")
_PYTEST_COLLECTION_ERROR = re.compile(
    r"ERROR collecting|errors? during collection|error collecting|interrupted:\s+\d+\s+errors?\s+during\s+collection",
    re.IGNORECASE,
)
_PYTEST_NO_TESTS = re.compile(r"\bno tests ran\b|\bcollected\s+0\s+items?\b")
_UNITTEST_RAN = re.compile(r"\bRan\s+(\d+)\s+tests?\b")
_UNITTEST_OK = re.compile(r"^OK(?:\s|$)", re.MULTILINE)
_UNITTEST_FAILED = re.compile(r"^(?:FAILED|FAIL:|ERROR:)\b", re.MULTILINE)
_UNITTEST_FAILURES = re.compile(r"\bFAILED \(([^)]*)\)")
_UNITTEST_LOADER_ERROR = re.compile(
    r"unittest\.loader\._FailedTest|\bFailed to import test module\b|"
    r"\bERROR: (?:test_\w+ )?\(unittest\.loader\._FailedTest",
    re.IGNORECASE,
)
_UNITTEST_SKIPPED = re.compile(r"\bskipped=(\d+)")
_NODE_TESTS = re.compile(r"^[#\u2139]\s*(tests|pass|fail|skipped)\s+(\d+)\b", re.MULTILINE)
_NODE_TAP = re.compile(r"^TAP version\b", re.MULTILINE)
# Node's own report of a test whose fixture, not its body, failed, and of an
# assertion that did run.
_NODE_HOOK_FAILED = re.compile(r"failureType:\s*'?(?:hookFailed|testTimeoutFailure)'?|\bhookFailed\b")
_NODE_ASSERTION = re.compile(r"ERR_ASSERTION|AssertionError|Expected values to be (?:strictly|loosely)\b")
_JEST_TOTAL = re.compile(r"^Tests:\s+(.*)$", re.MULTILINE)
_JEST_COUNT = re.compile(r"(\d+)\s+(passed|failed|skipped|todo|total)")
# Vitest prints its totals as ``Tests  1 failed | 8 passed (9)``: the counts
# precede their labels and the total is in parentheses.
_VITEST_TOTAL = re.compile(r"^\s*Tests\s{2,}((?:\d+\s+\w+(?:\s*\|\s*)?)+?)\s*\((\d+)\)\s*$", re.MULTILINE)
_JEST_SUITE_FAILED = re.compile(
    r"Test suite failed to run|Cannot find module\b|SyntaxError|ReferenceError",
    re.IGNORECASE,
)
_JEST_NO_TESTS = re.compile(r"No tests found|Your test suite must contain at least one test", re.IGNORECASE)
_GO_OK = re.compile(r"^ok\s+\S+", re.MULTILINE)
_GO_FAIL = re.compile(r"^--- FAIL:\s", re.MULTILINE)
_GO_NO_TESTS = re.compile(r"\[no test files\]|\bno test files\b")
_CARGO_RESULT = re.compile(
    r"test result:\s+(ok|FAILED)\.\s+(\d+)\s+passed;\s+(\d+)\s+failed;\s+(\d+)\s+ignored", re.IGNORECASE
)
_CARGO_RUNNING = re.compile(r"^running\s+(\d+)\s+tests?$", re.MULTILINE)

# Evidence that the process that was to run the tests never started or that the
# framework was not available.  These are startup facts, not assertion results.
_STARTUP_EVIDENCE = re.compile(
    r"ModuleNotFoundError|ImportError|No module named\b|cannot find module|ERR_MODULE_NOT_FOUND|"
    r"SyntaxError|IndentationError|TabError|error TS\d+|compilation failed|compile error|"
    r"command not found|not found: |No such file or directory|ENOENT|"
    r"ERROR collecting|errors? during collection|error collecting|"
    r"Cannot find package|could not determine executable|is not recognized as an internal",
    re.IGNORECASE,
)
# A recognized runner's counts and native events decide its stage; its output
# is never searched for a loose "FAIL" or "skip" word.  These patterns are only
# used for a command that is not a recognized runner, where an assertion must
# name itself instead of being inferred from a summary line.
_ASSERTION_EVIDENCE = re.compile(
    r"AssertionError|Assertion failed|assertion failed|expected\b.*\b(?:got|actual|received)|"
    r"^\s*E\s+assert\b|^E\s+AssertionError|FAILED\s+\S+::|"
    r"^--- FAIL:|"
    # Node's own assertion messages, which a project's test tool prints as it
    # got them: a comparison ran and its result is what failed.
    r"Expected values to be (?:strictly|loosely)\b|Values have same structure but are not reference-equal|"
    r"ERR_ASSERTION|"
    r"Expected\b.*Received\b|toBe\(|toEqual\(|strictEqual\(",
    re.MULTILINE | re.IGNORECASE,
)
_SKIPPED_EVIDENCE = re.compile(r"\bskipped\b|\bskip\b|\bpending\b|\btodo\b", re.IGNORECASE)

# Error lines worth keeping as the first cause and the final summary.  The
# output is still bounded and redacted; the complete streams stay in the
# private log the runner wrote.
_ERROR_LINE = re.compile(
    r"^\s*(?:E\s+)?(?:[A-Za-z_][\w.]*(?:Error|Exception|Failure)|Error|Traceback|"
    r"FAILED|FAIL|ERROR|not ok|Assertion|fatal:|panic:)",
    re.MULTILINE,
)

_SECRET_NAME = re.compile(
    r"(?:^|_)(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|AUTH|COOKIE|PRIVATE)(?:_|$)", re.IGNORECASE
)
_SECRET_DEFAULTS = (
    re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/-]{8,}=*"),
    re.compile(r"(?i)\b([A-Za-z0-9_.-]*(?:api[_-]?key|token|secret|password|passwd|authorization)[A-Za-z0-9_.-]*)"
               r"(\s*[:=]\s*)(\"?)[^\s\"']{4,}\3"),
    re.compile(r"\b(?:sk|pk|ghp|glpat|xox[baprs])[-_][A-Za-z0-9_-]{12,}\b"),
)
_MAX_SUMMARY_CHARS = 600
_MAX_LINE_CHARS = 400


def secret_values(environ: dict[str, str] | None = None) -> tuple[str, ...]:
    """Values of environment variables whose names say they are credentials."""
    source = os.environ if environ is None else environ
    values = [
        value
        for name, value in source.items()
        if isinstance(value, str) and len(value) >= 4 and _SECRET_NAME.search(name)
    ]
    # Longest first, so a value that contains another is masked as a whole.
    return tuple(sorted(set(values), key=len, reverse=True))


def redact(text: object, secrets: tuple[str, ...] | None = None) -> str:
    """The text with credentials removed, in a form safe for a model and a report."""
    value = text if isinstance(text, str) else ""
    for literal in secrets if secrets is not None else secret_values():
        if literal:
            value = value.replace(literal, "<redacted>")
    for pattern in _SECRET_DEFAULTS:
        if pattern.groups == 0:
            # A token recognizable by its own shape: the whole match goes.
            value = pattern.sub("<redacted>", value)
        elif pattern.groups == 1:
            value = pattern.sub(r"\1 <redacted>", value)
        else:
            value = pattern.sub(lambda match: f"{match.group(1)}{match.group(2)}<redacted>", value)
    return value


def _lines(text: str) -> list[str]:
    return [line.rstrip() for line in text.splitlines() if line.strip()]


# The header of a traceback names no cause; the frames and the error line after
# it do.
_TRACEBACK_HEADER = re.compile(r"\ATraceback(?: \(most recent call last\))?:?\s*\Z")


def first_cause(stdout: str, stderr: str) -> str | None:
    """The first line of the run that names a cause, bounded and redacted.

    A traceback's own header is not one: it says an error follows. The first
    error line that carries its own name or message is what a reader can locate
    the failure by, and the header is only used when the run printed nothing
    else.
    """
    header = None
    for stream in (stderr, stdout):
        if not stream:
            continue
        for line in _lines(stream):
            if not _ERROR_LINE.match(line):
                continue
            if _TRACEBACK_HEADER.match(line):
                header = header or line
                continue
            return redact(line)[:_MAX_LINE_CHARS]
    if header is not None:
        return redact(header)[:_MAX_LINE_CHARS]
    lines = _lines(stderr) or _lines(stdout)
    return redact(lines[0])[:_MAX_LINE_CHARS] if lines else None


def final_summary(stdout: str, stderr: str) -> str | None:
    """The last useful runner or error line of the run, bounded and redacted."""
    lines = _lines(stderr) + _lines(stdout)
    if not lines:
        return None
    return redact(lines[-1])[:_MAX_SUMMARY_CHARS]


# The line of a failed run that names what it expected and what it got. A
# runner's own failure heading ("FAIL: test_x") comes first in its output and
# says which test failed, not what the assertion compared.
_OBSERVED_DIFFERENCE = re.compile(
    r"^\s*(?:E\s+)?(?:[A-Za-z_][\w.]*)?(?:AssertionError|Assertion\s*(?:Error|failed)|assert\b)|"
    r"\bexpected\b.*\b(?:but|got|actual|received|to\s+(?:be|equal))\b|"
    r"\bExpected\b.*\bReceived\b|"
    r"[\"'`\w\)\]]\s(?:!=|==|!==|===)\s[\"'`\w\(\[]",
    re.IGNORECASE,
)


# Where an excerpt of a failed comparison ends: the next item of a report, a
# stack frame, or the end of the block that carried it.
_DIFFERENCE_END = re.compile(
    r"^\s*(?:(?:not )?ok\s|#|at\s|\.{3}\s*$|---\s*$|[-=]{3,}|\d+\)\s|Error:|FAIL:|PASS:|ERROR:)",
    re.IGNORECASE,
)
# Lines of a report that frame the excerpt rather than belong to it.
_DIFFERENCE_FRAME = re.compile(r"^\s*(?:code:|failureType:|type:|duration_ms:|stack:|\*\s*$)", re.IGNORECASE)
_MAX_DIFFERENCE_LINES = 6


def observed_difference(stdout: str, stderr: str) -> str | None:
    """What the run recorded about the comparison that failed, bounded and redacted.

    A runner prints the values it compared under the line that names the
    comparison, over as many lines as the values need. The excerpt therefore
    keeps that line and the lines that belong to it, up to a bound, and stops
    where the report's next item, a stack frame or the end of the block begins.
    Nothing is split into an ``expected`` and an ``actual`` the output does not
    label itself, and ``None`` means the run printed no such line: then nothing
    about a comparison was observed, and nothing is invented.
    """
    for stream in (stderr, stdout):
        lines = [line.rstrip() for line in stream.splitlines()]
        for position, line in enumerate(lines):
            if not line.strip() or not _OBSERVED_DIFFERENCE.search(line):
                continue
            excerpt = [line.strip()]
            for following in lines[position + 1 : position + 1 + _MAX_DIFFERENCE_LINES]:
                if _DIFFERENCE_END.match(following) or _DIFFERENCE_FRAME.match(following):
                    break
                if following.strip():
                    excerpt.append(following.strip())
            return redact("\n".join(excerpt))[:_MAX_SUMMARY_CHARS]
    return None


def runner_of(command: str) -> str | None:
    for name, pattern in _RUNNER_PATTERNS:
        if pattern.search(command):
            return name
    return None


# A test runner's own report of what it ran, as that runner prints it. These are
# report lines, not loose words: a command that starts a runner from its own
# program is recognized by what the runner itself printed, so its counts decide
# the run exactly as they do for a runner named on the command line.
_REPORTED_RUNNERS = (
    ("unittest", re.compile(r"^Ran\s+\d+\s+tests?\s+in\b|^NO TESTS RAN\b", re.MULTILINE)),
    ("pytest", re.compile(r"^=+\s*test session starts|^collected\s+\d+\s+items?\b|\bno tests ran\b", re.MULTILINE)),
    ("node-test", re.compile(r"^TAP version\b|^[#ℹ]\s*tests\s+\d+\b", re.MULTILINE)),
    # Jest's and Vitest's closing summaries, printed whichever script started them.
    ("jest", re.compile(r"^Tests:\s+\d+\s+(?:passed|failed|skipped|todo|total)\b", re.MULTILINE)),
    ("vitest", re.compile(r"^\s*Test Files\s{2,}\d+\s+(?:passed|failed|skipped)\b", re.MULTILINE)),
)


def reported_runner(stdout: str, stderr: str) -> str | None:
    """The runner a run's own output says it ran, for a command that names none."""
    combined = stdout + "\n" + stderr
    for name, pattern in _REPORTED_RUNNERS:
        if pattern.search(combined):
            return name
    return None


# A command whose whole program is written in the command itself: a heredoc fed
# to an interpreter, or inline code behind ``-c``/``-e``. What such a program
# checks can be read from the command, so a run of one that compares nothing is
# no evidence about the product.
_INLINE_PROGRAM = re.compile(
    r"<<-?\s*[\"']?[A-Za-z_]\w*|"
    r"(?:^|[\s;&|])(?:python[\d.]*|node|ruby|perl|bun|deno)\s+(?:-\w+\s+)*(?:-c|-e|--eval)(?:\s|=|$)"
)
# An inline program that ends itself when a comparison does not hold is an
# assertion program, whatever it is written with.
_INLINE_EXIT = re.compile(r"sys\.exit|SystemExit|process\.exit|os\._exit|\bexit\s*\(\s*[1-9]")
_INLINE_COMPARISON = re.compile(r"!=|==|!==|===|\bis not\b|\bnot in\b")


# A command that is one interpreter running a program given to it right here, on
# its command line or on its standard input. The program text is part of the
# registered command and the command's status is that program's status, so this
# module can read whether the program has anything to check at all. A shell is
# not one of these: in a shell script the last command decides the status, and an
# explicit constraint such as ``test -f`` is exactly that command.
_INLINE_COMMAND = re.compile(
    r"(?:\S*/)?(?P<interpreter>python[\d.]*|node|deno|bun|ruby|perl|php)"
    r"(?P<flags>(?:\s+-[A-Za-z]\w*)*)"
    r"(?:"
    # The program on standard input, as a here-document of this command.
    r"\s+(?:-\s*)?<<-?\s*(?P<quote>['\"]?)(?P<tag>\w+)(?P=quote)[^\n]*\n(?P<body>(?:.*\n)?)(?P=tag)"
    # The program as one argument of this command.
    r"|\s+-[ce]\s+(?P<text>'[^']*'|\"[^\"]*\"|[^\s;&|<>()]+)"
    r")",
    re.DOTALL,
)
_PYTHON_INTERPRETER = re.compile(r"\Apython[\d.]*\Z")
# The shell rewrites the program before the interpreter reads it: then the text
# in the command is not the program that ran, and nothing is read from it.
_SHELL_EXPANSION = re.compile(r"[$`]")
# Calls that end the program where they are, so what is written after them is
# not known to have run.
_ENDING_CALLS = frozenset({"exit", "_exit", "quit", "abort"})
_RAISED_EXIT = "SystemExit"
# The statements of a program that is read straight through: each of them runs
# and the next one follows. Anything else -- a condition, a loop, a handler, a
# definition -- decides for itself what runs after it.
_SEQUENTIAL_STATEMENTS = (ast.Import, ast.ImportFrom, ast.Assign, ast.AnnAssign, ast.AugAssign, ast.Expr)


def _inline_match(command: str) -> re.Match[str] | None:
    return _INLINE_COMMAND.fullmatch(command.strip())


def inline_program(command: str) -> bool:
    """Whether this command is one interpreter running a program given to it here."""
    return _inline_match(command) is not None


def inline_python(command: str) -> str | None:
    """The Python program this command hands to its interpreter, as it will read it.

    ``None`` when the command is not one Python interpreter running a program
    given to it here, when a flag of that interpreter turns ``assert`` off, or
    when the shell would have rewritten the text first: then what ran is not
    what is written, and this module reads nothing from it.
    """
    match = _inline_match(command)
    if match is None or not _PYTHON_INTERPRETER.match(match.group("interpreter")):
        return None
    if any("O" in flag for flag in (match.group("flags") or "").split()):
        return None
    if match.group("tag") is not None:
        body = match.group("body") or ""
        # A quoted here-document tag is what tells the shell to leave the body
        # alone; without one, only a body it has nothing to rewrite is read.
        return None if not match.group("quote") and _SHELL_EXPANSION.search(body) else body
    text = match.group("text") or ""
    if text.startswith("'") and text.endswith("'") and len(text) > 1:
        return text[1:-1]
    literal = text[1:-1] if text.startswith('"') and text.endswith('"') and len(text) > 1 else text
    return None if _SHELL_EXPANSION.search(literal) else literal


def _inline_program(command: str) -> bool:
    """Whether the program this command ran is written in the command itself.

    Either the whole command is one interpreter running a program given to it
    here, or one of the command's own steps carries such a program.
    """
    return inline_program(command) or _INLINE_PROGRAM.search(command) is not None


def _ends_the_program(value: object) -> bool:
    """Whether this expression leaves the program where it stands."""
    if not isinstance(value, ast.Call):
        return False
    name = value.func.attr if isinstance(value.func, ast.Attribute) else getattr(value.func, "id", "")
    return name in _ENDING_CALLS


def _raises_an_exit(value: object) -> bool:
    """Whether this is ``raise SystemExit(...)``, which ends the program as ``exit`` does."""
    return (
        isinstance(value, ast.Call)
        and (getattr(value.func, "id", "") or getattr(value.func, "attr", "")) == _RAISED_EXIT
    )


def _compares(node: ast.AST) -> bool:
    """Whether evaluating this expression compares something."""
    return any(isinstance(element, ast.Compare) for element in ast.walk(node))


def _status_from_a_comparison(value: ast.Call) -> bool:
    """Whether this ending call computes the status it ends with from a comparison."""
    return any(
        _compares(argument)
        for argument in (*value.args, *(word.value for word in value.keywords))
    )


def _leaves_the_program(body: list[ast.stmt]) -> bool:
    """Whether this branch ends the program where it is taken."""
    for statement in body:
        if isinstance(statement, ast.Raise):
            if _raises_an_exit(statement.exc):
                return True
        elif _ends_the_program(getattr(statement, "value", None)):
            return True
    return False


def _checks_at_top_level(program: str) -> bool:
    """Whether running this program through has to execute a check of its own.

    Read from the program, among the statements of the module and with nothing
    before them that decides whether they are reached: an ``assert``; a call
    that ends the program with the status of its own comparison
    (``sys.exit(0 if ... else 1)``); or a branch whose condition compares
    something and whose body ends the program, which is the same check written
    the other way round -- the condition is evaluated whatever it decides, and
    the exit status is its answer.

    The word in a comment, in a string the program prints, in a function nobody
    called or under a condition that only guards an assertion is not a check
    that executed, and a program this module cannot read is not one either.
    """
    try:
        module = ast.parse(program)
    except (SyntaxError, ValueError, RecursionError):
        return False
    for statement in module.body:
        if isinstance(statement, ast.Assert):
            return True
        if isinstance(statement, ast.Raise):
            # The status the program ends with is what this raise is given.
            return _raises_an_exit(statement.exc) and _status_from_a_comparison(statement.exc)
        if isinstance(statement, ast.If):
            # A condition is evaluated whatever it decides. When it compares
            # something and the branch it guards ends the program, the run's own
            # exit status is that comparison's answer, which is the check. A
            # branch that only holds an assertion is not: nothing in this run
            # says it was taken, so reading the program stops here.
            return _compares(statement.test) and (
                _leaves_the_program(statement.body) or _leaves_the_program(statement.orelse)
            )
        if not isinstance(statement, _SEQUENTIAL_STATEMENTS):
            return False
        value = getattr(statement, "value", None)
        if _ends_the_program(value):
            # The program ends here: either with the status of its own
            # comparison, or with nothing this module can read as a check.
            return _status_from_a_comparison(value)
    return False


def _exits_on_a_comparison(command: str) -> bool:
    """Whether this command's own text ends itself on a comparison it makes."""
    return _INLINE_EXIT.search(command) is not None and _INLINE_COMPARISON.search(command) is not None


def _has_inline_assertion(command: str) -> bool:
    text = command.casefold()
    if any(
        marker in text
        for marker in ("assert ", "assert(", "assert.", "self.assert", "expect(", "t.assert", "should ")
    ):
        return True
    # A program that exits non-zero when its own comparison fails asserts that
    # comparison, even though it never writes the word.
    return _exits_on_a_comparison(command)


# Calls that write what the program was given them. A program whose only act is
# one of these asked nothing of the tree under test, so its status says it
# reached its end and no more.
_OUTPUT_CALLS = frozenset(
    {"print", "write", "writelines", "flush", "pprint", "echo", "log", "info", "debug", "warning", "error"}
)


def _calls_the_subject(program: str) -> bool:
    """Whether this program asks something of the tree under test and would end non-zero if it raised.

    Read among the statements the program runs through, and only the call each
    of them makes: a call that is not writing output is the program asking for
    work to be done, and a run that ends with status zero is that call having
    returned. A program that only imports, assigns and prints asked for
    nothing; one that ends itself answers for its own status instead.
    """
    try:
        module = ast.parse(program)
    except (SyntaxError, ValueError, RecursionError):
        return False
    for statement in module.body:
        if not isinstance(statement, _SEQUENTIAL_STATEMENTS):
            return False
        value = getattr(statement, "value", None)
        if not isinstance(value, ast.Call):
            continue
        if _ends_the_program(value):
            return False
        name = value.func.attr if isinstance(value.func, ast.Attribute) else getattr(value.func, "id", "")
        if name not in _OUTPUT_CALLS:
            return True
    return False


def _does_nothing(statement: ast.stmt) -> bool:
    """Whether this statement is a body that was left empty: ``pass``, ``...``, a docstring."""
    if isinstance(statement, ast.Pass):
        return True
    return isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant)


def _inline_empty_tests(command: str) -> bool:
    """Whether this command carries a readable program whose every test is empty."""
    program = inline_python(command)
    return program is not None and _tests_are_empty(program)


def _tests_are_empty(program: str) -> bool:
    """Whether every test this program defines has an empty body.

    Read from the program the command carries: the functions and methods whose
    names say they are tests. A framework can report that it executed such a
    test and that it did not fail, and that report is true; a body that is
    ``pass`` measured nothing, so neither that count nor the exit status is
    evidence about the behaviour the check was registered for. ``False`` when
    the program defines no test of its own -- the report then stands as it is --
    and when any of its tests has a body that does something.
    """
    try:
        module = ast.parse(program)
    except (SyntaxError, ValueError, RecursionError):
        return False
    bodies = [
        node.body
        for node in ast.walk(module)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test")
    ]
    return bool(bodies) and all(all(_does_nothing(statement) for statement in body) for body in bodies)


# Where a shell leaves off one step of a command and begins the next. The step
# the shell returns the status of is the last one.
_COMMAND_STEP = re.compile(r"\n|;|&&|\|\||\|")
# A here-document body is text a step is given, not steps of its own.
_HEREDOC_BODY = re.compile(r"<<-?\s*(['\"]?)(?P<tag>\w+)\1[^\n]*\n.*?^(?P=tag)[ \t]*$", re.DOTALL | re.MULTILINE)
_QUOTES = "'\"`"
# A word of the step that gives the program its environment rather than naming it.
_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=")
# Programs that run the step the words after them name.
_WRAPPERS = frozenset({"env", "exec", "command", "time", "nice", "stdbuf", "builtin"})
# A command whose own exit status is the answer to something this module can
# name, although it runs no test framework: a predicate on the checkout, a
# comparison of files, a build or compile or static check of the tree under
# test, or a tool that has to start. The status of one of these is that verdict.
# They are read from the words the shell runs -- the program, and the
# sub-commands and flags that program needs -- and never from text a word
# merely carries: ``printf "gcc --version"`` runs no compiler, and its status
# says only that the text was written.
_CONSTRAINT_PROGRAMS = frozenset({"test", "[", "[["})
_COMPARISON_PROGRAMS = frozenset({"cmp", "diff", "grep", "egrep", "fgrep", "rg"})
_BUILD_PROGRAMS = frozenset(
    {
        "make", "ninja", "cmake", "gcc", "g++", "cc", "c++", "clang", "clang++", "rustc", "javac",
        "tsc", "mypy", "pyright", "ruff", "flake8", "pylint", "eslint", "gradle", "mvn",
    }
)
_BUILD_SUBCOMMANDS = {
    "go": frozenset({"build", "vet"}),
    "cargo": frozenset({"build", "check", "clippy"}),
    "dotnet": frozenset({"build"}),
    "swift": frozenset({"build"}),
}
_PACKAGE_RUNNERS = frozenset({"npm", "pnpm", "yarn", "bun"})
_PACKAGE_SCRIPTS = frozenset({"build", "lint", "typecheck", "compile"})
_PYTHON_BUILD_MODULES = frozenset({"py_compile", "compileall"})
_GIT_CONSTRAINTS = {"diff": "--exit-code", "ls-files": "--error-unmatch"}
_IDENTITY_FLAGS = frozenset({"--version", "--help", "-V"})


def _quoting(text: str) -> list[str]:
    """The quoting each character of a command is under, ``""`` for a word the shell runs.

    A command substitution is its own lexical context: the quotes inside it
    open and close there, and the quoting around it resumes at its closing
    parenthesis. So the text a word carries -- a quoted argument, a program
    given to an interpreter inside ``$( )`` -- is told apart from the words of
    the command itself.
    """
    contexts: list[str] = []
    stack: list[str] = []
    index = 0
    while index < len(text):
        character = text[index]
        top = stack[-1] if stack else ""
        if top == "'":
            contexts.append(top)
            if character == "'":
                stack.pop()
        elif top == '"' and character not in ('"', "$"):
            contexts.append(top)
        elif character == "$" and text[index + 1 : index + 2] == "(":
            contexts.extend([top or "(", "("])
            stack.append("(")
            index += 2
            continue
        elif character in _QUOTES:
            contexts.append(top or character)
            stack.pop() if top == character else stack.append(character)
        elif top == "(":
            contexts.append(top)
            if character == ")":
                stack.pop()
            elif character == "(":
                stack.append("(")
        else:
            contexts.append(top)
        index += 1
    return contexts


def _last_step(command: str) -> str:
    """The step of this command whose exit status the shell returns.

    A separator inside quotes, inside a command substitution or inside a
    here-document body belongs to the text around it, not to this command's own
    steps.
    """
    text = _HEREDOC_BODY.sub(lambda found: "<" * (found.end() - found.start()), command.strip())
    masked = "".join(
        character if context == "" else "x" for character, context in zip(text, _quoting(text))
    )
    separators = list(_COMMAND_STEP.finditer(masked))
    return text[separators[-1].end() :].strip() if separators else text.strip()


def _step_words(step: str) -> list[str]:
    """The words of one step that the shell reads as the command, quoted text left out."""
    words: list[str] = []
    current = ""
    for character, context in zip(step, _quoting(step)):
        if context != "" or character.isspace() or character in "()<>":
            if current:
                words.append(current)
                current = ""
            continue
        current += character
    if current:
        words.append(current)
    return words


def checked_operation(command: str) -> str | None:
    """What this command's own exit status is a verdict about, when it names one.

    Read from the words of the step whose status the shell returns: an explicit
    constraint, a comparison, a build, or a tool asked for nothing but its own
    identity. ``None`` for a command that only runs a program this module
    cannot read, or that only writes text -- its status then says the program
    ended, and nothing more.
    """
    words = _step_words(_last_step(command))
    while words and (_ASSIGNMENT.match(words[0]) or words[0].rsplit("/", 1)[-1] in _WRAPPERS):
        words = words[1:]
    if not words:
        return None
    program, rest = words[0].rsplit("/", 1)[-1], words[1:]
    named = [word for word in rest if not word.startswith("-")]
    if program in _CONSTRAINT_PROGRAMS:
        return "constraint"
    if program in _COMPARISON_PROGRAMS:
        return "comparison"
    if program == "git" and named and _GIT_CONSTRAINTS.get(named[0]) in rest:
        return "constraint"
    if program in _BUILD_PROGRAMS:
        return "build"
    if named and named[0] in _BUILD_SUBCOMMANDS.get(program, ()):
        return "build"
    if program in _PACKAGE_RUNNERS and named:
        script = named[1] if named[0] == "run" and len(named) > 1 else named[0]
        if script in _PACKAGE_SCRIPTS:
            return "build"
    if _PYTHON_INTERPRETER.match(program) and "-m" in rest:
        module = rest[rest.index("-m") + 1 :]
        if module and module[0] in _PYTHON_BUILD_MODULES:
            return "build"
    if program == "node" and "--check" in rest:
        return "build"
    if any(word in _IDENTITY_FLAGS for word in rest):
        return "tool_start"
    return None


def _has_executable_assertion(command: str) -> bool:
    """Whether this command carries a check that its own run has to execute.

    A Python program given to its interpreter here is read as the program it is,
    and only the program answers for it. One this module cannot read -- another
    runtime's program, an interpreter whose ``assert`` is turned off, text the
    shell rewrites first -- carries a check only where its own exit status is a
    comparison it computes; the word in its text is not one. Any other command
    keeps the account its own text gives, which is all this module has for it.
    """
    if not inline_program(command):
        return _has_inline_assertion(command)
    program = inline_python(command)
    if program is not None:
        return _checks_at_top_level(program)
    return _exits_on_a_comparison(command)


def _new_evidence(name: str) -> dict[str, Any]:
    return {
        "runner": name,
        "framework_started": False,
        "collection": "not_reported",
        "tests_reported": None,
        "tests_executed": None,
        "tests_passed": None,
        "tests_failed": None,
        "tests_skipped": None,
        "empty": False,
    }


def _set_counts(evidence: dict[str, Any], reported: int, passed: int, failed: int, skipped: int) -> None:
    """Record native counts and whether any executed test could have asserted.

    ``reported`` is what the runner counted, which includes the tests it
    skipped.  A skipped test ran nothing, so it is never counted as executed:
    ``tests_executed`` is what the runner reported less what it skipped, and
    the reported total is kept separately.
    """
    evidence.update(
        tests_reported=reported,
        tests_executed=max(0, reported - skipped),
        tests_passed=passed,
        tests_failed=failed,
        tests_skipped=skipped,
        # A run in which every test skipped (or only errored before its
        # assertion) executed no assertion.  It is not an empty collection;
        # it is an execution without an assertion result.
        empty=reported - skipped <= 0 or passed + failed == 0,
    )


def _runner_evidence(name: str, stdout: str, stderr: str) -> dict[str, Any]:
    """Counts and stages a recognized runner explicitly reports.

    Only the runner's own summary counts and collection lines are read.  A
    word such as ``FAILED`` or ``skip`` in an error line is not a test event.
    """
    combined = stdout + "\n" + stderr
    if name == "npm-test" and _NODE_TAP.search(combined) is None and not _NODE_TESTS.search(combined):
        # A package script is whatever runner the project configured. When the
        # run printed Jest's or Vitest's own summary, those counts are its report.
        reported = reported_runner(stdout, stderr)
        if reported in ("jest", "vitest"):
            name = reported
    evidence = _new_evidence(name)
    if name == "pytest":
        collected = _PYTEST_COLLECTED.search(combined)
        collection_failed = _PYTEST_COLLECTION_ERROR.search(combined) is not None
        evidence["framework_started"] = bool(
            collection_failed
            or collected is not None
            or re.search(r"test session starts|^collected\b", combined, re.MULTILINE)
            or _PYTEST_COUNT.search(combined)
        )
        if collected is not None:
            count = int(collected.group(1) or collected.group(2))
            evidence["collection_count"] = count
            evidence["collection"] = "completed"
            if count == 0:
                evidence.update(tests_executed=0, empty=True)
        if collection_failed:
            # pytest may print "1 error during collection" and a "Ran"-like
            # count.  Nothing was collected, so no test assertion ran.
            evidence.update(collection="failed", tests_executed=0, empty=True)
            return evidence
        passed = failed = errors = skipped = 0
        seen = False
        for count, label in _PYTEST_COUNT.findall(combined):
            seen = True
            if label in ("passed", "xpassed"):
                passed += int(count)
            elif label in ("failed", "xfailed"):
                failed += int(count)
            elif label in ("error", "errors"):
                errors += int(count)
            elif label == "skipped":
                skipped += int(count)
        if seen:
            _set_counts(evidence, passed + failed + errors + skipped, passed, failed, skipped)
            if errors:
                evidence["test_error"] = True
            if failed:
                evidence["test_failed"] = True
        if evidence["tests_executed"] or _PYTEST_NO_TESTS.search(combined):
            evidence["collection"] = "completed"
        if evidence["tests_executed"] in (0, None) and _PYTEST_NO_TESTS.search(combined):
            evidence.update(tests_executed=0, empty=True)
        if evidence["tests_executed"] == 0:
            evidence["empty"] = True
    elif name == "unittest":
        ran = _UNITTEST_RAN.search(combined)
        loader_error = _UNITTEST_LOADER_ERROR.search(combined) is not None
        evidence["framework_started"] = bool(
            ran is not None or loader_error or "unittest" in combined
            or _UNITTEST_OK.search(combined) or _UNITTEST_FAILED.search(combined)
        )
        if loader_error:
            # unittest.loader._FailedTest is a placeholder for a module that
            # never imported.  Its "Ran 1 test" is not an executed test.
            evidence.update(
                collection="failed",
                tests_executed=0,
                tests_passed=0,
                tests_failed=0,
                tests_skipped=0,
                empty=True,
                loader_error=True,
            )
            return evidence
        if ran is not None:
            evidence["collection"] = "completed"
            executed = int(ran.group(1))
            evidence["collection_count"] = executed
        else:
            executed = 0
        failures = errors = skipped = 0
        summary = _UNITTEST_FAILURES.search(combined)
        if summary is not None:
            for key, value in re.findall(r"(failures|errors|skipped)=(\d+)", summary.group(1)):
                if key == "failures":
                    failures = int(value)
                elif key == "errors":
                    errors = int(value)
                else:
                    skipped = int(value)
        if not skipped:
            # A run that skipped everything ends in "OK (skipped=N)"; those
            # tests were reported, and none of them executed.
            reported = _UNITTEST_SKIPPED.search(combined)
            skipped = int(reported.group(1)) if reported is not None else 0
        if ran is not None:
            passed = max(0, executed - failures - errors - skipped)
            _set_counts(evidence, executed, passed, failures, skipped)
            if failures:
                evidence["test_failed"] = True
            if errors:
                evidence["test_error"] = True
            if skipped == executed and executed:
                evidence["empty"] = True
    elif name in ("node-test", "npm-test"):
        tap = _NODE_TAP.search(combined) is not None
        counts = {key: int(value) for key, value in _NODE_TESTS.findall(combined)}
        evidence["framework_started"] = tap or bool(counts)
        if counts:
            evidence["collection"] = "completed"
            tests = counts.get("tests", counts.get("pass", 0) + counts.get("fail", 0))
            _set_counts(
                evidence,
                tests,
                counts.get("pass", 0),
                counts.get("fail", 0),
                counts.get("skipped", 0),
            )
            evidence["test_failed"] = bool(counts.get("fail"))
            if counts.get("fail") and _NODE_HOOK_FAILED.search(combined) is not None:
                # The runner counts a test whose fixture never ran as failed.
                # Its own report says the hook failed, and nothing in it says an
                # assertion ran: what failed is the fixture, not the product.
                evidence["hook_error"] = True
                if _NODE_ASSERTION.search(combined) is None:
                    evidence["test_failed"] = False
        elif tap:
            # A TAP stream without its closing counts reached the framework,
            # but says nothing about a test result.
            evidence["collection"] = "not_reported"
    elif name in ("jest", "vitest"):
        suite_failed = _JEST_SUITE_FAILED.search(combined) is not None
        # Every summary either runner printed counts: a script may run several
        # suites, and one that failed is not hidden by one that passed.
        summaries = []
        for match in _JEST_TOTAL.finditer(combined):
            counts = {label: int(count) for count, label in _JEST_COUNT.findall(match.group(1))}
            summaries.append((counts.get("total", 0), counts))
        for match in _VITEST_TOTAL.finditer(combined):
            counts = {label: int(count) for count, label in re.findall(r"(\d+)\s+(\w+)", match.group(1))}
            summaries.append((int(match.group(2)), counts))
        total = summaries or None
        no_tests = _JEST_NO_TESTS.search(combined) is not None
        evidence["framework_started"] = bool(suite_failed or total is not None or no_tests)
        if suite_failed:
            evidence.update(collection="failed", tests_executed=0, empty=True, suite_error=True)
            return evidence
        if total is not None:
            evidence["collection"] = "completed"
            executed = sum(row[0] for row in summaries)
            passed = sum(row[1].get("passed", 0) for row in summaries)
            failed = sum(row[1].get("failed", 0) for row in summaries)
            skipped = sum(row[1].get("skipped", 0) + row[1].get("todo", 0) for row in summaries)
            _set_counts(evidence, executed, passed, failed, skipped)
            evidence["test_failed"] = bool(failed)
        passing = re.search(r"(\d+)\s+passing", combined)
        failing = re.search(r"(\d+)\s+failing", combined)
        if passing is not None or failing is not None:
            passed = int(passing.group(1)) if passing else 0
            failed = int(failing.group(1)) if failing else 0
            evidence["framework_started"] = True
            evidence["collection"] = "completed"
            _set_counts(evidence, passed + failed, passed, failed, 0)
            evidence["test_failed"] = bool(failed)
        if no_tests:
            evidence.update(collection="completed", tests_executed=0, empty=True)
    elif name == "mocha":
        passing = re.search(r"(\d+)\s+passing", combined)
        failing = re.search(r"(\d+)\s+failing", combined)
        evidence["framework_started"] = passing is not None or "mocha" in combined.casefold()
        if passing is not None or failing is not None:
            passed = int(passing.group(1)) if passing else 0
            failed = int(failing.group(1)) if failing else 0
            evidence["collection"] = "completed"
            _set_counts(evidence, passed + failed, passed, failed, 0)
            evidence["test_failed"] = bool(failed)
    elif name == "go-test":
        evidence["framework_started"] = _GO_OK.search(combined) is not None or _GO_FAIL.search(combined) is not None
        if _GO_NO_TESTS.search(combined):
            evidence.update(collection="completed", tests_executed=0, empty=True)
        elif evidence["framework_started"]:
            evidence["collection"] = "completed"
            evidence["test_failed"] = _GO_FAIL.search(combined) is not None
    elif name == "cargo-test":
        running = _CARGO_RUNNING.search(combined)
        result = _CARGO_RESULT.search(combined)
        evidence["framework_started"] = running is not None or result is not None
        if running is not None:
            evidence["collection"] = "completed"
            _set_counts(evidence, int(running.group(1)), 0, 0, 0)
        if result is not None:
            passed, failed, skipped = int(result.group(2)), int(result.group(3)), int(result.group(4))
            evidence["collection"] = "completed"
            _set_counts(evidence, passed + failed + skipped, passed, failed, skipped)
            evidence["test_failed"] = result.group(1).casefold() == "failed"
    return evidence


def _measured(record: dict[str, Any], command: str) -> bool | None:
    """Whether this run shows the check measured a behaviour of the tree under test.

    Not the same question as whether the command succeeded, and not the same as
    whether a framework reported a pass.  An assertion this run executed, a
    runner's report of tests it executed, a command whose own status is a
    verdict this module can name, and a program that asked the tree under test
    to do something are evidence that something was measured.  A program this
    module could read and found none of that in, a framework that reported only
    tests it skipped or left empty, and a program this module cannot read at
    all measured nothing that can be pointed at.  ``None`` where no command was
    recorded: there is then nothing to read, and the row's own status is all a
    caller has.
    """
    if record.get("prerequisite") or record.get("stage") == "none":
        # The command did not start, so nothing of it measured anything,
        # whatever its own words would otherwise be a verdict about.
        return False
    if record.get("assertion_executed") or record.get("checked_operation") or record.get("targeted_call"):
        return True
    if record.get("runner"):
        return bool(record.get("test_evidence")) and not record.get("empty")
    return None if not command.strip() else False


def evidence(
    row: dict[str, Any] | None,
    command: str,
) -> dict[str, Any]:
    """A bounded, redacted account of one executed check row.

    The row is what the host check runner recorded.  ``None`` is a check that did
    not get a run.  A row carrying a prerequisite witness is a command that did
    not start; an exit status alone never says a test or an assertion ran.

    The record keeps apart the three facts a reader of one check needs: that the
    command ran and with which status (``shell_started``, ``exit_code``), that a
    framework reported on tests (``runner``, the counts, ``test_evidence``), and
    that this check measured a behaviour at all (``verification_observed``).
    """
    record = _read_evidence(row, command)
    record["verification_observed"] = _measured(record, command)
    return record


def _read_evidence(row: dict[str, Any] | None, command: str) -> dict[str, Any]:
    """The observed facts of one check row, before the measurement question."""
    if row is None:
        return {
            "schema": SCHEMA,
            "present": False,
            "stage": "none",
            "shell_started": False,
            "process_started": False,
            "framework_started": None,
            "collection": "not_run",
            "tests_executed": None,
            "assertion_executed": None,
            "test_evidence": False,
            "empty": False,
            "exit_code": None,
            "first_cause": None,
            "final_summary": None,
            "checked_operation": None,
            "observed_difference": None,
            "assertion_detail": None,
        }
    stdout = row.get("stdout_tail") if isinstance(row.get("stdout_tail"), str) else ""
    stderr = row.get("stderr_tail") if isinstance(row.get("stderr_tail"), str) else ""
    code = row.get("exit_code")
    witness = row.get("method_prerequisite") if isinstance(row.get("method_prerequisite"), dict) else None
    dependency = row.get("dependency_prerequisite") if isinstance(row.get("dependency_prerequisite"), dict) else None
    # The command names its runner, or the run's own output does: a runner a
    # program started reports its counts the same way, and those counts are what
    # say whether anything was executed.
    named = runner_of(command)
    runner = named or reported_runner(stdout, stderr)
    result: dict[str, Any] = {
        "schema": SCHEMA,
        "present": True,
        "stage": "unknown",
        "shell_started": type(code) is int and not isinstance(code, bool),
        "process_started": None,
        "framework_started": None,
        "collection": "not_reported",
        "tests_executed": None,
        "assertion_executed": None,
        "test_evidence": False,
        "empty": False,
        "exit_code": code if type(code) is int and not isinstance(code, bool) else None,
        "first_cause": first_cause(stdout, stderr),
        "final_summary": final_summary(stdout, stderr),
        # What the command's own status is a verdict about, when it names one.
        "checked_operation": checked_operation(command),
        "observed_difference": observed_difference(stdout, stderr),
        # The same line under the name a reader of one check's facts looks
        # for; nothing is split into an expected and an actual value that
        # the output does not label itself.
        "assertion_detail": observed_difference(stdout, stderr),
    }
    if witness is not None or dependency is not None:
        result.update(
            stage="none",
            process_started=False,
            framework_started=False,
            collection="not_run",
            assertion_executed=False,
        )
        result["prerequisite"] = "method" if witness is not None else "environment"
        return result
    if runner is not None:
        counts = _runner_evidence(runner, stdout, stderr)
        result.update(
            framework_started=bool(counts.get("framework_started")),
            collection=str(counts.get("collection")),
            tests_reported=counts.get("tests_reported"),
            tests_executed=counts.get("tests_executed"),
            tests_passed=counts.get("tests_passed"),
            tests_failed=counts.get("tests_failed"),
            tests_skipped=counts.get("tests_skipped"),
            **({"collection_count": counts["collection_count"]} if "collection_count" in counts else {}),
        )
        result["runner"] = runner
        result["runner_named_by"] = "command" if named else "output"
        for flag in ("loader_error", "test_error", "test_failed", "suite_error", "hook_error"):
            if flag in counts:
                result[flag] = bool(counts[flag])
        # A runner that reported tests reached its tests stage, including when
        # every one of them skipped; ``empty`` is what says no assertion ran.
        result["test_evidence"] = bool(
            counts.get("tests_reported")
            or counts.get("tests_executed")
            or counts.get("tests_passed")
            or counts.get("tests_failed")
        )
        result["empty"] = bool(counts.get("empty"))
        if (
            named is None
            and not counts.get("test_failed")
            and not counts.get("test_error")
            and _inline_empty_tests(command)
        ):
            # No runner was named on the command line, so the tests the
            # framework reported are the ones the program this command carries
            # defines -- and their bodies are empty. The framework executed them
            # and they measured nothing, so this run is an execution without an
            # assertion result, exactly like one that skipped them.
            result["empty"] = True
        result["assertion_executed"] = (
            bool(counts.get("test_failed")) if result["test_evidence"] and not result["empty"] else False
        )
        if counts.get("collection") == "failed":
            result["stage"] = "collection"
            result["assertion_executed"] = False
        elif result["test_evidence"]:
            # An all-skipped run reached the tests but executed no assertion.
            result["stage"] = "assertions" if counts.get("test_failed") else "tests"
        elif counts.get("framework_started"):
            result["stage"] = "framework"
        elif result["shell_started"]:
            result["stage"] = "shell"
        result["process_started"] = result["stage"] not in ("none", "shell") or result["framework_started"]
        if named is None and result["empty"] and _STARTUP_EVIDENCE.search(stderr + "\n" + stdout):
            # No runner was named on the command line, so the program this
            # command carries is the check itself. The framework it started
            # reports that nothing executed an assertion, and the run names a
            # cause that stopped it: the program did not reach what it was
            # written to assert. A runner the command named is a different case
            # -- that is the project's own test entry, and a fault before its
            # tests is what the baseline comparison answers for.
            result["startup_evidence"] = True
        return result
    startup = _STARTUP_EVIDENCE.search(stderr + "\n" + stdout)
    assertion = _ASSERTION_EVIDENCE.search(stderr + "\n" + stdout)
    if startup is None and result["checked_operation"] in ("constraint", "comparison") and code in (0, 1):
        # The shell ran a comparison of its own and returned its verdict: zero
        # is the condition holding, one is the condition not holding. Any other
        # status is that program failing to make the comparison at all, which is
        # no assertion result and is left to the branches below. Such a command
        # prints its operands only if it was written to; nothing is invented
        # here, so what is recorded is the verdict and that none were shown.
        result["stage"] = "assertions"
        result["process_started"] = result["shell_started"]
        result["assertion_executed"] = True
        result["test_evidence"] = True
        result["collection"] = "not_applicable"
        if code == 1:
            stated = "the registered comparison of this check returned 1: the condition does not hold"
            if not stdout.strip() and not stderr.strip():
                stated += " (the command printed no operands)"
            for field in ("first_cause", "observed_difference", "assertion_detail"):
                result[field] = result[field] or stated
        return result
    if startup is None and assertion is None and _inline_program(command) and not _has_executable_assertion(command):
        program = inline_python(command)
        if program is not None and _calls_the_subject(program):
            # No assertion, and not nothing either: the program asks the tree
            # under test to do something, and a status of zero is that call
            # having returned. What it measured is that much and no more, so
            # the stage stays the shell's and no assertion result is recorded.
            result["stage"] = "shell"
            result["process_started"] = result["shell_started"]
            result["assertion_executed"] = False
            result["targeted_call"] = True
            return result
        # The whole program is in the command, and it checks nothing its own run
        # had to execute: it imports, prints or writes, and no runner reported a
        # test. Such a run measured no behavior, whatever it exits with, so it is
        # an execution without an assertion result rather than a pass.
        result.update(
            stage="shell",
            collection="not_applicable",
            assertion_executed=False,
            test_evidence=False,
            empty=True,
        )
        result["inline_without_assertion"] = True
        # Output of the program itself is the only evidence here that it started.
        result["process_started"] = True if (stdout.strip() or stderr.strip()) else None
        return result
    if startup is None and _has_executable_assertion(command):
        # The command is an assertion program and this run shows nothing that
        # stopped it before its assertion. What the run itself printed decides:
        # a program that never imported what it needs asserted nothing, however
        # the command is written.
        result["stage"] = "assertions"
        result["process_started"] = result["shell_started"]
        result["assertion_executed"] = assertion is not None or result["exit_code"] == 0
        result["test_evidence"] = True
        result["collection"] = "not_applicable"
        return result
    if startup is not None:
        result["stage"] = "collection" if result["shell_started"] else "shell"
        result["collection"] = "failed"
        result["process_started"] = result["shell_started"]
        result["assertion_executed"] = False
        result["startup_evidence"] = True
        return result
    if assertion is not None:
        result["stage"] = "assertions"
        result["process_started"] = result["shell_started"]
        result["assertion_executed"] = True
        result["test_evidence"] = True
        result["collection"] = "not_applicable"
        return result
    if result["shell_started"]:
        # The shell started; the command's own program may or may not have.
        result["stage"] = "shell"
        result["process_started"] = None
    return result


def result_for(row: dict[str, Any], parked: dict[str, Any]) -> str:
    """``passed``, ``failed``, ``environment``, ``unknown`` or ``not_run`` for one run.

    A zero status with no executed assertion is not a pass, and a non-zero
    status with no assertion (a collection failure, a loader placeholder, a
    runner reporting only errors) is not an assertion failure.  Neither is
    attributed to the product; both are ``unknown``.

    A zero status is a pass only where this run shows the check measured
    something: an assertion it executed, a framework's report of tests it
    executed, or a verdict the command's own words name (a constraint, a build,
    a tool that has to start).  A command that only ran a program this module
    cannot read, or one it read and found no check in, ended without measuring
    the behaviour it was registered for, and that is ``unknown``.
    """
    if parked.get("prerequisite") in ("method", "environment"):
        return "environment"
    if not parked.get("present"):
        return "not_run"
    code = parked.get("exit_code")
    if code is None:
        return "environment" if row.get("status") == "failed" else "unknown"
    if code == 0:
        if parked.get("runner") and parked.get("tests_failed"):
            # The runner's own report names failed tests: a zero status from the
            # script around it does not make them pass.
            return "failed" if parked.get("test_evidence") and not parked.get("empty") else "unknown"
        if parked.get("empty"):
            return "unknown"
        if parked.get("runner") and not parked.get("test_evidence"):
            return "unknown"
        return "passed" if parked.get("verification_observed") is True else "unknown"
    if row.get("status") == "passed":
        # A runner that exited non-zero cannot have passed.
        return "unknown"
    if parked.get("runner"):
        if parked.get("empty") or not parked.get("test_evidence"):
            # Nothing executed an assertion. When the run also named a cause
            # that stopped the program this command carries, that program ended
            # before what it was written to assert, which is the startup rule
            # below; otherwise no assertion result is evidence about anything.
            return "failed" if parked.get("startup_evidence") else "unknown"
        if not parked.get("assertion_executed"):
            # The runner executed tests but reported an error before an
            # assertion, so no assertion result is evidence about the product.
            return "unknown"
        return "failed"
    if parked.get("stage") == "assertions" and parked.get("test_evidence") and parked.get("assertion_executed"):
        return "failed"
    if parked.get("startup_evidence") and not parked.get("runner"):
        # The command's own program started and ended before anything it was
        # written to assert, and no prerequisite witness says the environment
        # was at fault: what it ran is this candidate's tree -- a file it was to
        # deliver and did not, or one its own code cannot load. A missing
        # project dependency is a different row: the shared runner entry
        # records that as a prerequisite, and this function answered
        # ``environment`` for it above.
        return "failed"
    return "unknown"
