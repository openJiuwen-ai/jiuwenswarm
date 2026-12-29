# Preparation and profiling

## Resolve the target

Run `diagnose prepare --format json --lang en` and `diagnose discover --lang en`. The default data root follows `JIUWENSWARM_DATA_DIR`, then `JIUWENSWARM_HOME/.jiuwenswarm`, then the home directory. Supply `--data-dir PATH` for an explicit root. Keep excerpts and identifiers local. Do not load an entire environment file.

Compare the collector's interpreter, module locations and installed versions with the target's startup records or supplied deployment manifest. Record the repository SHA separately. A checkout, editable dependency or package may have changed since startup. Do not infer the running revision from the current HEAD.

Check disk headroom for data, logs, temporary storage and the output volume. Prefer one bounded reproduction. Note warm-up, start/end, concurrency, cancellation and idle recovery in UTC. On a live incident take a snapshot before attempting deep preparation.

## Establish coverage by process and time window

- Read only necessary settings in `config/config.yaml`. Swarm logging, Core logging, session traces and Runtime traces are separate controls. Check rotation, file modification times, actual timestamps and write failures. Empty, stale, filtered and missing records are different conditions.
- Core reads a top-level `logging` mapping from `config/logging.yaml`. Check level, logger overrides, output destinations, path, file pattern and rotation. The helper checks the mapping shape. It cannot certify that Core accepted it. Follow `common/utils.py::configure_openjiuwen_core_logging`, `server/front/sdk_logging.py` and `server/worker/runtime_backend.py::_configure_openjiuwen_logging` under `jiuwenswarm/`. Front can fall back to INFO. Without YAML, later Worker setup can raise existing Core loggers to CRITICAL. A malformed file may fail during Worker initialization. Check startup diagnostics and actual emitted records for each role.
- Check `runtime.log` under the `gateway`, `server`, and `worker` log directories and verify any configured Core destinations. The reader resolves a custom Core `log_path` inside the selected data directory. For an external destination check the actual location first, then pass `--core-log-dir PATH`. Log bounds come from sampled file heads and tails. They describe the observed time range. Gateway honors `AGENTOS_GATEWAY_LOG_DIR`. Worker stderr, startup errors, and Supervisor snapshots use `logs/worker/` by default. The collector follows `logging.worker.dir` and `JIUWEN_WORKER_LOG_DIR` and also reads historical files in `run/worker-logs/`. Verify the collecting environment before analyzing an offline copy.
- `runtime_observability.enabled` governs Front/Worker lifecycle spans in `.trace/runtime/<role>/<run_id>.sqlite3`. The session trajectory data plane records unconditionally; the `trajectory_ui` switches only control the diagnosis entry, and `trajectory_ui.enabled` is a legacy key. Check `trajectory_ui.db_path` and retention. Active work may lack a finished span. Use already recorded information. Starting an in-product diagnosis can invoke a model, persist results and trigger further processing.
- When data is missing, report the minimum change, cost, restart implications and how to revert. An absent historical allocation trace cannot be reconstructed by enabling tracing now.

## Cooperative reproduction

`diagnose prepare --scenario stall --lang en` prints two commands. Review them first. With authorization run the first in the target virtual environment and the second in another terminal. Use absolute paths in a private parent. For example, replace NEW_PATH with a fresh directory name in both commands.

```bash
python -B .agents/skills/jw-diagnose/scripts/probe_launch.py --directory NEW_PATH --seconds 120 --locks
python -B .agents/skills/jw-diagnose/scripts/diagnose.py observe --scenario stall --duration 120 --interval 1 --probe-dir NEW_PATH --lang en
```

- The launcher executes plain `jiuwenswarm-start`. It prepends an isolated sitecustomize directory to the child environment only. It refuses an existing sitecustomize or output directory. No persistent configuration changes or diagnostic network endpoints are required. Normal startup still has its usual side effects. Probe expiry does not stop the application. A resident Worker from an earlier launch cannot inherit these settings.
- Each newly launched supported interpreter publishes a replaceable structural snapshot every half second. Runtime evidence includes loaded package origins, versions where available, interpreter, explicit logger levels and handler destinations, fault handler and tracing state. Check logger propagation and handler filters. A package distribution version alone cannot identify edited source. An enabled fault handler does not guarantee a signal handler. Missing evidence or stale snapshots mean unverified. Confirm with `prepare --probe-dir NEW_PATH --format json` after initialization.
- Choose `--locks` for asyncio lock acquisition tracking, `--ipc` for connection credit counters, or `--heap-interval 30` for Worker allocations. Lock and IPC tracking temporarily wrap specific methods in the target. Frame sampling and loop callback timing perturb scheduling. Heap scans can be expensive. Compare a control run. Avoid combining probes unless needed.
- A probe must match role and PID with birth and be at most three seconds old. Unsupported runtimes, interpreter isolation, startup failures, stalls holding the GIL and permissions can prevent samples. Fall back to OS counters and existing dumps. Use only private probe directories you created and keep their paths, logger destinations and heap artifacts local.

## Escalate selectively

| Level | Use | Constraints |
|---|---|---|
| L0 | Read history, logs, existing dumps and traces | No target changes |
| L1 | External bounded observation via psutil | Verify disk budget and workload impact |
| L2 | CPU samples, thread stacks, async snapshots | Check target birth identity, permissions, platform and pause risk |
| L3 | Heap and allocation tracking, explicit lock instrumentation | Controlled reproduction only. Keep a control run without profiling. |

Check the collector's PATH and `prepare --scenario cpu --format json --lang en` before the test. Verify the installed py-spy binary and version. Never install a missing optional tool automatically. `permission_required` on macOS indicates that the current user will need manual authorization to attach. Preparation only inspects readiness. For an authorized profile of a running process, use [py-spy sampling](stalls.md#py-spy-sampling). The helper generates the complete command once you select the target. Keep the application and diagnostic helper under the normal user account. Do not collect locals.

For Python allocations, plan `PYTHONTRACEMALLOC=5` only in the controlled launch environment and follow [memory analysis](memory.md). For suspected native growth consider a platform-supported Memray capture. Check compatibility, overhead, output privacy and actual process coverage before use. A launch wrapper may entirely miss the resident Worker. Avoid silently changing launch mode, replacing task factories or overriding the Worker's fault timer.
