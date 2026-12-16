# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""FlashTodoRail 步骤声明守卫（S_05 N22）。

覆盖：
1. ``parse_step_declaration``：中英文 / 全角冒号 / 带与不带序号 / ``#`` 与 ``n/m`` / 无声明。
2. ``resolve_step_declaration``：声明进行中项 → 一致；声明待办项 / 已结束项 / 无进行中项的文案；
   序号越界忽略；文案只用中文 content，不露英文 id。
3. ``after_model_call`` → ``before_model_call``：不一致提醒追加到 430 todo 段；状态修正后不再注入；
   同一对最多注入 3 轮；todo 禁用不注入；续跑懒加载一次、加载失败不报错。
3b. 自动纠正：声明的待办项经修改引擎置进行中、原进行中项标完成并映射任务段事件；
   已结束的声明项不处理；引擎异常 / 无快照 / todo 禁用时退回只提醒。
4. 陈旧提醒：只数非 todo 工具；todo 调用清零；每个进行中项一次；声明一致时不触发。
"""

from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest
from openjiuwen.core.foundation.llm import AssistantMessage, ToolCall
from openjiuwen.core.single_agent.rail.base import ToolCallInputs
from openjiuwen.harness.prompts.sections import SectionName
from openjiuwen.harness.schema.task import TodoStatus
from openjiuwen.harness.tools.todo_store import TodoResult, decode_snapshot

from jiuwenswarm.agents.harness.flash.rails.flash_todo_rail import (
    FlashTodoRail,
    parse_step_declaration,
    resolve_step_declaration,
)


class _FakeSession:
    def __init__(self) -> None:
        self.events: list[str] = []
        self.payloads: list[dict] = []

    def get_session_id(self) -> str:
        return "sess-flash"

    async def write_stream(self, schema: object) -> None:
        self.events.append(str(getattr(schema, "type", "")))
        self.payloads.append(getattr(schema, "payload", None))


class _FakeBuilder:
    def __init__(self, language: str = "cn") -> None:
        self.language = language
        self.sections: list = []

    def add_section(self, section) -> None:
        self.sections = [s for s in self.sections if s.name != section.name]
        self.sections.append(section)

    def get_section(self, name):
        return next((s for s in self.sections if s.name == name), None)

    def remove_section(self, name) -> None:
        self.sections = [s for s in self.sections if s.name != name]


class _FakeListEngine:
    def __init__(self, statuses: dict[str, TodoStatus], *, error: Exception | None = None) -> None:
        self.statuses = statuses
        self.error = error
        self.loads = 0

    async def load_todos(self, session_id: str) -> list:
        self.loads += 1
        if self.error is not None:
            raise self.error
        return [
            SimpleNamespace(id=k, content=f"任务 {k}", status=v) for k, v in self.statuses.items()
        ]


# 取自真实 session 的形态：style 进行中、build 待办（僵尸锚点现场）。
_ROWS = [
    {"id": "material", "content": "整理培训素材", "status": "completed"},
    {"id": "outline", "content": "生成课件大纲", "status": "completed"},
    {"id": "style", "content": "定稿风格与模板", "status": "in_progress"},
    {"id": "build", "content": "逐页构建幻灯片", "status": "pending"},
    {"id": "deliver", "content": "交付与发送", "status": "pending"},
]


def _guard_rail(rows: list[dict], language: str = "cn") -> FlashTodoRail:
    rail = FlashTodoRail()
    rail._agent = SimpleNamespace(
        _react_agent=SimpleNamespace(_config=SimpleNamespace(max_iterations=5)),
    )
    rail.system_prompt_builder = _FakeBuilder(language)
    rail._tools = [object()]
    rail._todo_rows = deepcopy(rows)
    rail._rows_loaded = True
    rail._open_todos = [
        (row["id"], {"content": row["content"]}) for row in rows if row["status"] == "in_progress"
    ]
    return rail


def _model_ctx(
    session: _FakeSession, content: str, tool_calls: list | None = None,
) -> SimpleNamespace:
    response = AssistantMessage(content=content, tool_calls=tool_calls or [])
    ctx = SimpleNamespace(
        session=session,
        inputs=SimpleNamespace(response=response, react_iteration=1),
        extra={},
    )
    ctx.request_force_finish = lambda result: None
    return ctx


def _before_ctx(rail: FlashTodoRail, session: _FakeSession) -> SimpleNamespace:
    return SimpleNamespace(
        agent=SimpleNamespace(system_prompt_builder=rail.system_prompt_builder),
        session=session,
        inputs=SimpleNamespace(react_iteration=1),
        extra={},
    )


def _work_ctx(session: _FakeSession) -> SimpleNamespace:
    return SimpleNamespace(
        session=session,
        inputs=ToolCallInputs(
            tool_name="write_file", tool_args={}, tool_call=SimpleNamespace(id="call-w"),
            tool_result="ok",
        ),
        extra={},
    )


def _todo_text(rail: FlashTodoRail) -> str:
    section = rail.system_prompt_builder.get_section(SectionName.TODO)
    assert section is not None
    return section.content["cn"]


# ── 1. 解析 ───────────────────────────────────────────────────────
def test_parse_indexed_cn_variants() -> None:
    assert parse_step_declaration("[当前步骤: 4 按冻结页序逐页构建 — P1 封面构图]", "cn") == (
        4, "按冻结页序逐页构建 — P1 封面构图",
    )
    assert parse_step_declaration("[当前步骤： 3/5 定稿风格]", "cn") == (3, "定稿风格")
    assert parse_step_declaration("先想一下。\n[当前步骤: #2 生成大纲]", "cn") == (2, "生成大纲")
    # 真机上出现过中文方括号的写法，同样要识别。
    assert parse_step_declaration("【当前步骤: 5 交付与说明】", "cn") == (5, "交付与说明")


def test_parse_plain_and_missing() -> None:
    assert parse_step_declaration("[当前步骤: 阶段1 需求与环境准备]", "cn") == (None, "阶段1 需求与环境准备")
    assert parse_step_declaration("【当前步骤: 阶段2 生成大纲】", "cn") == (None, "阶段2 生成大纲")
    # 数字后没有空白：是步骤名的一部分，不当作序号。
    assert parse_step_declaration("[当前步骤: 18页逐页构建]", "cn") == (None, "18页逐页构建")
    assert parse_step_declaration("没有声明", "cn") is None
    assert parse_step_declaration(None, "cn") is None


def test_parse_en_and_language_mismatch() -> None:
    assert parse_step_declaration("[Current Step: 4 Build slides page by page]", "en") == (
        4, "Build slides page by page",
    )
    assert parse_step_declaration("[Current step: Prepare assets]", "en") == (None, "Prepare assets")
    assert parse_step_declaration("[当前步骤: 3 定稿]", "en") is None


# ── 2. 一致性判定与文案 ─────────────────────────────────────────────
def test_resolve_consistent_when_declared_item_is_in_progress() -> None:
    verdict = resolve_step_declaration(_ROWS, 3, "cn")
    assert verdict.consistent is True
    assert verdict.warning is None
    assert verdict.open_key == "style"


def test_resolve_pending_item_builds_cn_warning_without_english_ids() -> None:
    verdict = resolve_step_declaration(_ROWS, 4, "cn")
    assert verdict.consistent is False
    assert verdict.open_key == "style"
    assert "第 4 项「逐页构建幻灯片」（待办）" in verdict.warning
    assert "任务卡进行中的是「定稿风格与模板」" in verdict.warning
    assert 'todo(action="modify", modify_action="update")' in verdict.warning
    assert "把「定稿风格与模板」标 completed、第 4 项置 in_progress" in verdict.warning
    assert "build" not in verdict.warning
    assert "style" not in verdict.warning


def test_resolve_done_item_uses_done_variant() -> None:
    verdict = resolve_step_declaration(_ROWS, 1, "cn")
    assert "第 1 项「整理培训素材」，但它的状态是已完成" in verdict.warning
    assert "置 in_progress" not in verdict.warning


def test_resolve_without_open_item() -> None:
    rows = [row for row in _ROWS if row["id"] in ("build", "deliver")]
    verdict = resolve_step_declaration(rows, 2, "cn")
    assert verdict.open_key == ""
    assert "任务卡当前没有任何进行中的项" in verdict.warning
    assert "把第 2 项置 in_progress" in verdict.warning


def test_resolve_out_of_range_is_ignored() -> None:
    verdict = resolve_step_declaration(_ROWS, 9, "cn")
    assert verdict.consistent is False
    assert verdict.warning is None


def test_resolve_en_warning() -> None:
    verdict = resolve_step_declaration(_ROWS, 4, "en")
    assert 'item 4 "逐页构建幻灯片" (pending)' in verdict.warning
    assert '"定稿风格与模板"' in verdict.warning


# ── 3. 不一致提醒：注入、复核、预算、禁用、懒加载 ─────────────────────────
@pytest.mark.asyncio
async def test_mismatch_warning_appended_to_todo_section_then_stops_after_fix() -> None:
    rail = _guard_rail(_ROWS)
    session = _FakeSession()

    await rail.after_model_call(_model_ctx(session, "[当前步骤: 4 阶段3 — P1 封面构图]\n开始建页。"))
    assert rail._pending_step_warning is not None

    await rail.before_model_call(_before_ctx(rail, session))
    text = _todo_text(rail)
    assert text.startswith("# todo 纪律")
    assert "当前步骤与任务卡不一致" in text

    # 上一轮工具调用已把 style 标 completed、build 置 in_progress：注入前复核发现一致，不再注入。
    rail._todo_rows = deepcopy(_ROWS)
    rail._todo_rows[2]["status"] = "completed"
    rail._todo_rows[3]["status"] = "in_progress"
    await rail.before_model_call(_before_ctx(rail, session))
    assert "当前步骤与任务卡不一致" not in _todo_text(rail)
    assert rail._pending_step_warning is None


@pytest.mark.asyncio
async def test_consistent_declaration_sets_marker_for_stale_suppression() -> None:
    rail = _guard_rail(_ROWS)
    session = _FakeSession()
    await rail.after_model_call(_model_ctx(session, "[当前步骤: 3 定稿风格与模板]"))
    assert rail._last_declaration_consistent is True
    assert rail._pending_step_warning is None

    # 之后某一轮没有步骤声明：无法判定，旧的「一致」不再沿用。
    work_call = ToolCall(id="call-w", type="function", name="write_file", arguments="{}")
    await rail.after_model_call(_model_ctx(session, "继续处理。", tool_calls=[work_call]))
    assert rail._last_declaration_consistent is None


@pytest.mark.asyncio
async def test_declaration_verdict_expires_when_open_task_changes() -> None:
    """声明一致后任务切换、模型随后不再声明：旧标记失效，陈旧兜底照常触发。"""
    rail = _guard_rail(_ROWS)
    session = _FakeSession()
    await rail.after_model_call(_model_ctx(session, "[当前步骤: 3 定稿风格与模板]"))
    assert rail._last_declaration_consistent is True

    switched = deepcopy(_ROWS)
    switched[2]["status"] = "completed"
    switched[3]["status"] = "in_progress"
    await rail._apply_rows(session, switched, rail._todo_rows)
    assert rail._last_declaration_consistent is None

    for _ in range(12):
        await rail.after_tool_call(_work_ctx(session))
    assert rail._pending_step_warning is not None
    assert "「逐页构建幻灯片」已连续 12 次工具调用没有更新" in rail._pending_step_warning


@pytest.mark.asyncio
async def test_same_pair_is_injected_at_most_three_rounds() -> None:
    rail = _guard_rail(_ROWS)
    session = _FakeSession()
    await rail.after_model_call(_model_ctx(session, "[当前步骤: 4 逐页构建]"))

    injected = 0
    for _ in range(5):
        await rail.before_model_call(_before_ctx(rail, session))
        if "当前步骤与任务卡不一致" in _todo_text(rail):
            injected += 1
    assert injected == 3


@pytest.mark.asyncio
async def test_same_pair_is_not_rearmed_after_budget() -> None:
    rail = _guard_rail(_ROWS)
    session = _FakeSession()
    await rail.after_model_call(_model_ctx(session, "[当前步骤: 4 逐页构建]"))
    for _ in range(3):
        await rail.before_model_call(_before_ctx(rail, session))
    assert rail._pending_step_warning is None

    await rail.after_model_call(_model_ctx(session, "[当前步骤: 4 继续建页]"))
    assert rail._pending_step_warning is None


@pytest.mark.asyncio
async def test_no_injection_when_todo_disabled() -> None:
    rail = _guard_rail(_ROWS)
    rail._disabled_tools = {"todo"}
    session = _FakeSession()

    await rail.after_model_call(_model_ctx(session, "[当前步骤: 4 逐页构建]"))
    await rail.before_model_call(_before_ctx(rail, session))
    assert rail.system_prompt_builder.get_section(SectionName.TODO) is None


@pytest.mark.asyncio
async def test_resumed_invoke_lazy_loads_rows_once() -> None:
    rail = _guard_rail([])
    rail._rows_loaded = False
    rail._resume_turn = True  # 只有续跑类请求才读取上一轮留下的任务列表
    engine = _FakeListEngine({"style": TodoStatus.IN_PROGRESS, "build": TodoStatus.PENDING})
    rail.engines = {"list": engine}
    session = _FakeSession()

    await rail.after_model_call(_model_ctx(session, "[当前步骤: 2 逐页构建]"))
    assert rail._pending_step_warning is not None
    assert "第 2 项「任务 build」" in rail._pending_step_warning
    assert [row["id"] for row in rail._todo_rows] == ["style", "build"]

    rail._clear_step_warning()
    rail._step_warned.clear()
    await rail.after_model_call(_model_ctx(session, "[当前步骤: 2 继续建页]"))
    assert engine.loads == 1


@pytest.mark.asyncio
async def test_lazy_load_failure_is_ignored() -> None:
    rail = _guard_rail([])
    rail._rows_loaded = False
    rail.engines = {"list": _FakeListEngine({}, error=RuntimeError("boom"))}

    await rail.after_model_call(_model_ctx(_FakeSession(), "[当前步骤: 2 逐页构建]"))
    assert rail._pending_step_warning is None


# ── 3b. 自动纠正：声明的待办项直接置进行中，失败退回提醒 ─────────────────────
class _FakeModifyEngine:
    """按 update 内容基于 base_rows 生成回执快照；可注入异常或不带快照的裸回执。"""

    def __init__(
        self, base_rows: list[dict] | None = None, *,
        error: Exception | None = None, bare_result: bool = False,
    ) -> None:
        self.base_rows = base_rows if base_rows is not None else _ROWS
        self.error = error
        self.bare_result = bare_result
        self.calls: list[dict] = []

    async def invoke(self, inputs: dict, session=None) -> object:
        assert session is not None
        self.calls.append(inputs)
        if self.error is not None:
            raise self.error
        if self.bare_result:
            return {"message": "Successfully updated tasks"}
        rows = deepcopy(self.base_rows)
        for change in inputs["todos"]:
            for row in rows:
                if row["id"] == change["id"]:
                    row["status"] = change["status"]
        snapshot = decode_snapshot({"plan_id": "P", "revision": 4, "todos": rows})
        return TodoResult({"message": "Successfully updated tasks"}, snapshot)


@pytest.mark.asyncio
async def test_mismatch_auto_advances_declared_pending_item() -> None:
    rail = _guard_rail(_ROWS)
    engine = _FakeModifyEngine()
    rail.engines = {"modify": engine}
    session = _FakeSession()
    work_call = ToolCall(id="call-w", type="function", name="write_file", arguments="{}")

    # 声明轮通常带有本轮的工作工具调用（与真实流程一致）。
    await rail.after_model_call(
        _model_ctx(session, "[当前步骤: 4 逐页构建 — P1 封面]", tool_calls=[work_call]),
    )

    assert engine.calls == [{"action": "update", "todos": [
        {"id": "style", "status": "pending"}, {"id": "build", "status": "in_progress"},
    ]}]
    # 「开始另一项」不等于「上一项已完成」：上一项退回待办，仍按未完成跟踪。
    assert [row["status"] for row in rail._todo_rows] == [
        "completed", "completed", "pending", "in_progress", "pending",
    ]
    assert rail._open_todos == [("build", {"content": "逐页构建幻灯片"})]
    assert {todo_id for todo_id, _ in rail._unfinished_todos} == {"style", "build", "deliver"}
    assert rail._last_declaration_consistent is True
    # 切换后提醒模型一次：上一项只是退回待办，确已完成要由模型标完成。
    assert rail._pending_warning_key == ("__advance__", ("style",))
    assert session.events == ["task.complete", "task.start", "task.update", "todo.updated"]
    assert session.payloads[0]["task_id"] == "todo:style"
    assert session.payloads[0]["status"] == "skipped"
    assert session.payloads[1]["task_id"] == "todo:build"
    assert session.payloads[2]["in_progress_tasks"] == 1
    # 自动切换不经工具调用流程，需用同一份已提交快照补发 todo.updated。
    assert [(t["id"], t["status"]) for t in session.payloads[3]["todos"]] == [
        ("material", "completed"), ("outline", "completed"), ("style", "pending"),
        ("build", "in_progress"), ("deliver", "pending"),
    ]

    await rail.before_model_call(_before_ctx(rail, session))
    text = _todo_text(rail)
    assert "当前步骤与任务卡不一致" not in text
    assert "上一项「定稿风格与模板」退回待办" in text
    assert "把它标为 completed" in text

    # 只提醒一次，不占用不一致提醒的轮次预算。
    await rail.before_model_call(_before_ctx(rail, session))
    assert "退回待办" not in _todo_text(rail)


@pytest.mark.asyncio
async def test_advance_notice_is_dropped_once_previous_item_settled() -> None:
    """提醒注入前模型已把上一项标完成：这条提醒没有必要再出现。"""
    rail = _guard_rail(_ROWS)
    rail.engines = {"modify": _FakeModifyEngine()}
    session = _FakeSession()
    work_call = ToolCall(id="call-w", type="function", name="write_file", arguments="{}")
    await rail.after_model_call(
        _model_ctx(session, "[当前步骤: 4 逐页构建 — P1 封面]", tool_calls=[work_call]),
    )
    assert rail._pending_warning_key == ("__advance__", ("style",))

    settled = deepcopy(rail._todo_rows)
    settled[2]["status"] = "completed"
    await rail._apply_rows(session, settled, rail._todo_rows)

    await rail.before_model_call(_before_ctx(rail, session))
    assert "退回待办" not in _todo_text(rail)
    assert rail._pending_step_warning is None


@pytest.mark.asyncio
async def test_auto_advance_without_open_item_only_sets_declared_in_progress() -> None:
    rows = [dict(row, status="pending") for row in _ROWS]
    rail = _guard_rail(rows)
    engine = _FakeModifyEngine(rows)
    rail.engines = {"modify": engine}
    session = _FakeSession()
    work_call = ToolCall(id="call-w", type="function", name="write_file", arguments="{}")

    await rail.after_model_call(
        _model_ctx(session, "[当前步骤: 2 生成课件大纲]", tool_calls=[work_call]),
    )

    assert engine.calls == [{"action": "update", "todos": [{"id": "outline", "status": "in_progress"}]}]
    assert session.events == ["task.start", "task.update", "todo.updated"]
    # 没有让位的上一项：不需要提醒模型补标完成。
    assert rail._pending_step_warning is None


# 模型看到的 todo(action=list) 不含已结束项，它按那份列表数序号时会与完整列表错位。
_DRIFTED_ROWS = [
    {"id": "material", "content": "整理培训素材", "status": "completed"},
    {"id": "outline", "content": "生成课件大纲", "status": "pending"},
    {"id": "build", "content": "逐页构建幻灯片", "status": "pending"},
    {"id": "audit", "content": "逐页版式审计", "status": "in_progress"},
]


def test_resolve_checks_step_name_when_index_drifts() -> None:
    # 模型按它看到的列表（不含已完成项）数序号：名称明确指向第 3 项时，按名称定位。
    verdict = resolve_step_declaration(_DRIFTED_ROWS, 2, "cn", "逐页构建幻灯片")
    assert verdict.target_index == 3 and verdict.consistent is False
    # 模型经常改写步骤名称：对不上不构成否定，仍按序号处理。
    assert resolve_step_declaration(_ROWS, 4, "cn", "阶段3 — P1 封面构图").target_index == 4
    assert resolve_step_declaration(_ROWS, 5, "cn", "交付与说明").target_index == 5
    # 英文同样按名称纠正。
    en_rows = [
        {"id": "assets", "content": "Collect assets", "status": "completed"},
        {"id": "outline", "content": "Outline the deck", "status": "pending"},
        {"id": "build", "content": "Build the deck", "status": "in_progress"},
    ]
    assert resolve_step_declaration(en_rows, 2, "en", "Build the deck").consistent is True
    # 名称同时完整对应多项、序号对应的项也对不上：不猜，也不自动改状态。
    twins = [
        {"id": "style", "content": "定稿风格与模板", "status": "in_progress"},
        {"id": "cover", "content": "逐页构建封面", "status": "pending"},
        {"id": "notes", "content": "定稿讲稿", "status": "pending"},
        {"id": "pages", "content": "逐页构建内页", "status": "pending"},
    ]
    verdict = resolve_step_declaration(twins, 3, "cn", "逐页构建")
    assert verdict.target_index is None and verdict.consistent is False
    assert "无法确定你声明的步骤对应哪一项" in verdict.warning


@pytest.mark.asyncio
async def test_similar_task_names_do_not_redirect_to_the_wrong_task() -> None:
    """序号对应的项与声明只共有一段文字，另一项才是完整匹配：以完整匹配为准。"""
    rows = [
        {"id": "material", "content": "整理资料", "status": "completed"},
        {"id": "cover", "content": "逐页构建封面", "status": "pending"},
        {"id": "pages", "content": "逐页构建内页", "status": "in_progress"},
    ]
    rail = _guard_rail(rows)
    engine = _FakeModifyEngine(rows)
    rail.engines = {"modify": engine}
    session = _FakeSession()
    work_call = ToolCall(id="call-w", type="function", name="write_file", arguments="{}")

    # 模型看到的列表不含已完成的「整理资料」，它声明的第 2 项是「逐页构建内页」。
    await rail.after_model_call(
        _model_ctx(session, "[当前步骤: 2 逐页构建内页]", tool_calls=[work_call]),
    )

    assert engine.calls == []
    assert rail._last_declaration_consistent is True


@pytest.mark.asyncio
async def test_rewritten_name_with_correct_index_keeps_the_index() -> None:
    """序号正确、名称被改写且与另一项局部同名：保留序号，不凭局部相似切换任务。"""
    rows = [
        {"id": "body", "content": "制作正文页", "status": "in_progress"},
        {"id": "cover", "content": "逐页构建封面", "status": "pending"},
    ]
    rail = _guard_rail(rows)
    engine = _FakeModifyEngine(rows)
    rail.engines = {"modify": engine}
    session = _FakeSession()
    work_call = ToolCall(id="call-w", type="function", name="write_file", arguments="{}")

    await rail.after_model_call(
        _model_ctx(session, "[当前步骤: 1 逐页构建内页]\n继续制作正文内容。", tool_calls=[work_call]),
    )

    assert engine.calls == []
    assert rail._last_declaration_consistent is True
    assert rail._pending_step_warning is None


@pytest.mark.asyncio
async def test_fallback_reminder_keeps_the_name_resolved_target() -> None:
    """名称把序号纠正到别处后切换失败：提醒要保留下来，不能按原始序号复核成「已一致」。"""
    rows = [
        {"id": "material", "content": "整理资料", "status": "completed"},
        {"id": "outline", "content": "制作大纲", "status": "in_progress"},
        {"id": "proof", "content": "校对数据", "status": "pending"},
    ]
    rail = _guard_rail(rows)
    engine = _FakeModifyEngine(rows, error=RuntimeError("boom"))
    rail.engines = {"modify": engine}
    session = _FakeSession()
    work_call = ToolCall(id="call-w", type="function", name="write_file", arguments="{}")

    await rail.after_model_call(
        _model_ctx(session, "[当前步骤: 2 校对数据]", tool_calls=[work_call]),
    )
    assert rail._pending_warning_key == ("outline", 3)

    await rail.before_model_call(_before_ctx(rail, session))
    assert "「校对数据」（待办）" in _todo_text(rail)


@pytest.mark.asyncio
async def test_declared_index_is_checked_against_step_name() -> None:
    """模型按它看到的列表数序号（不含已完成项）：以步骤名称为准，不切到序号对应的那一项。"""
    rail = _guard_rail(_DRIFTED_ROWS)
    engine = _FakeModifyEngine()
    rail.engines = {"modify": engine}
    session = _FakeSession()
    work_call = ToolCall(id="call-w", type="function", name="write_file", arguments="{}")

    # 模型声明的是「逐页构建幻灯片」（在它那边排第 2）；完整列表第 2 项是「生成课件大纲」。
    await rail.after_model_call(
        _model_ctx(session, "[当前步骤: 2 逐页构建幻灯片]", tool_calls=[work_call]),
    )

    assert engine.calls == [{"action": "update", "todos": [
        {"id": "audit", "status": "pending"}, {"id": "build", "status": "in_progress"},
    ]}]
    assert rail._pending_warning_key == ("__advance__", ("audit",))


@pytest.mark.asyncio
async def test_declared_name_pointing_to_open_item_needs_no_switch() -> None:
    rows = [_DRIFTED_ROWS[0], _DRIFTED_ROWS[1], dict(_DRIFTED_ROWS[2], status="in_progress")]
    rail = _guard_rail(rows)
    engine = _FakeModifyEngine()
    rail.engines = {"modify": engine}
    session = _FakeSession()
    work_call = ToolCall(id="call-w", type="function", name="write_file", arguments="{}")

    await rail.after_model_call(
        _model_ctx(session, "[当前步骤: 2 逐页构建幻灯片]", tool_calls=[work_call]),
    )

    assert engine.calls == []
    assert rail._last_declaration_consistent is True
    assert rail._pending_step_warning is None


@pytest.mark.asyncio
async def test_rewritten_step_name_still_follows_the_index() -> None:
    """模型改写了步骤名称（真机上常见）：名称对不上不构成否定，仍按序号切换。"""
    rail = _guard_rail(_ROWS)
    engine = _FakeModifyEngine()
    rail.engines = {"modify": engine}
    session = _FakeSession()
    work_call = ToolCall(id="call-w", type="function", name="write_file", arguments="{}")

    await rail.after_model_call(
        _model_ctx(session, "[当前步骤: 4 阶段3 — P1 封面构图]", tool_calls=[work_call]),
    )

    assert engine.calls == [{"action": "update", "todos": [
        {"id": "style", "status": "pending"}, {"id": "build", "status": "in_progress"},
    ]}]


@pytest.mark.asyncio
async def test_declared_reminder_item_is_never_auto_advanced() -> None:
    """声明指向保存的提醒：不把它置为进行中（那会清掉提醒的保护标记），也不动当前工作。"""
    from jiuwenswarm.agents.harness.common.tools.todo_resume import PERSISTENT_TODO_META_KEY

    rows = [
        {"id": "style", "content": "定稿风格与模板", "status": "in_progress", "meta_data": None},
        {"id": "later", "content": "明天提醒用户喝水", "status": "pending",
         "meta_data": {PERSISTENT_TODO_META_KEY: True}},
        {"id": "deliver", "content": "交付与发送", "status": "pending", "meta_data": None},
    ]
    rail = _guard_rail(rows)
    engine = _FakeModifyEngine(rows)
    rail.engines = {"modify": engine}
    session = _FakeSession()
    work_call = ToolCall(id="call-w", type="function", name="write_file", arguments="{}")

    await rail.after_model_call(
        _model_ctx(session, "[当前步骤: 2 明天提醒用户喝水]", tool_calls=[work_call]),
    )

    assert engine.calls == []
    assert "是保存的提醒" in rail._pending_step_warning


@pytest.mark.asyncio
async def test_declared_done_item_is_not_auto_advanced() -> None:
    rail = _guard_rail(_ROWS)
    engine = _FakeModifyEngine()
    rail.engines = {"modify": engine}

    await rail.after_model_call(_model_ctx(_FakeSession(), "[当前步骤: 1 整理培训素材]"))

    assert engine.calls == []
    assert rail._pending_step_warning is not None
    assert "声明有误" in rail._pending_step_warning


@pytest.mark.asyncio
async def test_auto_advance_failure_falls_back_to_reminder() -> None:
    rail = _guard_rail(_ROWS)
    rail.engines = {"modify": _FakeModifyEngine(error=RuntimeError("boom"))}
    session = _FakeSession()

    await rail.after_model_call(_model_ctx(session, "[当前步骤: 4 逐页构建]"))

    assert session.events == []
    assert rail._todo_rows == _ROWS
    assert rail._pending_step_warning is not None
    assert "当前步骤与任务卡不一致" in rail._pending_step_warning
    await rail.before_model_call(_before_ctx(rail, session))
    assert "当前步骤与任务卡不一致" in _todo_text(rail)


@pytest.mark.asyncio
async def test_auto_advance_requires_committed_snapshot() -> None:
    rail = _guard_rail(_ROWS)
    rail.engines = {"modify": _FakeModifyEngine(bare_result=True)}

    await rail.after_model_call(_model_ctx(_FakeSession(), "[当前步骤: 4 逐页构建]"))

    assert rail._todo_rows == _ROWS
    assert rail._pending_step_warning is not None


@pytest.mark.asyncio
async def test_auto_advance_skipped_when_todo_disabled() -> None:
    rail = _guard_rail(_ROWS)
    rail._disabled_tools = {"todo"}
    engine = _FakeModifyEngine()
    rail.engines = {"modify": engine}

    await rail.after_model_call(_model_ctx(_FakeSession(), "[当前步骤: 4 逐页构建]"))

    assert engine.calls == []
    assert rail._todo_rows == _ROWS


@pytest.mark.asyncio
async def test_resumed_invoke_ignores_persistent_reminder_item() -> None:
    """续跑加载的行带 meta_data：持久提醒项既不被打开任务段，也不算作进行中任务。"""
    from jiuwenswarm.agents.harness.common.tools.todo_resume import PERSISTENT_TODO_META_KEY

    rows = [
        {"id": "reminder", "content": "用户提醒", "status": "in_progress",
         "meta_data": {PERSISTENT_TODO_META_KEY: True}},
        {"id": "outline", "content": "生成课件大纲", "status": "pending", "meta_data": None},
        {"id": "build", "content": "逐页构建幻灯片", "status": "pending", "meta_data": None},
    ]

    class _ListEngine:
        async def load_todos(self, session_id: str) -> list:
            return [
                SimpleNamespace(id=r["id"], content=r["content"], status=r["status"],
                                meta_data=r.get("meta_data"))
                for r in rows
            ]

    rail = _guard_rail([])
    rail._rows_loaded = False
    rail._resume_turn = True
    engine = _FakeModifyEngine(rows)
    rail.engines = {"list": _ListEngine(), "modify": engine}
    session = _FakeSession()

    # 首个工作工具触发续跑懒加载：进行中的持久提醒项不打开任务段，只同步任务快照。
    await rail.after_tool_call(_work_ctx(session))
    assert session.events == ["task.update"]
    assert resolve_step_declaration(rail._todo_rows, 2, "cn").open_key == ""

    work_call = ToolCall(id="call-w", type="function", name="write_file", arguments="{}")
    await rail.after_model_call(
        _model_ctx(session, "[当前步骤: 2 生成课件大纲]", tool_calls=[work_call]),
    )

    # 自动切换只落实声明的普通任务，不会改写提醒项。
    assert engine.calls == [{"action": "update", "todos": [{"id": "outline", "status": "in_progress"}]}]
    assert session.events == [
        "task.update", "task.start", "task.update", "todo.updated",
    ]
    assert session.payloads[1]["task_id"] == "todo:outline"


@pytest.mark.asyncio
async def test_stale_reminder_ignores_persistent_reminder_item() -> None:
    """持久提醒项即使处于进行中，也不会成为陈旧提醒的对象。"""
    from jiuwenswarm.agents.harness.common.tools.todo_resume import PERSISTENT_TODO_META_KEY

    rail = _guard_rail([])
    session = _FakeSession()
    await rail._apply_rows(session, [
        {"id": "reminder", "content": "明天上午提醒用户喝水", "status": "in_progress",
         "meta_data": {PERSISTENT_TODO_META_KEY: True}},
        {"id": "build", "content": "逐页构建幻灯片", "status": "pending", "meta_data": None},
    ], [])

    for _ in range(12):
        await rail.after_tool_call(_work_ctx(session))

    assert rail._pending_step_warning is None
    assert rail._stale_warned == set()


@pytest.mark.asyncio
async def test_resumed_invoke_stale_reminder_sees_lazy_loaded_open_item() -> None:
    """续跑会话没有 todo 回执时，陈旧提醒以懒加载到的进行中项为准。"""
    rail = _guard_rail([])
    rail._rows_loaded = False
    rail._resume_turn = True
    rail.engines = {"list": _FakeListEngine({"build": TodoStatus.IN_PROGRESS})}
    session = _FakeSession()

    for _ in range(12):
        await rail.after_tool_call(_work_ctx(session))

    assert rail._pending_step_warning is not None
    assert "「任务 build」已连续 12 次工具调用没有更新" in rail._pending_step_warning


# ── 4. 陈旧提醒 ───────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_stale_warning_after_threshold_work_tools_and_only_once() -> None:
    rail = _guard_rail(_ROWS)
    session = _FakeSession()
    ctx = _work_ctx(session)

    for _ in range(11):
        await rail.after_tool_call(ctx)
    assert rail._pending_step_warning is None

    await rail.after_tool_call(ctx)
    assert rail._pending_step_warning is not None
    assert "任务卡状态可能已过期" in rail._pending_step_warning
    assert "「定稿风格与模板」已连续 12 次工具调用没有更新" in rail._pending_step_warning
    assert "无需改动状态，继续执行" in rail._pending_step_warning

    await rail.before_model_call(_before_ctx(rail, session))
    assert "任务卡状态可能已过期" in _todo_text(rail)
    assert rail._pending_step_warning is None

    for _ in range(20):
        await rail.after_tool_call(ctx)
    assert rail._pending_step_warning is None


@pytest.mark.asyncio
async def test_stale_suppressed_when_declaration_is_consistent() -> None:
    rail = _guard_rail(_ROWS)
    await rail.after_model_call(_model_ctx(_FakeSession(), "[当前步骤: 3 定稿风格与模板]"))

    for _ in range(20):
        await rail.after_tool_call(_work_ctx(_FakeSession()))
    assert rail._pending_step_warning is None


@pytest.mark.asyncio
async def test_todo_call_resets_streak_and_refreshes_rows() -> None:
    rail = _guard_rail([])
    rail.engines = {"list": _FakeListEngine({"style": TodoStatus.IN_PROGRESS, "build": TodoStatus.PENDING})}
    rail._work_tool_streak = 11
    session = _FakeSession()
    await rail.after_tool_call(_work_ctx(session))
    assert rail._work_tool_streak == 12

    ctx = SimpleNamespace(
        session=session,
        inputs=ToolCallInputs(
            tool_name="todo", tool_args={"action": "modify"},
            tool_call=SimpleNamespace(id="call-todo"), tool_result={"message": "ok"},
        ),
        extra={},
    )
    await rail.after_tool_call(ctx)
    assert rail._work_tool_streak == 0
    assert [row["id"] for row in rail._todo_rows] == ["style", "build"]
    assert rail._rows_loaded is True
    assert rail._open_todos == [("style", {"content": "任务 style"})]
