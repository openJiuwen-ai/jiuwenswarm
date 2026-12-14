# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""兼容别名：MCP 包清单解析已下沉 ``jiuwenswarm.common.mcp_package_manifest``。"""

from jiuwenswarm.common.mcp_package_manifest import (  # noqa: F401
    McpPackageError,
    McpPackageManifest,
    PACKAGE_DIR_NAME_MAX_BYTES,
    is_existing_package_dir,
    is_valid_package_dir_name,
    iter_mcp_packages,
    load_mcp_package,
    resolve_mcp_package,
    validate_package_dir_name,
)

__all__ = [
    "McpPackageError",
    "McpPackageManifest",
    "PACKAGE_DIR_NAME_MAX_BYTES",
    "is_existing_package_dir",
    "is_valid_package_dir_name",
    "load_mcp_package",
    "iter_mcp_packages",
    "resolve_mcp_package",
    "validate_package_dir_name",
]
