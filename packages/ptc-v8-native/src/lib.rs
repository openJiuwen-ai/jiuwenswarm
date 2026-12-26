// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

//! PyO3 entry point for the `jiuwenswarm_ptc_v8` in-process V8 native extension.

mod allocator;
mod bridge;
mod session;
mod v8_engine;

use pyo3::prelude::*;

use crate::session::{NativeExecutionOutcome, NativeV8Session};

/// Idempotently initialize the process-global V8 platform.
#[pyfunction]
fn init_v8_platform(py: Python<'_>) {
    py.allow_threads(v8_engine::init_v8_platform);
}

#[pymodule]
fn jiuwenswarm_ptc_v8(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(init_v8_platform, m)?)?;
    m.add_class::<NativeV8Session>()?;
    m.add_class::<NativeExecutionOutcome>()?;
    Ok(())
}
