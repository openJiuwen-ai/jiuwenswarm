"""Persistent checkpointer singleton and MySQL/PostgreSQL engine helpers.

Module-level helpers with no adapter state (approach C).
"""

from __future__ import annotations

import asyncio
import logging
import os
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

from jiuwenswarm.common.config import get_config
from jiuwenswarm.common.utils import get_checkpoint_dir
from jiuwenswarm.edition import is_enterprise

logger = logging.getLogger(__name__)


DEFAULT_CHECKPOINT_TYPE = "persistence"
SUPPORTED_CHECKPOINT_TYPES: frozenset[str] = frozenset(
    {"persistence", "jsonl", "in_memory"}
)


class CheckpointMigrationError(RuntimeError):
    """The JSONL root cannot be made ready because migration did not finish."""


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
          ``in_memory``). Unsupported backend names fail fast with
          ``ValueError``.
        - ``CHECKPOINT_DB_TYPE`` selects the SQL engine *inside*
          ``type="persistence"`` (``sqlite`` | ``mysql`` | ``postgresql``) and is
          strictly ignored when ``type="jsonl"`` (or any non-persistence type).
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
_OWNED_SQLITE_CHECKPOINTERS: WeakValueDictionary[int, Any] = WeakValueDictionary()
_OWNED_SQLITE_CHECKPOINTERS_LOCK = threading.Lock()
_JSONL_CHECKPOINTER_BY_ROOT: dict[
    str, tuple[asyncio.AbstractEventLoop, Any, dict[str, Any]]
] = {}
_JSONL_CHECKPOINTER_INFLIGHT: dict[
    str, tuple[asyncio.AbstractEventLoop, asyncio.Future[Any]]
] = {}
_JSONL_MIGRATION_BLOCKED: set[Path] = set()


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
    """
    cp_type = (checkpoint_type or DEFAULT_CHECKPOINT_TYPE).strip().lower()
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
    _shared_checkpoint_checkpointer = None
    _PERSISTENT_CHECKPOINTER_READY = False
    _PERSISTENT_CHECKPOINTER_LOCK = None
    _PERSISTENT_CHECKPOINTER_LOCK_LOOP = None
    _shared_mysql_checkpoint_engine = None
    _shared_postgresql_checkpoint_engine = None
    _JSONL_CHECKPOINTER_BY_ROOT.clear()
    _JSONL_CHECKPOINTER_INFLIGHT.clear()
    _JSONL_MIGRATION_BLOCKED.clear()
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
