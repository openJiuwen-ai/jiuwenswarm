# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Verify JiuwenMemory tools, Portal, and the managed Local service in a frozen backend."""

import argparse
import asyncio
import json
import logging
import os
import subprocess
import sys
import traceback
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit, urlunsplit
from urllib.request import ProxyHandler, Request, build_opener


def verify_memory_portal(url: str | None) -> None:
    """Load the loopback page and exchange its one-time launch token."""
    page = urlsplit(url or "")
    if page.scheme != "http" or page.hostname != "127.0.0.1" or not page.port:
        raise RuntimeError("JiuwenMemory Portal did not issue a loopback launch link")
    token = parse_qs(page.fragment).get("access", [""])[0]
    if not token:
        raise RuntimeError("JiuwenMemory Portal launch link is missing its access token")
    authority = f"127.0.0.1:{page.port}"
    origin = urlunsplit(("http", authority, "", "", ""))
    page_url = urlunsplit(("http", authority, page.path, page.query, ""))
    bootstrap_url = urlunsplit(("http", authority, "/portal/api/bootstrap", "", ""))
    opener = build_opener(ProxyHandler({}))
    request = Request(
        bootstrap_url,
        data=json.dumps({"token": token, "embedded": True}).encode(),
        headers={"Content-Type": "application/json", "Origin": origin, "X-Memory-Portal-Browser": "1"},
    )
    try:
        with opener.open(page_url, timeout=10) as response:
            if response.status != 200 or response.headers.get_content_type() != "text/html" or not response.read(1):
                raise RuntimeError("JiuwenMemory Portal did not serve its entry page")
        with opener.open(request, timeout=10) as response:
            session = json.load(response)
            if response.status != 200 or not isinstance(session, dict) or not session.get("session_token"):
                raise RuntimeError("JiuwenMemory Portal did not accept its launch token")
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise RuntimeError("JiuwenMemory Portal returned an invalid bootstrap response") from exc
    except OSError as exc:
        raise RuntimeError("JiuwenMemory Portal HTTP request failed") from exc


async def verify_memory_runtime(root: Path, *, check_portal: bool = False) -> None:
    """Assemble the real provider without sending model requests or ingesting media."""
    from jiuwen_memory_adapter.jiuwenswarm.agent_memory_provider import AgentMemoryMemoryProvider
    from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import _build_security_provider

    supports_portal = hasattr(AgentMemoryMemoryProvider, "open_portal")
    if check_portal and not supports_portal:
        logging.warning("Skipping HTTP Portal check because the bundled JiuwenMemory SDK lacks Portal support")
    verify_portal = check_portal and supports_portal

    for video in (False, True):
        profile_root = root / ("video" if video else "text")
        profile_root.mkdir()
        settings = {
            "watch_document": False,
            "llm_base_url": "http://127.0.0.1:9/v1",
            "llm_api_key": "bundle-check",
            "embedder_base_url": "http://127.0.0.1:9/v1",
            "embedder_api_key": "bundle-check",
        }
        if video:
            settings.update({
                "local_media_roots": [{
                    "scope": {"org": "local", "user": "bundle-check"},
                    "root": str(profile_root),
                }],
                "asr_base_url": "http://127.0.0.1:9/v1",
                "asr_model": "bundle-check",
                "asr_api_key": "bundle-check",
                "video_base_url": "http://127.0.0.1:9/v1",
                "video_model": "bundle-check",
                "video_api_key": "bundle-check",
            })
        portal_options = {}
        if supports_portal:
            portal_options["portal"] = {"enabled": verify_portal and not video}
        provider = AgentMemoryMemoryProvider(
            user_id="bundle-check",
            security_provider=_build_security_provider("local", "bundle-check"),
            config_dict={
                "globals": settings,
                "markdown_store": {"default": {"target": "local", "params": {
                    "root": str(profile_root / "markdown"),
                }}},
            },
            **portal_options,
        )
        try:
            await provider.initialize(scope_id="local", session_id="bundle-check")
            if not provider.is_initialized:
                raise RuntimeError("JiuwenMemory SDK provider did not initialize")
            names = {schema["name"] for schema in provider.get_tool_schemas()}
            required = {"agent_memory_search", "agent_memory_conclude", "agent_memory_read_md_file"}
            if not required <= names:
                raise RuntimeError(f"Missing memory tools: {sorted(required - names)}")
            video_tools = {"agent_memory_video_submit", "agent_memory_video_status"}
            if video and not video_tools <= names:
                raise RuntimeError(f"Missing video memory tools: {sorted(video_tools - names)}")
            if not video and video_tools & names:
                raise RuntimeError("Video tools registered without a video profile")
            if verify_portal and not video:
                await asyncio.to_thread(verify_memory_portal, await provider.open_portal())
        finally:
            await provider.shutdown()


def verify_local_memory_bundle(root: Path, *, check_mcp: bool = False) -> None:
    """Check Local resources and configuration, optionally probing the real MCP bridge.

    The default performs no service launch. Frozen build verification explicitly
    enables the probe against a temporary Local service and stops it afterwards.
    """
    from jiuwen_memory_entry.local.home import MemoryHome, ModelSettings, init_home

    # Discovery launches this module with the frozen executable's -m entry point.
    import_module("jiuwen_memory_entry.local.service")
    import_module("jiuwen_memory_adapter.continuity.mcp")
    bridge_package = import_module("jiuwen_memory_adapter.continuity")
    skill_source = Path(bridge_package.__file__).parent / "skills" / "jiuwen-memory" / "SKILL.md"
    if not skill_source.is_file() or not skill_source.read_bytes():
        raise RuntimeError("JiuwenMemory bundle is missing its Agent skill resource")
    home = MemoryHome(root / "local")
    init_home(
        home,
        document_root=home.root / "documents",
        model=ModelSettings(use_hashing_embedder=True),
        swarm_managed=True,
    )
    if not home.service_config.is_file():
        raise RuntimeError("JiuwenMemory Local initialization did not create service.yaml")
    if not check_mcp:
        return

    from jiuwen_memory_entry.local.hosts import HostInstall
    from jiuwen_memory_entry.local.install import step_connector, step_install_id, step_token
    from jiuwen_memory_entry.local.mcp_check import check_bridge
    from jiuwen_memory_entry.local.swarm import SwarmLocalService

    # Prepare only an isolated service identity; never write a real host's configuration.
    install = step_install_id(
        home, "dsh", capture="off", project="bundle-check", org="local", hooks=False,
    )
    step_token(home, install)
    step_connector(home, install)
    owner = SwarmLocalService(home)
    probe_error: BaseException | None = None
    try:
        owner.start()
        check_bridge(HostInstall(
            install_id=install.install_id, host="dsh", connector_id=install.connector_id,
            project=install.project, interpreter=sys.executable, memory_home=str(home.root),
        ), home.run_dir)
    except BaseException as exc:
        probe_error = exc
        raise
    finally:
        try:
            state = owner.close()["state"]
            if state != "closed":
                raise RuntimeError(f"JiuwenMemory Local cleanup was not confirmed (state={state})")
        except Exception as cleanup_error:
            if probe_error is None:
                raise
            probe_error.add_note(f"Isolated JiuwenMemory service cleanup failed: {cleanup_error!r}")
            logging.warning("Isolated JiuwenMemory service cleanup failed: %s", cleanup_error)


def run_isolated(executable: Path, *, http_only: bool = False) -> int:
    """Set private paths before the executable imports user configuration."""
    executable = executable.resolve()
    with TemporaryDirectory(prefix="memory-bundle-check-") as directory:
        root = Path(directory)
        (root / "config").mkdir()
        (root / "appdata").mkdir()
        (root / "local-appdata").mkdir()
        env = {}
        model_prefixes = ("JIUWEN_MEMORY_", "EMBED_")
        for key, value in os.environ.items():
            if not key.startswith(model_prefixes):
                env[key] = value
        env.update({
            # Local service children retain platform home variables, but not Swarm's.
            "HOME": str(root),
            "USERPROFILE": str(root),
            "APPDATA": str(root / "appdata"),
            "LOCALAPPDATA": str(root / "local-appdata"),
            "JIUWENSWARM_DATA_DIR": str(root),
            "JIUWENSWARM_HOME": str(root),
            "AGENTOS_GATEWAY_LOG_DIR": str(root / "logs"),
        })
        env.pop("JIUWENSWARM_RUNTIME_WORKSPACE_READY", None)
        env.pop("PYTHONPATH", None)
        command = [str(executable), str(Path(__file__).resolve())]
        if http_only:
            command.append("--http-only")
        result = subprocess.run(
            command,
            cwd=root,
            env=env,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            check=False,
        )
        if result.returncode:
            logging.error("Frozen JiuwenMemory verification failed (exit %s)", result.returncode)
            for log in sorted(root.rglob("*.log")):
                logging.error("%s", log.read_text(encoding="utf-8", errors="replace")[-16000:])
        return result.returncode


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    frozen = getattr(sys, "frozen", False)
    parser = argparse.ArgumentParser(description=__doc__)
    if not frozen:
        parser.add_argument("--executable", required=True, type=Path)
    parser.add_argument("--http-only", action="store_true", help="Verify an HTTP-only bundle.")
    args = parser.parse_args(argv)
    if frozen:
        try:
            # Check the HTTP entry's flat imports even when the SDK hosts Portal directly.
            import_module("jiuwen_memory_entry.http_server.__main__")
            with TemporaryDirectory(prefix="memory-profile-check-") as directory:
                root = Path(directory)
                asyncio.run(verify_memory_runtime(root, check_portal=True))
                if not args.http_only:
                    verify_local_memory_bundle(root, check_mcp=True)
        except Exception:
            # Third-party imports can replace stderr and the exception hook.
            # Preserve diagnostics for the launcher independently of logging.
            root = Path(os.environ.get("JIUWENSWARM_DATA_DIR", os.getcwd()))
            (root / "memory-bundle-check.log").write_text(traceback.format_exc(), encoding="utf-8")
            return 1
        logging.info("JiuwenMemory frozen bundle verification passed")
        return 0
    return run_isolated(args.executable, http_only=args.http_only)


if __name__ == "__main__":
    raise SystemExit(main())
