"""Expose account-authorized skill resources and connected MCP tools to the desktop Agent (E14)."""

from __future__ import annotations

import asyncio
import json
import re
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

import websockets
from fastapi import HTTPException, Request, Response

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
READ_SKILL = {
    "name": "read_skill",
    "description": "Read an enabled enterprise skill's instructions or a referenced text file.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "path": {"type": "string", "default": "SKILL.md"},
            "extension": {
                "type": "string",
                "description": "Installed extension ID, when the skill belongs to an extension.",
            },
        },
        "required": ["name"],
    },
}
LIST_SKILLS = {
    "name": "list_skills",
    "description": "List enabled enterprise skills with their descriptions.",
    "inputSchema": {"type": "object", "properties": {}},
}


async def _rpc(ws, method: str, params: dict | None = None) -> dict:
    request_id = uuid4().hex
    await ws.send(
        json.dumps({"type": "req", "id": request_id, "method": method, "params": params or {}})
    )
    async with asyncio.timeout(20):
        async for data in ws:
            frame = json.loads(data)
            if frame.get("type") == "res" and frame.get("id") == request_id:
                if not frame.get("ok"):
                    raise ValueError("Enterprise capability request denied or unavailable")
                return frame.get("payload") or {}
    raise ValueError("Enterprise capability service closed")


async def _enabled_skills(ws) -> dict[str, dict]:
    catalog = await _rpc(ws, "skills.list", {"with_installed": True})
    return {
        s["name"]: s
        for s in catalog.get("skills", [])
        if s.get("installed") and s.get("enabled")
    }


async def _skills(ws, method: str, params: dict) -> dict:
    if method == "tools/list":
        return {"tools": [LIST_SKILLS, READ_SKILL]}
    args = params.get("arguments") or {}
    if params.get("name") == "list_skills":
        text = json.dumps(
            [
                {"name": name, "description": item.get("description", "")}
                for name, item in (await _enabled_skills(ws)).items()
            ],
            ensure_ascii=False,
        )
    elif params.get("name") == "read_skill":
        name = args.get("name")
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise ValueError("Invalid skill name")
        read_params = {"name": name, "path": args.get("path") or "SKILL.md"}
        if "extension" in args:
            if not isinstance(args["extension"], str) or not NAME.fullmatch(args["extension"]):
                raise ValueError("Invalid extension name")
            read_params["desktop_extension"] = args["extension"]
        elif name not in await _enabled_skills(ws):
            raise ValueError("Enterprise skill is disabled or unavailable")
        file = await _rpc(ws, "skills.files.get", read_params)
        if file.get("encoding") != "utf-8":
            raise ValueError("This skill resource requires the server workspace")
        text = file["content"]
    else:
        raise ValueError("Unknown skill tool")
    return {"content": [{"type": "text", "text": text}]}


def _visible_to_app_and_model(tool: dict) -> bool:
    ui = (tool.get("_meta") or {}).get("ui") or {}
    return {"app", "model"}.issubset(ui.get("visibility") or ["app", "model"])


async def _connector(ws, connector: str, method: str, params: dict) -> dict:
    catalog = await _rpc(ws, "mcp.list", {"filter": "local"})
    allowed = any(
        row.get("name") == connector
        and (row.get("connection_state") == "connected" or row.get("connected") is True)
        for row in catalog.get("items", [])
    )
    if not allowed:
        raise ValueError("Enterprise connector is disconnected or unavailable")
    reply = await _rpc(ws, "mcp_app.list_tools", {"server": connector})
    tools = [tool for tool in reply.get("tools", []) if _visible_to_app_and_model(tool)]
    if method == "tools/list":
        return {"tools": tools}
    if not any(tool.get("name") == params.get("name") for tool in tools):
        raise ValueError("Connector tool unavailable")
    return await _rpc(
        ws,
        "mcp_app.call_tool",
        {
            "server": connector,
            "tool": params.get("name"),
            "arguments": params.get("arguments") or {},
        },
    )


def websocket_url(upstream: str, query: dict, path: str = "") -> str:
    address = urlsplit(upstream)
    scheme = {"http": "ws", "https": "wss"}.get(address.scheme, address.scheme)
    prefix = address.path.rstrip("/")
    route = f"{prefix}/ws/{path}" if path else f"{prefix}/ws"
    return address._replace(scheme=scheme, path=route, query=urlencode(query), fragment="").geturl()


async def dispatch(
    request: Request,
    context: dict,
    upstream: str,
    connector: str | None = None,
    *,
    authorization: str | None = None,
):
    try:
        body = await request.json()
    except ValueError as exc:
        raise HTTPException(400, "Invalid MCP request") from exc
    if not isinstance(body, dict) or body.get("jsonrpc") != "2.0":
        raise HTTPException(400, "Invalid MCP request")
    if "id" not in body:
        return Response(status_code=202)
    reply = {"jsonrpc": "2.0", "id": body["id"]}
    method, params = body.get("method"), body.get("params") or {}
    if method == "initialize":
        return {
            **reply,
            "result": {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": connector or "enterprise-skills", "version": "1.0"},
            },
        }
    if method == "ping":
        return {**reply, "result": {}}
    if method not in ("tools/list", "tools/call"):
        return {**reply, "error": {"code": -32601, "message": "Unsupported MCP method"}}
    if not isinstance(params, dict):
        return {**reply, "error": {"code": -32602, "message": "Invalid MCP parameters"}}
    headers = {
        "X-Group-Id": context["group_id"],
        "X-Bot-Id": context["bot_id"],
        "X-User-Id": context["user_id"],
    }
    if authorization:
        headers["Authorization"] = authorization
    try:
        scope = {key: context[key] for key in ("group_id", "bot_id", "user_id")}
        url = websocket_url(upstream, scope)
        async with websockets.connect(
            url, origin=upstream, additional_headers=headers, open_timeout=8
        ) as ws:
            if connector is None:
                result = await _skills(ws, method, params)
            else:
                result = await _connector(ws, connector, method, params)
    except (ValueError, TypeError, KeyError, OSError, websockets.WebSocketException):
        return {
            **reply,
            "error": {"code": -32000, "message": "Enterprise capability unavailable or denied"},
        }
    return {**reply, "result": result}
