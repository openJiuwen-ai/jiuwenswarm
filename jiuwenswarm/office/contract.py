# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The contract of an Office app (``powerpoint/``), shared by the backend and the task pane build.

* ``tools.json``  - every tool the task pane runs: its model schema, ``annotations``
  (which tell how the tool is offered) and ``host_requirements``: by platform
  (``office``, ``wps``), what a host of that platform must offer to run it. A
  tool runs only on the platforms it names;
* ``profile.json`` - the wire identity the task pane build reads.

The same directory is the app template a conversation of the app loads
(``manifest.json``: its persona, rail and skills).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from openjiuwen.core.foundation.tool import ToolCard, ToolExecution, ToolExposure

_TOOL_FIELDS = frozenset({"type", "name", "description", "input_schema", "annotations", "host_requirements"})
_ANNOTATION_FIELDS = frozenset({"mutating", "exposure", "parallel_safe"})
_SCHEMA_REFERENCES = frozenset({"$ref", "definitions", "$defs"})
PLATFORMS = frozenset({"office", "wps"})
_REQUIREMENT_FIELDS = frozenset({"sets", "worker"})


@dataclass(frozen=True)
class ToolAnnotations:
    mutating: bool
    exposure: ToolExposure
    parallel_safe: bool

    @classmethod
    def parse(cls, name: str, raw: Any) -> "ToolAnnotations":
        from openjiuwen.core.foundation.tool import ToolExposure

        if not isinstance(raw, dict) or set(raw) != _ANNOTATION_FIELDS:
            raise ValueError(f"tool {name} needs annotations with exactly {sorted(_ANNOTATION_FIELDS)}")
        if not isinstance(raw["mutating"], bool) or not isinstance(raw["parallel_safe"], bool):
            raise ValueError(f"tool {name} has non-boolean annotations")
        if raw["exposure"] not in {exposure.value for exposure in ToolExposure}:
            raise ValueError(f"tool {name} has an invalid exposure annotation")
        return cls(mutating=raw["mutating"], exposure=ToolExposure(raw["exposure"]),
                   parallel_safe=raw["parallel_safe"])


@dataclass(frozen=True)
class ContractTool:
    name: str
    description: str
    input_schema: dict[str, Any]
    annotations: ToolAnnotations

    def card(self) -> ToolCard:
        """A new card for one agent: registering a card qualifies its id with the agent."""
        from openjiuwen.core.foundation.tool import ToolCard, ToolExecution

        return ToolCard(
            name=self.name, description=self.description, input_params=self.input_schema,
            exposure=self.annotations.exposure, execution=ToolExecution.CLIENT,
            parallel_safe=self.annotations.parallel_safe, idempotent=False,
        )


@lru_cache(maxsize=None)
def load_contract(package_dir: Path) -> tuple[ContractTool, ...]:
    """The tools of a package's ``tools.json``, checked."""
    raw_tools = json.loads((package_dir / "tools.json").read_text("utf-8"))
    if not isinstance(raw_tools, list) or not raw_tools:
        raise ValueError(f"{package_dir.name}/tools.json must be a non-empty array")
    tools = tuple(_parse_tool(raw) for raw in raw_tools)
    if len({tool.name for tool in tools}) != len(tools):
        raise ValueError(f"{package_dir.name}/tools.json declares a tool twice")
    return tools


def _parse_tool(raw: Any) -> ContractTool:
    if not isinstance(raw, dict) or set(raw) != _TOOL_FIELDS:
        raise ValueError(f"a tool needs exactly the fields {sorted(_TOOL_FIELDS)}")
    name, description, schema = raw["name"], raw["description"], raw["input_schema"]
    if raw["type"] != "custom" or not isinstance(name, str) or not name:
        raise ValueError("a tool must be a named custom tool")
    if not isinstance(description, str) or not description.strip():
        raise ValueError(f"tool {name} needs a description")
    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise ValueError(f"tool {name} input_schema must be an object schema")
    if _has_schema_reference(schema):
        raise ValueError(f"tool {name} input_schema must be self-contained")
    _check_host_requirements(name, raw["host_requirements"])
    return ContractTool(name=name, description=description, input_schema=schema,
                        annotations=ToolAnnotations.parse(name, raw["annotations"]))


def _check_host_requirements(name: str, raw: Any) -> None:
    if not isinstance(raw, dict) or not raw or not set(raw) <= PLATFORMS:
        raise ValueError(f"tool {name} host_requirements must name one or more of the platforms {sorted(PLATFORMS)}")
    for platform, needs in raw.items():
        if not _is_platform_requirement(needs):
            raise ValueError(f"tool {name} host_requirements.{platform} may hold only sets (name: version) and worker")


def _is_platform_requirement(needs: Any) -> bool:
    if not isinstance(needs, dict) or not set(needs) <= _REQUIREMENT_FIELDS:
        return False
    sets = needs.get("sets", {})
    if not isinstance(needs.get("worker", False), bool) or not isinstance(sets, dict):
        return False
    return all(isinstance(key, str) and isinstance(value, str) for key, value in sets.items())


def _has_schema_reference(value: Any) -> bool:
    if isinstance(value, dict):
        return bool(_SCHEMA_REFERENCES & set(value)) or any(_has_schema_reference(child) for child in value.values())
    if isinstance(value, list):
        return any(_has_schema_reference(child) for child in value)
    return False
