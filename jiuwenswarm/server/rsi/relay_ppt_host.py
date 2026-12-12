"""Connect only to an explicitly configured, already-running Relay PPT host."""

from __future__ import annotations

import asyncio
import json
import os
import stat
import logging
import time
import re
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

logger = logging.getLogger(__name__)


async def renew_lease(http, base, headers):
    response = await http.post(base + "/renew", headers=headers, json={"ttlMs": 180000})
    # An unbound client has already been touched by /renew before this response.
    if response.status_code == 409 and response.json().get("error", {}).get("code") == "NO_BOUND_PPT_SESSION":
        return
    response.raise_for_status()


@dataclass(frozen=True)
class RelayPptConnection:
    endpoint: str
    credential_file: Path
    skill_dir: Path
    node_path: Path
    python_path: Path | None
    instance_id: str
    host_build_id: str

    @classmethod
    def load(cls, filename: str | Path | None = None):
        value = filename or os.environ.get("JIUWENSWARM_RELAY_PPT_CONNECTION")
        if not value:
            raise ValueError("请配置 JIUWENSWARM_RELAY_PPT_CONNECTION 并先启动 relay PPT 宿主")
        path = Path(value).expanduser().resolve(strict=True)
        data = json.loads(path.read_text(encoding="utf-8"))
        endpoint = str(data.get("endpoint", ""))
        url = urlsplit(endpoint)
        if (data.get("protocol_version") != 1 or url.scheme != "http"
                or url.hostname != "127.0.0.1" or url.path != "/mcp"
                or url.username or url.password or url.query or url.fragment or not url.port):
            raise ValueError("不兼容的 relay 本机 PPT 连接描述")
        credential = Path(data["credential_file"]).resolve(strict=True)
        if os.name != "nt" and stat.S_IMODE(credential.stat().st_mode) & 0o077:
            raise ValueError("Relay PPT 凭据文件必须仅允许当前用户读取")
        skill = Path(data["skill_dir"]).resolve(strict=True)
        if not (skill / "SKILL.md").is_file():
            raise ValueError("Relay PPT Skill 目录缺少 SKILL.md")
        build_id = str(data.get("host_build_id", ""))
        if not re.fullmatch(r"[0-9a-f]{64}", build_id):
            raise ValueError("Relay PPT 宿主缺少构建身份，请重新构建并启动当前宿主")
        return cls(endpoint, credential, skill, Path(data["node_path"]).resolve(strict=True),
                   Path(data["python_path"]).resolve(strict=True) if data.get("python_path") else None,
                   str(data["instance_id"]), build_id)

    def environment(self) -> dict[str, str]:
        # Used only by child commands, never assigned to os.environ.
        directories = [str(self.node_path.parent)]
        if self.python_path:
            directories.append(str(self.python_path.parent))
        result = {"PATH": os.pathsep.join([*directories, os.environ.get("PATH", "")]),
                  "ELECTRON_RUN_AS_NODE": "1"}
        if self.python_path:
            result["PYTHON"] = str(self.python_path)
        return result

    @asynccontextmanager
    async def session(self, workspace: Path):
        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client
        from openjiuwen.core.foundation.tool.mcp.base import McpServerConfig

        root = workspace.resolve(strict=True)
        token = self.credential_file.read_text(encoding="utf-8").strip()
        if not token or len(token) < 32:
            raise ValueError("Relay PPT 宿主凭据无效")
        base = self.endpoint.removesuffix("/mcp")
        async with httpx.AsyncClient(timeout=20, trust_env=False, follow_redirects=False) as http:
            started = time.monotonic()
            response = await http.post(base + "/bootstrap", headers={"x-officeclaw-pptx-process-token": token}, json={
                "clientId": "jiuwen-rsi:" + uuid4().hex, "allowOpen": True,
                "workspaceRoot": str(root), "pathPolicy": {"mode": "allow", "roots": [str(root)]},
            })
            response.raise_for_status()
            capability = response.json().get("capability", "")
            if not capability.startswith("pptx_client_"):
                raise ValueError("Relay PPT 宿主未返回隔离客户端 capability")
            headers = {"x-officeclaw-pptx-capability": capability}
            lease_error = []

            async def heartbeat():
                while True:
                    try:
                        await renew_lease(http, base, headers)
                    except Exception as exc:
                        lease_error.append(exc)
                        return
                    await asyncio.sleep(20)

            lease = asyncio.create_task(heartbeat())
            try:
                def local_client(**kwargs):
                    return httpx.AsyncClient(**kwargs, trust_env=False, follow_redirects=False)
                async with streamablehttp_client(self.endpoint, headers=headers, httpx_client_factory=local_client) as (reader, writer, _):
                    async with ClientSession(reader, writer) as client:
                        await client.initialize()
                        tools = await client.list_tools()
                        names = {tool.name for tool in tools.tools}
                        logger.info("relay PPT connect/discovery completed in %.3fs", time.monotonic() - started)
                        required = {"open_pptx", "read_slide", "save_pptx", "snapshot_slide", "check_layout",
                                    "get_native_capabilities", "read_rsi_evidence"}
                        if not required <= names:
                            raise ValueError("Relay PPT 宿主缺少工具：" + ", ".join(sorted(required - names)))
                        config = McpServerConfig(
                            server_id="relay-ppt-" + uuid4().hex, server_name="pptx-mcp",
                            server_path=self.endpoint, client_type="streamable-http", auth_headers=headers,
                        )
                        yield RelayPptSession(client, config, names)
                        if lease_error:
                            raise ValueError("Relay PPT 会话续租失败，请重试以重新建立会话") from lease_error[0]
            finally:
                lease.cancel()
                await asyncio.gather(lease, return_exceptions=True)
                # Cancellation must not leak an invocation into the user's Relay host.
                release = asyncio.create_task(http.post(base + "/release", headers=headers))
                try:
                    await asyncio.shield(release)
                except asyncio.CancelledError:
                    await release
                    raise


@dataclass
class RelayPptSession:
    client: object
    config: object
    tools: set[str]

    async def call(self, name: str, arguments: dict):
        result = await self.client.call_tool(name, arguments)
        if result.isError:
            # Tool errors may contain document paths, but never include transport headers.
            raise ValueError(f"Relay PPT {name}: " + " ".join(
                item.text for item in result.content if item.type == "text"))
        return result

    async def json(self, name: str, arguments: dict):
        result = await self.call(name, arguments)
        for item in result.content:
            if item.type == "text":
                try:
                    return json.JSONDecoder().raw_decode(item.text.lstrip())[0]
                except json.JSONDecodeError:
                    continue
        raise ValueError(f"Relay PPT {name} 未返回 JSON 回执")
