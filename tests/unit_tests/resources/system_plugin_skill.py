"""Shared locations and script loader for the single built-in system plugin skill."""

import importlib.util
from pathlib import Path
from types import ModuleType

SKILL_ROOT = (
    Path(__file__).resolve().parents[3]
    / "jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities"
    / "jiuwen-system-plugin-dev"
)
TEMPLATE = SKILL_ROOT / "templates/system-plugin"


def load_script(name: str) -> ModuleType:
    """Import a bundled helper without adding its directory to the global path."""
    path = SKILL_ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"system_plugin_{name}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
