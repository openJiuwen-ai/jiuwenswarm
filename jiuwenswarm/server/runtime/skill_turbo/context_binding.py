# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""skill_turbo 专用 ContextVar 的 bind/reset 函数对（单一收口）。

``stream_event_rail.before_tool_call`` 调用 ``bind_skill_turbo_context`` 统一绑定
10 个 ContextVar（adapter / request_metadata / workspace_dir / interactive_ask /
resume_answers / outer_todo_active / outer_todo_pending /
outer_todo_completed_before / subagent_parent_session / execution_turn），
tokens 存在 ctx 的 task-local 属性上；``after_tool_call`` / ``after_invoke`` /
``on_model_exception`` 调用 ``reset_skill_turbo_context`` 一处循环复位——消除散落
的逐个 reset 与异常路径漏 reset（R5/R8 根源）。

后续新增通道在 ``bind`` 中加一段、在 ``_reset`` 对应 reset 函数中加一行即可，
不再散绑。
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

_UNSET = object()

_BIND_TOKENS_ATTR = "_jiuwenswarm_skill_turbo_bind_tokens"


async def report_tool_progress(session: Any, tool_call_id: str, *, model_active: bool = False) -> None:
    from openjiuwen.core.session.stream.base import OutputSchema
    from jiuwenswarm.server.runtime.skill_turbo.plan_node import AbortError

    update = {
        "tool_name": "skill_acceleration_exec",
        "tool_call_id": tool_call_id,
        "status": "in_progress",
    }
    frames = [OutputSchema(type="tool_update", index=0, payload={"tool_update": update})]
    if model_active:
        # 单智能体 relay 过滤 tool_update，thinking 经 processing_status 传递到请求级看门狗。
        frames.append(OutputSchema(type="thinking", index=0, payload={}))
    for frame in frames:
        try:
            await session.write_stream(frame)
        except AbortError:
            raise
        except Exception:
            logger.warning("[SkillTurbo] failed to report %s", frame.type, exc_info=True)


def skill_turbo_resume_answers(raw: Any, tool_call_id: str) -> Any:
    """外层授权由权限链消费，技能只接收本次调用的交互回答。"""
    user_inputs = getattr(raw, "user_inputs", None)
    payload = user_inputs.get(tool_call_id) if isinstance(user_inputs, dict) and user_inputs else raw
    approved = payload.get("approved") if isinstance(payload, dict) else getattr(payload, "approved", None)
    return None if isinstance(approved, bool) else payload


def _bind_tokens(ctx: Any) -> dict:
    """task-local token 存储（随 ctx 生命周期，不进共享 extra dict）。"""
    tokens = getattr(ctx, _BIND_TOKENS_ATTR, None)
    if not isinstance(tokens, dict):
        tokens = {}
        setattr(ctx, _BIND_TOKENS_ATTR, tokens)
    return tokens


def bind_skill_turbo_context(
    ctx: Any,
    *,
    adapter: Any = None,
    request_metadata: Any = None,
    parent_session: Any = None,
    resume_answers: Any = None,
    outer_todo_active: Any = None,
    outer_todo_pending: Any = None,
    outer_todo_completed_before: Any = None,
    execution_turn: Any = _UNSET,
) -> None:
    """before_tool_call 调用：统一绑定 10 个 skill_turbo ContextVar。

    原 9 通道保持条件语义：值缺失（None / 非 bool）不绑、不产生 token。
    execution_turn 省略不绑；显式 None 绑定空视图，避免继承旧请求。
    """
    tokens = _bind_tokens(ctx)
    if execution_turn is not _UNSET:
        from .execution_contract import _turn
        tokens["execution_turn"] = _turn.set(execution_turn)

    if adapter is not None:
        from jiuwenswarm.server.runtime.skill_turbo.skill_turbo_tools import (
            set_current_skill_turbo_adapter,
        )

        tokens["adapter"] = set_current_skill_turbo_adapter(adapter)

    if request_metadata is not None:
        from jiuwenswarm.server.runtime.skill_turbo.skill_turbo_tools import (
            set_current_request_metadata,
        )

        metadata = request_metadata
        inputs = getattr(ctx, 'inputs', None)
        if isinstance(metadata, dict) and getattr(inputs, 'tool_name', '') == 'skill_acceleration_exec':
            metadata = {
                **metadata,
                'turbo_tool_call_id': str(getattr(getattr(inputs, 'tool_call', None), 'id', '') or ''),
            }
        tokens["metadata"] = set_current_request_metadata(metadata)

        # workspace / interactive_ask 与 metadata 同源、同条件（metadata 是 dict 才有）
        if isinstance(request_metadata, dict):
            from jiuwenswarm.agents.harness.common.rails.task_execution_rail import (
                extract_effective_project_dir,
            )
            from jiuwenswarm.agents.harness.common.tools.subagent_executor.context_vars import (
                set_effective_request_workspace_dir,
                set_interactive_ask,
            )

            # 复用权威实现（单一词源，含 strip 与边界测试守护）
            epd = extract_effective_project_dir(request_metadata)
            if epd is not None:
                tokens["workspace"] = set_effective_request_workspace_dir(epd)
            interactive_ask = request_metadata.get("interactive_ask")
            if interactive_ask is not None:
                tokens["interactive_ask"] = set_interactive_ask(bool(interactive_ask))

    if parent_session is not None:
        from jiuwenswarm.agents.harness.common.tools.subagent_executor.context_vars import (
            set_subagent_parent_session,
        )

        # 解包 _parent：绑定 DeepAgent 主会话本体（与原实现一致）
        actual = getattr(parent_session, "_parent", parent_session)
        tokens["subagent_parent"] = set_subagent_parent_session(actual)

    if resume_answers is not None:
        from jiuwenswarm.server.runtime.skill_turbo.skill_turbo_tools import (
            set_skill_turbo_resume_answers,
        )

        tokens["resume_answers"] = set_skill_turbo_resume_answers(resume_answers)

    if isinstance(outer_todo_active, bool):
        from jiuwenswarm.server.runtime.skill_turbo.skill_turbo_tools import (
            set_skill_turbo_outer_todo_active,
        )

        tokens["outer_todo"] = set_skill_turbo_outer_todo_active(outer_todo_active)

    if isinstance(outer_todo_pending, dict):
        from jiuwenswarm.server.runtime.skill_turbo.skill_turbo_tools import (
            set_skill_turbo_outer_todo_pending,
        )

        tokens["outer_todo_pending"] = set_skill_turbo_outer_todo_pending(outer_todo_pending)

    # B_04：仅 int 绑定（0=绑定项之前无已完成项也是有效信号，None=无绑定不绑）
    if isinstance(outer_todo_completed_before, int):
        from jiuwenswarm.server.runtime.skill_turbo.skill_turbo_tools import (
            set_skill_turbo_outer_todo_completed_before,
        )

        tokens["outer_todo_completed_before"] = (
            set_skill_turbo_outer_todo_completed_before(outer_todo_completed_before)
        )


def _reset_adapter(token: Any) -> None:
    from jiuwenswarm.server.runtime.skill_turbo.skill_turbo_tools import (
        reset_current_skill_turbo_adapter,
    )

    reset_current_skill_turbo_adapter(token)


def _reset_metadata(token: Any) -> None:
    from jiuwenswarm.server.runtime.skill_turbo.skill_turbo_tools import (
        reset_current_request_metadata,
    )

    reset_current_request_metadata(token)


def _reset_workspace(token: Any) -> None:
    from jiuwenswarm.agents.harness.common.tools.subagent_executor.context_vars import (
        reset_effective_request_workspace_dir,
    )

    reset_effective_request_workspace_dir(token)


def _reset_interactive_ask(token: Any) -> None:
    from jiuwenswarm.agents.harness.common.tools.subagent_executor.context_vars import (
        reset_interactive_ask,
    )

    reset_interactive_ask(token)


def _reset_resume_answers(token: Any) -> None:
    from jiuwenswarm.server.runtime.skill_turbo.skill_turbo_tools import (
        reset_skill_turbo_resume_answers,
    )

    reset_skill_turbo_resume_answers(token)


def _reset_outer_todo(token: Any) -> None:
    from jiuwenswarm.server.runtime.skill_turbo.skill_turbo_tools import (
        reset_skill_turbo_outer_todo_active,
    )

    reset_skill_turbo_outer_todo_active(token)


def _reset_outer_todo_pending(token: Any) -> None:
    from jiuwenswarm.server.runtime.skill_turbo.skill_turbo_tools import (
        reset_skill_turbo_outer_todo_pending,
    )

    reset_skill_turbo_outer_todo_pending(token)


def _reset_outer_todo_completed_before(token: Any) -> None:
    from jiuwenswarm.server.runtime.skill_turbo.skill_turbo_tools import (
        reset_skill_turbo_outer_todo_completed_before,
    )

    reset_skill_turbo_outer_todo_completed_before(token)


def _reset_subagent_parent(token: Any) -> None:
    from jiuwenswarm.agents.harness.common.tools.subagent_executor.context_vars import (
        reset_subagent_parent_session,
    )

    reset_subagent_parent_session(token)


def _reset_execution_turn(token):
    from .execution_contract import _turn
    _turn.reset(token)


_RESETTERS = {
    "execution_turn": _reset_execution_turn,
    "adapter": _reset_adapter,
    "metadata": _reset_metadata,
    "workspace": _reset_workspace,
    "interactive_ask": _reset_interactive_ask,
    "resume_answers": _reset_resume_answers,
    "outer_todo": _reset_outer_todo,
    "outer_todo_pending": _reset_outer_todo_pending,
    "outer_todo_completed_before": _reset_outer_todo_completed_before,
    "subagent_parent": _reset_subagent_parent,
}


def reset_skill_turbo_context(ctx: Any) -> None:
    """after_tool_call / after_invoke / on_model_exception 调用：一处循环复位。

    幂等：已 reset 的 token pop 得 None 跳过。凡 bind 存入的 token 必被复位，
    不依赖 ctx.extra 形态（消除漏 reset）。单个 reset 失败不影响其余 token。
    """
    tokens = getattr(ctx, _BIND_TOKENS_ATTR, None)
    if not isinstance(tokens, dict):
        return
    for name in list(tokens.keys()):
        token = tokens.pop(name, None)
        if token is None:
            continue
        resetter = _RESETTERS.get(name)
        if resetter is None:
            continue
        try:
            resetter(token)
        except Exception:  # pylint: disable=broad-exception-caught
            logger.debug(
                "[context_binding] reset %s token failed", name, exc_info=True
            )


__all__ = ["bind_skill_turbo_context", "reset_skill_turbo_context"]
