# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""TurnFinalizerRail 骨架：after_invoke 发 turn.complete 的最小判定（S3 契约 §5.2）。"""

from __future__ import annotations

import asyncio
import importlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from openjiuwen.core.single_agent.interrupt.state import INTERRUPTION_KEY
from openjiuwen.harness.schema.task import TodoStatus

from jiuwenswarm.agents.harness.common.rails import turn_finalizer_rail
from jiuwenswarm.agents.harness.common.rails.explicit_attachment_delivery import (
    AttachmentWriteRail,
    accept_delegated_attachment_writes,
    collect_delegated_attachment_writes,
)
from jiuwenswarm.agents.harness.common.rails.turn_finalizer_rail import (
    TODO_TOOL_NAMES,
    TURN_COMPLETE_STREAM_TYPE,
    TurnFinalizerRail,
    TurnTodoCompleter,
    TurnTodoLoader,
    bind_turn_request,
    record_turn_artifacts,
    reset_turn_request,
)
from jiuwenswarm.agents.harness.common.tools.send_file_to_user import DirectDelivery

# 适配层装配（J2）：三处装配点共用同一 rail，待办读写入口各不相同。
from jiuwenswarm.server.runtime.agent_adapter.interface_code import (
    JiuwenSwarmCodeAdapter,
)
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
    JiuWenSwarmDeepAdapter,
    _RailBuildInfo,
)
from jiuwenswarm.server.runtime.agent_adapter.interface_flash import (
    JiuwenSwarmFlashAdapter,
)
from jiuwenswarm.server.runtime.skill_turbo.execution_contract import capture_delivery


class _FakeSession:
    def __init__(self, *, interrupted: object = None) -> None:
        self.frames: list[tuple[str, dict]] = []
        self.interrupted = interrupted

    def get_session_id(self) -> str:
        return "sess-turn"

    def get_state(self, key: str) -> object:
        if key != INTERRUPTION_KEY:
            return None  # 其余会话态键（请求事实镜像等）默认未写入
        return self.interrupted

    async def write_stream(self, schema: object) -> None:
        self.frames.append((str(getattr(schema, "type", "")), getattr(schema, "payload", None)))


def _row(todo_id: str, status: TodoStatus, *, persistent: bool = False) -> SimpleNamespace:
    meta = {"persistent": True} if persistent else None
    return SimpleNamespace(id=todo_id, content=f"任务 {todo_id}", status=status, meta_data=meta)


class _Loader:
    def __init__(self, rows: list | None, *, error: Exception | None = None) -> None:
        self.rows = rows
        self.error = error
        self.calls = 0

    async def load(self, ctx) -> list | None:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.rows

    def as_loader(self) -> TurnTodoLoader:
        return TurnTodoLoader(load=self.load)


def _ctx(*, query: str = "你好", rows: list | None = None, interrupted: object = None,
         error: Exception | None = None, raw_query: str | None = None):
    loader = _Loader(rows, error=error)
    rail = TurnFinalizerRail(todo_loader=loader.as_loader())
    session = _FakeSession(interrupted=interrupted)
    inputs = SimpleNamespace(query=query, response=None)
    if raw_query is not None:
        inputs.run_context = SimpleNamespace(extra={"raw_query": raw_query})
    ctx = SimpleNamespace(
        inputs=inputs,
        session=session,
        exception=None,
        extra={},
    )
    return rail, ctx, session, loader


async def _touch(rail: TurnFinalizerRail, ctx, args: dict, result=None) -> None:
    ctx.inputs = SimpleNamespace(tool_name="todo", tool_args=args, tool_result=result)
    await rail.after_tool_call(ctx)


async def _run(rail: TurnFinalizerRail, ctx) -> dict:
    await rail.before_invoke(ctx)
    await rail.after_invoke(ctx)
    return ctx.session.frames[-1][1]


@pytest.mark.asyncio
async def test_new_question_without_todos_emits_no_todos() -> None:
    rail, ctx, session, _ = _ctx(rows=[])
    payload = await _run(rail, ctx)

    assert session.frames == [(TURN_COMPLETE_STREAM_TYPE, payload)]
    assert payload["outcome"] == "no_todos"
    assert payload["unfinished_todo_ids"] == []
    assert payload["todo_verdicts"] == []
    assert payload["todo_summary"]["total"] == 0
    assert payload["delivery_source"] == "none"
    assert payload["request_id"]  # 未注入时兜底生成，必填
    assert payload["timestamp"] > 0


@pytest.mark.asyncio
async def test_new_question_ignores_leftover_todos() -> None:
    # flash 不切代际：上一轮遗留的未完成待办不属于本回合集合。
    rail, ctx, _, _ = _ctx(rows=[_row("leftover", TodoStatus.PENDING)])
    payload = await _run(rail, ctx)

    assert payload["outcome"] == "no_todos"
    assert payload["todo_summary"]["total"] == 0


@pytest.mark.asyncio
async def test_touched_todo_completed_emits_completed() -> None:
    rail, ctx, _, _ = _ctx(rows=[_row("t1", TodoStatus.COMPLETED), _row("t9", TodoStatus.PENDING)])
    await rail.before_invoke(ctx)
    await _touch(rail, ctx, {"action": "modify", "todos": [{"id": "t1", "status": "completed"}]})
    await rail.after_invoke(ctx)
    payload = ctx.session.frames[-1][1]

    assert payload["outcome"] == "completed"
    assert payload["unfinished_todo_ids"] == []
    assert payload["todo_verdicts"] == [
        {"todo_id": "t1", "verdict": "completed", "source": "model", "reason": "模型已打卡 completed"}
    ]
    assert payload["todo_summary"] == {
        "total": 1, "completed": 1, "in_progress": 0, "pending": 0, "cancelled": 0
    }


@pytest.mark.asyncio
async def test_touched_todo_unfinished_emits_closed_unconfirmed() -> None:
    rail, ctx, _, _ = _ctx(rows=[
        _row("t1", TodoStatus.COMPLETED),
        _row("t2", TodoStatus.IN_PROGRESS),
        _row("t3", TodoStatus.CANCELLED),
    ])
    await rail.before_invoke(ctx)
    await _touch(rail, ctx, {"action": "create"}, result={"todos": [{"id": "t1"}, {"id": "t2"}, {"id": "t3"}]})
    await rail.after_invoke(ctx)
    payload = ctx.session.frames[-1][1]

    assert payload["outcome"] == "closed_unconfirmed"
    assert payload["unfinished_todo_ids"] == ["t2"]
    assert [v["todo_id"] for v in payload["todo_verdicts"]] == ["t1", "t2"]
    assert payload["todo_verdicts"][1]["verdict"] == "unconfirmed"
    assert payload["todo_summary"] == {
        "total": 3, "completed": 1, "in_progress": 1, "pending": 0, "cancelled": 1
    }


@pytest.mark.asyncio
async def test_read_only_todo_actions_are_not_tracked() -> None:
    rail, ctx, _, _ = _ctx(rows=[_row("t1", TodoStatus.PENDING)])
    await rail.before_invoke(ctx)
    await _touch(rail, ctx, '{"action": "list"}', result='{"todos": [{"id": "t1"}]}')
    await rail.after_invoke(ctx)

    assert ctx.session.frames[-1][1]["outcome"] == "no_todos"


@pytest.mark.asyncio
async def test_resume_query_includes_disk_unfinished() -> None:
    rail, ctx, _, loader = _ctx(query="继续", rows=[
        _row("t5", TodoStatus.IN_PROGRESS),
        _row("t6", TodoStatus.PENDING, persistent=True),
    ])
    payload = await _run(rail, ctx)

    assert loader.calls == 2  # before_invoke 快照 + 收尾读盘
    assert payload["outcome"] == "closed_unconfirmed"
    assert payload["unfinished_todo_ids"] == ["t5"]


@pytest.mark.asyncio
async def test_is_supplement_request_is_resume_turn() -> None:
    token = bind_turn_request(request_id="req-1", is_supplement=True)
    try:
        rail, ctx, _, _ = _ctx(query="补充说明：用红色", rows=[_row("t5", TodoStatus.PENDING)])
        payload = await _run(rail, ctx)
    finally:
        reset_turn_request(token)

    assert payload["request_id"] == "req-1"
    assert payload["outcome"] == "closed_unconfirmed"
    assert payload["unfinished_todo_ids"] == ["t5"]


@pytest.mark.asyncio
async def test_enveloped_resume_query_uses_raw_query() -> None:
    """文本请求的 query 是适配层包装信封：续跑判定要读 run_context.extra["raw_query"]。"""
    envelope = "用户请求：继续\n\n[对话历史] 上一轮的任务还没做完，请基于上述上下文继续执行。"
    rail, ctx, _, loader = _ctx(
        query=envelope, raw_query="继续", rows=[_row("t5", TodoStatus.IN_PROGRESS)]
    )
    payload = await _run(rail, ctx)

    assert loader.calls == 2  # 续跑：before_invoke 快照 + 收尾读盘
    assert payload["outcome"] == "closed_unconfirmed"
    assert payload["unfinished_todo_ids"] == ["t5"]


@pytest.mark.asyncio
async def test_enveloped_query_without_raw_query_is_new_question() -> None:
    """信封里没有 raw_query 时按新问题处理，不加载历史未完成集合。"""
    envelope = "用户请求：继续\n\n[对话历史] 上一轮的任务还没做完，请基于上述上下文继续执行。"
    rail, ctx, _, loader = _ctx(query=envelope, rows=[_row("t5", TodoStatus.IN_PROGRESS)])
    payload = await _run(rail, ctx)

    assert loader.calls == 1  # 只有 before_invoke 快照
    assert payload["outcome"] == "no_todos"


@pytest.mark.asyncio
async def test_interrupted_turn_emits_nothing() -> None:
    rows = [_row("t5", TodoStatus.PENDING)]
    interrupted = {"reason": "ask_user"}
    rail, ctx, session, loader = _ctx(query="继续", rows=rows, interrupted=interrupted)
    await rail.before_invoke(ctx)
    await rail.after_invoke(ctx)

    assert session.frames == []
    assert loader.calls == 1  # 只有 before_invoke 快照，收尾未读盘


@pytest.mark.asyncio
async def test_cancelled_turn_skips_closing_writes_and_delivery(monkeypatch) -> None:
    """用户停止（回合任务被 cancel）后 AFTER_INVOKE 仍触发，但不得再做收尾动作。"""
    rows = [_row("t1", TodoStatus.IN_PROGRESS)]
    rail, ctx, session, loader = _ctx(query="继续", rows=rows)
    writes: list[list[str]] = []
    rail.todo_completer = _fake_completer(writes)
    pushes: list[list[str]] = []

    async def _send(paths: list[str], **_kwargs) -> DirectDelivery:
        pushes.append(list(paths))
        return DirectDelivery(sent=list(paths), detail="ok")

    monkeypatch.setattr(turn_finalizer_rail, "send_files_directly", _send)
    await rail.before_invoke(ctx)
    await _call_tool(rail, ctx, "write_file", {"path": "report.docx"}, {"success": True})
    record_turn_artifacts(ctx, "write_file", ["report.docx"])
    _fake_model(monkeypatch, [], None)

    started = asyncio.Event()
    gate = asyncio.Event()

    async def _cancelled_round() -> None:
        started.set()
        try:
            await gate.wait()  # 回合进行中用户停止：任务在此被 cancel
        except asyncio.CancelledError:
            pass
        await rail.after_invoke(ctx)  # 取消后钩子仍会执行

    task = asyncio.create_task(_cancelled_round())
    await started.wait()
    task.cancel()
    await task

    assert writes == []
    assert pushes == []
    assert session.frames == []
    assert loader.calls == 1  # 收尾连待办读盘都不做


@pytest.mark.asyncio
async def test_model_exception_then_recovery_is_not_failed() -> None:
    rail, ctx, session, _ = _ctx(rows=[])
    await rail.before_invoke(ctx)
    ctx.exception = RuntimeError("temporary")
    await rail.on_model_exception(ctx)
    ctx.exception = None
    ctx.inputs = SimpleNamespace(response=SimpleNamespace(content="ok"))
    await rail.after_model_call(ctx)
    ctx.inputs = SimpleNamespace(query="你好", response=None)
    await rail.after_invoke(ctx)

    assert session.frames[-1][1]["outcome"] == "no_todos"


@pytest.mark.asyncio
async def test_terminal_model_exception_emits_failed() -> None:
    rail, ctx, session, loader = _ctx(rows=[_row("t5", TodoStatus.PENDING)])
    await rail.before_invoke(ctx)
    ctx.exception = RuntimeError("retry exhausted")
    await rail.on_model_exception(ctx)
    await rail.after_invoke(ctx)
    payload = session.frames[-1][1]

    assert loader.calls == 0  # 失败路径不读盘
    assert payload["outcome"] == "failed"
    assert payload["error_type"] == "RuntimeError"
    assert payload["reason"] == "retry exhausted"
    assert payload["unfinished_todo_ids"] == []
    assert payload["todo_verdicts"] == []


@pytest.mark.asyncio
async def test_invoke_exception_without_mark_emits_failed() -> None:
    rail, ctx, session, _ = _ctx(rows=[])
    await rail.before_invoke(ctx)
    ctx.exception = ValueError("engine broken")
    await rail.after_invoke(ctx)

    assert session.frames[-1][1]["outcome"] == "failed"
    assert session.frames[-1][1]["error_type"] == "ValueError"


@pytest.mark.asyncio
async def test_todo_rows_unavailable_emits_nothing() -> None:
    rail, ctx, session, _ = _ctx(rows=None)
    await rail.before_invoke(ctx)
    await rail.after_invoke(ctx)

    rail, ctx, session, _ = _ctx(rows=None, error=OSError("disk"))
    await rail.before_invoke(ctx)
    await rail.after_invoke(ctx)

    assert session.frames == []


@pytest.mark.asyncio
async def test_emits_at_most_once_per_invoke() -> None:
    rail, ctx, session, _ = _ctx(rows=[])
    await rail.before_invoke(ctx)
    await rail.after_invoke(ctx)
    await rail.after_invoke(ctx)

    assert len(session.frames) == 1


def test_rail_shape() -> None:
    rail = TurnFinalizerRail()
    assert rail.priority == 0  # 越大越先执行；取最小值保证排在所有 after_invoke 之后
    assert rail.inherit_to_subagents is False
    assert "todo" in TODO_TOOL_NAMES


# -- 系统直发（S3 契约 §5.4 / J9）-------------------------------------------------


@pytest.fixture
def send_state():
    """隔离 send_file 的会话级去重表，并绑定请求级发送上下文。"""
    module = importlib.import_module("jiuwenswarm.agents.harness.common.tools.send_file_to_user")
    token = module.set_send_file_request_context(
        request_id="req-turn", session_id="sess-turn", channel_id="web"
    )
    module._SENT_FILE_PATHS_BY_SESSION.pop("sess-turn", None)
    yield module
    module._SENT_FILE_PATHS_BY_SESSION.pop("sess-turn", None)
    module.reset_send_file_request_context(token)


async def _turn_with_artifact(tmp_path, name: str, *, mention: bool = True, body: str | None = None):
    """登记一个产物并把本轮正文写进 ctx，返回 (path, rail, ctx, session)。"""
    path = str(tmp_path / name)
    Path(path).write_bytes(b"artifact")
    rail, ctx, session, _ = _ctx(rows=[])
    await rail.before_invoke(ctx)
    record_turn_artifacts(ctx, "bash", [path])
    if body is None:
        body = f"已生成报告：{path}" if mention else "任务已完成。"
    ctx.inputs = SimpleNamespace(response=SimpleNamespace(content=body))
    await rail.after_model_call(ctx)
    return path, rail, ctx, session


def _fake_sender(monkeypatch, calls: list, *, sent: list[str] | None = None) -> None:
    async def _send(paths: list[str], **_kwargs) -> DirectDelivery:
        calls.append(list(paths))
        return DirectDelivery(sent=list(paths) if sent is None else list(sent), detail="ok")

    monkeypatch.setattr(turn_finalizer_rail, "send_files_directly", _send)


@pytest.mark.asyncio
@pytest.mark.parametrize("delegated", [False, True])
async def test_flash_named_text_attachment_is_delivered_without_reply_path(tmp_path, monkeypatch, delegated) -> None:
    from openjiuwen.core.single_agent.rail.base import ToolCallInputs

    path = tmp_path / "delivery.txt"
    path.write_text("report", encoding="utf-8")
    rail, ctx, session, loader = _ctx(query="请生成 delivery.txt 并作为附件发到当前会话。", rows=[])
    rail = TurnFinalizerRail(todo_loader=loader.as_loader(), verify_named_attachments=True)
    ctx.agent = SimpleNamespace(ability_manager=SimpleNamespace(get=lambda name: object()))
    token = bind_turn_request(request_id="req-test", project_dir=str(tmp_path))
    calls = []
    _fake_sender(monkeypatch, calls)
    try:
        await rail.before_invoke(ctx)
        inputs = ToolCallInputs(tool_name="write_file")
        inputs.tool_result = SimpleNamespace(success=True, data={"file_path": str(path)})
        if delegated:
            child = SimpleNamespace(
                inputs=inputs, exception=None, session=SimpleNamespace(get_session_id=lambda: "child"),
            )
            with collect_delegated_attachment_writes("sess-turn") as (parent, writes):
                await AttachmentWriteRail().after_tool_call(child)
            accept_delegated_attachment_writes("sess-turn", parent, writes, {"result_type": "answer"})
        else:
            ctx.inputs = inputs
            await AttachmentWriteRail().after_tool_call(ctx)
        await rail.after_invoke(ctx)
    finally:
        reset_turn_request(token)
    assert calls == [[str(path)]]
    assert session.frames[-1][1]["auto_delivered_artifacts"] == [str(path)]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [
    "ambiguous", "saved_only", "other_target", "disabled", "send_failed", "already_sent", "outside", "cancelled",
])
async def test_flash_named_attachment_safety_and_receipt(tmp_path, monkeypatch, mode) -> None:
    from openjiuwen.core.single_agent.rail.base import ToolCallInputs

    query = "请生成 delivery.txt 并作为附件发送。" if mode != "saved_only" else "仅保存 delivery.txt，不要发送附件。"
    if mode == "other_target":
        query = "请生成 delivery.txt 并作为附件发到飞书。"
    path = tmp_path / "delivery.txt"
    path.write_text("report", encoding="utf-8")
    workspace = tmp_path
    second = tmp_path / "nested"
    second.mkdir()
    (second / path.name).write_text("other", encoding="utf-8")
    if mode == "outside":
        workspace = second
    _, ctx, session, loader = _ctx(query=query, rows=[])
    rail = TurnFinalizerRail(todo_loader=loader.as_loader(), verify_named_attachments=True)
    ctx.agent = SimpleNamespace(ability_manager=SimpleNamespace(get=lambda name: None if mode == "disabled" else object()))
    token = bind_turn_request(request_id="req-test", project_dir=str(workspace))
    calls = []

    async def sender(paths, **kwargs):
        assert kwargs["conversation_only"] is True
        calls.append(paths)
        return DirectDelivery(sent=[], detail="", confirmed=paths if mode == "already_sent" else [])

    monkeypatch.setattr(turn_finalizer_rail, "send_files_directly", sender)
    if mode == "cancelled":
        monkeypatch.setattr(turn_finalizer_rail, "_turn_cancelled", lambda: True)
    try:
        await rail.before_invoke(ctx)
        for item in [path, second / path.name] if mode == "ambiguous" else [path]:
            ctx.inputs = ToolCallInputs(tool_name="write_file")
            ctx.inputs.tool_result = SimpleNamespace(success=True, data={"file_path": str(item)})
            await AttachmentWriteRail().after_tool_call(ctx)
        await rail.after_invoke(ctx)
    finally:
        reset_turn_request(token)
    assert calls == ([[str(path)]] if mode in ("already_sent", "send_failed") else [])
    if mode == "cancelled":
        assert not session.frames
    elif mode in ("disabled", "send_failed", "ambiguous", "outside"):
        assert session.frames[-1][1]["outcome"] == "failed"
        assert "delivery.txt" in session.frames[-1][1]["reason"]
    else:
        assert session.frames[-1][1]["outcome"] == "no_todos"


@pytest.mark.asyncio
async def test_named_attachment_missing_one_file_blocks_success(tmp_path, monkeypatch) -> None:
    _, ctx, session, loader = _ctx(query="请生成 a.txt、b.txt 并作为附件发送。", rows=[])
    rail = TurnFinalizerRail(todo_loader=loader.as_loader(), verify_named_attachments=True)
    ctx.agent = SimpleNamespace(ability_manager=SimpleNamespace(get=lambda name: object()))
    path = tmp_path / "a.txt"
    path.write_text("first", encoding="utf-8")
    calls = []
    _fake_sender(monkeypatch, calls)
    token = bind_turn_request(request_id="req-test", project_dir=str(tmp_path))
    try:
        await rail.before_invoke(ctx)
        turn_finalizer_rail.active_attachment_writes("sess-turn").add(str(path))
        await rail.after_invoke(ctx)
    finally:
        reset_turn_request(token)
    assert calls == [[str(path)]]
    failure = session.frames[-1][1]
    assert failure["outcome"] == "failed"
    assert "b.txt" in failure["reason"] and "a.txt" not in failure["reason"]


@pytest.mark.asyncio
async def test_undelivered_office_artifact_in_body_is_delivered(tmp_path, monkeypatch, send_state) -> None:
    path, rail, ctx, session = await _turn_with_artifact(tmp_path, "年度报告.pptx")
    calls: list[list[str]] = []
    _fake_sender(monkeypatch, calls)

    await rail.after_invoke(ctx)
    payload = session.frames[-1][1]

    assert calls == [[path]]
    assert payload["outcome"] == "no_todos"  # 交付兜底独立于待办结果
    assert payload["delivery_source"] == "fallback"
    assert payload["auto_delivered_artifacts"] == [path]


@pytest.mark.asyncio
async def test_process_artifacts_are_not_delivered(tmp_path, monkeypatch, send_state) -> None:
    script = tmp_path / "build_report.py"
    script.write_text("print(1)", encoding="utf-8")
    image = tmp_path / "page-01.png"
    image.write_bytes(b"png")
    rail, ctx, session, _ = _ctx(rows=[])
    await rail.before_invoke(ctx)
    record_turn_artifacts(ctx, "bash", [str(script), str(image)])
    ctx.inputs = SimpleNamespace(response=SimpleNamespace(content=f"脚本 {script}，渲染图 {image}"))
    await rail.after_model_call(ctx)
    calls: list[list[str]] = []
    _fake_sender(monkeypatch, calls)

    await rail.after_invoke(ctx)
    payload = session.frames[-1][1]

    assert calls == []  # 构建脚本与渲染中间图即使写进正文也不补发
    assert payload["delivery_source"] == "none"
    assert "auto_delivered_artifacts" not in payload


@pytest.mark.asyncio
async def test_artifact_absent_from_body_is_not_delivered(tmp_path, monkeypatch, send_state) -> None:
    _path, rail, ctx, session = await _turn_with_artifact(tmp_path, "报告.docx", mention=False)
    calls: list[list[str]] = []
    _fake_sender(monkeypatch, calls)

    await rail.after_invoke(ctx)

    assert calls == []
    assert session.frames[-1][1]["delivery_source"] == "none"


@pytest.mark.asyncio
async def test_same_version_already_sent_is_not_delivered_again(tmp_path, monkeypatch, send_state) -> None:
    path, rail, ctx, session = await _turn_with_artifact(tmp_path, "报告.xlsx")
    receipt = await capture_delivery([path], "sess-turn")
    send_state._mark_files_sent("sess-turn", [path], receipt)
    calls: list[list[str]] = []
    _fake_sender(monkeypatch, calls)

    await rail.after_invoke(ctx)

    assert calls == []
    assert session.frames[-1][1]["delivery_source"] == "none"


@pytest.mark.asyncio
async def test_regenerated_artifact_is_delivered_as_new_version(tmp_path, monkeypatch, send_state) -> None:
    path, rail, ctx, session = await _turn_with_artifact(tmp_path, "报告.xlsx")
    receipt = await capture_delivery([path], "sess-turn")
    send_state._mark_files_sent("sess-turn", [path], receipt)
    Path(path).write_bytes(b"regenerated")  # 推送后重新生成：算未推送的新版本
    calls: list[list[str]] = []
    _fake_sender(monkeypatch, calls)

    await rail.after_invoke(ctx)

    assert calls == [[path]]
    assert session.frames[-1][1]["auto_delivered_artifacts"] == [path]


@pytest.mark.asyncio
async def test_contract_governed_turn_skips_direct_delivery(tmp_path, monkeypatch, send_state) -> None:
    _path, rail, ctx, session = await _turn_with_artifact(tmp_path, "报告.pdf")
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.skill_turbo.execution_contract.current_turn",
        lambda session=None: SimpleNamespace(contracts={"c1": {"policy": {}}}),
    )
    calls: list[list[str]] = []
    _fake_sender(monkeypatch, calls)

    await rail.after_invoke(ctx)

    assert calls == []  # 交付判定以执行契约为准，不做系统直发
    assert session.frames[-1][1]["delivery_source"] == "none"


@pytest.mark.asyncio
async def test_failed_or_interrupted_turn_does_not_deliver(tmp_path, monkeypatch, send_state) -> None:
    calls: list[list[str]] = []
    _fake_sender(monkeypatch, calls)

    _, rail, ctx, session = await _turn_with_artifact(tmp_path, "报告.pptx")
    ctx.exception = RuntimeError("retry exhausted")
    await rail.on_model_exception(ctx)
    await rail.after_invoke(ctx)
    assert session.frames[-1][1]["outcome"] == "failed"
    assert session.frames[-1][1]["delivery_source"] == "none"

    _, rail, ctx, session = await _turn_with_artifact(tmp_path, "附录.pdf")
    session.interrupted = {"reason": "ask_user"}
    await rail.after_invoke(ctx)
    assert session.frames == []
    assert calls == []


@pytest.mark.asyncio
async def test_delivery_runs_even_when_todo_rows_unavailable(tmp_path, monkeypatch, send_state) -> None:
    path = str(tmp_path / "报告.pptx")
    Path(path).write_bytes(b"artifact")
    rail, ctx, session, _ = _ctx(rows=None)
    await rail.before_invoke(ctx)
    record_turn_artifacts(ctx, "bash", [path])
    ctx.inputs = SimpleNamespace(response=SimpleNamespace(content=f"已生成 {path}"))
    await rail.after_model_call(ctx)
    calls: list[list[str]] = []
    _fake_sender(monkeypatch, calls)

    await rail.after_invoke(ctx)

    assert calls == [[path]]  # 读盘失败只是不发终态帧，已生成的文件照补
    assert session.frames == []


@pytest.mark.asyncio
async def test_delivery_error_does_not_break_turn_end(tmp_path, monkeypatch, send_state) -> None:
    _, rail, ctx, session = await _turn_with_artifact(tmp_path, "报告.pptx")

    async def _boom(paths: list[str]) -> DirectDelivery:
        raise RuntimeError("push channel down")

    monkeypatch.setattr(turn_finalizer_rail, "send_files_directly", _boom)

    await rail.after_invoke(ctx)

    assert session.frames[-1][1]["outcome"] == "no_todos"
    assert session.frames[-1][1]["delivery_source"] == "none"


def test_record_turn_artifacts_keeps_latest_detection_last(tmp_path) -> None:
    first = str(tmp_path / "a.pptx")
    second = str(tmp_path / "b.docx")
    ctx = SimpleNamespace(extra={})

    record_turn_artifacts(ctx, "write_file", [first, second])
    record_turn_artifacts(ctx, "bash", [first])  # a 重新生成：移到登记表末尾
    record_turn_artifacts(ctx, "bash", [])

    artifacts = ctx.extra["_turn_finalizer_artifacts"]
    assert [(item.path, item.tool_name) for item in artifacts.values()] == [
        (second, "write_file"),
        (first, "bash"),
    ]
    assert os.path.normcase(os.path.abspath(first)) in artifacts
    record_turn_artifacts(SimpleNamespace(), "bash", [first])  # 无 extra 的上下文不报错


# -- 收尾核对（S3 契约 §5.2 / J10）------------------------------------------------


def _fake_model(monkeypatch, calls: list[str], reply: str | None, *, error: Exception | None = None) -> None:
    async def _call(ctx, system_prompt: str, user_prompt: str) -> str | None:
        calls.append(user_prompt)
        if error is not None:
            raise error
        return reply

    monkeypatch.setattr(turn_finalizer_rail, "call_closing_check_model", _call)


def _fake_completer(calls: list[list[str]], *, error: Exception | None = None) -> TurnTodoCompleter:
    async def _complete(ctx, todo_ids: list[str]) -> dict:
        calls.append(list(todo_ids))
        if error is not None:
            raise error
        return {"todos": []}

    return TurnTodoCompleter(complete=_complete)


async def _call_tool(rail: TurnFinalizerRail, ctx, tool_name: str, args, result=None) -> None:
    ctx.inputs = SimpleNamespace(tool_name=tool_name, tool_args=args, tool_result=result)
    await rail.after_tool_call(ctx)


@pytest.mark.asyncio
async def test_model_delivery_selection_intersects_candidates(tmp_path, monkeypatch, send_state) -> None:
    report = str(tmp_path / "终稿.pptx")
    draft = str(tmp_path / "草稿.docx")
    outside = str(tmp_path / "not-an-artifact.pdf")
    Path(report).write_bytes(b"final")
    Path(draft).write_bytes(b"draft")
    rail, ctx, session, _ = _ctx(rows=[])
    await rail.before_invoke(ctx)
    record_turn_artifacts(ctx, "bash", [report, draft])
    prompts: list[str] = []
    _fake_model(monkeypatch, prompts, json.dumps({
        "todo_verdicts": [],
        "deliver": [{"path": report, "reason": "用户要的终稿"}, {"path": outside, "reason": "越界"}],
    }))
    sent: list[list[str]] = []
    _fake_sender(monkeypatch, sent)

    await rail.after_invoke(ctx)
    payload = session.frames[-1][1]

    assert sent == [[report]]  # 只发候选集内的路径，越界路径丢弃
    assert payload["delivery_source"] == "model"
    assert payload["auto_delivered_artifacts"] == [report]
    assert len(prompts) == 1  # 同回合只调用一次
    prompt = json.loads(prompts[0])
    assert [item["path"] for item in prompt["candidates"]] == [report, draft]
    assert prompt["candidates"][0]["type"] == ".pptx"
    assert prompt["candidates"][0]["order"] == 0


@pytest.mark.asyncio
async def test_model_empty_delivery_list_is_authoritative(tmp_path, monkeypatch, send_state) -> None:
    path, rail, ctx, session = await _turn_with_artifact(tmp_path, "中间稿.docx")  # 正文提到：兜底会发
    prompts: list[str] = []
    _fake_model(monkeypatch, prompts, json.dumps({"todo_verdicts": [], "deliver": []}))
    sent: list[list[str]] = []
    _fake_sender(monkeypatch, sent)

    await rail.after_invoke(ctx)

    assert sent == []  # 模型给出的空清单是结论，不再兜底
    assert session.frames[-1][1]["delivery_source"] == "none"


@pytest.mark.asyncio
async def test_punctuation_body_with_empty_check_delivers_typed_artifact(
    tmp_path, monkeypatch, send_state
) -> None:
    path, rail, ctx, session = await _turn_with_artifact(
        tmp_path, "随机姓名_20个.xlsx", body=":\n"
    )
    ctx.inputs.query = "做一个表格，内容是20个随机名字"
    prompts: list[str] = []
    _fake_model(monkeypatch, prompts, json.dumps({"todo_verdicts": [], "deliver": []}))
    sent: list[list[str]] = []
    _fake_sender(monkeypatch, sent)

    await rail.after_invoke(ctx)

    # 正文只有冒号时核对模型的空清单不可信，按用户请求类型兜底补发
    assert sent == [[path]]
    assert session.frames[-1][1]["delivery_source"] == "fallback"


@pytest.mark.asyncio
async def test_punctuation_body_with_check_failure_delivers_typed_artifact(
    tmp_path, monkeypatch, send_state
) -> None:
    path, rail, ctx, session = await _turn_with_artifact(
        tmp_path, "随机姓名_20个.xlsx", body=":\n"
    )
    ctx.inputs.query = "做一个表格，内容是20个随机名字"
    _fake_model(monkeypatch, [], None, error=RuntimeError("timeout"))
    sent: list[list[str]] = []
    _fake_sender(monkeypatch, sent)

    await rail.after_invoke(ctx)

    assert sent == [[path]]
    assert session.frames[-1][1]["delivery_source"] == "fallback"


@pytest.mark.asyncio
async def test_punctuation_body_without_type_keyword_does_not_deliver(
    tmp_path, monkeypatch, send_state
) -> None:
    _, rail, ctx, session = await _turn_with_artifact(
        tmp_path, "随机姓名_20个.xlsx", body=":\n"
    )
    ctx.inputs.query = "帮我看看这个"
    _fake_model(monkeypatch, [], json.dumps({"todo_verdicts": [], "deliver": []}))
    sent: list[list[str]] = []
    _fake_sender(monkeypatch, sent)

    await rail.after_invoke(ctx)

    assert sent == []
    assert session.frames[-1][1]["delivery_source"] == "none"


@pytest.mark.asyncio
async def test_punctuation_body_with_keyword_inside_other_word_does_not_deliver(
    tmp_path, monkeypatch, send_state
) -> None:
    _, rail, ctx, session = await _turn_with_artifact(
        tmp_path, "账号安全说明.docx", body=":\n"
    )
    ctx.inputs.query = "帮我看看 password 是不是泄露了"
    _fake_model(monkeypatch, [], json.dumps({"todo_verdicts": [], "deliver": []}))
    sent: list[list[str]] = []
    _fake_sender(monkeypatch, sent)

    await rail.after_invoke(ctx)

    # password 不是 word 类型请求，不能按词内子串误命中兜底直发
    assert sent == []
    assert session.frames[-1][1]["delivery_source"] == "none"


@pytest.mark.asyncio
async def test_punctuation_body_with_english_type_keyword_delivers(
    tmp_path, monkeypatch, send_state
) -> None:
    path, rail, ctx, session = await _turn_with_artifact(
        tmp_path, "年度报告.docx", body=":\n"
    )
    ctx.inputs.query = "Please generate a Word document for the annual report"
    _fake_model(monkeypatch, [], json.dumps({"todo_verdicts": [], "deliver": []}))
    sent: list[list[str]] = []
    _fake_sender(monkeypatch, sent)

    await rail.after_invoke(ctx)

    assert sent == [[path]]
    assert session.frames[-1][1]["delivery_source"] == "fallback"


@pytest.mark.asyncio
async def test_punctuation_body_with_ambiguous_artifacts_does_not_deliver(
    tmp_path, monkeypatch, send_state
) -> None:
    _, rail, ctx, session = await _turn_with_artifact(
        tmp_path, "随机姓名_20个.xlsx", body=":\n"
    )
    second = str(tmp_path / "随机姓名_20个_备份.xlsx")
    Path(second).write_bytes(b"artifact")
    record_turn_artifacts(ctx, "bash", [second])
    ctx.inputs.query = "做一个表格，内容是20个随机名字"
    _fake_model(monkeypatch, [], json.dumps({"todo_verdicts": [], "deliver": []}))
    sent: list[list[str]] = []
    _fake_sender(monkeypatch, sent)

    await rail.after_invoke(ctx)

    # 同类型产物多于一个时保守放弃，避免把中间版本一并发出
    assert sent == []
    assert session.frames[-1][1]["delivery_source"] == "none"


@pytest.mark.asyncio
@pytest.mark.parametrize("reply, error", [("不是 JSON", None), (None, RuntimeError("timeout"))])
async def test_model_failure_falls_back_to_conservative_delivery(
    tmp_path, monkeypatch, send_state, reply, error
) -> None:
    path, rail, ctx, session = await _turn_with_artifact(tmp_path, "报告.pdf")
    _fake_model(monkeypatch, [], reply, error=error)
    sent: list[list[str]] = []
    _fake_sender(monkeypatch, sent)

    await rail.after_invoke(ctx)

    assert sent == [[path]]
    assert session.frames[-1][1]["delivery_source"] == "fallback"


@pytest.mark.asyncio
async def test_model_completed_todo_is_persisted_before_turn_complete(monkeypatch) -> None:
    rail, ctx, session, _ = _ctx(rows=[_row("t1", TodoStatus.IN_PROGRESS)])
    writes: list[list[str]] = []
    rail.todo_completer = _fake_completer(writes)
    await rail.before_invoke(ctx)
    await _touch(rail, ctx, {"action": "modify", "todos": [{"id": "t1", "status": "in_progress"}]})
    _fake_model(monkeypatch, [], json.dumps({
        "todo_verdicts": [{"todo_id": "t1", "verdict": "completed", "reason": "报告已生成并交付"}],
        "deliver": [],
    }))
    monkeypatch.setattr(
        "openjiuwen.harness.tools.todo_store.snapshot_from_result",
        lambda result: SimpleNamespace(todos=[], plan_id="p", revision=1),
    )

    await rail.after_invoke(ctx)

    assert writes == [["t1"]]
    assert [kind for kind, _ in session.frames] == ["todo.updated", TURN_COMPLETE_STREAM_TYPE]
    payload = session.frames[-1][1]
    assert payload["outcome"] == "completed"
    assert payload["unfinished_todo_ids"] == []
    assert payload["todo_verdicts"] == [
        {"todo_id": "t1", "verdict": "completed", "source": "model", "reason": "报告已生成并交付"}
    ]
    assert payload["todo_summary"]["completed"] == 1
    assert payload["todo_summary"]["in_progress"] == 0


@pytest.mark.asyncio
async def test_model_completed_todo_rejected_by_contract_is_unconfirmed(monkeypatch) -> None:
    rail, ctx, session, _ = _ctx(rows=[_row("t1", TodoStatus.IN_PROGRESS)])
    writes: list[list[str]] = []
    rail.todo_completer = _fake_completer(
        writes, error=RuntimeError('[TASK_INCOMPLETE] {"t1": "缺少验收步骤"}')
    )
    await rail.before_invoke(ctx)
    await _touch(rail, ctx, {"action": "modify", "todos": [{"id": "t1", "status": "in_progress"}]})
    _fake_model(monkeypatch, [], json.dumps({
        "todo_verdicts": [{"todo_id": "t1", "verdict": "completed", "reason": "模型认为已完成"}],
        "deliver": [],
    }))

    await rail.after_invoke(ctx)

    assert writes == [["t1"]]
    assert [kind for kind, _ in session.frames] == [TURN_COMPLETE_STREAM_TYPE]  # 未落盘，无 todo.updated
    payload = session.frames[-1][1]
    assert payload["outcome"] == "closed_unconfirmed"
    assert payload["unfinished_todo_ids"] == ["t1"]
    verdict = payload["todo_verdicts"][0]
    assert verdict["verdict"] == "unconfirmed"
    assert verdict["source"] == "model"
    assert "完成检查未通过" in verdict["reason"] and "缺少验收步骤" in verdict["reason"]
    assert payload["todo_summary"]["in_progress"] == 1


@pytest.mark.asyncio
async def test_model_completed_without_engine_is_unconfirmed(monkeypatch) -> None:
    rail, ctx, session, _ = _ctx(rows=[_row("t1", TodoStatus.IN_PROGRESS)])  # 未注入修改引擎
    await rail.before_invoke(ctx)
    await _touch(rail, ctx, {"action": "modify", "todos": [{"id": "t1", "status": "in_progress"}]})
    _fake_model(monkeypatch, [], json.dumps({
        "todo_verdicts": [{"todo_id": "t1", "verdict": "completed", "reason": "done"}],
        "deliver": [],
    }))

    await rail.after_invoke(ctx)

    verdict = session.frames[-1][1]["todo_verdicts"][0]
    assert verdict["verdict"] == "unconfirmed"
    assert "修改引擎未接入" in verdict["reason"]


@pytest.mark.asyncio
async def test_model_unconfirmed_verdict_is_kept_when_evidence_misses(monkeypatch) -> None:
    rail, ctx, session, _ = _ctx(rows=[_row("t1", TodoStatus.PENDING)])
    await rail.before_invoke(ctx)
    await _touch(rail, ctx, {"action": "modify", "todos": [{"id": "t1", "status": "pending"}]})
    _fake_model(monkeypatch, [], json.dumps({
        "todo_verdicts": [{"todo_id": "t1", "verdict": "unconfirmed", "reason": "第二部分未写"}],
        "deliver": [],
    }))
    writes: list[list[str]] = []
    rail.todo_completer = _fake_completer(writes)

    await rail.after_invoke(ctx)

    assert writes == []
    assert session.frames[-1][1]["todo_verdicts"] == [
        {"todo_id": "t1", "verdict": "unconfirmed", "source": "model", "reason": "第二部分未写"}
    ]


@pytest.mark.asyncio
async def test_model_unconfirmed_verdict_wins_over_read_file_evidence(monkeypatch) -> None:
    # 模型明确判未完成时，普通工具成功（如 read_file）不能把待办改判 completed。
    rail, ctx, session, _ = _ctx(rows=[_row("t1", TodoStatus.IN_PROGRESS)])
    await rail.before_invoke(ctx)
    await _touch(rail, ctx, {"action": "modify", "todos": [{"id": "t1", "status": "in_progress"}]})
    await _call_tool(rail, ctx, "read_file", {"path": "main.py"}, {"success": True})
    _fake_model(monkeypatch, [], json.dumps({
        "todo_verdicts": [
            {"todo_id": "t1", "verdict": "unconfirmed", "reason": "尚未修改代码、尚未运行测试"}
        ],
        "deliver": [],
    }))
    writes: list[list[str]] = []
    rail.todo_completer = _fake_completer(writes)

    await rail.after_invoke(ctx)

    payload = session.frames[-1][1]
    assert writes == []
    assert payload["todo_verdicts"] == [
        {"todo_id": "t1", "verdict": "unconfirmed", "source": "model", "reason": "尚未修改代码、尚未运行测试"}
    ]
    assert payload["outcome"] == "closed_unconfirmed"


@pytest.mark.asyncio
async def test_sdk_generated_todo_id_is_tracked_on_create(monkeypatch) -> None:
    from openjiuwen.harness.tools.todo_store import TodoResult

    rail, ctx, session, loader = _ctx(rows=[_row("old", TodoStatus.COMPLETED)])
    await rail.before_invoke(ctx)
    result = TodoResult({
        "message": "Successfully created 1 task(s):\n  [ ] task_id: sdk-1 , content: 新任务"
    })
    await _touch(rail, ctx, {"action": "create", "todos": [{"content": "新任务"}]}, result=result)
    # create 整表重建：落盘只剩本轮新建项。
    loader.rows = [_row("sdk-1", TodoStatus.IN_PROGRESS)]
    _fake_model(monkeypatch, [], json.dumps({"todo_verdicts": [], "deliver": []}))

    await rail.after_invoke(ctx)

    payload = session.frames[-1][1]
    assert payload["outcome"] == "closed_unconfirmed"
    assert payload["unfinished_todo_ids"] == ["sdk-1"]


def test_process_artifact_treats_hidden_data_root_as_trusted(tmp_path, monkeypatch) -> None:
    root = tmp_path / ".jiuwenswarm"
    monkeypatch.setattr(turn_finalizer_rail, "_workspace_root", lambda: str(root))
    deliverable = str(root / "workspace_default" / "agent" / "jiuwenclaw_workspace" / "report.pptx")
    nested = str(root / "workspace_default" / "agent" / ".tmp" / "report.pptx")
    outside = str(tmp_path / ".cache" / "report.pptx")

    assert not turn_finalizer_rail._is_process_artifact(deliverable)
    assert turn_finalizer_rail._is_process_artifact(nested)
    assert turn_finalizer_rail._is_process_artifact(outside)


@pytest.mark.asyncio
async def test_evidence_unique_ownership_completes_without_model(monkeypatch) -> None:
    rail, ctx, session, _ = _ctx(rows=[_row("t1", TodoStatus.IN_PROGRESS)])
    writes: list[list[str]] = []
    rail.todo_completer = _fake_completer(writes)
    await rail.before_invoke(ctx)
    await _touch(rail, ctx, {"action": "modify", "todos": [{"id": "t1", "status": "in_progress"}]})
    await _call_tool(rail, ctx, "write_file", {"path": "report.md"}, {"success": True})
    _fake_model(monkeypatch, [], None)  # 模型不可用：只剩证据判定

    await rail.after_invoke(ctx)

    assert writes == [["t1"]]
    verdict = session.frames[-1][1]["todo_verdicts"][0]
    assert verdict["verdict"] == "completed"
    assert verdict["source"] == "evidence"
    assert verdict["reason"].startswith("唯一归属")
    assert session.frames[-1][1]["outcome"] == "completed"


@pytest.mark.asyncio
async def test_evidence_unique_ownership_requires_work_after_in_progress(monkeypatch) -> None:
    rows = [_row("t1", TodoStatus.IN_PROGRESS), _row("t2", TodoStatus.PENDING)]
    rail, ctx, session, _ = _ctx(query="继续", rows=rows)
    writes: list[list[str]] = []
    rail.todo_completer = _fake_completer(writes)
    await rail.before_invoke(ctx)
    # 成功工具调用发生在 t2 转进行中之前：属于上一项，不能算到 t2 头上。
    await _call_tool(rail, ctx, "write_file", {"path": "step1.md"}, {"success": True})
    await _touch(rail, ctx, {"action": "modify", "todos": [{"id": "t1", "status": "completed"}]})
    await _touch(rail, ctx, {"action": "modify", "todos": [{"id": "t2", "status": "in_progress"}]})
    rows[0].status = TodoStatus.COMPLETED
    rows[1].status = TodoStatus.IN_PROGRESS
    _fake_model(monkeypatch, [], None)  # 模型不可用：只剩证据判定

    await rail.after_invoke(ctx)

    assert writes == []
    verdicts = {item["todo_id"]: item for item in session.frames[-1][1]["todo_verdicts"]}
    assert verdicts["t2"]["verdict"] == "unconfirmed"
    assert session.frames[-1][1]["outcome"] == "closed_unconfirmed"


@pytest.mark.asyncio
async def test_evidence_unique_ownership_requires_artifact_after_in_progress(monkeypatch) -> None:
    rows = [_row("t1", TodoStatus.IN_PROGRESS)]
    rail, ctx, session, _ = _ctx(query="继续", rows=rows)
    writes: list[list[str]] = []
    rail.todo_completer = _fake_completer(writes)
    await rail.before_invoke(ctx)
    # 产物在 t1 转进行中之前产出：不能算作 t1 的完成证据。
    record_turn_artifacts(ctx, "bash", ["step0.md"])
    await _touch(rail, ctx, {"action": "modify", "todos": [{"id": "t1", "status": "in_progress"}]})
    _fake_model(monkeypatch, [], None)

    await rail.after_invoke(ctx)

    assert writes == []
    assert session.frames[-1][1]["todo_verdicts"][0]["verdict"] == "unconfirmed"
    assert session.frames[-1][1]["outcome"] == "closed_unconfirmed"


@pytest.mark.asyncio
async def test_evidence_type_match_requires_unique_artifact(monkeypatch) -> None:
    def _row_with_text(todo_id: str, content: str) -> SimpleNamespace:
        return SimpleNamespace(id=todo_id, content=content, status=TodoStatus.IN_PROGRESS, meta_data=None)

    # 两项未完成：不满足「唯一归属」，只看类型匹配。续跑回合才把磁盘未完成项计入本回合集合。
    rows = [_row_with_text("t1", "导出 PPT 演示文稿"), _row_with_text("t2", "整理讲者备注")]
    rail, ctx, session, _ = _ctx(query="继续", rows=rows)
    writes: list[list[str]] = []
    rail.todo_completer = _fake_completer(writes)
    await rail.before_invoke(ctx)
    record_turn_artifacts(ctx, "bash", ["deck.pptx", "notes.docx"])
    _fake_model(monkeypatch, [], None)

    await rail.after_invoke(ctx)

    verdicts = {item["todo_id"]: item for item in session.frames[-1][1]["todo_verdicts"]}
    assert writes == [["t1"]]
    assert verdicts["t1"]["verdict"] == "completed"
    assert verdicts["t1"]["reason"].startswith("类型匹配")
    assert verdicts["t2"]["verdict"] == "unconfirmed"

    rail, ctx, session, _ = _ctx(query="继续", rows=rows)
    await rail.before_invoke(ctx)
    record_turn_artifacts(ctx, "bash", ["deck-a.pptx", "deck-b.pptx"])  # 同类产物不唯一：不命中
    await rail.after_invoke(ctx)
    verdicts = {item["todo_id"]: item for item in session.frames[-1][1]["todo_verdicts"]}
    assert verdicts["t1"]["verdict"] == "unconfirmed"

@pytest.mark.asyncio
async def test_evidence_timing_attributes_only_in_progress_todo(monkeypatch) -> None:
    rows = [_row("t1", TodoStatus.PENDING), _row("t2", TodoStatus.IN_PROGRESS)]
    rail, ctx, session, _ = _ctx(query="继续", rows=rows)
    writes: list[list[str]] = []
    rail.todo_completer = _fake_completer(writes)
    await rail.before_invoke(ctx)
    await _call_tool(rail, ctx, "todo", {"action": "modify", "todos": [{"id": "t2", "status": "in_progress"}]})
    await _call_tool(rail, ctx, "write_file", {"path": "part.md"}, {"success": True})
    await _call_tool(rail, ctx, "bash", {"cmd": "fail"}, {"success": False, "error": "boom"})  # 失败不算
    _fake_model(monkeypatch, [], None)

    await rail.after_invoke(ctx)

    assert writes == [["t2"]]  # t2 转进行中后有成功调用；t1 仍 pending 不归因
    verdicts = {item["todo_id"]: item for item in session.frames[-1][1]["todo_verdicts"]}
    assert verdicts["t2"]["reason"].startswith("时序归因")
    assert verdicts["t1"]["verdict"] == "unconfirmed"
    assert session.frames[-1][1]["outcome"] == "closed_unconfirmed"


@pytest.mark.asyncio
async def test_todo_tool_calls_alone_are_not_evidence(monkeypatch) -> None:
    rail, ctx, session, _ = _ctx(rows=[_row("t1", TodoStatus.IN_PROGRESS)])
    writes: list[list[str]] = []
    rail.todo_completer = _fake_completer(writes)
    await rail.before_invoke(ctx)
    await _call_tool(rail, ctx, "todo", {"action": "modify", "todos": [{"id": "t1", "status": "in_progress"}]})
    _fake_model(monkeypatch, [], None)

    await rail.after_invoke(ctx)

    assert writes == []  # todo 工具是记账，不算「成功的工具调用」
    verdict = session.frames[-1][1]["todo_verdicts"][0]
    assert verdict["verdict"] == "unconfirmed"
    assert "模型核对不可用" in verdict["reason"]


@pytest.mark.asyncio
async def test_model_not_called_when_nothing_to_check(monkeypatch) -> None:
    rail, ctx, session, _ = _ctx(rows=[_row("t1", TodoStatus.COMPLETED)])  # 续跑回合只计入未完成项
    prompts: list[str] = []
    _fake_model(monkeypatch, prompts, "{}")

    payload = await _run(rail, ctx)

    assert prompts == []  # 无未完成待办且无候选集：不调用模型
    assert payload["outcome"] == "no_todos"


def test_parse_closing_check_drops_invalid_entries() -> None:
    raw = json.dumps({
        "todo_verdicts": [
            {"todo_id": "t1", "verdict": "Completed", "reason": "ok"},
            {"todo_id": "zz", "verdict": "completed"},  # 不在本回合集合
            {"todo_id": "t2", "verdict": "bogus"},  # 非法枚举
            "junk",
        ],
        "deliver": [{"path": "a.docx", "reason": "final"}, {"reason": "no path"}, "junk"],
    })

    check = turn_finalizer_rail.parse_closing_check(raw, ["t1", "t2"])

    assert check is not None
    assert check.verdicts == {"t1": ("completed", "ok")}
    assert check.deliver == [("a.docx", "final")]
    assert turn_finalizer_rail.parse_closing_check("not json", ["t1"]) is None
    assert turn_finalizer_rail.parse_closing_check('{"foo": 1}', ["t1"]) is None


# ── J2：deep / code 适配层装配 ──────────────────────────────────────────────


class _TodoToolStub:
    def __init__(self, action: str | None = None, *, rows: list | None = None,
                 error: Exception | None = None) -> None:
        self._todo_action = action
        self.rows = rows or []
        self.error = error
        self.calls: list[tuple[dict, object]] = []

    async def load_todos(self, session_id: str) -> list:
        if self.error is not None:
            raise self.error
        return self.rows

    async def invoke(self, inputs: dict, **kwargs) -> dict:
        self.calls.append((inputs, kwargs.get("session")))
        return {"todos": []}


class _TodoRailStub:
    def __init__(self, tools: list) -> None:
        self.tools = tools

    def _find_todo_tool(self):
        return self.tools[0] if self.tools else None


class _GenerationSession(_FakeSession):
    def __init__(self, token: object) -> None:
        super().__init__()
        self.token = token

    def get_state(self, key: str) -> object:
        if key == "todo_generation_token":
            return self.token
        return super().get_state(key)


def _deep_adapter_with(todo_rail) -> "JiuWenSwarmDeepAdapter":
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._task_planning_rail = todo_rail
    adapter._code_task_planning_rail = None
    return adapter


@pytest.mark.asyncio
async def test_deep_loader_filters_generation_and_persistent_rows() -> None:
    # deep 新问题切代际：旧代条目仍留在 todo.json，收尾按当前 token 过滤。
    rows = [
        SimpleNamespace(id="cur", content="当前代", status=TodoStatus.PENDING,
                        generation_token="g2", meta_data=None),
        SimpleNamespace(id="old", content="旧代", status=TodoStatus.PENDING,
                        generation_token="g1", meta_data=None),
        SimpleNamespace(id="legacy", content="无 token", status=TodoStatus.PENDING,
                        generation_token=None, meta_data=None),
        _row("memo", TodoStatus.PENDING, persistent=True),
    ]
    tool = _TodoToolStub(rows=rows)
    adapter = _deep_adapter_with(_TodoRailStub([tool]))
    rail = adapter._build_turn_finalizer_rail()
    ctx = SimpleNamespace(session=_GenerationSession("g2"))

    loaded = await rail._todo_loader.load(ctx)

    assert [item.id for item in loaded] == ["cur", "legacy"]


@pytest.mark.asyncio
async def test_deep_loader_missing_todo_file_means_no_todos() -> None:
    # todo.json 尚未创建：按无待办（空集），不是「读不到」。
    tool = _TodoToolStub(error=RuntimeError("Todo file not found"))
    adapter = _deep_adapter_with(_TodoRailStub([tool]))
    rail = adapter._build_turn_finalizer_rail()
    ctx = SimpleNamespace(session=_FakeSession())

    assert await rail._todo_loader.load(ctx) == []


@pytest.mark.asyncio
async def test_deep_loader_other_load_errors_propagate() -> None:
    tool = _TodoToolStub(error=OSError("disk"))
    adapter = _deep_adapter_with(_TodoRailStub([tool]))
    rail = adapter._build_turn_finalizer_rail()
    ctx = SimpleNamespace(session=_FakeSession())

    with pytest.raises(OSError):
        await rail._todo_loader.load(ctx)


@pytest.mark.asyncio
async def test_deep_loader_without_todo_rail_returns_none() -> None:
    adapter = _deep_adapter_with(None)
    rail = adapter._build_turn_finalizer_rail()
    ctx = SimpleNamespace(session=_FakeSession())

    assert await rail._todo_loader.load(ctx) is None


@pytest.mark.asyncio
async def test_deep_completer_marks_completed_through_modify_tool() -> None:
    create = _TodoToolStub(action="create")
    modify = _TodoToolStub(action="modify")
    session = _FakeSession()
    adapter = _deep_adapter_with(_TodoRailStub([create, modify]))
    rail = adapter._build_turn_finalizer_rail()

    await rail._todo_completer.complete(SimpleNamespace(session=session), ["t1", "t2"])

    assert modify.calls == [(
        {"action": "update", "todos": [{"id": "t1", "status": "completed"},
                                       {"id": "t2", "status": "completed"}]},
        session,
    )]
    assert create.calls == []


def _capture_rail_infos(monkeypatch: pytest.MonkeyPatch, adapter) -> list:
    captured: list = []
    monkeypatch.setattr(
        adapter, "_instantiate_rails", lambda infos, _config_base: captured.extend(infos) or []
    )
    return captured


def test_deep_build_agent_rails_mounts_finalizer_except_team(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = JiuWenSwarmDeepAdapter()
    captured = _capture_rail_infos(monkeypatch, adapter)

    adapter._build_agent_rails({}, {"models": {}}, mode="agent")
    assert [info.attr_name for info in captured].count("_turn_finalizer_rail") == 1

    captured.clear()
    adapter._build_agent_rails({}, {"models": {}}, mode="team")
    assert "_turn_finalizer_rail" not in [info.attr_name for info in captured]


def test_code_adapter_mounts_finalizer_for_single_agent_profiles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = JiuwenSwarmCodeAdapter()
    captured = _capture_rail_infos(monkeypatch, adapter)

    adapter._build_agent_rails({}, {}, mode="code", sub_mode="normal")
    assert [info.attr_name for info in captured].count("_turn_finalizer_rail") == 1

    captured.clear()
    adapter._build_agent_rails({}, {}, mode="code", sub_mode="team")
    assert "_turn_finalizer_rail" not in [info.attr_name for info in captured]


def test_flash_keeps_parent_finalizer_entry_without_duplicate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # flash 的 _instantiate_rails 裁剪父类入表的 rail：终态 rail 在白名单内，
    # 保留且仅一条（构建走 flash 覆写的 _build_turn_finalizer_rail）。
    adapter = object.__new__(JiuwenSwarmFlashAdapter)
    infos = [_RailBuildInfo("_turn_finalizer_rail", adapter._build_turn_finalizer_rail)]
    kept = [info.attr_name for info in adapter._filter_rail_infos_by_keep(infos)]

    assert kept == ["_turn_finalizer_rail"]
    parent_infos: list = []
    monkeypatch.setattr(
        JiuWenSwarmDeepAdapter,
        "_instantiate_rails",
        lambda self, rail_infos, config_base: parent_infos.extend(rail_infos) or [],
    )

    adapter._instantiate_rails(list(infos), {})

    assert [info.attr_name for info in parent_infos].count("_turn_finalizer_rail") == 1


@pytest.mark.asyncio
async def test_task_execution_rail_registers_detected_artifacts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # deep 的产物检测入口：检出即登记（与 hook 触发去重无关）。
    from jiuwenswarm.agents.harness.common.rails import task_execution_rail

    async def _detect(ctx, session_id, start_time, **_kwargs):
        return SimpleNamespace(
            tool_name="write_file",
            paths=["d:/out/report.docx"],
            baseline_scan_failed=False,
            baseline_snapshot=None,
        )

    def _filter(*_args, **_kwargs):
        return ["d:/out/report.docx"]

    monkeypatch.setattr(task_execution_rail, "detect_artifact_paths_safe", _detect)
    monkeypatch.setattr(task_execution_rail, "filter_unhooked", _filter)

    rail = task_execution_rail.TaskExecutionRail()
    ctx = SimpleNamespace(
        session=_FakeSession(),
        extra={},
        inputs=SimpleNamespace(tool_name="write_file", tool_args={}, tool_result=None),
    )

    await rail._trigger_artifact_hooks(ctx)

    registered = ctx.extra[turn_finalizer_rail._EXTRA_ARTIFACTS]

    assert [item.path for item in registered.values()] == ["d:/out/report.docx"]
    assert all(item.tool_name == "write_file" for item in registered.values())


# -- 钩子分层：外层 invoke 与内层模型 / 工具钩子的 ctx.extra 不是同一个 dict ----------


def _inner_ctx(session):
    """内层（ReActAgent）钩子的 ctx：同一会话、另一份 extra。"""
    return SimpleNamespace(inputs=None, session=session, exception=None, extra={})


@pytest.mark.asyncio
async def test_turn_state_is_shared_across_hook_layers() -> None:
    rail, outer, session, _ = _ctx(rows=[_row("t1", TodoStatus.IN_PROGRESS)])
    inner = _inner_ctx(session)

    await rail.before_invoke(outer)
    await _touch(rail, inner, {"action": "modify", "todos": [{"id": "t1", "status": "in_progress"}]})
    await rail.after_invoke(outer)

    payload = session.frames[-1][1]
    assert payload["outcome"] == "closed_unconfirmed"
    assert [item["todo_id"] for item in payload["todo_verdicts"]] == ["t1"]


@pytest.mark.asyncio
async def test_failure_mark_set_in_model_layer_ends_the_invoke_layer_turn() -> None:
    rail, outer, session, _ = _ctx()
    inner = _inner_ctx(session)
    inner.exception = RuntimeError("model down")

    await rail.before_invoke(outer)
    await rail.on_model_exception(inner)
    await rail.after_invoke(outer)

    assert session.frames[-1][1]["outcome"] == "failed"
    assert session.frames[-1][1]["reason"] == "model down"


@pytest.mark.asyncio
async def test_artifacts_registered_in_tool_layer_reach_turn_end(tmp_path, monkeypatch, send_state) -> None:
    path = str(tmp_path / "报告.docx")
    Path(path).write_bytes(b"report")
    rail, outer, session, _ = _ctx(rows=[])
    await rail.before_invoke(outer)
    record_turn_artifacts(_inner_ctx(session), "bash", [path])
    _fake_model(monkeypatch, [], json.dumps({
        "todo_verdicts": [], "deliver": [{"path": path, "reason": "最终成果"}],
    }))
    sent: list[list[str]] = []
    _fake_sender(monkeypatch, sent)

    await rail.after_invoke(outer)

    assert sent == [[path]]
    assert session.frames[-1][1]["auto_delivered_artifacts"] == [path]


@pytest.mark.asyncio
async def test_turn_state_of_an_unterminated_invoke_is_not_reused() -> None:
    rail, outer, session, _ = _ctx(rows=[_row("t1", TodoStatus.IN_PROGRESS)])
    await rail.before_invoke(outer)  # 没走到 after_invoke（流被外部关闭）

    next_outer = SimpleNamespace(
        inputs=SimpleNamespace(query="你好", response=None), session=session, exception=None, extra={},
    )
    await rail.before_invoke(next_outer)
    await rail.after_invoke(next_outer)

    assert session.frames[-1][1]["outcome"] == "no_todos"


@pytest.mark.asyncio
async def test_closing_check_model_resolves_through_inner_react_agent() -> None:
    """ctx.agent 是 DeepAgent 外壳：没有 _get_llm，模型挂在内部 ReActAgent 上。"""
    purposes: list[str] = []

    class _LLM:
        async def invoke(self, messages, **kwargs):
            purposes.append(kwargs.get("request_purpose"))
            return SimpleNamespace(content="ok")

    ctx = SimpleNamespace(agent=SimpleNamespace(
        _react_agent=SimpleNamespace(_get_llm=lambda: _LLM()),
    ))

    assert await turn_finalizer_rail.call_closing_check_model(ctx, "s", "u") == "ok"
    assert purposes == ["turn_closing_check"]


@pytest.mark.asyncio
async def test_turn_request_mirrored_in_session_reaches_the_round() -> None:
    """回合任务不继承请求任务的上下文：请求事实经会话态镜像到达回合内。"""
    session = _FakeSession()
    session.state = {}

    def _update(state):
        session.state.update(state)
    session.update_state = _update
    session.get_state = session.state.get
    token = bind_turn_request(request_id="req-mirror", is_supplement=True, session=session)
    reset_turn_request(token)  # 请求任务的上下文绑定对回合不可见
    ctx = SimpleNamespace(inputs=SimpleNamespace(query="可以，开始生成吧"), session=session)

    assert turn_finalizer_rail.get_turn_request(ctx) == {
        "request_id": "req-mirror", "is_supplement": True,
    }
    assert turn_finalizer_rail._is_resume_turn(ctx) is True
    rail = TurnFinalizerRail()
    assert rail._request_id(ctx) == "req-mirror"


class _StatefulSession(_FakeSession):
    """带会话态的会话：请求事实与上一回合的请求 id 都写在这里。"""

    def __init__(self) -> None:
        super().__init__()
        self.state: dict = {}

    def update_state(self, state: dict) -> None:
        self.state.update(state)

    def get_state(self, key: str) -> object:
        if key == INTERRUPTION_KEY:
            return super().get_state(key)
        return self.state.get(key)


def _round_ctx(session, query="做一份报告"):
    return SimpleNamespace(
        inputs=SimpleNamespace(query=query, response=None), session=session, exception=None, extra={},
    )


@pytest.mark.asyncio
async def test_auto_continued_round_of_same_request_inherits_unfinished() -> None:
    """agent-core 拿同一请求自动再跑一轮：每轮各发一帧，续跑轮沿用未完成的待办。"""
    session = _StatefulSession()
    rail, first, _, _ = _ctx(rows=[_row("t1", TodoStatus.IN_PROGRESS)])
    first.session = session
    token = bind_turn_request(request_id="req-auto", session=session)
    try:
        first_payload = await _run(rail, first)
        assert first_payload["outcome"] == "no_todos"  # 首轮是新问题，本轮没有触碰待办

        second = _round_ctx(session)
        second_payload = await _run(rail, second)

        assert second_payload["outcome"] == "closed_unconfirmed"
        assert [item["todo_id"] for item in second_payload["todo_verdicts"]] == ["t1"]
    finally:
        reset_turn_request(token)


@pytest.mark.asyncio
async def test_new_request_id_is_not_treated_as_continued_round() -> None:
    session = _StatefulSession()
    rail, first, _, _ = _ctx(rows=[_row("t1", TodoStatus.IN_PROGRESS)])
    first.session = session
    token = bind_turn_request(request_id="req-old", session=session)
    try:
        await _run(rail, first)
        second_token = bind_turn_request(request_id="req-new", session=session)
        try:
            payload = await _run(rail, _round_ctx(session))
        finally:
            reset_turn_request(second_token)
        assert payload["outcome"] == "no_todos"  # 新请求不继承上一回合的待办
    finally:
        reset_turn_request(token)


# -- flash 装配的待办读盘 -------------------------------------------------------------


def _flash_rail_with(list_tool) -> TurnFinalizerRail:
    adapter = object.__new__(JiuwenSwarmFlashAdapter)
    adapter._task_planning_rail = SimpleNamespace(engines={"list": list_tool})
    return adapter._build_turn_finalizer_rail()


@pytest.mark.asyncio
async def test_flash_loader_missing_todo_file_means_no_todos() -> None:
    # 新会话还没有 todo.json：按空表发终态帧，不能当成「读不到」而不发。
    rail = _flash_rail_with(_TodoToolStub(error=RuntimeError("Todo file not found")))

    assert await rail._todo_loader.load(SimpleNamespace(session=_FakeSession())) == []


@pytest.mark.asyncio
async def test_flash_loader_other_load_errors_propagate() -> None:
    rail = _flash_rail_with(_TodoToolStub(error=OSError("disk")))

    with pytest.raises(OSError):
        await rail._todo_loader.load(SimpleNamespace(session=_FakeSession()))


def test_tool_trace_budget_keeps_failures_and_recent_calls() -> None:
    # 每条带唯一 step：内容相同的轨迹条目无法用 dict 相等区分，断言时序时需要唯一键。
    trace = [
        {"tool": "bash", "step": index, "args": "x" * 400, "result": "y" * 400,
         "ok": index % 7 != 0}
        for index in range(60)
    ]

    budgeted = turn_finalizer_rail._budget_tool_trace(trace)

    total = sum(len(json.dumps(item, ensure_ascii=False)) for item in budgeted)
    assert total <= turn_finalizer_rail._TOOL_TRACE_TOTAL_MAX_CHARS
    assert len(budgeted) < len(trace)
    # 失败调用全部保留，且输出仍是时间顺序（保留最近的调用）。
    assert [item for item in trace if not item["ok"]] == [item for item in budgeted if not item["ok"]]
    steps = [item["step"] for item in budgeted]
    assert steps == sorted(steps)
    assert steps[-1] == len(trace) - 1


def test_process_artifact_rules_exclude_runtime_files_only() -> None:
    is_process = turn_finalizer_rail._is_process_artifact

    # 过程快照 / 运行时清单 / 缓存与临时文件：不进候选集
    assert is_process("D:/ws/华为鸿蒙智行五界三境介绍.pptx.copy.json")
    assert is_process("D:/ws/template-instance.json")
    assert is_process("D:/ws/native_progress.json")
    assert is_process("D:/ws/.cache/tokens.json")
    assert is_process("D:/ws/node_modules/pkg/index.js")
    assert is_process("D:/ws/run.log")
    # 用户可能要的数据文件与最终产物：仍进候选集，交给核对模型判断
    assert not is_process("D:/ws/用户名单.json")
    assert not is_process("D:/ws/报告.pptx")
    assert not is_process("D:/ws/指标.csv")


@pytest.mark.asyncio
async def test_delivery_candidates_skip_process_artifacts(tmp_path) -> None:
    from jiuwenswarm.agents.harness.common.tools import send_file_to_user

    report = tmp_path / "报告.pptx"
    report.write_bytes(b"ppt")
    user_data = tmp_path / "用户名单.json"
    user_data.write_bytes(b'{"k": 1}')
    snapshot = tmp_path / "报告.pptx.copy.json"
    snapshot.write_bytes(b"{}")
    progress = tmp_path / "native_progress.json"
    progress.write_bytes(b"{}")

    turn_finalizer_rail._INVOKE_EXTRAS.pop("sess-turn", None)
    send_file_to_user._SENT_FILE_PATHS_BY_SESSION.pop("default", None)
    _, ctx, _, _ = _ctx(rows=[])
    record_turn_artifacts(
        ctx, "write_file", [str(report), str(user_data), str(snapshot), str(progress)]
    )

    candidates = await TurnFinalizerRail._delivery_candidates(ctx)

    assert candidates == [str(report), str(user_data)]

