"""What the agent-side wiring promises: every shipped configuration key is read,
every tool is in the permission table, and the hooks sit where the core files need
them to sit.
"""

from __future__ import annotations

import ast
import inspect
import pathlib
import re

import yaml

import jiuwenswarm
from jiuwenswarm.clouddoc.tools.toolkit import ALL_TOOL_NAMES

REPO = pathlib.Path(jiuwenswarm.__file__).resolve().parents[1]
CONFIG = pathlib.Path(jiuwenswarm.__file__).parent / "resources" / "config.yaml"


def _clouddoc_config() -> dict:
    with open(CONFIG, encoding="utf-8") as fh:
        return yaml.safe_load(fh)["clouddoc"]


def _docstring_node(node: ast.AST) -> ast.Constant | None:
    if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
        return None
    first = node.body[0] if node.body else None
    if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
        return first.value if isinstance(first.value.value, str) else None
    return None


def _string_reads(path: pathlib.Path) -> set[str]:
    """String literals in one module, leaving out docstrings and write subscripts:
    a comment or a write-back is not a read.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    skip = {id(doc) for n in ast.walk(tree) if (doc := _docstring_node(n)) is not None}
    skip |= {
        id(n.slice)
        for n in ast.walk(tree)
        if isinstance(n, ast.Subscript) and not isinstance(n.ctx, ast.Load)
    }
    return {
        n.value
        for n in ast.walk(tree)
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in skip
    }


def test_every_shipped_config_key_is_consumed():
    """A key nobody reads is a setting that silently does nothing."""
    cfg = _clouddoc_config()
    keys = {k for k in cfg if k != "rail"} | set(cfg.get("rail") or {})
    used: set[str] = set()
    for path in (REPO / "jiuwenswarm" / "clouddoc").rglob("*.py"):
        used |= _string_reads(path)
    unread = sorted(keys - used)
    assert not unread, f"no code reads these configuration keys: {unread}"


def test_the_shipped_section_is_off_and_names_no_connection():
    cfg = _clouddoc_config()
    assert cfg["enabled"] is False
    assert cfg["connections"] == []


def test_every_clouddoc_tool_is_registered_in_the_permission_table():
    """An unlisted tool is not "unconstrained": the permission layer resolves a
    missing level to deny. So a tool missing here works until a deployment enables
    permissions, and then fails closed, silently.
    """
    text = CONFIG.read_text("utf-8")
    listed = set(re.findall(r"^\s+(clouddoc_\w+): ", text, re.MULTILINE))
    actual = set(ALL_TOOL_NAMES)
    assert actual - listed == set(), f"missing from the permission table: {sorted(actual - listed)}"
    assert listed - actual == set(), f"in the permission table but gone: {sorted(listed - actual)}"


def test_the_unattended_decision_precedes_the_ask_user_bypass():
    """ask_user is let through unconditionally outside avatar scenes, and calling it
    on an unattended turn waits until the turn times out; the ``perm_ctx is None``
    early return would likewise leave the decision unreachable.
    """
    from jiuwenswarm.agents.harness.common.rails.interrupt import interrupt_helpers

    src = inspect.getsource(interrupt_helpers)
    i_scene = src.index("unattended_scene(inp.normalized_tool_name")
    i_askuser = src.index('inp.normalized_tool_name == "ask_user"')
    i_permctx = src.index("if perm_ctx is None:")
    assert i_scene < i_askuser
    assert i_scene < i_permctx


def test_the_adapter_refreshes_the_snapshot_last_on_every_session_update():
    """The call ends the per-request tool refresh, so a chat turn empties the
    snapshot before anything else in the turn reads it.
    """
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep

    src = inspect.getsource(interface_deep.JiuWenSwarmDeepAdapter._update_session_tools)
    call, rest = src.split("self._clouddoc.update(")[1].split("\n        )\n", 1)
    assert "config_base=config_base" in call
    assert "_register_agent_owned_tool" in call
    assert rest.strip() == "", "something runs after the co-scribe refresh"


def test_every_turn_closes_the_set_after_the_whole_runtime_refresh():
    """Tools are still added after the co-scribe refresh (user_todos in the code
    adapter, the memory write tools), so every turn's runtime update goes through the
    one wrapper that strips again at the end.
    """
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep

    src = inspect.getsource(interface_deep)
    assert src.count("await self._update_runtime_config(") == 1
    assert src.count("await self._prepare_turn_runtime(") == 3
    wrapper = inspect.getsource(interface_deep.JiuWenSwarmDeepAdapter._prepare_turn_runtime)
    i_update = wrapper.index("await self._update_runtime_config(runtime_config)")
    i_close = wrapper.index("self._clouddoc.enforce_closed_set(self._instance)")
    assert i_update < i_close


def test_every_permission_rail_build_carries_the_snapshot():
    """The rail is built in three places: the profile table, a hot reload, and the
    smart-permission group. One without the snapshot leaves its turns parked
    behind prompts nobody answers.
    """
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep

    adapter = interface_deep.JiuWenSwarmDeepAdapter
    for method in (
        adapter._permission_interrupt_rail_infos,
        adapter._build_session_permission_group,
    ):
        assert "self._clouddoc.turn_snapshot" in inspect.getsource(method), method.__name__
    src = inspect.getsource(interface_deep)
    for call in re.finditer(r"self\._permission_rail = build_permission_rail\(", src):
        body = src[call.end(): src.index("\n            )", call.end())]
        assert "unattended_clouddoc=self._clouddoc.turn_snapshot" in body


def test_the_file_guard_is_in_the_build_table_and_survives_a_reload():
    """The rail table builds it once; a hot reload re-collects the adapter's rails
    from ``_get_current_agent_rails``, and a rail missing there is dropped from the
    agent until the session is rebuilt.
    """
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep

    adapter = interface_deep.JiuWenSwarmDeepAdapter
    reload_src = inspect.getsource(adapter._get_current_agent_rails)
    assert "rails_list.append(self._clouddoc_file_guard_rail)" in reload_src
    table_src = inspect.getsource(interface_deep)
    assert '_RailBuildInfo("_clouddoc_file_guard_rail", self._build_clouddoc_file_guard_rail)' in table_src
