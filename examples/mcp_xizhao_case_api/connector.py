# -*- coding: utf-8 -*-
"""xizhao-case-api —— openJiuwen 标准连接器（Connector）参考实现。

作用：把犀照刑侦办案中枢本机 8766 主 API 的标准化为统一 JSON 接口，
供任意 openJiuwen Agent / WorkSwarm / JiuwenSwarm 复用；也可作为
“任意本地 REST 业务系统 → openJiuwen Connector”的模板改造。

依赖：仅 Python >= 3.9 标准库（urllib / json / argparse）。
鉴权：X-Sync-Token（局域网共享令牌）+ X-Auth-Token（登录后令牌，自动缓存）。

用法（CLI）：
  python connector.py --base http://127.0.0.1:8766 --token <X-Sync-Token> \
      --user admin --password <pwd> --action cases --limit 5
  python connector.py --base http://127.0.0.1:8766 --token <X-Sync-Token> \
      --action overview --case A2026-00001
  python connector.py --self-test        # 离线 mock 自测（不依赖真实服务）

用法（Python）：
  from connector import XizhaoCaseConnector
  c = XizhaoCaseConnector("http://127.0.0.1:8766", sync_token="<token>")
  c.login("admin", "<password>")
  print(c.list_cases(limit=5))
  print(c.case_overview("A2026-00001"))
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Optional

DEFAULT_BASE = "http://127.0.0.1:8766"


class ConnectorError(RuntimeError):
    """连接器调用失败（网络错误 / HTTP 错误 / 鉴权失败）。"""


class XizhaoCaseConnector:
    """犀照刑侦办案 API 连接器。"""

    def __init__(self, base_url: str = DEFAULT_BASE, sync_token: Optional[str] = None,
                 auth_token: Optional[str] = None, timeout: float = 30.0):
        self.base_url = (base_url or DEFAULT_BASE).rstrip("/")
        self.sync_token = sync_token if sync_token is not None else os.environ.get("XIZHAO_SYNC_TOKEN", "")
        self.auth_token = auth_token if auth_token is not None else os.environ.get("XIZHAO_AUTH_TOKEN", "")
        self.timeout = float(timeout)

    # ---------------- 基础 HTTP ----------------
    def _headers(self, with_auth: bool = True) -> Dict[str, str]:
        h = {"Content-Type": "application/json", "Accept": "application/json"}
        if with_auth and self.sync_token:
            h["X-Sync-Token"] = self.sync_token
        if with_auth and self.auth_token:
            h["X-Auth-Token"] = self.auth_token
            h["Authorization"] = "Bearer " + self.auth_token
        return h

    def request(self, method: str, path: str, params: Optional[dict] = None,
                body: Optional[dict] = None, with_auth: bool = True) -> Any:
        """通用 REST 调用：任意 犀照/兼容 REST 路径均可通过此方法访问。"""
        url = self.base_url + path
        if params:
            clean = {k: v for k, v in params.items() if v is not None}
            if clean:
                url += "?" + urllib.parse.urlencode(clean)
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, method=method.upper(),
                                     headers=self._headers(with_auth))
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                raw = r.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="replace") if hasattr(e, "read") else ""
            raise ConnectorError(f"HTTP {e.code} {method} {path}: {raw[:300]}") from e
        except urllib.error.URLError as e:
            raise ConnectorError(f"无法连接服务 {url}: {e.reason}") from e
        except TimeoutError as e:
            raise ConnectorError(f"请求超时 {method.upper()} {path}（{self.timeout:g}s）") from e
        except OSError as e:
            raise ConnectorError(f"请求失败 {method.upper()} {path}: {e}") from e
        except http.client.HTTPException as e:
            raise ConnectorError(f"HTTP 协议错误 {method.upper()} {path}: {e}") from e
        if not raw.strip():
            return {}
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return {"raw": raw}

    # ---------------- 标准动作 ----------------
    def health(self) -> Any:
        """GET /ping —— 健康检查（无需鉴权）。"""
        return self.request("GET", "/ping", with_auth=False)

    def login(self, username: str, password: str) -> str:
        """POST /auth/login —— 登录并缓存 X-Auth-Token。"""
        # 犀照 /auth/login 同样要求 X-Sync-Token（此时尚无 auth_token，with_auth=True 只会附带同步令牌）
        r = self.request("POST", "/auth/login",
                         body={"username": username, "password": password})
        tok = ""
        if isinstance(r, dict):
            for k in ("token", "auth_token", "X-Auth-Token", "access_token"):
                if r.get(k):
                    tok = str(r[k])
                    break
            if not tok and isinstance(r.get("data"), dict):
                for k in ("token", "auth_token", "access_token"):
                    if r["data"].get(k):
                        tok = str(r["data"][k])
                        break
        if tok:
            self.auth_token = tok
        return tok

    def list_cases(self, limit: int = 20) -> Any:
        return self.request("GET", "/cases", params={"limit": limit})

    def case_overview(self, case_id: str) -> Any:
        return self.request("GET", "/case/overview", params={"case_id": case_id})

    def agent_chat(self, message: str, case_id: Optional[str] = None,
                   session_id: Optional[str] = None) -> Any:
        # 犀照 /agent/chat 主字段为 text（message 为兼容别名）
        return self.request("POST", "/agent/chat",
                            body={"text": message, "message": message, "case_id": case_id,
                                  "session_id": session_id, "channel": "openjiuwen-connector"})

    def agent_run(self, agent_code: str, case_id: str, input_text: str) -> Any:
        # 犀照 /agent/run 接收 agents[] + reason/trigger（同时保留 agent_code/input 兼容字段）
        return self.request("POST", "/agent/run",
                            body={"case_id": case_id, "agents": [agent_code], "reason": input_text,
                                  "trigger": "openjiuwen-connector", "agent_code": agent_code, "input": input_text})

    def reflect(self, case_id: str, question: str, rounds: int = 1) -> Any:
        return self.request("POST", "/agent/reflect",
                            body={"case_id": case_id, "question": question, "rounds": rounds})

    def add_todo(self, case_id: str, title: str, priority: str = "normal") -> Any:
        pv = {"low": 1, "normal": 2, "high": 3}.get(str(priority).lower(), priority)
        return self.request("POST", "/agent/todos",
                            body={"case_id": case_id, "title": title, "priority": pv})

    def usage(self, case_id: str) -> Any:
        return self.request("GET", "/agent/usage", params={"case_id": case_id})

    # ---------------- 连接器自描述 ----------------
    @staticmethod
    def action_names() -> list:
        return ["health", "login", "list_cases", "case_overview", "agent_chat",
                "agent_run", "reflect", "add_todo", "usage", "request"]

    def invoke(self, action: str, **kwargs) -> Any:
        """按动作名统一分发（便于 openJiuwen 连接器运行时/Agent 调度器调用）。"""
        if action not in self.action_names():
            raise ConnectorError(f"未知动作: {action}（可用: {', '.join(self.action_names())}）")
        fn = getattr(self, action)
        return fn(**kwargs)


# ---------------- 离线 mock 自测 ----------------
def _self_test() -> int:
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    state = {"token_ok": False, "last_path": ""}

    class MockHandler(BaseHTTPRequestHandler):
        def log_message(self, *a):  # noqa: D401
            return

        def _send(self, obj, code=200):
            data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n).decode("utf-8") if n else "{}"
            return json.loads(raw)

        def do_GET(self):  # noqa: N802
            state["last_path"] = self.path
            if self.path.startswith("/ping"):
                return self._send({"ok": True, "service": "xizhao"})
            if self.headers.get("X-Sync-Token") != "sync-test-token":
                return self._send({"error": "bad sync token"}, 403)
            if not state["token_ok"] or self.headers.get("X-Auth-Token") != "mock-auth-token":
                return self._send({"error": "unauthorized"}, 401)
            if self.path.startswith("/cases"):
                return self._send({"ok": True, "items": [{"case_id": "A2026-00001", "title": "模拟案件"}]})
            if self.path.startswith("/case/overview"):
                return self._send({"ok": True, "case_id": "A2026-00001", "counts": {"evidence": 3}})
            if self.path.startswith("/agent/usage"):
                return self._send({"ok": True, "usage": {"runs": 1}})
            return self._send({"error": "not found"}, 404)

        def do_POST(self):  # noqa: N802
            state["last_path"] = self.path
            body = self._body()
            if self.path.startswith("/auth/login"):
                if body.get("username") == "admin" and body.get("password") == "Admin@123456":
                    state["token_ok"] = True
                    return self._send({"ok": True, "token": "mock-auth-token"})
                return self._send({"ok": False, "error": "bad credentials"}, 401)
            if self.headers.get("X-Sync-Token") != "sync-test-token":
                return self._send({"error": "bad sync token"}, 403)
            if not state["token_ok"] or self.headers.get("X-Auth-Token") != "mock-auth-token":
                return self._send({"error": "unauthorized"}, 401)
            if self.path.startswith("/agent/chat"):
                return self._send({"ok": True, "reply": "已收到：" + str(body.get("message", ""))[:20]})
            if self.path.startswith("/agent/run"):
                return self._send({"ok": True, "agent": body.get("agent_code")})
            if self.path.startswith("/agent/reflect"):
                return self._send({"ok": True, "rounds": body.get("rounds", 1)})
            if self.path.startswith("/agent/todos"):
                return self._send({"ok": True, "todo": body.get("title")})
            return self._send({"error": "not found"}, 404)

    srv = HTTPServer(("127.0.0.1", 0), MockHandler)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    passed = 0

    def check(cond, msg):
        nonlocal passed
        if not cond:
            raise AssertionError("FAIL: " + msg)
        passed += 1

    try:
        c = XizhaoCaseConnector(f"http://127.0.0.1:{port}", sync_token="sync-test-token", timeout=5)
        check(c.health().get("ok") is True, "health")
        # 未登录访问业务接口应被拒（401 -> ConnectorError）
        try:
            c.list_cases()
            check(False, "unauthenticated list_cases 应失败")
        except ConnectorError as e:
            check("401" in str(e), "未登录应返回 401")
        tok = c.login("admin", "Admin@123456")
        check(tok == "mock-auth-token" and c.auth_token == "mock-auth-token", "login 缓存令牌")
        r = c.list_cases(limit=5)
        check(r.get("items", [{}])[0].get("case_id") == "A2026-00001", "list_cases")
        check("/cases?limit=5" in state["last_path"], "list_cases query")
        r = c.case_overview("A2026-00001")
        check(r.get("counts", {}).get("evidence") == 3, "case_overview")
        r = c.agent_chat("你好", case_id="A2026-00001")
        check("已收到" in r.get("reply", ""), "agent_chat")
        r = c.agent_run("evidence_review", "A2026-00001", "审查证据")
        check(r.get("agent") == "evidence_review", "agent_run")
        r = c.reflect("A2026-00001", "程序是否合法", rounds=2)
        check(r.get("rounds") == 2, "reflect")
        r = c.add_todo("A2026-00001", "补查转账记录", priority="high")
        check(r.get("todo") == "补查转账记录", "add_todo")
        r = c.usage("A2026-00001")
        check(r.get("usage", {}).get("runs") == 1, "usage")
        check(c.invoke("case_overview", case_id="A2026-00001").get("ok") is True, "invoke 分发")
        check(len(c.action_names()) == 10, "动作数量")
        bad = XizhaoCaseConnector(f"http://127.0.0.1:{port}", sync_token="wrong", timeout=5)
        try:
            bad.login("admin", "bad-password")
            check(False, "错误口令应失败")
        except ConnectorError as e:
            check("401" in str(e), "错误口令 401")
    finally:
        srv.shutdown()
        srv.server_close()
    print(f"OK {passed} assertions passed")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="犀照刑侦办案 API 连接器（openJiuwen Connector）")
    ap.add_argument("--base", default=os.environ.get("XIZHAO_BASE") or os.environ.get("XIZHAO_BASE_URL") or DEFAULT_BASE)
    ap.add_argument("--token", default=os.environ.get("XIZHAO_SYNC_TOKEN", ""))
    ap.add_argument("--user", default="")
    ap.add_argument("--password", default="")
    ap.add_argument("--action", default="health", choices=XizhaoCaseConnector.action_names())
    ap.add_argument("--case", default="A2026-00001")
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--message", default="查看案件总览")
    ap.add_argument("--agent-code", default="evidence_review")
    ap.add_argument("--input", default="")
    ap.add_argument("--question", default="程序是否合法")
    ap.add_argument("--rounds", type=int, default=1)
    ap.add_argument("--title", default="")
    ap.add_argument("--priority", default="normal")
    ap.add_argument("--method", default="GET")
    ap.add_argument("--path", default="/ping")
    ap.add_argument("--params-json", default="", help="request 动作：查询参数 JSON 对象")
    ap.add_argument("--body-json", default="", help="request 动作：请求体 JSON 对象")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args(argv)
    if a.self_test:
        return _self_test()
    c = XizhaoCaseConnector(a.base, sync_token=a.token)
    try:
        if a.user:
            tok = c.login(a.user, a.password)
            if not tok:
                print(json.dumps({"ok": False, "error": "登录未返回令牌"}, ensure_ascii=False))
                return 2
        if a.action == "login":
            out = {"token": c.login(a.user, a.password)}
        elif a.action == "list_cases":
            out = c.list_cases(limit=a.limit)
        elif a.action == "case_overview":
            out = c.case_overview(a.case)
        elif a.action == "agent_chat":
            out = c.agent_chat(a.message, case_id=a.case)
        elif a.action == "agent_run":
            out = c.agent_run(a.agent_code, a.case, a.input or a.message)
        elif a.action == "reflect":
            out = c.reflect(a.case, a.question, rounds=a.rounds)
        elif a.action == "add_todo":
            out = c.add_todo(a.case, a.title or a.message, priority=a.priority)
        elif a.action == "usage":
            out = c.usage(a.case)
        elif a.action == "request":
            params = json.loads(a.params_json) if a.params_json else None
            body = json.loads(a.body_json) if a.body_json else None
            out = c.request(a.method, a.path, params=params, body=body)
        else:
            out = c.health()
        print(json.dumps(out, ensure_ascii=False, indent=2)[:4000])
        return 0
    except ConnectorError as e:
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
