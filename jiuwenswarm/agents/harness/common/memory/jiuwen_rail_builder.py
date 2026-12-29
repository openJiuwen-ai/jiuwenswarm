# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Builder for the jiuwen builtin-memory variant — config-driven.

`memory.builtin.provider: jiuwen` swaps the builtin MemoryRail for a
`JiuwenMemoryRail` + `AgentMemoryMemoryProvider` pair. Both classes live
in site-packages (openjiuwen / jiuwen_memory_adapter) and are imported
lazily — a missing package disables the variant with a warning instead of
breaking startup. Any failure returns None — the main flow is never blocked
(same contract as external_memory_builder).

Two mount modes, picked by `memory.builtin.jiuwen.mode` (env
`JIUWEN_MEMORY_MODE`, default `sdk`):

- ``http``: provider is a network client to a remote agent-memory HTTP
  service at ``base_url`` (``POST /v1/<verb>``). ``api_key`` /
  ``identity_org`` / ``identity_user`` are http-only.
- ``sdk``: the agent-memory kernel is assembled **in-process**. Kernel config
  priority: (1) the two-level namespace dict inlined under
    ``memory.builtin.jiuwen.sdk`` in config.yaml (credential fields + markdown
    root are injected here, then passed as ``config_dict``); (2) if absent, the
  provider's **built-in agent-scenario default** (F09: document 真源 + shadow
  index + agent engine + agent_llm extractor — the serve-doc config hardcoded
  in the adapter, 2026-10-17). Either way the provider deep-merges the dict
    onto its built-in default via ``_merge_config_over_default()``. An eligible
    Web turn supplies its media settings and workspace binding as SDK globals.
    Shared session storage is authorized at first assembly for full-access configurations.

Config shape (config.yaml)::

    memory:
      engine: builtin                  # 内置路径放行（external 路径不再挂）
      builtin:
        provider: jiuwen               # '' / 缺省 = 原生 MemoryRail
        jiuwen:
          mode: sdk                    # http | sdk（缺省 sdk；env JIUWEN_MEMORY_MODE）
          base_url: http://127.0.0.1:8137   # http 模式：AgentMemory HTTP 服务
          api_key: ""                       # http 模式可选 Bearer
          user_id: "__default__"            # 内置 HTTP 的路由用户；默认以 developer 认证
          scope_id: "__default__"
          session_id: ""                    # Passed through; not the chat session ID
          agent_id: "main_agent"           # AgentMemory scope 的 agent 轴
          space: ""                         # 只认显式传入
          identity_org: "local"             # http 模式认证身份 org
          identity_user: "developer"        # 独立 HTTP 服务的认证用户
          session_end_extract: false        # uninit 时是否触发批量 EXTRACT（infer 模式下冗余）

Work/Code retain their existing mode switches and local-memory gate.
`memory.builtin.jiuwen.portal.enabled` only controls the management page.
"""

import asyncio
import hashlib
import json
import logging
import os
import time
from collections.abc import Callable, Iterator, Mapping, MutableMapping
from contextlib import AbstractContextManager, contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field, replace
from importlib.resources import files
from importlib.util import find_spec
from inspect import signature
from pathlib import Path
from typing import Any, Dict, Optional
from uuid import uuid4
from weakref import WeakValueDictionary

from jiuwenswarm.agents.harness.common.tools.multimodal_config import (
    get_enabled_multimodal_model_config,
    multimodal_model_enabled,
    resolve_multimodal_connection,
)
from jiuwenswarm.common import memory_config
from jiuwenswarm.common.coding_memory_paths import resolve_coding_memory_project_name

from .channel_access import (
    guard_document_memory_rail,
    memory_access_allowed,
    memory_tool_allowed,
)
from .config import _load_config, get_embed_config

logger = logging.getLogger(__name__)

_DEFAULT_BASE_URL = "http://127.0.0.1:8137"
_DEFAULT_USER = "__default__"
_DEFAULT_SCOPE = "__default__"
_DEFAULT_PROJECT = "default"
_DOCUMENT_TOOLS = {
    "agent_memory_read_md_file", "agent_memory_edit_md_file", "agent_memory_delete_md_file",
}
_PROJECT_TOOLS = _DOCUMENT_TOOLS | {
    "agent_memory_search", "agent_memory_conclude", "agent_memory_video_submit",
}
# Several SDK Rails ask the same provider to prefetch for one user message.
# Keep their shared result only for the current turn so a memory write can
# invalidate it before the next message is assembled.
_PREFETCH_DEDUPE_TTL_SECONDS = 2.0
_PREFETCH_DEDUPE_MAX_ENTRIES = 32


class _PrefetchDedupe:
    """Short-lived cache for an identical memory prefetch within one turn."""

    __slots__ = ("_ttl", "_max_entries", "_entries")

    def __init__(
        self,
        ttl: float = _PREFETCH_DEDUPE_TTL_SECONDS,
        max_entries: int = _PREFETCH_DEDUPE_MAX_ENTRIES,
    ) -> None:
        self._ttl = max(0.0, float(ttl))
        self._max_entries = max(1, int(max_entries))
        self._entries: dict[tuple[str, ...], tuple[float, str]] = {}

    def lookup(self, key: tuple[str, ...]) -> tuple[bool, str]:
        """Return ``(hit, value)``; an empty prefetch result is a valid hit."""
        entry = self._entries.get(key)
        if entry is None:
            return False, ""
        stored_at, value = entry
        if time.monotonic() - stored_at > self._ttl:
            self._entries.pop(key, None)
            return False, ""
        return True, value

    def store(self, key: tuple[str, ...], value: str) -> None:
        self._entries[key] = (time.monotonic(), value)
        overflow = len(self._entries) - self._max_entries
        if overflow > 0:
            oldest = sorted(self._entries, key=lambda item: self._entries[item][0])[:overflow]
            for item in oldest:
                self._entries.pop(item, None)

    def clear(self) -> None:
        self._entries.clear()


def get_builtin_memory_provider(config: Optional[Dict[str, Any]] = None) -> str:
    """Return `memory.builtin.provider` ('' when unset — native MemoryRail)."""
    cfg = config if config is not None else _load_config()
    return memory_config.get_builtin_memory_provider(cfg)


def is_jiuwen_builtin_memory(config: Optional[Dict[str, Any]] = None) -> bool:
    """True iff the builtin memory path should mount the jiuwen variant."""
    return get_builtin_memory_provider(config) == "jiuwen"


def get_jiuwen_builtin_config(config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Return the `memory.builtin.jiuwen` section ({} when absent)."""
    cfg = config if config is not None else _load_config()
    mem = (cfg or {}).get("memory", {}) if isinstance(cfg, dict) else {}
    builtin = mem.get("builtin", {}) if isinstance(mem, dict) else {}
    jiuwen = builtin.get("jiuwen", {}) if isinstance(builtin, dict) else {}
    return jiuwen if isinstance(jiuwen, dict) else {}


def get_jiuwen_builtin_mode(config: Optional[Dict[str, Any]] = None) -> str:
    """Resolve the built-in provider connection from the host configuration."""
    return resolve_jiuwen_memory_mode(get_jiuwen_builtin_config(config))


def resolve_jiuwen_memory_mode(settings: Mapping[str, Any]) -> str:
    """Resolve Local, explicit mode, legacy URL, then the SDK default."""
    if settings.get("connection") == "local":
        return "local"
    mode = str(settings.get("mode") or os.environ.get("JIUWEN_MEMORY_MODE", "")).strip().lower()
    if mode in {"local", "http", "sdk"}:
        return mode
    if mode:
        logger.warning("[JiuwenRailBuilder] unknown jiuwen mode %r, falling back to sdk", mode)
    elif str(settings.get("base_url") or os.environ.get("JIUWEN_MEMORY_BASE_URL", "")).strip():
        return "http"
    return "sdk"


def local_memory_install_id(settings: Mapping[str, Any]) -> str:
    """Read the installation ID required to use the Local transport."""
    install_id = settings.get("install_id")
    return install_id.strip() if isinstance(install_id, str) else ""


LOCAL_MEMORY_DEPENDENCY_ERROR = "The installed jiuwenmemory package does not support Swarm Local memory"


def supports_local_memory() -> bool:
    """Check the installed adapter and service capabilities without starting memory."""
    try:
        from jiuwen_memory_adapter.jiuwenswarm.agent_memory_provider import AgentMemoryMemoryProvider
        from jiuwen_memory_entry.local.install import swarm_installation_credentials_valid
        from jiuwen_memory_entry.local.client import ServiceClient

        return (
            callable(getattr(AgentMemoryMemoryProvider, "local_collective_membership", None))
            and callable(swarm_installation_credentials_valid)
            and callable(getattr(ServiceClient, "update_model_defaults", None))
            and find_spec("jiuwen_memory_entry.local") is not None
        )
    except ImportError:
        return False


def resolve_jiuwen_http_api_key(settings: Mapping[str, Any]) -> str:
    """Resolve the configured HTTP key or fall back to the plaintext environment value."""
    raw = settings.get("api_key")
    if not raw:
        return str(os.environ.get("JIUWEN_MEMORY_API_KEY", ""))
    from jiuwenswarm.common.security.base_crypto import get_crypto_provider

    value = str(raw)
    try:
        crypto = get_crypto_provider()
        return str(crypto.decrypt(value)) if crypto is not None else value
    except Exception:
        # Existing deployments may store plaintext instead of provider-specific ciphertext.
        return value


def _http_memory_options(config: dict[str, Any] | None) -> dict[str, Any]:
    if memory_config.external_memory_enabled():
        from .plugin import ExternalMemoryUnavailable, external_memory_options

        # Rebind from the current host, never from options supplied by a plugin.
        connection = external_memory_options(config or {})
        if connection is None:
            raise ExternalMemoryUnavailable("No valid external HTTP memory configuration")
        options = {key: connection[key] for key in ("base_url", "identity_org", "identity_user")}
        options["api_key"] = os.environ["JIUWEN_MEMORY_API_KEY"].strip()
        if connection.get("space"):
            options["trusted_headers"] = {
                "X-Org-Id": connection["identity_org"],
                "X-Principal-Type": "user",
                "X-Principal-Id": connection["identity_user"],
                "X-Space-Id": connection["space"],
            }
        return options
    settings = get_jiuwen_builtin_config(config)
    return {
        "base_url": str(settings.get("base_url") or os.environ.get("JIUWEN_MEMORY_BASE_URL", "")).strip()
        or _DEFAULT_BASE_URL,
        "api_key": resolve_jiuwen_http_api_key(settings),
        "identity_org": str(settings.get("identity_org") or "local"),
        "identity_user": str(settings.get("identity_user") or "developer"),
    }


def _custom_sdk_config_dict(j: Dict[str, Any]) -> Dict[str, Any]:
    """Return the full two-level namespace dict inlined in config.yaml ({} when unset).

    ``memory.builtin.jiuwen.sdk`` holds the complete agent-memory assembly config
    (globals + per-namespace instance maps, same shape as config.serve-doc.yml).
    Returns a shallow copy without the legacy ``config_path`` key.
    """
    sdk = j.get("sdk") if isinstance(j.get("sdk"), dict) else {}
    return {k: v for k, v in sdk.items() if k != "config_path"}


def get_jiuwen_memory_scope(config: dict[str, Any] | None = None) -> dict[str, str]:
    """Resolve the shared document-memory scope independently of runtime Agent names."""
    config = get_jiuwen_builtin_config(config)
    session_id = config.get("session_id")
    return {
        "org": str(config.get("scope_id") or _DEFAULT_SCOPE),
        "space": str(config.get("space") or ""),
        "user": str(config.get("user_id") or _DEFAULT_USER),
        "agent": str(config.get("agent_id") or "main_agent"),
        "session": str(session_id) if session_id is not None else "",
    }


def _session_import_binding(config: dict[str, Any]) -> dict[str, Any] | None:
    """Bind the current user's sessions tree before any individual upload exists."""
    from jiuwenswarm.common.paths import get_agent_sessions_dir

    try:
        root = get_agent_sessions_dir().expanduser().resolve()
        if root == root.parent or str(root).startswith(("//", "\\\\")):
            return None
        root.mkdir(parents=True, exist_ok=True)
        return {"scope": get_jiuwen_memory_scope(config), "root": str(root)}
    except (OSError, ValueError, RuntimeError):
        logger.warning("[JiuwenRailBuilder] session directory unavailable for media import")
        return None


def get_collective_memory_owner(config: dict[str, Any]) -> tuple[str, str, str]:
    from jiuwenswarm.server.runtime.managed_memory_http import managed_memory_http

    owner = managed_memory_http.collective_owner()
    if owner is not None:
        return owner
    scope = get_jiuwen_memory_scope(config)
    if get_jiuwen_builtin_mode(config) == "sdk":
        return scope["org"], scope["space"], scope["user"]
    options = _http_memory_options(config)
    return options["identity_org"], scope["space"], options["identity_user"]


def _runtime_model_block(runtime_config: dict[str, Any], model_type: str) -> dict[str, Any]:
    models = runtime_config.get("models") if isinstance(runtime_config, dict) else None
    if isinstance(models, dict):
        block = models.get(model_type)
        return block if isinstance(block, dict) else {}
    if not isinstance(models, list):
        return {}
    for item in models:
        if isinstance(item, dict) and isinstance(item.get(model_type), dict):
            return item[model_type]
    return {}


def _resolved_memory_model_deployed(runtime_config: dict[str, Any], model_type: str) -> bool:
    """Return whether resolved yaml still marks memory media as deployed.

    Web tools need a complete enabled model. Memory import roots only need a
    resolved model name after ``config.yaml`` interpolation. Explicit
    ``enabled: false`` still turns the capability off. Process env is not a
    runtime source.
    """
    from jiuwenswarm.enterprise import is_enterprise

    if not isinstance(runtime_config, dict):
        return False
    name = str(resolve_multimodal_connection(runtime_config, model_type).get("model_name") or "").strip()
    if not name or name.startswith("${"):
        return False
    if is_enterprise():
        return False
    if multimodal_model_enabled(runtime_config, model_type):
        return True
    return "enabled" not in _runtime_model_block(runtime_config, model_type)


def get_jiuwen_sdk_media_globals(
    config: dict[str, Any],
    runtime_config: dict[str, Any],
    *,
    workspace: str | None,
    agent_name: str | None,
    session_upload_root: Path | None = None,
    allow_session_uploads: bool = False,
) -> dict[str, Any]:
    """Forward media settings and bind stable session storage to the memory scope.

    ``agent_name`` is compatibility-only. ``session_upload_root`` retains the old
    caller opt-in, but its path is never used to choose the authorized parent.
    """
    del agent_name
    video = get_enabled_multimodal_model_config(runtime_config, "video")
    audio = get_enabled_multimodal_model_config(runtime_config, "audio")
    has_web_models = bool(video or audio)
    jiuwen = get_jiuwen_builtin_config(config)
    sdk_globals = _custom_sdk_config_dict(jiuwen).get("globals")
    settings = sdk_globals if isinstance(sdk_globals, dict) else {}
    configured_roots = settings.get("local_media_roots")
    env_roots = os.getenv("JIUWEN_MEMORY_VIDEO_ROOTS", "").strip()
    deployed_roots = configured_roots or env_roots
    deployed_video = any((
        settings.get("video_model"), settings.get("asr_model"),
        _resolved_memory_model_deployed(runtime_config, "video"),
        _resolved_memory_model_deployed(runtime_config, "audio"),
    ))
    if not has_web_models and not deployed_video:
        return {}

    globals_config: dict[str, Any] = {}
    if workspace and has_web_models and not deployed_roots:
        try:
            root = Path(workspace).expanduser()
            if root.is_absolute():
                root = root.resolve(strict=True)
                if root != root.parent and not str(root).startswith(("//", "\\\\")) and root.is_dir():
                    globals_config["local_media_roots"] = [
                        {"scope": get_jiuwen_memory_scope(config), "root": str(root)},
                    ]
        except (OSError, ValueError, RuntimeError):
            logger.debug("[JiuwenRailBuilder] workspace unavailable for media import")
    if allow_session_uploads or session_upload_root is not None:
        roots = deployed_roots or globals_config.get("local_media_roots", [])
        if isinstance(roots, str):
            try:
                roots = json.loads(roots)
            except json.JSONDecodeError:
                roots = None
        if isinstance(roots, list):
            binding = _session_import_binding(config)
            if binding is not None:
                globals_config["local_media_roots"] = roots if binding in roots else [*roots, binding]
    for prefix, model in (("video", video), ("asr", audio)):
        if not model:
            continue
        globals_config.update({
            f"{prefix}_base_url": str(model.get("api_base") or model.get("base_url")).strip(),
            f"{prefix}_model": str(model.get("model_name") or model.get("model")).strip(),
            f"{prefix}_api_key": str(model.get("api_key") or "").strip(),
        })
    return globals_config


def _initial_sdk_media_globals(config: dict[str, Any]) -> dict[str, Any]:
    """Seed shared media configuration even when Code or Team initializes first."""
    permissions = config.get("permissions")
    allow_uploads = (
        isinstance(permissions, dict)
        and permissions.get("enabled") is False
        and permissions.get("mode") != "auto"
    )
    return get_jiuwen_sdk_media_globals(
        config, config, workspace=None, agent_name=None, allow_session_uploads=allow_uploads,
    )


def _inject_sdk_creds_and_root(
    cfg: Dict[str, Any],
    full_config: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Inject empty credential fields + markdown root into an inlined sdk dict.

    config.yaml 里 ``sdk.globals`` 的 ``llm_*`` / ``embedder_*`` 凭证与
    ``markdown_store.default.params.root`` 留空表示"用 jiuwenswarm 顶层真源"。
    空值若直接透传，会被 provider 的 ``_merge_config_over_default`` 深合并
    覆盖掉内置默认（``llm_base_url`` 变空、``root`` 变空 → md 落 cwd），
    所以这里把空字段就地填上真值：

    - LLM 凭证来自 ``models.defaults[is_default=true].model_client_config``
    - embedder 凭证来自顶层 ``embed.*``（strip ``/embeddings`` 后缀，避免 404）
    - markdown root 缺省 ``{user_workspace}/agent/workspace``
    """
    from .external_memory_builder import _jiuwenswarm_llm_creds, _strip_embeddings_suffix

    g = cfg.get("globals")
    if not isinstance(g, dict):
        g = {}
        cfg["globals"] = g

    llm = _jiuwenswarm_llm_creds(full_config) or {}
    embed = get_embed_config() or {}
    cred_defaults = {
        "llm_base_url": llm.get("base_url", ""),
        "llm_api_key": llm.get("api_key", ""),
        "llm_model": llm.get("model", ""),
        "embedder_base_url": _strip_embeddings_suffix(embed.get("base_url", "")),
        "embedder_api_key": embed.get("api_key", ""),
        "embedder_model": embed.get("model", ""),
    }
    for key, val in cred_defaults.items():
        if not g.get(key):
            g[key] = val

    md_ns = cfg.get("markdown_store")
    if isinstance(md_ns, dict):
        md_default = md_ns.get("default")
        if isinstance(md_default, dict):
            params = md_default.get("params")
            if isinstance(params, dict) and not params.get("root"):
                from jiuwenswarm.common.paths import get_agent_workspace_dir

                # 租户感知 agent 工作空间（未绑定= 默认租户根）；老平铺
                # <数据根>/agent/workspace 由 _archive_stock_memory_template 识别归档。
                params["root"] = str(get_agent_workspace_dir())
    return cfg


def _build_security_provider(org: str, user: str) -> Any:
    """进程内直连（sdk）模式的可信身份来源（mem2.0 P1-2 角色感知授权）。

    mem2.0 起身份不由业务 scope 自述——provider 只声明「要操作哪个 scope」，
    不能声明「我是谁」。进程内直连没有网络认证层，身份由本装配层（composition
    root）显式产出：actor 用 user 单主体（org=scope_id、user=user_id），
    ``role=USER`` 保留 org 硬边界；agent/session 维留空，在默认 ``USER_AGENT``
    主体路径下覆盖该 user 名下任意 agent（provider 的 ``bound_scope`` 把 target
    映射成 ``Scope(org=scope_id, user=user_id, agent=agent_id, session=session_id)``，
    与 actor 的 org/user 精确对齐）。

    安全类型走函数内 import——与文件头部约定的 lazy import 语义一致：缺包
    只影响 sdk 装配，不影响模块加载。
    """
    from datetime import UTC, datetime

    from jiuwen_memory.api import Scope, Surface
    from jiuwen_memory.common.security import new_request_context
    from jiuwen_memory.common.security.types import AuthContext, Role

    context = new_request_context(
        AuthContext(
            actor=Scope(org=org, user=user),
            role=Role.USER,
            credential_type="internal",
            auth_method="internal",
            authenticated_at=datetime.now(UTC),
        ),
        surface=Surface.INTERNAL,
    )
    return lambda: context


def _archive_stock_memory_template(markdown_root: str) -> None:
    """Retire only an unchanged bootstrap template before starting the SDK watcher."""
    from openjiuwen.harness.workspace.workspace import Workspace

    from jiuwenswarm.common.paths import (
        find_package_root,
        get_agent_workspace_dir,
        get_user_workspace_dir,
    )

    try:
        root = Path(markdown_root).expanduser().resolve()
        swarm_roots = {
            get_agent_workspace_dir().resolve(),
            (get_user_workspace_dir() / "agent" / "workspace").resolve(),
        }
        target = root / "memory" / "MEMORY.md"
        if root not in swarm_roots or not target.is_file() or target.resolve() != target:
            return

        templates = set()
        package_root = find_package_root()
        if package_root is not None:
            for language in ("ZH", "EN"):
                template = package_root / "resources/agent/workspace/memory" / f"MEMORY_{language}.md"
                if template.is_file():
                    templates.add(template.read_text(encoding="utf-8").strip())
        for language in ("cn", "en"):
            for node in Workspace.get_default_directory(language):
                if node["name"] == "memory":
                    templates.update(
                        child["default_content"].strip()
                        for child in node["children"]
                        if child["name"] == "MEMORY.md" and child.get("default_content")
                    )
        with target.open(encoding="utf-8") as memory_file:
            limit = max(map(len, templates), default=0) + 8
            content = memory_file.read(limit + 1)
        if len(content) <= limit and content.strip() in templates:
            target.rename(target.with_name(f".MEMORY.md.bootstrap-{uuid4().hex}.bak"))
    except (OSError, UnicodeError):
        logger.warning("[JiuwenRailBuilder] could not archive the stock memory template", exc_info=True)


def _validate_sdk_extraction(config: dict[str, Any]) -> None:
    """Reject the test echo backend when the default extractor expects model output."""
    sdk = _custom_sdk_config_dict(config)

    def component(section: str, name: str, fallback: str) -> dict[str, Any]:
        namespace = sdk.get(section)
        item = namespace.get(name) if isinstance(namespace, dict) else None
        return item if isinstance(item, dict) else {"target": item or fallback}

    extractor = component("extractor", "default", "agent_llm")
    if extractor.get("target", "agent_llm") not in ("agent_llm", "llm", "dynamic_llm", "entity_schema"):
        return
    params = extractor.get("params")
    llm_name = params.get("llm", "default") if isinstance(params, dict) else "default"
    if isinstance(llm_name, str) and component("llm", llm_name, llm_name).get("target") == "echo":
        raise ValueError(
            "Agent Memory SDK extraction requires a real model; "
            f"configure sdk.llm.{llm_name} with an OpenAI-compatible backend instead of echo."
        )


def _sdk_inline_config(
    config: dict[str, Any], *, shared_document_root: bool,
) -> dict[str, Any]:
    """Prepare SDK overrides without mutating the host's configuration."""
    inline = deepcopy(_custom_sdk_config_dict(config))
    if shared_document_root:
        # Work and Code share one document root, including USER.md.
        node = inline
        for key in ("markdown_store", "default", "params"):
            value = node.get(key)
            if value is None:
                value = {}
            elif key == "default" and isinstance(value, str):
                value = {"target": value}
            if not isinstance(value, dict):
                raise ValueError(f"SDK markdown_store configuration '{key}' must be a mapping")
            node[key] = value
            node = value
        node.setdefault("root", "")
        # Work and Code do not expose continuity. An older SDK config can still
        # start its single-writer registry, which prevents later sessions from
        # opening the same library. Leave the host config and registry data intact.
        inline.pop("continuity", None)
    return inline


@dataclass(frozen=True)
class MemoryRailSpec:
    """Fresh scene-specific assembly options; no provider or Rail instances are cached."""

    rail_factory: Callable[..., Any]
    provider_options: dict[str, Any] = field(default_factory=dict)
    rail_options: dict[str, Any] = field(default_factory=dict)


def _work_memory_spec(settings: Mapping[str, Any], project: str) -> MemoryRailSpec:
    from openjiuwen.harness.rails import JiuwenMemoryRail
    from openjiuwen.harness.rails.memory import jiuwen_memory_rail as memory_module

    class SwarmJiuwenMemoryRail(JiuwenMemoryRail):
        """Route turn callbacks and tool defaults using the bound project path."""

        PREFETCH_TIMEOUT = 6.0
        MAX_PENDING_SYNCS = 16

        def __init__(self, provider: Any, **kwargs: Any) -> None:
            super().__init__(provider, **kwargs)
            self._closing = False
            self._sync_lock = asyncio.Lock()
            self._pending_syncs: set[asyncio.Task[None]] = set()

        async def after_invoke(self, ctx: Any) -> None:
            if not self._initialized or not self._available:
                return
            completed = self._turn_buffer.finish(ctx)
            if completed is None:
                return
            if self._closing:
                logger.warning("[JiuwenRailBuilder] memory rail closing; skipping turn extraction")
                return
            if len(self._pending_syncs) >= self.MAX_PENDING_SYNCS:
                logger.warning("[JiuwenRailBuilder] memory sync backlog full; skipping turn extraction")
                return

            if not memory_access_allowed(write=True):
                return
            query, output = completed
            # Capture the project now. The next invocation may change it
            # while this turn waits for its background write.
            project = self._resolve_project(ctx)
            task = asyncio.create_task(self._sync_completed_turn(query, output, project))
            self._pending_syncs.add(task)
            task.add_done_callback(self._pending_syncs.discard)

        async def _sync_completed_turn(self, query: str, output: str, project: str | None) -> None:
            async with self._sync_lock:
                if self._sync_consecutive_failures >= getattr(memory_module, "_SYNC_BREAKER_THRESHOLD", 5):
                    if time.monotonic() < self._sync_breaker_until:
                        return
                    self._sync_consecutive_failures = 0
                try:
                    await asyncio.wait_for(
                        self._provider.sync_turn(
                            query, output,
                            user_id=self._user_id,
                            scope_id=self._scope_id,
                            agent_id=self._agent_id,
                            session_id=self._session_id,
                            project=project,
                        ),
                        timeout=getattr(memory_module, "_SYNC_TURN_TIMEOUT", 130.0),
                    )
                except asyncio.TimeoutError:
                    self._record_sync_failure(
                        f"sync_turn timed out after {getattr(memory_module, '_SYNC_TURN_TIMEOUT', 130.0)}s"
                    )
                except Exception as exc:
                    self._record_sync_failure(str(exc))
                else:
                    self._sync_consecutive_failures = 0

        async def drain_pending_syncs(self, *, timeout: float = 10.0) -> None:
            self._closing = True
            tasks = tuple(self._pending_syncs)
            if not tasks:
                return
            try:
                await asyncio.wait_for(
                    asyncio.shield(asyncio.gather(*tasks, return_exceptions=True)), timeout=timeout,
                )
            except asyncio.TimeoutError:
                logger.warning(
                    "[JiuwenRailBuilder] memory drain timed out; cancelling %s unfinished syncs",
                    sum(not task.done() for task in tasks),
                )
            finally:
                # Settle cancellation before the host shuts down the provider.
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

        def uninit(self, agent: Any) -> None:
            self._closing = True
            if self._pending_syncs:
                logger.warning(
                    "[JiuwenRailBuilder] cancelling %s pending memory syncs on unload",
                    len(self._pending_syncs),
                )
            for task in self._pending_syncs:
                task.cancel()
            super().uninit(agent)

        @staticmethod
        def _resolve_project_from_agent(agent: Any) -> str | None:
            project_dir = getattr(agent, "_jiuwenswarm_memory_project_dir", None)
            if isinstance(project_dir, str) and project_dir.strip():
                return resolve_coding_memory_project_name(project_dir)
            return None

        def _resolve_project(self, ctx: Any) -> str | None:
            return self._resolve_project_from_agent(getattr(ctx, "agent", None))

    return MemoryRailSpec(
        guard_document_memory_rail(SwarmJiuwenMemoryRail),
        provider_options={"project": project, "collective_coordinates": {"project": project}},
        rail_options={"session_end_extract": bool(settings.get("session_end_extract", False))},
    )


def _coding_memory_spec(_settings: Mapping[str, Any], project: str) -> MemoryRailSpec:
    from openjiuwen.harness.rails import JiuwenMemoryCodingRail

    return MemoryRailSpec(
        guard_document_memory_rail(JiuwenMemoryCodingRail),
        provider_options={"scene": "code", "project": project, "collective_coordinates": {"project": project}},
    )


@dataclass
class _PersonalDailyTurn:
    text: str
    requested: bool = False
    token: str = field(default_factory=lambda: uuid4().hex)


def _with_personal_daily(base: type) -> tuple[type, Callable[[], str]]:
    """Bind the user's own words to this Rail and invocation, including concurrent calls."""
    from openjiuwen.harness.rails import JiuwenMemoryRail
    from .forbidden import contains_forbidden_memory_content

    current = ContextVar[_PersonalDailyTurn | None]("personal_daily_turn", default=None)
    key = f"personal_daily_{uuid4().hex}"
    active: dict[str, _PersonalDailyTurn] = {}
    # Core reuses the same turn across interrupts. Track its identity without
    # extending the lifetime of cancelled, expired or superseded turns.
    private_turns: WeakValueDictionary[int, Any] = WeakValueDictionary()

    @dataclass
    class PrivateTurnBuffer:
        turns: Any

        def finish_sources(self, ctx: Any, *, on_output: Callable[[str], None] | None = None) -> list:
            # Keep Core's pause/finish lifecycle, but never attach the private
            # answer to a separate accepted task delivery via on_output.
            self.turns.finish(ctx)
            return []

    def run_extra(ctx: Any) -> Mapping[str, Any]:
        run = getattr(ctx.inputs, "run_context", None) or ctx.extra.get("run_context")
        extra = run.get("extra") if isinstance(run, Mapping) else getattr(run, "extra", None)
        return extra if isinstance(extra, Mapping) else {}

    def source() -> str:
        turn = current.get()
        if turn is None or not memory_access_allowed(write=True):
            return ""
        turn.requested = True
        return turn.text

    class WorkTeamRail(base):
        async def before_invoke(self, ctx: Any) -> None:
            current.set(None)
            await super().before_invoke(ctx)
            if JiuwenMemoryRail.is_background_run(ctx) or not memory_access_allowed(write=True):
                return
            extra = run_extra(ctx)
            if extra.get("raw_query_origin") != "human":
                return
            text = extra.get("raw_query")
            if isinstance(text, str) and text.strip() and not contains_forbidden_memory_content(text):
                turn = _PersonalDailyTurn(text)
                ctx.extra[key] = turn
                if isinstance(extra, MutableMapping):
                    extra[key] = turn.token
                    active[turn.token] = turn
                current.set(turn)

        async def before_task_iteration(self, ctx: Any) -> None:
            # NativeHarness runs the tool loop in a separate task. Use the token
            # in run_context to rebind the outer turn, including its requested flag.
            current.set(None)
            await super().before_task_iteration(ctx)
            extra = run_extra(ctx)
            token = extra.get(key)
            turn = active.get(token) if isinstance(token, str) else None
            if (turn and not JiuwenMemoryRail.is_background_run(ctx)
                    and extra.get("raw_query_origin") == "human" and extra.get("raw_query") == turn.text):
                current.set(turn)

        async def after_task_iteration(self, ctx: Any) -> None:
            current.set(None)
            await super().after_task_iteration(ctx)

        def _submit_finished_turn(self, owner: Any, ctx: Any) -> None:
            logical = ctx.extra.get(owner.turns._context_key)
            invocation = ctx.extra.get(key)
            private = invocation is not None and invocation.requested
            if private and logical is not None:
                private_turns[id(logical)] = logical
            if private or id(logical) in private_turns:
                # Only this callback sees the private view. Core still handles
                # independent deliveries and other concurrent invocations.
                owner = replace(owner, turns=PrivateTurnBuffer(owner.turns))
            super()._submit_finished_turn(owner, ctx)

        async def after_invoke(self, ctx: Any) -> None:
            current.set(None)
            try:
                await super().after_invoke(ctx)
            finally:
                turn = ctx.extra.pop(key, None)
                if turn:
                    active.pop(turn.token, None)
                    turn.text = ""  # Revoke the source in inherited task contexts, too.
                    extra = run_extra(ctx)
                    if isinstance(extra, MutableMapping) and extra.get(key) == turn.token:
                        extra.pop(key)

    return WorkTeamRail, source


def _team_memory_spec(settings: Mapping[str, Any], project: str) -> MemoryRailSpec:
    from openjiuwen.harness.rails import JiuwenTeamMemoryRail
    from .forbidden import contains_forbidden_memory_content

    binding = settings.get("_team_binding") or {}
    if not binding.get("team"):
        raise ValueError("Team scene requires host-bound coordinates")
    coordinates = {"team": binding["team"]}
    if project:
        coordinates["project"] = project
    if binding.get("group"):
        coordinates["group"] = binding["group"]
    rail = JiuwenTeamMemoryRail
    options: dict[str, Any] = {
        "scene": "team", "project": project, "collective_coordinates": coordinates,
        "member": binding.get("member", ""), "sidebar": binding.get("sidebar", ""),
    }
    if binding.get("ordinary_project"):
        rail, source = _with_personal_daily(rail)
        options.update(ordinary_project=binding["ordinary_project"], personal_daily_source=source)
    return MemoryRailSpec(
        guard_document_memory_rail(rail),
        provider_options=options,
        rail_options={"content_allowed": lambda text: not contains_forbidden_memory_content(text)},
    )


SCENE_FACTORIES: dict[str, Callable[[Mapping[str, Any], str], MemoryRailSpec]] = {
    "agent": _work_memory_spec,
    "code": _coding_memory_spec,
    "team": _team_memory_spec,
}


def load_memory_config() -> Dict[str, Any]:
    """Return the active Swarm memory configuration."""
    return _load_config()


def memory_connection_options(config, *, sdk_media_globals=None, security_provider_factory=None):
    settings = get_jiuwen_builtin_config(config)
    mode = get_jiuwen_builtin_mode(config)
    if mode == "local":
        install_id = local_memory_install_id(settings)
        if not install_id:
            raise ValueError("Connect Swarm to Local memory with jiuwen-memory connect jiuwenswarm")
        if not supports_local_memory():
            raise ValueError(LOCAL_MEMORY_DEPENDENCY_ERROR)
        return {"connection": "local", "install_id": install_id, "local_scene": True}, None
    if mode == "http":
        from jiuwenswarm.server.runtime.managed_memory_http import managed_memory_http

        options = _http_memory_options(config)
        if managed_memory_http.owns_url(options["base_url"]):
            return {**options, "managed_http": True}, None
        return options, None

    from .document_runtime_holder import DOCUMENT_RUNTIME_HOLDER

    scope = get_jiuwen_memory_scope(config)
    inline = _sdk_inline_config(settings, shared_document_root=True)
    if inline:
        _inject_sdk_creds_and_root(inline, config)
    markdown = inline.get("markdown_store")
    store = markdown.get("default") if isinstance(markdown, dict) else None
    params = store.get("params") if isinstance(store, dict) else None
    root = params.get("root") if isinstance(params, dict) else None
    # An explicit empty mapping preserves the caller's local/sandbox gate.
    if sdk_media_globals is None:
        full_config = config if config is not None else _load_config()
        sdk_media_globals = _initial_sdk_media_globals(full_config or {})
    if sdk_media_globals:
        inline.setdefault("globals", {}).update(deepcopy(sdk_media_globals))
    return {
        "document_runtime_holder": DOCUMENT_RUNTIME_HOLDER,
        "config_dict": inline or None,
        "security_provider": (security_provider_factory() if security_provider_factory is not None
                              else _build_security_provider(scope["org"], scope["user"])),
    }, str(root) if root else None


def memory_provider_identity(config: dict[str, Any], agent_name: str | None = None) -> dict[str, str]:
    """Use the existing memory identity, independently of runtime Agent names."""
    del agent_name
    scope = get_jiuwen_memory_scope(config)
    return {
        "scope_id": scope["org"], "user_id": scope["user"], "agent_id": scope["agent"],
        "session_id": scope["session"], "space": scope["space"],
    }


def memory_portal_options(config: dict[str, Any] | None) -> dict[str, Any]:
    """Forward Portal options without assigning ports or per-session instance IDs."""
    return {"enabled": memory_config.is_memory_portal_enabled(config)}


def memory_portal_configuration(config: dict[str, Any]) -> str:
    """Match connection settings independently of the Portal visibility switch."""
    from jiuwenswarm.common.paths import get_user_workspace_dir

    payload = {
        "home": str(get_user_workspace_dir()),
        "provider": get_builtin_memory_provider(config),
        "memory": jiuwen_builtin_config_fingerprint(config),
    }
    if is_jiuwen_builtin_memory(config) and get_jiuwen_builtin_mode(config) == "sdk":
        inline = _sdk_inline_config(get_jiuwen_builtin_config(config), shared_document_root=True)
        payload["sdk"] = _inject_sdk_creds_and_root(inline, config)
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


def _normalize_legacy_tool_error(result: str) -> str:
    """Mark the error-only response from older memory providers as a failed tool call."""
    try:
        payload = json.loads(result)
    except (TypeError, json.JSONDecodeError):
        return result
    if isinstance(payload, dict) and payload.keys() == {"error"}:
        error = payload["error"]
        if isinstance(error, str) and error.strip():
            return json.dumps({"success": False, "error": error}, ensure_ascii=False)
    return result


def trusted_http_client(options: dict[str, Any], binding: dict[str, str]) -> Any:
    """Bind the authenticated host identity to data and roster calls alike."""
    from jiuwen_memory_adapter.jiuwenswarm.agent_memory_provider import _HttpClient

    from jiuwenswarm.common.team_memory_binding import user_collective_key

    headers = options["trusted_headers"]
    host_project = binding.get("project") if not binding.get("team") else None

    class TrustedHttpClient(_HttpClient):
        def collective_request(self, coordinates: dict[str, str]) -> AbstractContextManager[None]:
            # Match ordinary project names in the adapter. Only the collective request
            # uses the same user-qualified key as Cluster enrollment.
            if host_project:
                if coordinates != {"project": host_project}:
                    raise ValueError("Collective request outside the host project")
                coordinates = {"project": user_collective_key(options["identity_user"], host_project)}
            return super().collective_request(coordinates)

        async def prefetch_long_term_summary(
            self, scope: Any, target: str, project: str, coordinates: Mapping[str, str],
        ) -> str:
            # A project supplement must not replace the user's own Markdown summary.
            if host_project and target == "project":
                return await super().prefetch_long_term_summary(scope, "", host_project, {})
            return await super().prefetch_long_term_summary(scope, target, project, coordinates)

        async def _post(self, path: str, **kwargs: Any) -> Any:
            # The adapter normally sends a manager ID for roster calls. Only the
            # server may assume that role after checking the user's membership scope.
            kwargs["headers"] = {**(kwargs.get("headers") or {}), **headers}
            return await super()._post(path, **kwargs)

    client = TrustedHttpClient(
        options["base_url"], api_key=options["api_key"],
        identity_org=options["identity_org"], identity_user=options["identity_user"],
        managed_http=True,  # Preserve the host session instead of substituting the user ID.
    )
    if binding.get("team"):
        client.bind_collective_coordinates(binding)
    return client


def _managed_http_client(options: dict[str, Any], coordinates: dict[str, str]) -> Any:
    from jiuwen_memory_adapter.jiuwenswarm.agent_memory_provider import _HttpClient

    from jiuwenswarm.server.runtime.managed_memory_http import managed_memory_http

    base_url = options["base_url"]

    class ManagedHttpClient(_HttpClient):
        """Wrap the transport where the adapter creates it, before the first request."""

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self._transport: Any = None
            super().__init__(*args, **kwargs)

        @property
        def _http(self) -> Any:
            return self._transport

        @_http.setter
        def _http(self, transport: Any) -> None:
            # Keep the transport available for shutdown if the listener has changed.
            self._transport = transport
            if transport is not None:
                self._transport = managed_memory_http.coordinate_writes(base_url, transport)

    kwargs = {key: options[key] for key in ("api_key", "identity_org", "identity_user") if key in options}
    if "managed_http" in signature(_HttpClient).parameters:
        kwargs["managed_http"] = True
    client = ManagedHttpClient(base_url, **kwargs)
    bind_coordinates = getattr(client, "bind_collective_coordinates", None)
    if coordinates.get("team") and callable(bind_coordinates):
        bind_coordinates(coordinates)
    return client


def _instantiate_memory_provider(
    config: dict[str, Any] | None, *, options: dict[str, Any], markdown_root: str | None,
    scene: str, provider_options: dict[str, Any], agent_id: str, space: str | None = None,
    host_session_id: str = "",
) -> Any:
    """Share the existing Swarm provider behavior between Rails and Portal."""
    from jiuwen_memory_adapter.jiuwenswarm.agent_memory_provider import AgentMemoryMemoryProvider

    from .portal_registry import provider_registry

    config = config if config is not None else _load_config()
    portal = memory_portal_options(config)
    configuration = memory_portal_configuration(config)
    scope = get_jiuwen_memory_scope(config)
    default_project = _DEFAULT_PROJECT
    if scene == "code" or options.get("trusted_headers"):
        default_project = provider_options.get("project") or _DEFAULT_PROJECT
    if options.get("trusted_headers") and scene != "team" and scope["session"]:
        # Session-bound readers cannot access a sessionless collective.
        provider_options = {k: v for k, v in provider_options.items() if k != "collective_coordinates"}

    local_turn: ContextVar[tuple[str, str] | None] = ContextVar("swarm_memory_turn", default=None)

    class SwarmMemoryProvider(AgentMemoryMemoryProvider):
        """Apply Swarm's default project across the JiuwenMemory provider API."""

        def _local_turn_kwargs(self, kwargs: dict[str, Any]) -> None:
            turn = local_turn.get()
            if turn is not None:
                kwargs["host_session_id"], kwargs["event_id"] = turn

        def _memory_turn(self, ctx: Any) -> tuple[str, str] | None:
            return ctx.extra.get(f"swarm_memory_turn:{id(self)}")

        @staticmethod
        def _host_session_id(ctx: Any) -> str:
            from openjiuwen.core.session import get_current_session

            session = getattr(ctx, "session", None) or get_current_session()
            get_session_id = getattr(session, "get_session_id", None)
            session_id = get_session_id() if callable(get_session_id) else None
            return str(session_id or getattr(ctx.inputs, "conversation_id", None) or "")

        def enter_memory_turn(self, ctx: Any, *, create: bool = False) -> None:
            key = f"swarm_memory_turn:{id(self)}"
            turn = self._memory_turn(ctx)
            if turn is None and create:
                session_id = self._host_session_id(ctx)
                if session_id:
                    turn = (session_id, uuid4().hex)
                    ctx.extra[key] = turn
            local_turn.set(turn)

        @contextmanager
        def memory_model_turn(self, ctx: Any) -> Iterator[None]:
            # Bridged model callbacks have their own ctx and inherit the outer task's context.
            turn = self._memory_turn(ctx)
            current = local_turn.get()
            if turn is None and current is not None and current[0] == self._host_session_id(ctx):
                turn = current
            token = local_turn.set(turn)
            try:
                yield
            finally:
                local_turn.reset(token)

        def leave_memory_turn(self, ctx: Any) -> None:
            ctx.extra.pop(f"swarm_memory_turn:{id(self)}", None)
            local_turn.set(None)

        def _ensure_client(self) -> Any:
            if self._client is None:
                coordinates = provider_options.get("collective_coordinates") or {}
                if options.get("trusted_headers"):
                    self._client = trusted_http_client(options, coordinates)
                elif options.get("managed_http"):
                    self._client = _managed_http_client(options, coordinates)
            return super()._ensure_client()

        async def initialize(self, **kwargs: Any) -> None:
            was_initialized = self.is_initialized
            if markdown_root:
                _archive_stock_memory_template(markdown_root)
            try:
                await super().initialize(**kwargs)
            except (AttributeError, RuntimeError):
                if options.get("managed_http"):
                    await self.shutdown()
                raise
            if self.is_initialized and not was_initialized and options.get("connection") == "local":
                from jiuwenswarm.common.config import get_config
                from jiuwenswarm.server.runtime.managed_memory_http import managed_memory_http

                try:
                    host_config = await asyncio.to_thread(get_config)
                    managed_memory_http.schedule_default_model(host_config)
                except Exception as exc:  # Model updates must not prevent memory use.
                    logger.warning("Local memory model scheduling failed (%s)", type(exc).__name__)
            if self.is_initialized and scene != "team" and portal.get("enabled", True):
                bound = self.bound_scope()
                expected = get_jiuwen_memory_scope(config)
                if bound.agent == expected["agent"] and bound.session == expected["session"]:
                    provider_registry.register(self, configuration, expected["agent"])

        async def shutdown(self) -> None:
            provider_registry.unregister(self)
            await super().shutdown()

        def _video_tools_enabled(self) -> bool:
            if not markdown_root or not self.is_available():
                return super()._video_tools_enabled()
            # The shared SDK lease delegates the capability check to its runtime client.
            try:
                return self._ensure_client().supports_video_ingest()
            except Exception as exc:
                logger.warning("Video tool capability discovery failed: %s", type(exc).__name__)
                return False

        def get_tool_schemas(self) -> list[dict[str, Any]]:
            schemas = deepcopy(super().get_tool_schemas())
            continuity_guidance = ""
            if options.get("connection") == "local":
                try:
                    continuity_guidance = files("jiuwenswarm").joinpath(
                        "resources/agent/workspace/memory/continuity_task.md"
                    ).read_text(encoding="utf-8").strip()
                except (OSError, ModuleNotFoundError) as exc:
                    logger.warning(
                        "[JiuwenRailBuilder] continuity task guidance unavailable: %s",
                        type(exc).__name__,
                    )
                    continuity_guidance = ""
            for schema in schemas:
                if (
                    continuity_guidance
                    and schema.get("name") == "agent_memory_continuity_task"
                ):
                    description = schema.get("description", "").strip()
                    if description:
                        description += "\n\n"
                    schema["description"] = f"{description}{continuity_guidance}"
                project = schema.get("parameters", {}).get("properties", {}).get("project")
                if schema.get("name") in _PROJECT_TOOLS and isinstance(project, dict):
                    project["description"] = (
                        "Omit to use the current Swarm project (or default when no project is selected). "
                        "Only specify a project coordinate to target a different stored memory group."
                    )
            return schemas

        def _prefetch_dedupe(self) -> _PrefetchDedupe:
            cache = getattr(self, "_swarm_prefetch_dedupe", None)
            if cache is None:
                cache = _PrefetchDedupe()
                self._swarm_prefetch_dedupe = cache
            return cache

        def _prefetch_generation(self) -> int:
            generation = getattr(self, "_swarm_prefetch_generation", 0)
            return generation if isinstance(generation, int) else 0

        @staticmethod
        def _prefetch_key(
            generation: int, query: str, kwargs: dict[str, Any],
        ) -> tuple[str, ...] | None:
            # Every kwarg can change the recall path (``background`` skips the
            # project supplement, ``top_k`` changes the hit list, ``scope``
            # selects another tenant). Serialize them all instead of guessing.
            try:
                extra = json.dumps(kwargs, ensure_ascii=False, sort_keys=True, default=repr)
            except (TypeError, ValueError):
                return None
            if len(extra) > 2048:
                return None
            return (str(generation), str(query), extra)

        def _invalidate_prefetch(self) -> None:
            # A write started before an in-flight prefetch must prevent that
            # prefetch from repopulating the cache after it returns.
            self._swarm_prefetch_generation = self._prefetch_generation() + 1
            cache = getattr(self, "_swarm_prefetch_dedupe", None)
            if cache is not None:
                cache.clear()

        async def prefetch(self, query: str, **kwargs: Any) -> str:
            if not memory_access_allowed():
                return ""
            if options.get("connection") == "local":
                self._local_turn_kwargs(kwargs)
            kwargs["project"] = default_project if scene == "code" else kwargs.get("project") or default_project
            generation = self._prefetch_generation()
            cache = self._prefetch_dedupe()
            key = self._prefetch_key(generation, query, kwargs)
            if key is not None:
                hit, value = cache.lookup(key)
                if hit:
                    return value
            result = await super().prefetch(query, **kwargs)
            if key is not None and self._prefetch_generation() == generation:
                cache.store(key, result)
            if scene == "team":
                event_id = str(kwargs.get("event_id", ""))
                logger.info(
                    "[TeamMemoryTrace] recall_done connection=%s session_id=%s turn_id=%s "
                    "project=%s context_present=%s",
                    "local" if options.get("connection") == "local" else "http",
                    kwargs.get("host_session_id") or kwargs.get("session_id") or "",
                    event_id[:8], kwargs.get("project") or "", bool(result and result.strip()),
                )
            return result

        async def sync_turn(self, user_msg: str, assistant_msg: str, **kwargs: Any) -> dict | None:
            if not memory_access_allowed(write=True):
                return None
            try:
                if options.get("connection") == "local":
                    self._local_turn_kwargs(kwargs)
                if scene == "team":
                    from .forbidden import contains_forbidden_memory_content
                    if host_session_id:
                        kwargs["host_session_id"] = host_session_id
                    sources = kwargs.get("sources") or [
                        {"id": role, "role": role, "text": text}
                        for role, text in (("user", user_msg), ("assistant", assistant_msg)) if text.strip()
                    ]
                    source_text = "\n".join(
                        item["text"] for item in sources if isinstance(item, dict) and isinstance(item.get("text"), str)
                    )
                    if contains_forbidden_memory_content("\n".join((user_msg, assistant_msg, source_text))):
                        logger.info(
                            "[TeamMemoryTrace] sync_skipped reason=sensitive_content session_id=%s "
                            "turn_id=%s source_count=%s",
                            kwargs.get("host_session_id") or kwargs.get("session_id") or "",
                            str(kwargs.get("event_id", ""))[:8], len(sources),
                        )
                        return None
                    kwargs["sources"] = sources
                kwargs["project"] = default_project if scene == "code" else kwargs.get("project") or default_project
                if scene != "team":
                    return await super().sync_turn(user_msg, assistant_msg, **kwargs)
                roles = sorted({
                    source.get("role") for source in sources
                    if isinstance(source, dict) and isinstance(source.get("role"), str)
                })
                logger.info(
                    "[TeamMemoryTrace] sync_submit connection=%s session_id=%s turn_id=%s "
                    "project=%s source_count=%s source_roles=%s has_user_source=%s",
                    "local" if options.get("connection") == "local" else "http",
                    kwargs.get("host_session_id") or kwargs.get("session_id") or "",
                    str(kwargs.get("event_id", ""))[:8], kwargs.get("project") or "",
                    len(sources), roles, any(role == "user" for role in roles),
                )
                result = await super().sync_turn(user_msg, assistant_msg, **kwargs)
                logger.info(
                    "[TeamMemoryTrace] sync_result session_id=%s turn_id=%s status=%s stored=%s",
                    kwargs.get("host_session_id") or kwargs.get("session_id") or "",
                    str(kwargs.get("event_id", ""))[:8],
                    result.get("status", "") if isinstance(result, dict) else "",
                    result.get("stored", "") if isinstance(result, dict) else "",
                )
                return result
            finally:
                self._invalidate_prefetch()

        async def on_session_end(self, messages: list[dict[str, Any]] | None = None) -> None:
            if memory_access_allowed(write=True):
                await super().on_session_end(messages)

        async def open_portal(self) -> str | None:
            if not memory_config.is_memory_portal_enabled():
                return None
            return await super().open_portal()

        async def handle_tool_call(self, tool_name: str, args: dict) -> str:
            if not memory_tool_allowed(tool_name):
                from jiuwenswarm.common.i18n import t
                return json.dumps({"success": False, "error": t("tools.memory.channel_access_denied")})
            try:
                if tool_name in {"team_memory_write", "team_memory_edit"}:
                    from .forbidden import contains_forbidden_memory_content
                    text = args.get("content", "") if tool_name.endswith("write") else args.get("new_text", "")
                    if contains_forbidden_memory_content(text):
                        return json.dumps({"success": False, "error": "Sensitive memory content blocked"})
                project = args.get("project")
                legacy_document = tool_name in _DOCUMENT_TOOLS and project == ""
                missing_project = not project and not legacy_document
                if tool_name in _PROJECT_TOOLS and (scene == "code" or missing_project):
                    args = {**args, "project": default_project}
                if options.get("connection") == "local" and tool_name == "agent_memory_continuity_task":
                    from openjiuwen.core.session import get_current_session

                    session = get_current_session()
                    turn = local_turn.get()
                    session_id = session.get_session_id() if session is not None else (
                        turn[0] if turn is not None else None
                    )
                    result = await super().handle_tool_call(tool_name, args, host_session_id=session_id)
                    return _normalize_legacy_tool_error(result)
                return _normalize_legacy_tool_error(await super().handle_tool_call(tool_name, args))
            finally:
                self._invalidate_prefetch()


    provider_connection = {k: v for k, v in options.items() if k != "trusted_headers"}
    return SwarmMemoryProvider(
        **provider_connection, user_id=scope["user"], agent_id=agent_id, space=scope["space"] if space is None else space,
        portal=portal, **provider_options,
    )


def build_jiuwen_memory_provider(config: dict[str, Any], agent_name: str | None = None) -> Any:
    """Create a memory-only provider using the same document Runtime holder as Rails."""
    del agent_name
    if not is_jiuwen_builtin_memory(config):
        raise ValueError("JiuwenMemory is not selected")
    options, markdown_root = memory_connection_options(config)
    provider = _instantiate_memory_provider(
        config, options=options, markdown_root=markdown_root,
        scene="agent", provider_options={"scene": "agent", "project": _DEFAULT_PROJECT},
        agent_id=get_jiuwen_memory_scope(config)["agent"],
    )
    if not provider.is_available():
        raise RuntimeError("Memory provider is unavailable")
    return provider


def _with_local_memory_turn(base: type) -> type:
    """Carry the callback's identifiers into tool calls and queued write tasks."""

    class LocalMemoryRail(base):
        async def before_invoke(self, ctx: Any) -> None:
            self._provider.enter_memory_turn(ctx, create=True)
            try:
                await super().before_invoke(ctx)
            except BaseException:
                self._provider.leave_memory_turn(ctx)
                raise

        async def before_model_call(self, ctx: Any) -> None:
            with self._provider.memory_model_turn(ctx):
                await super().before_model_call(ctx)

        async def after_invoke(self, ctx: Any) -> None:
            self._provider.enter_memory_turn(ctx)
            try:
                await super().after_invoke(ctx)
            finally:
                self._provider.leave_memory_turn(ctx)

    return LocalMemoryRail


def build_jiuwen_memory_rail(
    config: Optional[Dict[str, Any]] = None,
    agent_name: Optional[str] = None,
    *,
    sdk_media_globals: dict[str, Any] | None = None,
    scene: str = "agent",
    project: str = "default",
    shared_document_root: bool = False,
    team_binding: Mapping[str, str] | None = None,
    collective_agent: str = "",
    security_provider_factory: Callable[[], Any] | None = None,
    wrap_rail_class: Callable[[type], type] | None = None,
) -> Optional[Any]:
    """Build a JiuwenMemoryRail + AgentMemoryMemoryProvider from config.

    Work and Code use the configured agent and memory session. Team uses the bound
    member (default ``main_agent``) and an empty memory session. The runtime agent
    name does not override these settings.
    ``shared_document_root`` is a deprecated compatibility parameter; SDK mode
    always supplies the shared document root regardless of its value, without
    overriding the configured identity. HTTP mode uses it only for managed plugin space selection.
    ``scene="code"`` selects the Coding Rail with a host-bound project.

    Returns None on any failure (missing packages / provider unavailable /
    explicit config file missing) — callers treat None as "memory disabled",
    never as an error.
    """
    del agent_name
    j = get_jiuwen_builtin_config(config)
    try:
        factory = SCENE_FACTORIES.get(scene)
        if factory is None:
            raise ValueError(f"Unknown memory scene: {scene}")
        spec = factory({**j, "_team_binding": dict(team_binding or {})}, project)
    except Exception as exc:
        logger.warning("[JiuwenRailBuilder] memory scene %r unavailable: %s", scene, exc)
        return None
    mode = get_jiuwen_builtin_mode(config)
    scope = get_jiuwen_memory_scope(config)
    user_id, scope_id, agent_id, session_id = (
        scope["user"], scope["org"], scope["agent"], scope["session"]
    )

    if scene == "team":
        agent_id = collective_agent or "main_agent"
        session_id = ""
    try:
        if mode == "sdk" and shared_document_root:
            _validate_sdk_extraction(j)
        options, markdown_root = memory_connection_options(
            config, sdk_media_globals=sdk_media_globals, security_provider_factory=security_provider_factory,
        )
        config_desc = "merged-config-dict" if options.get("config_dict") else "provider-builtin-agent-default"
        base_url = options.get("base_url", "")
        space = scope["space"]
        if shared_document_root and options.get("managed_http"):
            space = ""
        provider = _instantiate_memory_provider(
            config, options=options, markdown_root=markdown_root, scene=scene,
            provider_options=spec.provider_options, agent_id=agent_id, space=space,
            host_session_id=(team_binding or {}).get("host_session_id", ""),
        )
        if not provider.is_available():
            logger.warning(
                "[JiuwenRailBuilder] AgentMemory provider unavailable (no base_url)"
            )
            return None
        rail_class = wrap_rail_class(spec.rail_factory) if wrap_rail_class is not None else spec.rail_factory
        if mode == "local":
            rail_class = _with_local_memory_turn(rail_class)
        rail = rail_class(
            provider,
            user_id=user_id,
            scope_id=scope_id,
            agent_id=agent_id,
            session_id=session_id,
            **spec.rail_options,
        )
    except Exception as exc:
        logger.warning("[JiuwenRailBuilder] build JiuwenMemoryRail failed: %s", exc)
        return None

    if mode == "sdk":
        logger.info(
            "[JiuwenRailBuilder] JiuwenMemoryRail built (mode=sdk, config=%s, user_id=%s, session_id=%r)",
            config_desc, user_id, session_id,
        )
    else:
        logger.info(
            "[JiuwenRailBuilder] JiuwenMemoryRail built (base_url=%s, user_id=%s, session_id=%r)",
            base_url, user_id, session_id,
        )
    return rail


def jiuwen_builtin_config_fingerprint(
    config: dict[str, Any] | None = None,
    *,
    agent_name: str | None = None,
    sdk_media_globals: dict[str, Any] | None = None,
) -> str:
    """Stable fingerprint of the jiuwen builtin config for rail rebuild checks.

    Mirrors _embedding_config_fingerprint's contract: equal configs must
    compare equal; any semantic change must differ. api_key is hashed, never
    compared in clear.

    模式相关字段只进各自模式的指纹：sdk 指纹 = 内联 sdk dict 的 sha256（无内联
    时固定 ``builtin-default`` 标记）以及会话多模态模型与导入目录的哈希；
    http 指纹 = base_url/api_key hash/identity 轴。两模式
    共享的 scope 轴（user/scope/session/agent/space）与 session_end_extract 恒参与。
    ``agent_name`` is compatibility-only; configured identity changes rebuild rails.
    """
    del agent_name
    scope = get_jiuwen_memory_scope(config)
    j = get_jiuwen_builtin_config(config)
    mode = get_jiuwen_builtin_mode(config)
    parts = [
        "jiuwen",
        mode,
        scope["user"],
        scope["org"],
        scope["session"],
        scope["agent"],
        scope["space"],
        str(bool(j.get("session_end_extract", False))),
    ]
    if mode == "local":
        parts += [str(j.get("install_id") or ""), str(j.get("project") or "")]
    elif mode == "sdk":
        sdk_dict = _custom_sdk_config_dict(j)
        if sdk_dict:
            try:
                payload = json.dumps(sdk_dict, sort_keys=True, ensure_ascii=False, default=str)
                parts += [hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]]
            except Exception:
                parts += ["inline-unhashable"]
        else:
            parts += ["builtin-default"]
        if sdk_media_globals:
            payload = json.dumps(sdk_media_globals, sort_keys=True, ensure_ascii=False)
            parts.append(hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16])
    else:
        base_url = str(j.get("base_url") or os.environ.get("JIUWEN_MEMORY_BASE_URL", "") or "").strip()
        if not base_url:
            base_url = _DEFAULT_BASE_URL
        api_key = resolve_jiuwen_http_api_key(j)
        parts += [
            base_url.rstrip("/"),
            hashlib.sha256(api_key.encode()).hexdigest()[:16],
            str(j.get("identity_org") or "local"),
            str(j.get("identity_user") or "developer"),
        ]
    return "|".join(parts)
