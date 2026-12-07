# jiuwenswarm/agents/harness/ptc/AGENTS.md

Module-local instructions for the PTC (Programmatic Tool Calling) harness package.

## Non-Negotiable Invariants

1. **INV-01 Strict Lazy Loading**:
   - NEVER import `jiuwenswarm_ptc_v8` at module top level in `ptc/__init__.py`, `config.py`, `rail.py`, `manager.py`, or `tools.py`.
   - `jiuwenswarm_ptc_v8` may ONLY be imported inside `InProcessV8Runtime._ensure_native_module()` on the first real `run_code` execution.
   - Non-PTC sessions (`Single Agent`, `Team`) and `harmony` minimal installs must experience zero V8 initialization and zero V8 threads.

2. **INV-02 Per-Run Isolated V8 Isolate**:
   - At most 1 active `ScriptRunHandler` (and 1 active `v8::OwnedIsolate`) per `session_id`.
   - Never reuse a `v8::OwnedIsolate` across `Script Run`s; always close and join the V8 thread in `finally`.

3. **INV-03 Permission Boundary & Fail-Closed Guard**:
   - In P0, non-`full_access` requests must be rejected with `PTC_REQUIRES_FULL_ACCESS`; any unexpected `ASK`/`ToolInterruptException` inside a sub-call must fail closed as `ToolCallError(APPROVAL_REQUIRED_UNSUPPORTED)` and NEVER replay the outer script.
   - Class A outer tools (`run_code`, `wait_code`, `ask_user`, `send_file_to_user`, `ClientTool`, subagent delegation family, multimodal family) are forbidden inside `tools.*` and `tools.tool_call`.

4. **INV-05 Dual-Channel History Isolation**:
   - Inner `chat.ptc_activity` chunks are persisted for UI replay only and MUST stay excluded from LLM message views and cold recovery (`_NON_MESSAGES` / `_build_context_messages_from_history`).
   - Oversized outer output (> `ptc.max_output_bytes`, default 24 KB) must spill to `<sessions_dir>/<session_id>/ptc_outputs/<run_id>.log` via `get_agent_sessions_dir()`.

5. **Deep-Module Seam**:
   - Keep `PTCScriptRunManager` / `ScriptRunHandler` depending solely on `PTCScriptRuntime` and `PTCExecutionSession` protocols (`runtime/base.py`) so future deployments can swap to `SubprocessScriptRuntime` or `PyO3 + rquickjs` without touching upper layers.
