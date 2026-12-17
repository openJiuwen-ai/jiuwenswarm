# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Verify Gateway imports and physical extension resources in the frozen backend."""

import argparse
import logging
import os
import sys
import subprocess
from importlib import import_module
from importlib.metadata import PackageNotFoundError, version
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory


_EXTENSION_FILES = ("extension.yaml", "extension.py")
_LEGACY_ADX_REQUIRED_ENV = "JIUWENSWARM_VERIFY_LEGACY_ADX"


def gateway_distribution_name() -> str:
    """The Git checkout and PyPI wheel use different distribution names."""
    name = "agent-gateway"
    try:
        version(name)
    except PackageNotFoundError:
        name = "openjiuwen-agent-gateway"
        version(name)
    return name


def verify_gateway_extensions() -> None:
    """Exercise the package's file-based loader without starting extensions."""
    package = import_module("agent_gateway")
    import_module("agent_gateway.app_gateway")
    gateway_distribution_name()
    extension_loader = import_module("agent_gateway.extensions.loader").ExtensionLoader

    class VerificationLoader(extension_loader):
        """Expose import-only verification without registering or starting plugins."""

        @classmethod
        def import_entry(cls, root: Path):
            return cls._import_module(root)

    loader = VerificationLoader
    extension_dir = Path(package.__file__).resolve().parent / "extensions"
    # The launcher detects legacy ADX in the installed dependency before examining the bundle.
    expected_extensions = ["agentos", "runtime_management_extension"]
    if os.environ.get(_LEGACY_ADX_REQUIRED_ENV) == "1":
        expected_extensions.append("adx")
    for name in expected_extensions:
        root = extension_dir / name
        for filename in _EXTENSION_FILES:
            if not (root / filename).is_file():
                raise RuntimeError(f"Missing frozen Gateway extension resource: {root / filename}")
        if not loader.load_manifest(root):
            raise RuntimeError(f"Empty frozen Gateway extension manifest: {root}")
        module = loader.import_entry(root)
        if not callable(getattr(module, "register_extensions", None)):
            raise RuntimeError(f"Missing Gateway extension registration entry: {root}")


def verify_gateway_adapter_bundle() -> None:
    """Fail if a lazy adapter implementation or its imports was not frozen."""
    if not getattr(sys, "frozen", False):
        raise RuntimeError("Gateway adapter verification must run inside the frozen executable")
    gateway_adapter = import_module("jiuwenswarm.server.runtime.gateway_adapter")
    for export_name in gateway_adapter.__all__:
        getattr(gateway_adapter, export_name)
    # The Front port can be ready before this lazy backend import succeeds.
    for module_name in (
        "jiuwenswarm.server.agent_ws_server",
        "agent_gateway.app_gateway",
        "agent_gateway.channel_manager.im_platforms.welink.welink_runtime",
        "openjiuwen.harness.persistent_agent",
        "openjiuwen_runtime.foundation.security.link_mtls_config",
        "jiuwenswarm.server.jiuwenmate.agent_mail_local_provider",
        "jiuwenswarm.server.jiuwenmate.dingtalk_cli_local_provider",
        "jiuwenswarm.gateway.channel_manager.web.rea_setup_handlers",
    ):
        import_module(module_name)
    host_version = import_module("jiuwenswarm.common._build_config").VERSION
    gateway_version = import_module("agent_gateway.common.version").__version__
    if gateway_version != host_version:
        raise RuntimeError(f"Frozen Gateway version {gateway_version} differs from host {host_version}")
    verify_gateway_extensions()


def run_isolated(executable: Path) -> int:
    """Set paths before the frozen entrypoint can import or cache user settings."""
    # 仅转绝对路径，不解析软链：源码仓验证时 executable 是 .venv/bin/python
    # 软链，resolve() 会换成基座解释器，丢失 venv site-packages（editable
    # 安装的 agent_gateway / jiuwenswarm 将无法导入）。
    executable = Path(os.path.abspath(executable))
    script = Path(__file__).resolve()
    gateway_spec = find_spec("agent_gateway")
    if gateway_spec is None or not gateway_spec.submodule_search_locations:
        raise RuntimeError("Cannot find the installed Gateway package to verify its frozen extensions")
    require_adx = any(
        (Path(package_dir) / "extensions" / "adx" / filename).is_file()
        for package_dir in gateway_spec.submodule_search_locations
        for filename in _EXTENSION_FILES
    )
    with TemporaryDirectory(prefix="gateway-bundle-check-") as directory:
        root = Path(directory).resolve()
        (root / "config").mkdir(parents=True)
        env = os.environ.copy()
        env[_LEGACY_ADX_REQUIRED_ENV] = "1" if require_adx else "0"
        env["JIUWENSWARM_DATA_DIR"] = str(root)
        env["JIUWENSWARM_HOME"] = str(root)
        env["AGENTOS_GATEWAY_LOG_DIR"] = str(root / "logs/agent")
        env.pop("JIUWENSWARM_RUNTIME_WORKSPACE_READY", None)
        result = subprocess.run(
            [str(executable), str(script)],
            cwd=root,
            env=env,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            check=False,
        )
        # The child has exited, including entrypoint failure handling. Its file
        # handles are closed before the parent cleans up the isolated directory.
        if result.returncode:
            logging.getLogger(__name__).error("Frozen Gateway verification failed (exit %s)", result.returncode)
            for log in sorted(root.rglob("*.log")):
                logging.getLogger(__name__).error("%s", log.read_text(encoding="utf-8", errors="replace")[-16000:])
        return result.returncode


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if getattr(sys, "frozen", False):
        verify_gateway_adapter_bundle()
        logging.getLogger(__name__).info("Gateway adapter frozen bundle verification passed")
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--executable", required=True, type=Path)
    args = parser.parse_args()
    return run_isolated(args.executable)


if __name__ == "__main__":
    raise SystemExit(main())
