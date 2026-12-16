# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""企业版 preferred_language：AS 每请求 memo + Gateway DB 点查。

个人版不走本模块的 DB 路径，仍读 ``get_config()["preferred_language"]``。
"""

from __future__ import annotations

import contextvars
import logging
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from typing import Any, AsyncIterator, Iterator

logger = logging.getLogger(__name__)

DEFAULT_USER_ID = "__default__"

_USER_ID_CV: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "preferred_language_user_id", default=None
)
_MEMO_CV: contextvars.ContextVar[dict[str, str] | None] = contextvars.ContextVar(
    "preferred_language_memo", default=None
)
# 配置偏好语言：与回合语言分开保存。系统类回合（cron / heartbeat /
# 跨会话）没有用户原文，信封语言必须跟偏好而不是本轮 query 检测值。
_PREFERENCE_CV: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "preferred_language_preference", default=None
)
# 会话级语言：首轮确定后整个会话沿用（团队实例按它建队）。
_SESSION_LANGUAGE_CV: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "preferred_language_session", default=None
)


def _normalize(raw: object) -> str | None:
    from jiuwenswarm.common.i18n import try_normalize_preferred_language

    return try_normalize_preferred_language(raw)


def _yaml_or_en() -> str:
    try:
        from jiuwenswarm.common.config import get_config

        lang = _normalize((get_config() or {}).get("preferred_language"))
        if lang:
            return lang
    except Exception:  # noqa: BLE001
        logger.debug("read yaml preferred_language failed", exc_info=True)
    return "en"


async def _db_get_language(user_id: str) -> str | None:
    from jiuwenswarm.enterprise.config.effective import db_queries

    rows = await db_queries.list_records(
        "user_preference",
        filters={"user_id": user_id},
    )
    if not rows:
        return None
    return _normalize(rows[0].get("preferred_language"))


async def resolve_preferred_language_async(user_id: str | None) -> str:
    """用户行 → ``__default__`` → yaml → ``en``（直查 GDB，可写当前请求 memo）。

    若调用方尚未 ``bind_preferred_language``，本函数会创建一次性本地 memo，
    并在返回前 ``reset``，避免常驻 worker / 复用 Task 上 ContextVar 脏缓存。
    已在 bind 作用域内时，继续写入外层 memo，由 bind 的 ``finally`` 清理。
    """
    from jiuwenswarm.enterprise.edition import is_enterprise

    if not is_enterprise():
        return _yaml_or_en()

    memo = _MEMO_CV.get()
    owned_token = None
    if memo is None:
        memo = {}
        owned_token = _MEMO_CV.set(memo)

    try:
        uid = str(user_id or "").strip()
        if uid and uid != DEFAULT_USER_ID:
            if uid in memo:
                return memo[uid]
            try:
                lang = await _db_get_language(uid)
            except Exception:  # noqa: BLE001
                logger.exception("preferred_language db get failed user_id=%s", uid)
                lang = None
            if lang:
                memo[uid] = lang
                return lang

        if DEFAULT_USER_ID in memo:
            resolved = memo[DEFAULT_USER_ID]
            if uid:
                memo[uid] = resolved
            return resolved
        try:
            default_lang = await _db_get_language(DEFAULT_USER_ID)
        except Exception:  # noqa: BLE001
            logger.exception(
                "preferred_language db get failed user_id=%s", DEFAULT_USER_ID
            )
            default_lang = None
        if default_lang:
            memo[DEFAULT_USER_ID] = default_lang
            if uid:
                memo[uid] = default_lang
            return default_lang

        resolved = _yaml_or_en()
        if uid:
            memo[uid] = resolved
        return resolved
    finally:
        if owned_token is not None:
            _MEMO_CV.reset(owned_token)


def resolve_preferred_language() -> str:
    """同步读取：优先本请求 memo；未绑定企业 memo 时回退 yaml → ``en``。

    企业态应在请求入口 ``bind_preferred_language`` 预取后再调用本函数，
    避免同轮多次 ``_resolve_*_language`` 重复打库。

    个人版不读 memo、直接以 yaml 为准（保持既有分叉）：个人版没有用户级
    偏好，语言由配置文件决定。
    """
    from jiuwenswarm.enterprise.edition import is_enterprise

    if not is_enterprise():
        return _yaml_or_en()

    memo = _MEMO_CV.get()
    uid = str(_USER_ID_CV.get() or "").strip()
    if memo is not None:
        if uid and uid in memo:
            return memo[uid]
        if DEFAULT_USER_ID in memo:
            return memo[DEFAULT_USER_ID]
    return _yaml_or_en()


def current_preferred_language_user_id() -> str | None:
    raw = _USER_ID_CV.get()
    text = str(raw or "").strip()
    return text or None


def configured_preferred_language() -> str:
    """配置偏好语言（不受回合语言覆盖影响）。

    供系统类回合（cron / heartbeat / 跨会话）构造信封语言使用：这类回合
    没有用户原文，语言应跟用户偏好而不是本轮 query 检测结果。
    """
    return _PREFERENCE_CV.get() or resolve_preferred_language()


def resolve_team_notice_language(request: Any | None = None) -> str:
    """Language for user-facing team quota notices (not turn/session copy).

    Prefers ``params.ui_language`` from the user-facing Web chat.send, then
    ``configured_preferred_language`` (settings preference). Does not read the
    turn memo overwritten by query detection / session lock.
    """
    from jiuwenswarm.common.i18n import try_normalize_preferred_language

    params = getattr(request, "params", None) if request is not None else None
    if isinstance(params, dict):
        ui_language = try_normalize_preferred_language(params.get("ui_language"))
        if ui_language is not None:
            return ui_language
    return configured_preferred_language()


def session_turn_language() -> str | None:
    """本会话首轮确定的语言（会话级属性），未绑定返回 ``None``。

    团队实例按它建队：rails / 工具描述 / persona 在建队时固化，若每轮
    跟着 query 变会让同一轮里新旧文案混排，所以团队语言必须是会话级。
    """
    return _SESSION_LANGUAGE_CV.get()


def resolve_runtime_language() -> str:
    """Harness ``cn`` / ``en`` for model-visible copy on this turn.

    Session language wins once locked; otherwise the preference chain (not the
    interface language). Unrecognized values become ``en``.
    """
    from jiuwenswarm.common.i18n import to_runtime_language

    mapped = to_runtime_language(
        session_turn_language() or configured_preferred_language()
    )
    return mapped or "en"


@dataclass(frozen=True)
class TurnLanguage:
    """One turn's reply-language decision.

    ``language`` feeds the lead-in, catalog lookups and the request memo.
    ``session`` is the team/framework lock and is the only value that may be
    bound into the session ContextVar. ``envelope`` constrains the model's
    final reply (``auto``, ``zh`` or ``en``). ``source`` is for logs and tests.
    """

    language: str
    session: str
    envelope: str
    source: str


def try_normalize_response_language(raw: object) -> str | None:
    """Map a client reply-language token to ``auto``, ``zh`` or ``en``.

    Empty and unrecognized values are unspecified (``None``), not a concrete
    language. Do not pass ``auto`` to ``try_normalize_preferred_language``:
    that helper collapses it to ``None``.
    """
    text = str(raw or "").strip().lower()
    if text == "auto":
        return "auto"
    from jiuwenswarm.common.i18n import try_normalize_preferred_language

    return try_normalize_preferred_language(text)


def _request_params(request: Any) -> dict[str, Any]:
    params = getattr(request, "params", None)
    return params if isinstance(params, dict) else {}


def _request_content(params: dict[str, Any]) -> str:
    from jiuwenswarm.common.i18n import strip_turn_protocol_blocks

    content = (
        params.get("content")
        or params.get("query")
        or params.get("message")
        or ""
    )
    if isinstance(content, str):
        return strip_turn_protocol_blocks(content)
    return ""


def resolve_turn_language_state(
    request: Any,
    preferred_lang: str,
    *,
    session_language: str | None = None,
) -> TurnLanguage:
    """唯一回复语言决议。

    显式 ``zh`` / ``en`` 只写入 ``envelope``（最终回复）；已有会话锁时
    ``language`` 与 ``session`` 保持原锁，中途改语言不重建团队、不混排
    lead-in / catalog。省略和显式 ``auto`` 在已有会话锁时保持 lead-in 与
    会话锁，信封为 ``auto``。信封为 ``auto`` 时，最终回复跟本轮指令语言；
    没有会话锁时的检测输入是指令段，对象材料不参与这次检测。
    界面语言不参与。
    """
    from jiuwenswarm.common.i18n import (
        detect_query_language,
        instruction_span_for_detection,
    )

    params = _request_params(request)
    requested = try_normalize_response_language(
        params.get("preferred_response_language")
    )
    locked = _normalize(session_language)

    if requested in {"zh", "en"}:
        return TurnLanguage(
            language=locked or requested,
            session=locked or requested,
            envelope=requested,
            source=f"explicit_{requested}",
        )

    if locked:
        return TurnLanguage(
            language=locked,
            session=locked,
            envelope="auto",
            source="session" if requested is None else "explicit_auto",
        )

    detected = detect_query_language(
        instruction_span_for_detection(_request_content(params))
    )
    language = detected or preferred_lang
    if requested == "auto":
        source = "explicit_auto"
    elif detected:
        source = "detected"
    else:
        source = "preference"
    return TurnLanguage(
        language=language,
        session=language,
        envelope="auto",
        source=source,
    )


@asynccontextmanager
async def bind_preferred_language(request: Any) -> AsyncIterator[str]:
    """绑定本请求 user_id，并预取偏好语言。

    企业版建立 memo 作用域供同轮多次读取；个人版沿用既有分叉，不建 memo，
    语言直接取 yaml。
    """
    from jiuwenswarm.enterprise.edition import is_enterprise

    if not is_enterprise():
        yield _yaml_or_en()
        return

    from jiuwenswarm.enterprise.tenant.tenant_identity import extract_triple

    _group_id, _bot_id, user_id = extract_triple(request)
    memo: dict[str, str] = {}
    token_user = _USER_ID_CV.set(user_id)
    token_memo = _MEMO_CV.set(memo)
    try:
        lang = await resolve_preferred_language_async(user_id)
        token_pref = _PREFERENCE_CV.set(lang)
        try:
            yield lang
        finally:
            _PREFERENCE_CV.reset(token_pref)
    finally:
        _USER_ID_CV.reset(token_user)
        _MEMO_CV.reset(token_memo)


@contextmanager
def bind_preferred_language_memo(
    *,
    user_id: str | None,
    language: str,
    session_language: str | None = None,
    preference_language: str | None = None,
) -> Iterator[None]:
    """Inject an already-resolved language for tests and request-entry binds.

    ``session_language``: session lock for team bootstrap. Omit (``None``) when
    unlocked; never substitute the configured preference, or a preference-only
    bind is mistaken for a first-turn lock.

    ``preference_language``: optional configured preference written to
    ``_PREFERENCE_CV`` when normalized to ``zh``/``en``. Required on streaming
    / resume entry points that reset the outer ``bind_preferred_language``
    preference ContextVar before ``yield``. Synchronous ``process_message`` /
    ``execute_message`` keep that outer bind for the whole call and must not
    pass this parameter.
    """
    uid = str(user_id or "").strip()
    lang = _normalize(language) or "en"
    session_lang = _normalize(session_language)
    preference = _normalize(preference_language)
    memo = {DEFAULT_USER_ID: lang}
    if uid:
        memo[uid] = lang
    token_user = _USER_ID_CV.set(uid or None)
    token_memo = _MEMO_CV.set(memo)
    token_session = _SESSION_LANGUAGE_CV.set(session_lang)
    token_pref = _PREFERENCE_CV.set(preference) if preference is not None else None
    try:
        yield
    finally:
        if token_pref is not None:
            _PREFERENCE_CV.reset(token_pref)
        _SESSION_LANGUAGE_CV.reset(token_session)
        _USER_ID_CV.reset(token_user)
        _MEMO_CV.reset(token_memo)


from jiuwenswarm.common.i18n import register_runtime_language_provider

register_runtime_language_provider(resolve_runtime_language)


__all__ = (
    "DEFAULT_USER_ID",
    "bind_preferred_language",
    "bind_preferred_language_memo",
    "configured_preferred_language",
    "current_preferred_language_user_id",
    "TurnLanguage",
    "resolve_preferred_language",
    "resolve_preferred_language_async",
    "resolve_runtime_language",
    "resolve_team_notice_language",
    "resolve_turn_language_state",
    "session_turn_language",
    "try_normalize_response_language",
)
