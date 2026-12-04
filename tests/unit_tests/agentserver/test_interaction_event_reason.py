"""_interaction_event_reason：无人值守回合的交互/权限中断事件识别（问题 6/7）。

interface_deep 非流式聚合据此把交互中断判为 INTERACTION_REQUIRED 失败；
覆盖两种载体形态（typed controller_output/task_interaction 与 dict 帧）。
"""

from types import SimpleNamespace

from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter


def test_typed_controller_output_task_interaction():
    chunk = SimpleNamespace(
        type="controller_output",
        payload=SimpleNamespace(
            type=SimpleNamespace(value="task_interaction"),
            message="权限确认：删除文件需要用户确认",
        ),
    )
    reason = JiuWenSwarmDeepAdapter._interaction_event_reason(chunk, None)
    assert "权限确认" in reason


def test_typed_controller_output_falls_back_to_default_reason():
    chunk = SimpleNamespace(
        type="controller_output",
        payload=SimpleNamespace(type=SimpleNamespace(value="task_interaction")),
    )
    assert (
        JiuWenSwarmDeepAdapter._interaction_event_reason(chunk, None)
        == "任务需要用户交互"
    )


def test_dict_ask_user_question():
    parsed = {"event_type": "chat.ask_user_question", "question": "请选择执行方式"}
    assert (
        JiuWenSwarmDeepAdapter._interaction_event_reason(None, parsed) == "请选择执行方式"
    )


def test_dict_plan_approval_required_uses_default_reason():
    parsed = {"event_type": "plan.approval_required"}
    assert (
        JiuWenSwarmDeepAdapter._interaction_event_reason(None, parsed)
        == "任务需要用户交互"
    )


def test_normal_chunks_are_not_flagged():
    assert JiuWenSwarmDeepAdapter._interaction_event_reason(
        SimpleNamespace(type="llm_output"), None
    ) == ""
    assert JiuWenSwarmDeepAdapter._interaction_event_reason(
        None, {"event_type": "chat.error", "error": "boom"}
    ) == ""
    assert JiuWenSwarmDeepAdapter._interaction_event_reason(
        None,
        {"event_type": "task_failed", "error": "任务执行失败"},
    ) == ""
