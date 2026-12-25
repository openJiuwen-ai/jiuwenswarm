// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

//! Dedicated GIL-free V8 Isolate thread and native callback bindings.
//!
//! Aligns with Codex CLI's rusty_v8 paradigm:
//! - Unified `FunctionTemplate` + `data(tool_index)` for `tools.*`
//! - `v8::Global<v8::PromiseResolver>` pending map in Isolate slot
//! - `MicrotasksPolicy::Explicit` + `perform_microtask_checkpoint()`
//! - `add_near_heap_limit_callback` (+16 MB headroom + immediate `terminate_execution()`)
//!   + `BoundedArrayBufferAllocator` to protect the host process from OOM abort
//! - Zero Python GIL acquisition inside V8 callbacks or JS execution

use std::ffi::c_void;
use std::pin::pin;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::mpsc::Receiver;
use std::sync::{Arc, Mutex, Once};
use std::time::Instant;

use crate::allocator::make_bounded_array_buffer_allocator;
use crate::bridge::{BridgeState, EngineEvent, HostCommand, SessionOutcome, ToolCallErrorPayload};

fn is_top_level_async_iife(code: &str) -> bool {
    let candidate = code.trim().trim_end_matches(';').trim_end();
    candidate.starts_with("(async") && candidate.ends_with(")()")
}

fn build_wrapped_script(code: &str) -> String {
    let trimmed = code.trim();
    let normalized = if is_top_level_async_iife(trimmed) {
        format!("return await {trimmed};")
    } else {
        code.to_string()
    };
    format!("(async () => {{\n{normalized}\n}})()")
}

#[cfg(test)]
mod tests {
    use super::{build_wrapped_script, is_top_level_async_iife};

    #[test]
    fn detects_supported_async_iife_shapes() {
        assert!(is_top_level_async_iife("(async () => { return 1; })()"));
        assert!(is_top_level_async_iife("(async function () { return 1; })();"));
        assert!(!is_top_level_async_iife("return await tools.glob({ pattern: '*.py' });"));
    }

    #[test]
    fn awaits_model_supplied_iife_before_outer_session_finishes() {
        let wrapped = build_wrapped_script("(async () => {\n  return 42;\n})()");
        assert!(wrapped.contains("return await (async () => {"));
        assert!(wrapped.ends_with("\n})()"));
    }
}

static V8_PLATFORM_INIT: Once = Once::new();

/// Idempotently initialize the process-global V8 platform exactly once.
pub fn init_v8_platform() {
    V8_PLATFORM_INIT.call_once(|| {
        let platform = v8::new_default_platform(0, false).make_shared();
        v8::V8::initialize_platform(platform);
        v8::V8::initialize();
    });
}

/// Shared cross-thread control block for immediate termination and live metrics.
pub struct SessionControl {
    pub isolate_handle: Mutex<Option<v8::IsolateHandle>>,
    pub oom_terminated: AtomicBool,
    pub cancelled: AtomicBool,
    pub cancel_reason: Mutex<Option<String>>,
    pub v8_heap_peak_bytes: AtomicUsize,
    pub v8_init_ms_bits: AtomicUsize,
}

impl SessionControl {
    pub fn new() -> Self {
        Self {
            isolate_handle: Mutex::new(None),
            oom_terminated: AtomicBool::new(false),
            cancelled: AtomicBool::new(false),
            cancel_reason: Mutex::new(None),
            v8_heap_peak_bytes: AtomicUsize::new(0),
            v8_init_ms_bits: AtomicUsize::new(0),
        }
    }

    pub fn set_v8_init_ms(&self, ms: f64) {
        self.v8_init_ms_bits
            .store((ms.max(0.0) * 1000.0) as usize, Ordering::Relaxed);
    }

    pub fn v8_init_ms(&self) -> f64 {
        (self.v8_init_ms_bits.load(Ordering::Relaxed) as f64) / 1000.0
    }

    pub fn terminate_execution(&self, reason: String) {
        self.cancelled.store(true, Ordering::SeqCst);
        if let Ok(mut guard) = self.cancel_reason.lock() {
            if guard.is_none() {
                *guard = Some(reason);
            }
        }
        if let Ok(guard) = self.isolate_handle.lock() {
            if let Some(handle) = guard.as_ref() {
                handle.terminate_execution();
            }
        }
    }
}

struct NearHeapLimitData {
    control: Arc<SessionControl>,
    headroom_bytes: usize,
    triggered: AtomicBool,
    ab_quota_rejected: Arc<AtomicBool>,
    ab_grace_bumps: AtomicUsize,
}

extern "C" fn near_heap_limit_callback(
    data: *mut c_void,
    current_heap_limit: usize,
    _initial_heap_limit: usize,
) -> usize {
    if data.is_null() {
        return current_heap_limit;
    }
    let ctx = unsafe { &*(data as *const NearHeapLimitData) };
    // When BoundedArrayBufferAllocator intentionally refuses an oversized ArrayBuffer,
    // V8 runs a last-resort GC that may invoke this callback before throwing RangeError.
    // Grant at most 2 bounded grace bumps without terminating the Isolate so JS receives
    // a catchable RangeError while still preventing fatal OOM or repeated GC DoS.
    if ctx.ab_quota_rejected.swap(false, Ordering::SeqCst) {
        let prev_bumps = ctx.ab_grace_bumps.fetch_add(1, Ordering::SeqCst);
        if prev_bumps < 2 {
            let grace = (ctx.headroom_bytes / 4).max(1024 * 1024);
            return current_heap_limit.saturating_add(grace);
        }
    }
    let first_trigger = !ctx.triggered.swap(true, Ordering::SeqCst);
    ctx.control.oom_terminated.store(true, Ordering::SeqCst);
    if let Ok(guard) = ctx.control.isolate_handle.lock() {
        if let Some(handle) = guard.as_ref() {
            handle.terminate_execution();
        }
    }
    if first_trigger {
        current_heap_limit.saturating_add(ctx.headroom_bytes)
    } else {
        // Give a second modest bump so stack unwinding finishes cleanly without aborting.
        current_heap_limit.saturating_add(ctx.headroom_bytes / 2)
    }
}

const BOOTSTRAP_JS: &str = r#"
(function () {
  class ToolCallError extends Error {
    constructor(message, code, toolName, retryable) {
      super(message || 'Tool call failed');
      this.name = 'ToolCallError';
      this.code = String(code || 'TOOL_EXECUTION_ERROR');
      this.toolName = String(toolName || '');
      this.retryable = Boolean(retryable);
    }
  }
  Object.defineProperty(globalThis, 'ToolCallError', {
    value: ToolCallError,
    writable: false,
    enumerable: true,
    configurable: false,
  });
  return ToolCallError;
})()
"#;

const STORE_BOOTSTRAP_JS: &str = r#"
(function () {
  Object.defineProperty(globalThis, 'store', {
    value: globalThis.__ptc_native_store,
    writable: false,
    enumerable: true,
    configurable: false,
  });
  Object.defineProperty(globalThis, 'load', {
    value: globalThis.__ptc_native_load,
    writable: false,
    enumerable: true,
    configurable: false,
  });
  delete globalThis.__ptc_native_store;
  delete globalThis.__ptc_native_load;
})()
"#;

const HELPERS_BOOTSTRAP_JS: &str = r#"
(function () {
  const clamp = (value, fallback, maximum) => {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? Math.max(1, Math.min(maximum, Math.floor(parsed))) : fallback;
  };
  const compactError = (error) => {
    const code = error && error.code !== undefined ? `${String(error.code)}: ` : '';
    const message = String(error && error.message || error);
    return `${code}${message}`;
  };
  const validateMapInputs = (items, fn) => {
    if (!Array.isArray(items)) throw new TypeError('PTC_HELPERS_INVALID_ITEMS');
    if (typeof fn !== 'function') throw new TypeError('PTC_HELPERS_INVALID_FN');
  };
  const mapLimit = concurrency => clamp(concurrency, 8, 8);
  const mapConcurrent = async (items, fn, concurrency = 8) => {
    validateMapInputs(items, fn);
    const limit = mapLimit(concurrency);
    const ok = [];
    const failed = [];
    let next = 0;
    const worker = async () => {
      while (true) {
        const index = next++;
        if (index >= items.length) return;
        try {
          ok.push({index, value: await fn(items[index], index)});
        } catch (error) {
          failed.push({index, item: items[index], error});
        }
      }
    };
    await Promise.all(Array.from({length: Math.min(limit, items.length)}, worker));
    ok.sort((left, right) => left.index - right.index);
    failed.sort((left, right) => left.index - right.index);
    return {
      ok: ok.map(entry => ({index: entry.index, item: items[entry.index], value: entry.value})),
      failed: failed.map(entry => ({...entry, error: compactError(entry.error)})),
    };
  };
  const mapConcurrentStream = async function* (items, fn, concurrency = 8) {
    validateMapInputs(items, fn);
    const limit = mapLimit(concurrency);
    const active = new Map();
    let next = 0;
    const start = () => {
      while (active.size < limit && next < items.length) {
        const index = next++;
        const pending = Promise.resolve()
          .then(() => fn(items[index], index))
          .then(
            value => ({ok: true, index, item: items[index], value}),
            error => ({ok: false, index, item: items[index], error: compactError(error)})
          );
        active.set(index, pending);
      }
    };
    start();
    try {
      while (active.size > 0) {
        const completed = await Promise.race(
          Array.from(active, ([index, pending]) => pending.then(result => ({index, result})))
        );
        active.delete(completed.index);
        start();
        yield completed.result;
      }
    } finally {
      active.clear();
    }
  };
  const firstSuccess = async (fns) => {
    if (!Array.isArray(fns) || fns.length === 0) {
      throw new TypeError('PTC_HELPERS_INVALID_CANDIDATES');
    }
    const errors = [];
    for (let index = 0; index < fns.length; index += 1) {
      if (typeof fns[index] !== 'function') {
        errors.push({index, error: {name: 'TypeError', message: 'Candidate is not a function'}});
        continue;
      }
      try {
        return {ok: true, index, value: await fns[index]()};
      } catch (error) {
        errors.push({index, error: compactError(error)});
      }
    }
    return {ok: false, errors};
  };
  const parseResult = (raw) => {
    let current = raw;
    for (let depth = 0; depth < 4; depth += 1) {
      if (typeof current === 'string') {
        try {
          current = JSON.parse(current);
          continue;
        } catch (_) {
          return current;
        }
      }
      if (current && typeof current === 'object' && typeof current.result === 'string') {
        current = current.result;
        continue;
      }
      return current;
    }
    return current;
  };
  const paginate = async (fetchPage, maxPages = 50) => {
    if (typeof fetchPage !== 'function') throw new TypeError('PTC_HELPERS_INVALID_FETCH_PAGE');
    const limit = Math.max(1, Math.min(50, Math.floor(Number(maxPages) || 50)));
    const items = [];
    let cursor;
    let pages = 0;
    let hasNext = true;
    while (hasNext && pages < limit) {
      const page = await fetchPage(cursor, pages);
      pages += 1;
      if (page && Array.isArray(page.items)) items.push(...page.items);
      hasNext = Boolean(page && page.next !== undefined && page.next !== null && page.done !== true);
      cursor = hasNext ? page.next : undefined;
    }
    return {items, pages, truncated: hasNext};
  };
  const extractUrls = (raw, limit = 10) => {
    const maximum = Math.max(0, Math.min(1000, Math.floor(Number(limit) || 10)));
    if (maximum === 0) return [];
    let text;
    if (typeof raw === 'string') text = raw;
    else {
      try { text = JSON.stringify(raw); } catch (_) { text = String(raw); }
    }
    const found = [];
    const seen = new Set();
    const matches = String(text || '').match(/https?:\/\/[^\s"'<>]+/g) || [];
    for (const match of matches) {
      const url = match.replace(/[),.;!?]+$/g, '');
      if (!seen.has(url)) {
        seen.add(url);
        found.push(url);
        if (found.length >= maximum) break;
      }
    }
    return found;
  };
  const preview = (value, maxChars = 1200) => {
    const limit = Math.max(64, Math.min(12000, Math.floor(Number(maxChars) || 1200)));
    const seen = new WeakSet();
    const compact = (item, depth) => {
      if (depth > 3) return '[PTC_HELPERS_DEPTH_TRUNCATED]';
      if (typeof item === 'string') return item.length > limit ? `${item.slice(0, limit - 1)}…` : item;
      if (item === null || typeof item !== 'object') return item;
      if (seen.has(item)) return '[PTC_HELPERS_CIRCULAR]';
      seen.add(item);
      if (Array.isArray(item)) {
        return {length: item.length, sample: item.slice(0, 3).map(entry => compact(entry, depth + 1))};
      }
      const keys = Object.keys(item);
      const result = {};
      for (const key of keys.slice(0, 20)) result[key] = compact(item[key], depth + 1);
      if (keys.length > 20) result.__truncated_keys = keys.length - 20;
      return result;
    };
    const result = compact(value, 0);
    let encoded;
    try { encoded = JSON.stringify(result); } catch (_) { return '[PTC_HELPERS_UNSERIALIZABLE]'; }
    if (encoded.length <= limit) return result;
    return {preview: encoded.slice(0, limit - 1), truncated: true};
  };
  const helpers = Object.freeze({mapConcurrent, mapConcurrentStream, firstSuccess, parseResult, paginate, extractUrls, preview});
  Object.defineProperty(globalThis, 'helpers', {
    value: helpers,
    writable: false,
    enumerable: true,
    configurable: false,
  });
})()
"#;

fn throw_type_error<'s>(scope: &mut v8::PinScope<'s, '_>, msg: &str) {
    if let Some(text) = v8::String::new(scope, msg) {
        let err = v8::Exception::type_error(scope, text);
        scope.throw_exception(err);
    }
}

fn tool_invoke_callback(
    scope: &mut v8::PinScope<'_, '_>,
    args: v8::FunctionCallbackArguments<'_>,
    mut retval: v8::ReturnValue<'_>,
) {
    let tool_idx = args.data().int32_value(scope).unwrap_or(-1);
    if tool_idx < 0 {
        throw_type_error(scope, "Invalid PTC tool binding index");
        return;
    }

    // Validate and JSON-stringify the first argument BEFORE mutating Isolate slot state,
    // because getters or `toJSON` can re-enter JS.
    let arg0 = args.get(0);
    let arguments_json = if arg0.is_undefined() {
        "{}".to_string()
    } else if !arg0.is_object() || arg0.is_null() || arg0.is_array() || arg0.is_function() {
        throw_type_error(
            scope,
            "Tool arguments must be a plain JavaScript object (or omitted/undefined)",
        );
        return;
    } else {
        let tc = pin!(v8::TryCatch::new(scope));
        let mut tc = tc.init();
        match v8::json::stringify(&mut tc, arg0) {
            Some(serialized) => serialized.to_rust_string_lossy(&tc),
            None => {
                if tc.has_caught() {
                    if let Some(exc) = tc.exception() {
                        tc.rethrow();
                        let _ = exc;
                    }
                } else {
                    throw_type_error(
                        &mut tc,
                        "Failed to serialize tool arguments to JSON (circular reference or BigInt)",
                    );
                }
                return;
            }
        }
    };

    let Some(resolver) = v8::PromiseResolver::new(scope) else {
        throw_type_error(scope, "Failed to allocate PromiseResolver");
        return;
    };
    let promise = resolver.get_promise(scope);
    let global_resolver = v8::Global::new(scope, resolver);

    let tool_name_opt = {
        let state = scope
            .get_slot_mut::<BridgeState>()
            .expect("BridgeState missing from Isolate slot");
        state.tool_names.get(tool_idx as usize).cloned()
    };
    let Some(tool_name) = tool_name_opt else {
        throw_type_error(scope, "Unknown PTC tool binding");
        return;
    };

    {
        let state = scope
            .get_slot_mut::<BridgeState>()
            .expect("BridgeState missing from Isolate slot");
        let call_id = state.alloc_call_id();
        state.resolvers.insert(call_id.clone(), global_resolver);
        state.outgoing.push(EngineEvent::ToolInvoke {
            call_id,
            tool_name,
            arguments_json,
        });
    }

    retval.set(promise.into());
}

fn reject_store_promise(
    scope: &mut v8::PinScope<'_, '_>,
    retval: &mut v8::ReturnValue<'_>,
    message: &str,
    error_name: &str,
    error_code: &str,
) {
    let Some(resolver) = v8::PromiseResolver::new(scope) else {
        throw_type_error(scope, message);
        return;
    };
    let text = v8::String::new(scope, message).unwrap();
    let error = match error_name {
        "RangeError" => v8::Exception::range_error(scope, text),
        _ => v8::Exception::type_error(scope, text),
    };
    if let Ok(obj) = v8::Local::<v8::Object>::try_from(error) {
        if let Some(code_key) = v8::String::new(scope, "code") {
            if let Some(code_value) = v8::String::new(scope, error_code) {
                let _ = obj.set(scope, code_key.into(), code_value.into());
            }
        }
        let _ = obj.set_integrity_level(scope, v8::IntegrityLevel::Frozen);
    }
    let promise = resolver.get_promise(scope);
    resolver.reject(scope, error);
    retval.set(promise.into());
}

fn store_key_from_args(
    scope: &mut v8::PinScope<'_, '_>,
    args: &v8::FunctionCallbackArguments<'_>,
) -> Result<String, String> {
    if !args.get(0).is_string() {
        return Err("Store key must be a non-empty string".to_string());
    }
    let key = args.get(0).to_rust_string_lossy(scope);
    let state = scope.get_slot::<BridgeState>().expect("BridgeState missing");
    if key.is_empty()
        || key.chars().count() > state.store_max_key_length
        || key.contains(['\r', '\n', '\0'])
    {
        return Err(format!(
            "Store key must contain 1-{} characters without control characters",
            state.store_max_key_length
        ));
    }
    Ok(key)
}

fn store_callback(
    scope: &mut v8::PinScope<'_, '_>,
    args: v8::FunctionCallbackArguments<'_>,
    mut retval: v8::ReturnValue<'_>,
) {
    let key = match store_key_from_args(scope, &args) {
        Ok(key) => key,
        Err(message) => {
            reject_store_promise(
                scope,
                &mut retval,
                &message,
                "TypeError",
                "PTC_STORE_INVALID_INPUT",
            );
            return;
        }
    };
    if args.length() < 2 || args.get(1).is_undefined() {
        reject_store_promise(
            scope,
            &mut retval,
            "Store value must not be undefined",
            "TypeError",
            "PTC_STORE_INVALID_INPUT",
        );
        return;
    }
    let value = args.get(1);
    let max_value_bytes = scope
        .get_slot::<BridgeState>()
        .expect("BridgeState missing")
        .store_max_value_bytes;
    let value_json = {
        let tc = pin!(v8::TryCatch::new(scope));
        let mut tc = tc.init();
        match v8::json::stringify(&mut tc, value) {
            Some(serialized) => serialized.to_rust_string_lossy(&tc),
            None => {
                reject_store_promise(
                    &mut tc,
                    &mut retval,
                    "Store value is not standard JSON",
                    "TypeError",
                    "PTC_STORE_INVALID_INPUT",
                );
                return;
            }
        }
    };
    if value_json.len() > max_value_bytes {
        reject_store_promise(
            scope,
            &mut retval,
            "Store value exceeds the configured quota",
            "RangeError",
            "PTC_STORE_QUOTA_EXCEEDED",
        );
        return;
    }
    let desc = if args.length() >= 3 && !args.get(2).is_undefined() {
        if !args.get(2).is_string() {
            reject_store_promise(
                scope,
                &mut retval,
                "Store description must be a string",
                "TypeError",
                "PTC_STORE_INVALID_INPUT",
            );
            return;
        }
        Some(args.get(2).to_rust_string_lossy(scope))
    } else {
        None
    };
    let Some(resolver) = v8::PromiseResolver::new(scope) else {
        throw_type_error(scope, "Failed to allocate PromiseResolver");
        return;
    };
    let promise = resolver.get_promise(scope);
    let global_resolver = v8::Global::new(scope, resolver);
    let state = scope.get_slot_mut::<BridgeState>().expect("BridgeState missing");
    let call_id = state.alloc_store_call_id();
    state.resolvers.insert(call_id.clone(), global_resolver);
    state.outgoing.push(EngineEvent::StoreWrite {
        call_id,
        key,
        value_json,
        desc,
    });
    retval.set(promise.into());
}

fn load_callback(
    scope: &mut v8::PinScope<'_, '_>,
    args: v8::FunctionCallbackArguments<'_>,
    mut retval: v8::ReturnValue<'_>,
) {
    let key = match store_key_from_args(scope, &args) {
        Ok(key) => key,
        Err(message) => {
            reject_store_promise(
                scope,
                &mut retval,
                &message,
                "TypeError",
                "PTC_STORE_INVALID_INPUT",
            );
            return;
        }
    };
    let Some(resolver) = v8::PromiseResolver::new(scope) else {
        throw_type_error(scope, "Failed to allocate PromiseResolver");
        return;
    };
    let promise = resolver.get_promise(scope);
    let global_resolver = v8::Global::new(scope, resolver);
    let state = scope.get_slot_mut::<BridgeState>().expect("BridgeState missing");
    let call_id = state.alloc_store_call_id();
    state.resolvers.insert(call_id.clone(), global_resolver);
    state.outgoing.push(EngineEvent::StoreLoad { call_id, key });
    retval.set(promise.into());
}

fn format_console_arg(scope: &mut v8::PinScope<'_, '_>, val: v8::Local<'_, v8::Value>) -> String {
    if val.is_string() {
        return val.to_rust_string_lossy(scope);
    }
    if val.is_undefined() {
        return "undefined".to_string();
    }
    if val.is_null() {
        return "null".to_string();
    }
    if val.is_object() {
        let tc = pin!(v8::TryCatch::new(scope));
        let mut tc = tc.init();
        if let Some(serialized) = v8::json::stringify(&mut tc, val) {
            return serialized.to_rust_string_lossy(&tc);
        }
    }
    val.to_string(scope)
        .map(|s| s.to_rust_string_lossy(scope))
        .unwrap_or_else(|| "[unprintable]".to_string())
}

fn console_callback(
    scope: &mut v8::PinScope<'_, '_>,
    args: v8::FunctionCallbackArguments<'_>,
    _retval: v8::ReturnValue<'_>,
) {
    let stream_idx = args.data().int32_value(scope).unwrap_or(0);
    let stream = match stream_idx {
        1 => "warn",
        2 => "error",
        _ => "log",
    };
    let mut parts = Vec::with_capacity(args.length().max(0) as usize);
    for i in 0..args.length() {
        parts.push(format_console_arg(scope, args.get(i)));
    }
    let text = parts.join(" ");
    let state = scope
        .get_slot_mut::<BridgeState>()
        .expect("BridgeState missing from Isolate slot");
    state.outgoing.push(EngineEvent::ConsoleOutput {
        stream: stream.to_string(),
        text,
    });
}

fn yield_control_callback(
    scope: &mut v8::PinScope<'_, '_>,
    _args: v8::FunctionCallbackArguments<'_>,
    mut retval: v8::ReturnValue<'_>,
) {
    let seq = {
        let state = scope
            .get_slot_mut::<BridgeState>()
            .expect("BridgeState missing from Isolate slot");
        let s = state.alloc_yield_seq();
        state.outgoing.push(EngineEvent::YieldControl { seq: s });
        s
    };
    let _ = seq;
    if let Some(resolver) = v8::PromiseResolver::new(scope) {
        let undef = v8::undefined(scope);
        resolver.resolve(scope, undef.into());
        retval.set(resolver.get_promise(scope).into());
    }
}

fn extract_exception_info(
    scope: &mut v8::PinScope<'_, '_>,
    exc: v8::Local<'_, v8::Value>,
    msg: Option<v8::Local<'_, v8::Message>>,
) -> (String, String, Option<String>) {
    let mut name = "Error".to_string();
    let mut message = exc
        .to_string(scope)
        .map(|s| s.to_rust_string_lossy(scope))
        .unwrap_or_else(|| "Unknown JavaScript error".to_string());
    let mut stack = None;

    if let Ok(obj) = v8::Local::<v8::Object>::try_from(exc) {
        if let Some(k) = v8::String::new(scope, "name") {
            if let Some(v) = obj.get(scope, k.into()) {
                if !v.is_undefined() {
                    name = v.to_rust_string_lossy(scope);
                }
            }
        }
        if let Some(k) = v8::String::new(scope, "message") {
            if let Some(v) = obj.get(scope, k.into()) {
                if !v.is_undefined() {
                    message = v.to_rust_string_lossy(scope);
                }
            }
        }
        if let Some(k) = v8::String::new(scope, "stack") {
            if let Some(v) = obj.get(scope, k.into()) {
                if !v.is_undefined() {
                    stack = Some(v.to_rust_string_lossy(scope));
                }
            }
        }
    }

    if let Some(m) = msg {
        let line = m.get_line_number(scope).unwrap_or(0);
        if line > 0 {
            // Adjust for the 1-line `(async () => {\n` wrapper prefix.
            let user_line = line.saturating_sub(1).max(1);
            let col = m.get_start_column().saturating_add(1);
            if !message.contains("line ") {
                message = format!("{message} (at line {user_line}, col {col})");
            }
        }
    }

    (name, message, stack)
}

fn sample_heap_peak(isolate: &mut v8::Isolate, control: &SessionControl) -> usize {
    let stats = isolate.get_heap_statistics();
    let used = stats.used_heap_size();
    control
        .v8_heap_peak_bytes
        .fetch_max(used, Ordering::Relaxed);
    control.v8_heap_peak_bytes.load(Ordering::Relaxed)
}

fn settle_tool_result(
    scope: &mut v8::PinScope<'_, '_>,
    call_id: &str,
    ok: bool,
    result_json: Option<String>,
    error: Option<ToolCallErrorPayload>,
) {
    let resolver_global = {
        let state = scope
            .get_slot_mut::<BridgeState>()
            .expect("BridgeState missing from Isolate slot");
        state.resolvers.remove(call_id)
    };
    let Some(resolver_global) = resolver_global else {
        // Late result after cancellation or duplicate call_id: safely ignore.
        return;
    };
    let resolver = v8::Local::new(scope, &resolver_global);

    if ok {
        let json_text = result_json.as_deref().unwrap_or("null");
        let parsed = v8::String::new(scope, json_text)
            .and_then(|s| v8::json::parse(scope, s))
            .unwrap_or_else(|| v8::null(scope).into());
        resolver.resolve(scope, parsed);
    } else {
        let err_payload = error.unwrap_or(ToolCallErrorPayload {
            code: "TOOL_EXECUTION_ERROR".to_string(),
            message: "Tool execution failed".to_string(),
            tool_name: String::new(),
            retryable: false,
        });
        let ctor_global = {
            let state = scope
                .get_slot::<BridgeState>()
                .expect("BridgeState missing from Isolate slot");
            state.tool_call_error_ctor.clone()
        };
        let reject_val: v8::Local<'_, v8::Value> = if let Some(ctor_g) = ctor_global {
            let ctor = v8::Local::new(scope, &ctor_g);
            let msg_v: v8::Local<'_, v8::Value> = v8::String::new(scope, &err_payload.message)
                .map(Into::into)
                .unwrap_or_else(|| v8::undefined(scope).into());
            let code_v: v8::Local<'_, v8::Value> = v8::String::new(scope, &err_payload.code)
                .map(Into::into)
                .unwrap_or_else(|| v8::undefined(scope).into());
            let tool_v: v8::Local<'_, v8::Value> = v8::String::new(scope, &err_payload.tool_name)
                .map(Into::into)
                .unwrap_or_else(|| v8::undefined(scope).into());
            let retry_v: v8::Local<'_, v8::Value> =
                v8::Boolean::new(scope, err_payload.retryable).into();
            ctor.new_instance(scope, &[msg_v, code_v, tool_v, retry_v])
                .map(Into::into)
                .unwrap_or_else(|| {
                    let s = v8::String::new(scope, &err_payload.message).unwrap();
                    v8::Exception::error(scope, s)
                })
        } else {
            let s = v8::String::new(scope, &err_payload.message).unwrap();
            v8::Exception::error(scope, s)
        };
        resolver.reject(scope, reject_val);
    }
}

fn settle_store_result(
    scope: &mut v8::PinScope<'_, '_>,
    call_id: &str,
    ok: bool,
    found: bool,
    value_json: Option<String>,
    error_code: Option<String>,
    error_name: Option<String>,
    error_message: Option<String>,
) {
    let resolver_global = {
        let state = scope.get_slot_mut::<BridgeState>().expect("BridgeState missing");
        state.resolvers.remove(call_id)
    };
    let Some(resolver_global) = resolver_global else {
        return;
    };
    let resolver = v8::Local::new(scope, &resolver_global);
    if ok {
        if !found {
            let undef = v8::undefined(scope);
            resolver.resolve(scope, undef.into());
            return;
        }
        let parsed = value_json
            .as_deref()
            .and_then(|raw| v8::String::new(scope, raw))
            .and_then(|text| v8::json::parse(scope, text));
        if let Some(parsed) = parsed {
            resolver.resolve(scope, parsed);
        } else {
            let message = v8::String::new(scope, "Stored value is not valid JSON").unwrap();
            let error = v8::Exception::error(scope, message);
            if let Ok(obj) = v8::Local::<v8::Object>::try_from(error) {
                if let (Some(key), Some(code)) = (
                    v8::String::new(scope, "code"),
                    v8::String::new(scope, "PTC_STORE_STORAGE_FAILED"),
                ) {
                    let _ = obj.set(scope, key.into(), code.into());
                }
                let _ = obj.set_integrity_level(scope, v8::IntegrityLevel::Frozen);
            }
            resolver.reject(scope, error);
        }
        return;
    }
    let message = v8::String::new(
        scope,
        error_message.as_deref().unwrap_or("PTC store operation failed"),
    )
    .unwrap();
    let error = match error_name.as_deref() {
        Some("RangeError") => v8::Exception::range_error(scope, message),
        Some("TypeError") => v8::Exception::type_error(scope, message),
        _ => v8::Exception::error(scope, message),
    };
    if let Ok(obj) = v8::Local::<v8::Object>::try_from(error) {
        if let (Some(key), Some(code)) = (
            v8::String::new(scope, "code"),
            v8::String::new(
                scope,
                error_code.as_deref().unwrap_or("PTC_STORE_STORAGE_FAILED"),
            ),
        ) {
            let _ = obj.set(scope, key.into(), code.into());
        }
        let _ = obj.set_integrity_level(scope, v8::IntegrityLevel::Frozen);
    }
    resolver.reject(scope, error);
}

pub struct RunV8Params {
    pub code: String,
    pub tool_names: Vec<String>,
    pub all_tools_json: String,
    pub memory_limit_bytes: usize,
    pub oom_headroom_bytes: usize,
    pub max_array_buffer_bytes: usize,
    pub store_enabled: bool,
    pub store_max_key_length: usize,
    pub store_max_value_bytes: usize,
    pub control: Arc<SessionControl>,
    pub cmd_rx: Receiver<HostCommand>,
}

/// Execute one isolated JavaScript async IIFE on the current dedicated OS thread.
///
/// `emit_events` is invoked only AFTER microtask checkpoints return (never inside V8 callbacks).
pub fn run_v8_session<F>(params: RunV8Params, mut emit_events: F) -> SessionOutcome
where
    F: FnMut(Vec<EngineEvent>),
{
    init_v8_platform();
    let init_started = Instant::now();

    let (allocator, ab_quota_rejected) =
        make_bounded_array_buffer_allocator(params.max_array_buffer_bytes);
    let create_params = v8::CreateParams::default()
        .heap_limits(0, params.memory_limit_bytes)
        .array_buffer_allocator(allocator);

    let mut isolate = v8::Isolate::new(create_params);
    isolate.set_microtasks_policy(v8::MicrotasksPolicy::Explicit);

    let handle = isolate.thread_safe_handle();
    if let Ok(mut guard) = params.control.isolate_handle.lock() {
        *guard = Some(handle);
    }

    // Register near-heap-limit soft-termination guard (Defense Layer 1).
    let near_heap_data = Box::new(NearHeapLimitData {
        control: Arc::clone(&params.control),
        headroom_bytes: params.oom_headroom_bytes,
        triggered: AtomicBool::new(false),
        ab_quota_rejected,
        ab_grace_bumps: AtomicUsize::new(0),
    });
    let near_heap_ptr = Box::into_raw(near_heap_data);
    isolate.add_near_heap_limit_callback(near_heap_limit_callback, near_heap_ptr as *mut c_void);

    // If termination was already requested before the Isolate finished initializing, honor it now.
    if params.control.cancelled.load(Ordering::SeqCst) {
        if let Ok(guard) = params.control.isolate_handle.lock() {
            if let Some(h) = guard.as_ref() {
                h.terminate_execution();
            }
        }
    }

    let mut bridge_state = BridgeState::new(params.tool_names.clone());
    bridge_state.store_enabled = params.store_enabled;
    bridge_state.store_max_key_length = params.store_max_key_length;
    bridge_state.store_max_value_bytes = params.store_max_value_bytes;
    isolate.set_slot(bridge_state);

    let outcome = execute_in_isolate(
        &mut isolate,
        &params.code,
        &params.tool_names,
        &params.all_tools_json,
        params.memory_limit_bytes,
        init_started,
        &params.control,
        &params.cmd_rx,
        &mut emit_events,
    );

    // Clear all Global handles stored in slot before dropping Isolate.
    if let Some(state) = isolate.get_slot_mut::<BridgeState>() {
        state.clear_v8_handles();
    }

    // Clear IsolateHandle before dropping Isolate so late terminate() calls become no-ops.
    if let Ok(mut guard) = params.control.isolate_handle.lock() {
        *guard = None;
    }

    isolate.remove_near_heap_limit_callback(near_heap_limit_callback, params.memory_limit_bytes);
    drop(isolate);
    // Safe to reclaim after Isolate is dropped.
    unsafe {
        drop(Box::from_raw(near_heap_ptr));
    }

    outcome
}

#[allow(clippy::too_many_arguments)]
fn execute_in_isolate<F>(
    isolate: &mut v8::Isolate,
    code: &str,
    tool_names: &[String],
    all_tools_json: &str,
    memory_limit_bytes: usize,
    init_started: Instant,
    control: &Arc<SessionControl>,
    cmd_rx: &Receiver<HostCommand>,
    emit_events: &mut F,
) -> SessionOutcome
where
    F: FnMut(Vec<EngineEvent>),
{
    let scope = pin!(v8::HandleScope::new(isolate));
    let mut scope = scope.init();
    let context = v8::Context::new(&scope, Default::default());
    let scope = &mut v8::ContextScope::new(&mut scope, context);

    // 1. Install ToolCallError class & store its constructor.
    {
        let boot_src = v8::String::new(scope, BOOTSTRAP_JS).unwrap();
        let boot_script = v8::Script::compile(scope, boot_src, None).unwrap();
        let ctor_val = boot_script.run(scope).unwrap();
        if let Ok(ctor_fn) = v8::Local::<v8::Function>::try_from(ctor_val) {
            let ctor_global = v8::Global::new(scope, ctor_fn);
            if let Some(state) = scope.get_slot_mut::<BridgeState>() {
                state.tool_call_error_ctor = Some(ctor_global);
            }
        }
    }

    let global = context.global(scope);

    // 2. Install frozen `tools` namespace using unified FunctionTemplate + data(idx).
    {
        let tools_obj = v8::Object::new(scope);
        for (idx, name) in tool_names.iter().enumerate() {
            let idx_val = v8::Integer::new(scope, idx as i32);
            let tmpl = v8::FunctionTemplate::builder(tool_invoke_callback)
                .data(idx_val.into())
                .build(scope);
            if let (Some(func), Some(key)) =
                (tmpl.get_function(scope), v8::String::new(scope, name))
            {
                tools_obj.set(scope, key.into(), func.into());
            }
        }
        tools_obj.set_integrity_level(scope, v8::IntegrityLevel::Frozen);
        if let Some(key) = v8::String::new(scope, "tools") {
            global.set(scope, key.into(), tools_obj.into());
        }
    }

    // 2a. Install the two frozen asynchronous cross-run store primitives only
    // when the host explicitly enables them for this Script Run.
    if scope
        .get_slot::<BridgeState>()
        .map(|state| state.store_enabled)
        .unwrap_or(false)
    {
        let store_template = v8::FunctionTemplate::builder(store_callback).build(scope);
        let load_template = v8::FunctionTemplate::builder(load_callback).build(scope);
        if let (Some(store_fn), Some(load_fn), Some(store_key), Some(load_key)) = (
            store_template.get_function(scope),
            load_template.get_function(scope),
            v8::String::new(scope, "__ptc_native_store"),
            v8::String::new(scope, "__ptc_native_load"),
        ) {
            global.set(scope, store_key.into(), store_fn.into());
            global.set(scope, load_key.into(), load_fn.into());
            let source = v8::String::new(scope, STORE_BOOTSTRAP_JS).unwrap();
            let script = v8::Script::compile(scope, source, None).unwrap();
            let _ = script.run(scope);
        }
    }

    // 3. Install frozen `ALL_TOOLS` snapshot.
    {
        let parsed = v8::String::new(scope, all_tools_json)
            .and_then(|s| v8::json::parse(scope, s))
            .unwrap_or_else(|| v8::Array::new(scope, 0).into());
        if let Ok(obj) = v8::Local::<v8::Object>::try_from(parsed) {
            obj.set_integrity_level(scope, v8::IntegrityLevel::Frozen);
        }
        if let Some(key) = v8::String::new(scope, "ALL_TOOLS") {
            global.set(scope, key.into(), parsed);
        }
    }

    // 4. Install the frozen pure-JS helper namespace.
    {
        let source = v8::String::new(scope, HELPERS_BOOTSTRAP_JS).unwrap();
        let script = v8::Script::compile(scope, source, None).unwrap();
        let _ = script.run(scope);
    }

    // 5. Install frozen `console.{log,info,warn,error}`.
    {
        let console_obj = v8::Object::new(scope);
        for (idx, method) in [(0i32, "log"), (0i32, "info"), (1i32, "warn"), (2i32, "error")] {
            let idx_val = v8::Integer::new(scope, idx);
            let tmpl = v8::FunctionTemplate::builder(console_callback)
                .data(idx_val.into())
                .build(scope);
            if let (Some(func), Some(key)) =
                (tmpl.get_function(scope), v8::String::new(scope, method))
            {
                console_obj.set(scope, key.into(), func.into());
            }
        }
        console_obj.set_integrity_level(scope, v8::IntegrityLevel::Frozen);
        if let Some(key) = v8::String::new(scope, "console") {
            global.set(scope, key.into(), console_obj.into());
        }
    }

    // 6. Install `yield_control()`.
    {
        let tmpl = v8::FunctionTemplate::builder(yield_control_callback).build(scope);
        if let (Some(func), Some(key)) = (
            tmpl.get_function(scope),
            v8::String::new(scope, "yield_control"),
        ) {
            global.set(scope, key.into(), func.into());
        }
    }

    let v8_init_ms = init_started.elapsed().as_secs_f64() * 1000.0;
    control.set_v8_init_ms(v8_init_ms);

    // 7. Compile and evaluate the user body in the runtime-owned async wrapper.
    // If a model supplied another async IIFE, await it so its sub-calls remain
    // live until the returned promise settles.
    let wrapped = build_wrapped_script(code);
    let top_promise_global = {
        let tc = pin!(v8::TryCatch::new(scope));
        let mut tc = tc.init();
        let Some(src) = v8::String::new(&tc, &wrapped) else {
            let peak = sample_heap_peak(&mut tc, control);
            return SessionOutcome {
                ok: false,
                return_value_json: None,
                error_name: Some("SyntaxError".to_string()),
                error_message: Some("Script source exceeds V8 string limit".to_string()),
                error_stack: None,
                oom_terminated: control.oom_terminated.load(Ordering::SeqCst),
                v8_init_ms,
                v8_heap_peak_bytes: peak,
                unawaited_store_ops: false,
            };
        };
        let compiled = v8::Script::compile(&mut tc, src, None);
        let Some(script) = compiled else {
            let peak = sample_heap_peak(&mut tc, control);
            let msg = tc.message();
            let (name, message, stack) = tc
                .exception()
                .map(|e| extract_exception_info(&mut tc, e, msg))
                .unwrap_or_else(|| ("SyntaxError".to_string(), "Compilation failed".to_string(), None));
            return SessionOutcome {
                ok: false,
                return_value_json: None,
                error_name: Some(name),
                error_message: Some(message),
                error_stack: stack,
                oom_terminated: control.oom_terminated.load(Ordering::SeqCst),
                v8_init_ms,
                v8_heap_peak_bytes: peak,
                unawaited_store_ops: false,
            };
        };

        let result = script.run(&mut tc);
        if tc.has_terminated() || control.oom_terminated.load(Ordering::SeqCst) {
            let oom = control.oom_terminated.load(Ordering::SeqCst);
            let peak = sample_heap_peak(&mut tc, control);
            return terminated_outcome(oom, memory_limit_bytes, control, v8_init_ms, peak);
        }
        let Some(val) = result else {
            let peak = sample_heap_peak(&mut tc, control);
            let msg = tc.message();
            let (name, message, stack) = tc
                .exception()
                .map(|e| extract_exception_info(&mut tc, e, msg))
                .unwrap_or_else(|| ("Error".to_string(), "Execution failed".to_string(), None));
            return SessionOutcome {
                ok: false,
                return_value_json: None,
                error_name: Some(name),
                error_message: Some(message),
                error_stack: stack,
                oom_terminated: false,
                v8_init_ms,
                v8_heap_peak_bytes: peak,
                unawaited_store_ops: false,
            };
        };
        tc.perform_microtask_checkpoint();
        if tc.has_terminated() || control.oom_terminated.load(Ordering::SeqCst) {
            let oom = control.oom_terminated.load(Ordering::SeqCst);
            let peak = sample_heap_peak(&mut tc, control);
            return terminated_outcome(oom, memory_limit_bytes, control, v8_init_ms, peak);
        }
        let Ok(promise) = v8::Local::<v8::Promise>::try_from(val) else {
            let peak = sample_heap_peak(&mut tc, control);
            return SessionOutcome {
                ok: false,
                return_value_json: None,
                error_name: Some("Error".to_string()),
                error_message: Some("Async IIFE did not return a Promise".to_string()),
                error_stack: None,
                oom_terminated: false,
                v8_init_ms,
                v8_heap_peak_bytes: peak,
                unawaited_store_ops: false,
            };
        };
        v8::Global::new(&tc, promise)
    };

    // 7. Main event/command loop (V8 thread holds NO Python GIL while running or waiting).
    loop {
        // Flush any buffered outgoing events to Python asyncio loop.
        let outgoing = {
            let state = scope
                .get_slot_mut::<BridgeState>()
                .expect("BridgeState missing");
            std::mem::take(&mut state.outgoing)
        };
        if !outgoing.is_empty() {
            emit_events(outgoing);
        }

        let peak = sample_heap_peak(scope, control);
        if control.oom_terminated.load(Ordering::SeqCst) {
            return terminated_outcome(true, memory_limit_bytes, control, v8_init_ms, peak);
        }
        if control.cancelled.load(Ordering::SeqCst) {
            return terminated_outcome(false, memory_limit_bytes, control, v8_init_ms, peak);
        }

        let promise_local = v8::Local::new(scope, &top_promise_global);
        match promise_local.state() {
            v8::PromiseState::Fulfilled => {
                let has_unawaited_store_ops = scope
                    .get_slot::<BridgeState>()
                    .map(|state| state.resolvers.keys().any(|key| key.starts_with("kv_")))
                    .unwrap_or(false);
                if has_unawaited_store_ops {
                    return SessionOutcome {
                        ok: false,
                        return_value_json: None,
                        error_name: Some("TypeError".to_string()),
                        error_message: Some(
                            "[PTC_STORE_INVALID_INPUT] Script returned with pending unawaited store()/load() promise(s); always await store() and load() before returning.".to_string(),
                        ),
                        error_stack: None,
                        oom_terminated: false,
                        v8_init_ms,
                        v8_heap_peak_bytes: peak,
                        unawaited_store_ops: true,
                    };
                }
                let res = promise_local.result(scope);
                let return_value_json = if res.is_undefined() {
                    None
                } else {
                    let tc = pin!(v8::TryCatch::new(scope));
                    let mut tc = tc.init();
                    v8::json::stringify(&mut tc, res)
                        .map(|s| s.to_rust_string_lossy(&tc))
                        .or_else(|| res.to_string(&tc).map(|s| serde_json::json!(s.to_rust_string_lossy(&tc)).to_string()))
                };
                return SessionOutcome {
                    ok: true,
                    return_value_json,
                    error_name: None,
                    error_message: None,
                    error_stack: None,
                    oom_terminated: false,
                    v8_init_ms,
                    v8_heap_peak_bytes: peak,
                    unawaited_store_ops: false,
                };
            }
            v8::PromiseState::Rejected => {
                let exc = promise_local.result(scope);
                let (name, message, stack) = extract_exception_info(scope, exc, None);
                return SessionOutcome {
                    ok: false,
                    return_value_json: None,
                    error_name: Some(name),
                    error_message: Some(message),
                    error_stack: stack,
                    oom_terminated: false,
                    v8_init_ms,
                    v8_heap_peak_bytes: peak,
                    unawaited_store_ops: false,
                };
            }
            v8::PromiseState::Pending => {
                let pending_count = scope
                    .get_slot::<BridgeState>()
                    .map(|s| s.resolvers.len())
                    .unwrap_or(0);
                if pending_count == 0 {
                    return SessionOutcome {
                        ok: false,
                        return_value_json: None,
                        error_name: Some("DeadlockError".to_string()),
                        error_message: Some(
                            "Script top-level Promise is permanently pending with no active tool calls"
                                .to_string(),
                        ),
                        error_stack: None,
                        oom_terminated: false,
                        v8_init_ms,
                        v8_heap_peak_bytes: peak,
                        unawaited_store_ops: false,
                    };
                }
            }
        }

        // Block waiting for the next HostCommand (0% CPU, zero GIL held).
        match cmd_rx.recv() {
            Ok(HostCommand::ToolResult {
                call_id,
                ok,
                result_json,
                error,
            }) => {
                let tc = pin!(v8::TryCatch::new(scope));
                let mut tc = tc.init();
                settle_tool_result(&mut tc, &call_id, ok, result_json, error);
                tc.perform_microtask_checkpoint();
                if tc.has_terminated() || control.oom_terminated.load(Ordering::SeqCst) {
                    let oom = control.oom_terminated.load(Ordering::SeqCst);
                    let peak = sample_heap_peak(&mut tc, control);
                    return terminated_outcome(oom, memory_limit_bytes, control, v8_init_ms, peak);
                }
            }
            Ok(HostCommand::StoreResult {
                call_id,
                ok,
                found,
                value_json,
                error_code,
                error_name,
                error_message,
            }) => {
                let tc = pin!(v8::TryCatch::new(scope));
                let mut tc = tc.init();
                settle_store_result(
                    &mut tc,
                    &call_id,
                    ok,
                    found,
                    value_json,
                    error_code,
                    error_name,
                    error_message,
                );
                tc.perform_microtask_checkpoint();
                if tc.has_terminated() || control.oom_terminated.load(Ordering::SeqCst) {
                    let oom = control.oom_terminated.load(Ordering::SeqCst);
                    let peak = sample_heap_peak(&mut tc, control);
                    return terminated_outcome(oom, memory_limit_bytes, control, v8_init_ms, peak);
                }
            }
            Ok(HostCommand::Cancel { reason }) => {
                control.terminate_execution(reason);
                let peak = sample_heap_peak(scope, control);
                return terminated_outcome(false, memory_limit_bytes, control, v8_init_ms, peak);
            }
            Err(_) => {
                let peak = sample_heap_peak(scope, control);
                return terminated_outcome(false, memory_limit_bytes, control, v8_init_ms, peak);
            }
        }
    }
}

fn terminated_outcome(
    oom: bool,
    memory_limit_bytes: usize,
    control: &SessionControl,
    v8_init_ms: f64,
    peak: usize,
) -> SessionOutcome {
    if oom {
        let mb = memory_limit_bytes / (1024 * 1024);
        return SessionOutcome {
            ok: false,
            return_value_json: None,
            error_name: Some("MemoryLimitError".to_string()),
            error_message: Some(format!("JavaScript heap exceeded {mb}MB limit")),
            error_stack: None,
            oom_terminated: true,
            v8_init_ms,
            v8_heap_peak_bytes: peak,
            unawaited_store_ops: false,
        };
    }
    let reason = control
        .cancel_reason
        .lock()
        .ok()
        .and_then(|g| g.clone())
        .unwrap_or_else(|| "cancelled".to_string());
    SessionOutcome {
        ok: false,
        return_value_json: None,
        error_name: Some("CancelledError".to_string()),
        error_message: Some(format!("Script execution terminated ({reason})")),
        error_stack: None,
        oom_terminated: false,
        v8_init_ms,
        v8_heap_peak_bytes: peak,
        unawaited_store_ops: false,
    }
}
