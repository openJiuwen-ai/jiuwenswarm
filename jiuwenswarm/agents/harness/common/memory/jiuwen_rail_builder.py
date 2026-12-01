# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Configure the local Agent Memory server and build host-bound HTTP Rails."""
from __future__ import annotations

import hashlib
import json
import logging
import ntpath
import os
import re
import unicodedata
from copy import deepcopy
from typing import Any

from jiuwenswarm.common.config import get_default_models

from .config import _load_config

logger = logging.getLogger(__name__)
_DEFAULT_USER = "__default__"
_DEFAULT_SCOPE = "__default__"
_PROJECT_TOOLS = {
    "agent_memory_search", "agent_memory_conclude", "agent_memory_read_md_file",
    "agent_memory_edit_md_file", "agent_memory_video_submit",
}


def _jiuwenswarm_llm_creds(full_config: dict[str, Any] | None) -> dict[str, Any]:
    """Use the same selected model and decrypted credentials as the host."""
    defaults = get_default_models(full_config)
    entry = next((item for item in defaults if item.get("is_default")), defaults[0] if defaults else {})
    client = entry.get("model_client_config") or {}
    return {"api_key": client.get("api_key"), "model": client.get("model_name"), "base_url": client.get("api_base")}


def _strip_embeddings_suffix(base_url: str | None) -> str:
    """Strip a trailing ``/embeddings`` so the memory embedder talks to the base URL."""
    return str(base_url or "").strip().removesuffix("/embeddings").strip()


def memory_project_key(project_dir: str | os.PathLike[str] | None) -> str:
    """Match the persisted agent-memory project coordinate on Swarm develop.

    dev-stable's stock coding memory uses a basename. Keep its layout separate
    so existing projects continue to use their respective storage formats.
    """
    if project_dir is None or not str(project_dir).strip():
        return "default"
    expanded = os.path.expanduser(str(project_dir).strip())
    path = os.path.realpath(os.path.abspath(expanded))
    canonical = unicodedata.normalize("NFC", os.path.normcase(os.path.normpath(path)).casefold())
    basename = ntpath.basename(canonical.rstrip("/\\"))
    prefix = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", basename).strip().rstrip(". ")
    prefix_bytes = prefix.encode("utf-8", errors="surrogatepass")
    if len(prefix_bytes) > 80:
        prefix = prefix_bytes[:80].decode("utf-8", errors="ignore")
    digest = hashlib.sha256(canonical.encode("utf-8", errors="surrogatepass")).hexdigest()[:12]
    return f"{prefix or 'project'}-{digest}"


def get_builtin_memory_provider(config: dict[str, Any] | None = None) -> str:
    """Return `memory.builtin.provider` ('' when unset — native MemoryRail)."""
    cfg = config if config is not None else _load_config()
    mem = (cfg or {}).get("memory", {}) if isinstance(cfg, dict) else {}
    builtin = mem.get("builtin", {}) if isinstance(mem, dict) else {}
    provider = builtin.get("provider") if isinstance(builtin, dict) else ""
    return str(provider or "").strip().lower()


def is_jiuwen_builtin_memory(config: dict[str, Any] | None = None) -> bool:
    """True iff the builtin memory path should mount the jiuwen variant."""
    return get_builtin_memory_provider(config) == "jiuwen"


def get_jiuwen_builtin_config(config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return the `memory.builtin.jiuwen` section ({} when absent)."""
    cfg = config if config is not None else _load_config()
    mem = (cfg or {}).get("memory", {}) if isinstance(cfg, dict) else {}
    builtin = mem.get("builtin", {}) if isinstance(mem, dict) else {}
    jiuwen = builtin.get("jiuwen", {}) if isinstance(builtin, dict) else {}
    return jiuwen if isinstance(jiuwen, dict) else {}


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


def _validate_sdk_extraction(config: dict[str, Any]) -> None:
    """Reject the test echo backend when the default extractor expects model output."""
    sdk = config.get("sdk", {})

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


def jiuwen_builtin_config_fingerprint(config: dict[str, Any]) -> str:
    """Changes to routing or plugin settings require a fresh provider."""
    settings = get_jiuwen_builtin_config(config)
    payload = json.dumps(settings, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def build_jiuwen_memory_rail(
    config: dict[str, Any], *, options: dict[str, Any], scene: str, project: str,
):
    """Use the local listener and develop-compatible project routing."""
    import httpx
    from jiuwen_memory_adapter.jiuwenswarm.agent_memory_provider import (
        AgentMemoryMemoryProvider,
        _HttpClient,
    )

    from .bundled_memory_rail import BundledMemoryRail

    if scene not in {"agent", "code"}:
        raise ValueError(f"Unsupported memory scene: {scene}")
    if options.get("mode") != "http" or not options.get("base_url") or not options.get("api_key"):
        raise ValueError("Bundled memory requires an authenticated managed HTTP listener")

    class ManagedHttpClient(_HttpClient):
        async def initialize(self) -> None:
            # The 0.2.1 SDK has no transport argument. Keep its wire protocol
            # and breaker, but connect directly to the already-running listener.
            if self._http is None:
                self._http = httpx.AsyncClient(
                    base_url=self._base_url, headers=self._headers(), timeout=self._read_timeout,
                    trust_env=False,
                )
            self._is_initialized = True

    class ProjectMemoryProvider(AgentMemoryMemoryProvider):
        def _ensure_client(self):
            if self._client is None:
                self._client = ManagedHttpClient(
                    self._base_url, api_key=self._api_key, identity_org=self._identity_org,
                    identity_user=self._identity_user,
                )
            return self._client

        def get_tool_schemas(self) -> list[dict[str, Any]]:
            schemas = deepcopy(super().get_tool_schemas())
            for schema in schemas:
                properties = schema.get("parameters", {}).get("properties", {})
                if "project" not in properties:
                    continue
                if scene == "code":
                    del properties["project"]
                else:
                    properties["project"]["description"] = (
                        "Omit to use the current project, or specify another stored project coordinate. "
                        "For document tools an empty string selects the cross-project document."
                    )
            return schemas

        async def prefetch(self, query: str, **kwargs: Any) -> str:
            return await super().prefetch(query, **{**kwargs, "project": project})

        async def sync_turn(self, user_msg: str, assistant_msg: str, **kwargs: Any) -> None:
            await super().sync_turn(user_msg, assistant_msg, **{**kwargs, "project": project})

        async def handle_tool_call(self, tool_name: str, args: dict) -> str:
            explicit = args.get("project")
            global_document = tool_name in {"agent_memory_read_md_file", "agent_memory_edit_md_file"} and explicit == ""
            use_default_project = not explicit and not global_document
            if tool_name in _PROJECT_TOOLS and (scene == "code" or use_default_project):
                args = {**args, "project": project}
            result = await super().handle_tool_call(tool_name, args)
            try:
                payload = json.loads(result)
            except (TypeError, ValueError):
                return result
            if isinstance(payload, dict) and payload.get("error") and "success" not in payload:
                return json.dumps({**payload, "success": False}, ensure_ascii=False)
            return result

    scope = get_jiuwen_memory_scope(config)
    provider = ProjectMemoryProvider(
        base_url=options["base_url"], api_key=options["api_key"],
        identity_org=options["identity_org"], identity_user=options["identity_user"],
        user_id=scope["user"], agent_id=scope["agent"],
    )
    return BundledMemoryRail(
        provider, user_id=scope["user"], scope_id=scope["org"], agent_id=scope["agent"],
        session_id=scope["session"], scene=scene,
        session_end_extract=options.get("session_end_extract") is True,
    )
