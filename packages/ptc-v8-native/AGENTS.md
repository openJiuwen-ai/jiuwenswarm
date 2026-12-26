# packages/ptc-v8-native/AGENTS.md

Module-local instructions for the in-process `jiuwenswarm_ptc_v8` PyO3 + `rusty_v8` extension.

## Hard Rules

1. **GIL-Free V8 Execution Discipline (INV-06)**:
   - V8 callbacks (`tool_invoke_callback`, `console_callback`, `yield_control_callback`) MUST NEVER acquire the Python GIL or call any Python C API.
   - The dedicated per-run V8 thread must hold NO GIL while compiling/evaluating JS, running `perform_microtask_checkpoint()`, or blocking on `mpsc::Receiver<HostCommand>::recv()`.
   - Only briefly attach the GIL (`Python::with_gil`) AFTER microtask checkpoints return to enqueue callbacks via `loop.call_soon_threadsafe(...)`.
   - `deliver_tool_result()`, `terminate()`, and `close()` must release the GIL (`py.allow_threads`) around channel sends, `IsolateHandle::terminate_execution()`, and `JoinHandle::join()`.

2. **Host-Process Memory Defenses (Never Remove)**:
   - Always configure `CreateParams::heap_limits(0, memory_limit_bytes)` AND `add_near_heap_limit_callback` (granting headroom + calling `isolate_handle.terminate_execution()`) so JS heap exhaustion converts to `MemoryLimitError` instead of triggering `V8::FatalProcessOutOfMemory` and aborting `agent_server`.
   - Always attach `BoundedArrayBufferAllocator` so `ArrayBuffer` / `TypedArray` allocations cannot bypass the memory limit.

3. **Stable ABI & Local Build**:
   - Keep `pyo3` pinned with `features = ["extension-module", "abi3-py311"]` and `v8 = "=152.2.0"`.
   - Do not commit `target/`, `.cache/`, or compiled `.pyd`/`.so`/`.dll` artifacts.
