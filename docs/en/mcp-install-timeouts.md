# Connector installation timeouts

`mcp.install` allows 120 seconds for package download and installation, followed by 30 seconds for automatic connection. HTTP and WebSocket handlers use the same implementation.

A package-stage timeout returns `ok=false`, `type=install_failed`, and `code=MCP_INTERNAL`. Underlying file operations may already have started. Check `mcp.show` before retrying.

If the package is installed but connection times out, the response retains `ok=true`, `type=installed`, and `item`, with `connect.type=connect_failed`. The package remains installed. Use `mcp.connect` to retry connection separately and display its failure reason rather than reporting a package installation failure.

Request cancellation and connection timeout request cancellation of the connection flow. An existing CLI installation subprocess may continue until its own timeout. Its worker retains a per-attempt cancellation marker, so starting a retry cannot cause the old attempt to proceed to authentication after installation finishes.

Normal connection results remain `connected`, `auth_required`, or `credentials_required`.
