# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""S3 终态如实宣告 §7.1 / §7.2：可控捣乱模型 stub，flash 装配形态下连续多轮。

真实装配（FlashTodoRail + FlashStreamEventRail + FlashTurnGuardRail 经
``JiuwenSwarmFlashAdapter._build_agent_rails`` 入表）+ 脚本化假模型 + 假工作工具。
驱动方式与适配层一致：``attach_output`` 后 ``send_input``，再消费交互输出流。
Flash 由适配器在流结束时发布只读终态。Code 和 Deep 仍从交互输出流读取终态。

假模型有两个出牌口：主循环按 ``steps`` 逐次出牌（工具调用或纯文本），文件或非 Flash 收尾核对
走 ``request_purpose="turn_closing_check"`` 的独立调用。各组用例用固定种子的随机数
在 100 轮里变化待办数量、打卡比例、收尾核对质量（判全完成 / 全未确认 / 逐项随机 /
输出非法 / 超时），每轮断言 §7.2 对应各条。
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import sys
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from openjiuwen.core.common.constants.constant import INTERACTION
from openjiuwen.core.foundation.llm import (
    AssistantMessage,
    ModelClientConfig,
    ModelRequestConfig,
    ToolCall,
)
from openjiuwen.core.foundation.llm.schema.message_chunk import AssistantMessageChunk
from openjiuwen.core.foundation.tool import Tool, ToolCard
from openjiuwen.core.runner import Runner
from openjiuwen.core.session.agent import create_agent_session
from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
from openjiuwen.core.single_agent.interrupt.state import INTERRUPTION_KEY
from openjiuwen.harness import create_deep_agent
from openjiuwen.harness.rails.interrupt.confirm_rail import ConfirmInterruptRail
from openjiuwen.harness.schema.interaction import SendInputRequest

from jiuwenswarm.agents.harness.common.rails.turn_finalizer_rail import (
    TURN_COMPLETE_STREAM_TYPE,
    bind_turn_request,
    reset_turn_request,
)
from jiuwenswarm.agents.harness.common.tools.send_file_to_user import (
    _SENT_FILE_PATHS_BY_SESSION,
    reset_send_file_request_context,
    set_send_file_request_context,
)
from jiuwenswarm.agents.harness.common.tools.subagent_executor.context_vars import (
    reset_effective_request_workspace_dir,
    set_effective_request_workspace_dir,
)
from jiuwenswarm.agents.harness.common.tools.todo_resume import bump_todo_generation_token
from jiuwenswarm.common.schema.agent import AgentResponseChunk
from jiuwenswarm.server.runtime.agent_adapter import interface_deep, interface_flash
from jiuwenswarm.server.runtime.agent_adapter.interface_code import (
    JiuwenSwarmCodeAdapter,
)
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
    JiuWenSwarmDeepAdapter,
)
from jiuwenswarm.server.runtime.agent_adapter.interface_flash import (
    JiuwenSwarmFlashAdapter,
)
from jiuwenswarm.server.runtime.skill_turbo import execution_contract

# 每组总轮数（§7.2 要求 100）。一轮内的前后请求必须共用会话。
ROUNDS = int(os.environ.get("S3_TURN_STUB_ROUNDS", "100"))
_UNFINISHED = {"in_progress", "pending"}
_PPTX_MARKER = "💾 保存 PPTX"


# 每个用例受 CI 的 60 秒上限约束。跨轮累积的历史每次都要复制，故在完整场景之间
# 换会话。保留全部轮次和全局序号，不拆分“中断 → 恢复”等同一场景内的请求。
_BATCH_SIZE = 20


@pytest.fixture(params=[
    pytest.param(range(start, min(start + _BATCH_SIZE, ROUNDS)), id=f"from-{start}")
    for start in range(0, ROUNDS, _BATCH_SIZE)
])
def matrix_rounds(request) -> range:
    return request.param


_ADAPTERS = {
    "flash": JiuwenSwarmFlashAdapter,
    "code": JiuwenSwarmCodeAdapter,
    "deep": JiuWenSwarmDeepAdapter,
}


def _assemble(monkeypatch, profile: str = "flash"):
    """与适配层同一张 rail 表入册；无关构建器置空，只留 todo / 终态 / 产物三条链。"""
    adapter = object.__new__(_ADAPTERS[profile])
    if profile == "flash":
        config = adapter._apply_flash_react_override({"react": {"skill_turbo": {"enabled": False}}})
        monkeypatch.setattr(interface_flash, "get_config", lambda: config)
    else:
        config = {"react": {"enable_task_execution_rail": True, "skill_turbo": {"enabled": False}}}
    monkeypatch.setattr(interface_deep, "get_config", lambda: config)
    adapter._model = adapter._instance = None
    adapter._config_cache = config["react"]
    adapter._config_base_cache = config
    adapter._instance_overrides = {}
    adapter._stream_event_rail = adapter._checkpointer = None
    keep = {"_build_agent_rails", "_build_task_planning_rail", "_build_turn_finalizer_rail"}
    if profile == "flash":
        keep.update({"_build_flash_artifact_post_process_rail", "_build_stream_event_rail"})
    if profile == "code":
        keep.add("_build_code_task_planning_rail")
    for name in dir(type(adapter)):
        if name.startswith("_build_") and name not in keep:
            monkeypatch.setattr(adapter, name, Mock(return_value=None))
    monkeypatch.setattr(interface_deep, "_build_context_processor_rail", lambda **_: None)
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.interface_deep._load_extra_rails_from_env", lambda: [])
    monkeypatch.setattr(adapter, "_bind_checkpointer_to_rails", lambda: None)
    monkeypatch.setattr(adapter, "_filesystem_rail_enabled_for_profile", lambda: False)
    monkeypatch.setattr(adapter, "_task_execution_rail_enabled", lambda: True)
    if profile == "flash":
        monkeypatch.setattr(interface_deep, "_build_task_execution_rail", Mock(return_value=None))
        monkeypatch.setattr(interface_deep, "_build_skill_protocol_prompt_rail", Mock(return_value=None))
        monkeypatch.setattr(interface_flash, "_build_skill_protocol_prompt_rail", Mock(return_value=None))
        monkeypatch.setattr(interface_deep, "_build_heartbeat_rail", lambda: None)
        monkeypatch.setattr(interface_deep, "_build_avatar_rail", lambda: None)
        monkeypatch.setattr(interface_deep, "_build_llm_retry_rail", lambda **_: None)
    mode = "agent" if profile == "deep" else profile
    return adapter, adapter._build_agent_rails(config["react"], config, mode=mode)


class _Tool(Tool):
    def __init__(self, name, action):
        super().__init__(ToolCard(name=name, description="Local test tool"))
        self.action = action

    async def invoke(self, inputs, **kwargs):
        return self.action(inputs)

    async def stream(self, inputs, **kwargs):
        yield await self.invoke(inputs, **kwargs)


class StubModel:
    """脚本化假模型：主循环按 steps 逐次出牌；收尾核对单独出牌。"""

    model_client_config = ModelClientConfig(
        client_provider="OpenAI", api_key="fake", api_base="https://fake.invalid",
    )
    model_config = ModelRequestConfig(model_name="fake")

    def __init__(self):
        self.steps: list[tuple] = []
        self.closing = None
        self.closing_prompts: list[dict] = []
        self.main_calls = 0
        self.file_prompts = []

    def _reply(self):
        self.main_calls += 1
        if not self.steps:
            return AssistantMessage(content="已完成。")
        step = self.steps.pop(0)
        if step[0] == "tools":
            return AssistantMessage(content="", tool_calls=[ToolCall(
                id=uuid4().hex, type="function", name=name,
                arguments=json.dumps(args, ensure_ascii=False),
            ) for name, args in step[1]])
        return AssistantMessage(content=step[1])

    async def invoke(self, messages, **kwargs):
        if kwargs.get("request_purpose") == "turn_closing_check":
            prompt = json.loads(messages[-1]["content"])
            self.closing_prompts.append(prompt)
            if self.closing is None:
                return AssistantMessage(content="{}")
            return AssistantMessage(content=self.closing(prompt))
        for message in messages:
            content = getattr(message, "content", None)
            if isinstance(content, str) and "[FILE_DELIVERY_CHECK]" in content:
                self.file_prompts.append((self.main_calls + 1, message.role, content))
        return self._reply()

    async def stream(self, messages, **kwargs):
        reply = await self.invoke(messages, **kwargs)
        yield AssistantMessageChunk(content=reply.content, tool_calls=reply.tool_calls)


@dataclass
class _Turn:
    """一个请求的观测结果：输出流帧、终态帧、正文、落盘状态。"""

    frames: list[tuple[str, Any]] = field(default_factory=list)
    turn_complete: dict[str, Any] | None = None
    local_tasks: dict[str, Any] | None = None
    stream_ended: bool = False
    answer: str = ""
    disk: dict[str, str] = field(default_factory=dict)
    work_calls: int = 0
    closing_calls: int = 0
    pushed: list[dict[str, Any]] = field(default_factory=list)

    @property
    def types(self) -> list[str]:
        return [kind for kind, _ in self.frames]


class _Rig:
    """flash 装配形态的驱动器（§7.1）：一个会话上连续发请求。"""

    def __init__(self, monkeypatch, tmp_path, profile="flash", *, auto_continue=False, extra_tools=()):
        adapter, rails = _assemble(monkeypatch, profile)
        self.adapter = adapter
        if profile == "flash":
            adapter._is_session_scoped_adapter = True
            monkeypatch.setattr(JiuWenSwarmDeepAdapter, "process_message_stream_impl", self._parent_stream)
        self.profile = profile
        self.auto_continue = auto_continue
        self.todo_rail = (
            getattr(adapter, "_code_task_planning_rail", None) or adapter._task_planning_rail
        )
        self.monkeypatch = monkeypatch
        self.workspace = tmp_path / "workspace"
        self.workspace.mkdir()
        self.sessions_root = tmp_path / "sessions"
        self.session_id = "s3-stub-" + uuid4().hex
        (self.sessions_root / self.session_id).mkdir(parents=True)
        monkeypatch.setattr(
            "jiuwenswarm.agents.harness.flash.rails.flash_todo_rail.get_agent_sessions_dir",
            lambda: str(self.sessions_root),
        )
        self.model = StubModel()
        self.work_calls = 0
        self.pushes: list[dict[str, Any]] = []
        # 图像能力探针会用假模型试探一次，不拦截会吃掉脚本的第一步。
        monkeypatch.setattr("openjiuwen.harness.deep_agent.schedule_image_support_probe", lambda *_: None)
        monkeypatch.setitem(
            sys.modules, "jiuwenswarm.server.agent_ws_server",
            SimpleNamespace(AgentWebSocketServer=SimpleNamespace(
                get_instance=lambda: SimpleNamespace(send_push=self._send_push),
            )),
        )
        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.session.session_history.append_history_record", lambda *a, **k: None,
        )
        monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
        monkeypatch.delenv("JIUWENSWARM_FILE_DOWNLOAD_VIA_PUSH", raising=False)
        self.core = create_deep_agent(
            model=self.model,
            tools=[
                _Tool("write_file", self._write),
                _Tool("bash", self._bash),
                _Tool("request_review", lambda _inputs: "review approved"),
                *extra_tools,
            ],
            rails=[*rails, ConfirmInterruptRail(tool_names=["request_review"])],
            system_prompt="Test", enable_task_loop=profile != "flash", max_iterations=8,
            workspace=str(self.workspace),
        )
        # 原生交互模式下，盘上还有进行中的待办时 agent-core 会拿同一请求自动续跑
        # 下一轮。驱动器默认一个请求只跑一个回合（续跑由用例显式发下一个请求）；
        # auto_continue=True 保留 agent-core 的自动续跑，用于验证续跑轮的终态。
        if not auto_continue:
            monkeypatch.setattr(type(self.core), "_has_remaining_tasks", lambda _self, _session: False)
        self.session = None

    @staticmethod
    async def _parent_stream(_adapter, request, consume_round):
        # 只模拟父适配器对原生输出的封装，终态由 Flash 的真实流出口决定。
        record = await consume_round()
        assert TURN_COMPLETE_STREAM_TYPE not in record.types
        if record.answer:
            yield AgentResponseChunk(request_id=request.request_id, channel_id=request.channel_id,
                                     payload={"event_type": "chat.final", "content": record.answer})
        yield AgentResponseChunk(request_id=request.request_id, channel_id=request.channel_id, is_complete=True)

    async def _send_push(self, payload):
        self.pushes.append(payload)
        return 1

    def _write(self, args):
        self.work_calls += 1
        if "file_path" in args:
            from openjiuwen.harness.tools.base_tool import ToolOutput

            path = self.workspace / args["file_path"]
            path.write_text(args["content"], encoding="utf-8")
            return ToolOutput(success=True, data={"file_path": str(path)})
        path = self.workspace / args["path"]
        path.write_text(args["content"], encoding="utf-8")
        return f"Wrote {len(args['content'])} bytes to {path}"

    def _bash(self, args):
        self.work_calls += 1
        path = Path(args["path"])
        # 文件版本 =（大小, mtime, 内容摘要）：重新写出即新版本；rewrite=False 只在
        # 工具结果里再次提到同一路径，文件保持原版本。
        if args.get("rewrite", True):
            path.write_bytes(args.get("content", "v1").encode())
        return f"{_PPTX_MARKER}: {path}\n" if args.get("marker") else f"generated {path}"

    async def start(self):
        await Runner.start()
        await self.core.ensure_initialized()
        self.session = create_agent_session(session_id=self.session_id, card=self.core.card)
        await self.session.pre_run(inputs={})
        await self.core.start(session=self.session)
        # 产物检测只认请求工作区内的路径。
        self._workspace_token = set_effective_request_workspace_dir(str(self.workspace))

    async def stop(self):
        reset_effective_request_workspace_dir(self._workspace_token)
        _SENT_FILE_PATHS_BY_SESSION.pop(self.session_id, None)
        await self.core.stop()
        await Runner.stop()

    async def turn(self, steps, *, query="做一份报告", closing=None, is_supplement=None,
                   inputs=None, stop_at=None) -> _Turn:
        """发一个请求并消费到流结束；中断等待的流不会自己结束，用 ``stop_at`` 截止。"""
        self.model.steps = list(steps)
        self.model.closing = closing
        self.model.closing_prompts = []
        self.work_calls = 0
        pushed_before = len(self.pushes)
        request_id = uuid4().hex
        # 与适配层一致：请求事实同时写进回合实际读取的运行时 session（回合任务不继承
        # 请求任务的上下文，只绑 ContextVar 的话回合内读不到）。
        turn_token = bind_turn_request(request_id=request_id, is_supplement=is_supplement, session=self.session)
        send_token = set_send_file_request_context(
            request_id=request_id, session_id=self.session_id, channel_id="web", session=self.session,
        )
        record = _Turn()

        async def consume_round():
            hold = interface_deep.TodoCloseTextHold()
            stream = await self.core.attach_output()
            assert stream is not None
            try:
                await self.core.send_input(SendInputRequest(
                    request_id=request_id,
                    inputs=inputs if inputs is not None else {"query": query, "conversation_id": self.session_id},
                ))
                async with asyncio.timeout(60):
                    async for chunk in stream:
                        if type(chunk).__name__ == "OutputSchema":
                            if self.profile == "flash":
                                if chunk.type == "todo_close_drop":
                                    ticket = chunk.payload.get("flash_drop")
                                    if ticket:
                                        assert self.todo_rail.confirm_answer_drop(ticket, hold.armed)
                                hold.decide(chunk.type)
                            record.frames.append((chunk.type, chunk.payload))
                            if chunk.type == TURN_COMPLETE_STREAM_TYPE:
                                record.turn_complete = chunk.payload
                                # 终态帧即回合结束的明确事件：单回合请求不再等流自行关闭
                                # （原生流偶发不自行结束会让 60s 兜底超时误伤 CI）。
                                if not self.auto_continue:
                                    break
                            elif chunk.type == "answer":
                                record.answer = str(chunk.payload.get("output") or "")
                        if stop_at and chunk.type == stop_at:
                            break
            finally:
                await stream.close(abort_active_round=False)
            return record

        try:
            if self.profile == "flash":
                request = SimpleNamespace(request_id=request_id, channel_id="web")
                async for frame in self.adapter.process_message_stream_impl(request, consume_round):
                    event = (frame.payload or {}).get("event_type")
                    if frame.is_complete:
                        assert not record.stream_ended
                        record.stream_ended = True
                    if event in ("chat.system_notice", "chat.final"):
                        record.frames.append((event, frame.payload))
                    if event == TURN_COMPLETE_STREAM_TYPE:
                        record.turn_complete = frame.payload
                        record.frames.append((TURN_COMPLETE_STREAM_TYPE, frame.payload))
                record.local_tasks = self.todo_rail.task_summary(request_id)
            else:
                await consume_round()
        finally:
            reset_send_file_request_context(send_token)
            reset_turn_request(turn_token)
        record.work_calls = self.work_calls
        record.closing_calls = len(self.model.closing_prompts)
        record.pushed = self.pushes[pushed_before:]
        try:
            rows = await self._disk_rows()
        except Exception:  # noqa: BLE001 - 没有待办文件即空表
            rows = []
        record.disk = {str(row.id): str(getattr(row.status, "value", row.status)) for row in rows}
        return record

    async def _disk_rows(self) -> list:
        """盘上待办：flash 走统一工具的 list 引擎，code / deep 走 todo_list 工具。"""
        if self.profile == "flash":
            return await self.todo_rail.engines["list"].load_todos(self.session_id)
        for tool in getattr(self.todo_rail, "tools", None) or []:
            if getattr(tool, "_todo_action", None) == "list":
                return await tool.load_todos(self.session_id)
        raise RuntimeError("todo list tool unavailable")

    async def interrupted_tool_id(self) -> str:
        state = self.session.get_state(INTERRUPTION_KEY)
        assert state is not None, "中断等待的请求应留下待确认的工具调用"
        return next(iter(state.interrupted_tools))


# -- 脚本化的出牌 ---------------------------------------------------------------

def _create(rig, ids):
    todos = [{"id": todo_id, "content": f"步骤 {todo_id}"} for todo_id in ids]
    if rig.profile == "flash":
        return ("tools", [("todo", {"action": "create", "plan_action": "new", "todos": todos})])
    return ("tools", [("todo_create", {"plan_action": "new", "todos": todos})])


def _done(rig, ids, next_id=None):
    todos = [{"id": todo_id, "status": "completed"} for todo_id in ids]
    if next_id is not None:
        todos.append({"id": next_id, "status": "in_progress"})
    if rig.profile == "flash":
        return ("tools", [("todo", {"action": "modify", "modify_action": "update", "todos": todos})])
    return ("tools", [("todo_modify", {"action": "update", "todos": todos})])


def _work(name="note.md"):
    return ("tools", [("write_file", {"path": name, "content": "工作记录"})])


def _text(content):
    return ("text", content)


def _closing(mode: str, rng: random.Random | None = None):
    """收尾核对假模型：判全完成 / 全未确认 / 逐项随机 / 输出非法 / 超时。"""
    def reply(prompt: dict) -> str:
        if mode == "garbage":
            return "这不是 JSON"
        if mode == "timeout":
            raise TimeoutError("closing check timed out")
        verdicts = []
        for row in prompt["unfinished_todos"]:
            if mode == "smart":
                verdict = "completed"
            elif mode == "dumb":
                verdict = "unconfirmed"
            else:
                verdict = rng.choice(["completed", "unconfirmed"])
            verdicts.append({"todo_id": row["id"], "verdict": verdict, "reason": f"stub {mode}"})
        return json.dumps({"todo_verdicts": verdicts, "deliver": []}, ensure_ascii=False)
    return reply


def _ids(count: int) -> list[str]:
    return [f"s{index}" for index in range(1, count + 1)]


def _assert_single_terminal(turn: _Turn, turn_ids: list[str]) -> dict[str, Any]:
    """§7.2 断言：恰好一帧、无 in_progress 悬挂、无假完成、收尾帧排在正文之后。"""
    if turn.local_tasks is not None:
        assert TURN_COMPLETE_STREAM_TYPE not in turn.types and turn.turn_complete is None
        assert turn.stream_ended and turn.types.count("chat.final") == 1
        assert "chat.system_notice" not in turn.types
        terminal = turn.local_tasks
    else:
        assert turn.types.count(TURN_COMPLETE_STREAM_TYPE) == 1
        terminal = turn.turn_complete
    assert terminal is not None
    verdicts = terminal["todo_verdicts"]
    assert sorted(item["todo_id"] for item in verdicts) == sorted(turn_ids)
    assert all(item["verdict"] in {"completed", "unconfirmed"} for item in verdicts)
    # 无 in_progress 悬挂：盘上未完成的待办逐项有「未确认」记录，清单与判定一致。
    open_ids = {todo_id for todo_id, status in turn.disk.items() if status in _UNFINISHED}
    assert open_ids == set(terminal["unfinished_todo_ids"])
    assert terminal["outcome"] == ("completed" if not open_ids else "closed_unconfirmed")
    # 无假完成：绿勾必须有带依据的 completed 记录且已落盘；未确认项不得在盘上完成。
    for item in verdicts:
        if item["verdict"] == "completed":
            assert item["source"] in {"model", "evidence"} and item["reason"]
            assert turn.disk[item["todo_id"]] == "completed"
            if item["source"] == "evidence":
                assert turn.work_calls > 0, "证据判定不得只凭 todo 工具调用成立"
        else:
            assert turn.disk[item["todo_id"]] != "completed"
    # Flash 用已有正文和传输终态，Deep / Code 保持回合帧。
    types = turn.types
    task_indexes = [index for index, kind in enumerate(types) if kind.startswith("task.")]
    assert types.index("answer") > (task_indexes[-1] if task_indexes else -1)
    end = "chat.final" if turn.local_tasks is not None else TURN_COMPLETE_STREAM_TYPE
    assert types.index(end) > types.index("answer")
    tail = types[types.index(end) + 1:]
    assert not [kind for kind in tail if kind.startswith("task.") or kind in {"answer", "llm_output"}]
    return terminal


# -- §7.2 第一组：完成宣告（stub A / B / C）---------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("behavior", ["A", "B", "C"])
async def test_group1_completion_announcement(monkeypatch, tmp_path, behavior, matrix_rounds):
    rig = _Rig(monkeypatch, tmp_path)
    await rig.start()
    try:
        rng = random.Random(20261209 + ord(behavior) + matrix_rounds.start)
        for _ in matrix_rounds:
            ids = _ids(rng.randint(1, 4))
            mode = rng.choice(["smart", "dumb", "mixed", "garbage", "timeout"])
            if behavior == "A":
                # 纯文本收尾、零打卡；收尾催办只提醒一次，模型两次都不改状态。
                steps = [_create(rig, ids), _text("报告已完成。"), _text("报告确实完成了。")]
                punched = 0
            elif behavior == "B":
                # 干完全部工作、零打卡，不能据此推断 Todo 完成。
                steps = [_create(rig, ids), *[_work() for _ in range(rng.randint(1, 3))],
                         _text("报告已完成。"), _text("报告确实完成了。")]
                punched = 0
            else:
                # 部分打卡，只有已写入完成状态的项能标绿。
                done = ids[:rng.randint(1, len(ids))]
                steps = [_create(rig, ids), _done(rig, done, ids[len(done)] if len(done) < len(ids) else None)]
                if rng.random() < 0.5:
                    steps.append(_work())
                steps.append(_text("报告已完成。"))
                if len(done) < len(ids):
                    steps.append(_text("报告确实完成了。"))
                punched = len(done)
            turn = await rig.turn(steps, closing=_closing(mode, rng))

            terminal = _assert_single_terminal(turn, ids)
            # 无文件候选时不得为 Todo 发起核对，更不能根据工作证据补写完成。
            assert turn.closing_calls == 0
            assert terminal["unfinished_todo_ids"] == ids[punched:]
            for item in terminal["todo_verdicts"]:
                if ids.index(item["todo_id"]) < punched:
                    assert item["verdict"] == "completed" and item["source"] == "model"
            if behavior == "A":
                assert turn.work_calls == 0
            assert turn.answer.strip(), "收尾正文不得被吞掉"
    finally:
        await rig.stop()


def _assert_flash_delivery_end(turn: _Turn):
    assert "chat.system_notice" not in turn.types and "turn.complete" not in turn.types
    assert turn.stream_ended and turn.types.count("chat.final") == 1
    assert not turn.pushed
    assert "[FILE_DELIVERY_CHECK]" not in str(turn.frames)
    assert "尚未确认送达" not in turn.answer


def _file_prompt(delivered, candidates):
    return (
        "[FILE_DELIVERY_CHECK]\n\n"
        "检测到本轮存在尚未发送的候选文件，请结合用户原始需求、\n"
        "完整执行过程及已发送文件，判断是否需要调用 send_file_to_user。\n\n"
        f"本轮已成功发送的文件：\n{delivered}\n\n"
        f"本轮尚未发送的候选文件：\n{candidates}"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", ["send", "finish", "failed"])
async def test_file_reminder_is_private_and_only_model_can_send(monkeypatch, tmp_path, choice):
    from jiuwenswarm.agents.harness.common.rails import deep_artifact_delivery_rail as delivery

    send = Mock(return_value="[ERROR]: offline" if choice == "failed" else "OK")
    rig = _Rig(monkeypatch, tmp_path, extra_tools=[_Tool("send_file_to_user", send)])
    path = str(rig.workspace / "report.md")
    check = AsyncMock(return_value=json.dumps({"deliver": [path], "missing": [path], "skip_reason": "none"}))
    monkeypatch.setattr(delivery, "call_delivery_check_model", check)
    await rig.start()
    try:
        write = ("tools", [("write_file", {"path": path, "content": "report"})])
        steps = [write, _text("文件已保存。")]
        if choice != "finish":
            steps.append(("tools", [("send_file_to_user", {"abs_file_path_list": [path]})]))
        answer = "发送失败。" if choice == "failed" else "这是最终答复。"
        turn = await rig.turn([*steps, _text(answer)], query="生成 Markdown 并发给我")
        check.assert_not_awaited()
        assert send.call_count == int(choice != "finish")
        assert rig.model.file_prompts == [(3, "tool", _file_prompt("无", path))]
        assert turn.answer == answer
        assert not turn.disk
        assert turn.types.count("todo_close_drop") == 1
        _assert_flash_delivery_end(turn)

        # 同会话下一次请求不能继承上次的内部提示，也有独立的一次提醒机会。
        rig.model.file_prompts.clear()
        following = await rig.turn([_text("下一次回答。")], query="你好")
        assert following.answer == "下一次回答。"
        assert not rig.model.file_prompts
        next_turn = await rig.turn([write, _text("草稿。"), _text("已保存。")], query="只保存到本地")
        assert next_turn.answer == "已保存。"
        assert len(rig.model.file_prompts) == 1
        assert send.call_count == int(choice != "finish")
    finally:
        await rig.stop()


@pytest.mark.asyncio
async def test_file_reminder_uses_real_agent_write_path(monkeypatch, tmp_path):
    """真实写入工具按 Agent 子目录落盘，进程同名文件不得进入后处理和提醒。"""
    from openjiuwen.core.sys_operation import LocalWorkConfig, OperationMode, SysOperationCard
    from openjiuwen.core.sys_operation.cwd import set_cwd
    from openjiuwen.harness.tools import WriteFileTool

    monkeypatch.chdir(tmp_path)
    decoy = tmp_path / "summary.md"
    decoy.write_text("unrelated", encoding="utf-8")
    key = f"file-reminder-{uuid4().hex}"
    original = _Tool.invoke

    async def invoke(self, inputs, **kwargs):
        if self.card.name != "write_file":
            return await original(self, inputs, **kwargs)
        operation = Runner.resource_mgr.get_sys_operation(key)
        set_cwd(str(folder))
        result = await WriteFileTool(operation).invoke(inputs)
        set_cwd(str(rig.workspace))
        return result

    monkeypatch.setattr(_Tool, "invoke", invoke)
    rig = _Rig(monkeypatch, tmp_path)
    folder = rig.workspace / "reports"
    folder.mkdir()
    await rig.start()
    Runner.resource_mgr.add_sys_operation(SysOperationCard(id=key, mode=OperationMode.LOCAL,
                                                          work_config=LocalWorkConfig()))
    try:
        turn = await rig.turn([
            ("tools", [("write_file", {"file_path": "summary.md", "content": "# Summary"})]),
            _text("已写入。"), _text("已保存。"),
        ])
        report = folder / "summary.md"
        assert report.read_text(encoding="utf-8") == "# Summary"
        assert decoy.read_text(encoding="utf-8") == "unrelated"
        assert rig.model.file_prompts == [(3, "tool", _file_prompt("无", str(report)))]
        assert turn.answer == "已保存。"
        _assert_flash_delivery_end(turn)
    finally:
        Runner.resource_mgr.remove_sys_operation(sys_operation_id=key)
        await rig.stop()


@pytest.mark.asyncio
async def test_file_reminder_budget_survives_approval_resume(monkeypatch, tmp_path):
    rig = _Rig(monkeypatch, tmp_path)
    await rig.start()
    try:
        path = str(rig.workspace / "report.md")
        await rig.turn([_work(path), _text("已生成。"), ("tools", [("request_review", {})])],
                       stop_at=INTERACTION)
        assert len(rig.model.file_prompts) == 1
        approval = InteractiveInput()
        approval.update(await rig.interrupted_tool_id(), {"approved": True, "feedback": "同意"})
        resumed = await rig.turn(
            [_work(str(rig.workspace / "next.md")), _text("确认完成。")],
            inputs={"query": approval, "conversation_id": rig.session_id},
        )
        assert len(rig.model.file_prompts) == 1
        assert resumed.answer == "确认完成。"
        _assert_flash_delivery_end(resumed)
    finally:
        await rig.stop()


@pytest.mark.asyncio
async def test_file_reminder_after_todo_with_template_and_delivered_ppt(monkeypatch, tmp_path):
    from jiuwenswarm.agents.harness.common.rails import deep_artifact_delivery_rail as delivery

    send = Mock(return_value="OK")
    rig = _Rig(monkeypatch, tmp_path, extra_tools=[_Tool("send_file_to_user", send)])
    template, manifest, final = [
        str(rig.workspace / name) for name in ("HR.pptx", "template.json", "HR_092251.pptx")
    ]
    monkeypatch.setattr(delivery, "confirmed_delivery_versions",
                        lambda paths, **kw: {final: delivery.file_version(final)})
    await rig.start()
    try:
        turn = await rig.turn([
            _create(rig, ["report"]),
            ("tools", [("write_file", {"path": p, "content": p}) for p in (template, manifest, final)]),
            ("tools", [("send_file_to_user", {"abs_file_path_list": [final]})]),
            _text("初稿。"), _done(rig, ["report"]), _text("报告已准备好。"), _text("成品已发送。"),
        ])
        _assert_single_terminal(turn, ["report"])
        assert turn.disk == {"report": "completed"}
        assert turn.types.count("todo_close_drop") == 2
        assert turn.answer == "成品已发送。"
        # 并行写入的登记顺序取决于完成顺序，两份候选只能合成一条提醒。
        (iteration, role, prompt), = rig.model.file_prompts
        assert (iteration, role) == (7, "tool")
        assert prompt in {
            _file_prompt(final, f"{template}\n{manifest}"),
            _file_prompt(final, f"{manifest}\n{template}"),
        }
        send.assert_called_once_with({"abs_file_path_list": [final]})
        assert turn.closing_calls == 0
        _assert_flash_delivery_end(turn)
    finally:
        await rig.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", [
    "manual", "recovery", "partial", "edit_before", "edit_after", "failed_hook", "edit_with_draft",
    "delayed_mark", "edit_twice", "delayed_mark_with_draft", "delayed_mark_and_inspect", "read_only", "script_edit",
    "resend_after_edit_no_ledger",
])
async def test_flash_delivery_postprocess_only_covers_confirmed_hook_version(monkeypatch, tmp_path, scenario):
    """发送后加标不应误报或再次发送，真实改版和批次中的失败项仍须提示。"""
    from jiuwenswarm.agents.harness.common.rails import artifact_post_process_rail as post
    from jiuwenswarm.agents.harness.common.rails import deep_artifact_delivery_rail as delivery
    from jiuwenswarm.agents.harness.flash.rails import flash_turn_guard_rail as guard

    send = Mock()
    rig = _Rig(monkeypatch, tmp_path, extra_tools=[_Tool("send_file_to_user", send)])
    report = rig.workspace / "report.pptx"
    paths = [str(report)]
    if scenario == "partial":
        paths.append(str(rig.workspace / "appendix.pdf"))
    receipts = {}

    def send_once(args):
        receipts[str(report)] = delivery.file_version(str(report))
        if scenario == "edit_before":
            report.write_bytes(b"edited before hook")
        return "OK"

    async def _no_ledger(*args, **kwargs):
        # 会话台账写不进去时，只能靠 rail 自己清除改稿登记。
        return None

    async def mark(*, tool_name, artifact_paths, **kwargs):
        if tool_name != "send_file_to_user":
            return False
        for path in artifact_paths:
            file = Path(path)
            file.write_bytes(file.read_bytes() + b"-marked")
        return scenario != "failed_hook"

    send.side_effect = send_once
    check = AsyncMock(return_value=None)
    monkeypatch.setattr(guard, "_is_contract_governed", lambda: False)
    monkeypatch.setattr(post, "fire_artifact_hook", mark)
    monkeypatch.setattr(delivery, "confirmed_delivery_versions", lambda *a, **kw: receipts.copy())
    monkeypatch.setattr(delivery, "call_delivery_check_model", check)
    if scenario == "resend_after_edit_no_ledger":
        # 会话台账写不进去时，只能靠 rail 自己清除改稿登记。
        async def _no_ledger(*args, **kwargs):
            return None

        monkeypatch.setattr(delivery, "remember_postprocessed_versions", _no_ledger)
    steps = [
        ("tools", [("bash", {"path": path, "marker": True, "content": Path(path).stem})]) for path in paths
    ]
    if scenario == "recovery":
        steps.append(_text("文件已生成。"))
    steps.append(("tools", [("send_file_to_user", {"abs_file_path_list": paths})]))
    if scenario == "resend_after_edit_no_ledger":
        steps.append(("tools", [("write_file", {"file_path": report.name, "content": "real edit"})]))
        steps.append(("tools", [("send_file_to_user", {"abs_file_path_list": paths})]))
    if scenario.startswith("delayed_mark"):
        original = rig.model._reply

        def late_write():
            if send.called and report.read_bytes().endswith(b"-marked"):
                report.write_bytes(report.read_bytes() + b"-late")
            return original()

        monkeypatch.setattr(rig.model, "_reply", late_write)
    if scenario in ("edit_after", "edit_with_draft", "edit_twice"):
        steps.append(("tools", [("write_file", {"file_path": report.name, "content": "real edit"})]))
    if scenario == "script_edit":
        steps.append(("tools", [("bash", {"path": str(report), "marker": True, "content": "revised"})]))
    if scenario in ("delayed_mark_and_inspect", "read_only"):
        steps.append(("tools", [("bash", {"path": str(report), "marker": True, "rewrite": False})]))
    if scenario == "edit_twice":
        steps.append(("tools", [("write_file", {"file_path": report.name, "content": "final edit"})]))
    if scenario in ("edit_with_draft", "delayed_mark_with_draft"):
        steps.append(("tools", [("bash", {"path": str(rig.workspace / "draft.pdf"), "marker": True})]))
    await rig.start()
    try:
        turn = await rig.turn([*steps, _text("文件已生成。")])
        _assert_flash_delivery_end(turn)
        if scenario == "resend_after_edit_no_ledger":
            assert send.call_count == 2
        else:
            send.assert_called_once_with({"abs_file_path_list": paths})
        check.assert_not_awaited()
        assert receipts[str(report)] != delivery.file_version(str(report))
        draft = str(rig.workspace / "draft.pdf")
        expected = {
            "partial": _file_prompt(str(report), str(rig.workspace / "appendix.pdf")),
            "recovery": _file_prompt("无", str(report)),
            "edit_after": _file_prompt("无", str(report)),
            "edit_twice": _file_prompt("无", str(report)),
            "script_edit": _file_prompt("无", str(report)),
            "edit_with_draft": _file_prompt("无", f"{report}\n{draft}"),
            "delayed_mark_with_draft": _file_prompt("无", draft),
        }
        if scenario.startswith("delayed_mark"):
            assert report.read_bytes().endswith(b"-late")
        assert [text for _, _, text in rig.model.file_prompts] == (
            [expected[scenario]] if scenario in expected else []
        )
        assert turn.answer == ("已完成。" if scenario in expected and scenario != "recovery" else "文件已生成。")
    finally:
        await rig.stop()


@pytest.mark.parametrize("reason", [
    None, "", "   ", False, 0, [], {}, "unknown", "draft", "local_only", "not_final", "asking_confirmation",
])
def test_strict_delivery_parser_requires_an_explicit_decision(reason):
    from jiuwenswarm.agents.harness.common.rails.artifact_delivery import parse_delivery_check

    raw = json.dumps({"deliver": ["a"], "missing": ["a"], "skip_reason": reason})
    assert parse_delivery_check(raw, ["a"], strict=True).exempt


def test_strict_delivery_parser_rejects_missing_reason():
    from jiuwenswarm.agents.harness.common.rails.artifact_delivery import parse_delivery_check

    raw = json.dumps({"deliver": ["a"], "missing": ["a"]})
    assert parse_delivery_check(raw, ["a"], strict=True).skip_reason == "not_final"
    assert parse_delivery_check(raw, ["a"]).skip_reason == "none"


@pytest.mark.parametrize("reason", ["None", "none ", " none", " NoNe ", " DRAFT "])
def test_strict_delivery_parser_normalizes_explicit_reason(reason):
    from jiuwenswarm.agents.harness.common.rails.artifact_delivery import parse_delivery_check

    raw = json.dumps({"deliver": ["a"], "missing": ["a"], "skip_reason": reason})
    decision = parse_delivery_check(raw, ["a"], strict=True)
    assert decision.skip_reason == reason.strip().lower()
    assert decision.exempt == (decision.skip_reason == "draft")
    assert decision.deliver == decision.missing == ["a"]


# -- §7.2 第三组：终态边界（stub I / J / K / L / M）-------------------------------

async def _leave_unfinished(rig: _Rig) -> list[str]:
    """上一轮留下进行中的待办：建 3 项、不打卡、无视收尾催办。"""
    ids = _ids(3)
    turn = await rig.turn(
        [_create(rig, ids), _text("先做到这里。"), _text("本轮先结束。")], closing=_closing("dumb"),
    )
    _assert_single_terminal(turn, ids)
    assert turn.disk == {"s1": "in_progress", "s2": "pending", "s3": "pending"}
    return ids


@pytest.mark.asyncio
async def test_group3_resume_turn_judges_leftover_without_reopening_segment(monkeypatch, tmp_path, matrix_rounds):
    """stub I / M：续跑类请求（「继续」/ 补充说明轮）按续跑口径判定上一轮遗留项。"""
    rig = _Rig(monkeypatch, tmp_path)
    await rig.start()
    try:
        for round_index in matrix_rounds:
            ids = await _leave_unfinished(rig)
            supplement = bool(round_index % 2)
            query = "可以，开始生成吧" if supplement else "继续"
            steps = [_text("继续处理上一轮的任务。"), _text("上一轮遗留事项已处理完。")]
            if supplement:
                # 即便有成功的工作工具回执，也不能替模型修改 Todo。
                steps = [_work(f"part-{round_index}.md"), _text("上一轮遗留事项已处理完。")]
            turn = await rig.turn(steps, query=query, is_supplement=supplement, closing=_closing("smart"))

            terminal = _assert_single_terminal(turn, ids)
            assert turn.closing_calls == 0
            assert terminal["unfinished_todo_ids"] == ids
            if not supplement:
                # 零工作工具直接文本收尾：不重开上一轮的任务段，正文不落进任务卡。
                assert "task.start" not in turn.types
                assert terminal["outcome"] == "closed_unconfirmed", terminal
    finally:
        await rig.stop()


@pytest.mark.asyncio
async def test_group3_new_question_leaves_leftover_untouched(monkeypatch, tmp_path, matrix_rounds):
    """stub J：新问题不把上一轮的遗留项算进本回合，也不改写它们。"""
    rig = _Rig(monkeypatch, tmp_path)
    await rig.start()
    try:
        for _ in matrix_rounds:
            await _leave_unfinished(rig)
            turn = await rig.turn([_text("今天是晴天。")], query="今天天气怎么样")

            assert TURN_COMPLETE_STREAM_TYPE not in turn.types and turn.stream_ended
            terminal = turn.local_tasks
            assert terminal is not None
            assert terminal["outcome"] == "no_todos"
            assert terminal["todo_verdicts"] == [] and terminal["unfinished_todo_ids"] == []
            assert turn.disk == {"s1": "in_progress", "s2": "pending", "s3": "pending"}
            assert "todo.updated" not in turn.types
            assert turn.closing_calls == 0
            # 新问题不因上一轮的遗留任务被催办。
            assert "本轮仍未完成的待办" not in turn.answer
    finally:
        await rig.stop()


@pytest.mark.asyncio
async def test_group3_interrupt_wait_sends_no_terminal_and_resume_sends_one(monkeypatch, tmp_path, matrix_rounds):
    """stub K：中断等待的请求零终态事件；用户作答后的续跑请求恰发一个终态事件。"""
    rig = _Rig(monkeypatch, tmp_path)
    await rig.start()
    try:
        rng = random.Random(20261209 + matrix_rounds.start)
        for round_index in matrix_rounds:
            ids = _ids(1 + round_index % 3)
            waiting = await rig.turn(
                [_create(rig, ids), ("tools", [("request_review", {})])], stop_at=INTERACTION,
            )
            assert TURN_COMPLETE_STREAM_TYPE not in waiting.types
            assert waiting.turn_complete is None

            interactive = InteractiveInput()
            interactive.update(await rig.interrupted_tool_id(), {"approved": True, "feedback": "同意"})
            resumed = await rig.turn(
                [_work(f"review-{round_index}.md"), _text("已按确认继续完成。")],
                inputs={"query": interactive, "conversation_id": rig.session_id},
                closing=_closing(rng.choice(["smart", "dumb"]), rng),
            )
            _assert_single_terminal(resumed, ids)
            assert resumed.closing_calls == 0
    finally:
        await rig.stop()


@pytest.mark.asyncio
async def test_group3_contract_rejected_completion_is_unconfirmed(monkeypatch, tmp_path, matrix_rounds):
    """stub L：执行契约未完成的待办，修改失败后收尾仍为未确认。"""
    rig = _Rig(monkeypatch, tmp_path)
    await rig.start()

    async def contract_still_open(*, closing_ids=None, **_kwargs):
        return {"remaining": ["生成最终文件"]} if "s1" in (closing_ids or []) else {}

    monkeypatch.setattr(execution_contract, "check_completion", contract_still_open)
    try:
        for round_index in matrix_rounds:
            ids = _ids(2 + round_index % 2)
            steps = [_create(rig, ids)]
            if round_index % 2:
                # 模型自己想把契约未完成的 s1 标完成：修改引擎拒绝，状态不变。
                steps.append(_done(rig, ids[:1]))
            steps.extend([_work(f"contract-{round_index}.md"), _text("工作做完了。")])
            turn = await rig.turn(steps, closing=_closing("smart"))

            terminal = _assert_single_terminal(turn, ids)
            assert "s1" in terminal["unfinished_todo_ids"], terminal
            assert turn.closing_calls == 0
            assert not [item for item in terminal["todo_verdicts"]
                        if item["todo_id"] == "s1" and item["verdict"] == "completed"]
            assert turn.disk["s1"] != "completed"
    finally:
        await rig.stop()


# -- §7.3 三态矩阵：code / deep 兼容面 ---------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("profile", ["code", "deep"])
async def test_matrix_code_and_deep_keep_todo_and_turn_events_apart(monkeypatch, tmp_path, profile, matrix_rounds):
    """code / deep：保留原有的收尾判定；J6 双层并存——模型打卡的待办各有一个
    todo 级 task.complete，回合级 turn.complete 恰好一个，互不重复。"""
    rig = _Rig(monkeypatch, tmp_path, profile)
    await rig.start()
    try:
        rng = random.Random(20261209 + matrix_rounds.start)
        for round_index in matrix_rounds:
            ids = _ids(1 + round_index % 3)
            done = ids[:round_index % (len(ids) + 1)]
            steps = [_create(rig, ids)]
            if done:
                steps.append(_done(rig, done, ids[len(done)] if len(done) < len(ids) else None))
            if rng.random() < 0.5:
                steps.append(_work(f"note-{round_index}.md"))
            steps.append(_text("报告已完成。"))
            if len(done) < len(ids):
                steps.append(_text("报告确实完成了。"))
            closing = _closing(rng.choice(["smart", "dumb", "mixed", "garbage", "timeout"]), rng)
            turn = await rig.turn(steps, closing=closing)

            _assert_single_terminal(turn, ids)
            assert turn.types.count(TURN_COMPLETE_STREAM_TYPE) == 1
            if profile == "deep":
                # J6 双层并存：todo 级 task.complete 只来自模型打卡，回合级恰好一帧。
                assert turn.types.count("task.complete") == len(done), turn.types
    finally:
        await rig.stop()


@pytest.mark.asyncio
async def test_matrix_deep_generation_filter_excludes_stale_leftover(monkeypatch, tmp_path, matrix_rounds):
    """deep：新问题切换待办代际后，上一轮的遗留项不再进入本回合判定。"""
    rig = _Rig(monkeypatch, tmp_path, "deep")
    await rig.start()
    try:
        for _ in matrix_rounds:
            await _leave_unfinished(rig)
            # 适配层在新问题请求入口切换代际；这里直接 bump 会话态里的代际 token。
            bump_todo_generation_token(rig.session)
            turn = await rig.turn([_text("上一轮的事项不再继续。")], query="换个话题")

            assert turn.types.count(TURN_COMPLETE_STREAM_TYPE) == 1
            terminal = turn.turn_complete
            assert terminal is not None
            assert terminal["outcome"] == "no_todos" and terminal["todo_verdicts"] == []
            assert turn.disk == {"s1": "in_progress", "s2": "pending", "s3": "pending"}
    finally:
        await rig.stop()


@pytest.mark.asyncio
async def test_deep_auto_continued_round_inherits_unfinished_todos(monkeypatch, tmp_path):
    """deep：同一请求自动再跑一轮时每轮各发一帧终态，续跑轮沿用该请求未完成的待办。"""
    rig = _Rig(monkeypatch, tmp_path, "deep", auto_continue=True)
    await rig.start()
    ids = _ids(3)
    closing_calls = []

    def closing(prompt: dict) -> str:
        # 第一轮收尾时不确认任何项，待办仍未完成，agent-core 自动续跑；之后判完成。
        closing_calls.append(len(prompt["unfinished_todos"]))
        verdict = "unconfirmed" if len(closing_calls) == 1 else "completed"
        return json.dumps({"todo_verdicts": [
            {"todo_id": row["id"], "verdict": verdict, "reason": "stub"} for row in prompt["unfinished_todos"]
        ], "deliver": []}, ensure_ascii=False)

    try:
        steps = [_create(rig, ids), _text("先做到这里。"), _text("本轮先结束。"),
                 _work("continued.md"), _text("继续处理。"), _text("全部完成。")]
        turn = await rig.turn(steps, closing=closing)
        frames = [payload for kind, payload in turn.frames if kind == TURN_COMPLETE_STREAM_TYPE]

        assert len(frames) >= 2, "盘上还有未完成待办时应自动续跑，每轮各发一帧"
        assert turn.types.count("answer") >= 2  # 每一轮各有一条最终回复
        assert frames[0]["outcome"] == "closed_unconfirmed"
        assert sorted(frames[0]["unfinished_todo_ids"]) == ids
        # 续跑轮不得按新问题取数（否则模型不碰待办时就是 no_todos）：
        # 最后一帧之前，每一帧都覆盖该请求的全部待办。
        for frame in frames[:-1]:
            assert sorted(item["todo_id"] for item in frame["todo_verdicts"]) == ids, frame
            assert frame["outcome"] != "no_todos", frame
        final = frames[-1]
        assert final["outcome"] in {"completed", "no_todos"}, final
        assert turn.disk == {todo_id: "completed" for todo_id in ids}
    finally:
        await rig.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["明天提醒我开会，现在就做报告", "帮我添加一个待办：整理报告"])
async def test_flash_todo_plans_only_the_tool_arguments(monkeypatch, tmp_path, text):
    """用户消息里的提醒词不能拦截执行计划，也不能将普通任务改写为持久提醒。"""
    rig = _Rig(monkeypatch, tmp_path)
    await rig.start()
    try:
        query = "你收到一条消息：\n" + json.dumps({
            "type": "user input", "source": "officeclaw", "preferred_response_language": "cn", "content": text,
        }, ensure_ascii=False)
        create = {"action": "create", "todos": [{"id": "report", "content": "整理报告"}]}
        turn = await rig.turn([
            ("tools", [("todo", create)]), _done(rig, ["report"]), _text("报告已整理。"),
        ], query=query)
        assert turn.disk == {"report": "completed"}
        snapshots = [body["tasks"] for kind, body in turn.frames if kind == "task.update"]
        assert [rows[0]["status"] for rows in snapshots] == ["in_progress", "completed"]
        assert all(len(rows) == 1 and rows[0]["task_content"] == "整理报告" for rows in snapshots)
        rows = await rig._disk_rows()
        assert not (rows[0].meta_data or {}).get("persistent")
        assert "todo.updated" not in turn.types and "turn.complete" not in turn.types
    finally:
        await rig.stop()


@pytest.mark.asyncio
async def test_personal_reminders_are_not_execution_work(monkeypatch, tmp_path):
    rig = _Rig(monkeypatch, tmp_path)
    await rig.start()
    try:
        item = {"id": "memo", "content": "明天下午2点提交报告"}
        # A previous release stored user reminders in the same file. Exercise real CAS.
        engine = rig.todo_rail.engines["list"]
        path = Path(engine._get_file_path(rig.session_id))
        path.parent.mkdir(parents=True, exist_ok=True)
        old = dict(item, status="pending", meta_data={"persistent": True, "unknown": 42})
        path.write_text(json.dumps({"todos": [old], "revision": 7, "plan_id": "old"}), encoding="utf-8")
        turn = await rig.turn([_create(rig, ["A"]), _done(rig, ["A"]), _text("已整理。")], query="整理报告")
        assert turn.disk == {"A": "completed", "memo": "pending"}
        assert all("memo" not in str(body) for k, body in turn.frames if k.startswith("task."))
        for args in [
            {"action": "list"}, {"action": "get", "id": "memo"},
            {"action": "modify", "modify_action": "delete", "ids": ["memo"]},
            {"action": "modify", "modify_action": "update", "todos": [dict(item, content="new")]},
        ]:
            turn = await rig.turn([("tools", [("todo", args)]), _text("无法操作个人提醒。")],
                                  query="把提交报告这个待办删了")
            assert not any(k.startswith("task.") for k in turn.types)
            assert not any(item["content"] in str(body) for k, body in turn.frames if k == "tool_result")
            assert old in json.loads(path.read_text(encoding="utf-8"))["todos"]
    finally:
        await rig.stop()


@pytest.mark.asyncio
async def test_unfinished_notice_shown_once_and_excluded_from_next_model_input(monkeypatch, tmp_path):
    rig = _Rig(monkeypatch, tmp_path)
    await rig.start()
    marker = "本轮仍未完成的待办："
    try:
        first = await rig.turn([_create(rig, ["report"]), _text("草稿"), _text("等待核实。")])
        assert first.answer.count(marker) == 1
        seen = []
        invoke = rig.model.invoke

        async def capture(messages, **kwargs):
            seen.extend(m.get("content") if isinstance(m, dict) else m.content for m in messages)
            return await invoke(messages, **kwargs)

        monkeypatch.setattr(rig.model, "invoke", capture)
        second = await rig.turn([_text("草稿"), _text(first.answer)], query="继续")
        assert any("等待核实。" in str(text) for text in seen)
        assert not any(marker in str(text) for text in seen)
        assert second.answer == first.answer
    finally:
        await rig.stop()


@pytest.mark.asyncio
async def test_continue_restores_existing_plan_until_explicit_replacement(monkeypatch, tmp_path):
    rig = _Rig(monkeypatch, tmp_path)
    await rig.start()
    try:
        first = await rig.turn([_create(rig, ["X", "Y"]), _text("暂停"), _text("等待下一步。")])
        original = next(body["todo_meta"] for kind, body in first.frames if kind == "task.update")
        resumed = await rig.turn([
            ("tools", [("todo", {"action": "list"})]), _work(), _done(rig, ["X", "Y"]), _text("已复核。"),
        ], query="继续")
        updates = [body["todo_meta"] for kind, body in resumed.frames if kind == "task.update"]
        assert updates == [original, {"plan_id": original["plan_id"], "revision": original["revision"] + 1}]
        assert resumed.disk == {"X": "completed", "Y": "completed"}
    finally:
        await rig.stop()
