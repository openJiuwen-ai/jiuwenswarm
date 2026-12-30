# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Config-sourced swarm-owned tool providers for team assembly.

Swarm-owned tools are declared here as individual ``swarm.*`` tool
elements and gated by the config source. Shared tool factories use
``TOOL_WHITELIST``; discovery is built for each member's session:

* ``swarm.skill_toolkit`` — skill discovery / install / uninstall tools.
* ``swarm.skill_retrieval`` — session capability search and Skill directory browsing.
* ``swarm.user_todos`` — the personal todo tool.
* ``swarm.video`` — the video-understanding tool (``models.video`` gated).
 * ``swarm.image_gen`` — the image-generation tool (``models.image_gen`` gated).
* ``swarm.video_gen`` — the video-generation tools (``models.video`` gated).
* ``swarm.visual_gen`` — the image-generation tool (Visual processing config gated).
* ``swarm.xiaoyi_phone`` — the xiaoyi phone tools (channel-switch gated).
* ``swarm.code_extra_tools`` — code-mode-exclusive ``acp_chat``.

The generic web / vision / audio tools are provided by openjiuwen
(``core.web_search`` / ``core.web_fetch`` / ``core.web_paid_search`` /
``core.vision`` / ``core.audio``); ``vision_model_config_params`` /
``audio_model_config_params`` here fill the openjiuwen ``VisionModelConfig`` /
``AudioModelConfig`` constructor kwargs from the swarm config + env so
``config_specs`` can bake them into those elements' params.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from openjiuwen.agent_teams.harness.manifest import (
    ConstructionInput,
    context_field,
    ElementKind,
    harness_element,
    param_field,
)
from jiuwenswarm.agents.harness.common.a4p.execution_context import (
    AUTHORIZATION_EXECUTION_CONTEXTS,
)
from jiuwenswarm.agents.harness.common.a4p.runtime import is_a4p_preauthorization_active
from jiuwenswarm.agents.harness.common.tools.a4p_tools import (
    get_tools as get_a4p_tools,
)
from jiuwenswarm.agents.harness.common.tools.image_tools import (
    create_generate_image_tool,
    resolve_image_gen_runtime_config,
)
from jiuwenswarm.agents.harness.common.tools.multimodal_config import (
    complete_multimodal_model_configured,
    multimodal_model_enabled,
    resolve_multimodal_connection,
)
from jiuwenswarm.agents.harness.common.tools.skill_retrieval_toolkits import (
    SkillRetrievalToolkit,
    build_model_discovery_settings,
    is_skill_retrieval_enabled,
)
from jiuwenswarm.agents.harness.common.tools.skill_toolkits import SkillToolkit
from jiuwenswarm.agents.harness.common.tools.symphony_toolkits import SymphonyToolkit
from jiuwenswarm.agents.harness.common.tools.user_todo_tool import get_decorated_tools
from jiuwenswarm.agents.harness.common.tools.video_tools import (
    create_video_understanding_tool,
    resolve_video_runtime_config,
)
from jiuwenswarm.agents.harness.common.tools.video_gen_tools import (
    generate_video,
    check_video_status,
    video_gen_configured,
    video_gen_enabled,
)
from jiuwenswarm.agents.harness.common.tools.visual_gen_tools import (
    generate_visual,
    visual_gen_configured,
    visual_gen_enabled,
)
from jiuwenswarm.agents.harness.common.tools.xiaoyi_phone_tools import (
    add_collection,
    call_phone,
    convert_timestamp_to_utc8_time,
    create_alarm,
    create_calendar_event,
    create_note,
    delete_alarm,
    delete_collection,
    get_user_location,
    image_reading,
    modify_alarm,
    modify_note,
    query_collection,
    save_file_to_file_manager,
    save_media_to_gallery,
    search_alarms,
    search_calendar_event,
    search_contact,
    search_file,
    search_message,
    search_notes,
    search_photo_gallery,
    send_message,
    upload_file,
    upload_photo,
    view_push_result,
    xiaoyi_gui_agent,
)
from jiuwenswarm.agents.harness.team.team_runtime_inheritance import TOOL_WHITELIST
from jiuwenswarm.agents.swarm.context import SwarmBuildContext
from jiuwenswarm.common.config import get_config
from jiuwenswarm.common.tool_ownership import mark_stateless
from jiuwenswarm.server.runtime.skill import load_execution_disabled_skills
from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager

logger = logging.getLogger(__name__)

# Provider name constants; namespaced under the shared "swarm." prefix.
SKILL_TOOLKIT = "swarm.skill_toolkit"
SKILL_RETRIEVAL = "swarm.skill_retrieval"
USER_TODOS = "swarm.user_todos"
VIDEO = "swarm.video"
IMAGE_GEN = "swarm.image_gen"
VIDEO_GEN = "swarm.video_gen"
VISUAL_GEN = "swarm.visual_gen"
XIAOYI_PHONE = "swarm.xiaoyi_phone"
SYMPHONY_TOOLKIT = "swarm.symphony_toolkit"
A4P_INTENT_AUTHORIZATION = "swarm.a4p_intent_authorization"
CODE_EXTRA_TOOLS = "swarm.code_extra_tools"

# xiaoyi phone tool objects, gated by ``channels.xiaoyi.phone_tools_enabled``.
_XIAOYI_PHONE_TOOLS = (
    get_user_location,
    create_note,
    search_notes,
    modify_note,
    create_calendar_event,
    search_calendar_event,
    search_contact,
    search_photo_gallery,
    upload_photo,
    search_file,
    upload_file,
    call_phone,
    send_message,
    search_message,
    create_alarm,
    search_alarms,
    modify_alarm,
    delete_alarm,
    query_collection,
    add_collection,
    delete_collection,
    save_media_to_gallery,
    save_file_to_file_manager,
    convert_timestamp_to_utc8_time,
    view_push_result,
    image_reading,
    xiaoyi_gui_agent,
)


def _filter_whitelist(tools: list[Any]) -> list[Any]:
    """Keep only tools whose ``card.name`` is in the swarm ``TOOL_WHITELIST``."""
    return [tool for tool in tools if tool.card.name in TOOL_WHITELIST]


def _mark_stateless(tools: list[Any]) -> list[Any]:
    """Flag module-level singleton tools as stateless.

    These tools are shared ``@tool`` singletons (no per-agent/session state), so
    they are registered once under their bare id and shared across members
    rather than agent-qualified. Without this flag the harness would treat them
    as agent-owned and rewrite the shared card id per member, corrupting it.
    """
    return mark_stateless(tools)


def _workspace_root(ctx: SwarmBuildContext) -> str | None:
    """Resolve the member workspace root path (None when absent)."""
    return getattr(ctx.workspace, "root_path", None) if ctx.workspace else None


def _skill_library_dir(ctx: SwarmBuildContext) -> Path:
    """Return the one physical Skill library this context reads."""
    from jiuwenswarm.common.paths import get_agent_skills_dir

    raw = getattr(ctx, "global_skills_dir", None)
    return Path(raw).expanduser() if raw else get_agent_skills_dir()


def _scan_library_skill_names(library_dir: Path) -> set[str]:
    """Return every installed Skill name in the library, ignoring visibility.

    A directory counts as a Skill when it holds a ``SKILL.md``; ``_``- and
    ``.``-prefixed directories are internal (state files, locks) and never
    Skills.

    Args:
        library_dir: The single physical Skill library.

    Returns:
        The installed Skill names (empty when the library does not exist yet).
    """
    if not library_dir.is_dir():
        return set()
    names: set[str] = set()
    for child in library_dir.iterdir():
        if not child.is_dir() or child.name.startswith(("_", ".")):
            continue
        if (child / "SKILL.md").is_file():
            names.add(child.name)
    return names


def _apply_skill_visibility(
    names: set[str],
    enabled_skills: set[str],
    disabled_skills: set[str],
) -> set[str]:
    """Filter *names* exactly the way ``SkillUseRail`` filters its own view.

    An empty ``enabled_skills`` means "no allow filtering", not "deny
    everything"; ``disabled_skills`` always wins. Keeping the two rules
    byte-identical to the rail is what makes ``list_skill`` agree with what the
    member can actually invoke.

    Args:
        names: Candidate Skill names from the library.
        enabled_skills: Composed allow-list (possibly empty).
        disabled_skills: Composed deny-list.

    Returns:
        The visible subset.
    """
    visible = names & enabled_skills if enabled_skills else set(names)
    return visible - disabled_skills


def visible_skill_names_for_list_skill(ctx: SwarmBuildContext) -> set[str]:
    """Return the skill names that the matching SkillUseRail would expose.

    Reads the member/team visibility metadata instead of scanning a
    materialized per-member directory view: there is one physical library and
    the documents decide who sees what. Deliberately evaluated on every call so
    a runtime authorization change is reflected without rebuilding the tools.

    Args:
        ctx: The per-member build context.

    Returns:
        The Skill names visible to this member.
    """
    from jiuwenswarm.agents.swarm.providers.skills import (
        compose_member_skill_visibility,
    )

    names = _scan_library_skill_names(_skill_library_dir(ctx))
    enabled_skills, disabled_skills = compose_member_skill_visibility(ctx)
    return _apply_skill_visibility(names, enabled_skills, disabled_skills)


def _parse_int(value: Any, default: int) -> int:
    """Parse an int from a possibly-None/str value, falling back to ``default``."""
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# openjiuwen vision / audio config filling. The tool elements live in
# openjiuwen (``core.vision`` / ``core.audio``); these helpers fill the
# openjiuwen config-constructor kwargs from the swarm config + env so
# ``config_specs`` can bake them into the elements' params.
# ---------------------------------------------------------------------------


def vision_model_config_params(config: dict[str, Any]) -> dict[str, Any]:
    """Return ``VisionModelConfig`` constructor kwargs, or {} when unconfigured.

    Requires a dedicated complete ``models.vision`` connection in resolved config.
    """
    if not (
        multimodal_model_enabled(config, "vision")
        and complete_multimodal_model_configured(config, "vision")
    ):
        return {}
    resolved = resolve_multimodal_connection(config, "vision")
    api_key = resolved["api_key"]
    base_url = resolved["api_base"]
    model_name = resolved["model_name"]
    if not api_key or not base_url or not model_name:
        return {}
    return {
        "api_key": api_key,
        "base_url": base_url,
        "model": model_name,
        "max_retries": _parse_int(os.getenv("VISION_MAX_RETRIES"), 3),
    }


def audio_dedicated_configured(config: dict[str, Any]) -> bool:
    """Return whether a complete dedicated audio model is configured."""
    return multimodal_model_enabled(config, "audio") and complete_multimodal_model_configured(
        config, "audio"
    )


def audio_model_config_params(config: dict[str, Any]) -> dict[str, Any]:
    """Return ``AudioModelConfig`` constructor kwargs, or {} when incomplete."""
    if not audio_dedicated_configured(config):
        return {}
    resolved = resolve_multimodal_connection(config, "audio")
    api_key = resolved["api_key"]
    base_url = resolved["api_base"]
    audio_model_name = resolved["model_name"]
    if not api_key or not base_url:
        return {}
    transcription_model = audio_model_name
    question_answering_model = audio_model_name
    config_kwargs: dict[str, Any] = {
        "api_key": api_key,
        "base_url": base_url,
        "max_retries": _parse_int(os.getenv("AUDIO_MAX_RETRIES"), 3),
        "http_timeout": _parse_int(os.getenv("AUDIO_HTTP_TIMEOUT"), 20),
        "max_audio_bytes": _parse_int(
            os.getenv("AUDIO_MAX_AUDIO_BYTES"), 25 * 1024 * 1024
        ),
    }
    acr_access_key = str(os.getenv("ACR_ACCESS_KEY", "")).strip()
    acr_access_secret = str(os.getenv("ACR_ACCESS_SECRET", "")).strip()
    acr_base_url = str(os.getenv("ACR_BASE_URL", "")).strip()
    if acr_access_key:
        config_kwargs["acr_access_key"] = acr_access_key
    if acr_access_secret:
        config_kwargs["acr_access_secret"] = acr_access_secret
    if acr_base_url:
        config_kwargs["acr_base_url"] = acr_base_url
    if transcription_model:
        config_kwargs["transcription_model"] = transcription_model
    if question_answering_model:
        config_kwargs["question_answering_model"] = question_answering_model
    return config_kwargs


# ---------------------------------------------------------------------------
# Swarm-owned tool builders (unfiltered) + provider elements (whitelist-filtered).
# ---------------------------------------------------------------------------


def _build_skill_toolkit_tools() -> list[Any]:
    """Build the skill-management tools bound to the shared agent workspace.

    Installs land in the one physical Skill library, so the manager is rooted
    at the shared agent workspace rather than at the member workspace — a
    member workspace holds a visibility document, never Skill sources.
    """
    from jiuwenswarm.common.paths import get_agent_workspace_dir

    try:
        manager = SkillManager(workspace_dir=str(get_agent_workspace_dir()))
        toolkit = SkillToolkit(manager=manager)
        return list(toolkit.get_tools())
    except Exception as exc:
        logger.warning("[swarm.skill_toolkit] construction failed: %s", exc)
        return []


def skill_retrieval_toolkit_for_context(
    ctx: SwarmBuildContext,
) -> SkillRetrievalToolkit:
    """Return the member runtime shared by discovery and its prompt rail."""

    existing = getattr(ctx, "skill_retrieval_toolkit", None)
    if isinstance(existing, SkillRetrievalToolkit):
        return existing

    if getattr(ctx, "skill_retrieval_prepare_error", None):
        raise ValueError(ctx.skill_retrieval_prepare_error)
    toolkit = _new_member_toolkit(ctx, auto_build_index=True)
    ctx.skill_retrieval_toolkit = toolkit
    return toolkit


async def prepare_member_toolkit(ctx: SwarmBuildContext) -> None:
    """Prepare a single binding for both the member's rail and its tool."""
    if not is_skill_retrieval_enabled(ctx.config):
        return
    try:
        ctx.skill_retrieval_toolkit = await SkillRetrievalToolkit.create_async(
            lambda: _new_member_toolkit(ctx, auto_build_index=False), auto_build_index=True,
        )
    except Exception as exc:
        # Do not let a synchronous factory retry a failed scan on the host loop.
        ctx.skill_retrieval_prepare_error = str(exc) or type(exc).__name__
        logger.warning("[swarm.skill_retrieval] preparation failed", exc_info=True)


def _new_member_toolkit(ctx: SwarmBuildContext, *, auto_build_index: bool) -> SkillRetrievalToolkit:
    member_scope = str(
        getattr(ctx, "member_card_id", None)
        or getattr(ctx, "member_name", None)
        or getattr(ctx, "role", None)
        or "member"
    )
    from jiuwenswarm.agents.harness.common.tools.skill_retrieval_toolkits import skill_sources_from_directories
    return SkillRetrievalToolkit(
        skill_directories=lambda: [str(_skill_library_dir(ctx))],
        disabled_skills=lambda: load_execution_disabled_skills(skills_dir=_skill_library_dir(ctx)),
        visible_skill_names=lambda: visible_skill_names_for_list_skill(ctx),
        source_by_name=lambda: skill_sources_from_directories([_skill_library_dir(ctx)]),
        session_scope=(
            f"{ctx.session_id or 'default'}:{ctx.team_id or 'team'}:{member_scope}"
        ),
        config_base=ctx.config,
        model=(getattr(ctx, "extras", None) or {}).get("_parent_model"),
        settings=build_model_discovery_settings(
            ctx.config,
            model=(getattr(ctx, "extras", None) or {}).get("_parent_model"),
        ),
        auto_build_index=auto_build_index,
    )


def _build_user_todo_tools() -> list[Any]:
    """Build the user's personal todo tool."""
    try:
        return _mark_stateless(list(get_decorated_tools()))
    except Exception as exc:
        logger.warning("[swarm.user_todos] construction failed: %s", exc)
        return []


def _swarm_tool_owner_id(ctx: SwarmBuildContext) -> str | None:
    owner_id = (
        getattr(ctx, "member_card_id", None)
        or getattr(ctx, "session_id", None)
    )
    return str(owner_id) if owner_id else None


def _build_video_tools(ctx: SwarmBuildContext) -> list[Any]:
    """Build the video understanding tool when ``models.video`` is complete."""
    config = ctx.config or {}
    if not (
        multimodal_model_enabled(config, "video")
        and complete_multimodal_model_configured(config, "video")
    ):
        return []
    runtime_config = resolve_video_runtime_config(config)
    if runtime_config is None:
        return []
    return [create_video_understanding_tool(
        runtime_config,
        agent_id=_swarm_tool_owner_id(ctx),
    )]


def _build_image_gen_tools(ctx: SwarmBuildContext) -> list[Any]:
    """Build the image-generation tool when ``models.image_gen`` is configured."""
    config = ctx.config or {}
    runtime_config = resolve_image_gen_runtime_config(config)
    if runtime_config is None:
        return []
    return [create_generate_image_tool(
        runtime_config,
        agent_id=_swarm_tool_owner_id(ctx),
    )]


def _build_video_gen_tools(ctx: SwarmBuildContext) -> list[Any]:
    """Build the video-generation tools when enabled and the Video Model config is complete."""
    _ = ctx
    if not video_gen_enabled():
        return []
    if not video_gen_configured():
        return []
    return _mark_stateless([generate_video, check_video_status])


def _build_visual_gen_tools(ctx: SwarmBuildContext) -> list[Any]:
    """Build the image-generation tool when enabled and the Visual processing config is complete."""
    _ = ctx
    if not visual_gen_enabled():
        return []
    if not visual_gen_configured():
        return []
    return _mark_stateless([generate_visual])


def _build_xiaoyi_phone_tools(ctx: SwarmBuildContext) -> list[Any]:
    """Build xiaoyi phone tools when ``channels.xiaoyi.phone_tools_enabled``."""
    config = ctx.config or {}
    enabled = (
        config.get("channels", {}).get("xiaoyi", {}).get("phone_tools_enabled", False)
    )
    if not enabled:
        return []
    return _mark_stateless(list(_XIAOYI_PHONE_TOOLS))


def _build_symphony_tools(ctx: SwarmBuildContext) -> list[Any]:
    """Build Symphony tools for the team leader."""
    if getattr(ctx, "role", "") != "leader":
        return []
    try:
        config = ctx.config or get_config()
        return list(SymphonyToolkit().get_tools(config, team_mode=True))
    except Exception as exc:
        logger.warning("[swarm.symphony_toolkit] construction failed: %s", exc)
        return []


def _build_a4p_intent_authorization_tools(ctx: SwarmBuildContext) -> list[Any]:
    """Build the A4P request tool only for an interactive Web team leader."""
    if getattr(ctx, "role", "") != "leader":
        return []
    # Member seed rebuilds often carry process yaml, where enterprise A4P stays
    # off. The team turn already binds the effective session gate.
    # Empty dict keeps the no-bind path fail-closed. A missing config must not
    # fall through to process-level defaults. Session bind still wins.
    config = ctx.config if isinstance(ctx.config, dict) else {}
    session_id = getattr(ctx, "session_id", None)
    if not is_a4p_preauthorization_active(config, session_id=session_id):
        return []
    execution_context = AUTHORIZATION_EXECUTION_CONTEXTS.get(session_id)
    if execution_context is None or not execution_context.is_interactive_web:
        return []
    try:
        return list(get_a4p_tools(session_id=session_id))
    except Exception as exc:
        logger.warning("[swarm.a4p_intent_authorization] construction failed: %s", exc)
        return []


class SkillToolkitInput(ConstructionInput):
    """Construction inputs for the skill-toolkit tool."""

    workspace_root: str | None = context_field(
        resolver=_workspace_root,
        description="Member workspace root (gate; skipped when absent). Skills "
        "themselves come from the single shared library, not from here.",
    )


class SkillRetrievalInput(ConstructionInput):
    """Construction inputs for global installed-skill retrieval tools."""

    global_skills_dir: str | None = context_field(
        attr="global_skills_dir",
        description="Global installed skills source directory.",
    )


@harness_element(
    kind=ElementKind.TOOL,
    name=SKILL_TOOLKIT,
    description="Skill discovery / install / uninstall tools bound to the member workspace.",
    input_model=SkillToolkitInput,
)
def build_skill_toolkit(params: dict[str, Any], ctx: SwarmBuildContext) -> list[Any]:
    """Build the whitelist-filtered skill toolkit tools."""
    inp = SkillToolkitInput.resolve(params, ctx)
    if not inp.workspace_root:
        return []
    return _filter_whitelist(_build_skill_toolkit_tools())


@harness_element(
    kind=ElementKind.TOOL,
    name=SKILL_RETRIEVAL,
    description="Flat-or-indexed directory retrieval for visible installed Skills.",
    input_model=SkillRetrievalInput,
)
def build_skill_retrieval(params: dict[str, Any], ctx: SwarmBuildContext) -> list[Any]:
    """Build the member-owned discovery tool from this member's visibility scope."""
    SkillRetrievalInput.resolve(params, ctx)
    if not is_skill_retrieval_enabled(ctx.config):
        logger.info("[swarm.skill_retrieval] skipped: disabled")
        return []
    try:
        return skill_retrieval_toolkit_for_context(ctx).get_tools()
    except Exception as exc:
        logger.warning("[swarm.skill_retrieval] construction failed: %s", exc)
        return []


@harness_element(
    kind=ElementKind.TOOL,
    name=USER_TODOS,
    description="The user's personal todo tool.",
)
def build_user_todos(params: dict[str, Any], ctx: SwarmBuildContext) -> list[Any]:
    """Build the whitelist-filtered user todo tools."""
    return _filter_whitelist(_build_user_todo_tools())


@harness_element(
    kind=ElementKind.TOOL,
    name=VIDEO,
    description="Video-understanding tool (built only when models.video is configured).",
)
def build_video_tools(params: dict[str, Any], ctx: SwarmBuildContext) -> list[Any]:
    """Build the whitelist-filtered video tools."""
    return _filter_whitelist(_build_video_tools(ctx))


@harness_element(
    kind=ElementKind.TOOL,
    name=IMAGE_GEN,
    description="Image-generation tool (built only when models.image_gen is configured).",
)
def build_image_gen_tools(params: dict[str, Any], ctx: SwarmBuildContext) -> list[Any]:
    """Build the whitelist-filtered image-generation tools."""
    return _filter_whitelist(_build_image_gen_tools(ctx))


@harness_element(
    kind=ElementKind.TOOL,
    name=VIDEO_GEN,
    description="Video-generation tools (built only when the Video Model config is complete).",
)
def build_video_gen_tools(params: dict[str, Any], ctx: SwarmBuildContext) -> list[Any]:
    """Build the whitelist-filtered video-generation tools."""
    return _filter_whitelist(_build_video_gen_tools(ctx))


@harness_element(
    kind=ElementKind.TOOL,
    name=VISUAL_GEN,
    description="Image-generation tool (built only when the Visual processing config is complete).",
)
def build_visual_gen_tools(params: dict[str, Any], ctx: SwarmBuildContext) -> list[Any]:
    """Build the whitelist-filtered image-generation tool."""
    return _filter_whitelist(_build_visual_gen_tools(ctx))


@harness_element(
    kind=ElementKind.TOOL,
    name=XIAOYI_PHONE,
    description="xiaoyi phone tools (built only when the channel switch is on).",
)
def build_xiaoyi_phone(params: dict[str, Any], ctx: SwarmBuildContext) -> list[Any]:
    """Build the whitelist-filtered xiaoyi phone tools."""
    return _filter_whitelist(_build_xiaoyi_phone_tools(ctx))


@harness_element(
    kind=ElementKind.TOOL,
    name=SYMPHONY_TOOLKIT,
    description="Symphony planning tools (leader only, gated by symphony.orchestration.enabled).",
)
def build_symphony_toolkit(params: dict[str, Any], ctx: SwarmBuildContext) -> list[Any]:
    """Build Symphony tools for the leader; teammates get no tools."""
    return _build_symphony_tools(ctx)


@harness_element(
    kind=ElementKind.TOOL,
    name=A4P_INTENT_AUTHORIZATION,
    description="A4P intent-token authorization tool for repeated protected tool calls.",
)
def build_a4p_intent_authorization(params: dict[str, Any], ctx: SwarmBuildContext) -> list[Any]:
    """Build the leader-only A4P authorization request tool."""
    return _build_a4p_intent_authorization_tools(ctx)


class CodeExtraToolsInput(ConstructionInput):
    """Construction inputs for the code-extra tools."""

    acp_enabled: bool = param_field(
        default=False,
        description="Whether acp_agents is configured (gates acp_chat).",
    )


@harness_element(
    kind=ElementKind.TOOL,
    name=CODE_EXTRA_TOOLS,
    description="Code-mode-exclusive tools (currently acp_chat).",
    input_model=CodeExtraToolsInput,
)
def build_code_extra_tools(params: dict[str, Any], ctx: SwarmBuildContext) -> list[Any]:
    """Build code-mode-exclusive tools (currently ``acp_chat``) from the config source."""
    inp = CodeExtraToolsInput.resolve(params, ctx)
    if not inp.acp_enabled:
        return []
    try:
        from jiuwenswarm.agents.harness.common.tools.acp_chat import acp_chat

        return [acp_chat]
    except Exception as exc:
        logger.warning("[swarm.code_extra_tools] acp_chat construction failed: %s", exc)
        return []


__all__ = [
    "SKILL_TOOLKIT",
    "SKILL_RETRIEVAL",
    "USER_TODOS",
    "VIDEO",
    "IMAGE_GEN",
    "XIAOYI_PHONE",
    "SYMPHONY_TOOLKIT",
    "A4P_INTENT_AUTHORIZATION",
    "CODE_EXTRA_TOOLS",
    "vision_model_config_params",
    "audio_dedicated_configured",
    "audio_model_config_params",
    "build_symphony_toolkit",
    "build_a4p_intent_authorization",
    "build_code_extra_tools",
    "skill_retrieval_toolkit_for_context",
    "visible_skill_names_for_list_skill",
]
