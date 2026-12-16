# Custom method example

This AgentServer package contains both a caller and three custom method implementations. After installation, send these commands through a supported native session:

```text
/request_method_demo example.sum {"values":[2,3]}
/request_method_demo example.echo {"text":"hello"}
/request_method_demo example.session {"session_id":"does-not-rebind-the-session"}
/request_method_demo example.missing
```

The results are `{"value":{"total":5}}`, the supplied JSON, the actual host-bound session ID together with the supplied arguments, and a METHOD_NOT_FOUND error. sum accepts an object with a values array of at most 100 numbers; an empty array sums to zero. echo and session accept any valid JSON, with omitted arguments represented as null.

Flow: the native command supplies SessionContext → this package's server.run_command USER Handler → `await ops.request.method(method, args)` → a separate request.method event → this package's exact method matcher → a value/error envelope → Ops unwraps the result → the command returns JSON text. Unhandled methods reach the default CORE, which returns an explicit miss. The package does not call ui.render.

The host supplies session context. An argument named session_id is ordinary business data and cannot change the binding. Production Ops require a live package Handler invocation; a helper may receive its current Ops, but must not retain and reuse them after the Handler finishes.

Input and output validation uses the event data contract without a separate private invocation frame. USER handlers may rewrite valid method/args values; the current chain keeps the handlers matched at entry. Call `await ops.request.method(...)` again to invoke another method's implementation.

The command Handler parses a name and JSON; example.sum validates and adds numbers, example.echo returns its input, and example.session returns the bound session ID and arguments. Put manifest.json, extension.py, README.md and README_EN.md at the ZIP root and install through existing system-plugin management. Repository tests package and install this ZIP; no model or network service is required.
