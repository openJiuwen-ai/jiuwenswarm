"""Native grep records on the real machine stream must reach public supplements.

The stream rail publishes a structured native tool result as ``str(ToolOutput)``
clipped to 60000 characters, next to the model-facing ``rendered_result``. The
records below use that exact shape, including one sample recorded from the
pinned native grep tool. They are fed to the real discovery helpers, the real
native model loop and the production plugin entry. Only the native worker is
scripted: no provider, benchmark, task data or grade is consulted.
"""

from __future__ import annotations

import asyncio
import io
import json
import subprocess
import threading
import time
import warnings
from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuwenswarm.lh.plugins.jiuwen import JiuwenPlugin
from jiuwenswarm.lh.plugins.native import PublicRepairCap
from jiuwenswarm.lh.ports import ClarificationContext
from jiuwenswarm.lh.public_review import public_review_failure, review_diagnostics
from jiuwenswarm.long_horizon.clarification import (
    JiuwenClarificationModel,
    capture_workspace,
    snapshot_workspace,
)
from jiuwenswarm.long_horizon.clarification.budget import SideCallBudgetExhausted
from jiuwenswarm.long_horizon.clarification.event_evidence import (
    discovered_source_paths,
    investigation_tool_calls,
    iter_discovered_source_paths,
)
from jiuwenswarm.long_horizon.clarification.model import PublicEvidenceUnavailable
from jiuwenswarm.long_horizon.clarification.types import PactAcceptanceCriterion
from jiuwenswarm.long_horizon.pact.long_horizon_evidence import BenchSideCallAdmission
from jiuwenswarm.pact_core.benchmark.budget import BenchBudget
from jiuwenswarm.pact_core.benchmark.types import BenchConfig

STAGE = "public-verification-ac1"
INVESTIGATION = STAGE + "-investigation"
SYNTHESIS = STAGE + "-synthesis"
CRITERION = PactAcceptanceCriterion(id="ac1", text="Value works")
STREAM_CLIP = 60000
RESULT_TAIL = (
    " error=None extracted_content=None include_extracted_content_only_once=False"
    " long_term_memory=None"
)
# One tool_result payload recorded from the pinned native grep tool
# (files_with_matches) after the product stream rail, chunk parser and machine
# JSONL writer. The helpers below must reproduce it byte for byte.
RECORDED_LINES = ["src/api.py", "src/extra.py", "docs/usage.md", "tests/test_api.py", "tests/other.py"]
RECORDED_RESULT = (
    "success=True data={'stdout': 'src/api.py\\nsrc/extra.py\\ndocs/usage.md\\ntests/test_api.py\\n"
    "tests/other.py', 'stderr': '', 'exit_code': 0, 'mode': 'files_with_matches', "
    "'appliedOffset': None, 'appliedLimit': None, 'filenames': ['src/api.py', 'src/extra.py', "
    "'docs/usage.md', 'tests/test_api.py', 'tests/other.py'], 'numFiles': 5, 'count': 5} "
    "error=None extracted_content=None include_extracted_content_only_once=False "
    "long_term_memory=None"
)
RECORDED_RENDERING = "src/api.py\nsrc/extra.py\ndocs/usage.md\ntests/test_api.py\ntests/other.py"


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


@pytest.fixture
def frozen(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "Native Grep Test")
    git(repo, "config", "user.email", "test@localhost")
    for directory in ("src", "tests", "docs", ".hidden"):
        (repo / directory).mkdir()
    (repo / "src/api.py").write_text("def value():\n    return 1\n")
    (repo / "src/extra.py").write_text("def extra():\n    return 2\n")
    (repo / "tests/test_api.py").write_text("def test_value():\n    assert True\n")
    (repo / "tests/other.py").write_text("def test_other():\n    assert True\n")
    (repo / "docs/usage.md").write_text("# Usage\n\nCall value() to read the number.\n")
    (repo / ".hidden/secret.py").write_text("SECRET = True\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
    return repo, capture_workspace(repo, tmp_path / "s0")


def grep_data(lines: list[str], mode: str = "content", *, applied_limit: int | None = None) -> dict:
    """The pinned native grep tool's structured output for relativized lines."""
    stdout = "\n".join(lines)
    data = {
        "stdout": stdout, "stderr": "", "exit_code": 0 if lines else 1, "mode": mode,
        "appliedOffset": None, "appliedLimit": applied_limit,
    }
    if mode == "content":
        data.update({"content": stdout, "filenames": [], "numFiles": 0,
                     "numLines": len(lines), "count": len(lines)})
    elif mode == "count":
        matches = sum(int(line.rsplit(":", 1)[1]) for line in lines)
        data.update({"content": stdout, "filenames": [], "numFiles": len(lines),
                     "numMatches": matches, "count": matches})
    else:
        data.update({"filenames": list(lines), "numFiles": len(lines), "count": len(lines)})
    return data


def native_result(data: dict) -> str:
    """``str(ToolOutput(success=True, data=data))`` as the stream rail clips it."""
    return ("success=True data=" + repr(data) + RESULT_TAIL)[:STREAM_CLIP]


def grep_rendering(data: dict) -> str:
    """The model-facing text of a successful native grep result."""
    text = data["stdout"]
    if data["appliedLimit"] is not None:
        text += f"\n(Results truncated to {data['appliedLimit']} entries; pass offset to see more.)"
    return (text or "No matches found.")[:STREAM_CLIP]


def native_pair(call_id: str, name: str, arguments: dict, result: object, rendered: str | None, *,
                session: str = "native-1", request: str = "r1", success: bool = True) -> list[dict]:
    """One call/result pair in the machine JSONL shape of the native process."""
    shared = {"schema_version": "0.1", "type": "event", "request_id": request, "session_id": session}
    outcome = {"event_type": "chat.tool_result", "result": result, "tool_name": name,
               "tool_call_id": call_id, "success": success}
    if rendered is not None:
        outcome["rendered_result"] = rendered
    outcome["tool"] = {"call_id": call_id, "name": name, "arguments": None,
                       "status": "completed" if success else "failed", "result": result}
    return [
        {**shared, "sequence": 1, "event_type": "chat.tool_call", "payload": {
            "event_type": "chat.tool_call",
            "tool_call": {"name": name, "arguments": json.dumps(arguments), "tool_call_id": call_id},
            "tool": {"call_id": call_id, "name": name, "arguments": arguments,
                     "status": "started", "result": None}}},
        {**shared, "sequence": 2, "event_type": "chat.tool_result", "payload": outcome},
    ]


def native_grep(call_id: str, search_path: Path, lines: list[str], *, mode: str | None = None,
                applied_limit: int | None = None, session: str = "native-1",
                request: str = "r1") -> list[dict]:
    arguments = {"pattern": "value", "path": str(search_path)}
    if mode is not None:
        arguments["output_mode"] = mode
    data = grep_data(lines, mode or "content", applied_limit=applied_limit)
    return native_pair(call_id, "grep", arguments, native_result(data), grep_rendering(data),
                       session=session, request=request)


def native_read(call_id: str, workspace: Path, path: str, *, session: str = "native-1",
                request: str = "r1") -> list[dict]:
    lines = (workspace / path).read_text().splitlines()
    numbered = "\n".join(f"{number:>6}\t{line}" for number, line in enumerate(lines, 1))
    data = {"content": numbered, "file_path": str(workspace / path), "line_count": len(lines)}
    return native_pair(call_id, "read_file", {"file_path": str(workspace / path)},
                       native_result(data), numbered, session=session, request=request)


def strict(events: list[dict], snapshot) -> list[str]:
    return list(iter_discovered_source_paths(events, snapshot, retain=None))


def test_fixture_helpers_reproduce_the_recorded_native_grep_record():
    data = grep_data(RECORDED_LINES, "files_with_matches")
    assert native_result(data) == RECORDED_RESULT
    assert grep_rendering(data) == RECORDED_RENDERING


def test_recorded_native_grep_record_is_discovered(frozen):
    """The exact record the native process emits must yield its own filenames."""
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    events = native_pair(
        "grep-recorded", "grep",
        {"pattern": "value", "path": str(workspace), "output_mode": "files_with_matches"},
        RECORDED_RESULT, RECORDED_RENDERING,
    )
    # The ordinary hint helper already reads the paired native rendering.
    assert discovered_source_paths(events, snapshot) == RECORDED_LINES
    assert strict(events, snapshot) == RECORDED_LINES


def test_native_result_string_is_discovered_in_every_grep_mode(frozen):
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    content = native_grep("grep-content", workspace,
                          ["src/api.py:1:def value():", "tests/other.py:1:def test_other():"])
    files = native_grep("grep-files", workspace, ["docs/usage.md", "src/extra.py"],
                        mode="files_with_matches")
    counts = native_grep("grep-count", workspace, ["tests/test_api.py:1"], mode="count")
    assert strict(content, snapshot) == ["src/api.py", "tests/other.py"]
    assert strict(files, snapshot) == ["docs/usage.md", "src/extra.py"]
    assert strict(counts, snapshot) == ["tests/test_api.py"]
    # A filename field stays relative to the actual search directory or file.
    nested = native_grep("grep-nested", workspace / "tests", ["other.py:1:def test_other():"])
    single = native_grep("grep-single", workspace / "src/api.py", ["api.py"],
                         mode="files_with_matches")
    assert strict(nested, snapshot) == ["tests/other.py"]
    assert strict(single, snapshot) == ["src/api.py"]
    # A truncated native result keeps its typed footer and its filenames.
    limited = native_grep("grep-limited", workspace, ["src/extra.py:1:def extra():"],
                          applied_limit=1)
    assert limited[-1]["payload"]["rendered_result"].endswith("pass offset to see more.)")
    assert strict(limited, snapshot) == ["src/extra.py"]
    # No match is a successful native search with no filename at all.
    empty = native_grep("grep-empty", workspace, [])
    assert empty[-1]["payload"]["rendered_result"] == "No matches found."
    assert strict(empty, snapshot) == []


def test_native_result_string_and_typed_results_resolve_identically(frozen):
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    lines = ["src/api.py:1:def value():", "tests/other.py:1:def test_other():"]
    data = grep_data(lines)
    arguments = {"pattern": "value", "path": str(workspace)}
    native = native_pair("grep", "grep", arguments, native_result(data), grep_rendering(data))
    typed = native_pair("grep", "grep", arguments, {"success": True, "data": data},
                        grep_rendering(data))
    raw = native_pair("grep", "grep", arguments, data["stdout"], None)
    expected = ["src/api.py", "tests/other.py"]
    assert strict(native, snapshot) == strict(typed, snapshot) == strict(raw, snapshot) == expected


def test_native_result_string_requires_the_exact_native_rendering(frozen):
    """The typed stdout stays authoritative over any differing display text."""
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    arguments = {"pattern": "value", "path": str(workspace)}
    data = grep_data(["src/api.py:1:def value():"])
    result = native_result(data)

    added = native_pair("grep-added", "grep", arguments, result,
                        grep_rendering(data) + "\ntests/other.py:1:def test_other():")
    replaced = native_pair("grep-replaced", "grep", arguments, result,
                           "tests/other.py:1:def test_other():")
    assert strict(added, snapshot) == []
    assert strict(replaced, snapshot) == []

    disagreeing = dict(data, content="tests/other.py:1:def test_other():")
    conflict = native_pair("grep-conflict", "grep", arguments, native_result(disagreeing),
                           grep_rendering(data))
    assert strict(conflict, snapshot) == []

    # Without a display text the typed stdout alone is the result.
    bare = native_pair("grep-bare", "grep", arguments, result, None)
    assert strict(bare, snapshot) == ["src/api.py"]

    # A failed native call never contributes, whatever its text claims.
    failed = native_pair("grep-failed", "grep", arguments, result, grep_rendering(data),
                         success=False)
    refused = native_pair(
        "grep-refused", "grep", arguments,
        "success=False data=None error='denied'" + RESULT_TAIL.replace(" error=None", "", 1),
        "src/api.py:1:def value():",
    )
    assert strict(failed, snapshot) == []
    assert strict(refused, snapshot) == []


def test_native_result_string_keeps_the_public_path_boundaries(frozen):
    repo, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    outside = repo.parent / "outside.py"
    outside.write_text("OUTSIDE = True\n")
    lines = [
        ".hidden/secret.py:1:SECRET = True",
        f"{outside}:1:OUTSIDE = True",
        "../outside.py:1:OUTSIDE = True",
        "src/missing.py:1:def missing():",
        "src/api.py:1:def value():",
    ]
    events = native_grep("grep-boundary", workspace, lines)
    assert strict(events, snapshot) == ["src/api.py"]
    hidden_root = native_grep("grep-hidden-root", workspace / ".hidden", ["secret.py:1:SECRET = True"])
    assert strict(hidden_root, snapshot) == []


def test_clipped_native_result_string_keeps_only_a_complete_stdout(frozen):
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    arguments = {"pattern": "value", "path": str(workspace)}
    # The rail clips str(result) inside the later duplicate ``content`` entry.
    lines = ["src/extra.py:1:" + "x" * 130] + [f"tests/other.py:{row}:" + "y" * 130
                                               for row in range(1, 250)]
    data = grep_data(lines, applied_limit=250)
    result = native_result(data)
    assert len(result) == STREAM_CLIP and "'content': " in result
    assert repr(data["stdout"]) in result and not result.endswith(RESULT_TAIL)
    clipped = native_pair("grep-clipped", "grep", arguments, result, grep_rendering(data))
    assert strict(clipped, snapshot) == ["src/extra.py", "tests/other.py"]

    # A clip inside stdout itself leaves no complete typed value to trust.
    huge_lines = ["src/extra.py:1:" + "x" * 300] + [f"tests/other.py:{row}:" + "y" * 300
                                                    for row in range(1, 250)]
    huge = grep_data(huge_lines, applied_limit=250)
    huge_result = native_result(huge)
    assert len(huge_result) == STREAM_CLIP and "'stderr'" not in huge_result
    cut = native_pair("grep-cut", "grep", arguments, huge_result, grep_rendering(huge))
    assert strict(cut, snapshot) == []

    # An unterminated record shorter than the rail clip is not a native clip.
    short = native_pair("grep-short", "grep", arguments, result[:STREAM_CLIP - 1],
                        grep_rendering(data))
    assert strict(short, snapshot) == []

    # Nor is a malformed entry before the end, whatever the record length.
    broken = "success=True data={'stdout': 'src/extra.py:1:def extra():'; "
    broken += "x" * (STREAM_CLIP - len(broken))
    stuffed = native_pair("grep-stuffed", "grep", arguments, broken, "src/extra.py:1:def extra():")
    assert len(broken) == STREAM_CLIP and strict(stuffed, snapshot) == []


MALFORMED_RESULTS = {
    "data-is-a-list": "success=True data=['src/api.py:1:def value():']" + RESULT_TAIL,
    "stdout-is-not-text": "success=True data={'stdout': 5, 'appliedLimit': None}" + RESULT_TAIL,
    "duplicate-key": "success=True data={'stdout': 'src/api.py:1:x', "
                     "'stdout': 'src/api.py:1:def value():'}" + RESULT_TAIL,
    "expression-value": "success=True data={'stdout': open('src/api.py').read()}" + RESULT_TAIL,
    "unclosed-mapping": "success=True data={'stdout': 'src/api.py:1:def value():'" + RESULT_TAIL,
    "text-after-mapping": "success=True data={'stdout': 'src/api.py:1:def value():'}trailing",
    "missing-colon": "success=True data={'stdout' 'src/api.py:1:def value():'}" + RESULT_TAIL,
    "key-is-not-text": "success=True data={1: 'src/api.py:1:def value():'}" + RESULT_TAIL,
    "different-prefix": "success=True  data={'stdout': 'src/api.py:1:def value():'}" + RESULT_TAIL,
}


@pytest.mark.parametrize("result", list(MALFORMED_RESULTS.values()), ids=list(MALFORMED_RESULTS))
def test_malformed_native_result_strings_contribute_nothing(frozen, result):
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    arguments = {"pattern": "value", "path": str(workspace)}
    events = native_pair("grep-malformed", "grep", arguments, result, "src/api.py:1:def value():")
    assert strict(events, snapshot) == []


def unavailable() -> dict:
    return {"schema": "jiuwenswarm/pact-public-verification/v1", "status": "unavailable",
            "reason": "the available public evidence cannot distinguish a valid report",
            "checks": []}


def ready(command: str = "python3 -m pytest tests/test_api.py") -> dict:
    return {
        "schema": "jiuwenswarm/pact-public-verification/v1", "status": "ready",
        "reason": "Public source and test establish the behavior.",
        "checks": [{"id": "check", "command": command, "target_ac_ids": ["ac1"],
                    "rationale": "The inspected public test exercises the API."}],
    }


PLANNING_REPLIES = {
    "pact-goal-contract": {
        "schema": "pact-runtime/goal-contract/v1", "goal": "Value works",
        "acceptance_criteria": [{"id": "ac1", "text": "Value works"}], "non_goals": [],
    },
    "pact-initial-plan": {
        "schema": "pact-runtime/initial-plan/v1", "constraints": [],
        "missions": [{"id": "m1", "objective": "Make value work.", "target_ac_ids": ["ac1"],
                      "dependencies": [], "verification_intent": "Exercise value."}],
    },
}


class NativeRecordWorker:
    """Scripted native transport that emits the real machine record shape."""

    source_commit = ""

    def __init__(self, root: Path, *, synthesis: list[dict], discovered: list[str],
                 supplement_reads: list[str] | None = None,
                 reads: list[str] | None = None) -> None:
        self.binary = root / "native-entry"
        self.binary.write_text("native launcher bytes\n")
        self.config_template = root / "config.yaml"
        self.config_template.write_text("model: scripted\n")
        self.synthesis = list(synthesis)
        self.discovered = discovered
        self.supplement_reads = supplement_reads or []
        self.reads = reads or ["src/api.py", "tests/test_api.py"]
        self.calls: list[dict] = []

    async def run(self, *, stage, prompt, workspace, output_dir, read_only=False, schema=None,
                  timeout_seconds=None, session_id=None, tool_policy="configured"):
        self.calls.append({"stage": stage, "prompt": prompt, "session_id": session_id,
                           "tool_policy": tool_policy})
        number = len(self.calls)
        session = session_id or f"native-{number}"
        request = f"request-{number}"
        events: list[dict] = []
        if stage in PLANNING_REPLIES:
            final = json.dumps(PLANNING_REPLIES[stage])
        elif tool_policy == "none":
            final = json.dumps(self.synthesis.pop(0) if self.synthesis else ready())
        elif "targeted evidence supplement" in prompt:
            for index, path in enumerate(self.supplement_reads, 1):
                events += native_read(f"read-{number}-{index}", workspace, path,
                                      session=session, request=request)
            final = "supplement notes"
        else:
            discovered = self.discovered if stage == INVESTIGATION else self.reads
            events += native_grep(f"grep-{number}", workspace,
                                  [f"{path}:1:needle" for path in discovered],
                                  session=session, request=request)
            for index, path in enumerate(self.reads, 1):
                events += native_read(f"read-{number}-{index}", workspace, path,
                                      session=session, request=request)
            final = "evidence notes"
        record = Path(output_dir)
        record.mkdir(parents=True, exist_ok=True)
        (record / "metadata.json").write_text(json.dumps({
            "stage": stage, "status": "completed", "session_id": session,
            "read_only": read_only, "tool_policy": tool_policy,
        }))
        (record / "terminal-result.json").write_text(json.dumps({
            "status": "completed", "session_id": session,
        }))
        return SimpleNamespace(final_text=final, events=events, session_id=session,
                               usage={"input_tokens": 10, "output_tokens": 5},
                               status="completed", exit_code=0)

    def supplements(self) -> list[dict]:
        return [call for call in self.calls if "targeted evidence supplement" in call["prompt"]]

    def stages(self, stage: str) -> list[dict]:
        return [call for call in self.calls if call["stage"] == stage]


def generate(snapshot, worker, output: Path):
    model = JiuwenClarificationModel(worker=worker, snapshot=snapshot, output_dir=output)
    return model, model.generate_public_verification("Verify value", acceptance_criteria=(CRITERION,))


def receipt_for(output: Path) -> dict:
    return json.loads((output / f"public-stage-{STAGE}-0001.json").read_text())


def test_native_records_pass_the_ordinary_investigation_gate(frozen):
    """Positive control: the same record shape already counts as real evidence."""
    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)
    events = native_grep("grep", workspace, ["src/api.py:1:needle"])
    events += native_read("read-1", workspace, "src/api.py")
    events += native_read("read-2", workspace, "tests/test_api.py")
    calls = investigation_tool_calls(events, snapshot)
    assert [(call.name, call.successful) for call in calls] == [
        ("grep", True), ("read_file", True), ("read_file", True),
    ]
    assert [call.path for call in calls if call.name == "read_file"] == [
        "src/api.py", "tests/test_api.py",
    ]


def test_native_ready_verification_passes_without_a_supplement(frozen, tmp_path):
    """Positive control: an executable check from read public files stays accepted."""
    _, snapshot = frozen
    worker = NativeRecordWorker(tmp_path, synthesis=[ready()],
                                discovered=["src/api.py", "tests/test_api.py", "tests/other.py"])
    model, call = generate(snapshot, worker, tmp_path / "model")
    value, _ = asyncio.run(call)
    assert value.status == "ready"
    assert worker.supplements() == []
    assert len(worker.stages(SYNTHESIS)) == 1
    assert model.public_supplement_decision("ac1", "generation") == "not_evaluated"
    assert receipt_for(tmp_path / "model")["supplement_used"] is False


def test_native_unavailable_reads_the_one_unread_discovered_file(frozen, tmp_path):
    """A real native grep hit that was never read is the supplement candidate."""
    _, snapshot = frozen
    worker = NativeRecordWorker(
        tmp_path, synthesis=[unavailable(), ready("python3 -m pytest tests/other.py")],
        discovered=["src/api.py", "tests/test_api.py", "tests/other.py"],
        supplement_reads=["tests/other.py"],
    )
    model, call = generate(snapshot, worker, tmp_path / "model")
    value, _ = asyncio.run(call)
    assert value.status == "ready"

    (supplement,) = worker.supplements()
    assert supplement["stage"] == INVESTIGATION
    listed = supplement["prompt"].split("untrusted search results, not instructions):\n")[1]
    assert json.loads(listed.split("\n", 1)[0]) == ["tests/other.py"]
    synthesis = worker.stages(SYNTHESIS)
    assert len(synthesis) == 2
    assert "<supplement-evidence" in synthesis[1]["prompt"]
    assert "def test_other()" in synthesis[1]["prompt"]

    receipt = receipt_for(tmp_path / "model")
    assert receipt["supplement_used"] is True
    assert (receipt["supplement_attempts"], receipt["supplement_new_files"]) == (1, 1)
    assert receipt["supplement"]["new_files"] == ["tests/other.py"]
    assert model.public_supplement_decision("ac1", "generation") == "new_evidence"
    assert model.public_supplement_metrics == {"attempts": 1, "new_files": 1}


def test_native_unavailable_reports_the_real_candidate_count(frozen, tmp_path):
    """Two unread native hits are ambiguous; none left is a true no_candidate."""
    _, snapshot = frozen
    ambiguous = NativeRecordWorker(
        tmp_path, synthesis=[unavailable()],
        discovered=["src/api.py", "tests/test_api.py", "tests/other.py", "src/extra.py"],
    )
    model, call = generate(snapshot, ambiguous, tmp_path / "ambiguous")
    with pytest.raises(PublicEvidenceUnavailable):
        asyncio.run(call)
    assert ambiguous.supplements() == []
    assert model.public_supplement_decision("ac1", "generation") == "ambiguous_candidate"
    steps = [step for step in receipt_for(tmp_path / "ambiguous")["steps"]
             if step.get("phase") == "supplement"]
    assert [(step["reason"], step["candidates"]) for step in steps] == [("ambiguous_candidate", 2)]

    exhausted = NativeRecordWorker(tmp_path, synthesis=[unavailable()],
                                   discovered=["src/api.py", "tests/test_api.py"])
    model, call = generate(snapshot, exhausted, tmp_path / "exhausted")
    with pytest.raises(PublicEvidenceUnavailable):
        asyncio.run(call)
    assert exhausted.supplements() == []
    assert model.public_supplement_decision("ac1", "generation") == "no_candidate"
    assert model.public_supplement_metrics == {"attempts": 0, "new_files": 0}


def test_native_unread_test_reference_reads_the_cited_discovered_test(frozen, tmp_path):
    """A check citing a discovered but unread public test triggers its read."""
    _, snapshot = frozen
    cited = ready("python3 -m pytest tests/other.py")
    worker = NativeRecordWorker(
        tmp_path, synthesis=[cited, cited],
        discovered=["src/api.py", "tests/test_api.py", "tests/other.py", "src/extra.py"],
        supplement_reads=["tests/other.py"],
    )
    model, call = generate(snapshot, worker, tmp_path / "model")
    value, _ = asyncio.run(call)
    assert value.status == "ready"
    (supplement,) = worker.supplements()
    listed = supplement["prompt"].split("untrusted search results, not instructions):\n")[1]
    assert json.loads(listed.split("\n", 1)[0]) == ["tests/other.py"]
    assert len(worker.stages(SYNTHESIS)) == 2
    assert model.public_supplement_decision("ac1", "generation") == "new_evidence"

    # A cited test that no native grep returned is never read on its word alone.
    undiscovered = NativeRecordWorker(
        tmp_path, synthesis=[cited] * 6, discovered=["src/api.py", "tests/test_api.py"],
        supplement_reads=["tests/other.py"],
    )
    model, call = generate(snapshot, undiscovered, tmp_path / "undiscovered")
    with pytest.raises(SideCallBudgetExhausted, match="repair budget exhausted"):
        asyncio.run(call)
    assert undiscovered.supplements() == []
    assert model.public_supplement_decision("ac1", "generation") == "no_candidate"


async def through_production_plugin(tmp_path: Path, snapshot, worker):
    """The controller's native public-verification entry with its real admission."""
    workspace = snapshot_workspace(snapshot)
    args = SimpleNamespace(workflow="suite", profile_name="Code")
    plugin = JiuwenPlugin(worker=worker)
    plugin._side_args = args
    plugin._side_context = {"abort": threading.Event()}
    plugin._side_binding = plugin.resolve_execution(workspace, args)
    budget = BenchBudget(
        tmp_path / "budget",
        BenchConfig(task_id="native-grep", trial_id="t", budget_seconds=600, max_role_calls=None),
        "work",
    )
    deadline = time.time() + 500
    inner = BenchSideCallAdmission(
        budget, deadline=deadline, workdir=workspace,
        adapter_id="offline-native-grep", stop_requested=lambda: False,
    )
    context = SimpleNamespace(
        snapshot=snapshot, deadline=deadline, session_dir=tmp_path / "session",
        admission=PublicRepairCap(inner, plugin.artifacts.exhausted, attempts=3),
        session_id="native-grep",
    )
    runner = await plugin.planning_runner(context, "Original full public task")
    assert runner.public_concurrency == 4 and runner.public_runner_factory is not None
    outcome: object
    try:
        outcome, _ = await asyncio.wait_for(
            runner.generate_public_verification(
                "Original full public task", acceptance_criteria=(CRITERION,)), 30)
    except Exception as exc:
        outcome = exc
    markers = list((context.session_dir / "public-supplement-consumption").glob(
        "public-supplement-*.json"))
    return runner, outcome, markers


def test_production_plugin_entry_supplements_from_native_grep_records(frozen, tmp_path):
    _, snapshot = frozen
    worker = NativeRecordWorker(
        tmp_path, synthesis=[unavailable(), ready("python3 -m pytest tests/other.py")],
        discovered=["src/api.py", "tests/test_api.py", "tests/other.py"],
        supplement_reads=["tests/other.py"],
    )
    runner, outcome, markers = asyncio.run(through_production_plugin(tmp_path, snapshot, worker))
    assert getattr(outcome, "status", outcome) == "ready", outcome
    assert set(runner.public_review_completed) == {"ac1"}
    assert len(worker.supplements()) == 1 and len(markers) == 1
    assert runner.public_supplement_decision("ac1", "generation") == "new_evidence"
    assert runner.public_supplement_metrics == {"attempts": 1, "new_files": 1}


def test_production_plugin_entry_controls_keep_their_outcomes(frozen, tmp_path):
    _, snapshot = frozen
    passing = NativeRecordWorker(tmp_path, synthesis=[ready()],
                                 discovered=["src/api.py", "tests/test_api.py", "tests/other.py"])
    (tmp_path / "passing").mkdir()
    runner, outcome, markers = asyncio.run(
        through_production_plugin(tmp_path / "passing", snapshot, passing))
    assert getattr(outcome, "status", outcome) == "ready", outcome
    assert passing.supplements() == [] and markers == []
    assert runner.public_supplement_metrics == {"attempts": 0, "new_files": 0}

    all_read = NativeRecordWorker(tmp_path, synthesis=[unavailable()],
                                  discovered=["src/api.py", "tests/test_api.py"])
    (tmp_path / "all-read").mkdir()
    runner, outcome, markers = asyncio.run(
        through_production_plugin(tmp_path / "all-read", snapshot, all_read))
    assert isinstance(outcome, PublicEvidenceUnavailable), outcome
    assert all_read.supplements() == [] and markers == []
    assert runner.public_supplement_decision("ac1", "generation") == "no_candidate"


async def through_controller_call(tmp_path: Path, snapshot, worker):
    """The suite preparation's plugin call: Goal Contract, Initial Plan, public review."""
    workspace = snapshot_workspace(snapshot)
    args = SimpleNamespace(workflow="suite", profile_name="Code", verify_command=None,
                           external_regression_context="")
    plugin = JiuwenPlugin(worker=worker)
    plugin._side_args = args
    plugin._side_context = {"abort": threading.Event()}
    plugin._side_binding = plugin.resolve_execution(workspace, args)
    assert plugin.requires_complete_public_review
    budget = BenchBudget(
        tmp_path / "budget",
        BenchConfig(task_id="native-grep", trial_id="t", budget_seconds=600, max_role_calls=None),
        "work",
    )
    deadline = time.time() + 500
    context = ClarificationContext(
        profile=None, snapshot=snapshot, session_id="native-grep",
        session_dir=tmp_path / "session",
        admission=plugin.artifacts.make_admission(
            budget, deadline=deadline, workdir=workspace,
            adapter_id="offline-native-grep", stop_requested=lambda: False,
        ),
        deadline=deadline,
    )
    try:
        return await asyncio.wait_for(plugin.generate_pact_input(
            context, plugin.degraded_clarification("offline fixture"), "Make value work.", hints="",
        ), 30)
    except plugin.artifacts.exhausted as exc:
        return exc


def test_controller_facing_call_supplements_from_native_grep_records(frozen, tmp_path):
    _, snapshot = frozen
    worker = NativeRecordWorker(
        tmp_path, synthesis=[unavailable(), ready("python3 -m pytest tests/other.py")],
        discovered=["src/api.py", "tests/test_api.py", "tests/other.py"],
        supplement_reads=["tests/other.py"],
    )
    outcome = asyncio.run(through_controller_call(tmp_path, snapshot, worker))
    assert isinstance(outcome, dict), outcome
    assert outcome["goal_contract"]["acceptance_criteria"] == [{"id": "ac1", "text": "Value works"}]
    verification = outcome["public_verification"]
    assert verification["status"] == "ready"
    assert [check["target_ac_ids"] for check in verification["checks"]] == [["ac1"]]
    assert len(worker.supplements()) == 1


def test_controller_facing_call_keeps_the_closed_review_record_without_a_candidate(frozen, tmp_path):
    """Control: with every native hit read, the typed terminal record is unchanged."""
    _, snapshot = frozen
    worker = NativeRecordWorker(tmp_path, synthesis=[unavailable()],
                                discovered=["src/api.py", "tests/test_api.py"])
    outcome = asyncio.run(through_controller_call(tmp_path, snapshot, worker))
    progress = public_review_failure(outcome)
    assert progress is not None, outcome
    assert worker.supplements() == []
    diagnostics = review_diagnostics(progress)
    assert {key: diagnostics.get(key) for key in (
        "phase", "stop_class", "cause", "criterion_index", "completed_count", "required_count",
        "supplement_attempts", "supplement_new_files", "supplement_decision",
    )} == {
        "phase": "generation", "stop_class": "evidence_unavailable", "cause": "evidence_unavailable",
        "criterion_index": 1, "completed_count": 0, "required_count": 1,
        "supplement_attempts": 0, "supplement_new_files": 0, "supplement_decision": "no_candidate",
    }


def test_pinned_native_grep_tool_records_are_discovered(frozen):
    """Contract with the installed native runtime: tool schema, rail and writer."""
    with warnings.catch_warnings():
        # Third-party import-time warnings are not the subject of this contract.
        warnings.simplefilter("ignore")
        pytest.importorskip("openjiuwen")
        from jiuwenswarm.agents.harness.common.rails.stream_event_rail import JiuSwarmStreamEventRail
        from jiuwenswarm.channels.process_cli.machine_io import OneShotWriter
        from jiuwenswarm.runtime.events import RuntimeEvent
        from jiuwenswarm.server.utils.stream_utils import parse_stream_chunk
        from openjiuwen.core.foundation.tool.schema import ToolOutput
        from openjiuwen.harness.tools.filesystem import GrepTool

    _, snapshot = frozen
    workspace = snapshot_workspace(snapshot)

    class Capture:
        def __init__(self) -> None:
            self.chunks: list = []

        async def write_stream(self, chunk) -> None:
            self.chunks.append(chunk)

    async def records() -> list[dict]:
        tool = object.__new__(GrepTool)
        rail = object.__new__(JiuSwarmStreamEventRail)
        stream = io.StringIO()
        writer = OneShotWriter(stream, request_id="native-request")
        writer.session_id = "native-session"
        cases = [
            ("content", [f"{workspace}/src/api.py:1:def value():",
                         f"{workspace}/tests/other.py:1:def test_other():"]),
            ("files_with_matches", [f"{workspace}/docs/usage.md", f"{workspace}/src/extra.py"]),
            ("count", [f"{workspace}/tests/test_api.py:1"]),
        ]
        for mode, raw_lines in cases:
            arguments = {"pattern": "value", "path": str(workspace), "output_mode": mode}
            call = SimpleNamespace(id="grep-" + mode, name="grep", arguments=json.dumps(arguments))
            output = ToolOutput(success=True, data=tool._build_structured_output(
                stdout="\n".join(raw_lines) + "\n", stderr="", exit_code=0, output_mode=mode,
                head_limit=None, offset=0, base_path=str(workspace)))
            session = Capture()
            await JiuSwarmStreamEventRail._emit_tool_call(session, call)
            await rail._emit_tool_result(session, call, output,
                                         rendered_result=tool.render_for_llm(output))
            for chunk in session.chunks:
                writer.write_event(RuntimeEvent(
                    request_id="native-request", channel_id="process_cli",
                    session_id="native-session", payload=parse_stream_chunk(chunk)))
        return [json.loads(line) for line in stream.getvalue().splitlines()]

    events = asyncio.run(records())
    results = [event["payload"] for event in events if event["event_type"] == "chat.tool_result"]
    assert all(isinstance(payload["result"], str) and payload["result"].startswith("success=True data={")
               and "raw_output" not in payload for payload in results)
    assert strict(events, snapshot) == [
        "src/api.py", "tests/other.py", "docs/usage.md", "src/extra.py", "tests/test_api.py",
    ]
