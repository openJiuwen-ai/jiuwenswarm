// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

//! PyO3 `NativeV8Session` and `NativeExecutionOutcome` bindings.
//!
//! Enforces the GIL-free boundary discipline:
//! - V8 callbacks never touch Python or acquire the GIL.
//! - After each microtask checkpoint, the V8 thread briefly acquires the GIL to
//!   schedule callbacks onto Python's running `asyncio` loop via
//!   `loop.call_soon_threadsafe(...)`, then immediately releases the GIL.
//! - `deliver_tool_result()` and `terminate()` are pure non-blocking in-memory
//!   channel / atomic operations.

use std::collections::HashMap;
use std::sync::atomic::Ordering;
use std::sync::mpsc::{self, Sender};
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle};

use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyModule};

use crate::bridge::{EngineEvent, HostCommand, SessionOutcome, ToolCallErrorPayload};
use crate::v8_engine::{run_v8_session, RunV8Params, SessionControl};

/// Python-visible execution result delivered to `on_done(outcome)`.
#[pyclass(name = "NativeExecutionOutcome")]
#[derive(Clone)]
pub struct NativeExecutionOutcome {
    #[pyo3(get)]
    pub ok: bool,
    #[pyo3(get)]
    pub return_value_json: Option<String>,
    #[pyo3(get)]
    pub error_name: Option<String>,
    #[pyo3(get)]
    pub error_message: Option<String>,
    #[pyo3(get)]
    pub error_stack: Option<String>,
    #[pyo3(get)]
    pub oom_terminated: bool,
    #[pyo3(get)]
    pub v8_init_ms: f64,
    #[pyo3(get)]
    pub v8_heap_peak_bytes: usize,
    #[pyo3(get)]
    pub unawaited_store_ops: bool,
}

impl From<SessionOutcome> for NativeExecutionOutcome {
    fn from(o: SessionOutcome) -> Self {
        Self {
            ok: o.ok,
            return_value_json: o.return_value_json,
            error_name: o.error_name,
            error_message: o.error_message,
            error_stack: o.error_stack,
            oom_terminated: o.oom_terminated,
            v8_init_ms: o.v8_init_ms,
            v8_heap_peak_bytes: o.v8_heap_peak_bytes,
            unawaited_store_ops: o.unawaited_store_ops,
        }
    }
}

/// Helper Python trampoline used ONLY when callers register per-tool Python
/// `async def` handlers directly via `register_tool(name, async_fn)`.
const DIRECT_HANDLER_TRAMPOLINE: &str = r#"
import asyncio, inspect, json

def _dispatch_direct_tool(session, loop, handler, call_id, tool_name, arguments_json):
    async def _runner():
        try:
            args = json.loads(arguments_json) if arguments_json else {}
            res = handler(args)
            if inspect.isawaitable(res):
                res = await res
            result_json = json.dumps(res, ensure_ascii=False)
            session.deliver_tool_result(call_id, True, result_json, None)
        except Exception as exc:
            session.deliver_tool_result(
                call_id,
                False,
                None,
                {
                    "code": getattr(exc, "code", "TOOL_EXECUTION_ERROR"),
                    "message": str(exc),
                    "toolName": tool_name,
                    "retryable": bool(getattr(exc, "retryable", False)),
                },
            )
    loop.create_task(_runner())
"#;

/// Single-run isolated V8 session driven by Python's main `asyncio` event loop.
#[pyclass(name = "NativeV8Session")]
pub struct NativeV8Session {
    memory_limit_bytes: usize,
    oom_headroom_bytes: usize,
    max_array_buffer_bytes: usize,
    tool_names: Vec<String>,
    single_tool_handlers: HashMap<String, Py<PyAny>>,
    tool_dispatcher: Option<Py<PyAny>>,
    console_handler: Option<Py<PyAny>>,
    yield_handler: Option<Py<PyAny>>,
    store_write_handler: Option<Py<PyAny>>,
    store_load_handler: Option<Py<PyAny>>,
    store_enabled: bool,
    store_max_key_length: usize,
    store_max_value_bytes: usize,
    started: bool,
    control: Arc<SessionControl>,
    cmd_tx: Mutex<Option<Sender<HostCommand>>>,
    worker_thread: Mutex<Option<JoinHandle<()>>>,
}

#[pymethods]
impl NativeV8Session {
    #[new]
    #[pyo3(signature = (memory_limit_mb=256, oom_headroom_mb=16, max_array_buffer_bytes=None))]
    fn new(
        memory_limit_mb: usize,
        oom_headroom_mb: usize,
        max_array_buffer_bytes: Option<usize>,
    ) -> PyResult<Self> {
        let clamped_mem = memory_limit_mb.clamp(64, 1024);
        let clamped_headroom = oom_headroom_mb.clamp(4, 64);
        let mem_bytes = clamped_mem * 1024 * 1024;
        let headroom_bytes = clamped_headroom * 1024 * 1024;
        let ab_bytes = max_array_buffer_bytes.unwrap_or(mem_bytes);
        Ok(Self {
            memory_limit_bytes: mem_bytes,
            oom_headroom_bytes: headroom_bytes,
            max_array_buffer_bytes: ab_bytes,
            tool_names: Vec::new(),
            single_tool_handlers: HashMap::new(),
            tool_dispatcher: None,
            console_handler: None,
            yield_handler: None,
            store_write_handler: None,
            store_load_handler: None,
            store_enabled: false,
            store_max_key_length: 256,
            store_max_value_bytes: 16 * 1024 * 1024,
            started: false,
            control: Arc::new(SessionControl::new()),
            cmd_tx: Mutex::new(None),
            worker_thread: Mutex::new(None),
        })
    }

    /// Pre-register an individual Python async (or sync) handler for a single tool name.
    fn register_tool(&mut self, name: String, async_handler: Py<PyAny>) -> PyResult<()> {
        if self.started {
            return Err(PyRuntimeError::new_err(
                "Cannot register tools after NativeV8Session.start()",
            ));
        }
        if name.trim().is_empty() {
            return Err(PyValueError::new_err("Tool name must not be empty"));
        }
        if !self.tool_names.contains(&name) {
            self.tool_names.push(name.clone());
        }
        self.single_tool_handlers.insert(name, async_handler);
        Ok(())
    }

    /// Batch-register callable tool names and bind a unified dispatcher callback
    /// `(call_id: str, tool_name: str, arguments_json: str) -> None`.
    fn register_tool_dispatcher(
        &mut self,
        tool_names: Vec<String>,
        handler: Py<PyAny>,
    ) -> PyResult<()> {
        if self.started {
            return Err(PyRuntimeError::new_err(
                "Cannot register tool dispatcher after NativeV8Session.start()",
            ));
        }
        for name in tool_names {
            if !name.trim().is_empty() && !self.tool_names.contains(&name) {
                self.tool_names.push(name);
            }
        }
        self.tool_dispatcher = Some(handler);
        Ok(())
    }

    /// Register console callback `(stream: str, text: str) -> None`.
    fn register_console_handler(&mut self, cb: Py<PyAny>) -> PyResult<()> {
        if self.started {
            return Err(PyRuntimeError::new_err(
                "Cannot register console handler after NativeV8Session.start()",
            ));
        }
        self.console_handler = Some(cb);
        Ok(())
    }

    /// Register yield callback `(seq: int) -> None`.
    fn register_yield_handler(&mut self, cb: Py<PyAny>) -> PyResult<()> {
        if self.started {
            return Err(PyRuntimeError::new_err(
                "Cannot register yield handler after NativeV8Session.start()",
            ));
        }
        self.yield_handler = Some(cb);
        Ok(())
    }

    /// Register async host callbacks for the global `store` and `load` primitives.
    #[pyo3(signature = (on_store_write, on_store_load, max_key_length=256, max_value_bytes=16_777_216))]
    fn register_store_handlers(
        &mut self,
        on_store_write: Py<PyAny>,
        on_store_load: Py<PyAny>,
        max_key_length: usize,
        max_value_bytes: usize,
    ) -> PyResult<()> {
        if self.started {
            return Err(PyRuntimeError::new_err(
                "Cannot register store handlers after NativeV8Session.start()",
            ));
        }
        self.store_write_handler = Some(on_store_write);
        self.store_load_handler = Some(on_store_load);
        self.store_enabled = true;
        self.store_max_key_length = max_key_length;
        self.store_max_value_bytes = max_value_bytes;
        Ok(())
    }

    /// Spawn the per-run GIL-free V8 thread and return immediately without blocking asyncio.
    #[pyo3(signature = (loop_, code, all_tools_json="[]", on_done=None))]
    fn start(
        mut slf: PyRefMut<'_, Self>,
        py: Python<'_>,
        loop_: Py<PyAny>,
        code: String,
        all_tools_json: &str,
        on_done: Option<Py<PyAny>>,
    ) -> PyResult<()> {
        if slf.started {
            return Err(PyRuntimeError::new_err("NativeV8Session already started"));
        }
        slf.started = true;

        let self_obj: Py<PyAny> = unsafe { Py::from_borrowed_ptr(py, slf.as_ptr()) };

        // Build direct-tool trampoline only if per-tool handlers were registered.
        let direct_trampoline: Option<Py<PyAny>> = if !slf.single_tool_handlers.is_empty() {
            let c_code = std::ffi::CString::new(DIRECT_HANDLER_TRAMPOLINE)
                .map_err(|e| PyRuntimeError::new_err(e.to_string()))?;
            let c_file = std::ffi::CString::new("ptc_v8_trampoline.py").unwrap();
            let c_name = std::ffi::CString::new("_ptc_v8_trampoline").unwrap();
            let module = PyModule::from_code(py, c_code.as_c_str(), c_file.as_c_str(), c_name.as_c_str())?;
            Some(module.getattr("_dispatch_direct_tool")?.unbind())
        } else {
            None
        };

        let (cmd_tx, cmd_rx) = mpsc::channel::<HostCommand>();
        if let Ok(mut guard) = slf.cmd_tx.lock() {
            *guard = Some(cmd_tx);
        }

        let tool_names = slf.tool_names.clone();
        let all_tools_owned = all_tools_json.to_string();
        let memory_limit_bytes = slf.memory_limit_bytes;
        let oom_headroom_bytes = slf.oom_headroom_bytes;
        let max_array_buffer_bytes = slf.max_array_buffer_bytes;
        let control = Arc::clone(&slf.control);

        let single_handlers: HashMap<String, Py<PyAny>> = slf
            .single_tool_handlers
            .iter()
            .map(|(k, v)| (k.clone(), v.clone_ref(py)))
            .collect();
        let tool_dispatcher = slf.tool_dispatcher.as_ref().map(|h| h.clone_ref(py));
        let console_handler = slf.console_handler.as_ref().map(|h| h.clone_ref(py));
        let yield_handler = slf.yield_handler.as_ref().map(|h| h.clone_ref(py));
        let store_write_handler = slf.store_write_handler.as_ref().map(|h| h.clone_ref(py));
        let store_load_handler = slf.store_load_handler.as_ref().map(|h| h.clone_ref(py));
        let store_enabled = slf.store_enabled;
        let store_max_key_length = slf.store_max_key_length;
        let store_max_value_bytes = slf.store_max_value_bytes;

        let join_handle = thread::Builder::new()
            .name("ptc-v8-isolate".to_string())
            .spawn(move || {
                let outcome = run_v8_session(
                    RunV8Params {
                        code,
                        tool_names,
                        all_tools_json: all_tools_owned,
                        memory_limit_bytes,
                        oom_headroom_bytes,
                        max_array_buffer_bytes,
                        store_enabled,
                        store_max_key_length,
                        store_max_value_bytes,
                        control,
                        cmd_rx,
                    },
                    |events| {
                        // Brief GIL attach ONLY to enqueue callbacks via `loop.call_soon_threadsafe`.
                        Python::with_gil(|py| {
                            let loop_bound = loop_.bind(py);
                            for event in events {
                                match event {
                                    EngineEvent::ToolInvoke {
                                        call_id,
                                        tool_name,
                                        arguments_json,
                                    } => {
                                        if let (Some(handler), Some(trampoline)) = (
                                            single_handlers.get(&tool_name),
                                            direct_trampoline.as_ref(),
                                        ) {
                                            let _ = loop_bound.call_method1(
                                                "call_soon_threadsafe",
                                                (
                                                    trampoline.bind(py),
                                                    self_obj.bind(py),
                                                    loop_bound,
                                                    handler.bind(py),
                                                    call_id,
                                                    tool_name,
                                                    arguments_json,
                                                ),
                                            );
                                        } else if let Some(dispatcher) = tool_dispatcher.as_ref() {
                                            let _ = loop_bound.call_method1(
                                                "call_soon_threadsafe",
                                                (
                                                    dispatcher.bind(py),
                                                    call_id,
                                                    tool_name,
                                                    arguments_json,
                                                ),
                                            );
                                        }
                                    }
                                    EngineEvent::ConsoleOutput { stream, text } => {
                                        if let Some(cb) = console_handler.as_ref() {
                                            let _ = loop_bound.call_method1(
                                                "call_soon_threadsafe",
                                                (cb.bind(py), stream, text),
                                            );
                                        }
                                    }
                                    EngineEvent::YieldControl { seq } => {
                                        if let Some(cb) = yield_handler.as_ref() {
                                            let _ = loop_bound.call_method1(
                                                "call_soon_threadsafe",
                                                (cb.bind(py), seq),
                                            );
                                        }
                                    }
                                    EngineEvent::StoreWrite {
                                        call_id,
                                        key,
                                        value_json,
                                        desc,
                                    } => {
                                        if let Some(cb) = store_write_handler.as_ref() {
                                            let _ = loop_bound.call_method1(
                                                "call_soon_threadsafe",
                                                (cb.bind(py), call_id, key, value_json, desc),
                                            );
                                        }
                                    }
                                    EngineEvent::StoreLoad { call_id, key } => {
                                        if let Some(cb) = store_load_handler.as_ref() {
                                            let _ = loop_bound.call_method1(
                                                "call_soon_threadsafe",
                                                (cb.bind(py), call_id, key),
                                            );
                                        }
                                    }
                                }
                            }
                        });
                    },
                );

                // Deliver terminal outcome and explicitly drop all Python refs under GIL.
                Python::with_gil(|py| {
                    if let Some(cb) = on_done.as_ref() {
                        let py_outcome = NativeExecutionOutcome::from(outcome);
                        let _ = loop_.bind(py).call_method1(
                            "call_soon_threadsafe",
                            (cb.bind(py), py_outcome),
                        );
                    }
                    drop(single_handlers);
                    drop(tool_dispatcher);
                    drop(console_handler);
                    drop(yield_handler);
                    drop(store_write_handler);
                    drop(store_load_handler);
                    drop(direct_trampoline);
                    drop(on_done);
                    drop(self_obj);
                    drop(loop_);
                });
            })
            .map_err(|e| PyRuntimeError::new_err(format!("Failed to spawn V8 thread: {e}")))?;

        if let Ok(mut guard) = slf.worker_thread.lock() {
            *guard = Some(join_handle);
        }
        Ok(())
    }

    /// Non-blocking delivery of a Python async handler result back to the V8 Isolate.
    #[pyo3(signature = (call_id, ok, result_json=None, error=None))]
    fn deliver_tool_result(
        &self,
        py: Python<'_>,
        call_id: String,
        ok: bool,
        result_json: Option<String>,
        error: Option<&Bound<'_, PyDict>>,
    ) -> PyResult<()> {
        let error_payload = if let Some(d) = error {
            let code = d
                .get_item("code")?
                .and_then(|v| v.extract::<String>().ok())
                .unwrap_or_else(|| "TOOL_EXECUTION_ERROR".to_string());
            let message = d
                .get_item("message")?
                .and_then(|v| v.extract::<String>().ok())
                .unwrap_or_else(|| "Tool execution failed".to_string());
            let tool_name = d
                .get_item("toolName")?
                .and_then(|v| v.extract::<String>().ok())
                .unwrap_or_default();
            let retryable = d
                .get_item("retryable")?
                .and_then(|v| v.extract::<bool>().ok())
                .unwrap_or(false);
            Some(ToolCallErrorPayload {
                code,
                message,
                tool_name,
                retryable,
            })
        } else {
            None
        };

        py.allow_threads(|| {
            if let Ok(guard) = self.cmd_tx.lock() {
                if let Some(tx) = guard.as_ref() {
                    let _ = tx.send(HostCommand::ToolResult {
                        call_id,
                        ok,
                        result_json,
                        error: error_payload,
                    });
                }
            }
        });
        Ok(())
    }

    /// Non-blocking delivery of a host store/load result back to V8.
    #[pyo3(signature = (call_id, ok, found=false, value_json=None, error_code=None, error_name=None, error_message=None))]
    fn deliver_store_result(
        &self,
        py: Python<'_>,
        call_id: String,
        ok: bool,
        found: bool,
        value_json: Option<String>,
        error_code: Option<String>,
        error_name: Option<String>,
        error_message: Option<String>,
    ) -> PyResult<()> {
        py.allow_threads(|| {
            if let Ok(guard) = self.cmd_tx.lock() {
                if let Some(tx) = guard.as_ref() {
                    let _ = tx.send(HostCommand::StoreResult {
                        call_id,
                        ok,
                        found,
                        value_json,
                        error_code,
                        error_name,
                        error_message,
                    });
                }
            }
        });
        Ok(())
    }

    /// Thread-safe immediate cancellation (interrupts infinite JS loops via IsolateHandle).
    #[pyo3(signature = (reason="cancelled"))]
    fn terminate(&self, py: Python<'_>, reason: &str) {
        let reason_owned = reason.to_string();
        py.allow_threads(|| {
            self.control.terminate_execution(reason_owned.clone());
            if let Ok(guard) = self.cmd_tx.lock() {
                if let Some(tx) = guard.as_ref() {
                    let _ = tx.send(HostCommand::Cancel {
                        reason: reason_owned,
                    });
                }
            }
        });
    }

    /// Join the V8 thread (releasing GIL so asyncio never deadlocks) and clear Python callback refs.
    #[pyo3(signature = (grace_ms=500))]
    fn close(&mut self, py: Python<'_>, grace_ms: u64) {
        let _ = grace_ms;
        let handle = py.allow_threads(|| {
            self.control.terminate_execution("closed".to_string());
            if let Ok(mut tx_guard) = self.cmd_tx.lock() {
                if let Some(tx) = tx_guard.take() {
                    let _ = tx.send(HostCommand::Cancel {
                        reason: "closed".to_string(),
                    });
                }
            }
            self.worker_thread.lock().ok().and_then(|mut g| g.take())
        });
        if let Some(h) = handle {
            py.allow_threads(|| {
                let _ = h.join();
            });
        }
        self.single_tool_handlers.clear();
        self.tool_dispatcher = None;
        self.console_handler = None;
        self.yield_handler = None;
        self.store_write_handler = None;
        self.store_load_handler = None;
    }

    /// Return current Isolate telemetry metrics.
    fn metrics<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py);
        d.set_item("v8_init_ms", self.control.v8_init_ms())?;
        d.set_item(
            "v8_heap_peak_bytes",
            self.control.v8_heap_peak_bytes.load(Ordering::Relaxed),
        )?;
        d.set_item(
            "oom_terminated",
            self.control.oom_terminated.load(Ordering::SeqCst),
        )?;
        Ok(d)
    }
}
