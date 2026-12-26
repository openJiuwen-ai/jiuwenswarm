// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

//! Bounded ArrayBuffer allocator enforcing an off-heap memory quota per Isolate.

use std::alloc::{alloc, alloc_zeroed, dealloc, Layout};
use std::ffi::c_void;
use std::ptr::null_mut;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::Arc;

struct BoundedAllocatorState {
    limit_bytes: usize,
    allocated_bytes: AtomicUsize,
    quota_rejected: Arc<AtomicBool>,
}

impl BoundedAllocatorState {
    fn new(limit_bytes: usize, quota_rejected: Arc<AtomicBool>) -> Self {
        Self {
            limit_bytes,
            allocated_bytes: AtomicUsize::new(0),
            quota_rejected,
        }
    }

    fn try_reserve(&self, len: usize) -> bool {
        if len == 0 {
            return true;
        }
        let mut current = self.allocated_bytes.load(Ordering::Relaxed);
        loop {
            let next = match current.checked_add(len) {
                Some(v) if v <= self.limit_bytes => v,
                _ => {
                    self.quota_rejected.store(true, Ordering::SeqCst);
                    return false;
                }
            };
            match self.allocated_bytes.compare_exchange_weak(
                current,
                next,
                Ordering::SeqCst,
                Ordering::Relaxed,
            ) {
                Ok(_) => {
                    self.quota_rejected.store(false, Ordering::SeqCst);
                    return true;
                }
                Err(actual) => current = actual,
            }
        }
    }

    fn release(&self, len: usize) {
        if len > 0 {
            self.allocated_bytes.fetch_sub(len, Ordering::SeqCst);
        }
    }
}

unsafe extern "C" fn allocate_zeroed(state: &BoundedAllocatorState, len: usize) -> *mut c_void {
    if !state.try_reserve(len) {
        return null_mut();
    }
    if len == 0 {
        return std::ptr::NonNull::<u8>::dangling().as_ptr().cast::<c_void>();
    }
    let Ok(layout) = Layout::from_size_align(len, 16) else {
        state.release(len);
        return null_mut();
    };
    let ptr = alloc_zeroed(layout);
    if ptr.is_null() {
        state.release(len);
        return null_mut();
    }
    ptr.cast::<c_void>()
}

unsafe extern "C" fn allocate_uninitialized(
    state: &BoundedAllocatorState,
    len: usize,
) -> *mut c_void {
    if !state.try_reserve(len) {
        return null_mut();
    }
    if len == 0 {
        return std::ptr::NonNull::<u8>::dangling().as_ptr().cast::<c_void>();
    }
    let Ok(layout) = Layout::from_size_align(len, 16) else {
        state.release(len);
        return null_mut();
    };
    let ptr = alloc(layout);
    if ptr.is_null() {
        state.release(len);
        return null_mut();
    }
    ptr.cast::<c_void>()
}

unsafe extern "C" fn free_mem(state: &BoundedAllocatorState, ptr: *mut c_void, len: usize) {
    if len > 0 && !ptr.is_null() {
        if let Ok(layout) = Layout::from_size_align(len, 16) {
            dealloc(ptr.cast::<u8>(), layout);
        }
    }
    state.release(len);
}

unsafe extern "C" fn drop_allocator(state: *const BoundedAllocatorState) {
    drop(Arc::from_raw(state));
}

static BOUNDED_VTABLE: v8::RustAllocatorVtable<BoundedAllocatorState> =
    v8::RustAllocatorVtable {
        allocate: allocate_zeroed,
        allocate_uninitialized,
        free: free_mem,
        drop: drop_allocator,
    };

/// Create a per-Isolate V8 `ArrayBuffer::Allocator` bounded to `limit_bytes`,
/// returning both the allocator and a shared flag set whenever a reservation is refused.
pub fn make_bounded_array_buffer_allocator(
    limit_bytes: usize,
) -> (v8::UniqueRef<v8::Allocator>, Arc<AtomicBool>) {
    let quota_rejected = Arc::new(AtomicBool::new(false));
    let state = Arc::new(BoundedAllocatorState::new(
        limit_bytes,
        Arc::clone(&quota_rejected),
    ));
    let allocator = unsafe { v8::new_rust_allocator(Arc::into_raw(state), &BOUNDED_VTABLE) };
    (allocator, quota_rejected)
}
