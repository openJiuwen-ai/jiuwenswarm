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
# 外层 bind_preferred_language 在请求语言上下文建成之前预取的界面语言。
# 上下文对象里的 preference_language 优先；这里只覆盖「还没 bind_turn_language」
# 的窗口，以及 memo 未显式传入界面语言时的继承。
_PREFERENCE_CV: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "preferred_language_preference", default=None
)
_LANGUAGE_CONTEXT_CV: contextvars.ContextVar["RequestLanguageContext | None"] = (
    contextvars.ContextVar("request_language_context", default=None)
)
# Request / adapter mode facts for model runtime language. Unbound means the
# provider falls back to edition defaults instead of the turn / session lock.
_RUNTIME_MODE_CV: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "runtime_language_mode", default=None
)
_RUNTIME_SUB_MODE_CV: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "runtime_language_sub_mode", default=None
)


def _normalize(raw: object) -> str | None:
    from jiuwenswarm.common.i18n import try_normalize_preferred_language

    return try_normalize_preferred_language(raw)


def _yaml_or_en() -> str:
    try:
        from jiuwenswarm.common.config import configured_language

        lang = _normalize(configured_language())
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


def resolve_preferred_language(
    *, config: dict[str, Any] | None = None, use_request_memo: bool = False,
) -> str:
    """同步读取：优先本请求 memo；未绑定企业 memo 时回退 yaml → ``en``。

    企业态应在请求入口 ``bind_preferred_language`` 预取后再调用本函数，
    避免同轮多次 ``_resolve_*_language`` 重复打库。

    个人版不读 memo、直接以 yaml 为准（保持既有分叉）：个人版没有用户级
    偏好，语言由配置文件决定。
    """
    from jiuwenswarm.enterprise.edition import is_enterprise

    if use_request_memo or is_enterprise():
        memo = _MEMO_CV.get()
        uid = str(_USER_ID_CV.get() or "").strip()
        if memo is not None:
            if uid and uid in memo:
                return memo[uid]
            if DEFAULT_USER_ID in memo:
                return memo[DEFAULT_USER_ID]
    if config is not None:
        return _normalize(config.get("preferred_language")) or "en"
    return _yaml_or_en()


def current_preferred_language_user_id() -> str | None:
    raw = _USER_ID_CV.get()
    text = str(raw or "").strip()
    return text or None


def _language_context() -> RequestLanguageContext | None:
    return _LANGUAGE_CONTEXT_CV.get()


def configured_preferred_language() -> str:
    """界面语言。不受本轮框架语覆盖。

    请求语言上下文里有界面语言时用它；否则用外层预取；都没有则回落
    ``resolve_preferred_language``。检测不出语言时，决议函数把它当作
    最后的兜底。
    """
    ctx = _language_context()
    if ctx is not None and ctx.preference_language:
        return ctx.preference_language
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
    """本轮框架语：团队锁优先，否则本轮决议结果。未绑定返回 ``None``。

    团队实例按锁建队。非团队没有锁，调用方拿到的是本轮框架语，不会读
    metadata 里的旧 ``session_language``。
    """
    ctx = _language_context()
    if ctx is None:
        return None
    return ctx.session_lock or ctx.turn_language or None


def persistable_session_language() -> str | None:
    """可落盘的团队锁。非团队和未绑定都是 ``None``。"""
    ctx = _language_context()
    if ctx is None:
        return None
    return ctx.session_lock


def current_turn_language() -> str | None:
    """请求语言上下文里的本轮框架语。未绑定返回 ``None``。"""
    ctx = _language_context()
    if ctx is None:
        return None
    return ctx.turn_language or None


def current_model_response_language() -> str:
    """模型语言偏好。没有请求语言上下文时为 ``auto``。"""
    ctx = _language_context()
    if ctx is None or not ctx.model_response_language:
        return "auto"
    return ctx.model_response_language


def current_runtime_mode() -> str | None:
    """Canonical or raw mode bound for this request. Unbound returns ``None``."""
    raw = _RUNTIME_MODE_CV.get()
    text = str(raw or "").strip()
    return text or None


def current_runtime_sub_mode() -> str | None:
    """Sub-mode bound for this request. Unbound returns ``None``."""
    raw = _RUNTIME_SUB_MODE_CV.get()
    text = str(raw or "").strip()
    return text or None


@contextmanager
def bind_runtime_mode(
    *,
    mode: str | None,
    sub_mode: str | None = None,
) -> Iterator[None]:
    """Bind the request mode used by model runtime language resolution."""
    token_mode = _RUNTIME_MODE_CV.set(str(mode).strip() if mode else None)
    token_sub = _RUNTIME_SUB_MODE_CV.set(str(sub_mode).strip() if sub_mode else None)
    try:
        yield
    finally:
        _RUNTIME_SUB_MODE_CV.reset(token_sub)
        _RUNTIME_MODE_CV.reset(token_mode)


def bind_runtime_mode_from_request(request: Any) -> Iterator[None]:
    """Bind mode facts from ``request.params`` for the current turn."""
    params = _request_params(request)
    mode = params.get("mode")
    sub_mode = params.get("sub_mode")
    return bind_runtime_mode(
        mode=str(mode).strip() if mode else None,
        sub_mode=str(sub_mode).strip() if sub_mode else None,
    )


def configured_work_runtime_language(config: dict[str, Any] | None = None) -> str:
    """Harness ``cn`` / ``en`` from ``work_runtime_language``. Missing / illegal → ``en``."""
    raw = None
    if isinstance(config, dict):
        raw = config.get("work_runtime_language")
    if raw is None:
        try:
            from jiuwenswarm.common.config import get_config

            raw = (get_config() or {}).get("work_runtime_language")
        except Exception:  # noqa: BLE001
            logger.debug("read work_runtime_language failed", exc_info=True)
            raw = None
    language = str(raw or "").strip().lower()
    return "cn" if language in {"zh", "cn"} else "en"


def _is_auto_harness_mode(mode: str | None, sub_mode: str | None) -> bool:
    mode_text = str(mode or "").strip().lower()
    sub_text = str(sub_mode or "").strip().lower()
    return mode_text == "auto_harness" or sub_text == "auto_harness"


def uses_work_runtime_language(
    *,
    mode: str | None,
    sub_mode: str | None = None,
    enterprise: bool | None = None,
    code_agent: bool = False,
) -> bool:
    """Whether this mode reads ``work_runtime_language`` for model-visible copy.

    Personal: ``agent.work.*`` and not ``auto_harness``.
    Enterprise: ``agent.work.*`` or ``team.work.*``, and not ``auto_harness``.
    """
    if code_agent or _is_auto_harness_mode(mode, sub_mode):
        return False
    from agent_gateway.common.mode_matrix import (
        NEW_AGENT_WORK_NORMAL,
        NEW_AGENT_WORK_PLAN,
        NEW_TEAM_WORK_NORMAL,
        NEW_TEAM_WORK_PLAN,
        deprecate_mode,
        is_code_profile_mode,
    )
    from jiuwenswarm.enterprise.edition import is_enterprise

    canonical = deprecate_mode(mode or "")
    if is_code_profile_mode(canonical):
        return False
    if enterprise is None:
        enterprise = is_enterprise()
    if canonical in {NEW_AGENT_WORK_NORMAL, NEW_AGENT_WORK_PLAN}:
        return True
    return bool(
        enterprise and canonical in {NEW_TEAM_WORK_NORMAL, NEW_TEAM_WORK_PLAN}
    )


def resolve_turn_runtime_language() -> str:
    """Harness ``cn`` / ``en`` for user-visible copy that still follows the turn lock.

    Session lock wins once present; otherwise the preference chain. This is the
    previous ``resolve_runtime_language`` contract.
    """
    from jiuwenswarm.common.i18n import to_runtime_language

    mapped = to_runtime_language(
        session_turn_language() or configured_preferred_language()
    )
    return mapped or "en"


def resolve_runtime_language() -> str:
    """Harness ``cn`` / ``en`` for model-visible copy on this turn.

    Personal Work and enterprise Work (including enterprise team Work) read
    ``work_runtime_language``. Code stays ``en``. Personal team and
    ``auto_harness`` read the configured preference. Turn / session lock does
    not select this language.
    """
    from agent_gateway.common.mode_matrix import deprecate_mode, is_code_profile_mode
    from jiuwenswarm.common.i18n import to_runtime_language
    from jiuwenswarm.enterprise.edition import is_enterprise

    mode = current_runtime_mode()
    sub_mode = current_runtime_sub_mode()
    enterprise = is_enterprise()
    if mode:
        canonical = deprecate_mode(mode)
        if is_code_profile_mode(canonical):
            return "en"
        if uses_work_runtime_language(
            mode=canonical, sub_mode=sub_mode, enterprise=enterprise,
        ):
            return configured_work_runtime_language()
        mapped = to_runtime_language(configured_preferred_language())
        return mapped or "en"
    if enterprise:
        return configured_work_runtime_language()
    mapped = to_runtime_language(configured_preferred_language())
    return mapped or "en"


@dataclass(frozen=True)
class RequestLanguageContext:
    """本请求内的语言事实。入口产生，请求结束清理。

    ``turn_language`` 是本轮框架语。``session_lock`` 是可落盘的团队锁，
    非团队为 ``None``。``preference_language`` 是界面语言。
    ``model_response_language`` 是模型语言偏好。
    """

    turn_language: str
    session_lock: str | None
    preference_language: str | None
    model_response_language: str


@dataclass(frozen=True)
class TurnLanguage:
    """One turn's reply-language decision.

    ``language`` feeds the lead-in, catalog lookups and the request memo.
    ``session`` is the persistable team lock, or ``None`` outside a team
    session and on answer turns that must not mint a lock. ``envelope``
    constrains the model's final reply (``auto``, ``zh`` or ``en``).
    ``source`` is for logs and tests.
    """

    language: str
    session: str | None
    envelope: str
    source: str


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


def _model_response_token(raw: object) -> str:
    text = str(raw or "").strip().lower()
    if text in {"auto", "zh", "en"}:
        return text
    return "auto"


def _team_session_lock(
    locked: str | None,
    candidate: str,
    *,
    team_session: bool,
    detect: bool,
) -> str | None:
    """Return the lock to persist. Answer turns (``detect=False``) never mint one."""
    if not team_session:
        return None
    if locked:
        return locked
    if not detect:
        return None
    return candidate


def resolve_turn_language_state(
    request: Any,
    preferred_lang: str,
    *,
    team_session: bool,
    session_language: str | None = None,
    model_response_language: str | None = None,
    detect: bool = True,
) -> TurnLanguage:
    """唯一回复语言决议。

    ``team_session`` 没有默认值：漏传即 ``TypeError``。这是有意的不兼容
    变更，避免调用方悄悄把非团队当成团队锁。

    路径是四步：模型语言偏好为 ``zh`` / ``en``；否则已有团队锁；否则检测；
    检测不出用 ``preferred_lang``（界面语言）。非团队的 ``session`` 恒为
    ``None``，已有 metadata 锁不参与。模型语言偏好为 ``zh`` / ``en`` 时写进
    信封；已有团队锁时框架语仍保持该锁。``detect=False`` 用于作答轮：不检测
    卡片正文，也不新建团队锁。

    ``model_response_language`` 为 ``None`` 时从请求语言上下文读取。第一次
    决议发生在上下文绑定之前，调用方必须把入口读到的值传进来。
    """
    from jiuwenswarm.common.i18n import (
        detect_query_language,
        instruction_span_for_detection,
    )

    params = _request_params(request)
    locked = _normalize(session_language) if team_session else None
    if model_response_language is None:
        pref = current_model_response_language()
    else:
        pref = _model_response_token(model_response_language)

    if pref in {"zh", "en"}:
        return TurnLanguage(
            language=locked or pref,
            session=_team_session_lock(
                locked, pref, team_session=team_session, detect=detect,
            ),
            envelope=pref,
            source=f"pref_{pref}",
        )

    if locked:
        return TurnLanguage(
            language=locked,
            session=locked,
            envelope="auto",
            source="session",
        )

    detected = None
    if detect:
        detected = detect_query_language(
            instruction_span_for_detection(_request_content(params))
        )
    language = detected or _normalize(preferred_lang) or "en"
    return TurnLanguage(
        language=language,
        session=_team_session_lock(
            None, language, team_session=team_session, detect=detect,
        ),
        envelope="auto",
        source="detected" if detected else "preference",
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
def bind_turn_language(
    *,
    user_id: str | None,
    context: RequestLanguageContext,
) -> Iterator[None]:
    """Bind one request's language facts. Reset all three tokens on exit.

    The memo cache still stores the turn language so ``resolve_preferred_language``
    keeps its existing meaning inside a turn. Interface language stays on
    ``context.preference_language``.
    """
    uid = str(user_id or "").strip()
    lang = _normalize(context.turn_language) or "en"
    memo = {DEFAULT_USER_ID: lang}
    if uid:
        memo[uid] = lang
    token_user = _USER_ID_CV.set(uid or None)
    token_memo = _MEMO_CV.set(memo)
    token_ctx = _LANGUAGE_CONTEXT_CV.set(context)
    try:
        yield
    finally:
        _LANGUAGE_CONTEXT_CV.reset(token_ctx)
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
    """Inject an already-resolved language for tests and direct callers.

    Signature is unchanged. Production entries use ``bind_turn_language``.
    ``session_language`` is the team lock; omit it when there is no lock.
    ``preference_language`` is the interface language. When omitted, the
    outer ``bind_preferred_language`` prefetch is inherited.
    """
    lang = _normalize(language) or "en"
    if preference_language is None:
        preference = _normalize(_PREFERENCE_CV.get())
    else:
        preference = _normalize(preference_language)
    context = RequestLanguageContext(
        turn_language=lang,
        session_lock=_normalize(session_language),
        preference_language=preference,
        model_response_language="auto",
    )
    with bind_turn_language(user_id=user_id, context=context):
        yield


async def _db_get_model_response_language(user_id: str) -> str | None:
    from jiuwenswarm.enterprise.config.effective import db_queries

    rows = await db_queries.list_records(
        "model_response_language_preference",
        filters={"user_id": user_id},
    )
    if not rows:
        return None
    raw = rows[0].get("model_response_language")
    token = str(raw or "").strip().lower()
    if token in {"auto", "zh", "en"}:
        return token
    logger.warning(
        "invalid model_response_language user_id=%s value=%r", user_id, raw,
    )
    return None


async def resolve_model_response_language_async(user_id: str | None) -> str:
    """用户行 → ``__default__`` → ``auto``。个人版不读库，直接 ``auto``。

    行存在但值非法视同无行。任一步读库失败按 ``auto``，不阻断会话。
    """
    from jiuwenswarm.enterprise.edition import is_enterprise

    if not is_enterprise():
        return "auto"
    try:
        uid = str(user_id or "").strip()
        if uid and uid != DEFAULT_USER_ID:
            value = await _db_get_model_response_language(uid)
            if value:
                return value
        value = await _db_get_model_response_language(DEFAULT_USER_ID)
        if value:
            return value
    except Exception:  # noqa: BLE001
        logger.exception(
            "model_response_language db get failed user_id=%s", user_id,
        )
        return "auto"
    return "auto"


from jiuwenswarm.common.i18n import (
    register_runtime_language_provider,
    register_turn_language_provider,
    register_ui_language_provider,
)

register_runtime_language_provider(resolve_runtime_language)
register_turn_language_provider(resolve_turn_runtime_language)
register_ui_language_provider(configured_preferred_language)


__all__ = (
    "DEFAULT_USER_ID",
    "RequestLanguageContext",
    "bind_preferred_language",
    "bind_preferred_language_memo",
    "bind_runtime_mode",
    "bind_runtime_mode_from_request",
    "bind_turn_language",
    "configured_preferred_language",
    "configured_work_runtime_language",
    "current_model_response_language",
    "current_preferred_language_user_id",
    "current_runtime_mode",
    "current_runtime_sub_mode",
    "current_turn_language",
    "persistable_session_language",
    "TurnLanguage",
    "resolve_model_response_language_async",
    "resolve_preferred_language",
    "resolve_preferred_language_async",
    "resolve_runtime_language",
    "resolve_team_notice_language",
    "resolve_turn_language_state",
    "resolve_turn_runtime_language",
    "session_turn_language",
    "uses_work_runtime_language",
)
