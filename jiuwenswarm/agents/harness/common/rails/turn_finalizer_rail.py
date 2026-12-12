# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""TurnFinalizerRail —— 回合级终态事件 ``turn.complete`` 的装配骨架（P0）。

契约见《S3_终态如实宣告_契约设计》§5.2；实施顺序见 §8；改造点 J1（本文件）
与 J2（flash / deep / code 适配层装配）见 §11.1。

只走 ``after_invoke``（方案 B）：invoke 结束、流关闭前触发，正常 / 异常结束都会触发。
在钩子里向输出流写入恰好一帧 ``turn.complete``，前端收到即关闭当前任务段。

本阶段（P0 骨架）已实现：
- 失败标记：``on_model_exception`` 记入 ``ctx.extra``；随后模型调用成功即清除
  （内部重试成功的回合不算失败）。收尾时标记仍在 → ``outcome=failed``。
- 中断等待不发终态：中断状态已置位（ask_user / 权限确认 / plan 审批）时跳过，
  任务段保持打开，续跑请求各自成回合。
- 「本回合待办集合」（§5.1-5）取数：数据源是磁盘 todo.json（条款 A，注入
  ``todo_loader``）；续跑类回合在 ``before_invoke`` 快照磁盘上全部未完成的执行型
  待办，新问题回合只取本轮 todo 工具调用触碰到的待办 id。记录型待办不计入。
  同一请求被 agent-core 自动续跑的轮次同样按续跑口径取数（每轮各自成回合、各发
  一帧终态）。
- 发射：按集合判定 ``no_todos / completed / closed_unconfirmed``，组装 payload 写流。
- 适配层转发（J12，P1）：``deep/stream_parse.py`` 透传本帧；``interface_deep.py``
  流循环把它暂存到本回合 ``chat.final``（失败回合为 ``chat.error``）之后再出站。
- 系统直发（J9，P2）：产物检测 rail 把本回合检出的产物登记到 ``ctx.extra``
  （:func:`record_turn_artifacts`）；收尾时候选集（产物登记 − 推送回执）非空即
  直发 chat.file，payload 记 ``auto_delivered_artifacts`` 与 ``delivery_source``。

收尾核对（J10，P2）：有未完成待办或交付候选集非空时，发起一次独立模型调用
（不进入对话历史），一次产出「未完成待办逐项判定」与「交付选择」：
- 待办判定：模型结构化核对 → 证据判定（唯一归属 / 类型匹配 / 时序归因）→
  仍未命中记 ``unconfirmed``。模型或证据判 completed 的项经修改引擎落盘
  （注入 ``todo_completer``，先补发 ``todo.updated``），被执行契约完成检查
  拒绝的改记 ``unconfirmed``。
- 交付选择：模型选出的路径与候选集取交集后系统直发（``delivery_source=model``）；
  模型超时 / 不可用 / 输出非法时降级为保守兜底（``fallback``）。

请求级注入（``params.is_supplement`` 等）走本模块的 ContextVar：适配层在请求入口
调用 :func:`bind_turn_request`，请求结束调用 :func:`reset_turn_request`。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
import uuid
from contextvars import ContextVar, Token
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Awaitable, Callable

from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
from openjiuwen.core.session.stream import OutputSchema
from openjiuwen.core.runner.callback import AbortError
from openjiuwen.core.single_agent.interrupt.state import INTERRUPTION_KEY
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, AgentRail

from jiuwenswarm.agents.harness.common.rails.explicit_attachment_delivery import (
    ExplicitAttachmentWrites,
    invoke_attachment_tool,
)
from jiuwenswarm.agents.harness.common.tools.attachment_receipts import AttachmentReceipts, attachment_receiver
from jiuwenswarm.agents.harness.common.tools.send_file_to_user import (
    resolve_delivery_candidates,
    send_files_directly,
)
from jiuwenswarm.agents.harness.common.tools.todo_resume import (
    is_persistent_todo,
    is_resume_user_query,
)

logger = logging.getLogger(__name__)

TURN_COMPLETE_STREAM_TYPE = "turn.complete"

# 本 rail 跟踪的 todo 工具名：flash 统一工具 ``todo``，deep 的 todo_create / todo_modify。
TODO_TOOL_NAMES = frozenset({"todo", "todo_create", "todo_modify"})

_TERMINAL_STATUSES = frozenset({"completed", "cancelled", "canceled"})

# 回合态键：回合态存在 :func:`turn_extra` 解析出的 invoke 级 extra 里（外层与内层
# 钩子的 ctx.extra 不是同一个 dict，见 ``_INVOKE_EXTRAS``），按请求重置，
# 适配器实例被并发请求共用时不串味。
_EXTRA_FAILED = "_turn_finalizer_failed"
_EXTRA_OPEN_IDS = "_turn_finalizer_open_ids"
_EXTRA_TOUCHED_IDS = "_turn_finalizer_touched_ids"
_EXTRA_EMITTED = "_turn_finalizer_emitted"
_EXTRA_BODY_TEXT = "_turn_finalizer_body_text"
_EXTRA_ARTIFACTS = "_turn_finalizer_artifacts"
_EXTRA_ATTACHMENT_WRITES = "_turn_finalizer_attachment_writes"
_ATTACHMENT_SEND_TIMEOUT_SECONDS = 10.0
_EXTRA_CONTINUED = "_turn_finalizer_continued"

# 保守兜底只补发 Office / PDF / 压缩包。Office 场景的过程产物大量是图片（逐页
# 渲染图、图表中间态、截图），后缀与「用户是否要它」无关，图片不自动补发。
_FALLBACK_DELIVERY_EXTENSIONS = frozenset({".docx", ".xlsx", ".pptx", ".pdf", ".zip"})
# 交付候选集排除的中间过程文件：可确认为运行时快照 / 副本 / 临时文件的那一类。
# 只排除明确的过程产物，其余文件（包括用户可能需要的 .json）照常进入候选集。
_PROCESS_ARTIFACT_NAMES = frozenset({"template-instance.json", "native_progress.json"})
_PROCESS_ARTIFACT_SUFFIXES = (".copy.json", ".tmp", ".temp", ".lock", ".log", ".bak", ".partial")
_PROCESS_ARTIFACT_DIRS = frozenset({"__pycache__", "node_modules", "site-packages"})
# 本轮正文留存上限：兜底只需判断路径是否在正文出现过，超限保留尾部（最终回复在最后）。
_BODY_TEXT_MAX_CHARS = 200_000
# 本轮工具轨迹（J10 模型核对的输入）：只留末尾若干条，单字段截断。
_EXTRA_TOOL_TRACE = "_turn_finalizer_tool_trace"
# 待办转 in_progress 时所在的轨迹下标，证据判定「时序归因」用。
_EXTRA_IN_PROGRESS_AT = "_turn_finalizer_in_progress_at"
_TOOL_TRACE_MAX_ENTRIES = 80
# 收尾核对输入里工具轨迹的总字符预算：条数与单字段上限之外再设总量上限，
# 避免长任务把核对输入撑到十万字符级。超预算时优先保留失败与最近的调用。
_TOOL_TRACE_TOTAL_MAX_CHARS = 20_000
_TOOL_TRACE_FIELD_MAX_CHARS = 600
_REPLY_TEXT_MAX_CHARS = 4000
# 独立模型调用的上限：超时 / 不可用 / 输出非法即降级，不重试。
_MODEL_CALL_TIMEOUT_SECONDS = 20.0
_CLOSING_CHECK_MAX_TOKENS = 1024
# 修改引擎被 skill_turbo 完成检查拒绝时的错误标记。
_TASK_INCOMPLETE_MARKER = "[TASK_INCOMPLETE]"

_TURN_REQUEST: ContextVar[dict[str, Any] | None] = ContextVar(
    "turn_finalizer_request", default=None
)
# 请求事实在会话态里的镜像（见 bind_turn_request）。
TURN_REQUEST_SESSION_KEY = "turn_finalizer_request"
# 上一回合的请求 id（见 _begin_request_round），用于识别同一请求的自动续跑轮。
_LAST_REQUEST_SESSION_KEY = "turn_finalizer_last_request"


def bind_turn_request(
    *,
    request_id: str | None,
    is_supplement: bool | None = None,
    project_dir: str = "",
    session: Any = None,
) -> Token:
    """Bind request-level facts for the current request (adapter request entry).

    ``is_supplement`` is the wire param ``params.is_supplement``: supplement /
    typed-confirmation turns are resume turns (§10.5).

    ``session`` is the runtime session the round reads (the adapter's
    ``_instance._interaction_session``). 原生交互模式下回合任务由 supervisor
    创建，不继承请求任务的上下文：请求入口绑定的 ContextVar 在回合内读不到。
    请求事实同时写进会话态，回合内的钩子经 :func:`get_turn_request` 回读。
    """
    facts: dict[str, Any] = {"request_id": request_id or None, "is_supplement": is_supplement}
    facts.update(attachment_receiver(request_id))
    if project_dir:
        facts["project_dir"] = project_dir
    updater = getattr(session, "update_state", None)
    if callable(updater):
        try:
            updater({TURN_REQUEST_SESSION_KEY: dict(facts)})
        except Exception as exc:  # noqa: BLE001 - 会话态写失败只失去请求级事实
            logger.warning("[TurnFinalizerRail] mirror turn request to session failed: %s", exc)
    return _TURN_REQUEST.set(facts)


def reset_turn_request(token: Token) -> None:
    _TURN_REQUEST.reset(token)


def get_turn_request(ctx: Any = None) -> dict[str, Any] | None:
    """Current request facts: the ContextVar, else the session-state mirror."""
    request = _TURN_REQUEST.get()
    if request is not None:
        return request
    getter = getattr(getattr(ctx, "session", None), "get_state", None)
    if not callable(getter):
        return None
    try:
        mirrored = getter(TURN_REQUEST_SESSION_KEY)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[TurnFinalizerRail] read turn request from session failed: %s", exc)
        return None
    return mirrored if isinstance(mirrored, dict) else None


# 回合态所在的外层 extra，按会话 id 登记。外层（DeepAgent）的 before / after_invoke
# 与内层（ReActAgent）的模型 / 工具钩子拿到的 ctx.extra 不是同一个 dict（agent-core
# 只保证同一层内按引用共享），而本 rail 的回合态要在两层之间流转：触碰的待办 id、
# 工具轨迹、产物登记、失败标记都产生于内层钩子，由外层 after_invoke 汇总。
_INVOKE_EXTRAS: dict[str, dict[str, Any]] = {}
# 登记项的活性标记：after_invoke 收尾时摘除，未正常收尾的残留不被下一回合误用。
_EXTRA_ACTIVE = "_turn_finalizer_invoke_active"


def active_attachment_writes(session_id: str) -> ExplicitAttachmentWrites | None:
    extra = _INVOKE_EXTRAS.get(session_id, {})
    return extra.get(_EXTRA_ATTACHMENT_WRITES) if extra.get(_EXTRA_ACTIVE) else None


def _session_key(ctx: Any) -> str | None:
    get_id = getattr(getattr(ctx, "session", None), "get_session_id", None)
    if not callable(get_id):
        return None
    try:
        session_id = get_id()
    except Exception:  # noqa: BLE001 - 取不到会话 id 时退回 ctx.extra 自身
        return None
    return str(session_id) if session_id is not None else None


def turn_extra(ctx: Any) -> dict[str, Any]:
    """本回合两层钩子共用的 invoke 级 extra；未登记时退回 ``ctx.extra``。"""
    key = _session_key(ctx)
    if key is not None:
        extra = _INVOKE_EXTRAS.get(key)
        if extra is not None:
            if extra.get(_EXTRA_ACTIVE):
                return extra
            # 上一回合没有走到收尾的残留：不沿用。
            _INVOKE_EXTRAS.pop(key, None)
    extra = getattr(ctx, "extra", None)
    return extra if isinstance(extra, dict) else {}


def _begin_turn(ctx: Any) -> dict[str, Any]:
    """回合开始：把外层 ctx.extra 登记为本回合两层钩子共用的那一份。"""
    extra = getattr(ctx, "extra", None)
    if not isinstance(extra, dict):
        return {}
    extra[_EXTRA_ACTIVE] = True
    key = _session_key(ctx)
    if key is not None:
        _INVOKE_EXTRAS[key] = extra
    return extra


def _end_turn(ctx: Any) -> None:
    extra = getattr(ctx, "extra", None)
    if isinstance(extra, dict):
        extra.pop(_EXTRA_ACTIVE, None)
    key = _session_key(ctx)
    if key is not None and _INVOKE_EXTRAS.get(key) is extra:
        _INVOKE_EXTRAS.pop(key, None)


def _request_id_of(ctx: Any) -> str | None:
    request = get_turn_request(ctx)
    request_id = request.get("request_id") if request else None
    return str(request_id) if request_id else None


def _begin_request_round(ctx: Any) -> bool:
    """回合开始：识别自动续跑轮，并记下本回合的请求 id 供下一轮比对。

    盘上还有未完成的待办时，agent-core 会拿同一个请求（同一 request_id）自动再跑
    一轮。此时本回合按续跑口径取数；比对依据与请求事实同在会话态里（回合任务
    读不到请求任务的上下文）。返回本回合是否为同一请求的续跑轮。
    """
    request_id = _request_id_of(ctx)
    session = getattr(ctx, "session", None)
    getter = getattr(session, "get_state", None)
    continued = False
    if request_id and callable(getter):
        try:
            last = getter(_LAST_REQUEST_SESSION_KEY)
        except Exception as exc:  # noqa: BLE001 - 读不到上一轮的请求 id 就按新回合处理
            logger.warning("[TurnFinalizerRail] read last turn request failed: %s", exc)
            last = None
        continued = isinstance(last, dict) and last.get("request_id") == request_id
    updater = getattr(session, "update_state", None)
    if callable(updater):
        try:
            updater({_LAST_REQUEST_SESSION_KEY: {"request_id": request_id}})
        except Exception as exc:  # noqa: BLE001 - 记不下请求 id 只是下一轮无法识别续跑
            logger.warning("[TurnFinalizerRail] mirror turn request id failed: %s", exc)
    return continued


@dataclass(frozen=True)
class TurnTodoLoader:
    """Injected disk reader: returns the session's todo rows (disk authoritative).

    Rows are ``TodoItem``-like objects or dicts with ``id`` / ``content`` / ``status``.
    Returning ``None`` means the read failed and no verdict can be made.
    """

    load: Callable[[AgentCallbackContext], Awaitable[list[Any] | None]]


@dataclass(frozen=True)
class TurnTodoCompleter:
    """Injected writer: mark todos completed through the modify engine (disk authoritative).

    ``complete`` receives the callback ctx and todo ids. It must raise when the
    engine rejects the write (e.g. the skill_turbo completion check) and return
    the engine result (carrying the committed snapshot) on success.
    """

    complete: Callable[[AgentCallbackContext, list[str]], Awaitable[Any]]


@dataclass(frozen=True)
class ClosingCheck:
    """One closing-check model call's structured output (S3 契约 §5.2 / J10)."""

    verdicts: dict[str, tuple[str, str]]  # todo_id -> (verdict, reason)
    deliver: list[tuple[str, str]]  # (path, reason); only paths inside the candidate set count


@dataclass(frozen=True)
class _ClosingContext:
    """Per-turn closing inputs shared by delivery selection and todo verdicts."""

    candidates: list[str]
    check: ClosingCheck | None
    check_error: str = ""


@dataclass(frozen=True)
class TurnArtifact:
    """本回合产物登记项（S3 契约 §5.4）：路径与检出它的工具。

    ``index`` 是登记时工具轨迹的下一项下标（产物检测 rail 先于本 rail 的
    after_tool_call 执行），用于证据判定时比对「产物是否晚于待办转进行中」。
    """

    path: str
    tool_name: str
    index: int = -1


def record_turn_artifacts(ctx: AgentCallbackContext, tool_name: str, paths: list[str]) -> None:
    """登记本回合检出的产物，供产物检测 rail 调用（J9）。

    登记全部检出路径，不受后处理 hook 去重的影响：交付候选集要的是「本回合
    生成过什么」。同一文件再次检出（重新生成）时移到登记表末尾，使登记顺序
    即生成顺序。``ctx.extra`` 按 invoke 新建，登记表随之按请求重置。
    """
    if not paths:
        return
    extra = turn_extra(ctx)
    registry: dict[str, TurnArtifact] = extra.setdefault(_EXTRA_ARTIFACTS, {})
    index = len(extra.get(_EXTRA_TOOL_TRACE) or [])
    for path in paths:
        key = os.path.normcase(os.path.abspath(path))
        registry.pop(key, None)
        registry[key] = TurnArtifact(path=path, tool_name=tool_name, index=index)


def _workspace_root() -> str:
    """用户数据根：其本身及祖先可能是隐藏目录（如 ``~/.jiuwenswarm``）。"""
    try:
        from jiuwenswarm.common.utils import get_user_workspace_dir

        return str(get_user_workspace_dir() or "")
    except Exception:  # noqa: BLE001 - 取不到根时退回全路径判定
        return ""


def _artifact_parts(path: str) -> list[str]:
    """工作区内的路径按相对于数据根的部分判定，避免把隐藏根目录当过程目录。"""
    parts = [part for part in path.replace("\\", "/").split("/") if part]
    root = _workspace_root()
    if not root:
        return parts
    try:
        relative = os.path.relpath(os.path.abspath(path), os.path.abspath(root))
    except ValueError:  # Windows 跨盘符
        return parts
    relative_parts = [
        part for part in relative.replace("\\", "/").split("/") if part and part != "."
    ]
    if not relative_parts or relative_parts[0] == "..":
        return parts
    return relative_parts


def _is_process_artifact(path: str) -> bool:
    """是否为可确认的中间过程文件（副本快照 / 运行时清单 / 临时文件）。

    只按明确特征排除：路径含隐藏目录或依赖/缓存目录、文件名命中已知运行时
    清单、或后缀为临时/副本标记。普通数据文件（.json / .csv 等）不在此列，
    仍进入候选集交给核对模型判断。

    隐藏目录只检查数据根之下的相对路径：默认工作区位于 ``~/.jiuwenswarm``
    等隐藏根下，其祖先目录不能视为过程目录标记。
    """
    parts = _artifact_parts(path)
    if not parts:
        return False
    if any(part.startswith(".") or part in _PROCESS_ARTIFACT_DIRS for part in parts[:-1]):
        return True
    name = parts[-1].lower()
    if name.startswith("."):
        return True
    return name in _PROCESS_ARTIFACT_NAMES or name.endswith(_PROCESS_ARTIFACT_SUFFIXES)


def _fallback_delivery(candidates: list[str], body_text: str) -> list[str]:
    """保守兜底清单：Office / PDF / 压缩包，且路径在本轮正文出现过。"""
    body = body_text.replace("\\", "/").lower()
    selected: list[str] = []
    for path in candidates:
        if os.path.splitext(path)[1].lower() not in _FALLBACK_DELIVERY_EXTENSIONS:
            continue
        if path.replace("\\", "/").lower() not in body:
            continue
        selected.append(path)
    return selected


# -- 收尾核对（J10）-------------------------------------------------------------

_CLOSING_CHECK_SYSTEM_PROMPT = (
    "你是任务收尾核对器。根据给定的证据，对本回合未完成的待办逐项判定，"
    "并从候选文件中选出应交付给用户的文件。\n"
    "只输出一个 JSON 对象，不要输出任何其他文字。格式：\n"
    '{"todo_verdicts": [{"todo_id": "...", "verdict": "completed|unconfirmed", "reason": "..."}],\n'
    ' "deliver": [{"path": "...", "reason": "..."}]}\n'
    "判定规则：\n"
    "1. todo_verdicts 必须覆盖 unfinished_todos 中的每一项，且只能包含这些 id。\n"
    "2. verdict=completed 仅当工具轨迹、产物登记或交付记录能证明该项要求的结果已经产出或完成；"
    "只有相关操作、但结果未产出或未验证的，记 unconfirmed，并在 reason 里写明还差什么。\n"
    "3. deliver 只能从 candidates 中选路径，其它路径一律不得输出；只选用户本轮明确要求或作为"
    "最终成果的文件，中间产物、过程文件不选。无法判断或用户未要求文件时输出空数组。"
)

# 证据判定「类型匹配」：待办内容关键词 ↔ 产物扩展名。
_ARTIFACT_TYPE_KEYWORDS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    ((".pptx", ".ppt"), ("ppt", "幻灯片", "演示文稿")),
    ((".xlsx", ".xls", ".csv"), ("excel", "表格", "xlsx", "csv")),
    ((".docx", ".doc"), ("word", "docx")),
    ((".pdf",), ("pdf",)),
)


def _has_semantic_text(text: Any) -> bool:
    """正文是否有可读内容：中文 / 字母 / 数字任一即真，纯标点、空白、符号为假。"""
    return any(ch.isalnum() for ch in str(text or ""))


def _type_keyword_hit(keyword: str, text: str) -> bool:
    """类型关键词是否命中文本：中文按子串匹配，英文按词边界匹配。

    英文关键词做无边界子串匹配会把 password / keywords / excellent 误判为
    word / excel 类型，造成错误的类型兜底或证据判定。
    """
    if not keyword.isascii():
        return keyword in text
    return re.search(rf"(?<![a-z0-9]){re.escape(keyword)}(?![a-z0-9])", text) is not None


def _typed_fallback_delivery(candidates: list[str], user_text: Any) -> list[str]:
    """正文无效时的保守兜底：用户请求类型命中的唯一 Office / PDF 产物。

    仅在正文没有可读内容（如只剩「:」）时启用：此时核对模型的空清单不可信，
    改按用户请求里的类型关键词兜底，避免「文件已生成但没交付」。命中多个则放弃，
    避免把中间版本一并发出。
    """
    text = str(user_text or "").lower()
    if not text:
        return []
    selected: list[str] = []
    for path in candidates:
        ext = os.path.splitext(path)[1].lower()
        if ext not in _FALLBACK_DELIVERY_EXTENSIONS:
            continue
        for extensions, keywords in _ARTIFACT_TYPE_KEYWORDS:
            if ext in extensions and any(_type_keyword_hit(k, text) for k in keywords):
                selected.append(path)
                break
    return selected if len(selected) == 1 else []


def _clip_text(value: Any, limit: int) -> str:
    if isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            text = str(value)
    return text if len(text) <= limit else text[:limit] + "…"


def _turn_user_text(ctx: AgentCallbackContext) -> str:
    """本回合用户原始请求：优先 invoke 入参，其次适配层留存到会话态的文本。"""
    query = getattr(ctx.inputs, "query", None)
    if isinstance(query, str) and query.strip():
        return query
    try:
        from jiuwenswarm.agents.harness.common.tools.todo_resume import (
            read_turn_user_query,
        )

        return read_turn_user_query(ctx.session)
    except Exception:  # noqa: BLE001 - 取不到用户原文不影响收尾
        return ""


def _budget_tool_trace(trace: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按总字符预算裁剪工具轨迹：优先保留失败与最近的调用，结果仍按时间顺序。"""
    remaining = _TOOL_TRACE_TOTAL_MAX_CHARS
    picked: set[int] = set()
    priority = sorted(range(len(trace)), key=lambda index: (trace[index].get("ok", True), -index))
    for index in priority:
        size = len(json.dumps(trace[index], ensure_ascii=False, default=str))
        if size > remaining:
            continue
        picked.add(index)
        remaining -= size
    return [trace[index] for index in sorted(picked)]


def _closing_check_user_prompt(
    ctx: AgentCallbackContext, unfinished_rows: list[Any], candidates: list[str]
) -> str:
    extra = turn_extra(ctx)
    artifacts: dict[str, TurnArtifact] = extra.get(_EXTRA_ARTIFACTS) or {}
    artifact_paths = [artifact.path for artifact in artifacts.values()]
    candidate_set = set(candidates)
    candidate_entries: list[dict[str, Any]] = []
    for order, path in enumerate(candidates):
        try:
            size = os.path.getsize(path)
        except OSError:
            size = None
        candidate_entries.append(
            {"path": path, "type": os.path.splitext(path)[1].lower(), "size": size, "order": order}
        )
    payload = {
        "user_request": _clip_text(_turn_user_text(ctx), _REPLY_TEXT_MAX_CHARS),
        "unfinished_todos": [
            {
                "id": str(_todo_field(row, "id")),
                "content": _todo_field(row, "content"),
                "status": _todo_status(row),
            }
            for row in unfinished_rows
        ],
        "tool_trajectory": _budget_tool_trace(extra.get(_EXTRA_TOOL_TRACE) or []),
        "artifacts": [
            {"path": artifact.path, "tool": artifact.tool_name} for artifact in artifacts.values()
        ],
        "delivered": [path for path in artifact_paths if path not in candidate_set],
        "candidates": candidate_entries,
        "reply_text": (extra.get(_EXTRA_BODY_TEXT, "") or "")[-_REPLY_TEXT_MAX_CHARS:],
    }
    return json.dumps(payload, ensure_ascii=False, default=str)


async def call_closing_check_model(
    ctx: AgentCallbackContext, system_prompt: str, user_prompt: str
) -> str | None:
    """发起一次独立模型调用（不进入对话历史）；超时 / 不可用 / 无内容返回 None。"""
    agent = getattr(ctx, "agent", None)
    get_llm = getattr(agent, "_get_llm", None)
    if not callable(get_llm):
        # ctx.agent 是 DeepAgent 外壳：模型挂在内部 ReActAgent 上，外壳没有 _get_llm。
        get_llm = getattr(getattr(agent, "_react_agent", None), "_get_llm", None)
    if not callable(get_llm):
        return None
    try:
        llm = get_llm()
        response = await asyncio.wait_for(
            llm.invoke(
                [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                max_tokens=_CLOSING_CHECK_MAX_TOKENS,
                request_purpose="turn_closing_check",
            ),
            timeout=_MODEL_CALL_TIMEOUT_SECONDS,
        )
    except Exception as exc:  # noqa: BLE001 - 核对失败只降级，不让回合收尾失败
        logger.warning("[TurnFinalizerRail] closing check model call failed: %s", exc)
        return None
    content = getattr(response, "content", response)
    if isinstance(content, list):
        content = "".join(
            item if isinstance(item, str) else str(getattr(item, "text", "") or "")
            for item in content
        )
    if not isinstance(content, str) or not content.strip():
        return None
    return content


def parse_closing_check(raw: str, unfinished_ids: list[str]) -> ClosingCheck | None:
    """解析模型输出；结构非法返回 None（调用方降级）。越界 id 与非法枚举直接丢弃。"""
    from jiuwenswarm.server.runtime.skill_turbo.json_utils import extract_llm_json

    try:
        data = extract_llm_json(raw)
    except Exception:  # noqa: BLE001 - 输出非法按核对失败处理
        return None
    if not isinstance(data, dict) or not any(key in data for key in ("todo_verdicts", "deliver")):
        return None
    if not isinstance(data.get("todo_verdicts", []), list) or not isinstance(data.get("deliver", []), list):
        return None
    allowed = set(unfinished_ids)
    verdicts: dict[str, tuple[str, str]] = {}
    for item in data.get("todo_verdicts") or []:
        if not isinstance(item, dict):
            continue
        todo_id = str(item.get("todo_id") or "").strip()
        verdict = str(item.get("verdict") or "").strip().lower()
        if todo_id not in allowed or verdict not in ("completed", "unconfirmed"):
            continue
        verdicts[todo_id] = (verdict, _clip_text(item.get("reason") or "", 300))
    deliver: list[tuple[str, str]] = []
    for item in data.get("deliver") or []:
        if not isinstance(item, dict):
            continue
        path = str(item.get("path") or "").strip()
        if path:
            deliver.append((path, _clip_text(item.get("reason") or "", 300)))
    return ClosingCheck(verdicts=verdicts, deliver=deliver)


def _ids_with_status(value: Any, wanted: str, out: set[str], *, depth: int = 0) -> None:
    """Collect ids of items whose ``status`` equals ``wanted`` (args / result shapes)."""
    if depth > 4 or value is None:
        return
    if isinstance(value, str):
        text = value.strip()
        if not text.startswith(("{", "[")):
            return
        try:
            value = json.loads(text)
        except ValueError:
            return
    if isinstance(value, dict):
        status = str(value.get("status") or "").strip().lower()
        if status == wanted:
            for key in ("id", "todo_id", "task_id"):
                if value.get(key) is not None:
                    out.add(str(value[key]))
                    break
        for item in value.values():
            _ids_with_status(item, wanted, out, depth=depth + 1)
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _ids_with_status(item, wanted, out, depth=depth + 1)


def _evidence_reason(
    row: Any,
    unfinished_rows: list[Any],
    trace: list[dict[str, Any]],
    artifacts: dict[str, TurnArtifact],
    in_progress_at: dict[str, int],
) -> str:
    """证据判定（S3 契约 §5.2 步骤 2c-ii）：唯一归属 / 类型匹配 / 时序归因。

    任一唯一命中返回理由，否则返回空串。todo 工具调用是记账不算「工作」，
    不计入成功工具调用。
    """
    todo_id = str(_todo_field(row, "id"))
    start = in_progress_at.get(todo_id, -1)
    paths = [artifact.path for artifact in artifacts.values()]
    fresh_paths = [artifact.path for artifact in artifacts.values() if artifact.index > start]
    work_ok = [
        entry.get("ok") and entry.get("tool") not in TODO_TOOL_NAMES for entry in trace
    ]
    work_after_start = any(ok and index > start for index, ok in enumerate(work_ok))
    in_progress_rows = [item for item in unfinished_rows if _todo_status(item) == "in_progress"]
    only_one_unfinished = len(unfinished_rows) == 1
    only_one_in_progress = len(in_progress_rows) == 1
    has_fresh_evidence = work_after_start or fresh_paths
    if only_one_unfinished and only_one_in_progress and has_fresh_evidence:
        return "唯一归属：本轮仅此一项进行中，且其转进行中后有成功的工具调用或产物"

    text = str(_todo_field(row, "content") or "").lower()
    matched_types = 0
    matched_exts: list[str] = []
    matched_paths: list[str] = []
    for exts, keywords in _ARTIFACT_TYPE_KEYWORDS:
        if any(_type_keyword_hit(keyword, text) for keyword in keywords):
            matched_types += 1
            matched_exts.extend(exts)
            matched_paths.extend(
                path for path in paths if os.path.splitext(path)[1].lower() in exts
            )
    if matched_types == 1 and len(matched_paths) == 1:
        return f"类型匹配：待办指向 {'/'.join(matched_exts)}，本轮产物中恰有一个该类型文件"

    if _todo_status(row) == "in_progress" and work_after_start:
        return "时序归因：待办转进行中后有成功的工具调用"
    return ""


def _incomplete_reason(exc: Exception) -> str:
    text = str(exc).strip()
    if _TASK_INCOMPLETE_MARKER in text:
        detail = text.split(_TASK_INCOMPLETE_MARKER, 1)[1].strip()
        return f"执行契约完成检查未通过：{_clip_text(detail, 300)}"
    return f"修改引擎未落盘：{_clip_text(text or type(exc).__name__, 300)}"


def _is_contract_governed() -> bool:
    """回合已有 skill_turbo 执行契约时，交付判定以契约为准，不做系统直发。"""
    try:
        from jiuwenswarm.server.runtime.skill_turbo.execution_contract import (
            current_turn,
        )

        turn = current_turn()
    except Exception:  # noqa: BLE001 - 契约状态读不到按无契约处理
        return False
    return turn is not None and bool(turn.contracts)


def _todo_field(row: Any, name: str) -> Any:
    if isinstance(row, dict):
        return row.get(name)
    return getattr(row, name, None)


def _todo_status(row: Any) -> str:
    raw = _todo_field(row, "status")
    value = getattr(raw, "value", raw)
    return str(value or "").strip().lower().replace(" ", "_")


def _user_query_text(ctx: AgentCallbackContext) -> Any:
    """用户请求正文：文本请求的 ``ctx.inputs.query`` 是适配层包装后的信封，
    原始用户文本在 ``run_context.extra["raw_query"]``（与 stream_event_rail 同源）。"""
    query = getattr(ctx.inputs, "query", None)
    run_context = getattr(ctx.inputs, "run_context", None)
    run_extra = getattr(run_context, "extra", None)
    if isinstance(run_extra, dict):
        raw_query = run_extra.get("raw_query")
        if isinstance(raw_query, str) and raw_query:
            return raw_query
    return query


def _is_resume_turn(ctx: AgentCallbackContext) -> bool:
    """Resume turn: card / permission confirmation, a「继续」message, is_supplement,
    or an auto-continued round of the same request."""
    if turn_extra(ctx).get(_EXTRA_CONTINUED):
        return True
    request = get_turn_request(ctx)
    if request and request.get("is_supplement") is True:
        return True
    query = getattr(ctx.inputs, "query", None)
    if isinstance(query, InteractiveInput):
        return True
    user_query = _user_query_text(ctx)
    if isinstance(user_query, str) and is_resume_user_query(user_query.strip()):
        return True
    return False


def _is_interrupted(ctx: AgentCallbackContext) -> bool:
    session = ctx.session
    getter = getattr(session, "get_state", None)
    if getter is None:
        return False
    try:
        return bool(getter(INTERRUPTION_KEY))
    except Exception as exc:  # noqa: BLE001
        logger.warning("[TurnFinalizerRail] read interrupt state failed: %s", exc)
        return False


def _turn_cancelled() -> bool:
    """本回合任务是否已被取消（用户停止）：取消后 AFTER_INVOKE 仍会执行，须跳过收尾。

    ``CancelledError`` 不是 ``Exception``，``ctx.exception`` 与失败标记都看不到它；
    agent-core 在回合任务的 finally 里照常触发 AFTER_INVOKE，此时
    ``current_task().cancelling() > 0`` 是唯一可靠的取消信号（同
    ``acp_output_tools`` 的取消检测）。
    """
    task = asyncio.current_task()
    return task is not None and task.cancelling() > 0


_ID_KEYS = frozenset({"id", "todo_id", "task_id"})
_IDS_KEYS = frozenset({"ids", "todo_ids", "task_ids"})


def _collect_ids(
    value: Any, out: set[str], *, depth: int = 0, is_id: bool = False
) -> None:
    """Tolerantly pull todo ids from tool args / results.

    Covers the shapes the todo tools use: ``id``, ``ids``, ``todos=[{id}]``,
    ``items=[{id}]`` and nested / JSON-string variants. Only scalars reached
    through an id key are collected, so ``status: "completed"`` never leaks in.
    """
    if depth > 4 or value is None:
        return
    if isinstance(value, str):
        text = value.strip()
        if not text.startswith(("{", "[")):
            if is_id and text:
                out.add(text)
            return
        try:
            value = json.loads(text)
        except ValueError:
            return
    if isinstance(value, dict):
        for key, item in value.items():
            key_lower = str(key).lower()
            if key_lower in _ID_KEYS or key_lower in _IDS_KEYS:
                _collect_ids(item, out, depth=depth + 1, is_id=True)
            elif isinstance(item, (dict, list, tuple, str)):
                _collect_ids(item, out, depth=depth + 1)
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _collect_ids(item, out, depth=depth + 1, is_id=is_id)
        return
    if is_id and isinstance(value, int) and not isinstance(value, bool):
        out.add(str(value))


def _is_read_only_todo_call(tool_args: Any) -> bool:
    if isinstance(tool_args, str):
        try:
            tool_args = json.loads(tool_args)
        except ValueError:
            return False
    if not isinstance(tool_args, dict):
        return False
    return str(tool_args.get("action") or "").strip().lower() in ("list", "get")


def _is_create_todo_call(tool_name: str, tool_args: Any) -> bool:
    if tool_name == "todo_create":
        return True
    if isinstance(tool_args, str):
        try:
            tool_args = json.loads(tool_args)
        except ValueError:
            return False
    return (
        isinstance(tool_args, dict)
        and str(tool_args.get("action") or "").strip().lower() == "create"
    )


_CREATED_ID_RE = re.compile(r"task_id:\s*([^\s,，]+)")


def _collect_created_ids(
    tool_name: str,
    tool_args: Any,
    tool_result: Any,
    out: set[str],
) -> None:
    """create 省略 id 时，从工具返回里补出 SDK 生成的待办 id。

    返回消息逐条带 ``task_id: <id>``；取不到时退回 create 后的权威快照
    （create 整表重建，快照即本轮新建项）。
    """
    if not _is_create_todo_call(tool_name, tool_args):
        return
    ids: set[str] = set()
    text = ""
    if isinstance(tool_result, str):
        text = tool_result
    elif isinstance(tool_result, dict):
        for key in ("message", "content", "output", "result"):
            value = tool_result.get(key)
            if isinstance(value, str):
                text = value
                break
    ids.update(_CREATED_ID_RE.findall(text))
    if not ids:
        try:
            from openjiuwen.harness.tools.todo_store import snapshot_from_result

            snapshot = snapshot_from_result(tool_result)
        except Exception:  # noqa: BLE001 - 取不到快照时只依赖消息解析
            snapshot = None
        for row in getattr(snapshot, "todos", None) or []:
            todo_id = row.get("id") if isinstance(row, dict) else getattr(row, "id", None)
            if todo_id is not None:
                ids.add(str(todo_id))
    out.update(ids)


def _summary(rows: list[Any]) -> dict[str, int]:
    counts = {"total": len(rows), "completed": 0, "in_progress": 0, "pending": 0, "cancelled": 0}
    for row in rows:
        status = _todo_status(row)
        if status in _TERMINAL_STATUSES:
            counts["cancelled" if status != "completed" else "completed"] += 1
        elif status in ("in_progress", "pending"):
            counts[status] += 1
    return counts


class TurnFinalizerRail(AgentRail):
    """Emit the per-turn terminal event ``turn.complete`` from ``after_invoke``."""

    # 收尾帧应是流里最后一帧。priority 越大越先执行，取最小值 0 排在所有
    # after_invoke 之后（同 otel tracer 的 "priority=0 ensures it runs LAST"）；
    # 同值按注册顺序，本 rail 在 _instantiate_rails 末尾追加。
    priority = 0
    # 子代理的 invoke 结束不是父回合结束，且请求级注入不属于子代理。
    inherit_to_subagents = False

    def __init__(
        self,
        todo_loader: TurnTodoLoader | None = None,
        todo_completer: TurnTodoCompleter | None = None,
        verify_named_attachments: bool = False,
        attachment_send_allowed: Callable[[AgentCallbackContext, list[str], str], Awaitable[bool]] | None = None,
    ) -> None:
        super().__init__()
        self._todo_loader = todo_loader
        self._todo_completer = todo_completer
        self._verify_named_attachments = verify_named_attachments
        self._attachment_send_allowed = attachment_send_allowed

    # -- request-level binding -------------------------------------------------

    @property
    def todo_loader(self) -> TurnTodoLoader | None:
        return self._todo_loader

    @todo_loader.setter
    def todo_loader(self, value: TurnTodoLoader | None) -> None:
        self._todo_loader = value

    @property
    def todo_completer(self) -> TurnTodoCompleter | None:
        return self._todo_completer

    @todo_completer.setter
    def todo_completer(self, value: TurnTodoCompleter | None) -> None:
        self._todo_completer = value

    # -- hooks -------------------------------------------------------------------

    async def before_invoke(self, ctx: AgentCallbackContext) -> None:
        extra = _begin_turn(ctx)
        extra.pop(_EXTRA_FAILED, None)
        extra.pop(_EXTRA_EMITTED, None)
        extra.pop(_EXTRA_BODY_TEXT, None)
        extra.pop(_EXTRA_ARTIFACTS, None)
        extra.pop(_EXTRA_ATTACHMENT_WRITES, None)
        if self._verify_named_attachments:
            request = get_turn_request(ctx) or {}
            writes = ExplicitAttachmentWrites.from_request(
                _user_query_text(ctx), str(request.get("project_dir") or ""),
                str(request.get("request_id") or ""),
            )
            if writes is not None:
                if request.get("attachment_connection"):
                    writes.channel_id = request["attachment_channel"]
                    writes.receipts = AttachmentReceipts(request["attachment_connection"])
                extra[_EXTRA_ATTACHMENT_WRITES] = writes
        extra.pop(_EXTRA_TOOL_TRACE, None)
        extra.pop(_EXTRA_IN_PROGRESS_AT, None)
        extra.pop(_EXTRA_CONTINUED, None)
        extra[_EXTRA_TOUCHED_IDS] = set()
        extra[_EXTRA_OPEN_IDS] = set()
        # 同一请求被 agent-core 自动续跑时，每一轮各自成回合、各发终态帧；待办集合
        # 沿用该请求未完成的部分（按续跑口径），不能按新问题只取本轮触碰的项。
        extra[_EXTRA_CONTINUED] = _begin_request_round(ctx)
        if not _is_resume_turn(ctx):
            return
        rows = await self._load_rows(ctx)
        if rows is None:
            return
        open_ids: set[str] = set()
        for row in rows:
            if is_persistent_todo(row) or _todo_status(row) in _TERMINAL_STATUSES:
                continue
            row_id = _todo_field(row, "id")
            if row_id is not None:
                open_ids.add(str(row_id))
        extra[_EXTRA_OPEN_IDS] = open_ids

    async def after_tool_call(self, ctx: AgentCallbackContext) -> None:
        inputs = ctx.inputs
        tool_name = str(getattr(inputs, "tool_name", "") or "")
        self._record_tool_trace(ctx)
        if tool_name not in TODO_TOOL_NAMES:
            return
        if _is_read_only_todo_call(getattr(inputs, "tool_args", None)):
            # flash 统一工具的 list / get 会带回全部待办 id，不算「本回合触碰」。
            return
        touched: set[str] = turn_extra(ctx).setdefault(_EXTRA_TOUCHED_IDS, set())
        _collect_ids(getattr(inputs, "tool_args", None), touched)
        _collect_ids(getattr(inputs, "tool_result", None), touched)
        _collect_created_ids(
            tool_name,
            getattr(inputs, "tool_args", None),
            getattr(inputs, "tool_result", None),
            touched,
        )
        # 记下待办转 in_progress 的时点（本次调用在轨迹里的下标），供时序归因。
        started: set[str] = set()
        _ids_with_status(getattr(inputs, "tool_args", None), "in_progress", started)
        _ids_with_status(getattr(inputs, "tool_result", None), "in_progress", started)
        if started:
            extra = turn_extra(ctx)
            at: dict[str, int] = extra.setdefault(_EXTRA_IN_PROGRESS_AT, {})
            index = len(extra.get(_EXTRA_TOOL_TRACE) or []) - 1
            for todo_id in started:
                at.setdefault(todo_id, index)

    @staticmethod
    def _record_tool_trace(ctx: AgentCallbackContext) -> None:
        """留存本轮工具轨迹（模型核对的输入）：只留末尾若干条，单字段截断。"""
        inputs = ctx.inputs
        try:
            from jiuwenswarm.agents.harness.common.rails.execution_guard.circuit_breaker_rail import (
                ToolResultErrorDetector,
            )

            failed = ToolResultErrorDetector.infer_record_has_error(
                getattr(inputs, "tool_result", None), ctx
            )
        except Exception:  # noqa: BLE001 - 判不出成败按失败计，不阻断收尾
            failed = True
        trace: list[dict[str, Any]] = turn_extra(ctx).setdefault(_EXTRA_TOOL_TRACE, [])
        trace.append(
            {
                "tool": str(getattr(inputs, "tool_name", "") or ""),
                "args": _clip_text(getattr(inputs, "tool_args", None), _TOOL_TRACE_FIELD_MAX_CHARS),
                "result": _clip_text(
                    getattr(inputs, "tool_result", None), _TOOL_TRACE_FIELD_MAX_CHARS
                ),
                "ok": not failed,
            }
        )
        if len(trace) > _TOOL_TRACE_MAX_ENTRIES:
            del trace[: len(trace) - _TOOL_TRACE_MAX_ENTRIES]

    async def after_model_call(self, ctx: AgentCallbackContext) -> None:
        response = getattr(ctx.inputs, "response", None)
        if response is None:
            return
        # 重试成功：上一次出错的标记作废，回合不算失败。
        turn_extra(ctx).pop(_EXTRA_FAILED, None)
        self._append_body_text(ctx, response)

    @staticmethod
    def _append_body_text(ctx: AgentCallbackContext, response: Any) -> None:
        """留存本轮正文：保守兜底只补发路径在正文出现过的文件。"""
        content = getattr(response, "content", response)
        if isinstance(content, list):
            content = "".join(
                item if isinstance(item, str) else str(getattr(item, "text", "") or "")
                for item in content
            )
        if not isinstance(content, str) or not content:
            return
        extra = turn_extra(ctx)
        body = extra.get(_EXTRA_BODY_TEXT, "")
        extra[_EXTRA_BODY_TEXT] = (body + content)[-_BODY_TEXT_MAX_CHARS:]

    async def on_model_exception(self, ctx: AgentCallbackContext) -> None:
        exc = ctx.exception
        turn_extra(ctx)[_EXTRA_FAILED] = {
            "error_type": type(exc).__name__ if exc is not None else "unknown",
            "reason": str(exc)[:500] if exc is not None else "",
        }

    async def after_invoke(self, ctx: AgentCallbackContext) -> None:
        try:
            await self._finish_turn(ctx)
        finally:
            _end_turn(ctx)

    async def _finish_turn(self, ctx: AgentCallbackContext) -> None:
        extra = turn_extra(ctx)
        if extra.get(_EXTRA_EMITTED):
            return
        if _is_interrupted(ctx):
            return
        if _turn_cancelled():
            # 用户停止：跳过收尾核对、待办落盘与系统直发，也不补发终态帧。
            logger.info("[TurnFinalizerRail] turn cancelled, skip closing")
            return
        extra[_EXTRA_EMITTED] = True
        failed = extra.get(_EXTRA_FAILED)
        if failed is None and ctx.exception is not None:
            # 非模型错误（引擎不可恢复错误）同样以失败收尾。
            failed = {"error_type": type(ctx.exception).__name__, "reason": str(ctx.exception)[:500]}
        if failed is not None:
            await self._emit(ctx, self._failed_payload(ctx, failed))
            return

        rows = await self._load_rows(ctx)
        turn_rows = self._turn_rows(ctx, rows) if rows is not None else []
        # 同回合至多一次模型核对：待办判定与交付选择合并产出。
        writes = extra.get(_EXTRA_ATTACHMENT_WRITES)
        explicit = writes is not None and not _is_contract_governed()
        closing = await self._prepare_closing(ctx, turn_rows, collect_delivery=not explicit)
        # 交付兜底独立于待办读盘：读盘失败只是不发终态帧，已生成的文件照补。
        if explicit:
            delivered, failure = await self._close_named_attachments(ctx, writes)
            if _turn_cancelled() or _is_interrupted(ctx):
                return
            if failure:
                payload = self._failed_payload(ctx, {"error_type": "attachment_delivery_failed", "reason": failure})
                payload["unfinished_todo_ids"] = [
                    str(_todo_field(row, "id")) for row in turn_rows if _todo_status(row) in ("in_progress", "pending")
                ]
                await self._emit(ctx, payload)
                return
            delivery_source = "fallback" if delivered else "none"
        else:
            delivered, delivery_source = await self._close_delivery(ctx, closing)
        if rows is None:
            # 读盘失败：不编造判定，不发终态帧（fail-open，前端沿用现有收尾语义）。
            logger.warning(
                "[TurnFinalizerRail] todo rows unavailable, skip %s", TURN_COMPLETE_STREAM_TYPE
            )
            return
        payload = await self._todo_payload(ctx, turn_rows, closing)
        payload["delivery_source"] = delivery_source
        if delivered:
            payload["auto_delivered_artifacts"] = delivered
        await self._emit(ctx, payload)

    async def _prepare_closing(
        self, ctx: AgentCallbackContext, turn_rows: list[Any], *, collect_delivery: bool = True,
    ) -> _ClosingContext:
        """交付候选集 + 一次模型核对；两项都不需要时不调用模型。"""
        candidates = await self._delivery_candidates(ctx) if collect_delivery else []
        unfinished = [row for row in turn_rows if _todo_status(row) in ("in_progress", "pending")]
        if not unfinished and not candidates:
            return _ClosingContext(candidates=candidates, check=None)
        try:
            raw = await call_closing_check_model(
                ctx,
                _CLOSING_CHECK_SYSTEM_PROMPT,
                _closing_check_user_prompt(ctx, unfinished, candidates),
            )
        except Exception as exc:  # noqa: BLE001 - 核对失败只降级
            logger.warning("[TurnFinalizerRail] closing check failed: %s", exc)
            raw = None
        if raw is None:
            return _ClosingContext(
                candidates=candidates, check=None, check_error="模型核对不可用或超时"
            )
        check = parse_closing_check(raw, [str(_todo_field(row, "id")) for row in unfinished])
        if check is None:
            return _ClosingContext(
                candidates=candidates, check=None, check_error="模型核对输出无法解析"
            )
        return _ClosingContext(candidates=candidates, check=check)

    async def _close_named_attachments(
        self, ctx: AgentCallbackContext, writes: ExplicitAttachmentWrites,
    ) -> tuple[list[str], str]:
        sent: list[str] = []
        confirmed: set[str] = set()
        reason = "附件交付失败"

        async def authorize(paths: list[str], channel_id: str) -> bool:
            nonlocal reason
            if self._attachment_send_allowed is None or await self._attachment_send_allowed(ctx, paths, channel_id):
                return True
            reason = "附件发送未获授权"
            return False

        async def invoke(paths: list[str], channel_id: str) -> str:
            if _turn_cancelled() or _is_interrupted(ctx):
                return ""
            return await invoke_attachment_tool(ctx, paths, channel_id)

        try:
            allowed = ExplicitAttachmentWrites(writes.query, writes.workspace, required=writes.required)
            selected = writes.selected()
            for path in selected:
                allowed.add(path)
            eligible = [path for path in selected if path in allowed.paths]
            manager = getattr(getattr(ctx, "agent", None), "ability_manager", None)
            if not eligible:
                reason = "未找到唯一可读的工作区附件"
            elif manager is None or manager.get("send_file_to_user") is None:
                reason = "附件发送工具不可用"
            else:
                if _turn_cancelled() or _is_interrupted(ctx):
                    return [], ""
                delivery = await asyncio.wait_for(
                    send_files_directly(
                        eligible, session=ctx.session, conversation_only=True,
                        expected_request_id=writes.request_id, authorize=authorize, invoke=invoke,
                    ),
                    timeout=_ATTACHMENT_SEND_TIMEOUT_SECONDS,
                )
                sent = delivery.sent
                confirmed.update(delivery.confirmed)
                confirmed.update(sent)
        except AbortError:
            raise
        except TimeoutError:
            writes.unknown.update(writes.paths)
        except Exception as exc:  # noqa: BLE001 - fail the task if the tool cannot execute
            logger.warning("[TurnFinalizerRail] attachment send failed: %s", type(exc).__name__)
        missing = writes.required - {os.path.basename(path) for path in confirmed}
        if not missing:
            return sent, ""
        unknown = missing & {os.path.basename(path) for path in writes.unknown}
        errors = []
        if missing - unknown:
            errors.append(reason + "：" + "、".join(sorted(missing - unknown)))
        if unknown:
            errors.append("附件发送结果未确认：" + "、".join(sorted(unknown)))
        return sent, "。".join(errors)

    @staticmethod
    async def _delivery_candidates(ctx: AgentCallbackContext) -> list[str]:
        """交付候选集 = 本回合产物登记 − 推送回执；契约回合交付以契约为准，不取候选。"""
        artifacts: dict[str, TurnArtifact] = turn_extra(ctx).get(_EXTRA_ARTIFACTS) or {}
        if not artifacts or _is_contract_governed():
            return []
        paths = [
            artifact.path for artifact in artifacts.values()
            if not _is_process_artifact(artifact.path)
        ]
        if not paths:
            return []
        try:
            return await resolve_delivery_candidates(
                paths,
                session=getattr(ctx, "session", None),
            )
        except Exception as exc:  # noqa: BLE001 - 候选集算不出按无候选处理
            logger.warning("[TurnFinalizerRail] resolve delivery candidates failed: %s", exc)
            return []

    async def _close_delivery(
        self, ctx: AgentCallbackContext, closing: _ClosingContext
    ) -> tuple[list[str], str]:
        """交付选择（S3 契约 §5.4 / J9 + J10）：返回 (系统补发的路径, delivery_source)。

        模型核对成功时以其 ``deliver`` 为准：与候选集取交集（越界路径丢弃）后直发，
        记 ``model``；模型给出的空清单同样是结论，不再兜底。模型核对失败才走保守
        兜底：只补发 Office / PDF / 压缩包，且路径在本轮正文出现过（``fallback``）。
        失败回合在调用前已返回，不补发。

        正文只剩标点/空白（如模型异常只输出「:」）时，核对模型看不到可读依据，
        其空清单不可信：改按用户请求类型匹配唯一 Office / PDF 产物兜底。
        """
        candidates = closing.candidates
        if not candidates:
            return [], "none"
        body_text = turn_extra(ctx).get(_EXTRA_BODY_TEXT, "")
        body_invalid = not _has_semantic_text(body_text)
        source = "model"
        if closing.check is not None:
            candidate_set = set(candidates)
            selected = list(dict.fromkeys(
                path for path, _ in closing.check.deliver if path in candidate_set
            ))
            if not selected and body_invalid:
                source = "fallback"
                selected = _typed_fallback_delivery(candidates, _user_query_text(ctx))
        else:
            source = "fallback"
            selected = _fallback_delivery(candidates, body_text)
            if not selected and body_invalid:
                selected = _typed_fallback_delivery(candidates, _user_query_text(ctx))
        if not selected:
            return [], "none"
        try:
            delivery = await send_files_directly(selected, session=getattr(ctx, "session", None))
        except Exception as exc:  # noqa: BLE001 - 交付兜底不得让回合收尾失败
            logger.warning("[TurnFinalizerRail] direct delivery failed: %s", exc)
            return [], "none"
        if delivery.sent:
            logger.info(
                "[TurnFinalizerRail] direct delivery source=%s sent=%s", source, delivery.sent
            )
        else:
            logger.warning(
                "[TurnFinalizerRail] direct delivery sent nothing source=%s selected=%s detail=%s",
                source,
                selected,
                delivery.detail,
            )
        return delivery.sent, source if delivery.sent else "none"

    # -- payload -----------------------------------------------------------------

    async def _load_rows(self, ctx: AgentCallbackContext) -> list[Any] | None:
        loader = self._todo_loader
        if loader is None:
            return None
        try:
            return await loader.load(ctx)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[TurnFinalizerRail] load todo rows failed: %s", exc)
            return None

    @staticmethod
    def _turn_rows(ctx: AgentCallbackContext, rows: list[Any]) -> list[Any]:
        """Rows of「本回合待办集合」: resume snapshot ∪ touched this turn."""
        extra = turn_extra(ctx)
        wanted: set[str] = set(extra.get(_EXTRA_OPEN_IDS) or set())
        wanted.update(extra.get(_EXTRA_TOUCHED_IDS) or set())
        rows_in_turn: list[Any] = []
        for row in rows:
            if is_persistent_todo(row):
                continue
            if str(_todo_field(row, "id")) in wanted:
                rows_in_turn.append(row)
        return rows_in_turn

    @staticmethod
    def _request_id(ctx: AgentCallbackContext) -> str:
        request = get_turn_request(ctx)
        request_id = request.get("request_id") if request else None
        return str(request_id) if request_id else uuid.uuid4().hex

    def _base_payload(self, ctx: AgentCallbackContext) -> dict[str, Any]:
        return {
            "request_id": self._request_id(ctx),
            "timestamp": time.time(),
            # 条款 D（系统直发）：未触发补发时为 none，收尾时按实际来源覆盖。
            "delivery_source": "none",
        }

    def _failed_payload(self, ctx: AgentCallbackContext, failed: dict[str, str]) -> dict[str, Any]:
        payload = self._base_payload(ctx)
        payload.update(
            {
                "outcome": "failed",
                "unfinished_todo_ids": [],
                "error_type": failed.get("error_type") or "unknown",
                "reason": failed.get("reason") or "",
                "todo_summary": _summary([]),
                "todo_verdicts": [],
            }
        )
        return payload

    async def _todo_payload(
        self, ctx: AgentCallbackContext, turn_rows: list[Any], closing: _ClosingContext
    ) -> dict[str, Any]:
        """回合终态判定（S3 契约 §5.2 步骤 2c）：模型核对 → 证据判定 → unconfirmed。

        模型 / 证据判 completed 的项先经修改引擎落盘；被完成检查拒绝的改记
        unconfirmed（理由带剩余工作）。``todo_summary`` 按落盘后的状态统计。
        """
        payload = self._base_payload(ctx)
        extra = turn_extra(ctx)
        artifacts: dict[str, TurnArtifact] = extra.get(_EXTRA_ARTIFACTS) or {}
        trace: list[dict[str, Any]] = extra.get(_EXTRA_TOOL_TRACE) or []
        in_progress_at: dict[str, int] = extra.get(_EXTRA_IN_PROGRESS_AT) or {}
        model_verdicts = closing.check.verdicts if closing.check is not None else {}
        unfinished_rows = [
            row for row in turn_rows if _todo_status(row) in ("in_progress", "pending")
        ]
        # todo_id -> (verdict, source, reason)
        judged: dict[str, tuple[str, str, str]] = {}
        to_write: list[str] = []
        for row in unfinished_rows:
            todo_id = str(_todo_field(row, "id"))
            model_verdict = model_verdicts.get(todo_id)
            if model_verdict is not None and model_verdict[0] == "completed":
                judged[todo_id] = ("completed", "model", model_verdict[1])
                to_write.append(todo_id)
                continue
            if model_verdict is not None:
                # 模型明确判未完成时保留其结论；证据只兜底「模型失败/未覆盖」。
                judged[todo_id] = ("unconfirmed", "model", model_verdict[1])
                continue
            reason = _evidence_reason(row, unfinished_rows, trace, artifacts, in_progress_at)
            if reason:
                judged[todo_id] = ("completed", "evidence", reason)
                to_write.append(todo_id)
                continue
            judged[todo_id] = (
                "unconfirmed",
                "evidence",
                f"{closing.check_error or '模型核对未覆盖该待办'}，证据判定未命中",
            )
        rejected = await self._complete_todos(ctx, to_write)

        unfinished: list[str] = []
        verdicts: list[dict[str, str]] = []
        summary_rows: list[Any] = []
        for row in turn_rows:
            todo_id = str(_todo_field(row, "id"))
            status = _todo_status(row)
            if status == "completed":
                verdict, source, reason = "completed", "model", "模型已打卡 completed"
                summary_rows.append(row)
            elif status == "cancelled":
                # 已宣告终局，计入 summary；verdict 枚举无对应值，不记 verdict。
                summary_rows.append(row)
                continue
            else:
                verdict, source, reason = judged[todo_id]
                if verdict == "completed" and todo_id in rejected:
                    verdict, reason = "unconfirmed", rejected[todo_id]
                if verdict != "completed":
                    unfinished.append(todo_id)
                    summary_rows.append(row)
                else:
                    summary_rows.append(SimpleNamespace(status="completed"))
            verdicts.append({"todo_id": todo_id, "verdict": verdict, "source": source, "reason": reason})
        if not turn_rows:
            outcome = "no_todos"
        elif unfinished:
            outcome = "closed_unconfirmed"
        else:
            outcome = "completed"
        payload.update(
            {
                "outcome": outcome,
                "unfinished_todo_ids": unfinished,
                "todo_summary": _summary(summary_rows),
                "todo_verdicts": verdicts,
            }
        )
        return payload

    async def _complete_todos(self, ctx: AgentCallbackContext, todo_ids: list[str]) -> dict[str, str]:
        """模型 / 证据判 completed 的项经修改引擎落盘；返回被拒绝的 id → 理由。"""
        if not todo_ids:
            return {}
        completer = self._todo_completer
        if completer is None:
            return {todo_id: "修改引擎未接入，判定结果未落盘" for todo_id in todo_ids}
        try:
            result = await completer.complete(ctx, list(todo_ids))
        except Exception as exc:  # noqa: BLE001 - 完成检查拒绝 / 落盘失败均改记 unconfirmed
            logger.info("[TurnFinalizerRail] closing completion rejected ids=%s: %s", todo_ids, exc)
            return {todo_id: _incomplete_reason(exc) for todo_id in todo_ids}
        await self._publish_todo_updated(ctx, result)
        return {}

    @staticmethod
    async def _publish_todo_updated(ctx: AgentCallbackContext, result: Any) -> None:
        """不经工具调用流程的写入不会触发流式 rail 的 todo.updated，这里用修改引擎
        回执里的已提交快照补发，同步前端清单。"""
        session = ctx.session
        if session is None:
            return
        try:
            from openjiuwen.harness.tools.todo_store import snapshot_from_result

            from jiuwenswarm.common.todo_snapshot import project_todo_snapshot

            snapshot = snapshot_from_result(result)
            if snapshot is None:
                return
            rows = project_todo_snapshot(snapshot)
            payload: dict[str, Any] = {"todos": rows}
            meta = getattr(rows, "todo_meta", None)
            if meta is not None:
                payload["todo_meta"] = meta
            await session.write_stream(OutputSchema(type="todo.updated", index=0, payload=payload))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[TurnFinalizerRail] publish todo.updated failed: %s", exc)

    async def _emit(self, ctx: AgentCallbackContext, payload: dict[str, Any]) -> None:
        session = ctx.session
        if session is None:
            return
        try:
            await session.write_stream(
                OutputSchema(type=TURN_COMPLETE_STREAM_TYPE, index=0, payload=payload)
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[TurnFinalizerRail] write %s failed: %s", TURN_COMPLETE_STREAM_TYPE, exc)
