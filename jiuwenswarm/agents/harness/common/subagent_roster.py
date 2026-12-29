# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Declare presets before agent-core runs subagent.dispose and subagent.register.

Each preset has a name and a deferred builder. Only the final roster is built.
Hosts without both events or an extension bus keep their original build path.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from openjiuwen.core.single_agent import AgentCard

PRESET_SUBAGENT_PROVIDER = "jiuwenswarm.preset_subagent"
"""Sub-agent provider that builds one declared preset by name."""

ROSTER_EXTRAS_KEY = "jiuwenswarm.subagent_roster"
"""Key under ``BuildContext.extras`` holding the roster the provider reads."""

SubagentBuilder = Callable[[Any], Any]
"""Builds one preset from the parent model; returns ``None`` when it is unavailable."""


class SubagentRoster:
    """Ordered preset sub-agent declarations of one parent agent."""

    def __init__(self) -> None:
        self._entries: list[tuple[str, SubagentBuilder]] = []
        self._preludes: list[Callable[[], None]] = []
        self._prepared = False

    def add(self, name: str, builder: SubagentBuilder) -> None:
        """Declare one preset; ``builder`` runs only if the preset is kept."""
        self._entries.append((name, builder))

    def add_prelude(self, prelude: Callable[[], None]) -> None:
        """Register work that must run once before any preset is built."""
        self._preludes.append(prelude)

    def has(self, name: str) -> bool:
        return any(entry_name == name for entry_name, _ in self._entries)

    def names(self) -> list[str]:
        return [name for name, _ in self._entries]

    def prepare(self) -> None:
        """Run the preludes once; later calls do nothing."""
        if self._prepared:
            return
        for prelude in self._preludes:
            prelude()
        self._prepared = True

    def build(self, name: str, model: Any) -> Any:
        """Build the preset declared as ``name``; ``None`` when it is unavailable."""
        self.prepare()
        for entry_name, builder in self._entries:
            if entry_name == name:
                return builder(model)
        raise KeyError(f"preset sub-agent is not declared: {name}")

    def build_all(self, model: Any) -> list[Any]:
        """Build every declared preset in declaration order."""
        self.prepare()
        built = []
        for _, builder in self._entries:
            item = builder(model)
            if item is not None:
                built.append(item)
        return built


def supports_subagent_events() -> bool:
    """Check that agent-core implements both roster events and their build path."""
    try:
        from openjiuwen.core.events.builtins.event_types import subagent_events
        from openjiuwen.harness import subagent_compose
        from openjiuwen.harness.schema.deep_agent_spec import SubAgentSpec
    except ImportError:
        return False
    if "origin" not in getattr(SubAgentSpec, "model_fields", {}):
        return False
    if not getattr(subagent_compose, "PRESET_ORIGIN", None):
        return False
    # Packages can implement the roster events directly without Core's former handler factories.
    if not all(getattr(subagent_events, name, None) for name in ("SUBAGENT_DISPOSE", "SUBAGENT_REGISTER")):
        return False
    required = ("compose_deep_agent_spec", "compose_subagent_specs", "build_composed_subagents")
    return all(callable(getattr(subagent_compose, name, None)) for name in required)


def supports_subagent_output() -> bool:
    """Older SDKs still collect changes instead of handing out the complete roster."""
    try:
        from openjiuwen.harness import subagent_compose
    except ImportError:
        return False
    return hasattr(subagent_compose, "SubagentOutput")


def _build_preset_subagent(factory_kwargs: dict[str, Any], context: Any) -> Any:
    """Build the one preset a ``PRESET_SUBAGENT_PROVIDER`` spec names."""
    extras = getattr(context, "extras", None) or {}
    roster = extras.get(ROSTER_EXTRAS_KEY)
    if not isinstance(roster, SubagentRoster):
        raise RuntimeError("preset sub-agent provider requires the declaring roster")
    return roster.build(str(factory_kwargs["name"]), extras.get("_parent_model"))


_PROVIDER_REGISTERED = False


def register_preset_subagent_provider() -> None:
    """Register the preset provider once per process."""
    global _PROVIDER_REGISTERED
    if _PROVIDER_REGISTERED:
        return
    from openjiuwen.harness.schema.deep_agent_spec import register_subagent_provider

    register_subagent_provider(PRESET_SUBAGENT_PROVIDER, _build_preset_subagent)
    _PROVIDER_REGISTERED = True


def roster_to_specs(
    roster: SubagentRoster,
    *,
    factory_name: str = PRESET_SUBAGENT_PROVIDER,
    card_id_prefix: str = "",
) -> list[Any]:
    """Return one preset ``SubAgentSpec`` per declared sub-agent."""
    from openjiuwen.harness.schema.deep_agent_spec import SubAgentSpec
    from openjiuwen.harness.subagent_compose import PRESET_ORIGIN

    return [
        SubAgentSpec(
            agent_card=AgentCard(
                id=f"{card_id_prefix}.{name}" if card_id_prefix else name,
                name=name,
            ),
            system_prompt="",
            factory_name=factory_name,
            factory_kwargs={"name": name},
            origin=PRESET_ORIGIN,
        )
        for name in roster.names()
    ]


async def compose_roster(
    roster: SubagentRoster, *, bus: Any, language: str, reserved_names: tuple[str, ...] = (),
) -> list[Any]:
    """Return the specs to build after extension packages changed the roster."""
    from openjiuwen.harness.subagent_compose import compose_subagent_specs

    register_preset_subagent_provider()
    return await compose_subagent_specs(
        roster_to_specs(roster), bus=bus, language=language, reserved_names=reserved_names,
    )


def build_composed_roster(
    specs: list[Any],
    roster: SubagentRoster,
    *,
    model: Any,
    bus: Any,
    language: str,
) -> list[Any]:
    """Build the composed specs: kept presets through the roster, the rest from their spec."""
    from openjiuwen.harness.schema.build_context import BuildContext
    from openjiuwen.harness.subagent_compose import build_composed_subagents

    context = BuildContext(language=language, extension_bus=bus)
    context.extras[ROSTER_EXTRAS_KEY] = roster
    context.extras["_parent_model"] = model
    # Preludes also cover state other components read, so they run even when
    # every preset was removed.
    roster.prepare()
    return build_composed_subagents(specs, parent_model=model, language=language, context=context)


__all__ = [
    "PRESET_SUBAGENT_PROVIDER",
    "ROSTER_EXTRAS_KEY",
    "SubagentBuilder",
    "SubagentRoster",
    "build_composed_roster",
    "compose_roster",
    "register_preset_subagent_provider",
    "roster_to_specs",
    "supports_subagent_events",
    "supports_subagent_output",
]
