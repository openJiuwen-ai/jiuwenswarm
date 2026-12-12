# Copyright (c) 2026 Chrys. All rights reserved.

"""A small self-made npm project whose test tool is a locked, installed dependency.

``wordtools`` declares one dev dependency, ``tinytest``, in ``package.json`` and
locks it in ``package-lock.json``. ``install_tool`` puts it into the ignored
``node_modules`` the way npm leaves an install: the package, the ``.bin`` link
and npm's own ``node_modules/.package-lock.json``. Nothing is downloaded.

The checks a public review could write for this project run the installed tool
on a probe file they create in the checkout, so a check reaches its assertion
only when the checkout has the project's dependencies.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

TOOL = "tinytest"
TOOL_SOURCE = """#!/usr/bin/env node
'use strict';
const path = require('path');
let passed = 0;
let failed = 0;
for (const file of process.argv.slice(2)) {
  const tests = require(path.resolve(file));
  for (const [name, run] of Object.entries(tests)) {
    try {
      run();
      passed += 1;
      console.log('ok - ' + name);
    } catch (error) {
      failed += 1;
      console.log('not ok - ' + name);
      console.error(name + ': ' + error.message);
    }
  }
}
console.log(passed + ' passed, ' + failed + ' failed');
process.exit(failed ? 1 : 0);
"""

PACKAGE = {
    "name": "wordtools",
    "version": "1.0.0",
    "private": True,
    "main": "src/words.js",
    "scripts": {"test": TOOL},
    "devDependencies": {TOOL: "1.0.0"},
}
TOOL_ENTRY = {
    "version": "1.0.0",
    "resolved": "https://registry.example.invalid/tinytest/-/tinytest-1.0.0.tgz",
    "integrity": "sha512-c2VsZi1tYWRlLXRlc3QtdG9vbC1mb3ItYS1zbWFsbC1ucG0tcHJvamVjdA==",
    "dev": True,
    "bin": {TOOL: "bin/tinytest.js"},
}
LOCK = {
    "name": "wordtools",
    "version": "1.0.0",
    "lockfileVersion": 3,
    "requires": True,
    "packages": {
        "": {"name": "wordtools", "version": "1.0.0", "devDependencies": {TOOL: "1.0.0"}},
        f"node_modules/{TOOL}": TOOL_ENTRY,
    },
}

# ``truncate_words``-like behavior in JavaScript. The draft ignores a caller's
# suffix; the repaired module honors it.
DRAFT = """'use strict';

function truncateWords(text, limit, suffix = '...') {
  const words = text.split(/\\s+/).filter(Boolean);
  if (words.length <= limit) {
    return text;
  }
  return words.slice(0, limit).join(' ') + '...';
}

module.exports = { truncateWords };
"""
REPAIRED = DRAFT.replace("join(' ') + '...';", "join(' ') + suffix;")
# Honors the suffix and no longer returns short text unchanged.
REGRESSED = REPAIRED.replace("    return text;\n", "    return words.join(' ');\n")


def json_text(value: object) -> str:
    return json.dumps(value, indent=2) + "\n"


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


def write_project(root: Path, words: str = DRAFT) -> None:
    """The tracked files of the project."""
    (root / "src").mkdir(parents=True, exist_ok=True)
    (root / "src/words.js").write_text(words)
    (root / "package.json").write_text(json_text(PACKAGE))
    (root / "package-lock.json").write_text(json_text(LOCK))
    (root / ".gitignore").write_text("node_modules/\n")


def install_tool(root: Path, *, installed_version: str = "1.0.0") -> None:
    """Install the locked dev dependency the way npm leaves it on disk."""
    package = root / "node_modules" / TOOL
    (package / "bin").mkdir(parents=True)
    (package / "package.json").write_text(
        json_text({"name": TOOL, "version": installed_version, "bin": {TOOL: "bin/tinytest.js"}})
    )
    runner = package / "bin/tinytest.js"
    runner.write_text(TOOL_SOURCE)
    runner.chmod(0o755)
    (root / "node_modules/.bin").mkdir()
    (root / "node_modules/.bin" / TOOL).symlink_to(f"../{TOOL}/bin/tinytest.js")
    hidden = {
        "name": "wordtools",
        "version": "1.0.0",
        "lockfileVersion": 3,
        "requires": True,
        "packages": {f"node_modules/{TOOL}": {**TOOL_ENTRY, "version": installed_version}},
    }
    (root / "node_modules/.package-lock.json").write_text(json_text(hidden))


def build_project(root: Path, words: str = DRAFT, *, installed: bool = True) -> Path:
    """A committed project on ``main``; ``installed`` adds the ignored dependencies."""
    root.mkdir(parents=True)
    git(root, "init", "-q", "-b", "main")
    write_project(root, words)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "Baseline")
    if installed:
        install_tool(root)
    return root


def probe(name: str, body: str, *, runner: str = f"./node_modules/.bin/{TOOL}") -> str:
    """A check that writes its probe into the checkout and runs the project's tool on it."""
    return (
        "mkdir -p .checks && cat > .checks/" + name + ".test.js <<'PROBE'\n"
        "const assert = require('assert');\n"
        "const { truncateWords } = require('../src/words.js');\n" + body + "PROBE\n"
        + runner + " .checks/" + name + ".test.js"
    )


SUFFIX_PROBE = probe(
    "suffix",
    "exports['a caller suffix replaces the default'] = () =>\n"
    "  assert.strictEqual(truncateWords('one two three', 1, ' [more]'), 'one [more]');\n",
)
UNCHANGED_PROBE = probe(
    "unchanged",
    "exports['short text is returned unchanged'] = () =>\n"
    "  assert.strictEqual(truncateWords('  spaced   out  ', 2), '  spaced   out  ');\n",
)
DEFAULT_PROBE = probe(
    "default",
    "exports['longer text gets the default suffix'] = () =>\n"
    "  assert.strictEqual(truncateWords('one two three four', 2), 'one two...');\n",
)
