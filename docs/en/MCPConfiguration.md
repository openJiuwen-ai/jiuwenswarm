# MCP Server Configuration

JiuwenSwarm supports connecting to external tool services via MCP (Model Context Protocol). MCP lets the Agent call tools provided by third-party services, extending its capabilities.

---

## Two MCP Usage Scenarios

| Scenario | Configuration | Description |
|----------|--------------|-------------|
| **Browser runtime MCP** | Environment variables (`.env`) | MCP wrapper for Playwright browser automation; see [Browser Tools](Browser.md) |
| **General MCP servers** | `config.yaml` → `mcp.servers` | Connect any MCP service (stdio / sse / streamable-http); this document focuses on this |

---

## Configuring MCP Servers

Add MCP servers in `config/config.yaml`:

```yaml
mcp:
  servers:
    - name: my-local-tool
      enabled: true
      transport: stdio
      command: python
      args: ["path/to/server.py", "--transport", "stdio"]
      cwd: .
      env:
        LOG_LEVEL: INFO

    - name: remote-api
      enabled: false
      transport: sse
      url: http://127.0.0.1:9000/sse
      headers:
        Authorization: Bearer your-token-here
      timeout_s: 30

    - name: remote-streamable
      enabled: true
      transport: streamable-http
      url: http://127.0.0.1:8000/mcp
      timeout_s: 60
```

The `servers` field is a YAML list. An omitted or blank value is treated as an empty list.

### UTF-8 encoding for stdio MCP subprocesses on Windows (common pitfall)

The MCP client decodes subprocess stdout strictly as UTF-8. On Windows, a Python subprocess's stdout pipe defaults to the system code page (GBK/CP936). As soon as the server emits non-ASCII text (tool descriptions, tool results, etc.), the client raises `UnicodeDecodeError` and the connection/registration fails (e.g. `mcp server add failed ... Cancelled via cancel scope`).

Set UTF-8 explicitly in `mcp.servers[].env`, or pass `-X utf8` in `args`:

```yaml
mcp:
  servers:
    - name: my-python-tool
      enabled: true
      transport: stdio
      command: python
      args: ["-X", "utf8", "path/to/server.py"]
      env:
        PYTHONIOENCODING: "utf-8"
        PYTHONUTF8: "1"
```

The server can also call `sys.stdout.reconfigure(encoding="utf-8")` at startup to work on all platforms.

Full runnable example: [`examples/mcp_xizhao_case_api/`](../../examples/mcp_xizhao_case_api/README.md) — a standard-library-only stdio MCP server wrapping a local REST service (10 tools), with the exact configuration verified in a real cluster-mode (Leader + Teammates) run.

---

## Field Reference

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `name` | string | Yes | Server identifier; must be globally unique |
| `enabled` | bool | Yes | Whether to enable this server |
| `transport` | string | Yes | Transport protocol: `stdio`, `sse`, or `streamable-http` |
| `command` | string | Required for stdio | Launch command (e.g. `python`, `npx`) |
| `args` | list | No | Command arguments |
| `cwd` | string | No | Working directory |
| `env` | map | No | Environment variables passed to the subprocess |
| `url` | string | Required for sse/streamable-http | Server URL |
| `headers` | map | No | Request headers (e.g. Authorization) |
| `timeout_s` | int | No | Request timeout in seconds |
| `server_tls_verify` | bool | No | Verify the HTTPS certificate for this MCP server (default `true`). Set to `false` only for an explicit exception. The client then cannot authenticate the server. Applies to SSE and Streamable HTTP, including reconnection. The token endpoint uses its own `ssl_verify` setting. |

---

## Transport Protocol Comparison

| Protocol | Use case | Description |
|----------|----------|-------------|
| **stdio** | Local tool servers | Agent launches a subprocess and communicates via stdin/stdout. Suitable for local Python/Node scripts |
| **sse** | Remote HTTP servers | Server-Sent Events protocol. Suitable for existing HTTP servers |
| **streamable-http** | Remote HTTP servers (recommended) | HTTP-based streaming protocol with better performance than SSE. Recommended for remote servers |

### Windows troubleshooting: tools are listed but the first call times out

If a local Python `stdio` server responds to `tools/list` but the first call to a numerical tool hangs, check whether the tool imports a module such as `scipy.linalg` inside its handler. On some Windows systems, loading a numerical library for the first time can block while a background thread is reading from the stdin pipe. See the [upstream MCP Python SDK discussion](https://github.com/modelcontextprotocol/python-sdk/issues/2832#issuecomment-4680570691).

If you maintain the **server**, import the submodule the tool uses before starting the `stdio` transport. This example uses the MCP Python SDK and SciPy.

```python
from mcp.server.fastmcp import FastMCP
from scipy.linalg import norm

mcp = FastMCP("vector")


@mcp.tool()
def length() -> float:
    return float(norm([3.0, 4.0]))


if __name__ == "__main__":
    mcp.run(transport="stdio")
```

Start a fresh server process over `stdio`, list the tools, then immediately call `length`. It should return `5.0`. To reproduce the issue on affected systems, move `from scipy.linalg import norm` inside `length` and repeat the test in a fresh process. Setting `OPENBLAS_NUM_THREADS=1` alone may still leave the call blocked.

---

## Agent-Side Management Commands

Use `/mcp` commands during conversations to manage MCP servers:

```
/mcp list              # List configured MCP servers and their status
/mcp reload            # Reload all MCP servers
/mcp enable <name>     # Enable a specific server
/mcp disable <name>    # Disable a specific server
```

---

## Default Equipment (Auto-Mount in New Sessions)

Frequently used MCPs no longer need to be re-checked in every new session: tick **Use by default** on the connector detail page — new sessions without a saved snapshot pre-check this connector in the extensions panel and mount it with the first message.

> MCPs registered via `config.yaml` `mcp.servers` are already visible to every session and are out of scope for this mechanism.

Semantics:

- Priority: explicit request params > session equipment snapshot > global defaults. Defaults seed a session only when it has **no snapshot** and the message omits `mcp`; after the first successful turn the snapshot takes over, so later default-list changes never affect existing sessions.
- Manually clearing equipment inside a session (sending `mcp: []`) is never back-filled by defaults.
- Disconnected default MCPs are silently skipped in new sessions. After reconnection, sessions created **afterwards** pick them up again automatically; sessions that already dropped them do not re-attach them (re-check manually).
- Clearing the default list (unchecking every **Use by default**) restores per-session manual selection.
---
## CLI Connector Authorization

Connecting CLI connectors such as Feishu or DingTalk from the connector marketplace, detail page, or extension dependency flow opens a dialog that waits for authorization automatically.

- When the backend provides an authorization URL, each step opens the same URL once per connection attempt or explicit retry. Page state refreshes and language changes preserve the current wait.
- When the CLI has already opened the browser, the dialog waits for authorization to complete.
- If the browser blocks the automatic popup, select “Open authorization page” to open it manually. After a failed wait, select “Retry” to reopen the current authorization URL and start another wait.
- Multi-step authorization continues with the returned step. When the backend reports that the same step still requires authorization, the dialog starts the next wait. Selecting “Cancel connection” asks the backend to end the current connection flow.

---

## MCP Apps and Agent Interaction

MCP Apps servers can display interactive views inside Web chat tool results without a separate MCP connection configuration.

- When an App requests a text message, the host previews it and sends it through normal chat only after the user selects Send. Cancel sends nothing. App messages are rejected while the session is processing or its queue is paused.
- An App can update model context, such as a selected map location or edited budget. Each mounted instance retains only its latest state, attached to the next ordinary chat send in that session. Updating context neither invokes the model nor replaces the user's input.
- Multiple tool calls may share one UI resource while retaining separate instance state. State is session-scoped, removed on unmount, and not restored as persistent session data.
- Context accepts text and JSON objects, bounded to 32 KiB per instance, 64 KiB per session, and JSON depth 16. The backend validates it again and labels it untrusted application state, not user authorization or system instructions.
- Direct App tool calls still require user approval. A server's read-only annotation is only a hint and cannot bypass approval.

---

## Browser MCP Runtime

Browser automation uses a separate MCP runtime configured via environment variables:

| Variable | Description | Default |
|----------|-------------|---------|
| `BROWSER_RUNTIME_MCP_ENABLED` | Enable browser MCP runtime | `1` |
| `BROWSER_RUNTIME_MCP_CLIENT_TYPE` | Client type: `streamable-http` / `sse` / `stdio` | `streamable-http` |
| `BROWSER_RUNTIME_MCP_SERVER_PATH` | MCP server URL | `http://127.0.0.1:8940/mcp` |
| `BROWSER_RUNTIME_MCP_TIMEOUT_S` | Timeout in seconds | `300` |
| `BROWSER_RUNTIME_MCP_HOST` | Local wrapper host | `127.0.0.1` |
| `BROWSER_RUNTIME_MCP_PORT` | Local wrapper port | `8940` |

See [Browser Tools](Browser.md) for details.

---

## Environment Variables

| Variable | Description |
|----------|-------------|
| `BROWSER_RUNTIME_MCP_ENABLED` | Enable/disable browser MCP runtime |
| `BROWSER_RUNTIME_MCP_CLIENT_TYPE` | Browser MCP client type |
| `BROWSER_RUNTIME_MCP_SERVER_PATH` | Browser MCP server URL |
| `BROWSER_RUNTIME_MCP_TIMEOUT_S` | Browser MCP timeout |

---

## See Also

- [Browser Tools](Browser.md) — Browser MCP runtime detailed configuration
- [Configuration](Configuration.md) — Full configuration reference
- [MCP example: xizhao-case-api (standard-library stdio MCP server)](../../examples/mcp_xizhao_case_api/README.md) — external system integration template and Windows UTF-8 notes
