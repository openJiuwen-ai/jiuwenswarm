# Logging System

JiuwenSwarm records logs by service. Use them to check service status, investigate request failures, and review permission checks.

## 1. Logging Basics

### 1.1 Storage Location

The default data directory is `~/.jiuwenswarm`. If `JIUWENSWARM_DATA_DIR` is set, JiuwenSwarm uses the directory it specifies. The tree shows the default layout within the data directory. Each file is created when its service, feature, or diagnostic operation uses it.

```text
└─ logs/
   ├─ launcher/                             Launcher
   │  └─ service_exits.jsonl                Service process exit records
   ├─ gateway/                              Gateway
   │  ├─ gateway.log                        Gateway application log
   │  ├─ runtime.log                        Runtime SDK and E2A logs from Gateway
   │  ├─ context_usage.jsonl                Context usage records
   │  ├─ faulthandler-gateway.log           Thread stacks captured on a gateway crash
   │  └─ agent_gateway/                     Gateway component logs
   │     ├─ gateway.log
   │     ├─ channel.log
   │     ├─ agent_server.log
   │     ├─ permissions.log
   │     └─ full.log
   ├─ server/                               AgentServer
   │  ├─ agent_server.log
   │  ├─ runtime.log                        Runtime SDK and E2A logs from Front
   │  ├─ permissions.log                    Permission check results
   │  └─ faulthandler-agentserver.log       Thread stacks captured on an AgentServer crash
   ├─ worker/                               Agent execution processes
   │  ├─ runtime.log                        Runtime SDK and E2A logs from Worker
   │  ├─ jiuwen.log
   │  ├─ agent.log
   │  ├─ multi_agent.log
   │  ├─ workflow.log
   │  ├─ llm.log
   │  ├─ session.log
   │  ├─ controller.log
   │  ├─ runner.log
   │  ├─ server.log
   │  ├─ team.log
   │  ├─ sys_operation.log
   │  ├─ tool.log
   │  ├─ prompt.log
   │  ├─ store.log
   │  ├─ memory.log
   │  ├─ retrieval.log
   │  ├─ context_engine.log
   │  ├─ graph.log
   │  ├─ operator.log
   │  ├─ mcp.log
   │  ├─ harness_providers.log
   │  ├─ jiuwen_memory.log
   │  ├─ security.log
   │  ├─ moa_jev.log
   │  ├─ moa_reference.log
   │  ├─ browser_agent.log
   │  ├─ runtime-worker-<ID>[-<owner>].stderr.log
   │  ├─ latest-worker-error.log
   │  ├─ supervisor-<PID>-<time>.txt
   │  ├─ worker-<PID>-<time>.fault.log      Python stack of the thread that encountered the native fault
   │  └─ worker-<PID>-<time>.fault.log.1    One backup of the last 5 MiB when the fault log exceeds 5 MiB
   ├─ channel/                              Web, command-line, and desktop clients
   │  ├─ channel.log
   │  ├─ web/
   │  │  ├─ jiuwen.log
   │  │  └─ ws-dev.log                      WebSocket diagnostics for the frontend development server
   │  └─ desktop/
   │     ├─ desktop.log
   │     ├─ update_helper.log
   │     ├─ target_mcp_wrapper.log
   │     ├─ workswarm_exe_error.log
   │     ├─ startup-doctor.json             Desktop startup diagnostic results
   │     ├─ startup/
   │     │  └─ <startup-id>/
   │     │     ├─ doctor.json
   │     │     └─ failure-<PID>-<UUID>.json  Child service startup failure details
   │     ├─ child-agent.log
   │     ├─ child-gateway.log
   │     ├─ child-recovery.log
   │     ├─ child-web.log
   │     ├─ electron-main.log
   │     ├─ electron-update.log
   │     ├─ electron-doctor.log
   │     ├─ electron-agent.log
   │     ├─ electron-gateway.log
   │     ├─ electron-workspace-prepare.log
   │     ├─ electron-recovery.log
   │     └─ electron-web.log
   ├─ video/                                Full-duplex video and speech
   │  ├─ duplex-task-trace.jsonl
   │  ├─ duplex-realtime.jsonl
   │  └─ speech.jsonl
   ├─ link_inventory.txt                    Locations and targets of compatibility links
   └─ async_dump/                           Manually triggered diagnostic snapshots
      ├─ app_<PID>_<time>.txt
      ├─ gateway_<PID>_<time>.txt
      ├─ agentserver_<PID>_<time>.txt
      └─ web_<PID>_<time>.txt
```

`gateway/gateway.log` only records messages from `gateway`, `agent_gateway`, and their child loggers. Apart from channel and permission routing, `jiuwenswarm` and its child loggers (including the launcher and shared modules) default to `server/agent_server.log`. `gateway/agent_gateway/` holds the Gateway package's component logs. Its `full.log` aggregates records from the package's other components.

`.jsonl` files store one structured record per line. Startup reports, thread stacks, and diagnostic snapshots help investigate startup failures, crashes, and stalls. See Section 1.5 for Worker stderr and Supervisor diagnostic snapshots.

### 1.2 JiuwenSwarm Application Logs

Application logs are stored by service.

| Log File | Content |
|---------|---------|
| `gateway/gateway.log` | Gateway activity and message handling |
| `channel/channel.log` | Web, command-line, and desktop activity |
| `server/agent_server.log` | AgentServer activity and OpenJiuwen logs from that process |
| `server/permissions.log` | Permission check results |

See Section 5 for directory and log level settings and Section 3 for file rotation.

### 1.3 OpenJiuwen Framework Logs

The Worker writes OpenJiuwen framework logs by category under `logs/worker/`.

| Log File | Content |
|-------------|---------|
| `jiuwen.log` | General logs (the common category) |
| `llm.log` | LLM invocation logs |
| `session.log` | Session management logs |
| `runner.log` | Task runner logs |
| `server.log` | OpenJiuwen service logs |
| `team.log` | Team collaboration logs |
| `sys_operation.log` | System operation logs |
| `tool.log` | Tool invocation logs |
| `memory.log` | Memory system logs |
| `jiuwen_memory.log` | JiuwenMemory component logs |
| `context_engine.log` | Context engine logs |
| `harness_providers.log` | Logs of third-party agent frameworks |
| `security.log`, `moa_jev.log`, `moa_reference.log` | Logs generated by security and multi-model collaboration features when used |

The web service writes general OpenJiuwen logs to `logs/channel/web/jiuwen.log`. Framework logs from the AgentServer process go to `logs/server/agent_server.log`.

### 1.4 Log Content Types

The logging system has two main content types:

#### 1.4.1 General Logs

General logs are categorized by component and record system operation status, error messages, debugging information, etc.:
- Implemented using the standard Python logging module
- Stored in different files based on component types (see Section 1.2)

#### 1.4.2 Audit Logs

Audit logs are not stored under `logs/` in the data directory. There are two kinds:

- **Sandbox operation audit**: The sandbox service (jiuwenbox) records the operations executed in each sandbox, including command execution (`exec_command`) and file transfer (`file_transfer`), and the creation, start, stop and deletion of a sandbox. By default nothing is written to a file. When the sandbox service is started with `--save-logs DIR` (or with the environment variable `JIUWENBOX_SAVE_LOGS_DIR` set), the records go to `DIR/{sandbox_id}-{timestamp}.audit.log`, one JSON object per line. Section 7.1 describes the format.
- **Automatic approval audit**: When automatic approval is enabled together with its audit switch, the outcome of each automatic approval is written as one line to `permission_audit/auto_permission.jsonl` in the data directory, one JSON object per line, without the raw arguments of the tool.

### 1.5 Worker Output and Diagnostics

Worker stderr, `latest-worker-error.log`, and Supervisor snapshots default to `logs/worker/` and follow `logging.worker.dir`. Set `JIUWEN_WORKER_LOG_DIR` to override their directory. Each Worker appends stderr directly to its own file. See [Worker output logs](runtime-worker-lifecycle.md#worker-output-logs-and-incident-evidence) for rotation and retention.

## 2. Viewing Logs

### 2.1 Real-time Log Viewing

Use the `tail` command to view logs in real-time:

```bash
# Follow the AgentServer log
tail -f ~/.jiuwenswarm/logs/server/agent_server.log

# Follow OpenJiuwen's general log in the Worker
tail -f ~/.jiuwenswarm/logs/worker/jiuwen.log
```

### 2.2 Viewing Historical Logs

Use `cat` to view logs:

```bash
# View the permission checks
cat ~/.jiuwenswarm/logs/server/permissions.log
```

### 2.3 Log Searching

Use the `grep` command to search log content. The correlation keys of each line carry the session id, so one session's logs can be selected:

```bash
# Logs of one session
grep 'session_id=<session id>' ~/.jiuwenswarm/logs/server/agent_server.log

# Logs containing "error"
grep -i "error" ~/.jiuwenswarm/logs/worker/jiuwen.log
```

### 2.4 Viewing Audit Logs

```bash
# View audit logs
cat /var/log/jiuwenbox/9284a4bf-870-20260515T112345.audit.log

# View audit logs with jq formatting
jq '.' /var/log/jiuwenbox/9284a4bf-870-20260515T112345.audit.log
```

## 3. Log Rotation Strategy

The defaults for `logging.max_bytes` and `logging.backup_count` in `config/config.yaml` are 20 MiB and 20 archives. A service can override either value. The table uses default paths. Each managed application or framework log has its own size threshold and archive count.

| Configuration | Files governed by these settings |
| --- | --- |
| `logging.launcher` | Managed Core files explicitly configured to write under `launcher/`. The default `service_exits.jsonl` follows the launcher's own rules |
| `logging.gateway` | `gateway/gateway.log`, `gateway/runtime.log`, and the `gateway.log`, `channel.log`, `agent_server.log`, `permissions.log`, and `full.log` files under `gateway/agent_gateway/` |
| `logging.server` | `server/agent_server.log`, `server/permissions.log`, `server/runtime.log`, and Core category logs written to `server/` |
| `logging.worker` | `worker/runtime.log`, Core category logs under `worker/`, `browser_agent.log`, in-process `jiuwen_memory.log`, and raw Worker stderr |
| `logging.channel` | `channel.log`, `web/ws-dev.log`, Core logs such as `web/jiuwen.log`, and `desktop/desktop.log` |

`max_bytes` takes a positive integer in bytes. `backup_count` takes a nonnegative integer. Set it to `0` to disable rotation and keep existing archives. Core uses the local rotation time in archive names, as in `gateway_20261222_090000.log`. Core files placed outside managed directories use the rotation settings in `config/logging.yaml`.

Raw Worker stderr uses the same two settings with a 4-byte minimum threshold and its own rotation procedure. Worker maintenance also uses these settings for its retention budgets for closed output files and Supervisor snapshots. Setting `backup_count: 0` disables this cleanup. Exit records, audio and video diagnostics, crash dumps, and desktop child process output follow their own writers' settings. See [Worker output logs and incident evidence](runtime-worker-lifecycle.md#worker-output-logs-and-incident-evidence).

The frontend development server appends to `channel/web/ws-dev.log` across restarts and rotates it using the channel settings.

## 4. Log System Architecture

### 4.1 Core Modules

- **Log Configuration**: `setup_logger` function in `jiuwenswarm/common/utils.py`
- **Audit Logs**: `jiuwenbox/src/jiuwenbox/server/audit_logger.py`
- **Log Handlers**: OpenJiuwen's logging mechanism (`openjiuwen/core/common/logging`), which creates the file handlers for the main application and framework logs

### 4.2 Log Flow

1. Each module obtains a logger through `logging.getLogger(__name__)`
2. Each log record is assigned to its log by logger name when it is created, and receives the correlation keys of the current request
3. Logs are output to both console and the log file of their category
4. Automatic rotation when log files reach the size limit

### 4.3 Runtime Worker Log Load Protection

The Runtime Worker writes configured Python log handlers on a background thread, preserving their files, levels, filters, and masking rules. This includes SDK loggers created lazily for Team execution, model calls, and resource registration, as well as handlers replaced during reconfiguration. Each record retains the emitting session's context for background filters. The queue holds at most 512 records. When full, it drops new records and reports the cumulative `dropped` count once writing resumes. Normal exit waits up to two seconds for the logging thread, allowing a process whose Runtime cleanup has finished to exit even if the disk remains blocked.

When a handler fails to write or close, the background thread counts failures and reports the operation, handler type, exception type, and count to stderr. Each operation reports its first failure and every 100th failure. Diagnostics omit the original exception message to avoid exposing credentials. An unavailable stderr increments a separate diagnostic failure count.

A log message or exception text longer than 65,536 characters is replaced entirely with `[log payload omitted: ...]` before masking. JSON records use a valid JSON summary containing `log_payload_omitted`. This bounds large-payload work on the business thread. The log limit does not apply to session history. INFO timing records for `llm_stream_output` callbacks keep the first record per source each minute and summarize repeats. DEBUG and WARNING records retain their normal behavior.

Windows named pipes use a dedicated reader thread. Unix domain sockets and loopback TCP establish, authenticate, continuously read, write and close connections on a process-local I/O thread. Heartbeats are answered there even when a stalled business loop receives additional session requests or delivery acknowledgements. Business messages remain ordered in a buffer capped at 256 messages and 64 MiB; exceeding either bound reports an IPC backlog error. Pongs report business-loop age, so a live transport does not hide a sustained stall. Once the loop has stalled for five seconds, heartbeat replies include the active business stack when available. A stalled loop still produces a native thread stack dump in Worker stderr after about 25 seconds; off-loop heartbeats do not postpone it. The Supervisor retains its 30-second transport timeout and 180-second sustained-stall restart threshold. When a dispatch is still pending (an in-flight request has not been answered), the heartbeat busy-grace extends the transport-timeout verdict to the 180-second stall window instead of killing at 30 seconds; a heartbeat frame received during that grace resets the timer (the log line `heartbeat busy-grace` marks the window).

The 30-second business-stall warning and 180-second restart log include `business`: the running task, method, request/session/channel/dispatch identifiers, and at most 16 file/line/function locations. Background child tasks inherit diagnostic request identity. Supervisor diagnostic snapshots retain the same data in `worker_stall_context` for correlation with Worker stderr. Parameters, prompts, tool results, local variables and source text are excluded. Unattributed tasks and event-loop callbacks are identified explicitly; other concurrent requests are not named as the cause. Thread isolation cannot guarantee responses while an extension holds the GIL indefinitely or the process cannot be scheduled.

A socket business-buffer overflow emits a separate `[IPC] business receive backlog exceeded` warning with pending message and byte counts, incoming frame size and limits, then follows connection-failure handling. Failed Supervisor diagnostic collection records only the exception type. Snapshot collection, serialization or output failures do not interrupt health checks or recovery.

When retiring a blocked Worker, the Supervisor reserves time within the existing exit deadline to confirm forced termination. It starts the next Worker generation only after confirming that the old process exited.

## 5. Log Configuration

### 5.1 Configuration File

Set `logging` in `config/config.yaml` within the data directory. The two active settings below are present in the default template. To use an optional setting, uncomment it and its parent keys.

```yaml
logging:
  level: INFO                  # Default minimum level for managed files
  console_level: INFO          # Swarm and Gateway application console level, inherits level when omitted

  # unified_dir: ""            # Defaults to <data dir>/logs
  # max_bytes: 20971520        # Defaults to 20 MiB in bytes
  # backup_count: 20           # Archives per managed file, 0 disables rotation
  # preview_user_content: false  # Enabled by default. Set false to log character counts instead of previews.

  # launcher:
  #   dir: ""                  # Defaults to <log root>/launcher, which holds the exit records
  #   level: INFO              # Default level for managed Core files in this directory
  #   max_bytes: 20971520      # Rotation threshold for managed .log files in this directory
  #   backup_count: 20
  #   files: {}                # Thresholds by name for managed Core files in this directory

  # gateway:
  #   dir: ""                  # Defaults to <log root>/gateway
  #   level: INFO              # Inherits global level when omitted
  #   max_bytes: 20971520      # Inherits global max_bytes when omitted
  #   backup_count: 20         # Inherits global backup_count when omitted
  #   files:
  #     gateway.log: INFO      # Swarm gateway application log and Gateway component's main log
  #     channel.log: INFO      # Gateway's agent_gateway/channel.log
  #     agent_server.log: INFO # Gateway's agent_gateway/agent_server.log
  #     permissions.log: INFO  # Inherits the Gateway agent_server.log level when omitted
  #     full.log: INFO         # Gateway's agent_gateway/full.log
  #     runtime.log: INFO      # Runtime SDK and E2A logs from Gateway

  # server:
  #   dir: ""                  # Defaults to <log root>/server
  #   level: INFO
  #   max_bytes: 20971520
  #   backup_count: 20
  #   files:
  #     agent_server.log: INFO # Front application and Core common logs, plus Worker application logs
  #     permissions.log: INFO  # Inherits this section's agent_server.log level when omitted
  #     runtime.log: INFO      # Runtime SDK and E2A logs from Front

  # worker:
  #   dir: ""                  # Defaults to <log root>/worker, including Worker raw output and diagnostics
  #   level: INFO
  #   max_bytes: 20971520      # Also applies to Worker stderr, with a 4-byte minimum
  #   backup_count: 20
  #   files:
  #     runtime.log: INFO
  #     jiuwen.log: INFO
  #     agent.log: INFO
  #     multi_agent.log: INFO
  #     workflow.log: INFO
  #     session.log: INFO
  #     controller.log: INFO
  #     runner.log: INFO
  #     sys_operation.log: INFO
  #     llm.log: INFO
  #     tool.log: INFO
  #     prompt.log: INFO
  #     store.log: INFO
  #     memory.log: INFO
  #     retrieval.log: INFO
  #     context_engine.log: INFO
  #     graph.log: INFO
  #     operator.log: INFO
  #     mcp.log: INFO
  #     team.log: INFO
  #     security.log: INFO
  #     server.log: INFO
  #     harness_providers.log: INFO
  #     moa_jev.log: INFO
  #     moa_reference.log: INFO
  #     browser_agent.log: INFO
  #     jiuwen_memory.log: INFO

  # channel:
  #   dir: ""                  # Defaults to <log root>/channel, with subdirectories for Web and desktop
  #   level: INFO
  #   max_bytes: 20971520
  #   backup_count: 20
  #   files:
  #     channel.log: INFO
  #     ws-dev.log: INFO       # web/ws-dev.log
  #     jiuwen.log: INFO       # web/jiuwen.log
  #     desktop.log: INFO      # desktop/desktop.log for the Python desktop application

  # video:
  #   dir: ""                  # Defaults to <log root>/video for audio and video diagnostic JSONL
```

- The service's `dir` determines its log directory. If omitted or empty, the service uses its own subdirectory under `unified_dir`. See [section 5.3](#53-changing-where-logs-are-stored) for path resolution and fallback behavior.
- A file uses its setting in `files`, then the service `level`, then the global `level`. File keys take a basename and can omit `.log`. Front writes the OpenJiuwen common category to `server/agent_server.log`. To configure other categories emitted by Front or Web, put the filename under `server.files` or `channel.files`. When `permissions.log` has no specific level, it inherits the `agent_server.log` level for its service. Raw Worker stderr uses the directory and rotation settings.
- The rotation threshold and archive count each fall back to the corresponding global setting. Values under `files` set log levels. See [section 3](#3-log-rotation-strategy) for the files that use these rotation rules. The launcher exit record and the diagnostic JSONL files under `video/` use the respective `dir` settings.

Set `preview_user_content` to `false` to replace user text previews in message processing logs with character counts. The environment variable `JIUWENSWARM_LOG_PREVIEW_USER_CONTENT=0` overrides this setting.

Gateway's component logs and `gateway/runtime.log` read the `logging` section in `config-gateway.yaml` first. Missing settings come from the shared `config.yaml`. Gateway, Front and Worker each write `runtime.log` in their own service directory. Swarm's gateway application log reads the shared `config.yaml`.

In SDK mode, JiuwenMemory selects its file and level when logging is first configured in the process. An explicit `memory.external.jiuwen.sdk.log_level` takes precedence. Restart the affected process to change the path, level, or rotation settings.

Use `config/logging.yaml` to set OpenJiuwen framework log formats and destinations. In the Enterprise edition, the administrator's Harness level takes precedence for framework logs. See the [framework logging configuration guide (Chinese)](../../jiuwenswarm/resources/references/logging-configuration.md) for the available fields and examples.

### 5.2 Environment Variables

`LOG_LEVEL` overrides the console level for application logs. File levels come from the `logging` configuration.

```bash
LOG_LEVEL=DEBUG jiuwenswarm-start
```

`AGENTOS_GATEWAY_LOG_DIR` sets the directory for `gateway.log` and its archives and takes precedence over `logging.gateway.dir`. The service account needs write access to that directory.

Restart the affected services after saving a configuration change. Set environment variables before starting the service.

### 5.3 Changing Where Logs Are Stored

`unified_dir` sets the log root. `launcher`, `gateway`, `server`, `worker`, `channel`, and `video` each support a `dir` setting. `async_dump/` and `link_inventory.txt` are stored under the log root.

```yaml
logging:
  unified_dir: service-logs  # service-logs/ under the data directory
  gateway:
    dir: gateway-logs       # gateway-logs/gateway/ under the data directory
    files:
      gateway.log: WARNING
```

In this example, the gateway uses `gateway-logs/gateway/` within the data directory. The service name is appended when the configured directory does not end in that name. Other services use their respective subdirectories under `service-logs/`. Paths can be absolute, for example `/var/log/jiuwenswarm` on Linux. Paths beginning with `~/` resolve from the user's home directory. Other relative paths resolve from the data directory.

For `logging.unified_dir` and each service's `dir`, double-quoted Windows drive and UNC paths such as `"D:\jiuwenswarm\logs"` and `"\\server\share\logs"` can use bare backslashes as path separators. For Windows relative paths, use single quotes (`'logs\gateway'`), forward slashes (`logs/gateway`), or standard YAML escaping (`"logs\\gateway"`). To use a YAML Unicode escape in a drive or UNC path, escape every backslash used as a separator, for example `"C:\\logs\\\u4e2d"`.

A usable service `dir` takes precedence over the default subdirectory within the log root. If a service directory is unavailable, the service reports it on the console and uses its default subdirectory. If `unified_dir` is unavailable, the log root is `logs/` in the data directory. Electron tries the channel directory, the unified log root, and the default path in that order. Existing logs stay at their original paths.

## 6. Log Levels

JiuwenSwarm supports standard Python logging levels:

| Level | Description |
|------|------|
| DEBUG | Debug information, used for development and debugging |
| INFO | General information, recording normal system operation status |
| WARNING | Warning information, recording potential issues |
| ERROR | Error information, recording system errors |
| CRITICAL | Critical error information, recording system crashes and other serious issues |

## 7. Log Format

The main application and framework logs use five columns separated by ` | `.

```
time with milliseconds | level | logger | correlation keys | message
```

For example:

```
2026-05-19 15:30:45.123 | INFO | jiuwenswarm.app | session_id=web_1a20 request_id=fetch-1 | Service started successfully
```

| Column | Content |
|------|------|
| Time | With milliseconds |
| Level | `INFO`, `WARNING`, `ERROR`, etc. |
| Logger | Name of the module or category that writes the line |
| Correlation keys | The session id and request id of the current request, such as `session_id=... request_id=...`; the column is empty for logs written outside a request |
| Message | The log text |

Use the `session_id` or `request_id` in a log record to find related messages.

```bash
grep 'session_id=<session id>' ~/.jiuwenswarm/logs/server/agent_server.log
```

Sensitive values such as keys and tokens are replaced with `******` before a line is written. The console output uses this format:

```
2026-05-19 15:30:45.123 INFO jiuwenswarm.app: Service started successfully
```

### 7.1 Audit Log Format

Each line of a sandbox operation audit log is one JSON object with four fields: `timestamp`, `event_type`, `sandbox_id` and `details`. An `exec_command` event is written after the command returns; its `details` hold the command, the exit code, the truncated stdout/stderr and the duration:

```json
{"timestamp":"2026-05-19T11:30:00.000000","event_type":"sandbox_created","sandbox_id":"9284a4bf-870","details":{}}
{"timestamp":"2026-05-19T11:30:01.000000","event_type":"sandbox_started","sandbox_id":"9284a4bf-870","details":{}}
```

Each line of an automatic approval audit log is also one JSON object. It records the outcome of one approval (`decision`), its reason (`reason`), the tool name (`tool_name`), the risk tier (`risk_tier`) and the time (`timestamp`), among others, without the raw arguments of the tool.

## 8. Common Issues and Troubleshooting

### 8.1 Large Log Files

**Problem**: Log files grow too quickly and occupy too much disk space

**Solution**:
- Raise the log level to reduce log output (modify `logging.level` in `config.yaml`, or raise the level of one log only; see Section 5.1)
- Periodically clean up archived log files (manual cleanup or scheduled tasks)

### 8.2 No Log Output

**Problem**: Cannot find log files or log content is empty

**Solution**:
- Check if log directory permissions are correct
- Check if log level configuration is too high
- Check if the service is started normally
- When the log location was changed in `config.yaml`, look in the location that was set (see Section 5.3)

### 8.3 Log Garbled Characters

**Problem**: Log files contain garbled characters

**Solution**:
- Ensure system encoding is set correctly (UTF-8 recommended)
- Use text editors that support UTF-8 encoding to view logs

### 8.4 Worker Heartbeat Timeouts and Slow File Reads

For `runtime worker closed`, align Supervisor diagnostics with the same PID's Worker dump. Distinguish the IPC receive age from business-loop stall age. A single thread dump identifies the current stack; it does not measure a 30-second `stat`, import, or YAML call.

Proactive session scans and recommendation-state reads run on an isolated background thread. A tick skips recommendations after waiting 5 seconds. An unfinished read retains the sole work slot, so repeated ticks cannot create more threads. History compression runs only for the 10 most active candidates; directory traversal and history reads check a 4-second budget between operations.

In the Worker, the first Team tool-description scan reads into an isolated snapshot, with an initial wait of at most 50 milliseconds. Slow reads use existing cached values or bundled descriptions until a complete snapshot is ready. Invalidated snapshots cannot overwrite a new run's cache. At most two Team document reads run concurrently, and failed reads retry after 30 seconds. Look for `[SituationReport]` and `[TeamWorkspace]` degradation warnings.

If a background thread cannot start, the optional read degrades as it does when capacity is full and can retry later. The Worker records separate warnings for Team description guard failures and bundled description preload failures. An incompatible SDK cache skips custom document reads until invalidation and preserves existing values or bundled descriptions.

Continuous heartbeat reading for named pipes, Unix domain sockets and loopback TCP, together with queued SDK log sinks, remains independent of the business loop. The 30-second transport timeout and 180-second sustained business-stall restart remain active so the Supervisor can recover a permanently stuck Worker. With pending dispatches, the transport-timeout verdict is deferred to the 180-second stall window (heartbeat busy-grace): a silent-but-busy Worker is only killed after the grace window, while a Worker with no pending dispatches is still killed at 30 seconds.

## 9. Best Practices

1. **Development Environment**: Use DEBUG level to obtain detailed debugging information
2. **Production Environment**: Use INFO or WARNING level to reduce log output
3. **Regular Cleaning**: Regularly clean expired log files to avoid occupying too much disk space
4. **Centralized Management**: Consider using log collection tools (such as ELK Stack) for centralized log management
5. **Sensitive Information**: Be careful with sensitive information that may be included in logs, such as API keys, passwords, etc.

## 10. Related Configuration Files

- Main configuration file `~/.jiuwenswarm/config/config.yaml`
- OpenJiuwen framework logging configuration `~/.jiuwenswarm/config/logging.yaml`
- Environment variable file `~/.jiuwenswarm/config/.env`
- Log system implementation: `jiuwenswarm/common/utils.py`
- Audit log implementation: `jiuwenbox/src/jiuwenbox/server/audit_logger.py`

For more information, see:
- [Configuration](Configuration.md) - system configuration and model provider setup
- [Debug Trace](DebugTrace.md) - per-run debugging trace (complementary to system-level logs)
