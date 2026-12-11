"""Coding Memory tools and manager share one app-owned workspace.

The real manager and the registered pinned tools run in a fresh interpreter.
The test writes a note through ``coding_memory_write``, reads it back through
``coding_memory_read``, and proves the task project is untouched.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parents[4]

_SCRIPT = r"""
import asyncio
import hashlib
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

def deny_network(event, _args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
        raise AssertionError("unexpected network access: " + event)

sys.addaudithook(deny_network)

from jiuwenswarm.server.runtime.agent_adapter import interface_code
from openjiuwen.core.memory.lite.internal import list_memory_files
from openjiuwen.core.runner import Runner
from openjiuwen.core.single_agent.ability_manager import AbilityManager
from openjiuwen.core.sys_operation import SysOperation, SysOperationCard, OperationMode
from openjiuwen.core.sys_operation.config import LocalWorkConfig
from openjiuwen.harness.tools.coding_memory import (
    CodingMemoryReadTool,
    CodingMemoryWriteTool,
)
from openjiuwen.harness.workspace.workspace import Workspace

root = Path(os.environ["CASE_ROOT"]).resolve()
project = root / "project"
project.mkdir()
(project / "app.py").write_text("keep\n", encoding="utf-8")
(project / "USER.md").write_text("task-user\n", encoding="utf-8")
(project / "memory.db").write_text("task-database\n", encoding="utf-8")
before = {
    str(path.relative_to(project)): hashlib.sha256(path.read_bytes()).hexdigest()
    for path in sorted(project.rglob("*"))
    if path.is_file()
}

state = root / "state"
state.mkdir()
rail = interface_code.create_coding_memory_rail(
    project_dir=str(project), agent_workspace_dir=str(state), config={}
)
memory = Path(rail._coding_memory_dir).resolve()
rail.set_workspace(Workspace(root_path=str(project), language="en"))
workspace = rail.workspace
user = Path(workspace.get_node_path("USER.md"))
daily_rel = workspace.get_directory("daily_memory")
daily = memory / daily_rel
daily.mkdir(parents=True)
user.write_text("app-user\n", encoding="utf-8")
(daily / "state-only.md").write_text("app-daily\n", encoding="utf-8")

operation = SysOperation(SysOperationCard(
    id="coding-memory-test",
    mode=OperationMode.LOCAL,
    work_config=LocalWorkConfig(
        sandbox_root=[str(project), str(state), str(memory)],
        restrict_to_sandbox=True,
    ),
))
rail.set_sys_operation(operation)
ability_manager = AbilityManager()
agent = SimpleNamespace(
    card=SimpleNamespace(id="coding-memory-agent"),
    ability_manager=ability_manager,
)
rail.init(agent)
tool_context = rail._tool_ctx

async def main() -> None:
    await rail._init_coding_memory_manager(SimpleNamespace(agent=agent))
    manager = rail._manager
    if manager is None:
        raise AssertionError("Coding Memory manager did not initialize")

    write_card = ability_manager.get("coding_memory_write")
    read_card = ability_manager.get("coding_memory_read")
    write_tool = Runner.resource_mgr.get_tool(write_card.id)
    read_tool = Runner.resource_mgr.get_tool(read_card.id)
    if not isinstance(write_tool, CodingMemoryWriteTool):
        raise AssertionError(type(write_tool))
    if not isinstance(read_tool, CodingMemoryReadTool):
        raise AssertionError(type(read_tool))

    note = (
        "---\nname: probe\ndescription: project note\ntype: project\n---\n\n"
        "private-memory-marker"
    )
    written = await write_tool.invoke({"path": "evidence.md", "content": note})
    if not written.success:
        raise AssertionError(written)
    read = await read_tool.invoke({"path": "evidence.md"})
    if not read.success:
        raise AssertionError(read)

    database_path = manager.db.execute("PRAGMA database_list").fetchone()[2]
    listed = sorted(
        str(Path(path).resolve().relative_to(memory))
        for path in list_memory_files(workspace, node_name="coding_memory")
    )
    result = {
        "memory": str(memory),
        "root_path": str(Path(workspace.root_path).resolve()),
        "coding_node": str(Path(workspace.get_node_path("coding_memory")).resolve()),
        "memory_node": str(Path(workspace.get_node_path("memory")).resolve()),
        "daily_directory": daily_rel,
        "user_node": str(user.resolve()),
        "tool_workspace_node": str(Path(tool_context.workspace.get_node_path("coding_memory")).resolve()),
        "manager_memory_dir": str(Path(manager.memory_dir).resolve()),
        "manager_db_path": str(Path(manager.db_path).resolve()),
        "database_path": str(Path(database_path).resolve()),
        "journal_mode": manager.db.execute("PRAGMA journal_mode").fetchone()[0],
        "wal_exists": Path(manager.db_path + "-wal").exists(),
        "shm_exists": Path(manager.db_path + "-shm").exists(),
        "watchers": sorted(str(Path(path).resolve()) for path in manager._watcher_paths),
        "daily_memory_exists": daily.is_dir(),
        "listed": listed,
        "write_success": bool(written.success),
        "write_mode": written.data["mode"],
        "read_success": bool(read.success),
        "read_path": str(Path(read.data["path"]).resolve()),
        "read_content": read.data["content"],
        "disk_content": (memory / "evidence.md").read_text(encoding="utf-8"),
        "index_has_entry": "](evidence.md)" in (memory / "MEMORY.md").read_text(encoding="utf-8"),
        "project": before,
    }
    await manager.close()
    Path(os.environ["RESULT_PATH"]).write_text(json.dumps(result), encoding="utf-8")

asyncio.run(main())
"""


def test_coding_memory_tools_and_manager_share_app_owned_workspace(tmp_path):
    case_root = tmp_path / "case"
    case_root.mkdir()
    result_path = tmp_path / "result.json"
    script = tmp_path / "driver.py"
    script.write_text(_SCRIPT, encoding="utf-8")
    existing_pythonpath = os.environ.get("PYTHONPATH", "")
    environment = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(tmp_path / "home"),
        "JIUWENSWARM_DATA_DIR": str(tmp_path / "data"),
        "PYTHONPATH": (
            f"{ROOT}{os.pathsep}{existing_pythonpath}"
            if existing_pythonpath else str(ROOT)
        ),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPYCACHEPREFIX": str(tmp_path / "pycache"),
        "CASE_ROOT": str(case_root),
        "RESULT_PATH": str(result_path),
    }
    completed = subprocess.run(
        [sys.executable, str(script)],
        env=environment,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert completed.returncode == 0, completed.stderr
    observed = json.loads(result_path.read_text(encoding="utf-8"))

    project = case_root / "project"
    memory = Path(observed["memory"])
    assert memory.is_relative_to((case_root / "state").resolve())
    assert observed["root_path"] == str(memory)
    assert observed["coding_node"] == str(memory)
    assert observed["memory_node"] == str(memory)
    assert observed["tool_workspace_node"] == str(memory)
    assert observed["daily_directory"] == "daily_memory"
    assert observed["user_node"] == str(memory / "USER.md")

    assert observed["manager_memory_dir"] == str(memory)
    assert observed["manager_db_path"] == str(memory / "memory.db")
    assert observed["database_path"] == str(memory / "memory.db")
    assert observed["journal_mode"].lower() == "wal"
    assert observed["wal_exists"] is True
    assert observed["shm_exists"] is True
    assert observed["daily_memory_exists"] is True
    assert str(memory) in observed["watchers"]
    assert str(memory / "daily_memory") in observed["watchers"]
    assert all(Path(path).is_relative_to(memory) for path in observed["watchers"])
    assert observed["listed"] == [
        "MEMORY.md",
        "USER.md",
        "daily_memory/state-only.md",
        "evidence.md",
    ]

    assert observed["write_success"] is True
    assert observed["write_mode"] == "create"
    assert observed["read_success"] is True
    assert observed["read_path"] == str(memory / "evidence.md")
    assert "private-memory-marker" in observed["read_content"]
    assert "name: probe" in observed["read_content"]
    assert "description: project note" in observed["read_content"]
    assert observed["disk_content"] == observed["read_content"]
    assert "private-memory-marker" in observed["disk_content"]
    assert (memory / "evidence.md").read_text(encoding="utf-8") == observed["disk_content"]
    assert observed["index_has_entry"] is True

    manifest = {
        str(path.relative_to(project)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(project.rglob("*"))
        if path.is_file()
    }
    assert manifest == observed["project"]
    assert (project / "memory.db").read_text(encoding="utf-8") == "task-database\n"
    assert not (project / "evidence.md").exists()
