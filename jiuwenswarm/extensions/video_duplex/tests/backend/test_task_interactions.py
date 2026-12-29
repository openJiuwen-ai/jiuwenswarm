"""Task identity, queue retries and actual answer transport boundaries."""

import asyncio
from types import SimpleNamespace

import pytest

from jiuwenswarm.extensions.video_duplex.tests.backend.task_bridge_support import (
    agent_client,
    until,
)

from jiuwenswarm.extensions.video_duplex.tests.backend.task_bridge_support import (
    LocalCheckpoint,
)

from jiuwenswarm.extensions.video_duplex.backend.tasks import TaskService, TaskStore
from jiuwenswarm.extensions.video_duplex.backend.tasks.service import InteractionPending
from jiuwenswarm.extensions.video_duplex.backend.tasks.interactions import (
    information_question,
    native_approval_question,
)
from jiuwenswarm.server.runtime.video_task.execution import bind_task_execution
from jiuwenswarm.extensions.video_duplex.backend.task_adapter import AgentTaskExecutor
from jiuwenswarm.extensions.video_duplex.backend.video_search import execute_core_agent
from jiuwenswarm.extensions.video_duplex.backend.realtime_tools import (
    parse_qwen_omni_tool_call,
)

from jiuwenswarm.extensions.video_duplex.backend import video_search


def token(service, task):
    return service.store.read(task["id"])["interaction"]["id"]


def reply(text="5000"):
    return [{"question": "预算是多少？", "answer": text}]


def test_voice_answers_bind_original_text_and_reject_missing_or_mismatched_answers():
    from jiuwenswarm.extensions.video_duplex.backend.tasks.interactions import (
        validate_answers,
    )

    question = information_question(
        {
            "request_id": "q",
            "source": "ask_user_interrupt",
            "questions": [
                {"question": "请问总预算是多少（人民币）？"},
                {"question": "同行人数？"},
            ],
        }
    )
    answers = validate_answers(question, ["5000", "2"])
    assert [a["question"] for a in answers] == [
        q["question"] for q in question["questions"]
    ]
    assert [a["answer"] for a in answers] == ["5000", "2"]
    for invalid in [
        True,
        None,
        5000,
        {},
        {"question": "其他问题", "answer": "5000"},
        "",
    ]:
        with pytest.raises(ValueError):
            validate_answers(question, [invalid, "2"])
    with pytest.raises(ValueError):
        validate_answers(question, ["5000"])


async def test_voice_answer_replay_preserves_answer_dto_without_duplicate_execution(
    system,
):
    service, executor = system
    task = submit(service, "index")
    await until(lambda: service.store.read(task["id"])["output_closed"])
    args = ["230"]
    receipt = await service.answer(
        "user", "voice", task["id"], "indexed", token(service, task), answers=args
    )
    assert (
        await service.answer(
            "user", "voice", task["id"], "indexed", token(service, task), answers=args
        )
        == receipt
    )
    await until(lambda: service.store.read(task["id"])["status"] == "completed")
    assert service.store.read(task["id"])["result"]["answer"] == "230"


async def test_cancel_closes_only_the_exact_output_lease_without_claiming_settlement(
    system,
):
    from unittest.mock import AsyncMock
    from jiuwenswarm.server.runtime.video_task.execution import (
        TaskExecutionBinding,
        bind_task_output,
        close_task_output,
    )

    service, executor = system
    task = submit(service, "lease")
    checkpoint = TaskExecutionBinding(LocalCheckpoint(service.store, task), task, None)
    rail = SimpleNamespace(managed_tasks={task["core_session_id"]: checkpoint})
    stream = SimpleNamespace(close=AsyncMock())
    request = SimpleNamespace(
        session_id=task["core_session_id"], request_id=task["request_id"]
    )
    await bind_task_output(rail, request, stream)
    request.params = {"managed_task_request": "stale"}
    service.store.update(task["id"], lambda t: t.update(status="cancelling"))
    await close_task_output(rail, request)
    stream.close.assert_not_awaited()
    request.params["managed_task_request"] = task["request_id"]
    await close_task_output(rail, request)
    stream.close.assert_awaited_once_with(abort_active_round=False)
    assert not service.store.read(task["id"])["execution_settled"]
    assert service.store.read(task["id"])["status"] == "cancelling"


async def test_cancel_wakes_native_output_waiter_after_round_already_stopped(system):
    from openjiuwen.harness.schema.interaction import (
        OutputLeaseManager,
        InteractionOutputStream,
    )
    from jiuwenswarm.server.runtime.video_task.execution import (
        TaskExecutionBinding,
        bind_task_output,
        close_task_output,
    )

    service, _ = system
    task = submit(service, "idle-output")
    outputs = OutputLeaseManager()

    class Agent:
        async def next_output(self, lease):
            return await outputs.next_item(lease)

        async def detach_output(self, lease, *, abort_active_round):
            assert not abort_active_round
            await outputs.detach(lease)

    stream = InteractionOutputStream(Agent(), await outputs.attach())
    binding = TaskExecutionBinding(LocalCheckpoint(service.store, task), task, None)
    rail = SimpleNamespace(managed_tasks={task["core_session_id"]: binding})
    request = SimpleNamespace(
        session_id=task["core_session_id"],
        request_id=task["request_id"],
        params={"managed_task_request": task["request_id"]},
    )
    await bind_task_output(rail, request, stream)
    service.store.update(task["id"], lambda t: t.update(status="cancelling"))
    waiting = asyncio.create_task(anext(stream))
    await asyncio.sleep(0)
    await close_task_output(rail, request)
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(waiting, 1)
    assert not service.store.read(task["id"])["execution_settled"]


class QuestionExecutor:
    def __init__(self, store):
        self.store, self.calls, self.stops = store, [], []

    async def run(self, task, progress):
        self.calls.append(task)
        if task.get("resume_answer"):
            answer = AgentTaskExecutor.answer_input(task).to_agent_request()
            assert answer.params["request_id"] == "question-" + task["id"]
            self.store.update(task["id"], lambda t: t.update(execution_settled=True))
            return {"answer": answer.params["answers"][0]["custom_input"]}
        if task["instruction"] == "weather":
            self.store.update(task["id"], lambda t: t.update(execution_settled=True))
            return {"answer": "weather result"}
        interaction = information_question(
            {
                "request_id": "question-" + task["id"],
                "source": "ask_user_interrupt",
                "questions": [{"question": "预算是多少？"}],
            }
        )
        await progress({"stage": "interaction", "interaction": interaction})
        self.store.update(task["id"], lambda t: t.update(execution_settled=True))
        raise InteractionPending()

    async def cancel(self, task):
        self.stops.append(task["id"])


@pytest.fixture
async def system(tmp_path):
    store = TaskStore(tmp_path / "tasks.sqlite")
    executor = QuestionExecutor(store)
    service = TaskService(store, executor, concurrency=1)
    yield service, executor
    await service.close()


def submit(service, key, text="trip"):
    return service.submit(
        "user", "voice", key, text, {"independent": True, "resources": []}
    )


async def test_answer_resumes_same_task_and_waiting_releases_only_settled_capacity(
    system,
):
    service, executor = system
    settling = asyncio.Event()
    original_run = executor.run

    async def held_question(task, progress):
        async def observe(entry):
            await progress(entry)
            if entry.get("stage") == "interaction":
                await settling.wait()

        return await original_run(task, observe)

    executor.run = held_question
    trip = submit(service, "trip")
    await until(lambda: service.store.read(trip["id"])["status"] == "waiting_user")
    weather = submit(service, "weather", "weather")
    await asyncio.sleep(0.02)
    assert len(executor.calls) == 1
    assert service.store.read(weather["id"])["status"] == "queued"
    assert not service.store.read(trip["id"])["execution_settled"]
    settling.set()
    await until(lambda: service.store.read(weather["id"])["status"] == "completed")
    receipt = await service.answer(
        "user", "voice", trip["id"], "reply", token(service, trip), answers=reply()
    )
    assert (
        await service.answer(
            "user", "voice", trip["id"], "reply", token(service, trip), answers=reply()
        )
        == receipt
    )
    await until(lambda: service.store.read(trip["id"])["status"] == "completed")
    final = service.store.read(trip["id"])
    assert final["result"]["answer"] == "5000"
    assert final["core_session_id"] == trip["core_session_id"]
    assert final["request_id"] != trip["request_id"]
    assert len(service.snapshot("user", "voice")[0]) == 2
    assert len(executor.calls) == 3
    repeated = await service.answer(
        "user", "voice", trip["id"], "late", token(service, trip), answers=reply()
    )
    assert repeated["state"] == "already_answered"
    assert repeated["applied"] is False
    assert len(executor.calls) == 3


async def test_questions_do_not_cross_tasks_and_cancel_prevents_resume(system):
    service, executor = system
    a, b = submit(service, "a"), submit(service, "b")
    await until(lambda: service.store.read(b["id"])["output_closed"])
    before = service.snapshot("user", "voice")
    calls = len(executor.calls)
    for owner, scope, interaction_id in [
        ("other", "voice", token(service, a)),
        ("user", "other", token(service, a)),
        ("user", "voice", token(service, b)),
    ]:
        with pytest.raises(ValueError):
            await service.answer(
                owner, scope, a["id"], "bad", interaction_id, answers=reply()
            )
    assert service.snapshot("user", "voice") == before
    assert len(executor.calls) == calls
    assert executor.stops == []
    await service.cancel("user", "voice", a["id"], "cancel")
    await until(lambda: service.store.read(a["id"])["status"] == "cancelled")
    with pytest.raises(ValueError):
        await service.answer(
            "user", "voice", a["id"], "late", token(service, a), answers=reply()
        )
    await service.answer(
        "user", "voice", b["id"], "b-reply", token(service, b), answers=reply("230")
    )
    await until(lambda: service.store.read(b["id"])["status"] == "completed")
    assert service.store.read(b["id"])["result"]["answer"] == "230"
    assert len(executor.calls) == 3


async def test_reorder_receipt_replays_before_version_check(system):
    service, executor = system
    a, b = submit(service, "a"), submit(service, "b")
    version = service.snapshot("user", "voice")[1]
    receipt = service.reorder(
        "user", "voice", b["id"], version, a["id"], command_id="order"
    )
    assert (
        service.reorder("user", "voice", b["id"], version, a["id"], command_id="order")
        == receipt
    )
    with pytest.raises(ValueError):
        service.reorder("user", "voice", a["id"], version, b["id"], command_id="order")
    assert executor.calls == executor.stops == []


@pytest.mark.parametrize(
    "source", ["permission_interrupt", "confirm_interrupt", "evolution_interrupt"]
)
def test_approval_cards_are_not_information_forms(source):
    # Voice approvals go through the native approval answer path, never the information form path.
    with pytest.raises(ValueError):
        information_question(
            {
                "request_id": "approval",
                "source": source,
                "questions": [{"question": "允许吗？"}],
            }
        )


def test_native_approval_accepts_authorization_prompt_answers():
    from jiuwenswarm.extensions.video_duplex.backend.tasks.interactions import (
        validate_native_approval_answers,
    )

    interaction = native_approval_question(
        {
            "request_id": "core-approval",
            "source": "permission_interrupt",
            "questions": [{"question": "允许执行？", "card_id": "card-1"}],
        }
    )
    resolved = validate_native_approval_answers(
        interaction,
        [{"selected_options": ["allow_once"], "card_id": "card-1"}],
    )
    assert resolved == [
        {
            "question": "允许执行？",
            "answer": "",
            "selected_options": ["allow_once"],
            "card_id": "card-1",
        }
    ]
    with pytest.raises(ValueError, match="does not match"):
        validate_native_approval_answers(
            interaction,
            [{"question": "别的问题", "selected_options": ["allow_once"]}],
        )


@pytest.mark.parametrize("size", [128, 129, 512])
def test_native_approval_preserves_long_call_alias(size):
    from jiuwenswarm.extensions.video_duplex.backend.tasks.interactions import (
        validate_native_approval_answers,
    )

    call_id = "c" * size
    interaction = native_approval_question(
        {
            "request_id": call_id,
            "source": "permission_interrupt",
            "questions": [{"question": "Continue?", "card_id": call_id}],
        }
    )
    answers = validate_native_approval_answers(
        interaction,
        [{"selected_options": ["allow_once"], "card_id": f" {call_id} "}],
    )
    assert answers[0]["card_id"] == call_id


@pytest.mark.parametrize("mode,work_mode", [("agent", "work"), ("team.design", "")])
def test_answer_input_preserves_permission_card_id(mode, work_mode):
    request = AgentTaskExecutor.answer_input(
        {
            "request_id": "video-core-1",
            "core_session_id": "core-session",
            "resume_answer": True,
            "request": {
                "execution_target": {
                    "mode": mode,
                    "work_mode": work_mode,
                    "project_dir": "design-project",
                }
            },
            "interaction": {
                "request_id": "core-approval",
                "interrupt_id": "intr-approval",
                "source": "permission_interrupt",
                "operation_id": "op-1",
                "answers": [
                    {
                        "question": "允许执行？",
                        "answer": "",
                        "selected_options": ["allow_once"],
                        "card_id": "card-1",
                    }
                ],
            },
        }
    )
    assert request.answers == (
        {
            "question": "允许执行？",
            "custom_input": "",
            "selected_options": ["allow_once"],
            "card_id": "card-1",
        },
    )
    assert request.interrupt_id == "intr-approval"
    assert request.to_agent_request().params["interrupt_id"] == "intr-approval"
    assert request.mode == mode
    assert request.work_mode == work_mode
    assert request.project_dir == "design-project"


def test_projected_questions_keep_the_interrupt_id_of_the_event():
    voice = information_question(
        {
            "request_id": "q",
            "interrupt_id": "intr-q",
            "source": "ask_user_interrupt",
            "questions": [{"question": "预算？"}],
        }
    )
    native = native_approval_question(
        {
            "request_id": "core-approval",
            "interrupt_id": "intr-approval",
            "source": "permission_interrupt",
            "questions": [{"question": "允许执行？"}],
        }
    )
    legacy = information_question(
        {
            "request_id": "q",
            "source": "ask_user_interrupt",
            "questions": [{"question": "预算？"}],
        }
    )

    assert voice["interrupt_id"] == "intr-q"
    assert native["interrupt_id"] == "intr-approval"
    assert legacy["interrupt_id"] == ""


@pytest.mark.parametrize("source", ["permission_interrupt", "confirm_interrupt"])
@pytest.mark.parametrize(
    "answer_extra",
    [
        {},
        {"card_id": None},
        {"card_id": ""},
        {"card_id": " \t"},
        {"card_id": 123},
        {"card_id": "c" * 513},
    ],
)
async def test_native_permission_answer_resumes_only_the_matching_task(
    tmp_path, source, answer_extra
):
    store = TaskStore(tmp_path / "approval.sqlite")
    calls = []

    class ApprovalExecutor:
        async def run(self, task, progress):
            calls.append(task["request_id"])
            if task.get("resume_answer"):
                assert task["interaction"]["answers"] == [
                    {
                        "question": "允许执行？",
                        "answer": "",
                        "selected_options": ["allow_once"],
                    }
                ]
                return {"answer": "approved"}
            await progress(
                {
                    "stage": "interaction",
                    "interaction": native_approval_question(
                        {
                            "request_id": "core-approval",
                            "source": source,
                            "questions": [{"question": "允许执行？"}],
                        }
                    ),
                }
            )
            store.update(task["id"], lambda row: row.update(execution_settled=True))
            raise InteractionPending()

    service = TaskService(store, ApprovalExecutor())
    try:
        task = submit(service, "native-permission")
        await until(
            lambda: store.read(task["id"])["status"] == "waiting_user"
            and store.read(task["id"])["output_closed"]
        )
        answer = [{"selected_options": ["allow_once"], **answer_extra}]
        error = (
            "manual click"
            if source == "permission_interrupt"
            else "one of the card options"
        )
        with pytest.raises(ValueError, match=error):
            await service.answer(
                "user",
                "voice",
                task["id"],
                "voice-answer",
                token(service, task),
                answers=answer,
            )
        with pytest.raises(ValueError):
            await service.answer(
                "other",
                "voice",
                task["id"],
                "wrong-owner",
                token(service, task),
                answers=answer,
                native_ui=True,
            )
        with pytest.raises(ValueError):
            await service.answer(
                "user",
                "voice",
                task["id"],
                "wrong-question",
                "stale",
                answers=answer,
                native_ui=True,
            )
        assert len(calls) == 1
        await service.answer(
            "user",
            "voice",
            task["id"],
            "ui-answer",
            token(service, task),
            answers=answer,
            native_ui=True,
        )
        await until(lambda: store.read(task["id"])["status"] == "completed")
        assert len(calls) == 2
        assert store.read(task["id"])["result"]["answer"] == "approved"
    finally:
        await service.close()


@pytest.mark.parametrize("invalid_card_id", [None, "", " \t", 123, "c" * 513])
async def test_native_permission_rejects_invalid_alias_without_accepting_interaction(
    tmp_path,
    invalid_card_id,
):
    store = TaskStore(tmp_path / "auth-prompt.sqlite")

    class ApprovalExecutor:
        async def run(self, task, progress):
            if task.get("resume_answer"):
                assert task["interaction"]["answers"] == [
                    {
                        "question": "允许执行？",
                        "answer": "",
                        "selected_options": ["allow_once"],
                        "card_id": "core-approval",
                    }
                ]
                return {"answer": "approved"}
            await progress(
                {
                    "stage": "interaction",
                    "interaction": native_approval_question(
                        {
                            "request_id": "core-approval",
                            "source": "permission_interrupt",
                            "questions": [
                                {"question": "允许执行？", "card_id": "core-approval"}
                            ],
                        }
                    ),
                }
            )
            store.update(task["id"], lambda row: row.update(execution_settled=True))
            raise InteractionPending()

    service = TaskService(store, ApprovalExecutor())
    try:
        task = submit(service, "auth-prompt")
        await until(
            lambda: store.read(task["id"])["status"] == "waiting_user"
            and store.read(task["id"])["output_closed"]
        )
        pending = store.read(task["id"])
        with pytest.raises(ValueError, match="Invalid approval card ID"):
            await service.answer(
                "user",
                "voice",
                task["id"],
                "invalid-answer",
                token(service, task),
                answers=[
                    {"selected_options": ["allow_once"], "card_id": invalid_card_id}
                ],
                native_ui=True,
            )
        assert store.read(task["id"]) == pending
        await service.answer(
            "user",
            "voice",
            task["id"],
            "ui-answer",
            token(service, task),
            answers=[{"selected_options": ["allow_once"], "card_id": "core-approval"}],
            native_ui=True,
        )
        await until(lambda: store.read(task["id"])["status"] == "completed")
        assert store.read(task["id"])["result"]["answer"] == "approved"
    finally:
        await service.close()


@pytest.mark.parametrize("size", [128, 129, 512])
@pytest.mark.parametrize("decision", ["allow_once", "reject"])
async def test_native_smart_long_alias_reaches_runtime_by_request_id(
    tmp_path, monkeypatch, size, decision
):
    from jiuwenswarm.server.runtime.agent_adapter import interface

    monkeypatch.setattr(interface, "get_config", lambda: {})
    host = object.__new__(interface.JiuWenSwarm)
    call_id = "c" * size
    store = TaskStore(tmp_path / "smart-alias.sqlite")
    resumed = []

    class ApprovalExecutor:
        async def run(self, task, progress):
            if task.get("resume_answer"):
                request = AgentTaskExecutor.answer_input(task).to_agent_request()
                assert request.params["request_id"] == call_id
                assert request.params["answers"][0]["card_id"] == call_id
                inputs, _, _ = host.build_inputs(request)
                interactive = inputs["query"]
                assert list(interactive.user_inputs) == [call_id]
                assert interactive.user_inputs[call_id]["approved"] is (
                    decision == "allow_once"
                )
                resumed.append(task["id"])
                return {"answer": "settled"}
            await progress(
                {
                    "stage": "interaction",
                    "interaction": native_approval_question(
                        {
                            "request_id": call_id,
                            "source": "permission_interrupt",
                            "questions": [
                                {"question": "Continue?", "card_id": call_id}
                            ],
                        }
                    ),
                }
            )
            store.update(task["id"], lambda row: row.update(execution_settled=True))
            raise InteractionPending()

    service = TaskService(store, ApprovalExecutor())
    try:
        task = submit(service, "smart-alias")
        await until(
            lambda: store.read(task["id"])["status"] == "waiting_user"
            and store.read(task["id"])["output_closed"]
        )
        await service.answer(
            "user",
            "voice",
            task["id"],
            "smart-answer",
            token(service, task),
            answers=[{"selected_options": [decision], "card_id": f" {call_id} "}],
            native_ui=True,
        )
        await until(lambda: store.read(task["id"])["status"] == "completed")
        assert resumed == [task["id"]]
    finally:
        await service.close()


async def test_native_permission_card_replays_and_closes_on_resolution():
    from jiuwenswarm.extensions.video_duplex.backend.task_adapter import (
        VideoSearchManager,
    )

    events = []

    class Channel:
        async def send_event(self, ws, name, payload):
            events.append((ws, name, payload))

    manager = VideoSearchManager.__new__(VideoSearchManager)
    manager.channel = Channel()
    manager._approval_cards = {}  # pylint: disable=protected-access
    task = {
        "id": "job",
        "session": "task-duplex:web-session",
        "status": "waiting_user",
        "interaction": {
            **native_approval_question(
                {
                    "request_id": "core-approval",
                    "interrupt_id": "intr-approval",
                    "source": "permission_interrupt",
                    "questions": [{"question": "允许执行？"}],
                }
            ),
            "id": "interaction-1",
        },
    }
    ws = object()
    key = ("owner", task["session"], id(ws))
    await manager._sync_approval_card(ws, task, key)  # pylint: disable=protected-access
    await manager._sync_approval_card(ws, task, key)  # pylint: disable=protected-access
    assert [name for _, name, _ in events] == ["chat.ask_user_question"]
    assert events[0][2]["session_id"] == "web-session"
    assert events[0][2]["duplex_job_id"] == "job"
    assert events[0][2]["interrupt_id"] == "intr-approval"
    task["interaction"]["state"] = "accepted"
    await manager._sync_approval_card(ws, task, key)  # pylint: disable=protected-access
    assert events[-1][1] == "video.search.confirmation_closed"
    task["interaction"]["state"] = "pending"
    resumed_ws = object()
    await manager._sync_approval_card(  # pylint: disable=protected-access
        resumed_ws, task, ("owner", task["session"], id(resumed_ws))
    )
    assert events[-1][0] is resumed_ws
    assert events[-1][1] == "chat.ask_user_question"


@pytest.mark.parametrize(
    "args",
    [
        {"job_id": "a", "queue_version": 1, "action": "before"},
        {"job_id": "a", "queue_version": 1, "action": "next", "before_job_id": "b"},
        {"job_id": "a", "queue_version": 1, "action": "preempt"},
    ],
)
def test_ambiguous_or_destructive_queue_arguments_are_rejected(args):
    with pytest.raises(ValueError):
        parse_qwen_omni_tool_call(
            {"name": "jiuwen_task_reorder", "call_id": "call", "arguments": args}
        )


@pytest.mark.parametrize(
    "source", ["ask_user_interrupt", "permission_interrupt", "confirm_interrupt"]
)
async def test_agent_question_is_not_a_completed_result(source):
    progress = []

    async def observe(entry):
        progress.append(entry)

    with pytest.raises(InteractionPending):
        await execute_core_agent(
            agent_client(
                frames=[
                    {
                        "event_type": "chat.ask_user_question",
                        "request_id": "q",
                        "source": source,
                        "questions": [{"question": "预算是多少？"}],
                    },
                    {"event_type": "chat.final", "content": "等待预算"},
                ]
            ),
            question="trip",
            query="trip",
            visual_context="",
            search_session_id="voice",
            on_progress=observe,
        )
    assert progress[0]["interaction"]["request_id"] == "q"
    assert progress[0]["interaction"]["source"] == source


async def test_answer_ack_does_not_finish_the_original_live_stream(tmp_path):
    store = TaskStore(tmp_path / "tasks.sqlite")
    gate = asyncio.Event()

    class LiveExecutor:
        async def run(self, task, progress):
            await progress(
                {
                    "stage": "interaction",
                    "interaction": information_question(
                        {
                            "request_id": "live",
                            "source": "ask_user",
                            "questions": [{"question": "预算是多少？"}],
                        }
                    ),
                }
            )
            await gate.wait()
            store.update(task["id"], lambda t: t.update(execution_settled=True))
            return {"answer": "5000"}

        async def answer(self, task):
            assert task["interaction"]["answers"] == reply()

    service = TaskService(store, LiveExecutor())
    try:
        task = submit(service, "live")
        await until(lambda: store.read(task["id"])["status"] == "waiting_user")
        await service.answer(
            "user", "voice", task["id"], "answer", token(service, task), answers=reply()
        )
        assert store.read(task["id"])["status"] == "running"
        assert store.read(task["id"])["result"] is None
        gate.set()
        await until(lambda: store.read(task["id"])["status"] == "completed")
    finally:
        await service.close()


async def test_repeated_question_never_replays_an_accepted_answer(system):
    service, executor = system
    original_run = executor.run
    callbacks = []

    async def repeat(task, progress):
        callbacks.append(progress)
        if not task.get("resume_answer"):
            return await original_run(task, progress)
        executor.calls.append(task)
        assert task["interaction"]["state"] == "submitted"
        await progress(
            {
                "stage": "interaction",
                "interaction": information_question(
                    {
                        "request_id": "question-" + task["id"],
                        "source": "ask_user_interrupt",
                        "questions": [{"question": "预算是多少？"}],
                    }
                ),
            }
        )
        service.store.update(task["id"], lambda t: t.update(execution_settled=True))
        raise InteractionPending()

    executor.run = repeat
    task = submit(service, "repeat")
    await until(lambda: service.store.read(task["id"])["output_closed"])
    old_token = token(service, task)
    await service.answer(
        "user", "voice", task["id"], "answer", old_token, answers=reply()
    )
    await until(
        lambda: (
            len(executor.calls) == 2 and service.store.read(task["id"])["output_closed"]
        )
    )
    await asyncio.sleep(0.03)
    assert len(executor.calls) == 2
    assert service.store.read(task["id"])["interaction"]["state"] == "pending"
    current = service.store.read(task["id"])
    assert executor.calls[0]["request_id"] != executor.calls[1]["request_id"]
    await callbacks[0](
        {"stage": "tool_result", "content": "late result from before resume"}
    )
    assert service.store.read(task["id"]) == current
    with pytest.raises(ValueError):
        await service.answer(
            "user", "voice", task["id"], "stale-answer", old_token, answers=reply()
        )


async def test_cancel_accepted_answer_before_dispatch_does_not_resume(system):
    service, executor = system
    original = executor.run
    gate = asyncio.Event()

    async def run(task, progress):
        if task["instruction"] == "hold":
            executor.calls.append(task)
            await gate.wait()
            return {"answer": "held"}
        return await original(task, progress)

    executor.run = run
    task = submit(service, "question")
    await until(lambda: service.store.read(task["id"])["output_closed"])
    submit(service, "hold", "hold")
    await until(lambda: len(executor.calls) == 2)
    old_request = service.store.read(task["id"])["request_id"]
    await service.answer(
        "user", "voice", task["id"], "answer", token(service, task), answers=reply()
    )
    assert service.store.read(task["id"])["status"] == "queued"
    await service.cancel("user", "voice", task["id"], "cancel")
    await until(lambda: service.store.read(task["id"])["status"] == "cancelled")
    assert service.store.read(task["id"])["request_id"] == old_request
    assert executor.stops == [task["id"]]
    assert len(executor.calls) == 2


async def test_restart_retains_questions_until_native_state_is_known(system):
    service, executor = system
    task = submit(service, "restart")
    await until(lambda: service.store.read(task["id"])["output_closed"])
    await service.close()
    restarted = TaskService(service.store, executor)
    try:
        current = restarted.get("user", "voice", task["id"])
        assert current["status"] == "unknown"
        assert current["interaction"]["state"] == "pending"
        with pytest.raises(ValueError):
            await restarted.answer(
                "user",
                "voice",
                task["id"],
                "late",
                token(service, task),
                answers=reply(),
            )
        assert len(executor.calls) == 1
    finally:
        await restarted.close()


async def test_shared_adapter_forwards_managed_task_to_session_agent():
    request = SimpleNamespace(
        channel_id="video_tool",
        session_id="managed-task-" + "a" * 32,
        request_id="task-forward",
        params={},
    )
    shared = SimpleNamespace(_is_session_scoped_adapter=False)
    inputs = {"query": "weather"}
    async with bind_task_execution(request, shared, inputs):
        assert "run" not in inputs
    assert inputs == {"query": "weather"}


async def test_session_adapter_without_agent_still_rejects_managed_task():
    request = SimpleNamespace(
        channel_id="video_tool",
        session_id="managed-task-" + "b" * 32,
        request_id="task-missing-agent",
        params={
            "managed_task_binding": {"endpoint": "checkpoint", "task_id": "task-1"}
        },
        user_id="user",
    )
    adapter = SimpleNamespace(
        _is_session_scoped_adapter=True,
        task_execution_binding=(
            SimpleNamespace(_react_agent=None),
            SimpleNamespace(managed_tasks={}),
        ),
    )
    with pytest.raises(RuntimeError, match="session-owned Agent"):
        async with bind_task_execution(request, adapter, {}):
            pytest.fail("A session adapter without its Agent must not run the task")


async def test_managed_execution_without_authoritative_record_is_rejected(tmp_path):
    path = tmp_path / "missing.sqlite"
    request = SimpleNamespace(
        channel_id="video_tool",
        session_id="managed-task-missing",
        request_id="stale",
        params={},
        user_id="user",
    )
    adapter = SimpleNamespace(_is_session_scoped_adapter=True)
    for create_database in (False, True):
        if create_database:
            TaskStore(path)
        with pytest.raises(RuntimeError, match="Managed task"):
            async with bind_task_execution(request, adapter, {}):
                pytest.fail("No Agent may run without its task record")


async def test_completed_resumed_task_survives_restart(system):
    service, executor = system
    task = submit(service, "completed-resume")
    await until(lambda: service.store.read(task["id"])["output_closed"])
    await service.answer(
        "user", "voice", task["id"], "answer", token(service, task), answers=reply()
    )
    await until(lambda: service.store.read(task["id"])["status"] == "completed")
    await service.close()
    restarted = TaskService(service.store, executor)
    try:
        assert restarted.get("user", "voice", task["id"])["result"]["answer"] == "5000"
        assert restarted.get("user", "voice", task["id"])["status"] == "completed"
        assert len(executor.calls) == 2
    finally:
        await restarted.close()


async def test_slow_notification_cannot_hide_durable_cancel_receipt(system):
    service, executor = system
    task = submit(service, "cancel-before-start")

    async def blocked(_task):
        await asyncio.Event().wait()

    service.on_change = blocked
    async with asyncio.timeout(3):
        receipt = await service.cancel("user", "voice", task["id"], "stop")
    assert receipt["state"] == "cancelled"
    assert executor.calls == []


async def test_confirmed_native_cancellation_closes_stuck_output_observer(tmp_path):
    store = TaskStore(tmp_path / "tasks.sqlite")
    entered = asyncio.Event()

    class Executor:
        async def run(self, task, progress):
            entered.set()
            await asyncio.Event().wait()

        async def cancel(self, task):
            store.update(
                task["id"],
                lambda t: t.update(execution_settled=True, execution_cancelled=True),
            )

    service = TaskService(store, Executor())
    try:
        task = submit(service, "stuck-output")
        await entered.wait()
        receipt = await service.cancel("user", "voice", task["id"], "stop")
        assert receipt["state"] == "accepted"
        await until(lambda: store.read(task["id"])["status"] == "cancelled")
        assert store.read(task["id"])["output_closed"]
    finally:
        await service.close()


SCOPE = "task-duplex:chat"


OPTIONS = [
    {"label": "允许", "value": "allow_once"},
    {"label": "拒绝", "value": "reject"},
]


class CoreSession:
    """One Core session shared by typed chat and voice tasks."""

    def __init__(self, store):
        self.store, self.card_live, self.runs, self.probes = store, False, [], 0

    async def pending_interrupt(self, task):
        self.probes += 1
        return self.card_live

    async def run(self, task, progress):
        # Core refuses a managed task while a card waits (interface_deep guard).
        assert not self.card_live or task.get("resume_answer"), (
            "task was fed to a live card"
        )
        self.runs.append((task["instruction"], bool(task.get("resume_answer"))))
        if task["instruction"] == "删除文件" and not task.get("resume_answer"):
            await progress(
                {
                    "stage": "interaction",
                    "interaction": native_approval_question(
                        {
                            "request_id": "core-approval",
                            "source": "confirm_interrupt",
                            "questions": [
                                {
                                    "question": "允许删除？",
                                    "options": OPTIONS,
                                    "card_id": "card-1",
                                }
                            ],
                        }
                    ),
                }
            )
            self.card_live = True
            self.store.update(task["id"], lambda t: t.update(execution_settled=True))
            raise InteractionPending()
        if task.get("resume_answer"):
            self.card_live = False
            picked = task["interaction"]["answers"][0]["selected_options"]
            return {"answer": "deleted" if picked == ["允许"] else "kept"}
        return {"answer": "done " + task["instruction"]}


@pytest.mark.parametrize("spoken", ["允许", "拒绝"])
async def test_delayed_settlement_does_not_expire_approval(
    tmp_path, monkeypatch, spoken
):
    from unittest.mock import AsyncMock
    from jiuwenswarm.extensions.video_duplex.backend import task_adapter

    real_timeout = asyncio.timeout
    monkeypatch.setattr(
        asyncio, "timeout", lambda delay: real_timeout(0.02 if delay == 20 else delay)
    )
    monkeypatch.setattr(
        task_adapter, "task_agent_query", AsyncMock(return_value={"files": []})
    )
    store = TaskStore(tmp_path / "delayed-card.sqlite")

    class DelayedApproval(task_adapter.AgentTaskExecutor):
        def __init__(self):
            super().__init__(None, store, None)
            self.calls = []

        async def _run(self, task, progress, context):
            self.calls.append(bool(task.get("resume_answer")))
            store.update(task["id"], lambda t: t.update(execution_bound=True))
            if not task.get("resume_answer"):
                await progress(
                    {
                        "stage": "interaction",
                        "interaction": native_approval_question(
                            {
                                "request_id": "delayed-card",
                                "source": "confirm_interrupt",
                                "questions": [
                                    {
                                        "question": "允许执行？",
                                        "options": OPTIONS,
                                        "card_id": "card-1",
                                    }
                                ],
                            }
                        ),
                    }
                )
                raise InteractionPending()
            store.update(task["id"], lambda t: t.update(execution_settled=True))
            return {"answer": "done"}

    executor = DelayedApproval()
    service = TaskService(store, executor)
    try:
        task = service.submit(
            "alice",
            SCOPE,
            "create",
            "执行操作",
            {
                "execution_target": {"mode": "agent", "work_mode": "work"},
            },
        )
        await until(lambda: store.read(task["id"])["status"] == "waiting_user")
        # Exceed the shortened ordinary settlement deadline before answering.
        await asyncio.sleep(0.1)
        current = store.read(task["id"])
        assert current["status"] == "waiting_user"
        assert current["interaction"]["state"] == "pending"
        assert not current["execution_settled"]
        await service.answer(
            "alice",
            SCOPE,
            task["id"],
            "answer",
            current["interaction"]["id"],
            answers=[spoken],
        )
        await asyncio.sleep(0.05)
        assert executor.calls == [False], (
            "do not resume before the old invocation settles"
        )
        store.update(task["id"], lambda t: t.update(execution_settled=True))
        await until(lambda: store.read(task["id"])["status"] == "completed")
        assert executor.calls == [False, True]
        assert store.read(task["id"])["interaction"]["answers"][0][
            "selected_options"
        ] == [spoken]
    finally:
        await service.close()
        await executor.close()


def submit_approval(service, key, text):
    return service.submit(
        "alice", SCOPE, key, text, {"independent": True, "resources": []}
    )


@pytest.fixture
async def approval_system(tmp_path):
    store = TaskStore(tmp_path / "tasks.sqlite")
    core = CoreSession(store)
    service = TaskService(store, core)
    yield service, core, store
    await service.close()


@pytest.mark.parametrize("spoken, outcome", [("允许", "deleted"), ("拒绝", "kept")])
async def test_voice_answer_on_managed_card_then_queued_task_runs(
    approval_system, spoken, outcome
):
    service, core, store = approval_system
    first = submit_approval(service, "first", "删除文件")
    await until(
        lambda: store.read(first["id"])["status"] == "waiting_user"
        and store.read(first["id"])["output_closed"]
    )
    second = submit_approval(service, "second", "打开微信")
    await asyncio.sleep(0.05)
    assert store.read(second["id"])["status"] == "queued"
    assert store.read(first["id"])["interaction"]["state"] == "pending", (
        "the card stays valid"
    )

    with pytest.raises(ValueError, match="card options"):
        await service.answer(
            "alice",
            SCOPE,
            first["id"],
            "vague",
            store.read(first["id"])["interaction"]["id"],
            answers=["好的"],
        )
    await service.answer(
        "alice",
        SCOPE,
        first["id"],
        "voice",
        store.read(first["id"])["interaction"]["id"],
        answers=[spoken],
    )
    await until(lambda: store.read(second["id"])["status"] == "completed")
    assert store.read(first["id"])["result"]["answer"] == outcome
    assert core.runs == [("删除文件", False), ("删除文件", True), ("打开微信", False)]
    interaction_id = store.read(first["id"])["interaction"]["id"]
    repeated = await service.answer(
        "alice", SCOPE, first["id"], "voice-again", interaction_id, answers=[spoken]
    )
    assert (
        repeated["state"] == "already_answered"
        and repeated["task_state"] == "completed"
    )
    assert repeated["applied"] is False
    for answer_token, answer in [
        (interaction_id, "拒绝" if spoken == "允许" else "允许"),
        ("different", spoken),
    ]:
        with pytest.raises(ValueError, match="no longer pending"):
            await service.answer(
                "alice",
                SCOPE,
                first["id"],
                "bad-" + answer_token,
                answer_token,
                answers=[answer],
            )
    assert len(core.runs) == 3, "repeated and stale answers must not execute again"


@pytest.mark.parametrize("notification", [True, False, "unavailable"])
async def test_typed_card_holds_voice_task_until_turn_ends(
    approval_system, monkeypatch, notification
):
    from jiuwenswarm.extensions.video_duplex.backend.tasks import service as module

    service, core, store = approval_system
    service.start()
    core.card_live = True  # A typed chat turn left a card on screen.
    task = submit_approval(service, "voice", "打开微信")
    await until(lambda: core.probes >= 1)
    await asyncio.sleep(0.05)
    assert store.read(task["id"])["status"] == "queued"
    assert core.probes == 1, "waiting cards do not introduce periodic polling"
    tasks, _ = service.snapshot("alice", SCOPE)
    assert tasks[0]["wait_reason"] == "pending_interrupt"

    # The user clicks on screen: the resumed typed turn ends.
    core.card_live = False
    if notification == "unavailable":
        original = core.pending_interrupt

        async def disconnected(task):
            raise ConnectionError("probe unavailable")

        monkeypatch.setattr(core, "pending_interrupt", disconnected)
        await service.refresh("alice", SCOPE)
        await asyncio.sleep(0.06)
        assert not core.runs, "a query failure cannot release a card blocker"
        monkeypatch.setattr(core, "pending_interrupt", original)
        await service.refresh("alice", SCOPE)
    elif notification:
        service.interrupt_settled("chat")
    else:
        await service.refresh("alice", SCOPE)
    await until(lambda: store.read(task["id"])["status"] == "completed")
    assert core.runs == [("打开微信", False)]


class FakeChannel:
    def __init__(self):
        self.listeners, self.dispatched, self.events = [], [], []
        self.resumes = True

    def add_session_event_listener(self, listener):
        self.listeners.append(listener)

    async def dispatch_client_request(self, ws, method, params):
        self.dispatched.append((method, params))
        if self.resumes:
            # Core resumes the answered turn.
            self.push("chat.processing_status", {"is_processing": True})

    async def send_event(self, ws, event, payload):
        self.events.append((event, payload))

    def push(self, event, payload):
        for listener in self.listeners:
            listener(event, "chat", payload)


def manager_for(service, core, channel, monkeypatch):
    manager = video_search.VideoSearchManager(
        channel,
        None,
        log_event=lambda _: None,
        authorize=lambda ws, scope: ("alice", scope),
    )
    monkeypatch.setattr(manager, "_service", service, raising=False)

    async def query(client, method, params, session, owner):
        assert session == "chat" and owner == "alice"
        return {
            "pending": core.card_live,
            "card_binding": {"execution_id": "typed"},
            "card_state": "applied"
            if channel.dispatched and channel.resumes
            else "pending",
        }

    return manager, query


@pytest.mark.parametrize("spoken", ["允许", "拒绝"])
async def test_voice_answers_typed_card_through_click_path(
    approval_system, monkeypatch, spoken
):
    from jiuwenswarm.extensions.video_duplex.backend import task_adapter

    service, core, store = approval_system
    channel = FakeChannel()
    manager, query = manager_for(service, core, channel, monkeypatch)
    monkeypatch.setattr(task_adapter, "task_agent_query", query)
    ws = object()
    manager.subscribers[("alice", SCOPE, id(ws))] = ws
    core.card_live = True
    channel.push(
        "chat.ask_user_question",
        {
            "request_id": "typed-approval",
            "source": "confirm_interrupt",
            "questions": [
                {
                    "question": "允许执行 rm？",
                    "header": "权限审批: bash",
                    "options": OPTIONS,
                    "card_id": "card-9",
                }
            ],
        },
    )
    channel.push("chat.processing_status", {"is_processing": False})
    task = submit_approval(service, "voice", "打开微信")
    await until(lambda: core.probes >= 1)

    receipt = await manager.operate(
        "alice",
        SCOPE,
        SimpleNamespace(name="jiuwen_task_query", arguments={}, call_id="q"),
    )
    card = receipt["chat_approval"]
    assert card["job_id"] == "" and card["interaction_id"] == "typed-approval"
    assert [
        option["label"] for option in card["interaction"]["questions"][0]["options"]
    ] == ["允许", "拒绝"]

    answer = SimpleNamespace(
        name="jiuwen_task_answer",
        call_id="a",
        arguments={
            "job_id": "",
            "interaction_id": "typed-approval",
            "answers": ["可以吧"],
        },
    )
    deferred = await manager.operate("alice", SCOPE, answer, ws=ws)
    assert deferred["state"] == "client_required"
    assert deferred["interaction_answer"]["interaction_id"] == "typed-approval"
    assert not channel.dispatched, (
        "the browser's original question controller owns submission"
    )
    assert store.read(task["id"])["status"] == "queued"

    # The resumed typed turn runs, then ends: the queued voice task dispatches.
    core.card_live = False
    channel.push("chat.processing_status", {"is_processing": False})
    await until(lambda: store.read(task["id"])["status"] == "completed")
    assert (await manager.chat_card("alice", SCOPE)) is None


async def test_compact_form_answer_binds_only_unique_scoped_information_card(
    system, monkeypatch
):
    from jiuwenswarm.extensions.video_duplex.backend.task_adapter import (
        VideoSearchManager,
    )

    service, executor = system
    task = submit(service, "compact-form")
    await until(lambda: service.store.read(task["id"])["output_closed"])
    manager = object.__new__(VideoSearchManager)
    monkeypatch.setattr(manager, "_service", service, raising=False)
    call = parse_qwen_omni_tool_call(
        {
            "name": "jiuwen_form_answer",
            "call_id": "compact-answer",
            "arguments": {"answers": ["230"]},
        }
    )
    with pytest.raises(ValueError, match="pending information form"):
        await manager.operate("other-user", "voice", call)
    receipt = await manager.operate("user", "voice", call)
    assert receipt["state"] == "accepted"
    assert await manager.operate("user", "voice", call) == receipt
    await until(lambda: service.store.read(task["id"])["status"] == "completed")
    assert service.store.read(task["id"])["result"]["answer"] == "230"
    assert await manager.operate("user", "voice", call) == receipt


async def test_compact_form_answer_refuses_ambiguous_and_permission_cards(monkeypatch):
    from contextlib import nullcontext
    from unittest.mock import AsyncMock
    from jiuwenswarm.extensions.video_duplex.backend.task_adapter import (
        VideoSearchManager,
    )

    task = {
        "id": "one",
        "status": "waiting_user",
        "interaction": {
            "id": "question",
            "source": "ask_user_interrupt",
            "state": "pending",
        },
    }
    rows = [task, {**task, "id": "two"}]
    answer = AsyncMock()
    manager = object.__new__(VideoSearchManager)
    service = SimpleNamespace(
        answer=answer,
        store=SimpleNamespace(
            transaction=lambda: nullcontext(None),
            rows=lambda db, owner, scope: rows,
        ),
    )
    monkeypatch.setattr(manager, "_service", service, raising=False)
    call = parse_qwen_omni_tool_call(
        {
            "name": "jiuwen_form_answer",
            "call_id": "answer",
            "arguments": {"answers": ["yes"]},
        }
    )
    with pytest.raises(ValueError, match="pending information form"):
        await manager.operate("user", "voice", call)
    rows[:] = [
        {
            **task,
            "interaction": {**task["interaction"], "source": "permission_interrupt"},
        }
    ]
    with pytest.raises(ValueError, match="pending information form"):
        await manager.operate("user", "voice", call)
    answer.assert_not_awaited()
