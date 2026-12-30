# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Action names and required scope fields shared by A4P tools and the permission rail."""

ACTION_SCOPE_POLICY: dict[str, tuple[str, ...]] = {
    "bash": ("command",),
    "mcp_exec_command": ("command",),
    "create_terminal": ("cmd",),
    "write_file": ("file_path",),
    "edit_file": ("file_path",),
    "acp_chat": ("agent",),
    "read_file": ("file_path",),
    "list_files": ("path",),
    "glob": ("path",),
    "grep": ("path",),
}


def get_a4p_supported_action_names() -> tuple[str, ...]:
    """Return the tools that can be submitted for A4P approval."""
    return tuple(ACTION_SCOPE_POLICY)
