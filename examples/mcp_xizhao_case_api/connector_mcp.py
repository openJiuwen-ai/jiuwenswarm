#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""xizhao-case-api MCP stdio server（纯 Python 标准库）。

把犀照 8766 连接器（connector.py，9 个标准动作 + 通用 request）暴露为 MCP 工具，
供 openJiuwen Agent / WorkSwarm / 其它 MCP 宿主通过 JSON-RPC over stdio 调用。
环境变量：XIZHAO_BASE（默认 http://127.0.0.1:8766）、XIZHAO_SYNC_TOKEN、可选 XIZHAO_USER/XIZHAO_PASSWORD 自动登录。
"""
import os
import sys
import json

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
from connector import XizhaoCaseConnector  # noqa: E402

TOOLS = [
    {"name": "health", "description": "犀照后端健康检查（GET /ping）",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "login", "description": "登录犀照获取 X-Auth-Token（POST /auth/login）",
     "inputSchema": {"type": "object", "properties": {"username": {"type": "string"}, "password": {"type": "string"}}, "required": ["username", "password"]}},
    {"name": "list_cases", "description": "列出最近案件（GET /cases?limit=）",
     "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer", "default": 20}}}},
    {"name": "case_overview", "description": "获取案件总览（证据/文书/期限/时间线/图谱等）",
     "inputSchema": {"type": "object", "properties": {"case_id": {"type": "string"}}, "required": ["case_id"]}},
    {"name": "agent_chat", "description": "与犀照智能助手对话（DeepSeek 工具调用）",
     "inputSchema": {"type": "object", "properties": {"message": {"type": "string"}, "case_id": {"type": "string"}, "session_id": {"type": "string"}}, "required": ["message"]}},
    {"name": "agent_run", "description": "运行指定业务 Agent（受立案/证据/期限/文书等）",
     "inputSchema": {"type": "object", "properties": {"agent_code": {"type": "string"}, "case_id": {"type": "string"}, "input_text": {"type": "string"}}, "required": ["agent_code", "case_id", "input_text"]}},
    {"name": "reflect", "description": "AI 深度复核（多轮反思）",
     "inputSchema": {"type": "object", "properties": {"case_id": {"type": "string"}, "question": {"type": "string"}, "rounds": {"type": "integer", "default": 1}}, "required": ["case_id", "question"]}},
    {"name": "add_todo", "description": "新增办案待办（同步闻简端）",
     "inputSchema": {"type": "object", "properties": {"case_id": {"type": "string"}, "title": {"type": "string"}, "priority": {"type": "string", "default": "normal"}}, "required": ["case_id", "title"]}},
    {"name": "usage", "description": "查询案件 AI 用量",
     "inputSchema": {"type": "object", "properties": {"case_id": {"type": "string"}}, "required": ["case_id"]}},
    {"name": "request", "description": "通用 REST 请求兜底（method/path/params/body）",
     "inputSchema": {"type": "object", "properties": {"method": {"type": "string", "default": "GET"}, "path": {"type": "string"}, "params": {"type": "object"}, "body": {"type": "object"}}, "required": ["path"]}},
]


def main():
    # 强制 UTF-8 标准输入/输出：MCP 客户端按 UTF-8 严格解码，Windows 管道默认可能是 GBK
    try:
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stdin.reconfigure(encoding='utf-8')
    except Exception:
        pass
    conn = XizhaoCaseConnector(
        os.environ.get('XIZHAO_BASE', 'http://127.0.0.1:8766'),
        sync_token=os.environ.get('XIZHAO_SYNC_TOKEN', ''),
        auth_token=os.environ.get('XIZHAO_AUTH_TOKEN', ''),
    )
    u = os.environ.get('XIZHAO_USER', '')
    p = os.environ.get('XIZHAO_PASSWORD', '')
    if u and p:
        try:
            conn.login(u, p)
        except Exception as e:  # 自动登录失败不阻断服务，后续工具调用会返回具体错误
            sys.stderr.write("xizhao-case-api: auto login failed: %s\n" % e)

    def out(obj):
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + '\n')
        sys.stdout.flush()

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception:
            continue
        if not isinstance(req, dict):
            continue
        mid = req.get('id')
        method = str(req.get('method') or '')
        if method == 'initialize':
            out({'jsonrpc': '2.0', 'id': mid, 'result': {
                'protocolVersion': '2024-11-05', 'capabilities': {'tools': {}},
                'serverInfo': {'name': 'xizhao-case-api', 'version': '1.0.0'}}})
        elif method.startswith('notifications/'):
            continue
        elif method == 'ping':
            out({'jsonrpc': '2.0', 'id': mid, 'result': {}})
        elif method == 'tools/list':
            out({'jsonrpc': '2.0', 'id': mid, 'result': {'tools': TOOLS}})
        elif method == 'tools/call':
            pr = req.get('params') if isinstance(req.get('params'), dict) else {}
            name = str(pr.get('name') or '')
            raw_args = pr.get('arguments')
            args = raw_args if isinstance(raw_args, dict) else {}
            try:
                if name == 'request':
                    res = conn.request(args.get('method', 'GET'), args.get('path', '/ping'),
                                       params=args.get('params'), body=args.get('body'))
                else:
                    res = conn.invoke(name, **args)
                txt = res if isinstance(res, str) else json.dumps(res, ensure_ascii=False)
                out({'jsonrpc': '2.0', 'id': mid, 'result': {'content': [{'type': 'text', 'text': txt}]}})
            except Exception as e:
                out({'jsonrpc': '2.0', 'id': mid, 'result': {
                    'content': [{'type': 'text', 'text': '错误：' + str(e)}], 'isError': True}})
        elif mid is not None:
            out({'jsonrpc': '2.0', 'id': mid, 'error': {'code': -32601, 'message': 'method not found'}})


if __name__ == '__main__':
    main()
