# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Per-turn file tools for explicitly selected personal application roles."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from functools import partial
from pathlib import Path
from typing import Any

from openjiuwen.core.foundation.tool import Tool


FileInvoker = Callable[[dict[str, Any]], Awaitable[dict[str, Any] | str]]


def role_file_tools(
    names: set[str], language: str,
) -> dict[str, tuple[str, dict[str, Any], FileInvoker]]:
    """Pair each selected card with its invocation and turn-local read history."""
    from openjiuwen.core.sys_operation import LocalWorkConfig, SysOperation, SysOperationCard
    from openjiuwen.harness.tools.filesystem import (
        EditFileTool, GlobTool, GrepTool, ListDirTool, ReadFileTool, WriteFileTool,
    )

    factories = {
        "glob": GlobTool,
        "grep": GrepTool,
        "list_files": ListDirTool,
        "read_file": partial(ReadFileTool, enable_image_multimodal=False),
        "write_file": WriteFileTool,
        "edit_file": EditFileTool,
    }
    tools: dict[str, Tool] = {}
    core_names = names & factories.keys()
    if core_names:
        operation = SysOperation(SysOperationCard(id=f"app-role-{uuid.uuid4().hex}", work_config=LocalWorkConfig()))
        for name, factory in factories.items():
            if name in core_names:
                tools[name] = factory(operation, language=language)
    if "diff_files" in names:
        from jiuwenswarm.agents.harness.common.tools.diff_tools import diff_files

        tools["diff_files"] = diff_files
    if "read_spreadsheet" in names:
        from jiuwenswarm.agents.harness.common.tools.spreadsheet_tools import read_spreadsheet

        tools["read_spreadsheet"] = read_spreadsheet
    if "read_pptx" in names:
        from jiuwenswarm.agents.harness.common.tools.pptx_tools import read_pptx

        tools["read_pptx"] = read_pptx
    if names & {"inspect_archive", "extract_archive"}:
        from jiuwenswarm.agents.harness.common.tools.archive_tools import extract_archive, inspect_archive

        for tool in (inspect_archive, extract_archive):
            if tool.card.name in names:
                tools[tool.card.name] = tool
    observed: set[Path] = set()
    return {
        name: (*_role_file_card(tool, language), partial(_invoke_role_file, tool, observed, language))
        for name, tool in tools.items()
    }


_DIRECTORY_TOOLS = {"list_files", "glob", "grep"}
_FILE_DESCRIPTIONS_CN = {
    "diff_files": "对比两个工作区文件（file_a、file_b）或两段文本（text_a、text_b），返回带行号的差异。",
    "read_spreadsheet": "读取 Excel 或 CSV 表格，可指定 sheet_name、start_row、max_rows，返回 Markdown 表格。",
    "read_pptx": "读取 PPTX 的标题、正文、表格和备注。用 slides 指定页码，例如 1-3,5。",
    "inspect_archive": "预览压缩包文件树、文件数量和大小，不解压。可用 max_items 限制条数。",
    "extract_archive": "解压 ZIP 或 TAR 等压缩包。默认输出到同级的压缩包名称加 _extracted 的目录。",
}


def _role_file_card(tool: Tool, language: str) -> tuple[str, dict[str, Any]]:
    name = tool.card.name
    description = tool.card.description
    if language == "cn":
        description = _FILE_DESCRIPTIONS_CN.get(name, description)
    description += " 路径使用绝对路径。" if language == "cn" else " Use absolute paths."
    if name in {"write_file", "edit_file"}:
        description += " 修改已有文件前须在本轮先读取。" if language == "cn" else " Read existing files first this turn."
    if name == "extract_archive":
        description += " 仅解压至新目录或空目录。" if language == "cn" else " Extract only to a new or empty directory."
    parameters = tool.card.input_params
    if name in _DIRECTORY_TOOLS:
        required = list(dict.fromkeys([*parameters.get("required", []), "path"]))
        parameters = {**parameters, "required": required}
    return description, parameters


def extraction_arguments(arguments: dict[str, Any]) -> dict[str, Any]:
    """Expose the effective destination to the host policy before extraction."""
    archive = arguments.get("archive_path")
    target = arguments.get("target_dir")
    if isinstance(archive, str) and target is None:
        path = Path(archive.strip())
        if path.name:
            target = str(path.with_name(path.stem.removesuffix(".tar") + "_extracted"))
    if isinstance(target, str):
        return {**arguments, "target_dir": target.strip()}
    return arguments


def _empty_destination(path: Path) -> bool:
    return not path.exists() or (path.is_dir() and not any(path.iterdir()))


async def _invoke_role_file(
    tool: Tool, observed: set[Path], language: str, arguments: dict[str, Any],
) -> dict[str, Any] | str:
    name = tool.card.name
    invalid_path = {"error": "请使用绝对路径。" if language == "cn" else "Use an absolute path."}
    if name == "diff_files":
        for key in ("file_a", "file_b"):
            value = arguments.get(key)
            if value is not None and (not isinstance(value, str) or not Path(value).is_absolute()):
                return invalid_path
        return await tool.invoke(arguments)
    field = "path" if name in _DIRECTORY_TOOLS else "file_path"
    if name in {"inspect_archive", "extract_archive"}:
        field = "archive_path"
    value = arguments.get(field)
    if not isinstance(value, str) or not Path(value).is_absolute():
        return invalid_path
    path = Path(value)
    if name == "extract_archive":
        arguments = extraction_arguments(arguments)
        target = arguments.get("target_dir")
        if not isinstance(target, str) or not Path(target).is_absolute():
            return invalid_path
        if not await asyncio.to_thread(_empty_destination, Path(target)):
            return {"error": "请选择新目录或空目录。" if language == "cn" else "Choose a new or empty directory."}
    # Core's file read registry is shared. Require this role to see an existing file itself.
    if name in {"write_file", "edit_file"} and path not in observed and await asyncio.to_thread(path.exists):
        return {"error": "本轮请先读取目标文件。" if language == "cn" else "Read the file first in this turn."}
    result = await tool.invoke(arguments)
    # Local functions return text directly. Core filesystem tools return ToolOutput.
    if isinstance(result, str):
        return result
    if name in {"glob", "grep"}:
        return tool.render_for_llm(result)
    if not result.success:
        return {"error": result.error}
    if name in {"read_file", "write_file", "edit_file"}:
        observed.add(path)
    # Keep the original file snapshot out of the model conversation.
    data = dict(result.data)
    data.pop("original_file", None)
    return data
