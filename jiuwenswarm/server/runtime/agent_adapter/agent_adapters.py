# Copyright (c) Huawei Technologies, Co., Ltd. 2025. All rights reserved.

"""Unified adapter protocol for JiuWenSwarm SDK backends.

Defines the minimal interface every SDK adapter must implement so that
the Facade (interface.py) can drive any backend without knowing its
internal structure.
"""

from __future__ import annotations

import logging
import os
from typing import Any, AsyncIterator, Callable, Protocol, runtime_checkable

from jiuwenswarm.common.runtime_workspace import RuntimeWorkspacePaths
from jiuwenswarm.common.eval_mode import is_normal_mode
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse, AgentResponseChunk

logger = logging.getLogger(__name__)

_SDK_ENV_VAR = "JIUWENSWARM_AGENT_SDK"
_DEFAULT_SDK = "harness"


@runtime_checkable
class AgentAdapter(Protocol):
    """Minimal capability set every SDK adapter must satisfy.

    The Facade (JiuWenSwarm) depends only on this interface; individual
    adapter modules implement it without any coupling to each other.
    """

    def get_session_workspace_paths(self, session_id: str) -> RuntimeWorkspacePaths | None:
        """Return an existing session's bound paths without creating runtime."""
        ...

    async def create_instance(self, config: dict[str, Any] | None = None, *,
                              mode: str = "claw", sub_mode: str = None) -> None:
        """Initialise the underlying SDK agent from config.

        Called once on startup and again after skill install/uninstall.
        """
        ...

    async def reload_agent_config(
        self,
        config_base: dict[str, Any] | None = None,
        env_overrides: dict[str, Any] | None = None,
        target_session_id: str | None = None,
        reload_scopes: set[str] | None = None,
    ) -> None:
        """Hot-reload configuration without restarting the process.

        Args:
            config_base: Optional complete config snapshot; if provided, use it instead of reading local config.yaml.
            env_overrides: Optional environment variable overrides; only override keys present in the request.
            target_session_id: Optional session id to limit session-scoped reload fan-out.
            reload_scopes: Optional exact configuration scopes for targeted reloads.
        """
        ...

    async def process_message_impl(
            self, request: AgentRequest, inputs: dict[str, Any]
    ) -> AgentResponse:
        """Execute a single non-streaming request and return the response.

        Args:
            request: AgentRequest object.
            inputs: Pre-built inputs dict with conversation_id and query.
        """
        ...

    async def process_message_stream_impl(
            self, request: AgentRequest, inputs: dict[str, Any]
    ) -> AsyncIterator[AgentResponseChunk]:
        """Execute a streaming request; yield response chunks.

        Args:
            request: AgentRequest object.
            inputs: Pre-built inputs dict with conversation_id and query.
        """
        ...

    async def process_interrupt(self, request: AgentRequest) -> AgentResponse:
        """Handle interrupt requests (pause/resume/cancel/supplement)."""
        ...

    async def handle_user_answer(self, request: AgentRequest) -> AgentResponse:
        """Handle user answer for evolution approval or permission approval."""
        ...

    async def handle_swarmflow_reply(self, request: AgentRequest) -> AgentResponse:
        """Handle a person's reply to a pending swarmflow human-session turn.

        Builds a HumanAgentMessage(target="swarmflow:<run_id>:<corr>") and
        delivers it via team_manager.interact (the agent-core thin route).
        """
        ...

    async def handle_heartbeat(self, request: AgentRequest) -> AgentResponse:
        """Handle heartbeat requests."""

    async def pending_interactions(self, session_id: str) -> list[dict[str, Any]]:
        """What the Session's paused turn still asks, as the events that asked it."""
        ...


def make_a2ui_repair_call(adapter: AgentAdapter, session_id: str | None) -> Callable[[str], Any] | None:
    """Resolve the existing session model only when a response needs repair."""
    lookup = getattr(adapter, "_get_cached_session_adapter", None)
    if not callable(lookup) or getattr(adapter, "_is_session_scoped_adapter", False):
        return getattr(adapter, "repair_model_response", None)

    def repair(prompt: str) -> Any:
        # Streaming builds the pipeline before the first turn creates its child.
        callback = getattr(lookup(session_id), "repair_model_response", None)
        if not callable(callback):
            logger.warning("A2UI repair skipped: no session repair callback available")
            return None
        return callback(prompt)

    return repair


def resolve_sdk_choice() -> str:
    """Resolve SDK choice from environment variable.

    Returns:
        SDK name: 'harness', or 'pi' (reserved).

    Behavior:
        - If env var is unset or empty: return 'harness' (default).
        - If env var is 'pi': return 'pi' (not yet implemented).
        - If env var is unknown: log warning and fallback to 'harness'.
    """
    raw = os.getenv(_SDK_ENV_VAR, "").strip().lower()
    if not raw:
        logger.debug("[SDK] %s not set, using default: %s", _SDK_ENV_VAR, _DEFAULT_SDK)
        return _DEFAULT_SDK

    valid_sdks = {"harness", "pi"}
    if raw in valid_sdks:
        logger.info("[SDK] Resolved SDK: %s", raw)
        return raw

    logger.warning(
        "[SDK] Unknown SDK value '%s', fallback to %s",
        raw,
        _DEFAULT_SDK,
    )
    return _DEFAULT_SDK


def create_adapter(
    sdk: str | None = None,
    *,
    mode: str = "agent",
    sub_mode: str | None = None,
) -> AgentAdapter:
    """Factory function to create SDK adapter instance.

    Args:
        sdk: SDK name, if None will resolve from environment.
        mode: Instance mode, "agent" (default), "code", or "ptc".
        sub_mode: Sub-mode used when ``mode == "ptc"`` to select Work vs Code base adapter.

    Returns:
        AgentAdapter instance for the specified SDK and mode.

    Raises:
        NotImplementedError: If SDK is 'pi' (not yet implemented).
        RuntimeError: If SDK is unknown.
    """
    sdk_name = sdk or resolve_sdk_choice()

    if sdk_name == "harness":
        if is_normal_mode(mode):
            from jiuwenswarm.server.runtime.agent_adapter.interface_minimal import MinimalAdapter
            return MinimalAdapter()
        use_code_adapter = mode == "code" or (
            mode == "ptc" and str(sub_mode or "").strip().lower() in {"code", "code.plan"}
        )
        if use_code_adapter:
            from jiuwenswarm.server.runtime.agent_adapter.interface_code import JiuwenSwarmCodeAdapter
            return JiuwenSwarmCodeAdapter()
        from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter
        return JiuWenSwarmDeepAdapter()

    if sdk_name == "pi":
        raise NotImplementedError(
            f"SDK '{sdk_name}' is not yet implemented. "
            f"Currently supported: harness"
        )

    raise RuntimeError(
        f"Unknown SDK '{sdk_name}'. Supported: harness, pi (reserved)"
    )
