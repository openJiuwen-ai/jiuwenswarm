# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Python 桌面(desktop_app)与 Electron 桌面(main.cjs/preload.cjs)的契约对齐测试。

两套桌面运行时靠人肉同步是已知痛点: Python 侧新增/修改桌面 API 或启动常量时,
Electron 侧容易静默落后(此前 blob save、文件选择、桌面锁定 token 均发生过)。
本文件全部基于源码静态解析, 不 import 任何业务模块, 因此快且无副作用;
任一侧漂移都会在这里红灯, 迫使改动者同步两侧、或显式更新豁免/分歧清单。

新增契约项的步骤: 在两侧实现后, 把对应常量/方法面补充成本文件的断言。
"""

from __future__ import annotations

import ast
import functools
import json
import re
from pathlib import Path

import agent_gateway

REPO_ROOT = Path(__file__).resolve().parents[2]
GATEWAY_ROOT = Path(agent_gateway.__file__).resolve().parent
DESKTOP_APP_PY = REPO_ROOT / "jiuwenswarm" / "channels" / "desktop" / "desktop_app.py"
MAIN_CJS = REPO_ROOT / "jiuwenswarm" / "channels" / "desktop" / "electron" / "main.cjs"
PRELOAD_CJS = REPO_ROOT / "jiuwenswarm" / "channels" / "desktop" / "electron" / "preload.cjs"
FILE_PICKER_PY = GATEWAY_ROOT / "channel_manager" / "web" / "file_picker.py"
APP_WEB_PY = REPO_ROOT / "jiuwenswarm" / "channels" / "web" / "app_web.py"
VITE_ENV_DTS = (
    REPO_ROOT / "jiuwenswarm" / "channels" / "web" / "frontend" / "src" / "vite-env.d.ts"
)
FRONTEND_SRC = REPO_ROOT / "jiuwenswarm" / "channels" / "web" / "frontend" / "src"
INSTANCE_CONFIG_PY = REPO_ROOT / "jiuwenswarm" / "instance_manager" / "config.py"
GATEWAY_LOCK_PY = GATEWAY_ROOT / "gateway_lock.py"
STARTUP_DIAGNOSTICS_PY = REPO_ROOT / "jiuwenswarm" / "common" / "startup_diagnostics.py"
EXE_ENTRY_PY = REPO_ROOT / "scripts" / "jiuwenswarm_exe_entry.py"
BUILD_RUNTIMES_PSM1 = REPO_ROOT / "scripts" / "build-runtimes.psm1"
BUILD_EXE_PS1 = REPO_ROOT / "scripts" / "build-exe.ps1"
BUILD_ELECTRON_PS1 = REPO_ROOT / "scripts" / "build-electron-exe.ps1"
BUILD_MACOS_SH = REPO_ROOT / "scripts" / "build-macos.sh"
BUILD_ELECTRON_SH = REPO_ROOT / "scripts" / "build-electron-exe.sh"
BUILD_RUNTIMES_SH = REPO_ROOT / "scripts" / "build-runtimes.sh"
BUILD_LINUX_DEB_SH = REPO_ROOT / "scripts" / "build-linux-deb.sh"
JIUWENSWARM_SPEC = REPO_ROOT / "scripts" / "jiuwenswarm.spec"
INSTALLER_PY_ISS = REPO_ROOT / "scripts" / "installer.iss"
INSTALLER_ELECTRON_ISS = REPO_ROOT / "scripts" / "installer-electron.iss"
ELECTRON_PACKAGE_JSON = (
    REPO_ROOT / "jiuwenswarm" / "channels" / "desktop" / "electron" / "package.json"
)
ELECTRON_PACKAGE_LOCK = ELECTRON_PACKAGE_JSON.with_name("package-lock.json")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


# ─── Python 源码解析 ────────────────────────────────────────────────────────


@functools.lru_cache(maxsize=None)
def _desktop_app_module() -> ast.Module:
    return ast.parse(_read(DESKTOP_APP_PY))


@functools.lru_cache(maxsize=None)
def _desktop_app_assignments() -> dict[str, ast.expr]:
    result: dict[str, ast.expr] = {}
    for node in _desktop_app_module().body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    result[target.id] = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.value is not None:
                result[node.target.id] = node.value
    return result


def _py_literal(node: ast.expr, env: dict | None = None):
    env = env or {}
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        assert node.id in env, f"unresolved name in literal: {node.id}"
        return env[node.id]
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mult)):
        left = _py_literal(node.left, env)
        right = _py_literal(node.right, env)
        return left + right if isinstance(node.op, ast.Add) else left * right
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        items = [_py_literal(item, env) for item in node.elts]
        if isinstance(node, ast.Tuple):
            return tuple(items)
        if isinstance(node, ast.Set):
            return frozenset(items)
        return items
    if isinstance(node, ast.Dict):
        return {
            _py_literal(key, env): _py_literal(value, env)
            for key, value in zip(node.keys, node.values)
        }
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in {"frozenset", "set"}
        and len(node.args) <= 1
    ):
        if not node.args:
            return frozenset()
        return frozenset(_py_literal(node.args[0], env))
    raise AssertionError(f"unsupported literal node: {ast.dump(node)[:120]}")


def _py_assignment_value(path: Path, name: str) -> object:
    module = ast.parse(_read(path))
    for node in module.body:
        targets: list[ast.expr] = []
        if isinstance(node, ast.Assign):
            targets = list(node.targets)
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets = [node.target]
        for target in targets:
            if isinstance(target, ast.Name) and target.id == name:
                return _py_literal(node.value)  # type: ignore[arg-type]
    raise AssertionError(f"assignment {name!r} not found in {path.name}")


def _window_api_methods() -> set[str]:
    """pywebview 暴露给前端的 API 面 = _WindowApi 的公开方法。"""
    for node in ast.walk(_desktop_app_module()):
        if isinstance(node, ast.ClassDef) and node.name == "_WindowApi":
            methods = {
                item.name
                for item in node.body
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                and not item.name.startswith("_")
            }
            # Platform-specific native commands may be bound in __init__.
            for item in ast.walk(node):
                if isinstance(item, ast.Assign) and isinstance(item.value, ast.Attribute):
                    for target in item.targets:
                        if (isinstance(target, ast.Attribute)
                                and isinstance(target.value, ast.Name)
                                and target.value.id == "self"
                                and not target.attr.startswith("_")):
                            methods.add(target.attr)
            return methods
    raise AssertionError("class _WindowApi not found in desktop_app.py")


def _function_def(module: ast.Module, name: str) -> ast.FunctionDef:
    for node in ast.walk(module):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f"function {name!r} not found")


def _gateway_preflight_wait_seconds() -> float:
    fn = _function_def(_desktop_app_module(), "_preflight_gateway_singleton")
    arg = fn.args.args[-1]
    assert arg.arg == "wait", "preflight 签名变化, 请同步更新本测试"
    default = fn.args.defaults[-1]
    assert isinstance(default, ast.Constant) and isinstance(default.value, (int, float))
    return float(default.value)


def _data_url_export_specs() -> dict[str, dict[str, frozenset]]:
    value = _desktop_app_assignments()["DATA_URL_EXPORT_SPECS"]
    assert isinstance(value, ast.Dict)
    result: dict[str, dict[str, frozenset]] = {}
    for key_node, value_node in zip(value.keys, value.values):
        assert isinstance(key_node, ast.Constant) and isinstance(value_node, ast.Call)
        keywords = {item.arg: item.value for item in value_node.keywords}
        result[str(key_node.value)] = {
            "suffixes": frozenset(_py_literal(keywords["allowed_suffixes"])),
            "parameters": frozenset(_py_literal(keywords["allowed_parameters"])),
        }
    return result


# ─── Electron(main.cjs/preload.cjs)源码解析 ───────────────────────────────


def _js_const(source: str, name: str) -> str:
    match = re.search(rf"const {re.escape(name)} = (.*?);", source, re.DOTALL)
    assert match, f"const {name} not found in main.cjs"
    return match.group(1).strip()


def _js_number(expression: str) -> int | float:
    # 只允许数字字面量(含 JS 下划线分隔/十六进制)、+ * 括号与空白, 然后按 Python 语法求值。
    assert re.fullmatch(r"[0-9a-fA-FxX_+*(). ]+", expression), (
        f"unsafe/unsupported numeric expression: {expression!r}"
    )
    return eval(expression)  # noqa: S307 - 字符集白名单后求值


def _js_number_const(source: str, name: str) -> int | float:
    return _js_number(_js_const(source, name))


def _js_quoted_strings(text: str) -> list[str]:
    return re.findall(r"'([^']*)'", text)


def _electron_base_ports(source: str) -> dict[str, int]:
    text = _js_const(source, "BASE_PORTS")
    return {key: int(value) for key, value in re.findall(r"(\w+): (\d+)", text)}


def _electron_port_scan_range(source: str) -> int:
    match = re.search(r"function findAvailablePorts\(scanRange = (\d+)\)", source)
    assert match, "findAvailablePorts(scanRange = N) not found in main.cjs"
    return int(match.group(1))


def _electron_png_signature(source: str) -> list[int]:
    match = re.search(r"const PNG_SIGNATURE = Buffer\.from\((\[[^]]*])\)", source)
    assert match, "PNG_SIGNATURE not found in main.cjs"
    return [int(item, 0) for item in re.findall(r"0x[0-9a-fA-F]+|\d+", match.group(1))]


def _electron_blob_specs(source: str) -> dict[str, dict[str, frozenset]]:
    text = _js_const(source, "BLOB_EXPORT_SPECS")
    result: dict[str, dict[str, frozenset]] = {}
    for match in re.finditer(
        r"'([^']+)':\s*\{ suffixes: \[([^]]*)], parameters: \[([^]]*)]", text
    ):
        result[match.group(1)] = {
            "suffixes": frozenset(_js_quoted_strings(match.group(2))),
            "parameters": frozenset(_js_quoted_strings(match.group(3))),
        }
    assert result, "BLOB_EXPORT_SPECS not parsed from main.cjs"
    return result


def _balanced_braces_block(source: str, start_marker: str) -> str:
    start = source.index(start_marker)
    open_index = source.index("{", start)
    depth = 0
    for index in range(open_index, len(source)):
        if source[index] == "{":
            depth += 1
        elif source[index] == "}":
            depth -= 1
            if depth == 0:
                return source[open_index : index + 1]
    raise AssertionError(f"unbalanced braces after {start_marker!r}")


def _preload_pywebview_api() -> tuple[set[str], set[str]]:
    """返回 (pywebview.api 键集合, 其引用的 desktopApi 方法名集合)。"""
    source = _read(PRELOAD_CJS)
    block = _balanced_braces_block(source, "exposeInMainWorld('pywebview'")
    keys = set(re.findall(r"^ {4}(\w+):", block, re.MULTILINE))
    referenced = set(re.findall(r"desktopApi\.(\w+)", block))
    assert keys, "pywebview.api keys not parsed from preload.cjs"
    return keys, referenced


def _preload_desktop_api_keys() -> set[str]:
    source = _read(PRELOAD_CJS)
    block = _balanced_braces_block(source, "const desktopApi = Object.freeze({")
    keys = set(re.findall(r"^ {2}(\w+):", block, re.MULTILINE))
    assert keys, "desktopApi keys not parsed from preload.cjs"
    return keys


# ─── 前端消费面解析 ─────────────────────────────────────────────────────────


def _frontend_declared_api_keys() -> set[str]:
    """vite-env.d.ts 中 window.pywebview.api 的可选方法声明 = 前端契约面。"""
    lines = _read(VITE_ENV_DTS).splitlines()
    keys: set[str] = set()
    inside = False
    for line in lines:
        if "api?: {" in line:
            inside = True
            continue
        if inside:
            match = re.match(r" {6}(\w+)\??:", line)
            if match:
                keys.add(match.group(1))
                continue
            if line.strip() == "};":
                break
    assert keys, "pywebview api declarations not parsed from vite-env.d.ts"
    return keys


def _frontend_direct_usages() -> set[str]:
    """src 下直接形如 pywebview?.api?.<method> 的调用点。"""
    usages: set[str] = set()
    for path in FRONTEND_SRC.rglob("*"):
        if path.suffix not in {".ts", ".tsx"} or not path.is_file():
            continue
        usages.update(re.findall(r"pywebview\?\.\s*api\?\.\s*(\w+)", _read(path)))
    return usages


# ─── API 面对齐 ─────────────────────────────────────────────────────────────

# Python 桌面独有的 pywebview API: get_startup_status 由 Python 桌面自渲染的
# loading/诊断 HTML 轮询使用(前端 SPA 不调用, 已核实); Electron 的 loading/
# 失败页由主进程渲染, 不需要该桥接。新增豁免必须在此给出理由。
PYWEBVIEW_API_PYTHON_ONLY = {"get_startup_status"}


def test_pywebview_api_surface_matches_electron_preload() -> None:
    python_api = _window_api_methods()
    electron_api = _preload_pywebview_api()[0]
    assert python_api - electron_api == PYWEBVIEW_API_PYTHON_ONLY, (
        "desktop_app._WindowApi 出现 preload.cjs 未暴露(且未豁免)的方法, "
        "请在 preload.cjs 的 pywebview.api 补齐或更新豁免清单"
    )
    assert electron_api - python_api == set(), (
        "preload.cjs 暴露了 desktop_app._WindowApi 不存在的方法, 两侧契约漂移"
    )


def test_preload_pywebview_values_reference_existing_desktop_api() -> None:
    _, referenced = _preload_pywebview_api()
    desktop_keys = _preload_desktop_api_keys()
    missing = referenced - desktop_keys
    assert not missing, f"pywebview.api 引用了 desktopApi 未定义的成员: {sorted(missing)}"


def test_frontend_used_api_available_on_both_desktops() -> None:
    python_api = _window_api_methods()
    electron_api = _preload_pywebview_api()[0]
    shared = python_api & electron_api
    declared = _frontend_declared_api_keys()
    assert declared <= shared, (
        f"vite-env.d.ts 声明了某侧桌面缺失的 API: {sorted(declared - shared)}"
    )
    for usage in sorted(_frontend_direct_usages()):
        assert usage in shared, f"前端直接调用 pywebview?.api?.{usage}, 但两侧桌面未同时提供"


def test_windows_close_and_tray_behavior_matches() -> None:
    python_source = _read(DESKTOP_APP_PY)
    electron_source = _read(MAIN_CJS)

    for source in (python_source, electron_source):
        assert "desktop-window.json" in source
        assert "CLOSE_ACTION_ASK" in source
        assert "CLOSE_ACTION_HIDE" in source
        assert "CLOSE_ACTION_QUIT" in source
        assert "显示并最大化" in source
        assert "记住我的选择" in source
        assert "最小化到托盘" in source
        assert "退出应用" in source
        assert "确认" in source

    assert "self.window.events.closing += self._on_closing" in python_source
    assert "WinForms.NotifyIcon()" in python_source
    assert "remember.Checked = False" in python_source
    assert "mainWindow.on('close'" in electron_source
    assert "new Tray(iconPath)" in electron_source
    assert 'type="radio" name="action"' in electron_source
    assert 'name="remember" value="1" checked' not in electron_source
    assert 'name="remember" value="1">' in electron_source
    assert "event.preventDefault();" in electron_source


# ─── 启动/关闭常量对齐 ──────────────────────────────────────────────────────

# Python instance_manager 键名 → Electron main.cjs 键名(值必须一致)。
# 注: Python 的 "web" 端口(19000)是 gateway API 端口(app_web 的代理目标),
# Electron 命名为 gatewayApi; Electron 的 "frontend"(5173)是 app_web 静态端口。
BASE_PORT_NAME_MAP = {
    "agent_server": "agentServer",
    "web": "gatewayApi",
    "gateway": "gatewayInternal",
    "frontend": "frontend",
    "office_tls": "officeTls",
}


def test_base_ports_match() -> None:
    python_ports = _py_assignment_value(INSTANCE_CONFIG_PY, "BASE_PORTS")
    electron_ports = _electron_base_ports(_read(MAIN_CJS))
    assert set(python_ports) == set(BASE_PORT_NAME_MAP), "BASE_PORTS 键集变化, 请更新映射表"
    for python_name, electron_name in BASE_PORT_NAME_MAP.items():
        assert python_ports[python_name] == electron_ports[electron_name], (
            f"端口 {python_name}/{electron_name} 不一致"
        )


def test_startup_timeout_matches() -> None:
    python_seconds = _py_literal(_desktop_app_assignments()["STARTUP_TIMEOUT_SECONDS"])
    electron_ms = _js_number_const(_read(MAIN_CJS), "STARTUP_TIMEOUT_MS")
    assert electron_ms == python_seconds * 1000


def test_port_scan_range_matches() -> None:
    python_range = _py_literal(_desktop_app_assignments()["DESKTOP_PORT_SCAN_RANGE"])
    assert _electron_port_scan_range(_read(MAIN_CJS)) == python_range


def test_shutdown_budget_is_the_documented_divergence() -> None:
    """已知且接受的分歧(评审结论 E: 强杀=崩溃等价, 系统按崩溃容忍设计)。

    Python 和 Electron 的应用最终退出使用 30s Runtime 预算。
    Electron 单个传输进程 SIGTERM 等待 5s + 强杀等待 1.5s。
    钉住当前值: 任一侧改动都会红灯, 迫使重新评审该分歧。
    """
    assert _py_assignment_value(DESKTOP_APP_PY, "DESKTOP_SHUTDOWN_TIMEOUT_SECONDS") == 30.0
    assert _js_number_const(_read(MAIN_CJS), "RUNTIME_SHUTDOWN_TIMEOUT_MS") == 30_000
    assert _js_number_const(_read(MAIN_CJS), "SERVICE_SHUTDOWN_TIMEOUT_MS") == 5_000
    assert _js_number_const(_read(MAIN_CJS), "SERVICE_KILL_TIMEOUT_MS") == 1_500


def test_gateway_preflight_wait_matches() -> None:
    python_wait = _gateway_preflight_wait_seconds()
    electron_ms = _js_number_const(_read(MAIN_CJS), "GATEWAY_PREFLIGHT_WAIT_MS")
    assert electron_ms == python_wait * 1000


def test_gateway_lock_filename_matches() -> None:
    python_name = _py_assignment_value(GATEWAY_LOCK_PY, "GATEWAY_LOCK_FILENAME")
    assert _js_const(_read(MAIN_CJS), "GATEWAY_LOCK_FILENAME").strip("'\"") == python_name


def test_startup_doctor_timeout_matches() -> None:
    doctor_timeout = _py_assignment_value(STARTUP_DIAGNOSTICS_PY, "DOCTOR_TIMEOUT_SECONDS")
    python_seconds = _py_literal(
        _desktop_app_assignments()["STARTUP_DOCTOR_TIMEOUT_SECONDS"],
        env={"DOCTOR_TIMEOUT_SECONDS": doctor_timeout},
    )
    electron_ms = _js_number_const(_read(MAIN_CJS), "STARTUP_DOCTOR_TIMEOUT_MS")
    assert electron_ms == python_seconds * 1000


def test_startup_diagnostics_env_name_matches() -> None:
    python_env = _py_assignment_value(
        STARTUP_DIAGNOSTICS_PY, "STARTUP_DIAGNOSTICS_DIR_ENV"
    )
    assert _js_const(_read(MAIN_CJS), "STARTUP_DIAGNOSTICS_DIR_ENV").strip("'") == python_env


def test_warmup_packages_and_read_bytes_match() -> None:
    python_packages = _py_literal(_desktop_app_assignments()["_WARMUP_PACKAGES"])
    electron_packages = _js_quoted_strings(_js_const(_read(MAIN_CJS), "WARMUP_PACKAGES"))
    assert list(python_packages) == electron_packages
    python_bytes = _py_literal(_desktop_app_assignments()["_WARMUP_READ_BYTES"])
    assert _js_number_const(_read(MAIN_CJS), "WARMUP_READ_BYTES") == python_bytes


def test_wait_for_http_ready_semantics_canary() -> None:
    """就绪判定的语义金丝雀: 两侧都必须以 status < 500 为就绪(4xx 也算服务已起)。"""
    assert "if response.status < 500:" in _read(DESKTOP_APP_PY)
    assert "response.status < 500" in _read(MAIN_CJS)


# ─── blob save / 桌面锁定 / 文件选择契约对齐 ───────────────────────────────


def test_blob_chunk_size_and_png_signature_match() -> None:
    python_chunk = _py_literal(_desktop_app_assignments()["DESKTOP_BLOB_CHUNK_SIZE"])
    assert _js_number_const(_read(MAIN_CJS), "DESKTOP_BLOB_CHUNK_SIZE") == python_chunk
    python_signature = _py_literal(_desktop_app_assignments()["PNG_SIGNATURE"])
    assert _electron_png_signature(_read(MAIN_CJS)) == list(python_signature)
    python_max_int = _py_literal(
        _desktop_app_assignments()["MAX_JAVASCRIPT_SAFE_INTEGER"]
    )
    assert _js_number_const(_read(MAIN_CJS), "MAX_JAVASCRIPT_SAFE_INTEGER") == python_max_int


def test_blob_export_mime_whitelist_matches() -> None:
    assert _electron_blob_specs(_read(MAIN_CJS)) == _data_url_export_specs()


def test_desktop_lock_token_contract_matches() -> None:
    """桌面锁定: env 名与首导航查询参数两侧必须一致(app_web 按名匹配)。"""
    assert "JIUWENSWARM_DESKTOP_TOKEN" in _read(DESKTOP_APP_PY)
    assert "JIUWENSWARM_DESKTOP_TOKEN" in _read(MAIN_CJS)
    query_param = re.search(r'_DESKTOP_TOKEN_QUERY_PARAM = "([^"]+)"', _read(APP_WEB_PY))
    assert query_param, "_DESKTOP_TOKEN_QUERY_PARAM not found in app_web.py"
    assert f"/?{query_param.group(1)}=" in _read(MAIN_CJS)


def test_file_picker_whitelists_match() -> None:
    main_source = _read(MAIN_CJS)
    python_attachments = _py_assignment_value(
        FILE_PICKER_PY, "ATTACHMENT_DIALOG_EXTENSIONS"
    )
    electron_attachments = _js_quoted_strings(
        _js_const(main_source, "ATTACHMENT_DIALOG_EXTENSIONS")
    )
    assert list(python_attachments) == electron_attachments, (
        "附件对话框白名单漂移(顺序也需一致, 影响过滤展示)"
    )
    python_images = _py_literal(_desktop_app_assignments()["IMAGE_EXTENSIONS"])
    electron_images = frozenset(
        _js_quoted_strings(_js_const(main_source, "IMAGE_PICK_EXTENSIONS"))
    )
    assert electron_images == python_images
    python_forbidden = _py_literal(
        _desktop_app_assignments()["FORBIDDEN_DOCUMENT_EXTENSIONS"]
    )
    electron_forbidden = frozenset(
        _js_quoted_strings(_js_const(main_source, "FORBIDDEN_PICK_EXTENSIONS"))
    )
    assert electron_forbidden == python_forbidden
    python_max_image = _py_literal(_desktop_app_assignments()["MAX_IMAGE_BYTES"])
    assert _js_number_const(main_source, "MAX_IMAGE_PICK_BYTES") == python_max_image
    # desktop_app 与 file_picker 的同形常量也互相钉住, 防止 Python 内部漂移。
    for name in (
        "ATTACHMENT_DIALOG_EXTENSIONS",
        "IMAGE_EXTENSIONS",
        "FORBIDDEN_DOCUMENT_EXTENSIONS",
        "MAX_IMAGE_BYTES",
    ):
        if name == "ATTACHMENT_DIALOG_EXTENSIONS":
            assert list(_py_assignment_value(FILE_PICKER_PY, name)) == list(python_attachments)
        elif name == "IMAGE_EXTENSIONS":
            assert _py_assignment_value(FILE_PICKER_PY, name) == python_images
        elif name == "FORBIDDEN_DOCUMENT_EXTENSIONS":
            assert _py_assignment_value(FILE_PICKER_PY, name) == python_forbidden
        else:
            assert _py_assignment_value(FILE_PICKER_PY, name) == python_max_image


def test_desktop_env_flag_matches() -> None:
    python_flag = _py_literal(_desktop_app_assignments()["DESKTOP_ENV_FLAG"])
    assert python_flag in _read(MAIN_CJS)


# ─── 打包运行时契约(build-exe.ps1 / build-electron-exe.ps1 的 node/uv 绑定) ─

# 背景: Electron 打包曾长期不内置 Node 运行时, 而 Python 打包内置, 导致
# Electron 版用户跑依赖 node 的 Agent 技能(如 ppt-creation 的 pptxgenjs 脚本)
# 时被报告"环境没有 node"。node/uv 绑定实现已抽到 scripts/build-runtimes.psm1,
# 两条 Windows 打包链路共同导入。本节钉住整条链路:
#   共享模块 → 打包脚本调用 → runtime 落地路径 → 冻结入口查找 → 安装器递归打包,
# 任一环节漂移即红灯, 迫使改动者同步两侧(或显式更新本文件)。

RUNTIME_MODULE_FUNCTIONS = (
    "Test-Truthy",
    "Get-RuntimeBundleSettings",
    "Get-NodeArch",
    "Get-NodeRuntimeVersion",
    "Test-NodeRuntimeReady",
    "Download-NodeRuntime",
    "Resolve-NodeRuntimeDir",
    "Use-NodeRuntime",
    "Copy-NodeRuntime",
    "Resolve-UvRuntimeDir",
    "Copy-UvRuntime",
)


def test_runtime_bundling_impl_lives_only_in_shared_module() -> None:
    """node/uv 绑定实现只允许存在于共享模块, 两条 Windows 打包链路只准导入。"""
    module_source = _read(BUILD_RUNTIMES_PSM1)
    for fn in RUNTIME_MODULE_FUNCTIONS:
        assert f"function {fn}" in module_source, f"build-runtimes.psm1 缺少 {fn}"
    for script in (BUILD_EXE_PS1, BUILD_ELECTRON_PS1):
        source = _read(script)
        assert "build-runtimes.psm1" in source, (
            f"{script.name} 未导入 scripts/build-runtimes.psm1: node/uv 运行时绑定"
            "必须单一来源, 禁止在打包脚本内复制实现(两条打包链路会再次漂移)"
        )
        for fn in RUNTIME_MODULE_FUNCTIONS:
            assert f"function {fn}" not in source, (
                f"{script.name} 内定义了 {fn}, 请删除并改用 build-runtimes.psm1 的共享实现"
            )


def test_runtime_bundle_defaults_live_in_shared_module() -> None:
    """BUNDLE_NODE/BUNDLE_UV/NODE_VERSION 默认值只允许在共享模块出现一次。"""
    module_source = _read(BUILD_RUNTIMES_PSM1)
    assert re.search(
        r"function Get-RuntimeBundleSettings", module_source
    ), "共享模块缺少 Get-RuntimeBundleSettings"
    for env_name in ("BUNDLE_NODE", "BUNDLE_UV"):
        assert re.search(
            rf"\$env:{env_name}\s*\)\s*\{{\s*\$env:{env_name}\s*\}}\s*else\s*\{{\s*\"1\"\s*\}}",
            module_source,
        ), f"{env_name} 的默认值应为 \"1\"(两条打包链路默认都绑定运行时)"
    assert '$DefaultNodeVersion = "v22.11.0"' in module_source, (
        "Python 打包的 NODE_VERSION 默认值漂移, 请在共享模块统一调整"
    )
    for script in (BUILD_EXE_PS1, BUILD_ELECTRON_PS1):
        source = _read(script)
        assert "$env:BUNDLE_NODE" not in source and "$env:BUNDLE_UV" not in source, (
            f"{script.name} 内出现了运行时绑定默认值, 请改从 Get-RuntimeBundleSettings 读取"
        )


def test_windows_electron_sets_amd64_before_any_preflight() -> None:
    """Electron x64 构建必须先设置进程级 AMD64，再运行任何子进程。"""
    source = _read(BUILD_ELECTRON_PS1)
    architecture_override = source.index('$env:PROCESSOR_ARCHITECTURE = "AMD64"')
    project_root = source.index("$ProjectRoot =")
    machine_check = source.index("platform.machine()")
    runtime_resolution = source.index("Resolve-NodeRuntimeDir")
    dependency_sync = source.index("uv sync", source.index("[1/6]"))
    assert architecture_override < project_root < machine_check < runtime_resolution < dependency_sync
    assert '$DetectedMachine -cne "AMD64"' in source
    assert "Windows Electron packaging requires platform.machine() == AMD64" in source
    assert "uv sync --locked --extra dev --extra cua --python-platform x86_64-pc-windows-msvc" in source
    assert "--extra claude" not in source
    assert "--extra codex" not in source


def test_electron_builds_enforce_node_minimum_without_changing_python_default() -> None:
    """Electron 出包要求 Node >=22.13；Python 打包沿用共享的 22.11 默认值。"""
    module_source = _read(BUILD_RUNTIMES_PSM1)
    electron_source = _read(BUILD_ELECTRON_PS1)
    macos_source = _read(BUILD_ELECTRON_SH)
    python_source = _read(BUILD_EXE_PS1)
    assert '$ElectronMinimumNodeVersion = [version]"22.13.0"' in electron_source
    assert 'Get-RuntimeBundleSettings -DefaultNodeVersion "v22.13.0"' in electron_source
    assert "-MinimumVersion $ElectronMinimumNodeVersion" in electron_source
    assert "NODE_MINIMUM_VERSION=22.13.0" in macos_source
    assert "NODE_DEFAULT_VERSION=v22.13.0" in macos_source
    assert "22.13.0" not in python_source
    assert "Get-NodeRuntimeVersion -RuntimeDir $RuntimeDir" in module_source
    assert "$actualVersion -lt $MinimumVersion" in module_source
    assert "$requestedVersion -lt $MinimumVersion" in module_source
    assert "NODE_VERSION $NodeVersion is below the required minimum" in module_source


def test_electron_build_bundles_runtime_into_backend_dir() -> None:
    """Electron 打包必须像 Python 打包一样把 node/uv runtime 绑进后端 exe 目录。"""
    source = _read(BUILD_ELECTRON_PS1)
    assert re.search(
        r'\$BackendDir\s*=\s*Join-Path\s+\$ElectronAppDir\s+"resources\\backend"', source
    ), "Electron 后端目录不再是 resources\\backend, 请同步 jiuwenswarm_exe_entry.py 与本测试"
    assert re.search(
        r"Copy-NodeRuntime\s+-SourceDir\s+\$NodeSource\s+-DistDir\s+\$BackendDir", source
    ), "build-electron-exe.ps1 缺少把 node-runtime 绑进后端目录的 Copy-NodeRuntime 调用"
    assert re.search(
        r"Copy-UvRuntime\s+-UvExePath\s+\$UvExePath\s+-DistDir\s+\$BackendDir", source
    ), "build-electron-exe.ps1 缺少把 uv-runtime 绑进后端目录的 Copy-UvRuntime 调用"
    # Python 独立包: node-runtime 落在 dist 根目录 = 后端 exe 所在目录。
    assert re.search(
        r"Copy-NodeRuntime\s+-SourceDir\s+\$NodeSource\s+-DistDir\s+\$FrozenDir",
        _read(BUILD_EXE_PS1),
    ), "build-exe.ps1 的 node-runtime 落地目录漂移(应为 dist 根目录=后端 exe 目录)"


def test_windows_electron_installs_runtime_before_validating_executable() -> None:
    """干净 checkout 必须先安装桌面依赖, 再解析并硬校验 electron.exe。"""
    source = _read(BUILD_ELECTRON_PS1)
    local_exe = source.index(
        '$LocalElectronExe = Join-Path $DesktopDir "node_modules\\electron\\dist\\electron.exe"'
    )
    install = source.index("npm ci", local_exe)
    resolved_dir = source.index(
        '$ElectronDir = Join-Path $DesktopDir "node_modules\\electron\\dist"', install
    )
    binary_install = source.index("& node $ElectronInstaller", install)
    hard_validation = source.index(
        "Test-Path -LiteralPath $ElectronExe -PathType Leaf", resolved_dir
    )
    assert local_exe < install < binary_install < resolved_dir < hard_validation
    assert "Test-Path \"node_modules\"" not in source[source.index("[3/6]") : resolved_dir]


def test_windows_electron_pins_and_requires_icon_tool() -> None:
    """Release builds must not silently fall back to Electron's default icon."""
    package = json.loads(_read(ELECTRON_PACKAGE_JSON))
    package_lock = json.loads(_read(ELECTRON_PACKAGE_LOCK))
    assert package["devDependencies"]["rcedit"] == "5.0.2"
    assert package_lock["packages"][""]["devDependencies"]["rcedit"] == "5.0.2"

    source = _read(BUILD_ELECTRON_PS1)
    assert 'node_modules\\rcedit\\bin\\rcedit-x64.exe' in source
    assert "Pinned rcedit executable is missing after npm ci" in source
    assert "rcedit failed to set the application icon" in source
    assert "rcedit produced an invalid PE executable" in source
    assert "npm root -g" not in source


def test_windows_electron_signs_payload_installer_and_uninstaller() -> None:
    """Signed Electron releases use the same certificate controls as the Python EXE."""
    source = _read(BUILD_ELECTRON_PS1)
    installer = _read(INSTALLER_ELECTRON_ISS)
    for setting in (
        "SigningCertificateThumbprint",
        "SignToolPath",
        "TimestampUrl",
        "NoSign",
        "RequireSigning",
    ):
        assert setting in source
    # Icon and version resources are applied in two rcedit passes on a temp copy
    # (one-pass icon+version can corrupt the PE on Windows).
    icon_index = source.index("& $Rcedit $RceditTemp --set-icon $LogoIco")
    version_index = source.index("& $Rcedit $RceditTemp `", icon_index)
    rcedit_end_index = source.index("if ($LASTEXITCODE -ne 0)", version_index)
    rcedit_command = source[icon_index:rcedit_end_index]
    for argument in (
        "--set-icon $LogoIco",
        "--set-version-string FileDescription $BuildDisplayName",
        "--set-version-string ProductName $BuildDisplayName",
        "--set-version-string InternalName $ShellExeName",
        "--set-version-string OriginalFilename $ShellExeName",
        "--set-file-version $BuildVersion",
        "--set-product-version $BuildVersion",
    ):
        assert argument in rcedit_command
    assert "Copy-Item -LiteralPath $RceditTemp -Destination $ShellExePath" in source
    payload_sign_index = source.index("Invoke-CodeSigning", rcedit_end_index)
    iscc_index = source.index("& $Iscc @IsccArguments")
    verify_index = source.index("Assert-ValidEmbeddedSignature", iscc_index)
    assert icon_index < payload_sign_index < iscc_index < verify_index
    assert "$BatchSize = 20" in source
    assert "Invoke-SignToolBatchVerification" in source
    assert "-ForceResignPaths @($ShellExePath)" in source
    assert "/DBuildSignToolName=certumsha256" in source
    assert "SignTool={#BuildSignToolName}" in installer
    assert "SignedUninstaller=yes" in installer


def test_windows_electron_mcp_version_and_install_location_are_pinned() -> None:
    """Playwright MCP 版本只从 main.cjs 解析, 并安装到 resources/app。"""
    source = _read(BUILD_ELECTRON_PS1)
    assert "PLAYWRIGHT_MCP_PACKAGE = '([^']+)'" in source
    assert '$AppDir = Join-Path $ElectronAppDir "resources\\app"' in source
    assert "Push-Location $AppDir" in source
    assert "npm install --omit=dev --no-audit --no-fund" in source


def test_windows_electron_validates_exact_assembled_resources_before_iscc() -> None:
    """ISCC 前硬校验可启动入口，而不是只检查非空目录。"""
    source = _read(BUILD_ELECTRON_PS1)
    iscc_invocation = source.index("& $Iscc @IsccArguments")
    required_fragments = (
        "Join-Path $ElectronAppDir $ShellExeName",
        'Join-Path $AppDir "main.cjs"',
        'Join-Path $AppDir "preload.cjs"',
        'Join-Path $AppDir "dist\\index.html"',
        'Join-Path $AppDir "node_modules\\@playwright\\mcp\\package.json"',
        'Join-Path $AppDir "node_modules\\@playwright\\mcp\\cli.js"',
        "Join-Path $BackendDir $BuildExecutableNameWindows",
        'Join-Path $BackendDir "runtime\\node-runtime\\node.exe"',
        'Join-Path $BackendDir "runtime\\uv-runtime\\uv.exe"',
        'Join-Path $BackendDir "runtime\\uv-runtime\\uvx.exe"',
        "Test-Path -LiteralPath $RequiredFile -PathType Leaf",
    )
    for fragment in required_fragments:
        assert fragment in source[:iscc_invocation], f"ISCC 前缺少必需产物校验: {fragment}"
    assert "$RequiredDirectories" not in source


def test_windows_electron_uses_exact_installer_path() -> None:
    """只认可当前名称/版本的精确产物, 不得拾取目录里的旧 EXE。"""
    source = _read(BUILD_ELECTRON_PS1)
    for expected_name in (
        '"$BuildDisplayName-frontend-test-$BuildVersion.exe"',
        '"$BuildDisplayName-test-$BuildVersion.exe"',
        "$BuildSetupFilename",
    ):
        assert expected_name in source
    assert '$InstallerPath = Join-Path $ProjectRoot "dist\\$InstallerFileName"' in source
    assert "Remove-Item -LiteralPath $InstallerPath -Force" in source
    assert "Test-Path -LiteralPath $InstallerPath -PathType Leaf" in source
    assert "Sort-Object LastWriteTime" not in source
    assert not re.search(r'Get-ChildItem\s+"\$ProjectRoot\\dist\\\$BuildDisplayName-', source)


def test_windows_electron_only_verifies_gitcode_cli_when_bundled() -> None:
    """上游无 Windows 二进制时沿用 spec 的 pip 回退，不能阻断 Electron 出包。"""
    source = _read(BUILD_ELECTRON_PS1)
    binary_check = source.index('$BundledGitCodeExe = Join-Path $BackendDist "_internal\\gitcode.exe"')
    conditional = source.index(
        "Test-Path -LiteralPath $BundledGitCodeExe -PathType Leaf", binary_check
    )
    verifier = source.index("scripts\\verify_gitcode_cli_bundle.py", conditional)
    fallback_warning = source.index("gitcode-cli has no bundled Windows binary", verifier)
    assert binary_check < conditional < verifier < fallback_warning


def test_frozen_entry_runtime_lookup_matches_bundled_layouts() -> None:
    """冻结后端入口的 runtime 查找路径必须与各平台打包脚本的落地路径一致。"""
    entry = _read(EXE_ENTRY_PY)
    # Windows: <后端 exe 目录>\runtime\node-runtime\node.exe 与 ...\uv-runtime\uvx.exe
    assert 'parent / "runtime" / "node-runtime"' in entry, (
        "jiuwenswarm_exe_entry.py 的 Windows node-runtime 查找路径漂移"
    )
    assert '(_node_runtime / "node.exe").is_file()' in entry
    assert 'parent / "runtime" / "uv-runtime"' in entry, (
        "jiuwenswarm_exe_entry.py 的 Windows uv-runtime 查找路径漂移"
    )
    assert '(_uv_runtime / "uvx.exe").is_file()' in entry
    # macOS: <.app>/Contents/Resources/node-runtime/bin
    assert '"Resources" / "node-runtime" / "bin"' in entry, (
        "jiuwenswarm_exe_entry.py 的 macOS node-runtime 查找路径漂移"
    )
    # build-macos.sh 落地: Contents/Resources/node-runtime(含 bin/)。
    assert "$APP_PATH/Contents/Resources/node-runtime" in _read(BUILD_MACOS_SH)


def test_installers_recursively_pack_runtime_into_app_dir() -> None:
    """runtime 随 dist 递归进安装包; 两份 iss 都必须保留 recursesubdirs。"""
    assert re.search(
        r'^Source: ".*\{#BuildDistDirName\}\\\*"; DestDir: "\{app\}"; Flags: .*\brecursesubdirs\b',
        _read(INSTALLER_PY_ISS),
        re.MULTILINE,
    ), "installer.iss 不再递归打包 dist 产物, runtime\node-runtime 将不会进 Python 安装包"
    electron = _read(INSTALLER_ELECTRON_ISS)
    assert r'#define ElectronPayload ProjectRoot + "\dist\" + MyAppName + "-Electron"' in electron
    assert re.search(
        r'^Source: "\{#ElectronPayload\}\\\*"; DestDir: "\{app\}"; Flags: .*\brecursesubdirs\b',
        electron,
        re.MULTILINE,
    ), "installer-electron.iss 不再递归打包 Electron 产物, resources\\backend\\runtime 将不会进安装包"


def test_installers_use_versioned_shortcut_icon() -> None:
    """升级后快捷方式应使用版本化图标路径，避免 Windows 复用旧图标缓存。"""
    icon_path = r"{app}\logo-{#MyAppVersion}.ico"

    for installer_path in (INSTALLER_PY_ISS, INSTALLER_ELECTRON_ISS):
        source = _read(installer_path)
        assert f"UninstallDisplayIcon={icon_path}" in source
        assert 'DestName: "logo-{#MyAppVersion}.ico"' in source
        assert source.count(f'IconFilename: "{icon_path}"') == 2

    python_installer = _read(INSTALLER_PY_ISS)
    assert 'Type: filesandordirs; Name: "{app}\\resources"' in python_installer
    assert 'Type: files; Name: "{app}\\logo-*.ico"' in python_installer
    assert 'Type: files; Name: "{app}\\logo-*.ico"' in _read(INSTALLER_ELECTRON_ISS)


# ─── macOS 打包链路的 node 绑定对齐(build-macos.sh / build-electron-exe.sh) ─

RUNTIME_SH_FUNCTIONS = (
    "resolve_node_arch",
    "resolve_node_platform",
    "node_runs",
    "resolve_node_dir",
    "copy_node_runtime",
)


def test_macos_runtime_bundling_impl_lives_only_in_shared_module() -> None:
    """三条打包链路(macOS DMG / macOS Electron / Linux deb)只准从 build-runtimes.sh
    导入 node 运行时解析, 禁止复制实现。"""
    module_source = _read(BUILD_RUNTIMES_SH)
    for fn in RUNTIME_SH_FUNCTIONS:
        assert re.search(rf"^{fn}\(\)", module_source, re.MULTILINE), (
            f"build-runtimes.sh 缺少 {fn}"
        )
    assert re.search(r'Darwin\) echo "darwin"', module_source), (
        "resolve_node_platform 缺少 Darwin 分支"
    )
    assert re.search(r'Linux\)\s+echo "linux"', module_source), (
        "resolve_node_platform 缺少 Linux 分支(麒麟 deb 链路依赖)"
    )
    for script in (BUILD_MACOS_SH, BUILD_ELECTRON_SH, BUILD_LINUX_DEB_SH):
        source = _read(script)
        assert "build-runtimes.sh" in source, (
            f"{script.name} 未 source scripts/build-runtimes.sh: node 运行时绑定"
            "必须单一来源, 禁止在打包脚本内复制实现(两条打包链路会再次漂移)"
        )
        for fn in RUNTIME_SH_FUNCTIONS:
            assert not re.search(rf"^{fn}\(\)", source, re.MULTILINE), (
                f"{script.name} 内定义了 {fn}, 请删除并改用 build-runtimes.sh 的共享实现"
            )
        assert "NODE_VERSION:-" not in source and "BUNDLE_NODE:-" not in source, (
            f"{script.name} 内出现了运行时绑定默认值, 默认值只在 build-runtimes.sh 维护"
        )


def test_macos_electron_build_bundles_node_runtime_into_app_resources() -> None:
    """Electron macOS 构建必须像 build-macos.sh 一样把 node 绑进 .app 的
    Contents/Resources/node-runtime(macOS 冻结入口按 parent.parent/Resources 查找)。"""
    source = _read(BUILD_ELECTRON_SH)
    assert re.search(
        r'if \[ "\$BUNDLE_NODE" = "1" \]; then', source
    ), "build-electron-exe.sh 缺少 BUNDLE_NODE 守卫"
    assert re.search(
        r'copy_node_runtime\s+"\$NODE_SRC"\s+'
        r'"\$ELECTRON_APP_DIR/Electron\.app/Contents/Resources/node-runtime"',
        source,
    ), "build-electron-exe.sh 缺少把 node-runtime 绑进 .app/Contents/Resources 的调用"
    assert re.search(
        r'"\$BACKEND_DIR/\$BUILD_EXECUTABLE_NAME"\s+'
        r'"\$PROJECT_ROOT/scripts/verify_playwright_mcp_bundle\.py"',
        source,
    ), "build-electron-exe.sh 绑完 node 后没有跑 frozen Playwright MCP 验证"
    assert re.search(
        r'copy_node_runtime\s+"\$NODE_SRC"\s+"\$APP_PATH/Contents/Resources/node-runtime"',
        _read(BUILD_MACOS_SH),
    ), "build-macos.sh 的 node-runtime 落地目录漂移(应为 Contents/Resources/node-runtime)"


def test_macos_electron_build_installs_desktop_dependencies_before_resolution() -> None:
    """A clean checkout must install Electron before resolving Electron.app."""
    source = _read(BUILD_ELECTRON_SH)
    install_marker = 'echo "[3/6] Installing Electron desktop dependencies..."'
    resolve_marker = 'ELECTRON_APP_SOURCE="${ELECTRON_DIR:-}"'
    assert install_marker in source and resolve_marker in source
    assert source.index(install_marker) < source.index(resolve_marker), (
        "build-electron-exe.sh resolves Electron.app before npm install; "
        "a clean checkout will fail before it can install Electron"
    )
    electron_binary = "node_modules/electron/dist/Electron.app/Contents/MacOS/Electron"
    install_start = source.index(install_marker)
    install_end = source.index(resolve_marker)
    install_section = source[install_start:install_end]
    assert electron_binary in source
    assert "npm ci" in install_section
    assert 'if [ ! -x "$ELECTRON_BIN" ]; then' in source


def test_macos_electron_build_bundles_pinned_mcp_runtime() -> None:
    """macOS packaged browser agents need the same local MCP runtime as Windows."""
    source = _read(BUILD_ELECTRON_SH)
    assert "PLAYWRIGHT_MCP_PACKAGE" in source
    assert '"$MCP_PACKAGE_NAME": "$MCP_PACKAGE_VERSION"' in source
    assert "npm install --omit=dev --no-audit --no-fund" in source
    assert '"$APP_DIR/node_modules/@playwright/mcp"' in source
    assert '"$APP_DIR/logo.svg"' in source


def test_macos_electron_build_has_distribution_signing_pipeline() -> None:
    """Finalize Electron resources before signing/notarizing the app and DMG."""
    source = _read(BUILD_ELECTRON_SH)
    for setting in ("SIGN_IDENTITY", "NOSIGN", "NOTARIZE", "NOTARY_PROFILE"):
        assert setting in source, (
            f"build-electron-exe.sh missing {setting} release control"
        )
    assemble_index = source.index("npm install --omit=dev --no-audit --no-fund")
    app_sign_index = source.index("codesign --force --timestamp --options runtime")
    dmg_create_index = source.index("hdiutil create")
    dmg_sign_index = source.index(
        'codesign --force --sign "$SIGN_IDENTITY" "$DMG_PATH"'
    )
    assert assemble_index < app_sign_index < dmg_create_index < dmg_sign_index
    assert source.count("xcrun notarytool submit") == 2, (
        "Electron release must notarize both the assembled app and final DMG"
    )
    assert 'xcrun stapler validate "$APP_BUNDLE"' in source
    assert 'xcrun stapler validate "$DMG_PATH"' in source
    assert 'hdiutil verify "$DMG_PATH"' in source
    assert "context:primary-signature" in source


def test_macos_electron_build_locks_python_dependencies_and_requires_icon() -> None:
    """DMG builds preserve uv.lock and fail instead of shipping Electron branding."""
    source = _read(BUILD_ELECTRON_SH)
    dependency_sync = source.index("uv sync", source.index("[1/6]"))
    assert "uv sync --locked --extra dev" in source
    assert 'if [ ! -f "$ICON_PATH" ]; then' in source
    assert "ERROR: required macOS icon is missing" in source


def test_electron_builds_run_the_same_frozen_verifiers() -> None:
    """Python 打包跑的每个 frozen 验证器, 对应 Electron 打包必须同样跑。

    此前 Electron 打包只跑 a2ui 验证, gitcode/playwright 验证静默缺失,
    打包损坏只能等用户侧报障。Python 两条链路的验证器集合也互相钉住。
    """
    for py_build, electron_build in (
        (BUILD_EXE_PS1, BUILD_ELECTRON_PS1),
        (BUILD_MACOS_SH, BUILD_ELECTRON_SH),
    ):
        python_verifiers = set(re.findall(r"verify_\w+\.py", _read(py_build)))
        electron_verifiers = set(re.findall(r"verify_\w+\.py", _read(electron_build)))
        assert "verify_swarm_resources_bundle.py" in electron_verifiers
        assert python_verifiers <= electron_verifiers, (
            f"{electron_build.name} 缺少 frozen 验证器: "
            f"{sorted(python_verifiers - electron_verifiers)}(Python 打包有、Electron 打包没有)"
        )
    assert set(re.findall(r"verify_\w+\.py", _read(BUILD_EXE_PS1))) == set(
        re.findall(r"verify_\w+\.py", _read(BUILD_MACOS_SH))
    ), "build-exe.ps1 与 build-macos.sh 的 frozen 验证器集合不一致(Python 侧自身漂移)"


def test_macos_electron_build_ships_tui_binary_next_to_backend() -> None:
    """macOS Python 包在后端 exe 旁放 jiuwenswarm-tui(desktop_app 按
    sys.executable 同目录查找并写入 ~/.zshrc PATH); Electron mac 包必须同样提供。"""
    source = _read(BUILD_ELECTRON_SH)
    assert "scripts/build_tui.py" in source, (
        "build-electron-exe.sh 缺少 TUI 构建(build_tui.py), Electron mac 包将没有 jiuwenswarm-tui"
    )
    assert re.search(
        r'cp\s+"\$TUI_BINARY"\s+"\$BACKEND_DIR/jiuwenswarm-tui"', source
    ), "build-electron-exe.sh 缺少把 jiuwenswarm-tui 拷到后端 exe 旁的步骤"
    assert re.search(
        r'tui_binary = Path\(sys\.executable\)\.parent / "jiuwenswarm-tui"',
        _read(DESKTOP_APP_PY),
    ), "desktop_app.py 的 TUI 查找路径漂移, 请同步本测试与打包脚本"


def test_electron_macos_close_hides_window_and_dock_reopens_it() -> None:
    """macOS 原生关闭仅隐藏窗口，Dock 激活恢复；明确退出仍走完整清理。"""
    source = _read(MAIN_CJS)

    close_handler = _balanced_braces_block(source, "mainWindow.on('close'")
    assert "process.platform === 'darwin'" in close_handler
    assert "if (shuttingDown) return" in close_handler
    assert "event.preventDefault()" in close_handler
    assert "mainWindow.hide()" in close_handler

    activate_handler = _balanced_braces_block(source, "app.on('activate'")
    assert "mainWindow.show()" in activate_handler
    assert "mainWindow.focus()" in activate_handler

    second_instance_handler = _balanced_braces_block(source, "app.on('second-instance'")
    assert "process.platform === 'darwin'" in second_instance_handler
    assert "mainWindow.show()" in second_instance_handler

    all_closed_handler = _balanced_braces_block(source, "app.on('window-all-closed'")
    assert "process.platform !== 'darwin'" in all_closed_handler
    assert "app.quit()" in all_closed_handler

    explicit_close_handler = _balanced_braces_block(
        source, "registerHandler('desktop:close-window'"
    )
    assert "requestShutdown()" in explicit_close_handler


def test_electron_module_map_matches_python_entry_points() -> None:
    """开发模式 serviceCommand 的 -m 模块映射须与 Python 入口一致。

    M0-c 盲区回归：main.cjs 曾长期残留 gateway.app_gateway
    （Python 侧与打包模式都已改 gateway.app_gateway），契约测试不覆盖
    该映射导致 CI 抓不到开发模式启动断链。

    gateway 例外：桌面开发模式有意经 `jiuwenswarm.channels.desktop.gateway_entry`
    包装 Gateway，在导入 `agent_gateway.app_gateway` 前完成本地配置准备
    （见 B_20261119_1416）；pyproject 的 `jiuwenswarm-gateway` CLI 入口保持不变。
    """
    import re as _re

    import tomllib

    main_source = _read(MAIN_CJS)
    mapping = _re.search(r"const moduleNames = \{(.*?)\}", main_source, _re.S)
    assert mapping, "serviceCommand module map not found in main.cjs"
    electron_map = dict(_re.findall(r"(\w+):\s*'([\w.]+)'", mapping.group(1)))

    with open(REPO_ROOT / "pyproject.toml", "rb") as fh:
        entry_points = tomllib.load(fh)["project"]["scripts"]
    # web 服务无独立 pyproject 入口（desktop 专用路径），只断言有入口点
    # 对应的 agent / gateway 两项。
    expected = {
        "agent": entry_points["jiuwenswarm-agentserver"].split(":")[0],
        # 桌面开发模式走 desktop wrapper（内部仍调用 pyproject 的 Gateway 入口）。
        "gateway": "jiuwenswarm.channels.desktop.gateway_entry",
    }
    for service, module in expected.items():
        assert electron_map[service] == module, (
            f"{service} module drift: electron {electron_map[service]!r} vs pyproject {module!r}"
        )


def test_electron_linux_branch_carries_verified_shell_behaviors() -> None:
    """壳的 linux 分支须齐备实机验证过的行为集,缺一即目标机静默回归。

    逐项依据(均为受限 Linux 桌面环境实机验证结论,mac/win 路径不受影响):
    - Chromium 开关:disable-gpu / disable-dev-shm-usage / no-zygote,TMPDIR 落数据目录,
      仅打包态生效(dev 需显式 JW_LINUX_DESKTOP_SWITCHES=1,NT-11864-002:这些是麒麟
      目标环境结论,普通发行版 Linux dev 不该被连坐);
      且全文件不得以 appendSwitch 配 --disable-software-rasterizer(与 --disable-gpu
      同加则 Chromium 无渲染后端,窗口缩放不自适应);--no-sandbox 只能由启动器走命令行;
    - 图标解析 linux 取 logo.png(svg 兜底),托盘/窗口图标不再落到 ico/icns;
    - 叉号收托盘且 quitRequested 放行真退出(拦截与放行成对,安装器 kill/注销 SIGTERM 不被吞);
    - 托盘唤回防 X11 remap 首帧闪屏:零透明 show + 双 RAF 恢复不透明、250ms 兜底、已可见只 focus;
    - 单实例锁失败 linux 硬退出(app.quit() 异步,第二实例会整套启动并占端口组);
    - 孤儿进程收割:进程树递归 + 命令行特征;特征路默认收窄到本服务标记(单服务终止
      不得连坐兄弟服务,CR-11864-R2-001),整族按 session 收割仅限整机停机路径,
      且特征路始终以 recoverySessionId 认主,避免误杀 Python 桌面 / dev 模式等同特征实例。
    """
    source = _read(MAIN_CJS)

    switches_block = _balanced_braces_block(
        source,
        "if (process.platform === 'linux' && (app.isPackaged || process.env.JW_LINUX_DESKTOP_SWITCHES === '1')) {",
    )
    for switch in ("disable-gpu", "disable-dev-shm-usage", "no-zygote"):
        assert f"appendSwitch('{switch}')" in switches_block
    assert "disableHardwareAcceleration()" in switches_block
    assert "process.env.TMPDIR" in switches_block
    assert "appendSwitch('no-sandbox'" not in source, (
        "--no-sandbox must come from the launcher command line, not appendSwitch"
    )
    assert "appendSwitch('disable-software-rasterizer'" not in source, (
        "--disable-gpu and --disable-software-rasterizer together leave no render backend"
    )

    icon_block = _balanced_braces_block(source, "function resolveIconPath(")
    assert "'logo.png'" in icon_block
    assert "process.platform === 'linux'" in icon_block

    close_block = _balanced_braces_block(source, "mainWindow.on('close'")
    linux_close = close_block[close_block.index("process.platform === 'linux'"):]
    assert "ensureTray()" in linux_close and "mainWindow.hide()" in linux_close
    assert "!quitRequested" in linux_close.split("process.platform === 'win32'")[0]

    restore_block = _balanced_braces_block(source, "function showAndMaximizeMainWindow(")
    assert "setOpacity(0)" in restore_block
    assert "requestAnimationFrame" in restore_block
    assert "setTimeout(restoreOpacity, 250)" in restore_block
    assert "isVisible() && !mainWindow.isMinimized()" in restore_block

    single_instance = source[source.index("requestSingleInstanceLock()"):]
    single_instance = single_instance[: single_instance.index("} else {")]
    assert "process.platform === 'linux'" in single_instance
    assert "process.exit(0)" in single_instance

    sweep_block = _balanced_braces_block(source, "function sweepLinuxServiceOrphans(")
    assert "'--extension-recovery-sidecar'" in sweep_block
    assert "recoverySessionId" in sweep_block
    # CR-11864-R2-001:特征路默认收窄到 child.serviceFlag(本服务家族),整族按 session
    # 收割(sessionWide)仅允许出现在整机停机路径;terminateService 是单服务 API
    # (restartBackendServices / doctor 超时 / 服务异常退出清理复用),不得整族收割。
    assert "function sweepLinuxServiceOrphans(child, sessionWide = false) {" in source
    assert "child?.serviceFlag ? [child.serviceFlag] : []" in sweep_block
    terminate_block = _balanced_braces_block(source, "async function terminateService(")
    assert "sweepLinuxServiceOrphans(child)" in terminate_block
    assert "sessionWide" not in terminate_block
    stop_block = _balanced_braces_block(source, "function stopServices(")
    assert "sweepLinuxServiceOrphans(null, /* sessionWide */ true)" in stop_block
    force_block = _balanced_braces_block(source, "function forceStopServices(")
    assert "sweepLinuxServiceOrphans(null, /* sessionWide */ true)" in force_block
    assert "sweepLinuxServiceOrphans(child)" not in force_block


def test_linux_orphan_sweep_never_targets_sibling_services() -> None:
    """CR-11864-R2-001 守护:终止单个服务不得误杀同 session 的兄弟服务。

    recoverySessionId 注入全部五类服务,特征路若只按 session 整族匹配,旧实现挂在
    terminateService finally 的收割会在 restartBackendServices(只停 gateway/agent)时
    连带杀掉无自愈路径的 web/recovery,doctor 超时清理时杀掉全部正在启动的后端。
    钉住收窄链条:spawnService 给 child 记录 serviceFlag(打包态)-> serviceCommand
    与 sweep 特征路共享 PACKAGED_SERVICE_FLAGS 单一来源 -> restartBackendServices /
    runStartupDoctor 自身不调 sweep,其 terminateService 只走 child 家族路径。
    """
    source = _read(MAIN_CJS)

    spawn_block = _balanced_braces_block(source, "function spawnService(")
    assert (
        "child.serviceFlag = app.isPackaged ? PACKAGED_SERVICE_FLAGS[name] : undefined"
        in spawn_block
    )

    command_block = _balanced_braces_block(source, "function serviceCommand(")
    assert "PACKAGED_SERVICE_FLAGS[name]" in command_block

    flags_block = _balanced_braces_block(source, "const PACKAGED_SERVICE_FLAGS = {")
    for flag in (
        "--desktop-run-web",
        "--desktop-run-agent",
        "--desktop-run-gateway",
        "--desktop-run-worker-lifecycle",
        "--extension-recovery-sidecar",
    ):
        assert f"'{flag}'" in flags_block

    restart_block = _balanced_braces_block(source, "async function restartBackendServices(")
    assert "sweepLinuxServiceOrphans" not in restart_block
    assert "sessionWide" not in restart_block

    doctor_block = _balanced_braces_block(source, "function runStartupDoctor(")
    assert "serviceFlag" not in doctor_block
    assert "terminateService(child)" in doctor_block


# ─── Linux(麒麟)deb 打包链路(build-linux-deb.sh) ─────────────────────────────


def test_linux_deb_packaging_invariants() -> None:
    """deb 链路的真机实测红线:元数据、布局、沙箱开关、维护脚本幂等性。"""
    source = _read(BUILD_LINUX_DEB_SH)

    # 布局契约:上游壳打包态按 process.resourcesPath/{app,backend} 查找,
    # Linux 上 resourcesPath 即 electron/resources。
    assert 'RES_DIR="$OPT_DIR/electron/resources"' in source
    assert '"$RES_DIR/app"' in source and '"$RES_DIR/backend"' in source

    # chrome-sandbox 必须删(SUID sandbox 在目标机起不来,--no-sandbox 走命令行)。
    assert 'rm -f "$OPT_DIR/electron/chrome-sandbox"' in source

    # 沙箱/渲染开关只能由 launcher 命令行传入(Chromium 沙箱初始化早于 appendSwitch);
    # 且禁止与 --disable-gpu 同用 --disable-software-rasterizer(会失去渲染后端)。
    assert "--no-sandbox --no-zygote --disable-gpu --disable-dev-shm-usage" in source
    assert "--disable-software-rasterizer" not in source

    # control 元数据:Package 纯 ASCII;禁止 Conflicts/Breaks(aptdaemon 双击安装
    # 实测:Conflicts 命中→依赖解析失败无报错,Breaks→dpkg #0200 不允许反配置)。
    assert "Package: $PACKAGE_NAME" in source
    assert 'PACKAGE_NAME="jiuwenswarm"' in source
    assert "Conflicts:" not in source
    assert "Breaks:" not in source

    # 打包与清理:root 属主 + AppleDouble 残留清零。
    assert "--root-owner-group" in source
    assert "-name '._*' -type f -delete" in source

    # 维护脚本幂等:prerm/postrm 只在 remove|purge 生效,升级(deconfigure/upgrade)放行,
    # 否则升级时 old postrm 会 rm -rf 新解包的 /opt 目录(自毁升级)。
    prerm_block = source[source.index("DEBIAN/prerm"):]
    postrm_block = source[source.index("DEBIAN/postrm"):source.index("DEBIAN/control")]
    assert "remove|purge" in prerm_block and "remove|purge" in postrm_block
    # NT-11864-004:postrm 用 getent 枚举真实 HOME(自定义 HOME / root 图形会话不再
    # 残留桌面入口),/home/* 仅作 getent 缺失时的 fallback。
    assert "getent passwd | cut -d: -f6" in postrm_block

    # NT-11864-003:自包含化的 PY_BASE 复用已解析且通过 >=3.13 校验的 PY_BIN,
    # 不再单独探测 python3.13(只有 python3 的构建机上旧探测落到不存在的路径)。
    assert 'PY_BASE="$(command -v "$PY_BIN")"' in source
    # 行评 207533832:libpython/stdlib 路径由 PY_BIN 的 sysconfig 统一解析,
    # 不得再硬编码 /usr/local 前缀(标准前缀构建机上解析结果与旧硬编码逐字节
    # 相同;非标前缀不再静默降级为 WARNING)。
    assert 'sysconfig.get_config_var("LIBDIR")' in source
    assert 'sysconfig.get_config_var("INSTSONAME")' in source
    assert 'sysconfig.get_paths()["stdlib"]' in source
    assert "/usr/local/lib" not in source

    # 行评 207533774:postinst 桌面快捷方式写入全程 runuser 降权到目标用户
    # (root 不直写用户可写目录,消除预置软链把 root 写穿到系统文件的攻击面);
    # 降权后属主天然是用户,postinst 内不得再出现 chown(负向钉桩)。
    postinst_block = source[source.index("DEBIAN/postinst"):source.index("DEBIAN/prerm")]
    assert 'runuser -u "\\$user" -- /bin/sh -c' in postinst_block
    assert "chown" not in postinst_block

    # WM class 三处一致:.desktop StartupWMClass、launch.sh --class、Package 名,
    # 不一致会导致任务栏双图标。
    assert "StartupWMClass=$PACKAGE_NAME" in source
    assert "--class=$PACKAGE_NAME" in source

    # Wayland 图标别名:Electron 的 app_id = package.json 的 name,合成器/任务栏
    # 按文件名匹配 <app_id>.desktop 取图标,匹配不到即回退系统默认图标。别名入口
    # 必须 NoDisplay(不进菜单)且不写 StartupWMClass(避免 X11 下与主入口争抢
    # 同一窗口)。
    assert 'ELECTRON_APP_NAME="jiuwenswarm-electron"' in source
    assert '"name": "$ELECTRON_APP_NAME"' in source
    alias_body = source.split("<< DESKTOPALIAS\n", 1)[1].split("\nDESKTOPALIAS", 1)[0]
    assert "NoDisplay=true" in alias_body
    assert "StartupWMClass" not in alias_body

    # 麒麟的显示缩放做在 X11 层(会话 Xft.dpi=192 等),原生 Wayland ozone 只认
    # 合成器输出缩放(麒麟配 1),整界面按 1 倍渲染过小,必须强制走 XWayland。
    assert "--disable-dev-shm-usage --ozone-platform=x11" in source

    # core 的 POSIX 进程组守护以 wrap_posix_command 用 sys.executable 重入冻结体跑
    # _posix_command.py 再 exec 真实命令;冻结入口已早期分发该形态(上游
    # _dispatch_core_posix_command + spec 落盘)。守护必须保持默认开启:曾因担心
    # 每条 shell 命令多一次 bootloader 冷启动而按麒麟条件式 export
    # JW_START_NEW_SESSION=0,后在麒麟 V10 SP1 aarch64 装机冻结体实测重入仅
    # 0.16~0.2s/次(2026-12-07,beta8),而关闭守护会让取消/超时只杀直接子进程、
    # 残留孤儿孙进程树。负向钉桩:launch.sh 不得出现该开关(含麒麟条件式形态),
    # 如需重新引入必须先实测开销并评估整树杀语义损失。
    launch_body = source.split("<< LAUNCHSH\n", 1)[1].split("\nLAUNCHSH", 1)[0]
    # 只钉可执行行:launch.sh 的说明注释允许提及变量名,不得出现真实 export/检测。
    launch_code = "\n".join(
        line for line in launch_body.splitlines() if not line.lstrip().startswith("#")
    )
    assert "JW_START_NEW_SESSION" not in launch_code
    assert "kylin-release" not in launch_code


def test_linux_frozen_entry_binds_bundled_node_runtime() -> None:
    """Linux 冻结入口与 Windows 同约定:在 <exe 目录>/runtime/node-runtime 找内置 Node。"""
    source = _read(EXE_ENTRY_PY)
    assert 'elif sys.platform.startswith("linux"):' in source
    linux_block = source[source.index('elif sys.platform.startswith("linux"):'):]
    linux_block = linux_block[: linux_block.index("# Windows: 防止 subprocess")]
    assert '"runtime" / "node-runtime" / "bin"' in linux_block
    # deb 脚本的运行时落位必须与该约定对齐(backend/runtime/node-runtime)。
    assert 'copy_node_runtime "$NODE_SRC" "$RUNTIME_DIR/node-runtime"' in _read(
        BUILD_LINUX_DEB_SH
    )


def test_frozen_entry_emulates_python_reinvocation() -> None:
    """冻结体被当解释器重入的形态必须覆盖齐全,未覆盖形态不得纯静默。

    core 以 sys.executable 当解释器重入冻结体:code 工具 [exe, -u, -c, code]、
    code_graph 预载 [exe, -c, snippet]、进程组守护 [exe, -I, -S, helper.py, ...]、
    personal_context [exe, helper.py, args...]。exe 入口的兜底 return 0 曾把所有
    失配形态吞成"成功但没执行"(bash 工具冻结态假成功的根因),因此:
    - 无操作解释器开关(-u/-I/-S 等)先剥掉,否则后续分支全部失配;
    - -c 分支必须先于 .py 扫描(代码串可能以 .py 结尾);
    - 兜底分支必须向 stderr 留痕,供父进程 PIPE 捕获定位;
    - 被重入的辅助脚本必须随 spec 落盘(runpy 分支要求文件真实存在)。
    """
    source = _read(EXE_ENTRY_PY)
    assert "_IGNORED_INTERPRETER_FLAGS" in source
    assert 'sys.argv[1] == "-c"' in source
    assert "_run_inline_code" in source
    assert source.index("_run_inline_code(sys.argv[2]") < source.index('arg.endswith(".py")')
    assert "unhandled frozen re-invocation" in source
    # 行评 207533809:重入执行的是调用方代码,cwd 必须先恢复到启动目录(相对路径
    # 语义与原生解释器一致),恢复点先于 -c/.py/-m 全部执行分支;_ORIGINAL_CWD
    # 有模块级 None 默认值,非冻结/特殊清理路径引用不再 NameError。
    assert "_ORIGINAL_CWD: str | None = None" in source
    assert "os.chdir(_ORIGINAL_CWD)" in source
    assert source.index("os.chdir(_ORIGINAL_CWD)") < source.index('sys.argv[1] == "-c"')

    spec = _read(JIUWENSWARM_SPEC)
    for helper in ("_posix_command.py", "_capacity_commit.py", "local_markdown.py"):
        assert helper in spec, f"{helper} must be bundled as data for frozen re-invocation"


def test_spec_excludes_cffi_distutils_shim() -> None:
    """distutils 被排除时,cffi 的 distutils shim 必须一并排除,否则分析必崩。

    上游启动性能优化把 setuptools/_distutils_hack/distutils/pkg_resources 排除,
    但 cffi/_shimmed_dist_utils.py 有多条 `from distutils ...` 语句:第一条把
    distutils 记成 ExcludedModule,第二条经 head 包重解析再进 PyInstaller 的
    distutils 别名钩子,抛 'Target module "distutils" already imported as
    "ExcludedModule"',Linux 构建在分析阶段直接失败(Windows 构建环境无
    setuptools 时别名钩子提前返回,可能侥幸不崩)。该 shim 只服务 cffi 运行时
    编译(ffiplatform/recompiler 的函数级懒 import),冻结包内是死代码,
    排除后上游的启动优化在三个平台都保持原样。
    """
    spec = _read(JIUWENSWARM_SPEC)
    assert '"distutils"' in spec, "upstream setuptools-family startup opt-out must stay"
    assert '"cffi._shimmed_dist_utils"' in spec


def test_spec_bundles_path_loaded_gateway_handlers() -> None:
    """物理路径加载的 extension 懒 import 的 gateway handler 必须在 spec 显式收集。

    extension loader 从磁盘打开 jiuwenswarm/extensions/*/extension.py,
    PyInstaller 静态分析看不到其中的懒 import;jiuwenswarm.gateway 又不被
    入口 import 图引用,漏收的 handler 会让冻结体 gateway 启动即崩
    ModuleNotFoundError(bug #15:上游新增 speech extension 未同步 spec;
    rea_setup_handlers 为同一形态的 bug #9)。本测试自动扫描全部 extension,
    上游以后新增 handler 会先在这里报错,而不是烧一轮完整构建才发现。
    """
    pattern = re.compile(r"(?:from|import)\s+(jiuwenswarm\.gateway\.[\w.]+)")
    handlers: set[str] = set()
    for extension_py in sorted((REPO_ROOT / "jiuwenswarm" / "extensions").glob("*/extension.py")):
        handlers.update(pattern.findall(extension_py.read_text(encoding="utf-8")))
    # 防止 glob/正则退化导致空集合静默通过:两个已知 handler 必须被扫到。
    assert "jiuwenswarm.gateway.channel_manager.web.rea_setup_handlers" in handlers
    assert "jiuwenswarm.gateway.channel_manager.web.speech_handlers" in handlers

    spec = _read(JIUWENSWARM_SPEC)
    for handler in sorted(handlers):
        assert f'"{handler}"' in spec, (
            f"{handler} is lazily imported from a path-loaded extension; "
            "add it to spec hiddenimports or the frozen gateway crashes at startup"
        )
