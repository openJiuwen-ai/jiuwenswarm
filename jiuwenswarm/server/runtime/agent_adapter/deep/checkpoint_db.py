"""Persistent checkpointer singleton and MySQL/PostgreSQL engine helpers.

Module-level helpers with no adapter state (approach C).
"""

from __future__ import annotations

import asyncio
import importlib
import logging
import os
import sqlite3
import threading
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus
from weakref import WeakValueDictionary

from openjiuwen.core.session.checkpointer import CheckpointerFactory
from openjiuwen.core.session.checkpointer.checkpointer import CheckpointerConfig
from openjiuwen.core.session.checkpointer.jsonl import JsonlCheckpointer, JsonlCheckpointerOptions
from sqlalchemy.exc import DBAPIError

from jiuwenswarm.common.config import get_config
from jiuwenswarm.common.utils import get_checkpoint_dir
from jiuwenswarm.edition import is_enterprise

logger = logging.getLogger(__name__)


DEFAULT_CHECKPOINT_TYPE = "persistence"
# 与 agent-core CheckpointerFactory 注册名一致（openjiuwen/extensions/checkpointer/agentarts）。
CHECKPOINT_TYPE_AGENTARTS_MEMORY = "agentarts-memory"
SUPPORTED_CHECKPOINT_TYPES: frozenset[str] = frozenset(
    {"persistence", "jsonl", "in_memory", CHECKPOINT_TYPE_AGENTARTS_MEMORY}
)


class CheckpointMigrationError(RuntimeError):
    """The JSONL root cannot be made ready because migration did not finish."""


_SQLITE_BUSY = 5
_SQLITE_LOCKED = 6
_SQLITE_READONLY = 8
_SQLITE_IOERR = 10
_SQLITE_CORRUPT = 11
_SQLITE_NOTADB = 26
_SQLITE_PRIMARY_CODE_MASK = 0xFF
_SQLITE_CHECK_TIMEOUT_SECONDS = 5.0
_SQLITE_UNREADABLE_CODES = frozenset({_SQLITE_IOERR, _SQLITE_CORRUPT, _SQLITE_NOTADB})
_SQLITE_INCONCLUSIVE_CHECK_CODES = frozenset({
    _SQLITE_BUSY,
    _SQLITE_LOCKED,
    _SQLITE_READONLY,
    _SQLITE_IOERR,
})

CHECKPOINT_UNREADABLE_ERROR_CODE = "checkpoint_unreadable"
CHECKPOINT_UNREADABLE_MESSAGE_ZH = (
    "会话存档读取失败，当前会话无法恢复。请新建会话继续使用；"
    "原存档数据已保留，可用于问题排查。"
)
CHECKPOINT_UNREADABLE_MESSAGE_EN = (
    "Failed to read the session checkpoint, so this session cannot be recovered. "
    "Please create a new session to continue; the original checkpoint files are "
    "kept for troubleshooting."
)


def resolve_checkpoint_unreadable_message() -> str:
    """Return the user-facing checkpoint read failure text for the active language."""
    try:
        from openjiuwen.harness.prompts import resolve_language

        language = resolve_language(
            str(get_config().get("preferred_language", "zh")).strip().lower()
        )
    except Exception:
        logger.debug(
            "[JiuWenSwarmDeepAdapter] failed to resolve language for checkpoint message",
            exc_info=True,
        )
        language = "zh"
    return (
        CHECKPOINT_UNREADABLE_MESSAGE_EN
        if language.startswith("en")
        else CHECKPOINT_UNREADABLE_MESSAGE_ZH
    )


class CheckpointUnavailableError(RuntimeError):
    """Session checkpoint storage is unreadable; retrying the same session cannot recover it."""

    code = CHECKPOINT_UNREADABLE_ERROR_CODE

    def __init__(self, message: str | None = None):
        super().__init__(
            resolve_checkpoint_unreadable_message() if message is None else message
        )


def tenant_checkpoint_location(
    workspace_dir: Path, *, service_id: str | None, agent_id: str | None,
) -> tuple[Path, tuple[str, str]]:
    """Resolve the same persistence base and JSONL tenant scope for boot and deletion."""
    from jiuwenswarm.server.runtime.tenant_agent_pool import TenantAgentPool

    scope = (TenantAgentPool.normalize_tenant_id(service_id), TenantAgentPool.normalize_tenant_id(agent_id))
    return Path(workspace_dir) / ".checkpoint", scope


def legacy_sqlite_path(base_dir: Path) -> Path:
    """The file written by the local persistence provider for this scope."""
    return Path(base_dir) / "checkpoint.db"


def _sqlite_primary_code(exc: sqlite3.Error) -> int | None:
    """Return the primary SQLite error code exposed by Python 3.11+."""
    code = getattr(exc, "sqlite_errorcode", None)
    if code is None:
        return None
    try:
        return int(code) & _SQLITE_PRIMARY_CODE_MASK
    except (TypeError, ValueError):
        return None


def _first_error_line(value: Any, limit: int = 200) -> str:
    lines = str(value or "").splitlines()
    first = lines[0] if lines else ""
    return first[:limit]


def _iter_exception_chain(exc: BaseException) -> list[BaseException]:
    chain: list[BaseException] = []
    seen: set[int] = set()
    stack: list[BaseException | None] = [exc]
    while stack:
        node = stack.pop()
        if node is None or id(node) in seen:
            continue
        seen.add(id(node))
        chain.append(node)
        stack.append(getattr(node, "__cause__", None))
        stack.append(getattr(node, "__context__", None))
        if isinstance(node, DBAPIError):
            stack.append(node.orig)
    return chain


def is_sqlite_checkpoint_error(exc: BaseException) -> bool:
    """Return True when ``exc`` wraps a SQLite IO or corruption failure.

    Classification relies on the driver exception type and its
    ``sqlite_errorcode`` only, never on message text that business errors
    could embed. Cancellation chains are never treated as storage failures.
    """
    chain = _iter_exception_chain(exc)
    if any(isinstance(node, asyncio.CancelledError) for node in chain):
        return False
    for node in chain:
        if not isinstance(node, sqlite3.Error):
            continue
        if _sqlite_primary_code(node) in _SQLITE_UNREADABLE_CODES:
            return True
    return False


def sqlite_error_details(exc: BaseException) -> dict[str, Any]:
    """Extract a log-safe summary of the SQLite driver error in ``exc``."""
    for node in _iter_exception_chain(exc):
        if not isinstance(node, sqlite3.Error):
            continue
        raw_code = getattr(node, "sqlite_errorcode", None)
        if _sqlite_primary_code(node) not in _SQLITE_UNREADABLE_CODES:
            continue
        return {
            "error_type": type(node).__name__,
            "sqlite_code": raw_code,
            "sqlite_name": str(getattr(node, "sqlite_errorname", "") or ""),
            "error_message": _first_error_line(node),
        }
    return {
        "error_type": type(exc).__name__,
        "sqlite_code": None,
        "sqlite_name": "",
        "error_message": _first_error_line(exc),
    }


def _uses_enterprise_remote_checkpoint() -> bool:
    """Mirror ``attach_enterprise_db_client_if_needed`` effective backend selection."""
    if not is_enterprise():
        return False
    db_type = os.getenv("CHECKPOINT_DB_TYPE", "").strip().lower()
    if not db_type or db_type == "sqlite":
        return False
    if not os.getenv("GATEWAY_DB_HOST", "").strip():
        return False
    from openjiuwen_runtime.foundation.db.utils import is_mysql, is_postgresql

    return is_mysql(db_type) or is_postgresql(db_type)


def _resolve_local_sqlite_checkpoint_path_from_env() -> Path | None:
    if get_configured_checkpoint_type() != "persistence":
        return None
    if _uses_enterprise_remote_checkpoint():
        return None
    return legacy_sqlite_path(Path(get_checkpoint_dir()))


def local_sqlite_checkpoint_path() -> Path | None:
    """Return the process-default flat SQLite checkpoint path, if used.

    ``AgentSession.pre_run`` resolves its checkpointer through
    ``CheckpointerFactory.get_checkpointer()`` (the process default created by
    ``ensure_persistent_checkpointer``), so the resolved path recorded at
    initialization is authoritative. Re-resolving ``get_checkpoint_dir()`` per
    request can drift to a tenant-bound workspace (for example
    ``agent_office``) instead of the startup default (``agent_default``).
    Adapter-local tenant checkpointers are not involved in that restore step.
    """
    if _shared_local_sqlite_checkpoint_path_resolved:
        return _shared_local_sqlite_checkpoint_path
    return _resolve_local_sqlite_checkpoint_path_from_env()


_RECOVERY_SEGMENT_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-"
)


def _safe_recovery_segment(session_id: str) -> str | None:
    """Return a path-safe, deterministic directory segment for a session id.

    Arbitrary ids (tenant-scoped, multi-byte, separator-bearing) are hashed into
    a stable short token rather than written verbatim, so a hostile or unusual
    ``session_id`` can never escape the recovery directory.
    """
    value = str(session_id or "").strip()
    if not value or value in (".", ".."):
        return None
    if any(ch not in _RECOVERY_SEGMENT_CHARS for ch in value):
        import hashlib

        return "s-" + hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]
    return value


def recovery_checkpoint_dir(session_id: str) -> Path | None:
    """Deterministic isolated checkpoint directory used to recover a session whose
    shared local-SQLite archive row is unreadable.

    Only meaningful for the local-SQLite persistence backend; returns ``None``
    for remote / in-memory backends where per-session recovery is out of scope.
    The directory is stable across requests and process restarts, so a recovered
    session keeps accumulating its state on later turns instead of re-reading
    the unreadable shared archive.
    """
    shared = local_sqlite_checkpoint_path()
    if shared is None:
        return None
    segment = _safe_recovery_segment(session_id)
    if segment is None:
        return None
    return shared.parent / "recovered" / segment


async def build_recovery_checkpointer(session_id: str) -> Any | None:
    """Create (or reopen) the isolated persistence checkpointer for a recovered session.

    Returns ``None`` when per-session recovery is unavailable so callers fall
    back to the explicit unreadable-checkpoint error.
    """
    base = recovery_checkpoint_dir(session_id)
    if base is None:
        return None
    try:
        conf = build_checkpointer_conf("persistence", base, tenant_scope=None)
    except (OSError, CheckpointMigrationError):
        return None
    return await create_or_reuse_checkpointer("persistence", conf, base_dir=base)


def _file_size(path: Path) -> int | None:
    try:
        return path.stat().st_size if path.is_file() else None
    except OSError:
        return None


def _sync_sqlite_quick_check(db_path: Path) -> dict[str, str]:
    """Read-only ``PRAGMA quick_check`` plus a coarse integrity verdict."""
    try:
        exists = db_path.is_file()
    except OSError as exc:
        return {
            "integrity": "inconclusive",
            "integrity_detail": f"stat failed: {_first_error_line(exc)}",
        }
    if not exists:
        return {"integrity": "inconclusive", "integrity_detail": "database file missing"}
    try:
        uri = f"{db_path.resolve().as_uri()}?mode=ro"
    except (OSError, RuntimeError, ValueError) as exc:
        return {
            "integrity": "inconclusive",
            "integrity_detail": f"path resolve failed: {_first_error_line(exc)}",
        }
    try:
        connection = sqlite3.connect(
            uri,
            uri=True,
            timeout=_SQLITE_CHECK_TIMEOUT_SECONDS,
        )
    except sqlite3.Error as exc:
        code = _sqlite_primary_code(exc)
        return {
            "integrity": "inconclusive",
            "integrity_detail": f"open failed: code={code} {_first_error_line(exc)}",
        }
    try:
        rows = connection.execute("PRAGMA quick_check").fetchall()
    except sqlite3.Error as exc:
        return _quick_check_failure("quick_check failed", exc)
    finally:
        try:
            connection.close()
        except sqlite3.Error as close_exc:
            logger.debug(
                "[JiuWenSwarmDeepAdapter] sqlite integrity connection close failed: %s",
                close_exc,
            )
    healthy = len(rows) == 1 and str(rows[0][0]).lower() == "ok"
    if healthy:
        return {"integrity": "ok", "integrity_detail": "ok"}
    problems = "; ".join(str(row[0]) for row in rows[:3])
    return {
        "integrity": "corrupt",
        "integrity_detail": f"quick_check reported: {problems[:300]}",
    }


def _quick_check_failure(stage: str, exc: sqlite3.Error) -> dict[str, str]:
    code = _sqlite_primary_code(exc)
    integrity = "inconclusive" if code in _SQLITE_INCONCLUSIVE_CHECK_CODES else "corrupt"
    return {
        "integrity": integrity,
        "integrity_detail": f"{stage}: code={code} {_first_error_line(exc)}",
    }


async def diagnose_sqlite_checkpoint_failure(
    session_id: str,
    exc: BaseException,
) -> dict[str, Any]:
    """Collect read-only diagnostics for a checkpoint read failure and log them."""
    details = sqlite_error_details(exc)
    diagnostic: dict[str, Any] = {"session_id": session_id, **details}
    try:
        db_path = local_sqlite_checkpoint_path()
    except Exception as path_exc:  # noqa: BLE001 - diagnostics must not mask the read failure
        logger.warning(
            "[JiuWenSwarmDeepAdapter] failed to resolve local checkpoint path: %s",
            path_exc,
        )
        db_path = None
    if db_path is None:
        diagnostic.update({
            "path": "",
            "db_bytes": None,
            "wal_bytes": None,
            "shm_bytes": None,
            "integrity": "not_sqlite",
            "integrity_detail": "non-local-sqlite backend",
        })
    else:
        try:
            check = await asyncio.to_thread(_sync_sqlite_quick_check, db_path)
        except Exception as check_exc:  # noqa: BLE001 - diagnostics must not mask the read failure
            logger.warning(
                "[JiuWenSwarmDeepAdapter] checkpoint quick_check raised: %s",
                check_exc,
            )
            check = {
                "integrity": "inconclusive",
                "integrity_detail": f"quick_check raised: {_first_error_line(check_exc)}",
            }
        diagnostic.update({
            "path": str(db_path),
            "db_bytes": _file_size(db_path),
            "wal_bytes": _file_size(Path(f"{db_path}-wal")),
            "shm_bytes": _file_size(Path(f"{db_path}-shm")),
            **check,
        })
    logger.error(
        "[JiuWenSwarmDeepAdapter] checkpoint storage read failed: "
        "session_id=%s error_type=%s sqlite_code=%s sqlite_name=%s "
        "integrity=%s integrity_detail=%s path=%s db_bytes=%s wal_bytes=%s "
        "shm_bytes=%s message=%s",
        diagnostic["session_id"],
        diagnostic["error_type"],
        diagnostic["sqlite_code"],
        diagnostic["sqlite_name"],
        diagnostic["integrity"],
        diagnostic["integrity_detail"],
        diagnostic["path"],
        diagnostic["db_bytes"],
        diagnostic["wal_bytes"],
        diagnostic["shm_bytes"],
        diagnostic["error_message"],
    )
    return diagnostic


def _safe_get_config() -> dict[str, Any]:
    """Return merged runtime config as a dict (never mutates caller/cache)."""
    try:
        cfg = get_config()
    except Exception:
        logger.debug(
            "[JiuWenSwarmDeepAdapter] get_config() failed during checkpointer resolution",
            exc_info=True,
        )
        return {}
    return cfg if isinstance(cfg, dict) else {}


def _is_valid_tenant_segment(segment: str) -> bool:
    """Return True when a tenant path segment is non-empty and free of separators."""
    if not segment or segment in (".", ".."):
        return False
    return "/" not in segment and "\\" not in segment


def _parse_positive_int_env(env_name: str) -> int | None:
    """Parse an optional positive integer environment variable."""
    raw = os.getenv(env_name, "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{env_name} must be a positive integer, got {raw!r}") from exc
    if value <= 0:
        raise ValueError(f"{env_name} must be a positive integer, got {value}")
    return value


def get_configured_checkpoint_type(config: dict[str, Any] | None = None) -> str:
    """Resolve the configured checkpointer backend type.

    Priority:
        1. ``CHECKPOINT_TYPE`` environment variable
        2. ``config.yaml`` ``checkpointer.type``
        3. Default ``"persistence"``

    Orthogonality with ``CHECKPOINT_DB_TYPE``:
        - ``CHECKPOINT_TYPE`` / ``checkpointer.type`` selects the top-level
          checkpointer backend family (``persistence`` | ``jsonl`` |
          ``agentarts`` | ``in_memory``). Unsupported backend names fail fast
          with ``ValueError``.
        - ``CHECKPOINT_DB_TYPE`` selects the SQL engine *inside*
          ``type="persistence"`` (``sqlite`` | ``mysql`` | ``postgresql``) and is
          strictly ignored when ``type`` is not persistence (e.g. ``"jsonl"``
          or ``"agentarts-memory"``).
    """
    env_type = os.getenv("CHECKPOINT_TYPE", "").strip().lower()
    if env_type:
        resolved = env_type
    else:
        cfg = config if config is not None else _safe_get_config()
        cp_section = cfg.get("checkpointer") if isinstance(cfg, dict) else None
        yaml_type = (
            str(cp_section.get("type", "") or "").strip().lower()
            if isinstance(cp_section, dict)
            else ""
        )
        resolved = yaml_type or DEFAULT_CHECKPOINT_TYPE
    if resolved not in SUPPORTED_CHECKPOINT_TYPES:
        supported = ", ".join(sorted(SUPPORTED_CHECKPOINT_TYPES))
        raise ValueError(
            f"Unsupported checkpointer type {resolved!r}; "
            f"supported types: {supported}"
        )
    return resolved


def build_checkpointer_conf(
    checkpoint_type: str,
    default_checkpoint_dir: Path,
    *,
    tenant_scope: tuple[str, str] | None = None,
    config: dict[str, Any] | None = None,
    create_root: bool = True,
) -> dict[str, Any]:
    """Build backend-specific ``CheckpointerConfig.conf`` without leaking foreign keys.

    For ``type="jsonl"``:
        - ``default_checkpoint_dir`` is already the target ``.checkpoint`` directory
          (never appends another ``.checkpoint`` segment).
        - When ``CHECKPOINT_JSONL_ROOT`` or ``checkpointer.conf.root`` overrides the
          root directory:
            * shared entry (``tenant_scope is None``) writes directly to ``<override_root>``;
            * tenant-scoped entry (``tenant_scope = (service_id, agent_id)``) writes to
              ``<override_root>/<service_id>/<agent_id>`` to avoid cross-tenant
              ``.jsonl`` / ``.lock`` collisions on identical ``session_id`` values.
        - ``CHECKPOINT_JSONL_MAX_SEGMENT_BYTES`` and
          ``CHECKPOINT_JSONL_MAX_SEGMENT_EVENTS`` override the corresponding YAML keys.
        - Persistence-specific keys (``db_type``, ``db_path``, ``db_client``) are never
          injected so ``JsonlCheckpointerOptions.from_conf()`` strict validation holds.
    """
    cp_type = (checkpoint_type or DEFAULT_CHECKPOINT_TYPE).strip().lower()
    base_dir = Path(default_checkpoint_dir)
    cfg = config if config is not None else _safe_get_config()
    cp_section = cfg.get("checkpointer") if isinstance(cfg, dict) else None
    raw_conf = cp_section.get("conf") if isinstance(cp_section, dict) else None
    yaml_conf: dict[str, Any] = dict(raw_conf) if isinstance(raw_conf, dict) else {}

    if cp_type == "jsonl":
        yaml_root_raw = yaml_conf.pop("root", None)
        yaml_root = str(yaml_root_raw).strip() if yaml_root_raw is not None else ""
        override_root = os.getenv("CHECKPOINT_JSONL_ROOT", "").strip() or yaml_root
        if override_root:
            if tenant_scope is not None:
                service_id, agent_id = tenant_scope
                svc = str(service_id).strip()
                aid = str(agent_id).strip()
                if not _is_valid_tenant_segment(svc) or not _is_valid_tenant_segment(
                    aid
                ):
                    raise ValueError(
                        f"Invalid tenant_scope for jsonl checkpointer: {tenant_scope!r}"
                    )
                root = Path(override_root).expanduser() / svc / aid
            else:
                root = Path(override_root).expanduser()
        else:
            root = base_dir

        env_max_bytes = _parse_positive_int_env("CHECKPOINT_JSONL_MAX_SEGMENT_BYTES")
        if env_max_bytes is not None:
            yaml_conf["max_segment_bytes"] = env_max_bytes
        env_max_events = _parse_positive_int_env("CHECKPOINT_JSONL_MAX_SEGMENT_EVENTS")
        if env_max_events is not None:
            yaml_conf["max_segment_events"] = env_max_events

        try:
            if create_root:
                root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            if legacy_sqlite_path(base_dir).is_file():
                raise CheckpointMigrationError(f"cannot prepare JSONL migration root {root}: {exc}") from exc
            raise
        return {"root": str(root), **yaml_conf}

    if cp_type == CHECKPOINT_TYPE_AGENTARTS_MEMORY:
        # 远端唯一持久层：无本地目录，tenant 隔离由远端 space/session 命名空间承担。
        # 键白名单交给 AgentArtsCheckpointerOptions.from_conf 严格校验；env 覆盖
        # base_url / space_id / api_key / extract_enabled（api_key 不落 config.yaml
        # 明文）。凭据变量名与 agentarts SDK 原生约定一致，同机部署
        # 的所有 AgentArts 接入共享一组凭据：
        #   AGENTARTS_MEMORY_DATA_ENDPOINT     → base_url（HTTPS origin，不含 /v1/core）
        #   AGENTARTS_MEMORY_SPACE_ID          → space_id
        #   HUAWEICLOUD_SDK_MEMORY_API_KEY     → api_key（Bearer，SDK 原生名，非空优先）
        #   AGENTARTS_MEMORY_API_KEY           → api_key 回退（SDK 名未设或为空时使用）
        #   AGENTARTS_CHECKPOINTER_EXTRACT_ENABLED → extract_enabled（true/false/1/0）
        # 读法：进程级部署凭据走 read_deploy_env（baseline ∪ os.environ，读取链
        # 的缘由见其 docstring；与 external memory builder 共用同一实现）。
        from jiuwenswarm.common.local_env_config import read_deploy_env

        for env_name, key in (
            ("AGENTARTS_MEMORY_DATA_ENDPOINT", "base_url"),
            ("AGENTARTS_MEMORY_SPACE_ID", "space_id"),
            ("HUAWEICLOUD_SDK_MEMORY_API_KEY", "api_key"),
        ):
            value = read_deploy_env(env_name)
            if value:
                yaml_conf[key] = value
        # 旧名回退：SDK 原生名未设或为空时用 AGENTARTS_MEMORY_API_KEY
        #（env 覆盖 yaml conf 的既定规则不变）。
        if not yaml_conf.get("api_key"):
            legacy = read_deploy_env("AGENTARTS_MEMORY_API_KEY")
            if legacy:
                yaml_conf["api_key"] = legacy
        extract_env = read_deploy_env("AGENTARTS_CHECKPOINTER_EXTRACT_ENABLED").lower()
        if extract_env in ("true", "1"):
            yaml_conf["extract_enabled"] = True
        elif extract_env in ("false", "0"):
            yaml_conf["extract_enabled"] = False
        elif extract_env:
            raise ValueError(
                f"AGENTARTS_CHECKPOINTER_EXTRACT_ENABLED must be true/false/1/0, got {extract_env!r}"
            )
        return yaml_conf

    if cp_type == "persistence":
        base_dir.mkdir(parents=True, exist_ok=True)
        return {
            "db_type": "sqlite",
            "db_path": str(legacy_sqlite_path(base_dir)),
        }

    # in_memory / other supported backends: pass through YAML conf as-is.
    return yaml_conf


async def attach_enterprise_db_client_if_needed(
    checkpoint_type: str,
    conf: dict[str, Any],
    *,
    is_enterprise_fn: Callable[[], bool] | None = None,
    build_mysql_engine: Callable[[], Awaitable[Any]] | None = None,
    build_postgresql_engine: Callable[[], Awaitable[Any]] | None = None,
) -> dict[str, Any]:
    """Attach enterprise MySQL/PostgreSQL ``db_client`` only when ``type == 'persistence'``.

    ``CHECKPOINT_DB_TYPE`` is orthogonal to ``CHECKPOINT_TYPE`` and is ignored
    whenever ``checkpoint_type != "persistence"`` (e.g. ``"jsonl"``).
    """
    cp_type = (checkpoint_type or DEFAULT_CHECKPOINT_TYPE).strip().lower()
    if cp_type != "persistence":
        return conf

    enterprise_check = is_enterprise_fn if is_enterprise_fn is not None else is_enterprise
    if not enterprise_check():
        return conf

    checkpoint_db_type = os.getenv("CHECKPOINT_DB_TYPE", "").strip().lower()
    if not checkpoint_db_type:
        return conf

    from openjiuwen_runtime.foundation.db.utils import is_mysql, is_postgresql

    if is_mysql(checkpoint_db_type):
        mysql_builder = (
            build_mysql_engine
            if build_mysql_engine is not None
            else _build_mysql_async_engine
        )
        mysql_engine = await mysql_builder()
        if mysql_engine is not None:
            conf["db_client"] = mysql_engine
            logger.info(
                "[JiuWenSwarmDeepAdapter] use mysql db_client for checkpointer"
            )
    elif is_postgresql(checkpoint_db_type):
        pg_builder = (
            build_postgresql_engine
            if build_postgresql_engine is not None
            else _build_postgresql_async_engine
        )
        postgresql_engine = await pg_builder()
        if postgresql_engine is not None:
            conf["db_client"] = postgresql_engine
            logger.info(
                "[JiuWenSwarmDeepAdapter] use postgresql db_client for checkpointer"
            )
    return conf


def format_checkpointer_log_target(checkpoint_type: str, conf: dict[str, Any]) -> str:
    """Format a concise log target string describing the active checkpointer backend."""
    cp_type = (checkpoint_type or DEFAULT_CHECKPOINT_TYPE).strip().lower()
    if cp_type == "jsonl":
        return f"root={conf.get('root', '')}"
    if cp_type == CHECKPOINT_TYPE_AGENTARTS_MEMORY:
        # Never log the api_key.
        return f"space={conf.get('space_id', '')} base_url={conf.get('base_url', '')}"
    if cp_type == "persistence":
        if "db_client" in conf:
            return f"db_client={type(conf['db_client']).__name__} path={conf.get('db_path', '')}"
        return f"path={conf.get('db_path', '')}"
    return f"conf_keys={sorted(conf.keys())}"


_PERSISTENT_CHECKPOINTER_LOCK: asyncio.Lock | None = None
_PERSISTENT_CHECKPOINTER_LOCK_LOOP: asyncio.AbstractEventLoop | None = None
_PERSISTENT_CHECKPOINTER_LOCK_INIT = threading.Lock()
_PERSISTENT_CHECKPOINTER_READY = False
_shared_checkpoint_checkpointer: Any = None
_shared_mysql_checkpoint_engine: Any = None
_shared_postgresql_checkpoint_engine: Any = None
_shared_local_sqlite_checkpoint_path: Path | None = None
_shared_local_sqlite_checkpoint_path_resolved = False
_OWNED_SQLITE_CHECKPOINTERS: WeakValueDictionary[int, Any] = WeakValueDictionary()
_OWNED_SQLITE_CHECKPOINTERS_LOCK = threading.Lock()
_JSONL_CHECKPOINTER_BY_ROOT: dict[
    str, tuple[asyncio.AbstractEventLoop, Any, dict[str, Any]]
] = {}
_JSONL_CHECKPOINTER_INFLIGHT: dict[
    str, tuple[asyncio.AbstractEventLoop, asyncio.Future[Any]]
] = {}
_JSONL_MIGRATION_BLOCKED: set[Path] = set()
_AGENTARTS_CHECKPOINTER_BY_KEY: WeakValueDictionary[
    tuple[asyncio.AbstractEventLoop, Any], Any
] = WeakValueDictionary()
# Single-flight：同键并发 create 只建一个实例（键与缓存键一致；存放
# (loop, future)，错误/取消时清理并传递给等待者）。
_AGENTARTS_CHECKPOINTER_INFLIGHT: dict[
    Any, tuple[asyncio.AbstractEventLoop, asyncio.Future[Any]]
] = {}


def check_jsonl_migration(checkpointer: Any) -> None:
    """Reject known conflicts on fast cache hits without another filesystem probe."""
    if not _JSONL_MIGRATION_BLOCKED or not isinstance(checkpointer, JsonlCheckpointer):
        return
    _check_jsonl_root(checkpointer.options.root)


def _check_jsonl_root(root: Path) -> None:
    if root in _JSONL_MIGRATION_BLOCKED:
        from jiuwenswarm.server.runtime.agent_adapter.deep.checkpoint_migration import migration_mode

        if migration_mode(_safe_get_config()) != "off":
            raise CheckpointMigrationError("legacy checkpoint changed after JSONL opened; restart to migrate")


def _agentarts_cache_key(conf: dict[str, Any]) -> tuple[Any, Any]:
    """进程内去重键（事件循环 + Options）；导入失败由调用方上下文处理。"""
    importlib.import_module("openjiuwen.extensions.checkpointer.agentarts")

    from openjiuwen.extensions.checkpointer.agentarts.checkpointer import AgentArtsCheckpointerOptions

    options = AgentArtsCheckpointerOptions.from_conf(conf)
    return (asyncio.get_running_loop(), options)


async def _reuse_agentarts_checkpointer(conf: dict[str, Any]) -> Any:
    """Only share handles within the same event loop, credentials and options.

    同键并发 create 走 single-flight（``_AGENTARTS_CHECKPOINTER_INFLIGHT``），
    与 ``_JSONL_CHECKPOINTER_INFLIGHT`` 同构：等待者共享同一 future 的结果
    或异常，create 失败/取消时清理 inflight 条目。已 close 的缓存实例
    视为失效，重建新实例（cloud handle 无远端句柄，重开即恢复）。
    """
    key = _agentarts_cache_key(conf)
    cached = _AGENTARTS_CHECKPOINTER_BY_KEY.get(key)
    if cached is not None:
        if not cached.client.closed:
            return cached
        _AGENTARTS_CHECKPOINTER_BY_KEY.pop(key, None)

    inflight_entry = _AGENTARTS_CHECKPOINTER_INFLIGHT.get(key)
    if inflight_entry is not None:
        inflight_loop, inflight = inflight_entry
        if inflight_loop is asyncio.get_running_loop():
            # 与 JSONL 侧同语义：跟随既有 create（含其异常）；仅当既有
            # create 被取消且本调用未被取消时重试。
            try:
                return await asyncio.shield(inflight)
            except asyncio.CancelledError:
                current = asyncio.current_task()
                if current is not None and current.cancelling():
                    raise
                if not inflight.cancelled():
                    raise
                # 竞态窗口：重入循环外重试
                return await _reuse_agentarts_checkpointer(conf)
        if inflight_loop.is_closed():
            _AGENTARTS_CHECKPOINTER_INFLIGHT.pop(key, None)
        else:
            return await _create_agentarts_checkpointer(conf, key)

    future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
    _AGENTARTS_CHECKPOINTER_INFLIGHT[key] = (asyncio.get_running_loop(), future)
    try:
        checkpointer = await _create_agentarts_checkpointer(conf, key)
    except BaseException as exc:
        if not future.done():
            if isinstance(exc, asyncio.CancelledError):
                future.cancel()
            else:
                future.set_exception(exc)
                # Mark retrieved so solo callers never emit
                # "Future exception was never retrieved".
                future.exception()
        raise
    else:
        _AGENTARTS_CHECKPOINTER_BY_KEY[key] = checkpointer
        if not future.done():
            future.set_result(checkpointer)
        return checkpointer
    finally:
        current_entry = _AGENTARTS_CHECKPOINTER_INFLIGHT.get(key)
        if current_entry is not None and current_entry[1] is future:
            _AGENTARTS_CHECKPOINTER_INFLIGHT.pop(key, None)


async def _create_agentarts_checkpointer(conf: dict[str, Any], key: Any) -> Any:
    checkpointer = await CheckpointerFactory.create(
        CheckpointerConfig(type=CHECKPOINT_TYPE_AGENTARTS_MEMORY, conf=conf)
    )
    _AGENTARTS_CHECKPOINTER_BY_KEY[key] = checkpointer
    return checkpointer


def _normalize_jsonl_root_key(conf: dict[str, Any]) -> str:
    raw_root = conf.get("root")
    if raw_root is None or not str(raw_root).strip():
        return ""
    return str(Path(str(raw_root)).expanduser().resolve())


def _jsonl_paths(conf: dict[str, Any], base_dir: Path | None) -> tuple[str, Path, bool]:
    root_key = _normalize_jsonl_root_key(conf)
    try:
        source = legacy_sqlite_path(base_dir if base_dir is not None else Path(root_key)).resolve()
        return root_key, source, source.is_file()
    except OSError as exc:
        raise CheckpointMigrationError(f"cannot locate legacy checkpoint for JSONL root {root_key}: {exc}") from exc


def inspect_default_jsonl(base: Path) -> tuple[dict[str, Any], Path, JsonlCheckpointerOptions]:
    """Validate options off the event loop without deciding whether to migrate."""
    conf = build_checkpointer_conf("jsonl", base, create_root=False)
    options = JsonlCheckpointerOptions.from_conf({**conf, "root": _normalize_jsonl_root_key(conf)})
    return conf, base, options


async def prepare_default_jsonl(inspected=None) -> Any:
    """Use the same migration gate and handle pool as the adapter."""
    if inspected is None:
        inspected = await asyncio.to_thread(inspect_default_jsonl, Path(get_checkpoint_dir()))
    conf, base, options = inspected
    # Hooks can restore links or publish a legacy database. Resolve both
    # paths and check the migration source only after the hook has returned.
    paths = await asyncio.to_thread(_jsonl_paths, conf, base)
    if options.root != Path(paths[0]):
        options = await asyncio.to_thread(JsonlCheckpointerOptions.from_conf, {**conf, "root": paths[0]})
    if paths[2]:
        # Migration needs the target before it can open its own files.
        await asyncio.to_thread(options.root.mkdir, parents=True, exist_ok=True)
        return await _reuse_jsonl(conf, *paths)
    # Without migration the engine creates a missing root on first lock acquisition.
    return await _reuse_jsonl(conf, *paths, prepared_options=options)


async def create_or_reuse_checkpointer(
    checkpoint_type: str,
    conf: dict[str, Any],
    *,
    base_dir: Path | None = None,
) -> Any:
    """Create a checkpointer, reusing one process-local instance per root for ``jsonl``.

    For ``type="jsonl"``, opening the same ``root`` directory via two distinct
    ``JsonlCheckpointer`` instances inside one process triggers ``flock`` /
    ``msvcrt`` self-contention (``SessionLockConflictError``). Deduplicating by
    resolved ``root`` ensures shared and adapter entries share one handle pool
    while preserving full isolation across distinct tenant directories.

    For ``type="agentarts-memory"``, instances are deduplicated per
    event loop and complete configuration, including credentials.
    """
    cp_type = (checkpoint_type or DEFAULT_CHECKPOINT_TYPE).strip().lower()
    if cp_type == CHECKPOINT_TYPE_AGENTARTS_MEMORY:
        return await _reuse_agentarts_checkpointer(conf)
    if cp_type != "jsonl":
        checkpointer = await CheckpointerFactory.create(
            CheckpointerConfig(type=cp_type, conf=conf),
        )
        if cp_type == "persistence" and conf.get("db_type", "sqlite") == "sqlite" and conf.get("db_client") is None:
            close = getattr(checkpointer, "close", None)
            if asyncio.iscoroutinefunction(close):
                with _OWNED_SQLITE_CHECKPOINTERS_LOCK:
                    try:
                        _OWNED_SQLITE_CHECKPOINTERS[id(checkpointer)] = checkpointer
                    except TypeError:
                        # Some providers expose a separate close callback on a
                        # handle that cannot itself be weakly referenced.
                        _OWNED_SQLITE_CHECKPOINTERS[id(close)] = close
        return checkpointer

    if not str(conf.get("root") or "").strip():
        return await CheckpointerFactory.create(
            CheckpointerConfig(type=cp_type, conf=conf),
        )
    return await _reuse_jsonl(conf, *_jsonl_paths(conf, base_dir))


async def _reuse_jsonl(
    conf: dict[str, Any], root_key: str, source: Path, source_exists: bool,
    *, prepared_options: JsonlCheckpointerOptions | None = None,
) -> Any:
    loop = asyncio.get_running_loop()
    incoming_opts = {key: value for key, value in conf.items() if key != "root"}
    root = Path(root_key)
    incoming_opts["legacy_source"] = source
    incoming_opts["legacy_source_exists"] = source_exists

    async def create_ready_jsonl() -> Any:
        if prepared_options is not None and not source_exists:
            return JsonlCheckpointer(prepared_options)
        checkpointer = await CheckpointerFactory.create(
            CheckpointerConfig(type="jsonl", conf={**conf, "root": root_key}),
        )
        if source_exists:
            from jiuwenswarm.server.runtime.agent_adapter.deep.checkpoint_migration import (
                migrate_checkpoint_on_startup,
            )

            await migrate_checkpoint_on_startup(root, source, _safe_get_config())
            if source.parent != root:
                checkpointer.track_legacy_deletions()
        return checkpointer

    while True:
        _check_jsonl_root(root)
        cached = _JSONL_CHECKPOINTER_BY_ROOT.get(root_key)
        if cached is not None:
            cached_loop, cached_cp, cached_opts = cached
            if cached_loop is loop:
                # A restored link may change both presence and resolved source.
                different_source = cached_opts["legacy_source"] != source
                if source_exists and (not cached_opts["legacy_source_exists"] or different_source):
                    _JSONL_MIGRATION_BLOCKED.add(root)
                    _check_jsonl_root(root)
                if different_source and (cached_opts["legacy_source_exists"] or source_exists):
                    raise CheckpointMigrationError(f"legacy checkpoint source differs for active JSONL root {root}")
                if cached_opts != incoming_opts:
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] reusing jsonl checkpointer for root=%s "
                        "with different options (cached=%r, incoming=%r)",
                        root_key,
                        cached_opts,
                        incoming_opts,
                    )
                return cached_cp
            logger.warning(
                "[JiuWenSwarmDeepAdapter] discarding jsonl checkpointer cached on foreign "
                "event loop for root=%s",
                root_key,
            )
            _JSONL_CHECKPOINTER_BY_ROOT.pop(root_key, None)

        inflight_entry = _JSONL_CHECKPOINTER_INFLIGHT.get(root_key)
        if inflight_entry is not None:
            inflight_loop, inflight = inflight_entry
            if inflight_loop is loop:
                try:
                    await asyncio.shield(inflight)
                    continue
                except asyncio.CancelledError:
                    current = asyncio.current_task()
                    if current is not None and current.cancelling():
                        raise
                    if not inflight.cancelled():
                        raise
                    continue
            if inflight_loop.is_closed():
                _JSONL_CHECKPOINTER_INFLIGHT.pop(root_key, None)
            else:
                return await create_ready_jsonl()

        future: asyncio.Future[Any] = loop.create_future()
        _JSONL_CHECKPOINTER_INFLIGHT[root_key] = (loop, future)
        try:
            checkpointer = await create_ready_jsonl()
        except BaseException as exc:
            if not future.done():
                if isinstance(exc, asyncio.CancelledError):
                    future.cancel()
                else:
                    future.set_exception(exc)
                    # Mark retrieved so solo callers never emit "Future exception was never retrieved".
                    future.exception()
            raise
        else:
            _JSONL_CHECKPOINTER_BY_ROOT[root_key] = (loop, checkpointer, dict(incoming_opts))
            if not future.done():
                future.set_result(checkpointer)
            return checkpointer
        finally:
            current_entry = _JSONL_CHECKPOINTER_INFLIGHT.get(root_key)
            if current_entry is not None and current_entry[1] is future:
                _JSONL_CHECKPOINTER_INFLIGHT.pop(root_key, None)


async def close_owned_sqlite_checkpointers() -> None:
    """Drain process-owned SQLite checkpointers after AgentServer stops writers."""
    global _PERSISTENT_CHECKPOINTER_READY, _shared_checkpoint_checkpointer
    with _OWNED_SQLITE_CHECKPOINTERS_LOCK:
        live_entries = tuple(_OWNED_SQLITE_CHECKPOINTERS.values())
        _OWNED_SQLITE_CHECKPOINTERS.clear()
    for entry in live_entries:
        is_callback = asyncio.iscoroutinefunction(entry)
        try:
            if is_callback:
                await entry()
            else:
                await entry.close()
        except Exception:
            logger.exception("Failed to finalize owned SQLite checkpointer")
        finally:
            shared = _shared_checkpoint_checkpointer
            if shared is entry or (is_callback and getattr(shared, "close", None) is entry):
                _shared_checkpoint_checkpointer = None
                _PERSISTENT_CHECKPOINTER_READY = False
                if CheckpointerFactory.get_checkpointer() is shared:
                    CheckpointerFactory.set_default_checkpointer(None)


def reset_shared_checkpoint_for_tests() -> None:
    """Reset process-wide checkpoint singleton and jsonl root cache (tests only)."""
    global _shared_checkpoint_checkpointer, _PERSISTENT_CHECKPOINTER_READY
    global _PERSISTENT_CHECKPOINTER_LOCK, _PERSISTENT_CHECKPOINTER_LOCK_LOOP
    global _shared_mysql_checkpoint_engine, _shared_postgresql_checkpoint_engine
    global _shared_local_sqlite_checkpoint_path, _shared_local_sqlite_checkpoint_path_resolved
    _shared_local_sqlite_checkpoint_path = None
    _shared_local_sqlite_checkpoint_path_resolved = False
    _shared_checkpoint_checkpointer = None
    _PERSISTENT_CHECKPOINTER_READY = False
    _PERSISTENT_CHECKPOINTER_LOCK = None
    _PERSISTENT_CHECKPOINTER_LOCK_LOOP = None
    _shared_mysql_checkpoint_engine = None
    _shared_postgresql_checkpoint_engine = None
    _JSONL_CHECKPOINTER_BY_ROOT.clear()
    _JSONL_CHECKPOINTER_INFLIGHT.clear()
    _JSONL_MIGRATION_BLOCKED.clear()
    _AGENTARTS_CHECKPOINTER_BY_KEY.clear()
    _AGENTARTS_CHECKPOINTER_INFLIGHT.clear()
    with _OWNED_SQLITE_CHECKPOINTERS_LOCK:
        _OWNED_SQLITE_CHECKPOINTERS.clear()


def _gateway_db_pool_kwargs() -> dict[str, Any]:
    """SQLAlchemy 连接池参数（``GATEWAY_DB_POOL_*`` / ``RUNTIME_DB_POOL_*``）。"""

    def _int_env(*names: str, default: int) -> int:
        for name in names:
            raw = os.getenv(name, "").strip()
            if not raw:
                continue
            try:
                return int(raw)
            except ValueError:
                continue
        return default

    return {
        "pool_size": _int_env("GATEWAY_DB_POOL_SIZE", "RUNTIME_DB_POOL_SIZE", default=2),
        "max_overflow": _int_env("GATEWAY_DB_MAX_OVERFLOW", "RUNTIME_DB_MAX_OVERFLOW", default=20),
        "pool_timeout": _int_env("GATEWAY_DB_POOL_TIMEOUT", "RUNTIME_DB_POOL_TIMEOUT", default=30),
        "pool_recycle": 3600,
        "pool_pre_ping": True,
    }


def _running_loop() -> asyncio.AbstractEventLoop | None:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


async def _get_persistent_checkpointer_lock() -> asyncio.Lock:
    """Lazy-init or rebind the process-wide checkpointer lock to the running loop.

    ``asyncio.Lock`` binds to the loop of its first ``acquire()``; any later
    acquire from a different loop raises ``RuntimeError("... is bound to a
    different event loop")``. The first call may have happened on a transient
    loop (test harness, ephemeral worker) that is gone by the time AgentServer's
    main loop needs the lock. To stay correct under that drift we:

    1. Lazily construct the Lock inside the caller's running loop (guarded by a
       ``threading.Lock`` so concurrent first-acquires from different threads
       cannot create two Locks).
    2. Before returning, verify the Lock is still bound to the current loop. If
       it is bound to a dead/foreign loop, drop and rebuild it so the caller can
       re-acquire safely. This rebinding is also done under the threading guard.

    After ``_PERSISTENT_CHECKPOINTER_READY`` flips True no one acquires the lock,
    so rebinding is a no-op for the steady state.
    """
    global _PERSISTENT_CHECKPOINTER_LOCK, _PERSISTENT_CHECKPOINTER_LOCK_LOOP
    current = _running_loop()
    if current is None:
        raise RuntimeError(
            "_get_persistent_checkpointer_lock must be called from a running event loop"
        )
    with _PERSISTENT_CHECKPOINTER_LOCK_INIT:
        bound = _PERSISTENT_CHECKPOINTER_LOCK_LOOP
        if _PERSISTENT_CHECKPOINTER_LOCK is None or bound is None or bound is not current:
            if bound is not None and bound is not current and not bound.is_closed():
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] _PERSISTENT_CHECKPOINTER_LOCK rebound: "
                    "old_loop=%r new_loop=%r (lock repr=%r)",
                    bound,
                    current,
                    _PERSISTENT_CHECKPOINTER_LOCK,
                )
            _PERSISTENT_CHECKPOINTER_LOCK = asyncio.Lock()
            _PERSISTENT_CHECKPOINTER_LOCK_LOOP = current
    return _PERSISTENT_CHECKPOINTER_LOCK


def _patch_compiler_for_on_conflict():
    """使 MySQL 和 PostgreSQL SQLAlchemy 编译器支持 SQLite 的 ON CONFLICT DO UPDATE.

    openjiuwen SDK 的 DbBasedKVStore 硬编码了 SQLite upsert 语法.
    此 patch 在 SQL 编译阶段将 ON CONFLICT ... DO UPDATE 翻译为对应数据库的语法,
    使 checkpoint 可以正常写入 MySQL/PostgreSQL.
    """
    try:
        from sqlalchemy.ext.compiler import compiles
        from sqlalchemy.dialects.sqlite.dml import OnConflictDoUpdate

        @compiles(OnConflictDoUpdate, "mysql")
        def _mysql_on_conflict_do_update(element, compiler, **kw):
            values = getattr(element, "_update_values", None)
            set_pairs = []
            if isinstance(values, dict):
                for col_key in values:
                    col_name = compiler.preparer.format_column(col_key)
                    set_pairs.append(f"{col_name} = VALUES({col_name})")
            if not set_pairs:
                set_pairs.append("value = VALUES(value)")
            return f"\nON DUPLICATE KEY UPDATE {', '.join(set_pairs)}"

        @compiles(OnConflictDoUpdate, "postgresql")
        def _postgresql_on_conflict_do_update(element, compiler, **kw):
            values = getattr(element, "_update_values", None)
            set_pairs = []
            if isinstance(values, dict):
                for col_key in values:
                    col_name = compiler.preparer.format_column(col_key)
                    set_pairs.append(f"{col_name} = EXCLUDED.{col_name}")
            if not set_pairs:
                set_pairs.append("value = EXCLUDED.value")
            return f" ON CONFLICT (key) DO UPDATE SET {', '.join(set_pairs)}"
    except Exception:
        logger.warning(
            "[JiuWenSwarmDeepAdapter] ON CONFLICT compiler patch skipped",
            exc_info=True,
        )


_patch_compiler_for_on_conflict()


async def _build_mysql_async_engine():
    """构建 / 复用 checkpoint MySQL AsyncEngine。

    连接参数从 ``GATEWAY_DB_*`` 读取；池参数见 ``GATEWAY_DB_POOL_*``。
    进程内复用同一 engine，避免每个 agent 再建独立连接池。
    未配置 ``GATEWAY_DB_HOST`` 或非企业版时返回 None，由调用方决定是否回退 SQLite。
    配置了 ``GATEWAY_DB_HOST`` 但连接/初始化失败时抛出异常，避免静默回退到 SQLite。
    注意：SQLite 不扛并发，并发时会报：(sqlite3.OperationalError) disk I/O error
    """
    global _shared_mysql_checkpoint_engine
    if not is_enterprise():
        return None
    if _shared_mysql_checkpoint_engine is not None:
        return _shared_mysql_checkpoint_engine
    db_host = os.getenv("GATEWAY_DB_HOST", "").strip()
    if not db_host:
        return None
    try:
        from sqlalchemy import text
        from sqlalchemy.ext.asyncio import create_async_engine

        db_port = os.getenv("GATEWAY_DB_PORT", "3306").strip()
        db_user = os.getenv("GATEWAY_DB_USER", "root").strip()
        db_password = os.getenv("GATEWAY_DB_PASSWORD", "").strip()
        db_name = os.getenv("GATEWAY_DB_NAME", "openjiuwen_gateway").strip()
        # URL-encode 用户名/密码，避免特殊字符（如 @ : / # %）破坏连接串解析
        _encoded_user = quote_plus(db_user)
        _encoded_password = quote_plus(db_password)
        # 先连接不指定库，自动建库
        server_url = (
            f"mysql+aiomysql://{_encoded_user}:{_encoded_password}"
            f"@{db_host}:{db_port}?charset=utf8mb4"
        )
        temp_engine = create_async_engine(server_url, echo=False)
        async with temp_engine.begin() as conn:
            await conn.execute(
                text(
                    f"CREATE DATABASE IF NOT EXISTS `{db_name}` "
                    f"DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
                )
            )
        await temp_engine.dispose()

        # 再连接目标库
        db_url = (
            f"mysql+aiomysql://{_encoded_user}:{_encoded_password}"
            f"@{db_host}:{db_port}/{db_name}?charset=utf8mb4"
        )
        pool_kwargs = _gateway_db_pool_kwargs()
        engine = create_async_engine(db_url, **pool_kwargs)
        logger.info(
            "[JiuWenSwarmDeepAdapter] checkpoint MySQL engine created: %s:%s/%s "
            "pool_size=%s max_overflow=%s pool_timeout=%s",
            db_host,
            db_port,
            db_name,
            pool_kwargs["pool_size"],
            pool_kwargs["max_overflow"],
            pool_kwargs["pool_timeout"],
        )

        # 确保 kv_store.value 列为 LONGTEXT，避免 checkpoint 序列化数据被截断
        async with engine.begin() as conn:
            result = await conn.execute(
                text(
                    "SELECT COLUMN_TYPE FROM INFORMATION_SCHEMA.COLUMNS "
                    "WHERE TABLE_SCHEMA = :db AND TABLE_NAME = 'kv_store' AND COLUMN_NAME = 'value'"
                ),
                {"db": db_name},
            )
            row = result.fetchone()
            if row is None:
                await conn.execute(
                    text(
                        "CREATE TABLE IF NOT EXISTS kv_store ("
                        "`key` VARCHAR(512) PRIMARY KEY,"
                        "`value` LONGTEXT NOT NULL"
                        ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
                    )
                )
                logger.info(
                    "[JiuWenSwarmDeepAdapter] kv_store table created with value LONGTEXT"
                )
            elif str(row[0]).upper() != "LONGTEXT":
                await conn.execute(
                    text(
                        "ALTER TABLE kv_store MODIFY COLUMN `value` LONGTEXT NOT NULL"
                    )
                )
                logger.info(
                    "[JiuWenSwarmDeepAdapter] kv_store.value altered to LONGTEXT"
                )

        _shared_mysql_checkpoint_engine = engine
        return engine
    except Exception as exc:
        logger.error(
            "[JiuWenSwarmDeepAdapter] failed to create checkpoint MySQL engine: %s",
            exc,
        )
        raise


async def _build_postgresql_async_engine():
    """构建 / 复用 checkpoint PostgreSQL AsyncEngine。

    连接参数从 ``GATEWAY_DB_*`` 读取；池参数见 ``GATEWAY_DB_POOL_*``。
    进程内复用同一 engine，避免每个 agent 再建独立连接池。
    未配置 ``GATEWAY_DB_HOST`` 或非企业版时返回 None，由调用方决定是否回退 SQLite。
    配置了 ``GATEWAY_DB_HOST`` 但连接/初始化失败时抛出异常，避免静默回退到 SQLite。
    注意：SQLite 不扛并发，并发时会报：(sqlite3.OperationalError) disk I/O error
    """
    global _shared_postgresql_checkpoint_engine
    if not is_enterprise():
        return None
    if _shared_postgresql_checkpoint_engine is not None:
        return _shared_postgresql_checkpoint_engine
    db_host = os.getenv("GATEWAY_DB_HOST", "").strip()
    if not db_host:
        return None
    try:
        from sqlalchemy import text
        from openjiuwen_runtime.foundation.db.postgresql_handler import PostgreSQLHandler

        db_port = os.getenv("GATEWAY_DB_PORT", "5432").strip()
        db_user = os.getenv("GATEWAY_DB_USER", "postgres").strip()
        db_password = os.getenv("GATEWAY_DB_PASSWORD", "").strip()
        db_name = os.getenv("GATEWAY_DB_NAME", "openjiuwen_gateway").strip()
        pg_schema = os.getenv("GATEWAY_PG_SCHEMA", "public").strip() or "public"
        handler = PostgreSQLHandler(
            host=db_host,
            port=int(db_port),
            database=db_name,
            schema=pg_schema,
            user=db_user,
            password=db_password,
        )
        # init_database 幂等：确保目标库与 schema 存在（schema 存在是 search_path 生效的前提）
        await handler.init_database()
        await handler.connect()
        engine = handler.get_engine()
        logger.info(
            "[JiuWenSwarmDeepAdapter] checkpoint PostgreSQL engine created: %s:%s/%s schema=%s",
            db_host,
            db_port,
            db_name,
            pg_schema,
        )

        # 确保 kv_store.value 列为 TEXT，避免 checkpoint 序列化数据被截断
        async with engine.begin() as conn:
            result = await conn.execute(
                text(
                    "SELECT data_type FROM information_schema.columns "
                    "WHERE table_catalog = :db AND table_schema = :schema "
                    "AND table_name = 'kv_store' AND column_name = 'value'"
                ),
                {"db": db_name, "schema": pg_schema},
            )
            row = result.fetchone()
            if row is None:
                await conn.execute(
                    text(
                        "CREATE TABLE IF NOT EXISTS kv_store ("
                        "key VARCHAR(512) PRIMARY KEY,"
                        "value TEXT NOT NULL"
                        ")"
                    )
                )
                logger.info(
                    "[JiuWenSwarmDeepAdapter] kv_store table created with value TEXT"
                )
            elif str(row[0]).lower() != "text":
                await conn.execute(
                    text("ALTER TABLE kv_store ALTER COLUMN value TYPE TEXT")
                )
                logger.info(
                    "[JiuWenSwarmDeepAdapter] kv_store.value altered to TEXT"
                )

        _shared_postgresql_checkpoint_engine = engine
        return engine
    except Exception as exc:
        logger.error(
            "[JiuWenSwarmDeepAdapter] failed to create checkpoint PostgreSQL engine: %s",
            exc,
        )
        raise


def _reuse_shared_checkpointer() -> Any:
    checkpointer = _shared_checkpoint_checkpointer
    if checkpointer is not None:
        check_jsonl_migration(checkpointer)
        CheckpointerFactory.set_default_checkpointer(checkpointer)
    return checkpointer


def _record_shared_sqlite_checkpoint_path(
    checkpoint_type: str,
    conf: dict[str, Any],
) -> None:
    """Record the exact local SQLite path chosen for the process default."""
    global _shared_local_sqlite_checkpoint_path, _shared_local_sqlite_checkpoint_path_resolved
    is_local_sqlite = checkpoint_type == "persistence" and conf.get("db_type") == "sqlite"
    if is_local_sqlite and conf.get("db_client") is None:
        _shared_local_sqlite_checkpoint_path = Path(str(conf.get("db_path", "")))
    else:
        _shared_local_sqlite_checkpoint_path = None
    _shared_local_sqlite_checkpoint_path_resolved = True


async def ensure_persistent_checkpointer() -> Any:
    """Ensure the process-wide default checkpointer is initialized per configuration.

    Supports ``persistence`` (sqlite / MySQL / PostgreSQL, default), ``jsonl``,
    and ``in_memory`` via ``CHECKPOINT_TYPE`` / ``config.yaml``.

    Returns:
        The process-wide shared checkpointer instance (may be ``None`` only if
        initialization somehow left the singleton unset after a successful path;
        failures raise instead).
    """
    global _PERSISTENT_CHECKPOINTER_READY, _shared_checkpoint_checkpointer

    if _PERSISTENT_CHECKPOINTER_READY:
        return _reuse_shared_checkpointer()

    t_cp_start = time.perf_counter()
    lock = await _get_persistent_checkpointer_lock()
    acquired = False
    try:
        try:
            await lock.acquire()
        except RuntimeError as acquire_exc:
            logger.exception(
                "[JiuWenSwarmDeepAdapter] _PERSISTENT_CHECKPOINTER_LOCK acquire failed: %s "
                "(lock repr=%r, running_loop=%r)",
                acquire_exc,
                lock,
                asyncio.get_event_loop(),
            )
            raise
        acquired = True
        if _PERSISTENT_CHECKPOINTER_READY:
            return _reuse_shared_checkpointer()

        try:
            checkpoint_type = get_configured_checkpoint_type()
            checkpoint_path = Path(get_checkpoint_dir())
            conf = build_checkpointer_conf(
                checkpoint_type,
                checkpoint_path,
                tenant_scope=None,
            )
            await attach_enterprise_db_client_if_needed(
                checkpoint_type,
                conf,
            )
            _record_shared_sqlite_checkpoint_path(checkpoint_type, conf)

            checkpointer = await create_or_reuse_checkpointer(
                checkpoint_type,
                conf,
                base_dir=checkpoint_path,
            )
            # [PERF] 打点:包一层计时,定位每轮 checkpoint restore/save 的真实耗时
            import functools as _perf_ft

            def _perf_wrap_cp(_name, _fn):
                if not asyncio.iscoroutinefunction(_fn):
                    return _fn

                @_perf_ft.wraps(_fn)
                async def _timed(*args, **kwargs):
                    _t0 = time.perf_counter()
                    try:
                        return await _fn(*args, **kwargs)
                    finally:
                        logger.info(
                            "[PERF] checkpoint.%s ms=%.1f",
                            _name,
                            (time.perf_counter() - _t0) * 1000,
                        )

                return _timed

            for _cp_name in dir(checkpointer):
                if _cp_name.startswith("_"):
                    continue
                try:
                    _cp_attr = getattr(checkpointer, _cp_name)
                except Exception:  # noqa: BLE001
                    continue
                if callable(_cp_attr):
                    try:
                        setattr(checkpointer, _cp_name, _perf_wrap_cp(_cp_name, _cp_attr))
                    except Exception:  # noqa: BLE001
                        logger.debug(
                            "[JiuWenSwarmDeepAdapter] skip PERF wrap on checkpointer.%s",
                            _cp_name,
                            exc_info=True,
                        )
            _shared_checkpoint_checkpointer = checkpointer
            CheckpointerFactory.set_default_checkpointer(checkpointer)
            _PERSISTENT_CHECKPOINTER_READY = True
            logger.info(
                "[JiuWenSwarmDeepAdapter] checkpointer ready: type=%s %s elapsed_ms=%.1f",
                checkpoint_type,
                format_checkpointer_log_target(checkpoint_type, conf),
                (time.perf_counter() - t_cp_start) * 1000,
            )
        except CheckpointMigrationError as exc:
            logger.error("Checkpoint migration prevented shared JSONL initialization: %s", exc)
            raise
        except Exception as exc:
            logger.error(
                "[JiuWenSwarmDeepAdapter] fail to setup checkpoint due to: %s "
                "elapsed_ms=%.1f",
                exc,
                (time.perf_counter() - t_cp_start) * 1000,
            )
            raise RuntimeError("persistent checkpointer initialization failed") from exc
    finally:
        if acquired:
            lock.release()
    return _shared_checkpoint_checkpointer
