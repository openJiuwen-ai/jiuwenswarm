# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""已投递文件改名 / 移动后按新路径补发（harness S_30 不变量 7 / B_25）。"""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuwenswarm.agents.harness.code.prompt.code_prompt_builder import (
    build_code_system_prompt,
)
from jiuwenswarm.agents.harness.common.prompt.prompt_builder import (
    build_agent_identity_prompt,
)
from jiuwenswarm.agents.harness.common.rails import turn_finalizer_rail
from jiuwenswarm.agents.harness.common.rails.turn_finalizer_rail import (
    TurnFinalizerRail,
    TurnTodoLoader,
    record_turn_artifacts,
)
from jiuwenswarm.agents.harness.common.tools import moved_file_lookup
from jiuwenswarm.agents.harness.common.tools import send_file_to_user as sender
from jiuwenswarm.server.runtime.skill_turbo.execution_contract import capture_delivery

SESSION = "sess-relocate"


def _bind_request(request_id: str, project_dir: Path | None = None) -> None:
    # fixture 与测试体不在同一个 Context，token 无法跨界 reset；每个用例的 Context 用完即弃。
    sender.set_send_file_request_context(
        request_id=request_id, session_id=SESSION, channel_id="officeclaw",
        metadata={"project_dir": str(project_dir)} if project_dir else None,
    )


@pytest.fixture(autouse=True)
def _clean_session(monkeypatch):
    # 机器繁忙时线程可能迟迟得不到调度，不让线上超时影响结果。
    monkeypatch.setattr(sender, "_MOVED_FILE_LOOKUP_TIMEOUT_S", 60.0)
    sender.clear_sent_files_for_session(SESSION)
    yield
    sender.clear_sent_files_for_session(SESSION)


async def _deliver(path: Path, request_id: str = "req-1", project_dir: Path | None = None) -> None:
    _bind_request(request_id, project_dir)
    receipt = await capture_delivery([str(path)], SESSION)
    sender._mark_files_sent(SESSION, [str(path)], receipt)


def _write(path: Path, content: str = "# 导读\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


# -- 查找 --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_renamed_file_is_found_and_settled_by_resend(tmp_path) -> None:
    old = _write(tmp_path / "朗达·拜恩《力量》介绍.md")
    await _deliver(old)
    assert await sender.find_moved_deliveries() == []

    new = old.rename(tmp_path / "朗达·拜恩《力量》介绍_20261202-080426.md")

    assert await sender.find_moved_deliveries() == [os.path.realpath(new)]
    await _deliver(new, "req-2")
    assert await sender.find_moved_deliveries() == []


@pytest.mark.asyncio
async def test_several_renamed_files_are_all_found(tmp_path) -> None:
    files = [_write(tmp_path / f"{index}.md", f"第 {index} 份") for index in range(3)]
    for path in files:
        await _deliver(path)

    moved = [path.rename(tmp_path / f"v2-{path.name}") for path in files]

    assert sorted(await sender.find_moved_deliveries()) == sorted(map(os.path.realpath, moved))


@pytest.mark.asyncio
async def test_rename_back_needs_no_resend(tmp_path) -> None:
    old = _write(tmp_path / "a.md")
    await _deliver(old)
    old.rename(tmp_path / "b.md").rename(old)

    assert await sender.find_moved_deliveries() == []


@pytest.mark.asyncio
async def test_move_to_sibling_directory_is_found_within_the_workspace(tmp_path) -> None:
    old = _write(tmp_path / "draft" / "a.md")
    await _deliver(old, project_dir=tmp_path)
    target = tmp_path / "final" / "a.md"
    target.parent.mkdir()
    old.rename(target)

    assert await sender.find_moved_deliveries() == [os.path.realpath(target)]


@pytest.mark.asyncio
async def test_file_rewritten_after_delivery_is_found_when_renamed_in_a_later_turn(
    tmp_path,
) -> None:
    """云端产物 hook 会在发送之后给文件打标记（B_21 的 PPT），磁盘内容与回执不再一致。"""
    old = _write(tmp_path / "a.pptx", "原始内容")
    await _deliver(old)
    old.write_text("原始内容 + 标记", encoding="utf-8")
    assert await sender.find_moved_deliveries() == []  # 本回合收尾

    new = old.rename(tmp_path / "b.pptx")

    assert await sender.find_moved_deliveries() == [os.path.realpath(new)]


@pytest.mark.asyncio
async def test_resent_version_replaces_the_one_seen_at_the_last_turn_end(tmp_path) -> None:
    old = _write(tmp_path / "a.md", "v1")
    await _deliver(old)
    assert await sender.find_moved_deliveries() == []
    _write(old, "version 2")
    await _deliver(old, "req-2")

    new = old.rename(tmp_path / "b.md")

    assert await sender.find_moved_deliveries() == [os.path.realpath(new)]


@pytest.mark.asyncio
async def test_current_workspace_is_searched_when_the_task_context_is_stale(tmp_path) -> None:
    """会话跨请求换工作区：执行任务的 ContextVar 仍是旧请求，会话态路由已是新请求。"""
    old = _write(tmp_path / "w1" / "a.md")
    await _deliver(old, project_dir=tmp_path / "w1")
    session = _Session()
    session.state[sender._SEND_FILE_ROUTE_SESSION_KEY] = {
        "request_id": "req-2", "session_id": SESSION,
        "metadata": {"project_dir": str(tmp_path / "w2")},
    }
    target = tmp_path / "w2" / "a.md"
    target.parent.mkdir()
    old.rename(target)

    assert await sender.find_moved_deliveries(session=session) == [os.path.realpath(target)]


@pytest.mark.parametrize(("extra_files", "truncated"), [(0, False), (1, True)])
def test_limit_warning_only_when_files_are_left_out(
    tmp_path, monkeypatch, extra_files, truncated
) -> None:
    warnings: list[str] = []
    monkeypatch.setattr(moved_file_lookup, "MAX_SCAN_FILES", 3)
    monkeypatch.setattr(
        moved_file_lookup.logger, "warning", lambda message, *_args: warnings.append(message)
    )
    for index in range(3 + extra_files):
        _write(tmp_path / f"{index}.txt")
    deleted = {"path": str(tmp_path / "a.md"), "size": 1, "mtime_ns": 1, "sha256": "x"}

    assert moved_file_lookup.find_moved_files([deleted]) == []
    assert bool(warnings) is truncated


@pytest.mark.asyncio
async def test_parent_directory_rename_is_found(tmp_path) -> None:
    await _deliver(_write(tmp_path / "out" / "a.md"))

    (tmp_path / "out").rename(tmp_path / "out-v2")

    assert await sender.find_moved_deliveries() == [
        os.path.realpath(tmp_path / "out-v2" / "a.md")
    ]


@pytest.mark.asyncio
async def test_copy_keeping_the_original_is_not_a_move(tmp_path) -> None:
    old = _write(tmp_path / "a.md")
    await _deliver(old)
    shutil.copy2(old, tmp_path / "b.md")

    assert await sender.find_moved_deliveries() == []


@pytest.mark.parametrize(
    ("old_content", "new_content"), [("", ""), ("AAAA", "BBBB")], ids=["empty", "same-size"]
)
@pytest.mark.asyncio
async def test_new_file_with_the_same_attributes_is_not_a_moved_file(
    tmp_path, old_content, new_content
) -> None:
    """CI 实证：删除已投递文件后新建的文件，大小和 mtime（乃至 inode）可以与原文件相同。"""
    old = _write(tmp_path / "a.md", old_content)
    await _deliver(old)
    mtime_ns = old.stat().st_mtime_ns
    old.unlink()
    new = _write(tmp_path / "__init__.py", new_content)
    os.utime(new, ns=(mtime_ns, mtime_ns))
    assert new.stat().st_mtime_ns == mtime_ns

    assert await sender.find_moved_deliveries() == []


@pytest.mark.asyncio
async def test_hidden_directories_are_not_searched(tmp_path) -> None:
    old = _write(tmp_path / "a.md")
    await _deliver(old)
    (tmp_path / ".trash").mkdir()
    old.rename(tmp_path / ".trash" / "a.md")

    assert await sender.find_moved_deliveries() == []


@pytest.mark.asyncio
async def test_slow_or_failed_lookup_degrades_to_empty(tmp_path, monkeypatch) -> None:
    await _deliver(_write(tmp_path / "a.md"))

    def _fail(*_args):
        raise RuntimeError("lookup failed")

    monkeypatch.setattr(sender, "find_moved_files", _fail)
    assert await sender.find_moved_deliveries() == []

    monkeypatch.setattr(sender, "_MOVED_FILE_LOOKUP_TIMEOUT_S", 0.01)
    monkeypatch.setattr(sender, "find_moved_files", lambda *_args: time.sleep(0.5) or ["late"])
    assert await sender.find_moved_deliveries() == []


# -- 回合收尾 ----------------------------------------------------------------------


class _Session:
    def __init__(self) -> None:
        self.frames: list[dict] = []
        self.state: dict[str, object] = {}

    def get_session_id(self) -> str:
        return SESSION

    def get_state(self, key: str) -> object:
        return self.state.get(key)

    async def write_stream(self, schema: object) -> None:
        self.frames.append(getattr(schema, "payload", None))


async def _load_no_todos(_ctx) -> list:
    return []


class _Turn:
    """驱动真实收尾 rail：只替换收尾核对模型与推送通道。"""

    def __init__(self, monkeypatch, *, model_reply: str | None = None) -> None:
        self.prompts: list[dict] = []
        self.sent: list[list[str]] = []
        self.rail = TurnFinalizerRail(todo_loader=TurnTodoLoader(load=_load_no_todos))
        self.ctx = SimpleNamespace(
            inputs=SimpleNamespace(query="记住：所有文档要以时间戳为后缀做版本管理", response=None),
            session=_Session(), exception=None, extra={},
        )

        async def _model(_ctx, _system: str, prompt: str) -> str | None:
            self.prompts.append(json.loads(prompt))
            return model_reply

        async def _send(_toolkit, paths, **_kwargs) -> str:
            receipt = await capture_delivery(paths, SESSION)
            paths, _skipped = sender._partition_sent_files(SESSION, paths, receipt)
            self.sent.append(list(paths))
            sender._mark_files_sent(SESSION, paths, receipt)
            return "成功发送"

        monkeypatch.setattr(turn_finalizer_rail, "call_closing_check_model", _model)
        monkeypatch.setattr(sender.SendFileToolkit, "send_file", _send)

    async def tool(self, name: str = "bash") -> None:
        self.ctx.inputs = SimpleNamespace(tool_name=name, tool_args={}, tool_result="")
        await self.rail.after_tool_call(self.ctx)

    async def finish(self) -> dict:
        await self.rail.after_invoke(self.ctx)
        return self.ctx.session.frames[-1]


@pytest.mark.asyncio
async def test_renamed_markdown_is_resent_without_asking_the_model(tmp_path, monkeypatch) -> None:
    """线上故障：第 1 轮已投递 md，第 2 轮只跑 ``mv``，模型没有重新发送。"""
    old = _write(tmp_path / "力量介绍.md")
    await _deliver(old)
    _bind_request("req-2")
    turn = _Turn(monkeypatch)
    await turn.rail.before_invoke(turn.ctx)
    new = old.rename(tmp_path / "力量介绍_v1.md")
    await turn.tool()

    payload = await turn.finish()

    assert turn.sent == [[os.path.realpath(new)]]
    assert payload["delivery_source"] == "relocated"
    assert payload["auto_delivered_artifacts"] == [os.path.realpath(new)]
    assert turn.prompts == []


@pytest.mark.asyncio
async def test_model_resend_is_not_duplicated(tmp_path, monkeypatch) -> None:
    old = _write(tmp_path / "a.md")
    await _deliver(old)
    _bind_request("req-2")
    turn = _Turn(monkeypatch)
    await turn.rail.before_invoke(turn.ctx)
    new = old.rename(tmp_path / "b.md")
    await turn.tool()
    await _deliver(new, "req-2")  # 模型按提示词自行重新发送
    await turn.tool("send_file_to_user")

    payload = await turn.finish()

    assert turn.sent == []
    assert payload["delivery_source"] == "none"


@pytest.mark.asyncio
async def test_relocated_file_is_sent_even_if_model_selects_nothing(tmp_path, monkeypatch) -> None:
    old = _write(tmp_path / "a.md")
    await _deliver(old)
    _bind_request("req-2")
    turn = _Turn(monkeypatch, model_reply=json.dumps({"todo_verdicts": [], "deliver": []}))
    await turn.rail.before_invoke(turn.ctx)
    new = old.rename(tmp_path / "b.md")
    draft = _write(tmp_path / "draft.docx", "独立草稿内容")  # 与已投递文件内容不同，避免同内容副本收敛
    record_turn_artifacts(turn.ctx, "bash", [str(draft)])
    await turn.tool()

    payload = await turn.finish()

    assert turn.sent == [[os.path.realpath(new)]]
    assert [item["path"] for item in turn.prompts[0]["candidates"]] == [str(draft)]
    assert payload["delivery_source"] == "relocated"


@pytest.mark.asyncio
async def test_failed_turn_leaves_resend_to_the_next_turn(tmp_path, monkeypatch) -> None:
    old = _write(tmp_path / "a.md")
    await _deliver(old)
    _bind_request("req-2")
    failed = _Turn(monkeypatch)
    await failed.rail.before_invoke(failed.ctx)
    new = old.rename(tmp_path / "b.md")
    await failed.tool()
    failed.ctx.exception = RuntimeError("model unavailable")
    assert (await failed.finish())["outcome"] == "failed"
    assert failed.sent == []

    _bind_request("req-3")
    following = _Turn(monkeypatch)
    await following.rail.before_invoke(following.ctx)
    await following.finish()

    assert following.sent == [[os.path.realpath(new)]]


@pytest.mark.asyncio
async def test_contract_governed_turn_does_not_resend(tmp_path, monkeypatch) -> None:
    old = _write(tmp_path / "a.md")
    await _deliver(old)
    turn = _Turn(monkeypatch)
    await turn.rail.before_invoke(turn.ctx)
    old.rename(tmp_path / "b.md")
    monkeypatch.setattr(turn_finalizer_rail, "_is_contract_governed", lambda: True)

    await turn.finish()

    assert turn.sent == []


# -- 提示词 ------------------------------------------------------------------------


def test_delivery_prompts_cover_renaming_files_already_sent() -> None:
    chinese = build_agent_identity_prompt("cn")
    assert "已发送过的文件被改名或移动后（用新路径重新发送）" in chinese
    assert "从后续生成的文件开始应用，不要改动已发送的文件" in chinese
    for english in (build_agent_identity_prompt("en"), build_code_system_prompt()):
        assert "After a file that was already sent has been renamed or moved" in english
        assert "asks you to remember a naming rule" in english
