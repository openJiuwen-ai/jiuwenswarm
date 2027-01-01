# -*- mode: python ; coding: utf-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
r"""JiuwenSwarm PyInstaller 打包配置。

构建前请先：
1. 安装依赖: uv sync --extra dev
2. 构建前端: cd jiuwenswarm/channels/web/frontend && npm run build
3. 执行平台 wrapper: .\scripts\build-exe.ps1 或 bash scripts/build-macos.sh / scripts/build-electron-exe.sh
"""

import glob
import hashlib
import importlib.util
import json
import os
import runpy
import shutil
import sys
import tempfile
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules, copy_metadata

block_cipher = None

PTC_TRUE_VALUES = frozenset(("1", "true", "yes", "on", "enabled"))
PTC_FALSE_VALUES = frozenset(("0", "false", "no", "off", "disabled"))


def is_ptc_packaging_enabled():
    raw_value = os.environ.get("JIUWENSWARM_PTC_ENABLED", "").strip().lower()
    if not raw_value:
        return False
    if raw_value in PTC_TRUE_VALUES:
        return True
    if raw_value in PTC_FALSE_VALUES:
        return False
    return False


ptc_packaging_requested = is_ptc_packaging_enabled()
ptc_packaging_enabled = sys.platform in {"win32", "darwin"} and ptc_packaging_requested

SPEC_DIR = os.path.abspath(globals().get("SPECPATH", os.getcwd()))
project_root = os.path.abspath(os.path.join(SPEC_DIR, os.pardir))
release_dependencies = runpy.run_path(os.path.join(project_root, "scripts", "release_dependencies.py"))
release_dependencies["validate_release_dependencies"](Path(project_root))
build_config_module = runpy.run_path(os.path.join(project_root, "scripts", "build_config.py"))
build_config = build_config_module["load_build_config"](Path(project_root))
computer_use_build = runpy.run_path(os.path.join(project_root, "scripts", "build_computer_use.py"))
computer_use_datas = computer_use_build["bundle_data"](Path(project_root))
runtime_config_path = Path(project_root, "jiuwenswarm", "common", "_build_config.py")
expected_runtime_config = build_config_module["render_runtime_python"](build_config)
if not runtime_config_path.is_file() or runtime_config_path.read_text(encoding="utf-8") != expected_runtime_config:
    raise SystemExit(
        "错误: Python 运行时构建配置未同步，请通过 build.sh、build-macos.sh 或 build-exe wrapper 构建"
    )

DATA_FILE_PATTERNS = ["**/*.yaml", "**/*.yml", "**/*.json", "**/*.md"]
EXTENSION_DATA_FILE_PATTERNS = ["**/*.py", *DATA_FILE_PATTERNS]
EXCLUDED_RESOURCE_DIRS = (
    "builtin_extension_pks",  # Staged together with the build digests below.
    os.path.join("agent", "workspace", "skills", "project-maintainer"),
)
OPENJIUWEN_DATA_EXCLUDES = [
    "**/AGENTS.md",
    "**/CLAUDE.md",
    "**/deepagents/tools/browser_move/.browser/**",
    "**/deepagents/tools/browser_move/.browser-profiles/**",
    "**/deepagents/tools/browser_move/.venv/**",
    "**/deepagents/tools/browser_move/logs/**",
    "**/deepagents/tools/browser_move/.env",
]




def collect_resources_data_files(source_dir, target_dir):
    data_files = []
    source_abs = os.path.normcase(os.path.abspath(source_dir))
    excluded_dirs = {
        os.path.normcase(os.path.abspath(os.path.join(source_dir, rel_path)))
        for rel_path in EXCLUDED_RESOURCE_DIRS
    }

    for root, dirs, files in os.walk(source_dir):
        root_abs = os.path.normcase(os.path.abspath(root))
        dirs[:] = [
            dirname for dirname in dirs
            if dirname != "__pycache__"
            if os.path.normcase(os.path.abspath(os.path.join(root, dirname))) not in excluded_dirs
        ]
        if any(root_abs == excluded or root_abs.startswith(excluded + os.sep) for excluded in excluded_dirs):
            continue

        # 这里 root 本身就是目录，dirname 会砍掉最后一级，导致
        # skills/<name>/SKILL.md 被错误放到 skills/SKILL.md，无子目录的技能整个消失。
        rel_dir = os.path.relpath(root, source_dir)
        if rel_dir == ".":
            rel_dir = ""
        dest_dir = os.path.normpath(os.path.join(target_dir, rel_dir))
        for filename in files:
            if root_abs == source_abs and (filename == ".env" or filename.endswith(".lock")):
                continue
            data_files.append((os.path.join(root, filename), dest_dir))

    return data_files




def collect_tree_python_modules(source_dir, package_roots):
    modules = []
    for package_root in package_roots:
        package_dir = os.path.join(source_dir, *package_root.split("."))
        for path in glob.glob(os.path.join(package_dir, "**", "*.py"), recursive=True):
            rel_path = os.path.relpath(path, source_dir)
            module_name = os.path.splitext(rel_path)[0].replace(os.sep, ".")
            if module_name.endswith(".__init__"):
                module_name = module_name[: -len(".__init__")]
            modules.append(module_name)
    return sorted(set(modules))


try:
    webview_datas = collect_data_files("webview")
except Exception as exc:
    raise SystemExit(
        "错误: 当前虚拟环境缺少 pywebview，请先安装后再打包。"
        "例如: pip install pywebview 或 uv sync --extra dev"
    ) from exc

# 只显式打包当前平台会用到的 pywebview 模块，
# 避免 collect_submodules("webview") 把 Android/Kivy 等后端也扫描进来。
webview_hiddenimports = [
    "webview",
    "webview.guilib",
    "webview.http",
    "webview.errors",
    "webview.event",
    "webview.localization",
    "webview.menu",
    "webview.screen",
    "webview.util",
    "webview.window",
]
if sys.platform == "win32":
    webview_hiddenimports.extend([
        "webview.platforms.edgechromium",
        "webview.platforms.winforms",
    ])
elif sys.platform == "darwin":
    webview_hiddenimports.extend([
        "webview.platforms.cocoa",
    ])

# 检查前端是否已构建
web_dist = os.path.join(project_root, "jiuwenswarm", "channels", "web", "frontend", "dist")
if not os.path.isdir(web_dist) or not os.listdir(web_dist):
    raise SystemExit(
        "错误: 请先构建前端。执行: cd jiuwenswarm/channels/web/frontend && npm install && npm run build"
    )

# 数据文件：resources（含 agent 模板）、前端构建产物
datas = webview_datas + [
    (os.path.join(project_root, "jiuwenswarm", "channels", "web", "frontend", "dist"), "jiuwenswarm/channels/web/frontend/dist"),
]
datas += computer_use_datas
# Bilibili's native CPU engine is prepared at build time; Tiny stays on demand.
try:
    _bilibili_builder = runpy.run_path(os.path.join(project_root, "scripts", "prepare_bilibili_transcription.py"))
    _bilibili_wheel = _bilibili_builder["prepare"](Path(project_root))
    datas.append((str(_bilibili_wheel), "jiuwenswarm/resources/bilibili-transcription"))
except (OSError, ValueError) as _bilibili_error:
    import logging

    logging.getLogger(__name__).warning("Bilibili native runtime was not bundled: %s", _bilibili_error)
if sys.platform in ("darwin", "win32"):
    datas += collect_data_files("computer_use", includes=["*.pyi", "py.typed"])
if sys.platform == "darwin":
    # The SDK launches this helper by file path to forward inherited descriptors.
    datas += collect_data_files("computer_use", include_py_files=True, includes=["native/driver_exec.py"])
# Every actual frozen backend build gets a distinct, bundled identity.
_identity_directory = tempfile.TemporaryDirectory(prefix="jiuwenswarm-build-identity-")
_identity_file = Path(_identity_directory.name, "_worker_build_identity.json")
_identity_helper = runpy.run_path(os.path.join(project_root, "jiuwenswarm", "common", "worker_build_identity.py"))
_identity_helper["write_build_identity"](_identity_file, Path(project_root))
datas.append((str(_identity_file), "jiuwenswarm"))
_build_metadata_file = Path(_identity_directory.name, "build-metadata.json")
build_config_module["write_build_metadata"](
    _build_metadata_file, build_config.version,
    builtin_dir=Path(project_root, "jiuwenswarm", "resources", "builtin_extension_pks"),
)
datas.append((str(_build_metadata_file), "jiuwenswarm/resources"))
datas.append((str(_build_metadata_file.parent / "builtin_extension_pks"), "jiuwenswarm/resources/builtin_extension_pks"))
_playwright_mcp_resource_dir = os.path.join(
    project_root,
    "jiuwenswarm",
    "resources",
    "runtime",
    "playwright-mcp",
)
_playwright_mcp_zip = os.path.join(
    _playwright_mcp_resource_dir,
    "playwright-mcp-0.0.78.zip",
)
_playwright_mcp_manifest = os.path.join(_playwright_mcp_resource_dir, "manifest.json")
for _required_playwright_resource in (_playwright_mcp_zip, _playwright_mcp_manifest):
    if not os.path.isfile(_required_playwright_resource):
        raise SystemExit(
            "ERROR: bundled Playwright MCP resource is missing: "
            f"{_required_playwright_resource}. Run scripts/update_playwright_mcp_runtime.py."
        )

_resource_datas = collect_resources_data_files(
    os.path.join(project_root, "jiuwenswarm", "resources"),
    "jiuwenswarm/resources",
)
# Keep the ZIP explicit: generic PyInstaller resource patterns historically
# covered only text data, while the browser runtime must remain a real file.
datas += [
    (
        _playwright_mcp_zip,
        "jiuwenswarm/resources/runtime/playwright-mcp",
    )
]
datas += [
    item
    for item in _resource_datas
    if os.path.normcase(os.path.abspath(item[0]))
    != os.path.normcase(os.path.abspath(_playwright_mcp_zip))
]
datas += [
    (
        os.path.join(project_root, "OPEN_SOURCE_SOFTWARE_NOTICE.md"),
        ".",
    )
]
datas += collect_data_files(
    "certifi",
    include_py_files=False,
    includes=["cacert.pem"],
)
# First-use extraction loads defaults and fallback language stoplists from disk.
datas += collect_data_files("trafilatura", include_py_files=False)
datas += collect_data_files("justext", include_py_files=False, includes=["stoplists/*.txt"])
# Runtime consumers read these sidecars directly from their module directories.
for _relative in (
    "channels/process_cli/protocol/schema.json",
    "agents/harness/common/auto_harness/issue_fix/code_rule.txt",
    "server/runtime/agent_adapter/browser_runtime_network_guard.js",
):
    datas.append((
        str(Path(project_root, "jiuwenswarm", _relative)),
        str(Path("jiuwenswarm", _relative).parent),
    ))
# Project A2UI Catalog fragments and examples live outside the shared resources tree.
datas += collect_resources_data_files(
    os.path.join(project_root, "jiuwenswarm", "server", "runtime", "resources", "a2ui"),
    "jiuwenswarm/server/runtime/resources/a2ui",
)
datas += collect_data_files("jiuwenswarm.server.runtime.designer.skills", include_py_files=False)
# Tool discovery parses these physical sources rather than importing PYZ modules.
datas += collect_data_files(
    "jiuwenswarm.agents.harness.common.tools",
    include_py_files=True,
    includes=["*_tools.py", "specs/*.py"],
)
datas += collect_data_files("jiuwenswarm.common.i18n", includes=["catalog/*.yaml"])
datas += collect_data_files("agent_gateway", include_py_files=False)
# PromptRegistry and Portal read these resources through importlib.resources.
memory_prompt_datas = collect_data_files("jiuwen_memory.construction", includes=["prompts.yaml"])
if not memory_prompt_datas:
    # Older SDKs read prompts from configuration only and ship no YAML.
    from jiuwen_memory.construction.prompt_registry import PromptRegistry

    if hasattr(PromptRegistry, "get_or_default"):
        raise SystemExit("PyInstaller could not collect jiuwen_memory/construction/prompts.yaml")
datas += memory_prompt_datas
datas += collect_data_files("jiuwen_memory_entry.portal", include_py_files=False)
memory_local_available = importlib.util.find_spec("jiuwen_memory_entry.local") is not None
if memory_local_available:
    # Local home initialization reads the template beside the frozen module.
    memory_local_datas = collect_data_files("jiuwen_memory_entry.local", includes=["service_template.yaml"])
    if not memory_local_datas:
        raise SystemExit("PyInstaller could not collect jiuwen_memory_entry/local/service_template.yaml")
    datas += memory_local_datas
# Newer Memory packages ship an optional onboarding skill; HTTP 0.2.2 does not require it.
memory_skill_datas = collect_data_files(
    "jiuwen_memory_adapter.continuity", includes=["skills/jiuwen-memory/SKILL.md"],
)
datas += memory_skill_datas
# The HTTP entry adds core to sys.path and imports files such as config_loader by bare name.
datas += collect_data_files("jiuwen_memory_entry.core", include_py_files=True, includes=["**/*.py"])
# Gateway reads the product version from the frozen WorkSwarm distribution metadata.
datas += copy_metadata("workswarm")
gateway_bundle = runpy.run_path(os.path.join(SPEC_DIR, "verify_gateway_adapter_bundle.py"))
datas += copy_metadata(gateway_bundle["gateway_distribution_name"](), recursive=True)
datas += copy_metadata("fastmcp", recursive=True)
datas += copy_metadata("mcp", recursive=True)
datas += copy_metadata("openjiuwen", recursive=True)
datas += collect_data_files("openjiuwen", include_py_files=False, excludes=OPENJIUWEN_DATA_EXCLUDES)
if os.name == "posix":
    _core_posix_helper_datas = collect_data_files(
        "openjiuwen", include_py_files=True, includes=["core/sys_operation/_posix_command.py"],
    )
    if not _core_posix_helper_datas:
        raise SystemExit("PyInstaller could not collect the Core POSIX command helper from openjiuwen")
    datas += _core_posix_helper_datas
# core 子进程以 [sys.executable, <script.py>] 形式重入的 personal_context 辅助脚本：
# 冻结态 .py 不落盘，exe 入口的 runpy 分支找不到文件会静默空转（容量提交、本地文档
# 解析全部失效）。按包内相对路径落盘，使 __file__ 相邻引用（with_name）能命中；
# 重入形态跨平台存在，Windows 冻结包同样需要。POSIX 进程组守护的 _posix_command.py
# 已由上方收集并经 exe 入口早期分发（_dispatch_core_posix_command）处理，不重复列。
_personal_context_helper_datas = collect_data_files(
    "openjiuwen",
    include_py_files=True,
    includes=[
        "harness/personal_context/_capacity_commit.py",
        "harness/personal_context/fetch/local_markdown.py",
    ],
)
if not _personal_context_helper_datas:
    raise SystemExit("PyInstaller could not collect the personal_context re-invocation helpers from openjiuwen")
datas += _personal_context_helper_datas
datas += collect_data_files(
    "a2ui",
    include_py_files=False,
    includes=["assets/0.8/*.json"],
)
# The extracted Gateway loads packaged extensions from physical Python files by path.
datas += collect_data_files(
    "agent_gateway.extensions",
    include_py_files=True,
    includes=EXTENSION_DATA_FILE_PATTERNS,
)
datas += collect_data_files(
    "jiuwenswarm.extensions",
    include_py_files=True,
    includes=EXTENSION_DATA_FILE_PATTERNS,
)
# Office app packages (manifest.json, persona/, rails/, skills/, tools.json, profile.json, review.md) and the icon set
# (fluent_icons/), read at runtime; the template loads its rail from rails/*.py.
datas += collect_data_files(
    "jiuwenswarm.office",
    include_py_files=True,
    includes=["powerpoint/**/*", "word/**/*", "excel/**/*", "fluent_icons/*"],
)
# DesignRail 的 config.yaml + skills/ 树（SKILL.md / workflows / references / scripts）
# 含 .mjs 脚本和 _templates/ 模板（脚本运行时读取），需额外 pattern
datas += collect_data_files(
    "jiuwenswarm.agents.harness.code.rails.sdd.design_rail",
    include_py_files=False,
    includes=["**/*.yaml", "**/*.yml", "**/*.json", "**/*.md", "**/*.mjs"],
)

# openjiuwen 使用动态导入，需要收集全部子模块
openjiuwen_submodules = collect_submodules("openjiuwen")
symphony_submodules = collect_submodules("jiuwenswarm.runtime.symphony")
# Gateway adapters are re-exported through package-level __getattr__ and
# import_module(), so PyInstaller cannot discover them from the import graph.
gateway_adapter_submodules = collect_submodules(
    "jiuwenswarm.server.runtime.gateway_adapter"
)
# The standalone Gateway also loads transport implementations dynamically.
gateway_submodules = collect_submodules("agent_gateway")
# The Runtime Worker is launched by module name through the frozen entrypoint's
# runpy dispatcher. PyInstaller cannot infer this subprocess entrypoint from
# the string passed to ``-m``, so bundle the package and all of its modules.
runtime_worker_submodules = collect_submodules(
    "jiuwenswarm.server.worker"
)
# The CLI channel is launched the same way (``-m jiuwenswarm.channels.cli.main``).
# PyInstaller cannot infer this entrypoint from the string passed to ``-m``,
# so bundle the package and all of its modules as well.
cli_channel_submodules = collect_submodules(
    "jiuwenswarm.channels.cli"
)
http2_submodules = [
    *collect_submodules("h2"),
    *collect_submodules("hpack"),
    *collect_submodules("hyperframe"),
]

# 部分包需要显式声明隐藏导入
lazy_runtime_submodules = []
memory_bundle = runpy.run_path(os.path.join(project_root, "scripts", "memory_bundle.py"))
lazy_runtime_submodules += list(memory_bundle["MEMORY_RUNTIME_MODULES"])
if memory_local_available:
    # The launcher names this module in a subprocess command instead of importing it.
    lazy_runtime_submodules.append("jiuwen_memory_entry.local.service")
for memory_package in memory_bundle["MEMORY_RUNTIME_PACKAGES"]:
    lazy_runtime_submodules += collect_submodules(memory_package, on_error="raise")

for lazy_package in (
    "agent_gateway",
    "jiuwenswarm.agents.harness.common.auto_harness",
    "jiuwenswarm.agents.harness.common.tools",
    "jiuwenswarm.agents.harness.common.rails",
    "jiuwenswarm.common.auth",
    # Management providers are selected by an explicit import_module registry.
    "jiuwenswarm.server.management",
    # Attachment exports resolve through __getattr__; Worker startup uses watch.
    "jiuwenswarm.server.client_attachments",
    "jiuwenswarm.agents.swarm",
    "jiuwenswarm.server.client_attachments",
    # An app template's rail file imports its rail (jiuwenswarm.office.rails) at load time.
    "jiuwenswarm.office",
):
    lazy_runtime_submodules += collect_submodules(lazy_package)

hiddenimports = collect_submodules("jiuwenswarm.server.worker") + lazy_runtime_submodules + ["jiuwenswarm.server.supervisor.shutdown"] + webview_hiddenimports + http2_submodules + [
    # server/worker/management_adapters.py registers _PROVIDERS by module name
    # and loads them with import_module(), which PyInstaller cannot follow. The
    # webui and voice adapters have no other importer; the package adapter is
    # reached only through an unrelated import, and the jiuwenmate one is built
    # by the execution host. Every registered module is declared so the rule
    # stays checkable (tests/unit_tests/scripts/test_frozen_management_adapters.py).
    "jiuwenswarm.extensions_v2.management.adapter",
    "jiuwenswarm.extensions_v2.webui.adapter",
    "jiuwenswarm.server.jiuwenmate.web_adapter",
    "jiuwenswarm.server.runtime.video_task.server_adapter",
    "jiuwenswarm.channels.cli.extension",  # Shared extension command in frozen subprocesses.
    "jiuwenswarm.common.extension_cli",
    # Installed Gateway packages import WebUI ops outside the entry point graph.
    "agent_gateway.extensions_v2.webui.ops",
    "jiuwenswarm.server.jiuwenmate.agent_mail_local_provider",
    "jiuwenswarm.server.jiuwenmate.dingtalk_cli_local_provider",
    # Full-duplex Python sources load by path, outside the static import graph.
    "jiuwenswarm.common.asr_client",
    "matplotlib",  # 论文 reporting 阶段生成结果图
    "pandas",  # pymilvus 依赖
    # ``--doctor`` imports these targets dynamically before business imports.
    # Keep them explicit so the installed executable can diagnose a broken
    # native dependency instead of reporting a PyInstaller collection gap.
    "tiktoken._tiktoken",
    "grpc._cython.cygrpc",
    "cryptography.hazmat.bindings._rust",
    "numpy",
    "pandas._libs.lib",
    "lxml.etree",
    "PIL._imaging",
    "bcrypt._bcrypt",
    "chromadb_rust_bindings",
    "tiktoken_ext",  # tiktoken 编码插件（cl100k_base 等）
    "tiktoken_ext.openai_public",
    "ruamel.yaml",
    "ruamel.yaml.reader",
    "ruamel.yaml.representer",
    "ruamel.yaml.nodes",
    "openjiuwen",
    "psutil",
    "aiosqlite",
    "croniter",
    "websockets",
    # The extension loader opens extension.py from disk in frozen builds.
    *collect_submodules("jiuwenswarm.extensions.app_market"),
    "jiuwenswarm.extensions.rea_setup.handlers",
    "jiuwenswarm.gateway.channel_manager.web.speech_handlers",
    "jiuwenswarm.gateway.channel_manager.web.updater_handlers",
    "jiuwenswarm.common.service_errors",
    "jiuwenswarm.common.speech",
    "jiuwenswarm.common.voice.input_stream",
    "jiuwenswarm.runtime.tool_calls",
    "jiuwenswarm.server.runtime.video_task.files",
    "loguru",
    "dotenv",
    "webview",
    "jiuwenswarm.channels.web.app_web",  # 静态文件服务
    "jiuwenswarm.channels.desktop.desktop_app",  # 桌面入口
    "jiuwenswarm.common.system_plugin_recovery_sidecar",
] + openjiuwen_submodules + symphony_submodules + gateway_adapter_submodules + runtime_worker_submodules + cli_channel_submodules
hiddenimports += gateway_submodules

if sys.platform == "win32":
    # portalocker 的 Windows 计时锁（LockFileEx 路径）在运行期延迟导入
    # pywin32 的纯 Python 引导模块；pywintypes/winerror/win32con 经
    # pywin32 的 .pth 路径（win32\lib\）挂载，PyInstaller 的模块图可能
    # 无法自动发现（DLL 已由二进制收集，模块缺进 PYZ 会在迁移文件锁处
    # 抛 ModuleNotFoundError 并导致迁移 300s 超时），显式声明兜底。
    hiddenimports += [
        "pywintypes",
        "winerror",
        "win32con",
        "win32api",
        "win32file",
        "win32timezone",  # GetFileInformationByHandle loads this when converting timestamps.
    ]

# 排除不需要的模块以减小体积（pandas 为 pymilvus/openjiuwen 所需，不可排除）
excludes = [
    "tkinter",
    "scipy",
    "numpy.tests",
    # Build-time CFFI helpers must not pull setuptools and its startup rthook
    # into every Front/Worker/MCP process. Runtime CFFI wheels stay collected.
    "setuptools",
    "_distutils_hack",
    "distutils",
    # cffi 2.x 的 distutils 垫片仅在 cffi 运行时编译路径使用（冻结应用不做
    # 运行时编译）；其顶层 `import distutils` 会触发 PyInstaller 内置
    # hook-distutils 的别名逻辑与上面的 excludes 冲突（ValueError: Target
    # module "distutils" already imported as "ExcludedModule"），随 setuptools
    # 一并排除。
    "cffi._shimmed_dist_utils",
    "pkg_resources",
    # External CLI SDKs and their native executables are optional runtimes.
    # Frozen Windows builds install verified wheels under the application directory on demand.
    # Other platforms keep their managed optional runtimes in the user data directory.
    "claude_agent_sdk",
    "openai_codex",
    "codex_cli_bin",
    # 测试框架辅助包（pytest 本体已 collect 进 PYZ）
    "tox",
    "hypothesis",
    "mock",
    "coverage",
]
if sys.platform in ("darwin", "win32"):
    hiddenimports += collect_submodules("computer_use") + collect_submodules("computer_use_mcp")
    hiddenimports += collect_submodules("computer_use_agent")

# 入口脚本位于 scripts 目录
entry_script = os.path.join(project_root, "scripts", "jiuwenswarm_exe_entry.py")
mcp_entry_script = os.path.join(project_root, "scripts", "openjiuwen_team_mcp_exe_entry.py")

# 图标路径（Windows 用 .ico，macOS 用 .icns）
icon_path = os.path.join(
    project_root, "jiuwenswarm", "channels", "web", "frontend", "public",
    "logo.ico" if sys.platform == "win32" else "logo.icns",
)

# Bundle the standalone ruff binary so that `python -m ruff` works inside
# the frozen exe. The `ruff` PyPI package is a thin Python wrapper around
# this native binary; the wrapper module is not collected into the PYZ, so
# the exe entry (jiuwenswarm_exe_entry.py) forwards `-m ruff` directly to
# the binary placed here.
import sysconfig as _sysconfig
_bundled_binaries = []
_upx_exclude = []

if ptc_packaging_enabled:
    # A single-segment maturin module-name is installed as a wrapper package:
    # ``jiuwenswarm_ptc_v8/__init__.py`` imports the actual extension from the
    # same package. Resolve the submodule so PyInstaller receives the native
    # binary rather than the wrapper's ``__init__.py``.
    _ptc_native_module = "jiuwenswarm_ptc_v8"
    _ptc_spec = importlib.util.find_spec(_ptc_native_module)
    if _ptc_spec is None or not _ptc_spec.origin or not os.path.isfile(_ptc_spec.origin):
        raise SystemExit(
            "PTC packaging is enabled, but the jiuwenswarm_ptc_v8 native module is not installed "
            "in the PyInstaller environment."
        )
    _ptc_submodule = f"{_ptc_native_module}.{_ptc_native_module}"
    _ptc_binary_spec = importlib.util.find_spec(_ptc_submodule)
    if _ptc_binary_spec is None or not _ptc_binary_spec.origin:
        raise SystemExit(
            "PTC packaging is enabled, but the jiuwenswarm_ptc_v8 native extension "
            "could not be resolved from its wrapper package."
        )
    _ptc_binary = Path(_ptc_binary_spec.origin)
    if not _ptc_binary.is_file():
        raise SystemExit(
            "PTC packaging is enabled, but the jiuwenswarm_ptc_v8 native extension "
            "was not found in the PyInstaller environment."
        )
    hiddenimports.extend((_ptc_native_module, _ptc_submodule))
    _bundled_binaries.append((str(_ptc_binary), "jiuwenswarm_ptc_v8"))
    _upx_exclude.append(_ptc_binary.name)

# Gateway discovers extension directories and loads extension.py from disk.
# Keep physical Python sources as well as package data and hidden imports.
_gateway_datas, _gateway_binaries, _gateway_hidden = collect_all(
    "agent_gateway", include_py_files=True
)
datas += _gateway_datas
hiddenimports += _gateway_hidden
_bundled_binaries += _gateway_binaries

# RSI is initialized lazily from AgentWebSocketServer. Collect the complete
# service trees so PyInstaller keeps their nested modules and package data,
# including the native harness_config.yaml fallback used by clean workspaces.
_rsi_datas, _rsi_binaries, _rsi_hidden = collect_all(
    "jiuwenswarm.agents.harness.common.rsi"
)
_server_rsi_datas, _server_rsi_binaries, _server_rsi_hidden = collect_all(
    "jiuwenswarm.server.rsi"
)
datas += _rsi_datas + _server_rsi_datas
hiddenimports += _rsi_hidden + _server_rsi_hidden
_bundled_binaries += _rsi_binaries + _server_rsi_binaries

# 论文 reporting 阶段会动态生成 PDF 结果图。显式收集 matplotlib，避免
# PyInstaller 因延迟导入或 backend/font 数据遗漏导致冻结包运行失败。
_matplotlib_datas, _matplotlib_binaries, _matplotlib_hidden = collect_all("matplotlib")
datas += _matplotlib_datas
hiddenimports += _matplotlib_hidden
_bundled_binaries += _matplotlib_binaries

_ruff_suffix = ".exe" if sys.platform == "win32" else ""
_ruff_scripts_dir = _sysconfig.get_path("scripts")
_ruff_candidates = []
if _ruff_scripts_dir:
    _ruff_candidates.append(os.path.join(_ruff_scripts_dir, "ruff" + _ruff_suffix))
_exe_dir = os.path.dirname(sys.executable) if sys.executable else None
if _exe_dir:
    _scripts_subdir = "Scripts" if sys.platform == "win32" else "bin"
    _ruff_candidates.append(os.path.join(_exe_dir, _scripts_subdir, "ruff" + _ruff_suffix))
# Inherited site-packages can provide ruff while its executable lives in the
# base environment's Scripts/bin. Resolve that installed package's own binary.
try:
    from ruff import find_ruff_bin as _find_ruff_bin
    _ruff_candidates.append(_find_ruff_bin())
except (ImportError, FileNotFoundError):
    pass
_ruff_bundled = False
for _c in _ruff_candidates:
    if _c and os.path.isfile(_c):
        _bundled_binaries.append((_c, "."))
        _ruff_bundled = True
        break
if not _ruff_bundled:
    print("WARNING: ruff binary not found in venv; auto-harness lint will be "
          "unavailable in the frozen exe (install ruff in the build venv)")

# Bundle the GitCode CLI so bare `gitcode` works inside the frozen exe without
# Python on the user's machine: gitcode-cli ships one pre-compiled binary per
# platform (gc_cli/bin/gc-<os>-<arch>) and only the current one is staged. The
# frozen entry already puts _internal on PATH, and `gitcode version` matching
# the connector's pinned minVersion (compared for exact equality, so bumping it
# needs a rebuild here too) skips the connector's pip-based init step.
try:
    from gc_cli.wrapper import get_binary_path as _gc_binary_path
except ImportError:
    raise SystemExit(
        "错误: 打包环境缺少 gitcode-cli，冻结包将无法内置 gitcode CLI。"
        "请先执行 uv sync --extra dev。"
    )

try:
    _gc_source = str(_gc_binary_path())
except RuntimeError as _gc_exc:
    # 上游未提供当前平台的预编译二进制（如 Windows arm64），保持构建可用，
    # 此时冻结包不内置 gitcode，连接器会退回 pip 安装流程。
    print(f"WARNING: gitcode-cli has no prebuilt binary for this platform "
          f"({_gc_exc}); the frozen exe will not bundle the gitcode CLI")
except FileNotFoundError as _gc_exc:
    raise SystemExit(f"错误: gitcode-cli 缺少当前平台的二进制文件: {_gc_exc}")
else:
    _gc_stage_dir = os.path.join(project_root, "build", "_gitcode_runtime")
    os.makedirs(_gc_stage_dir, exist_ok=True)
    _gc_stage = os.path.join(
        _gc_stage_dir, "gitcode.exe" if sys.platform == "win32" else "gitcode"
    )
    shutil.copyfile(_gc_source, _gc_stage)
    if sys.platform != "win32":
        os.chmod(_gc_stage, 0o755)
    _bundled_binaries.append((_gc_stage, "."))


# Bundle pytest (pure-Python) so that `python -m pytest` works inside the
# frozen exe. the frozen exe's -m branch uses runpy,
# which resolves pytest from the PYZ once collected here.
_pytest_datas, _pytest_binaries, _pytest_hidden = collect_all("pytest")
_pa_datas, _pa_binaries, _pa_hidden = collect_all("pytest_asyncio")
_py_datas, _py_binaries, _py_hidden = collect_all("py")
datas += _pytest_datas + _pa_datas + _py_datas
hiddenimports += _pytest_hidden + _pa_hidden + _py_hidden
_bundled_binaries = _bundled_binaries + _pytest_binaries + _pa_binaries + _py_binaries

# Bundle mypy so that `python -m mypy` works inside the frozen exe.
# `sys.executable -m mypy`. mypy ships mypyc-compiled .pyd extensions plus
# typeshed .pyi data; collect_all grabs all of them.
# NOTE: mypyc extensions in a frozen env are not guaranteed — verify with
# `jiuwenswarm.exe -m mypy --version` after a build; if it fails, drop this
# block and rely on ci_gate_runner's optional-tool skip path instead.
_mypy_datas, _mypy_binaries, _mypy_hidden = collect_all("mypy")
datas += _mypy_datas
hiddenimports += _mypy_hidden
_bundled_binaries = _bundled_binaries + _mypy_binaries

# mypyc shared extension (.pyd) lives at site-packages root, not inside the
# mypy/ package, so collect_all("mypy") misses it; collect explicitly or
# `python -m mypy` fails with ModuleNotFoundError on the hashed mypyc module.
import glob as _glob
_mypyc_binaries = []
_sp_dir = _sysconfig.get_paths().get("purelib")
if _sp_dir:
    for _pyd in _glob.glob(os.path.join(_sp_dir, "*__mypyc*.pyd")):
        _mypyc_binaries.append((_pyd, "."))
_bundled_binaries = _bundled_binaries + _mypyc_binaries

# Bundle chromadb fully. chromadb 1.x is config-driven: it stores fully-qualified
# class names as strings (chromadb.config.Settings.chroma_api_impl defaults to
# "chromadb.api.rust.RustBindingsAPI", chroma_product_telemetry_impl to
# "chromadb.telemetry.product.posthog.Posthog") and resolves them at runtime via
# importlib.import_module(). PyInstaller's static analysis cannot follow these
# string references, so manually listing "chromadb"/"chromadb.config"/
# "chromadb.telemetry" misses the api.rust and telemetry.product.posthog
# submodules — OpenJiuwenMemoryProvider then crashes on vector-store init with
# ModuleNotFoundError and falls back to no-Provider. collect_all grabs every
# submodule + data file (log_config.yml, migrations/, etc.) in one shot.
_chroma_datas, _chroma_binaries, _chroma_hidden = collect_all("chromadb")
datas += _chroma_datas
hiddenimports += _chroma_hidden
_bundled_binaries = _bundled_binaries + _chroma_binaries

# chromadb.api.rust does `import chromadb_rust_bindings` — a C extension shipping
# a .pyd under a top-level package of the same name. collect_all("chromadb")
# won't touch a separate top-level package, so collect it explicitly or the rust
# API path raises ModuleNotFoundError on the .pyd at runtime.
_rust_datas, _rust_binaries, _rust_hidden = collect_all("chromadb_rust_bindings")
datas += _rust_datas
hiddenimports += _rust_hidden
_bundled_binaries = _bundled_binaries + _rust_binaries

# sqlite-vec 是 SQLite 的可加载扩展，包内仅含纯 Python __init__.py 与动态库 vec0.dll。
# collect_all("sqlite_vec") 会把 vec0.dll 作为 data file 收进冻结包；缺了它，运行时
# `sqlite_vec.load()` 找不到动态库，报 "找不到指定的模块"，记忆向量能力降级（issue #4319）。
_sqlite_vec_datas, _sqlite_vec_binaries, _sqlite_vec_hidden = collect_all("sqlite_vec")
datas += _sqlite_vec_datas
hiddenimports += _sqlite_vec_hidden
_bundled_binaries = _bundled_binaries + _sqlite_vec_binaries

# AgentSSAS（agent_ssas）把检测模块与决策策略写成包内 YAML
# （core/detection_modules/*/module.yaml、backend_client/openjiuwen/
# decision_policies.yaml），并按 YAML 动态装配检测模块与 rail；PyInstaller
# 静态分析既收不到这些数据文件，也跟不到动态导入的模块。冻结包缺
# decision_policies.yaml 时策略模式会静默降级为默认行为，因此统一用
# collect_all 收集数据文件与子模块。
_agent_ssas_datas, _agent_ssas_binaries, _agent_ssas_hidden = collect_all("agent_ssas")
datas += _agent_ssas_datas
hiddenimports += _agent_ssas_hidden
_bundled_binaries = _bundled_binaries + _agent_ssas_binaries

a = Analysis(
    [entry_script],
    pathex=[project_root],
    binaries=_bundled_binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

mcp_a = Analysis(
    [mcp_entry_script],
    pathex=[project_root],
    binaries=[],
    datas=[],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

# A venv backed by Conda can have another Conda installation earlier on PATH.
# Dependency discovery then finds an OpenSSL DLL without the symbols required
# by the interpreter's _ssl.pyd. Keep the interpreter's own DLL pair together.
if os.name == "nt":
    _python_ssl_dir = Path(sys.base_prefix) / "Library" / "bin"
    for _ssl_dll in ("libssl-3-x64.dll", "libcrypto-3-x64.dll"):
        _ssl_source = _python_ssl_dir / _ssl_dll
        if _ssl_source.is_file():
            for _analysis in (a, mcp_a):
                _analysis.binaries = [
                    item for item in _analysis.binaries
                    if os.path.normcase(item[0]) != os.path.normcase(_ssl_dll)
                ] + [(_ssl_dll, str(_ssl_source), "BINARY")]

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)
mcp_pyz = PYZ(mcp_a.pure, mcp_a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    name=build_config.executable_name,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=_upx_exclude,
    runtime_tmpdir=None,
    exclude_binaries=True,
    console=False,
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=icon_path,
    # 运行时数据全部落在用户目录 ~/.jiuwenswarm（cwd、单实例锁、日志、工作区），
    # 不写 Program Files / HKLM，因此运行时不需要管理员权限。
    # uac_admin=True 会让双击 exe 时弹 UAC，去掉它实现"安装需管理员、运行不需要"。
    uac_admin=False,
)

mcp_exe = EXE(
    mcp_pyz,
    mcp_a.scripts,
    [],
    name="openjiuwen-team-mcp",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=_upx_exclude,
    runtime_tmpdir=None,
    exclude_binaries=True,
    console=False,
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    mcp_exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=_upx_exclude,
    name=build_config.dist_dir_name,
)

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name=build_config.app_bundle_name,
        icon=icon_path,
        bundle_identifier=build_config.bundle_identifier,
        info_plist={
            "CFBundleName": build_config.display_name,
            "CFBundleDisplayName": build_config.display_name,
            "CFBundleExecutable": build_config.executable_name,
            "CFBundleShortVersionString": build_config.version,
            "CFBundleVersion": build_config.version,
            "NSHighResolutionCapable": "True",
            # WKWebView 只有在宿主 Info.plist 带麦克风用途说明时才暴露
            # navigator.mediaDevices；缺了它，全双工的麦克风和屏幕共享都拿不到 API。
            # 系统授权框只在页面真正调用 getUserMedia（用户打开全双工）时出现。
            # 屏幕录制没有对应的 Info.plist 用途 key，不需要加；不申请摄像头。
            "NSMicrophoneUsageDescription": (
                f"{build_config.display_name} 需要使用麦克风进行实时语音对话（全双工）。"
            ),
        },
    )
    computer_use_build["finalize_macos_bundle"](
        Path(project_root), Path(coll.name) / exe.contents_directory, Path(app.name)
    )
