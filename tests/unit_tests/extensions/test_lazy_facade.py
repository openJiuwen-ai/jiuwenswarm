# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""包门面懒加载行为锁定（extensions / sdk / gateway / tools）。

动机：identity_provider（纯 stdlib）曾因 extensions 包 eager re-export 连带
loader→registry→gateway→channel_manager（含 telegram 等 IM SDK）全链，
且经 utils.IdentityFieldFilter 的首条日志内联导入在调用线程上同步支付
（本地实测冷启 ~2.4s，[startup] 时间戳上不可见）。
"""

from __future__ import annotations

import subprocess
import sys
import builtins

_HEAVY_PREFIXES = (
    "jiuwenswarm.extensions.loader",
    "jiuwenswarm.extensions.manager",
    "jiuwenswarm.extensions.registry",
    "jiuwenswarm.gateway",
    "jiuwenswarm.extensions.sdk",
)


def _probe_import(module: str, prefixes: tuple[str, ...] = _HEAVY_PREFIXES) -> list[str]:
    """子进程导入 module，返回其中被连带加载的重链模块名。"""
    code = (
        "import sys\n"
        f"import {module}\n"
        "heavy = [m for m in sys.modules if m.startswith(" + repr(prefixes) + ")]\n"
        "print('\\n'.join(heavy))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        encoding='utf-8',
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    return [line for line in result.stdout.splitlines() if line]


def test_identity_provider_import_does_not_drag_extension_chain() -> None:
    # 核心断言：轻量子包导入不触发重链（IdentityFieldFilter 首条日志税的根因）。
    assert _probe_import("jiuwenswarm.extensions.identity_provider") == []


def test_extensions_facade_names_resolve() -> None:
    from jiuwenswarm.extensions import (  # noqa: F401
        AgentServerClientExtension,
        BaseExtension,
        CryptoUtility,
        ExtensionConfig,
        ExtensionLoader,
        ExtensionManager,
        ExtensionMetadata,
        ExtensionRegistry,
        ThirdAgentExtension,
    )


def test_sdk_facade_names_resolve() -> None:
    import jiuwenswarm.extensions.sdk as sdk

    for name in sdk.__all__:
        assert getattr(sdk, name) is not None, name


def test_gateway_facade_names_resolve() -> None:
    import jiuwenswarm.gateway as gateway

    for name in gateway.__all__:
        assert getattr(gateway, name) is not None, name


def test_tools_facade_names_resolve() -> None:
    import jiuwenswarm.agents.harness.common.tools as tools

    for name in tools.__all__:
        # openjiuwen re-export 在依赖缺失时约定回退 None（沿用 eager 版语义），
        # 其余名字必须可解析。
        value = getattr(tools, name)
        if name not in ("tool", "ce_config", "JSONFileConnector", "TaskMemoryService", "AddMemoryRequest"):
            assert value is not None, name


def test_tools_bash_tool_safety_import_does_not_drag_toolkits() -> None:
    # agentserver 模块导入只直接用 bash_tool_safety 子模块：不该连带
    # memory_tools / send_file / symphony 工具箱（skill_toolkits 有
    # flash/team/swarm 直连子模块导入，不在此约束内）。
    tool_package = "jiuwenswarm.agents.harness.common.tools"
    blocked = tuple(f"{tool_package}.{name}" for name in (
        "memory_tools", "send_file_to_user", "symphony_toolkits"
    ))
    assert _probe_import(f"{tool_package}.bash_tool_safety", blocked) == []


def test_missing_context_evolver_preserves_tool_decorator(monkeypatch) -> None:
    from jiuwenswarm.agents.harness.common import tools

    original_import = builtins.__import__

    def import_without_context_evolver(name, *args, **kwargs):
        if name.startswith("openjiuwen.extensions.context_evolver"):
            raise ImportError(name)
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", import_without_context_evolver)
    values = tools._load_openjiuwen_reexports()
    assert callable(values.pop("tool"))
    assert all(value is None for value in values.values())



def test_app_agentserver_prewarms_span_context_for_record_factory() -> None:
    # utils._sanitizing_record_factory 每条记录惰性导入 span_context；不预热的
    # 话进程首条日志在 logger.info 内同步支付 openjiuwen→mcp→anyio 整链（秒级）。
    # 锁定 app_agentserver 导入后该模块已在 sys.modules（预热已发生）。
    code = (
        "import sys\n"
        "import jiuwenswarm.server.app_agentserver\n"
        "assert 'openjiuwen.extensions.observability.span_context' in sys.modules\n"
        "print('PREWARMED')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
    )
    assert result.returncode == 0, result.stderr
    assert "PREWARMED" in result.stdout
