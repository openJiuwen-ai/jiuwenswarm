// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

//! In-process message types and Isolate-owned bridge state (GIL-free).

use std::collections::HashMap;

#[derive(Debug, Clone)]
pub struct ToolCallErrorPayload {
    pub code: String,
    pub message: String,
    pub tool_name: String,
    pub retryable: bool,
}

#[derive(Debug)]
pub enum HostCommand {
    ToolResult {
        call_id: String,
        ok: bool,
        result_json: Option<String>,
        error: Option<ToolCallErrorPayload>,
    },
    StoreResult {
        call_id: String,
        ok: bool,
        found: bool,
        value_json: Option<String>,
        error_code: Option<String>,
        error_name: Option<String>,
        error_message: Option<String>,
    },
    Cancel {
        reason: String,
    },
}

#[derive(Debug)]
pub enum EngineEvent {
    ToolInvoke {
        call_id: String,
        tool_name: String,
        arguments_json: String,
    },
    ConsoleOutput {
        stream: String,
        text: String,
    },
    YieldControl {
        seq: u64,
    },
    StoreWrite {
        call_id: String,
        key: String,
        value_json: String,
        desc: Option<String>,
    },
    StoreLoad {
        call_id: String,
        key: String,
    },
}

#[derive(Debug, Clone)]
pub struct SessionOutcome {
    pub ok: bool,
    pub return_value_json: Option<String>,
    pub error_name: Option<String>,
    pub error_message: Option<String>,
    pub error_stack: Option<String>,
    pub oom_terminated: bool,
    pub v8_init_ms: f64,
    pub v8_heap_peak_bytes: usize,
    pub unawaited_store_ops: bool,
}

/// Pure-Rust Isolate slot state. Never touches Python GIL or Python objects.
pub struct BridgeState {
    pub next_call_id: u64,
    pub next_yield_seq: u64,
    pub tool_names: Vec<String>,
    pub outgoing: Vec<EngineEvent>,
    pub resolvers: HashMap<String, v8::Global<v8::PromiseResolver>>,
    pub tool_call_error_ctor: Option<v8::Global<v8::Function>>,
    pub store_enabled: bool,
    pub store_max_key_length: usize,
    pub store_max_value_bytes: usize,
}

impl BridgeState {
    pub fn new(tool_names: Vec<String>) -> Self {
        Self {
            next_call_id: 1,
            next_yield_seq: 1,
            tool_names,
            outgoing: Vec::new(),
            resolvers: HashMap::new(),
            tool_call_error_ctor: None,
            store_enabled: false,
            store_max_key_length: 256,
            store_max_value_bytes: 16 * 1024 * 1024,
        }
    }

    pub fn alloc_call_id(&mut self) -> String {
        let id = self.next_call_id;
        self.next_call_id += 1;
        format!("sub_{id:04}")
    }

    pub fn alloc_yield_seq(&mut self) -> u64 {
        let seq = self.next_yield_seq;
        self.next_yield_seq += 1;
        seq
    }

    pub fn alloc_store_call_id(&mut self) -> String {
        let id = self.next_call_id;
        self.next_call_id += 1;
        format!("kv_{id:04}")
    }

    pub fn clear_v8_handles(&mut self) {
        self.resolvers.clear();
        self.tool_call_error_ctor = None;
    }
}
