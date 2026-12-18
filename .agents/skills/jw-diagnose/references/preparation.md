# Preparation and profiling

## Resolve the target

Run `diagnose prepare --format json --lang en` and `diagnose discover --lang en`. The default data root follows `JIUWENSWARM_DATA_DIR`, then `JIUWENSWARM_HOME/.jiuwenswarm`, then the home directory. Supply `--data-dir PATH` for an explicit root. Keep excerpts and identifiers local. Do not load an entire environment file.

Compare the collector's interpreter, module locations and installed versions with the target's startup records or supplied deployment manifest. Record the repository SHA separately. A checkout, editable dependency or package may have changed since startup. Do not infer the running revision from the current HEAD.

Check disk headroom for data, logs, temporary storage and the output volume. Prefer one bounded reproduction. Note warm-up, start/end, concurrency, cancellation and idle recovery in UTC. On a live incident take a snapshot before attempting deep preparation.

## Establish coverage by process and time window

- Read only necessary settings in `config/config.yaml`. Swarm logging, Core logging, session traces and Runtime traces are separate controls. Check rotation, file modification times, actual timestamps and write failures. Empty, stale, filtered and missing records are different conditions.
- Core reads a top-level `logging` mapping from `config/logging.yaml`. Check level, logger overrides, output destinations, path, file pattern and rotation. The helper checks the mapping shape. It cannot certify that Core accepted it. Follow `common/utils.py::configure_openjiuwen_core_logging`, `server/front/sdk_logging.py` and `server/worker/runtime_backend.py::_configure_openjiuwen_logging` under `jiuwenswarm/`. Front can fall back to INFO. Without YAML, later Worker setup can raise existing Core loggers to CRITICAL. A malformed file may fail during Worker initialization. Check startup diagnostics and actual emitted records for each role.
- Check `logs/agent`, `logs/gateway`, `logs/core`, `logs/runtime`, `logs/run` and the configured Core destinations. Pass the verified path via `--core-log-dir PATH` for a custom destination. Gateway honors `AGENTOS_GATEWAY_LOG_DIR`. Worker logs default to `worker-logs` beside the socket or `JIUWEN_WORKER_LOG_DIR`. Verify overrides in the collecting environment before analyzing an offline copy.
- `runtime_observability.enabled` governs Front/Worker lifecycle spans in `.trace/runtime/<role>/<run_id>.sqlite3`. `trajectory_ui.enabled` or `trajectory_ui.diagnosis_enabled` can enable session records. Check `trajectory_ui.db_path` and retention. Active work may lack a finished span. Use already recorded information. Starting an in-product diagnosis can invoke a model, persist results and trigger further processing.
- When data is missing, report the minimum change, cost, restart implications and how to revert. An absent historical allocation trace cannot be reconstructed by enabling tracing now.

## Escalate selectively

| Level | Use | Constraints |
|---|---|---|
| L0 | Read history, logs, existing dumps and traces | No target changes |
| L1 | External bounded observation via psutil | Verify disk budget and workload impact |
| L2 | CPU samples, thread stacks, async snapshots | Check target birth identity, permissions, platform and pause risk |
| L3 | Heap and allocation tracking, explicit lock instrumentation | Controlled reproduction only. Keep a control run without profiling. |

Check tool availability in the correct interpreter. Never install a missing optional tool automatically. Use a profiler's local help for the installed version. If an authorized CPU sample is needed, revalidate the PID and birth immediately beforehand and choose a fresh private output path. For example, `py-spy record --pid PID --duration 10 --rate 50 --format raw --output NEW_PATH`. Avoid collecting locals. Analyze the folded sample file with `diagnose profile --input NEW_PATH --lang en`. A stack share is a fraction of sampled stacks, not wall-clock time.

For Python allocations, plan `PYTHONTRACEMALLOC=5` only in the controlled launch environment and follow [memory analysis](memory.md). For suspected native growth consider a platform-supported Memray capture. Check compatibility, overhead, output privacy and actual process coverage before use. A launch wrapper may entirely miss the resident Worker. Avoid silently changing launch mode, replacing task factories or overriding the Worker's fault timer.
