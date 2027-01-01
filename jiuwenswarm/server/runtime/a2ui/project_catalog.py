# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Project A2UI catalog: the SDK Basic catalog merged with the jiuwenswarm Chart component.

A2UI selects the first registered catalog when the client provides no capability
information, so jiuwenswarm registers exactly one "Basic + Chart" project catalog
instead of registering Basic and Chart side by side. The SDK is not modified: the
provider deep-copies the Basic catalog load result and merges the project Chart
schema fragment from ``resources/a2ui/chart_catalog.json``.
"""

from __future__ import annotations

import copy
import json
from importlib.resources import files
from typing import Any

from a2ui.basic_catalog.provider import BasicCatalog
from a2ui.schema.catalog import CatalogConfig
from a2ui.schema.catalog_provider import A2uiCatalogProvider
from a2ui.schema.constants import CATALOG_COMPONENTS_KEY, CATALOG_ID_KEY, VERSION_0_8


PROJECT_CATALOG_NAME = "jiuwenswarm-basic-chart"
PROJECT_CATALOG_ID = "https://jiuwenswarm.local/a2ui/v0_8/basic_chart_catalog.json"

_CHART_FRAGMENT_PACKAGE = "jiuwenswarm.server.runtime"
_CHART_FRAGMENT_PARTS = ("resources", "a2ui", "chart_catalog.json")


def _load_chart_fragment() -> dict[str, Any]:
    resource = files(_CHART_FRAGMENT_PACKAGE)
    for part in _CHART_FRAGMENT_PARTS:
        resource = resource.joinpath(part)
    with resource.open("r", encoding="utf-8") as f:
        fragment = json.load(f)
    if not isinstance(fragment, dict):
        raise ValueError("A2UI Chart catalog fragment must be a JSON object")
    return fragment


class ProjectCatalogProvider(A2uiCatalogProvider):
    """Loads the merged "Basic + Chart" project catalog schema."""

    def __init__(self, version: str) -> None:
        self.version = version

    def load(self) -> dict[str, Any]:
        base_config = BasicCatalog.get_config(version=self.version)
        merged = copy.deepcopy(base_config.provider.load())
        if not isinstance(merged, dict):
            raise ValueError("Basic A2UI catalog did not load as a JSON object")

        fragment = _load_chart_fragment()
        fragment_components = fragment.get(CATALOG_COMPONENTS_KEY)
        if not isinstance(fragment_components, dict) or not fragment_components:
            raise ValueError("A2UI Chart catalog fragment must define components")

        components = merged.setdefault(CATALOG_COMPONENTS_KEY, {})
        if not isinstance(components, dict):
            raise ValueError("Basic A2UI catalog components must be a JSON object")
        for name, schema in fragment_components.items():
            if name in components:
                raise ValueError(
                    f"A2UI project catalog component {name!r} collides with the Basic catalog"
                )
            components[name] = schema

        merged[CATALOG_ID_KEY] = PROJECT_CATALOG_ID
        return merged


def get_project_catalog_config(
    version: str = VERSION_0_8,
    *,
    examples_path: str | None = None,
) -> CatalogConfig:
    """Return the CatalogConfig for the merged "Basic + Chart" project catalog."""
    if version != VERSION_0_8:
        raise ValueError(f"Unsupported A2UI protocol version: {version}")
    return CatalogConfig(
        name=PROJECT_CATALOG_NAME,
        provider=ProjectCatalogProvider(version),
        examples_path=examples_path,
    )


__all__ = [
    "PROJECT_CATALOG_ID",
    "PROJECT_CATALOG_NAME",
    "ProjectCatalogProvider",
    "get_project_catalog_config",
]
