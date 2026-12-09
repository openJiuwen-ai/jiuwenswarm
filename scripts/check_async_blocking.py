#!/usr/bin/env python3
"""Fail new sync-IO calls inside async functions on the AgentServer hot path.

Why this exists
---------------
Ruff's flake8-async rules cover ``open`` (ASYNC230), sync HTTP (ASYNC210),
sync subprocess (ASYNC221) and ``time.sleep`` (ASYNC251), but not
``Path.read_text`` / ``Path.write_text`` / ``gzip``.  This script runs ruff for
the covered calls on the hot path, then an AST pass for the gaps and for the
baseline ratchet outside the hot path.

Policy
------
* A blocking call directly inside ``async def`` fails.
* Calls inside a plain ``def`` are allowed (sync code is not on the loop).
* Calls inside ``asyncio.to_thread(...)`` / ``run_in_executor(...)`` /
  ``executor.submit(...)`` lambdas or callable references are allowed.
* Existing calls are grandfathered through ``config/async_blocking_baseline.json``
  (keyed by file + function + call, with a count and a reason); new occurrences
  beyond the baseline fail.
* A local exemption must be explicit and explain why:
  ``# sync-io-exempt reason=<why>``.  A marker without a reason fails.
* Ruff and the AST pass share the same exemption and baseline handling:
  ruff runs with ``--ignore-noqa --output-format json`` and its violations are
  merged into the same ratchet.

Usage
-----
    python scripts/check_async_blocking.py
    python scripts/check_async_blocking.py --no-ruff --no-baseline \
        tests/fixtures/async_blocking/failing_sample.py
    python scripts/check_async_blocking.py --write-baseline
"""

from __future__ import annotations

import argparse
import ast
import json
import logging
import re
import subprocess
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
HOT_PATHS = (
    "jiuwenswarm/server/handlers",
    "jiuwenswarm/server/transports",
    "jiuwenswarm/server/runtime",
    "jiuwenswarm/server/agent_ws_server.py",
)
BASELINE_PATHS = HOT_PATHS + (
    "jiuwenswarm/agents/harness",
    "jiuwenswarm/gateway",
)
RUFF_SELECT = "ASYNC210,ASYNC221,ASYNC230,ASYNC251"
DEFAULT_BASELINE = REPO_ROOT / "config/async_blocking_baseline.json"
SUBPROCESS_BLOCKING = frozenset({"run", "call", "check_call", "check_output", "Popen"})
PATH_METHODS = frozenset(
    {"open", "read_text", "read_bytes", "write_text", "write_bytes"}
)
EXEMPT_RE = re.compile(r"#\s*sync-io-exempt\b(.*)$", re.IGNORECASE | re.MULTILINE)

logger = logging.getLogger("async_blocking_gate")


class GateError(RuntimeError):
    """Fatal gate input or execution error, converted to exit code 2."""

    # pylint: disable=too-few-public-methods


@dataclass(frozen=True)
class Violation:
    """One blocking call found in an async function."""

    # pylint: disable=too-few-public-methods

    file: str
    line: int
    function: str
    call: str
    snippet: str

    @property
    def key(self) -> tuple[str, str, str]:
        """Baseline key: file + enclosing function + call name."""
        return (self.file, self.function, self.call)


@dataclass
class GateResult:
    """Outcome of applying exemptions and the baseline."""

    # pylint: disable=too-few-public-methods

    new: list[Violation]
    exemptions: list[tuple[str, int, str, str]]
    missing: list[tuple[str, int, str]]
    remaining: dict[tuple[str, str, str], int]
    baseline_counts: dict[tuple[str, str, str], int]
    baseline_reasons: dict[tuple[str, str, str], str]

    @property
    def baseline_allowed(self) -> int:
        """Number of baseline slots consumed by this run."""
        return sum(self.baseline_counts.values()) - sum(self.remaining.values())


def _rel(path: Path) -> str:
    """Return a repo-relative POSIX path when possible."""
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def _configure_logging() -> None:
    """Emit gate messages to stdout in the plain format CI expects."""
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if logger.handlers:
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)


def _collect_files(paths: list[str]) -> list[Path]:
    """Expand files/dirs, failing closed on invalid inputs or an empty scan."""
    files: list[Path] = []
    invalid: list[str] = []
    for raw in paths:
        path = Path(raw) if Path(raw).is_absolute() else REPO_ROOT / raw
        if path.is_file() and path.suffix == ".py":
            files.append(path)
        elif path.is_dir():
            files.extend(
                item
                for item in sorted(path.rglob("*.py"))
                if "__pycache__" not in item.parts
            )
        else:
            invalid.append(raw)
    if invalid:
        raise GateError(f"invalid scan path(s): {', '.join(invalid)}")
    if not files:
        raise GateError(f"no Python files matched: {', '.join(paths)}")
    return files


def _is_under(raw: str, roots: tuple[str, ...]) -> bool:
    """True when a file/dir path is inside one of the hot-path roots."""
    path = Path(raw) if Path(raw).is_absolute() else REPO_ROOT / raw
    rel = _rel(path)
    return any(rel == root or rel.startswith(root + "/") for root in roots)


def _import_aliases(tree: ast.AST) -> dict[str, str]:
    """Map local import names to their fully qualified targets."""
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for name in node.names:
                if name.asname:
                    aliases[name.asname] = name.name
                else:
                    root = name.name.split(".", 1)[0]
                    aliases[root] = root
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            for name in node.names:
                if name.name == "*":
                    continue
                local = name.asname or name.name
                aliases[local] = f"{module}.{name.name}" if module else name.name
    return aliases


def _dotted_name(node: ast.AST) -> str | None:
    """Return a dotted name when the expression is a name/attribute chain."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def _resolve_dotted(dotted: str, aliases: dict[str, str]) -> str:
    """Resolve the first segment of a dotted name through the import aliases."""
    parts = dotted.split(".")
    parts[0] = aliases.get(parts[0], parts[0])
    return ".".join(parts)


def _call_target(func: ast.AST, aliases: dict[str, str]) -> str | None:
    """Resolve the called name; keep a synthetic base for arbitrary receivers."""
    if isinstance(func, ast.Name):
        return aliases.get(func.id, func.id)
    if isinstance(func, ast.Attribute):
        base = _dotted_name(func.value)
        if base is not None:
            return f"{_resolve_dotted(base, aliases)}.{func.attr}"
        # A chained receiver such as asyncio.get_running_loop().run_in_executor
        # has no dotted name. Keep a prefix so suffix-based offload detection
        # still recognizes run_in_executor/submit.
        return f"<expr>.{func.attr}"
    return None


def _classify(target: str | None) -> str | None:
    """Map a resolved call target to the gate's display name."""
    if not target:
        return None
    if target in {"open", "builtins.open", "io.open"}:
        return "open"
    attr = target.rsplit(".", 1)[-1]
    if target in {"os.open", "time.sleep"} or target.startswith(("gzip.", "requests.")):
        return target
    if target.startswith("subprocess.") and attr in SUBPROCESS_BLOCKING:
        return target
    if attr == "open" and target.startswith(("tarfile.", "zipfile.")):
        # zipfile member access is in-memory; it does not touch the filesystem.
        return None if target.startswith("zipfile.") else target
    return f"Path.{attr}" if attr in PATH_METHODS else None


def _is_executor_submit(target: str | None) -> bool:
    """True when a .submit receiver looks like a thread/process pool."""
    if not target or not target.endswith(".submit"):
        return False
    receiver = target[: -len(".submit")]
    leaf = receiver.rsplit(".", 1)[-1].lower()
    return any(hint in leaf for hint in ("executor", "pool"))


def _is_offload(target: str | None) -> bool:
    """True for helpers that move the callable off the event loop."""
    if not target:
        return False
    if target == "asyncio.to_thread" or target.endswith(".run_in_executor"):
        return True
    return _is_executor_submit(target)


def _exemption_reason(line: str) -> tuple[bool, str]:
    """Return (has marker, reason). A marker without a reason is an error."""
    match = EXEMPT_RE.search(line)
    if not match:
        return False, ""
    rest = match.group(1).strip()
    if rest.startswith(":"):
        rest = rest[1:].strip()
    if rest.lower().startswith("reason="):
        prefix_len = len("reason=")
        rest = rest[prefix_len:].strip()
    return True, rest


class _Checker(ast.NodeVisitor):  # pylint: disable=too-many-instance-attributes
    """Collect blocking calls that are directly reachable from async def."""

    def __init__(self, file: str, source: str, aliases: dict[str, str]) -> None:
        """Store per-file source and import aliases."""
        self.file = file
        self.lines = source.splitlines()
        self.aliases = aliases
        self.async_depth = 0
        self.offload_depth = 0
        self.await_call = False
        self.func_stack: list[str] = []
        self.violations: list[Violation] = []

    @property
    def function(self) -> str:
        """Name of the innermost function being visited."""
        return self.func_stack[-1] if self.func_stack else "<module>"

    def visit(self, node: ast.AST) -> None:
        """Dispatch AST nodes while tracking async and offload scopes."""
        if isinstance(node, ast.AsyncFunctionDef):
            self._visit_async_function(node)
        elif isinstance(node, ast.FunctionDef):
            self._visit_function(node)
        elif isinstance(node, ast.Await):
            self._visit_await(node)
        elif isinstance(node, ast.Call):
            self._visit_call(node)
        else:
            self.generic_visit(node)

    def _visit_async_function(self, node: ast.AsyncFunctionDef) -> None:
        """Track async scopes; blocking calls directly inside are gated."""
        self.func_stack.append(node.name)
        self.async_depth += 1
        self.generic_visit(node)
        self.async_depth -= 1
        self.func_stack.pop()

    def _visit_function(self, node: ast.FunctionDef) -> None:
        """A plain def is not on the event loop; calls inside it are allowed."""
        self.func_stack.append(node.name)
        saved = self.async_depth
        self.async_depth = 0
        self.generic_visit(node)
        self.async_depth = saved
        self.func_stack.pop()

    def _visit_await(self, node: ast.Await) -> None:
        """An awaited call returns a coroutine, so it is not sync blocking IO."""
        value = node.value
        if isinstance(value, ast.Call):
            self.await_call = True
            self.visit(value)
            self.await_call = False
        else:
            self.visit(value)

    def _visit_call(self, node: ast.Call) -> None:
        """Record a blocking call in async context unless it is offloaded."""
        awaited = self.await_call
        self.await_call = False
        target = _call_target(node.func, self.aliases)
        if _is_offload(target):
            self._visit_offload_args(node, target)
            return
        if not awaited and self.async_depth and not self.offload_depth:
            call = _classify(target)
            if call:
                start = node.lineno - 1
                end_line = getattr(node, "end_lineno", None) or node.lineno
                snippet = "\n".join(self.lines[start:end_line]).strip()
                self.violations.append(
                    Violation(self.file, node.lineno, self.function, call, snippet)
                )
        self.generic_visit(node)

    def _visit_offload_args(self, node: ast.Call, target: str | None) -> None:
        """Visit the callable argument of an offload helper; leave the rest normal."""
        func_index = 1 if target and target.endswith(".run_in_executor") else 0
        for index, arg in enumerate(node.args):
            if index == func_index and isinstance(
                arg, (ast.Lambda, ast.Name, ast.Attribute)
            ):
                self.offload_depth += 1
                self.visit(arg)
                self.offload_depth -= 1
            else:
                self.visit(arg)
        for keyword in node.keywords:
            self.visit(keyword.value)


def _function_ranges(tree: ast.AST) -> list[tuple[int, int, str]]:
    """Return (start, end, name) for every function definition."""
    ranges: list[tuple[int, int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)):
            end = getattr(node, "end_lineno", None) or node.lineno
            ranges.append((node.lineno, end, node.name))
    return ranges


def _function_at(ranges: list[tuple[int, int, str]], line: int) -> str:
    """Return the innermost function containing a line."""
    hits = [(end - start, name) for start, end, name in ranges if start <= line <= end]
    return min(hits)[1] if hits else "<module>"


def _scan_ast(
    paths: list[str],
) -> tuple[
    list[Violation],
    dict[str, list[tuple[int, int, str]]],
    dict[str, list[str]],
]:
    """Run the AST pass; return violations, function ranges and source lines."""
    violations: list[Violation] = []
    function_map: dict[str, list[tuple[int, int, str]]] = {}
    file_lines: dict[str, list[str]] = {}
    for file_path in _collect_files(paths):
        try:
            source = file_path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(file_path))
        except (OSError, SyntaxError) as exc:
            file = _rel(file_path)
            message = f"failed to parse {file}: {exc}"
            if _is_under(file, HOT_PATHS):
                raise GateError(message) from exc
            logger.warning("SKIP %s: %s", file, exc)
            continue
        file = _rel(file_path)
        checker = _Checker(file, source, _import_aliases(tree))
        checker.visit(tree)
        violations.extend(checker.violations)
        function_map[file] = _function_ranges(tree)
        file_lines[file] = source.splitlines()
    return violations, function_map, file_lines


def _ruff_violations(
    paths: list[str],
    function_map: dict[str, list[tuple[int, int, str]]],
    file_lines: dict[str, list[str]],
) -> list[Violation]:
    """Run ruff with JSON output and turn its violations into Violation objects."""
    if not paths:
        return []
    cmd = [
        sys.executable,
        "-m",
        "ruff",
        "check",
        "--ignore-noqa",
        "--output-format",
        "json",
        "--select",
        RUFF_SELECT,
        *paths,
    ]
    logger.info("ruff: %s", " ".join(cmd[2:]))
    result = subprocess.run(
        cmd, cwd=REPO_ROOT, capture_output=True, text=True, check=False
    )
    if result.returncode not in (0, 1) or (
        not result.stdout.strip() and result.returncode
    ):
        message = result.stderr.strip() or "ruff failed"
        logger.error("%s", message)
        raise GateError(message)
    try:
        parsed = json.loads(result.stdout or "[]")
    except json.JSONDecodeError as exc:
        message = f"ruff JSON parse failed: {exc}"
        logger.error("%s", message)
        raise GateError(message) from exc
    if not isinstance(parsed, list):
        message = "ruff JSON is not a list"
        logger.error("%s", message)
        raise GateError(message)
    return [_ruff_item_to_violation(item, function_map, file_lines) for item in parsed]


def _ruff_item_to_violation(
    item: object,
    function_map: dict[str, list[tuple[int, int, str]]],
    file_lines: dict[str, list[str]],
) -> Violation:
    """Convert one ruff JSON item; malformed entries are fatal."""
    if not isinstance(item, dict):
        raise GateError(f"ruff JSON item is not an object: {item!r}")
    filename = item.get("filename")
    code = item.get("code")
    location = item.get("location")
    row = location.get("row") if isinstance(location, dict) else None
    if (
        not isinstance(filename, str)
        or not isinstance(code, str)
        or not isinstance(row, int)
    ):
        raise GateError(f"ruff JSON item missing filename/code/location.row: {item!r}")
    end_location = item.get("end_location")
    end_row = end_location.get("row") if isinstance(end_location, dict) else row
    if not isinstance(end_row, int) or end_row < row:
        end_row = row
    path = Path(filename)
    if not path.is_absolute():
        path = REPO_ROOT / path
    file = _rel(path)
    lines = file_lines.get(file, [])
    start = row - 1
    snippet = "\n".join(lines[start:end_row]).strip() if 0 < row <= len(lines) else ""
    return Violation(
        file,
        row,
        _function_at(function_map.get(file, []), row),
        f"ruff:{code}",
        snippet,
    )


def _load_baseline(
    path: Path,
) -> tuple[dict[tuple[str, str, str], int], dict[tuple[str, str, str], str]]:
    """Load baseline counts and reasons."""
    counts: dict[tuple[str, str, str], int] = defaultdict(int)
    reasons: dict[tuple[str, str, str], str] = {}
    if not path.exists():
        return counts, reasons
    data = json.loads(path.read_text(encoding="utf-8"))
    for entry in data.get("entries", []):
        key = (
            str(entry["file"]),
            str(entry.get("function", "<module>")),
            str(entry["call"]),
        )
        counts[key] += int(entry.get("count", 1))
        reasons[key] = str(entry.get("reason", ""))
    return counts, reasons


def _load_baseline_entries(path: Path) -> list[dict[str, object]]:
    """Load raw baseline entries, tolerating a missing or invalid file."""
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    entries = data.get("entries", []) if isinstance(data, dict) else []
    return [entry for entry in entries if isinstance(entry, dict)]


def _write_baseline(
    violations: list[Violation],
    path: Path,
    scanned_files: set[str] | None = None,
) -> None:
    """Write current non-exempt violations, preserving existing reasons.

    When only a subset of files was scanned, entries for files outside that
    subset are preserved so a partial refresh cannot shrink the baseline.
    """
    _, existing_reasons = _load_baseline(path)
    grouped: dict[tuple[str, str, str], int] = defaultdict(int)
    for item in violations:
        grouped[item.key] += 1
    entries: list[dict[str, object]] = []
    if scanned_files is not None:
        entries.extend(
            entry
            for entry in _load_baseline_entries(path)
            if str(entry.get("file", "")) not in scanned_files
        )
    for key, count in sorted(grouped.items()):
        file, function, call = key
        reason = existing_reasons.get(key)
        if not reason:
            if file.startswith(("jiuwenswarm/agents/harness", "jiuwenswarm/gateway")):
                reason = "存量：本次只加门禁，不修改 harness/gateway；后续按文件清理"
            else:
                reason = "存量：本次只加门禁，不修改现有热路径代码；后续按文件清理"
        entries.append(
            {
                "file": file,
                "function": function,
                "call": call,
                "count": count,
                "reason": reason,
            }
        )
    entries.sort(
        key=lambda entry: (
            str(entry.get("file", "")),
            str(entry.get("function", "")),
            str(entry.get("call", "")),
        )
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"version": 1, "entries": entries}, ensure_ascii=False, indent=2)
        + "\n",
        encoding="utf-8",
    )
    logger.info("baseline written: %s (%d entries)", _rel(path), len(entries))


def _apply_policy(
    violations: list[Violation],
    counts: dict[tuple[str, str, str], int],
    reasons: dict[tuple[str, str, str], str],
) -> GateResult:
    """Apply exemptions and the baseline ratchet."""
    remaining = dict(counts)
    result = GateResult([], [], [], remaining, counts, reasons)
    for item in violations:
        has_marker, reason = _exemption_reason(item.snippet)
        if has_marker:
            if reason:
                result.exemptions.append((item.file, item.line, item.call, reason))
            else:
                result.missing.append((item.file, item.line, item.call))
            continue
        if result.remaining.get(item.key, 0) > 0:
            result.remaining[item.key] -= 1
            continue
        result.new.append(item)
    return result


def _report(result: GateResult, show_baseline: bool) -> int:
    """Log the gate result and return the process exit code."""
    for file, line, call in result.missing:
        logger.error(
            "MISSING-REASON %s:%d %s  # sync-io-exempt needs reason=...",
            file,
            line,
            call,
        )
    for item in result.new:
        logger.info("NEW %s:%d %s %s", item.file, item.line, item.function, item.call)
        if item.snippet:
            logger.info("    %s", item.snippet)
    if show_baseline:
        for key, count in sorted(result.baseline_counts.items()):
            file, function, call = key
            logger.info(
                "BASELINE %s %s %s x%d: %s",
                file,
                function,
                call,
                count,
                result.baseline_reasons.get(key, ""),
            )
    for (file, function, call), count in sorted(result.remaining.items()):
        if count > 0:
            logger.info(
                "STALE-BASELINE %s %s %s x%d (no longer found; remove from baseline)",
                file,
                function,
                call,
                count,
            )
    if result.exemptions:
        logger.info("exemptions with reason: %d", len(result.exemptions))
    logger.info(
        "summary: new=%d missing_reason=%d baseline_allowed=%d",
        len(result.new),
        len(result.missing),
        result.baseline_allowed,
    )
    return 1 if result.new or result.missing else 0


def _collect_violations(paths: list[str], no_ruff: bool) -> list[Violation]:
    """Run the AST pass and (unless disabled) ruff, then merge by file+line."""
    ast_violations, function_map, file_lines = _scan_ast(paths)
    # Derive ruff inputs from the files the AST actually scanned, so passing a
    # parent directory (e.g. jiuwenswarm/server) still covers the hot paths.
    ruff_paths = [file for file in function_map if _is_under(file, HOT_PATHS)]
    ruff_violations = (
        [] if no_ruff else _ruff_violations(ruff_paths, function_map, file_lines)
    )
    ast_keys = {(item.file, item.line) for item in ast_violations}
    return ast_violations + [
        item for item in ruff_violations if (item.file, item.line) not in ast_keys
    ]


def main() -> int:
    """CLI entry point."""
    _configure_logging()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "paths",
        nargs="*",
        help="files/dirs to scan (default: hot path + baseline paths)",
    )
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE)
    parser.add_argument(
        "--no-baseline", action="store_true", help="report every violation"
    )
    parser.add_argument(
        "--write-baseline",
        action="store_true",
        help="write violations as baseline, preserving entries for unscanned files",
    )
    parser.add_argument("--no-ruff", action="store_true", help="skip the ruff pass")
    parser.add_argument(
        "--show-baseline",
        action="store_true",
        help="print grandfathered calls",
    )
    args = parser.parse_args()
    paths = list(args.paths) if args.paths else list(BASELINE_PATHS)

    try:
        violations = _collect_violations(paths, args.no_ruff)
        scanned_files = {_rel(file) for file in _collect_files(paths)}
    except GateError as exc:
        logger.error("%s", exc)
        return 2

    if args.write_baseline:
        local_exemptions = {
            (item.file, item.line)
            for item in violations
            if _exemption_reason(item.snippet)[0]
        }
        _write_baseline(
            [
                item
                for item in violations
                if (item.file, item.line) not in local_exemptions
            ],
            args.baseline,
            scanned_files,
        )
        return 0

    if args.no_baseline:
        counts: dict[tuple[str, str, str], int] = {}
        reasons: dict[tuple[str, str, str], str] = {}
    else:
        counts, reasons = _load_baseline(args.baseline)
    return _report(_apply_policy(violations, counts, reasons), args.show_baseline)


if __name__ == "__main__":
    raise SystemExit(main())
