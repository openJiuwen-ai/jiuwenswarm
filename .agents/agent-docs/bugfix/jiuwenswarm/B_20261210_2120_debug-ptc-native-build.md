---
id: B_20261210_2120_debug-ptc-native-build
title: PTC-enabled debug startup builds and verifies the native V8 module
type: B
author: yangzequ
author_email: yangzequ1@huawei.com
modules:
  - jiuwenswarm
files:
  - jiuwenswarm/debug_launcher.py
designs: []
design_note: No independent design; follow the native PTC build contract in scripts/build-ptc-v8.psm1.
---

# PTC debug startup builds and verifies the native V8 module

## 现象与影响

With `JIUWENSWARM_PTC_ENABLED=1`, starting the development service using `jiuwenswarm-start debug --skip-build` could skip installing `jiuwenswarm_ptc_v8`. The service started, but the first PTC execution failed during V8 initialization with `ModuleNotFoundError` before JavaScript or tool discovery ran.

## 关联设计与当前契约

There is no independent design document. The existing PTC packaging helper in `scripts/build-ptc-v8.psm1` defines the native build, wheel installation, and import verification steps.

## 根因与修复决策

The debug launcher only synchronized Python dependencies and optionally built the frontend; it did not build the PTC native extension. `--skip-build` only needs to skip the frontend work. When the PTC environment switch is enabled, the launcher now builds the Rust extension with maturin, installs the resulting wheel into `sys.executable`'s environment, verifies `import jiuwenswarm_ptc_v8`, and refuses to start the service if any step fails. With PTC disabled, this native build path is not run.

## 回归证据与适用范围

On Windows with Python 3.14.9, `C:\Users\admin\.jiuwenswarm\.venv`, and `JIUWENSWARM_PTC_ENABLED=1`, `uv run jiuwenswarm-start debug --skip-build` built `jiuwenswarm_ptc_v8-0.1.0-cp311-abi3-win_amd64.whl`, installed it, and printed `C:\Users\admin\.jiuwenswarm\.venv\Lib\site-packages\jiuwenswarm_ptc_v8\__init__.py` from the import verification. The exact standalone import command also succeeded. The service then started with ports 5173, 18092, 19000, and 19001 listening; Web UI returned HTTP 200. PTC-T-03 has not been rerun.

## 防错模式与资料同步

The startup gate now verifies the optional native runtime before spawning background service processes, so missing native dependencies fail in the foreground with a visible error. No current spec changes were needed. This bugfix document is registered in the document indexes.

## 遗留与后续

Run PTC-T-03 against the restarted service; this record does not claim that end-to-end connector calls passed.
