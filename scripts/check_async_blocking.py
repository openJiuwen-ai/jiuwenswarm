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
  ``executor.submit(...)`` lambdas are allowed.
* Existing calls are grandfathered through ``config/async_blocking_baseline.json``
  (keyed by file + function + call, with a count and a reason); new occurrences
  beyond the baseline fail.
* A local exemption must be explicit and explain why:
  ``# sync-io-exempt reason=<why>`` (or ``# noqa: SYNC-IO reason=<why>``).
  The exemption marker without a reason fails.

Usage
-----
    python scripts/check_async_blocking.py
    python scripts/check_async_blocking.py --no-ruff --no-baseline tests/fixtures/async_blocking/failing_sample.py
    python scripts/check_async_blocking.py --write-baseline
"""

from __future__ import annotations

import argparse
import ast
import json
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
PATH_METHODS = frozenset({"read_text", "read_bytes", "write_text", "write_bytes"})
NOQA_RE = re.compile(r"#\s*(?:noqa:\s*SYNC-IO|sync-io-exempt)\b(.*)$", re.IGNORECASE)


@dataclass(frozen=True)
class Violation:
    file: str
    line: int
    function: str
    call: str
    snippet: str

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.file, self.function, self.call)


def _rel(path: Path) -> str:
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def _iter_py_files(paths: list[str]):
    for raw in paths:
        path = (REPO_ROOT / raw) if not Path(raw).is_absolute() else Path(raw)
        if path.is_file() and path.suffix == ".py":
            yield path
        elif path.is_dir():
            for item in sorted(path.rglob("*.py")):
                if "__pycache__" in item.parts:
                    continue
                yield item


def _import_aliases(tree: ast.AST) -> dict[str, str]:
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
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def _resolve_dotted(dotted: str, aliases: dict[str, str]) -> str:
    parts = dotted.split(".")
    parts[0] = aliases.get(parts[0], parts[0])
    return ".".join(parts)


def _call_target(func: ast.AST, aliases: dict[str, str]) -> str | None:
    if isinstance(func, ast.Name):
        return aliases.get(func.id, func.id)
    if isinstance(func, ast.Attribute):
        base = _dotted_name(func.value)
        if base is not None:
            return f"{_resolve_dotted(base, aliases)}.{func.attr}"
        return func.attr
    return None


def _classify(target: str | None) -> str | None:
    if not target:
        return None
    if target in {"open", "builtins.open", "io.open"}:
        return "open"
    if target.startswith("gzip."):
        return target
    if target.startswith("requests."):
        return target
    if target == "time.sleep":
        return target
    if target.startswith("subprocess.") and target.rsplit(".", 1)[-1] in SUBPROCESS_BLOCKING:
        return target
    attr = target.rsplit(".", 1)[-1]
    if attr in PATH_METHODS:
        # 方法名命中即判失败：Path("x")、(dir / name)、变量、pathlib.Path
        # 都走同一个规则，不依赖静态类型推断。
        return f"Path.{attr}"
    return None


def _is_offload(target: str | None) -> bool:
    if not target:
        return False
    return target == "asyncio.to_thread" or target.endswith((".run_in_executor", ".submit"))


def _noqa_reason(line: str) -> str | None | bool:
    """Return None when absent, "" when present without a reason, else the reason."""
    match = NOQA_RE.search(line)
    if not match:
        return None
    rest = match.group(1).strip()
    if rest.startswith(":"):
        rest = rest[1:].strip()
    if rest.lower().startswith("reason="):
        rest = rest[len("reason=") :].strip()
    if rest.startswith("-"):
        rest = rest[1:].strip()
    return rest


class _Checker(ast.NodeVisitor):
    def __init__(self, file: str, source: str, aliases: dict[str, str]) -> None:
        self.file = file
        self.lines = source.splitlines()
        self.aliases = aliases
        self.async_depth = 0
        self.offload_depth = 0
        self.func_stack: list[str] = []
        self.violations: list[Violation] = []
        self.exemptions: list[tuple[int, str, str]] = []
        self.missing_reason: list[tuple[int, str, str]] = []

    @property
    def function(self) -> str:
        return self.func_stack[-1] if self.func_stack else "<module>"

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.func_stack.append(node.name)
        self.async_depth += 1
        self.generic_visit(node)
        self.async_depth -= 1
        self.func_stack.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        # A plain def is not on the event loop; calls inside it are allowed.
        self.func_stack.append(node.name)
        saved = self.async_depth
        self.async_depth = 0
        self.generic_visit(node)
        self.async_depth = saved
        self.func_stack.pop()

    def visit_Call(self, node: ast.Call) -> None:
        target = _call_target(node.func, self.aliases)
        if _is_offload(target):
            func_index = 1 if target and target.endswith(".run_in_executor") else 0
            for index, arg in enumerate(node.args):
                if index == func_index and isinstance(arg, (ast.Lambda, ast.Name, ast.Attribute)):
                    # Only a callable reference is offloaded. If the argument is
                    # itself a Call (e.g. to_thread(Path(p).read_text())), it runs
                    # on the loop before to_thread sees it and must still fail.
                    self.offload_depth += 1
                    self.visit(arg)
                    self.offload_depth -= 1
                else:
                    self.visit(arg)
            for keyword in node.keywords:
                self.visit(keyword.value)
            return

        if self.async_depth and not self.offload_depth:
            call = _classify(target)
            if call:
                line = self.lines[node.lineno - 1] if node.lineno <= len(self.lines) else ""
                reason = _noqa_reason(line)
                if reason is None:
                    self.violations.append(
                        Violation(self.file, node.lineno, self.function, call, line.strip())
                    )
                elif reason == "":
                    self.missing_reason.append((node.lineno, call))
                else:
                    self.exemptions.append((node.lineno, call, reason))

        self.generic_visit(node)


def _load_baseline(path: Path) -> tuple[dict[tuple[str, str, str], int], dict[tuple[str, str, str], str]]:
    counts: dict[tuple[str, str, str], int] = defaultdict(int)
    reasons: dict[tuple[str, str, str], str] = {}
    if not path.exists():
        return counts, reasons
    data = json.loads(path.read_text(encoding="utf-8"))
    for entry in data.get("entries", []):
        key = (entry["file"], entry.get("function", "<module>"), entry["call"])
        counts[key] += int(entry.get("count", 1))
        reasons[key] = entry.get("reason", "")
    return counts, reasons


def _write_baseline(violations: list[Violation], path: Path) -> None:
    grouped: dict[tuple[str, str, str], int] = defaultdict(int)
    for item in violations:
        grouped[item.key] += 1
    entries = []
    for (file, function, call), count in sorted(grouped.items()):
        if file.startswith(("jiuwenswarm/agents/harness", "jiuwenswarm/gateway")):
            reason = "存量：本次只加门禁，不修改 harness/gateway；后续按文件清理"
        else:
            reason = "存量：本次只加门禁，不修改现有热路径代码；后续按文件清理"
        entries.append(
            {"file": file, "function": function, "call": call, "count": count, "reason": reason}
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"version": 1, "entries": entries}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"baseline written: {_rel(path)} ({len(entries)} entries)")


def _run_ruff(paths: list[str]) -> int:
    cmd = [
        sys.executable,
        "-m",
        "ruff",
        "check",
        "--select",
        RUFF_SELECT,
        *paths,
    ]
    print("ruff:", " ".join(cmd[2:]))
    result = subprocess.run(cmd, cwd=REPO_ROOT, check=False)
    return result.returncode


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="*", help="files/dirs to scan (default: hot path + baseline paths)")
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE)
    parser.add_argument("--no-baseline", action="store_true", help="report every violation")
    parser.add_argument("--write-baseline", action="store_true", help="write current violations as baseline")
    parser.add_argument("--no-ruff", action="store_true", help="skip the ruff pass")
    parser.add_argument("--show-baseline", action="store_true", help="print grandfathered calls")
    args = parser.parse_args()
    paths = list(args.paths) if args.paths else list(BASELINE_PATHS)

    if not args.no_ruff and not args.write_baseline:
        ruff_code = _run_ruff(list(HOT_PATHS))
        if ruff_code != 0:
            return ruff_code

    baseline_counts, baseline_reasons = ({}, {}) if args.no_baseline else _load_baseline(args.baseline)
    remaining = dict(baseline_counts)
    violations: list[Violation] = []
    exemptions: list[tuple[str, int, str, str]] = []
    missing: list[tuple[str, int, str, str]] = []
    for file_path in _iter_py_files(paths):
        try:
            source = file_path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(file_path))
        except (OSError, SyntaxError) as exc:
            print(f"SKIP {_rel(file_path)}: {exc}")
            continue
        checker = _Checker(_rel(file_path), source, _import_aliases(tree))
        checker.visit(tree)
        for item in checker.violations:
            key = item.key
            if remaining.get(key, 0) > 0:
                remaining[key] -= 1
                continue
            violations.append(item)
        exemptions.extend((checker.file, line, call, reason) for line, call, reason in checker.exemptions)
        missing.extend((checker.file, line, call, "") for line, call in checker.missing_reason)

    if args.write_baseline:
        # Re-scan without the baseline so the file records every current call.
        all_violations: list[Violation] = []
        for file_path in _iter_py_files(paths):
            try:
                source = file_path.read_text(encoding="utf-8")
                tree = ast.parse(source, filename=str(file_path))
            except (OSError, SyntaxError):
                continue
            checker = _Checker(_rel(file_path), source, _import_aliases(tree))
            checker.visit(tree)
            all_violations.extend(checker.violations)
        _write_baseline(all_violations, args.baseline)
        return 0

    for file, line, call, reason in missing:
        print(f"MISSING-REASON {file}:{line} {call}  # sync-io-exempt needs reason=...")
    for item in violations:
        print(f"NEW {item.file}:{item.line} {item.function} {item.call}")
        if item.snippet:
            print(f"    {item.snippet}")
    if args.show_baseline:
        for (file, function, call), count in sorted(baseline_counts.items()):
            print(f"BASELINE {file} {function} {call} x{count}: {baseline_reasons.get((file, function, call), '')}")
    stale = {key: value for key, value in remaining.items() if value > 0}
    for (file, function, call), count in sorted(stale.items()):
        print(f"STALE-BASELINE {file} {function} {call} x{count} (no longer found; remove from baseline)")
    if exemptions:
        print(f"exemptions with reason: {len(exemptions)}")
    print(
        f"summary: new={len(violations)} missing_reason={len(missing)} "
        f"baseline_allowed={sum(baseline_counts.values()) - sum(remaining.values())}"
    )
    return 1 if violations or missing else 0


if __name__ == "__main__":
    raise SystemExit(main())
