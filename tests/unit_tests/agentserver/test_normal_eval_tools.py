"""Regression coverage for unattended Normal tools on AgentOS."""

import asyncio

import pytest
from openjiuwen.core.sys_operation.sys_operation import SysOperation
from openjiuwen.core.sys_operation import SysOperationCard, OperationMode

from jiuwenswarm.server.runtime.agent_adapter import interface_minimal as adapter


@pytest.fixture
def sandbox(monkeypatch):
    monkeypatch.setattr(adapter, "is_eval_mode", lambda: True)
    monkeypatch.setenv("JIUWENSWARM_EVAL_FILE_RECOVERY", "1")
    monkeypatch.delenv("BASH_TOOL_MAX_TIMEOUT_SECONDS", raising=False)
    monkeypatch.delenv("BASH_TOOL_MAX_OUTPUT_CHARS", raising=False)
    op = SysOperation(SysOperationCard(id="normal-eval-tools", mode=OperationMode.LOCAL))
    return {t.card.name: t for t in adapter._build_session_tools(op, lambda: [], sandboxed=True)}


def test_eval_tools_are_scoped_to_sandbox(sandbox, monkeypatch):
    assert "one reproducible script" in adapter._EVAL_FILE_GUIDANCE
    assert "job_id" in sandbox["bash"].card.input_params["properties"]
    assert "retry_id" in sandbox["write_file"].card.input_params["properties"]
    assert "skill" not in sandbox
    local = adapter._build_session_tools(None, lambda: [])
    assert "job_id" not in local[0].card.input_params["properties"]
    monkeypatch.setattr(adapter, "is_eval_mode", lambda: False)
    ordinary = adapter._build_session_tools(None, lambda: [], sandboxed=True)
    assert type(ordinary[0]) is adapter._NormalBashTool
    assert type(ordinary[1]) is adapter.ReadFileTool
    assert "retry_id" not in ordinary[-2].card.input_params["properties"]


@pytest.mark.asyncio
async def test_long_command_polled_without_reexecution(sandbox, monkeypatch):
    shell = sandbox["bash"]
    event = asyncio.Event()
    calls = []

    async def execute(inputs, kwargs):
        calls.append(inputs)
        await event.wait()
        return adapter.ToolOutput(success=True, data={"content": "finished"})

    original = shell._poll
    waits = []

    async def poll(key, wait):
        waits.append(wait)
        return await original(key, 1 if event.is_set() else 0)

    monkeypatch.setattr(shell, "_execute", execute)
    monkeypatch.setattr(shell, "_poll", poll)
    try:
        first = await shell.invoke({"command": "sleep 40"})
        assert "job_id" in first.data["content"]
        key, = shell._jobs
        assert not (await shell.invoke({"job_id": key, "command": "other"})).success
        await shell.invoke({"command": "sleep 40"})
        event.set()
        done = await shell.invoke({"command": "", "job_id": key})
        assert done.data["content"] == "finished"
        assert len(calls) == 1 and calls[0]["timeout"] == 600
        assert waits == [20, 3, 5]
        assert not (await shell.invoke({"command": "", "job_id": key})).success
    finally:
        await shell.close_jobs()


@pytest.mark.asyncio
async def test_pending_shell_cancelled_at_end(sandbox):
    shell = sandbox["bash"]
    pending = asyncio.create_task(asyncio.Event().wait())
    shell._jobs["pending"] = (("cmd", ".", "auto"), pending)
    await shell.close_jobs()
    assert pending.cancelled()
    assert not shell._jobs


def test_shell_output_retains_error_and_exit_code(sandbox):
    shell = sandbox["bash"]
    raw = "Command: probe\nStdout: start" + "x" * 80_000 + "end\n\nStderr: missing input\nExit Code: 7"
    result = adapter.ToolOutput(success=False, data={"content": raw}, error=raw)
    result._normal_command = "probe"
    clipped = shell._clip(result, 50000)
    assert clipped.error == clipped.data["content"]
    assert len(clipped.error) < 50100 and "start" in clipped.error
    assert clipped.error.endswith("end\n\nStderr: missing input\nExit Code: 7")


@pytest.mark.asyncio
async def test_retry_requires_full_read_and_unchanged_file(sandbox, tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter import normal_file_recovery as files

    monkeypatch.setattr(files, "get_project_root", lambda: str(tmp_path))
    path = tmp_path / "example.txt"
    path.write_text("one\ntwo\nthree\n", encoding="utf8")
    key = {"file_path": str(path)}
    writer, reader = sandbox["write_file"], sandbox["read_file"]
    try:
        result = await writer.invoke({**key, "content": "replacement"})
        assert not result.success and reader.draft, result
        retry = {**key, "retry_id": reader.draft.key}
        assert not (await writer.invoke(retry)).success
        assert (await reader.invoke({**key, "limit": 1})).success
        assert not (await writer.invoke(retry)).success
        assert (await reader.invoke({**key, "offset": 1})).success
        assert reader.draft.complete
        path.write_text("updated by another operation", encoding="utf8")
        assert not (await writer.invoke(retry)).success
        assert path.read_text(encoding="utf8") == "updated by another operation"
    finally:
        files.fs._FILE_READ_REGISTRY.pop(str(path), None)


@pytest.mark.asyncio
async def test_successful_model_call_resets_retry_budget(monkeypatch):
    from types import SimpleNamespace

    rail = adapter._EvaluationModelRail()
    rail.transient_retry_count = 2

    async def after(self, ctx):
        pass

    monkeypatch.setattr(adapter.ModelAnomalyDetectionRail, "after_model_call", after)
    await rail.after_model_call(SimpleNamespace(exception=ValueError("failed")))
    assert rail.transient_retry_count == 2
    await rail.after_model_call(SimpleNamespace(exception=None))
    assert rail.transient_retry_count == 0


@pytest.mark.asyncio
async def test_short_rate_limit_override_is_scoped(monkeypatch):
    from types import SimpleNamespace

    rail = adapter._EvaluationModelRail()
    base = rail.transient_max_retries, rail.transient_base_delay_seconds
    seen = []

    async def fail(self, ctx):
        seen.append((self.transient_max_retries, self.transient_base_delay_seconds))
        raise RuntimeError("aborted")

    monkeypatch.setattr(adapter.ModelAnomalyDetectionRail, "on_model_exception", fail)
    for code in ("1302", "quota"):
        exc = RuntimeError("provider")
        exc.status_code = 429
        exc.code = code
        with pytest.raises(RuntimeError, match="aborted"):
            await rail.on_model_exception(SimpleNamespace(exception=exc))
        assert (rail.transient_max_retries, rail.transient_base_delay_seconds) == base
    assert seen[0][0] == 5 and 0.25 <= seen[0][1] <= 0.75
    assert seen[1] == base


def test_fallback_only_uses_trusted_agentos_eval_directory(sandbox, monkeypatch, tmp_path):
    monkeypatch.setattr(adapter, "AGENTOS_DEFAULT_WORKSPACE", str(tmp_path))
    monkeypatch.setattr(adapter, "is_agentos_runtime", lambda: True)
    project = tmp_path / "project"
    project.mkdir()
    path = str(project)
    assert adapter._evaluation_root({"cwd": path, "trusted_dirs": [path]}) == path
    assert adapter._evaluation_root({"cwd": path}) is None
    for invalid in (tmp_path, tmp_path.parent, project / "..", project / "missing"):
        assert adapter._evaluation_root({"cwd": str(invalid), "trusted_dirs": [str(invalid)]}) is None
    monkeypatch.setattr(adapter, "is_eval_mode", lambda: False)
    assert adapter._evaluation_root({"cwd": path, "trusted_dirs": [path]}) is None


@pytest.mark.asyncio
async def test_draft_can_be_applied_only_once(sandbox, tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter import normal_file_recovery as files

    monkeypatch.setattr(files, "get_project_root", lambda: str(tmp_path))
    target = tmp_path / "draft.md"
    target.write_text("alpha\nbeta\n", encoding="utf8")
    key = {"file_path": str(target)}
    writer, reader = sandbox["write_file"], sandbox["read_file"]
    try:
        assert not (await writer.invoke({**key, "content": "verified"})).success
        args = {**key, "retry_id": reader.draft.key}
        assert not (await writer.invoke({**args, "content": "unrelated"})).success
        assert (await reader.invoke(key)).success
        assert (await writer.invoke(args)).success
        assert not (await writer.invoke(args)).success
        assert target.read_text(encoding="utf8") == "verified"
    finally:
        files.fs._FILE_READ_REGISTRY.pop(str(target), None)


@pytest.mark.asyncio
async def test_eval_direct_edit_scoped_and_does_not_enable_overwrite(sandbox, tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter import normal_file_recovery as files

    monkeypatch.setattr(files, "get_project_root", lambda: str(tmp_path))
    target = tmp_path / "direct-edit.txt"
    target.write_text("head\ntarget\ntail\n", encoding="utf8")
    edit = sandbox["edit_file"]
    assert edit.direct_edit
    result = await edit.invoke({"file_path": str(target), "old_string": "target", "new_string": "changed"})
    assert result.success, result.error
    assert target.read_text(encoding="utf8") == "head\nchanged\ntail\n"
    assert not (await sandbox["write_file"].invoke({"file_path": str(target), "content": "overwrite"})).success
    assert target.read_text(encoding="utf8") == "head\nchanged\ntail\n"


def test_eval_direct_edit_rejects_large_binary_and_outside_files(sandbox, tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter import normal_file_recovery as files

    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.setattr(files, "get_project_root", lambda: str(root))
    editor = sandbox["edit_file"]
    for name,content in [("large.txt", "x" * (512 * 1024 + 1)), ("image.png", "text")]:
        target = root / name
        target.write_text(content, encoding="utf8")
        assert not editor._can_edit_unread(str(target))
    outside = tmp_path / "outside.txt"
    outside.write_text("text", encoding="utf8")
    assert not editor._can_edit_unread(str(outside))
    assert not editor._can_edit_unread(str(root))
