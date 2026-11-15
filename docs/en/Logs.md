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
   │  ├─ permissions.log                    Permission check results
   │  └─ faulthandler-agentserver.log       Thread stacks captured on an AgentServer crash
   ├─ worker/                               Agent execution processes
   │  ├─ jiuwen.log
   │  ├─ llm.log
   │  ├─ session.log
   │  ├─ runner.log
   │  ├─ server.log
   │  ├─ team.log
   │  ├─ sys_operation.log
   │  ├─ tool.log
   │  ├─ memory.log
   │  ├─ context_engine.log
   │  ├─ harness_providers.log
   │  ├─ jiuwen_memory.log
   │  ├─ security.log
   │  ├─ moa_jev.log
   │  ├─ moa_reference.log
   │  └─ worker-<PID>-<time>.fault.log      Thread stacks captured on a Worker crash or stall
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
   ├─ runtime/                              Shared Runtime
   │  └─ openjiuwen_runtime.log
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

`gateway/gateway.log` records JiuwenSwarm gateway activity. `gateway/agent_gateway/` holds the Gateway package's component logs. Its `full.log` aggregates records from the package's other components.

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

### 1.5 Worker Output and Diagnostics (run/worker-logs/)

Worker stderr is written directly to `runtime-worker-<UUID>[-<owner>].stderr.log`; stdout inherits the launching process's output. New Linux/macOS logs include a kernel-derived ownership token to protect other hosts and containers sharing the directory. Every five seconds, stderr rotation checks the application's 20 MiB threshold and retains at most 20 bounded archives. The Worker maintenance thread prunes confirmed closed historical outputs and Supervisor snapshots on its first run and every 60 seconds, protecting files in use or recently modified without delaying Front startup. POSIX mutable files with foreign or unknown ownership are retained outside the cleanup budget. See [Worker output logs](runtime-worker-lifecycle.md#worker-output-logs-and-incident-evidence) for archive names, directory budgets, and copy/truncate limitations.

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

The main application and framework logs use a fixed rotation policy. When a file reaches 20 MiB, it is archived automatically. The most recent archive has the suffix `.1`, as in `gateway.log.1`. Each file retains up to 20 archives and removes the oldest when it reaches the retention limit.

`openjiuwen_runtime.log` and `desktop.log` follow service-specific rotation rules. The frontend development server creates a fresh `ws-dev.log` at startup.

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

Windows named pipes use a dedicated reader thread. Unix domain sockets and loopback TCP establish, authenticate, continuously read, write and close connections on a process-local I/O thread. Heartbeats are answered there even when a stalled business loop receives additional session requests or delivery acknowledgements. Business messages remain ordered in a buffer capped at 256 messages and 64 MiB; exceeding either bound reports an IPC backlog error. Pongs report business-loop age, so a live transport does not hide a sustained stall. A stalled loop still produces a native thread stack dump in Worker stderr after about 25 seconds; off-loop heartbeats do not postpone it. The Supervisor retains its 30-second transport timeout and 180-second sustained-stall restart threshold. When a dispatch is still pending (an in-flight request has not been answered), the heartbeat busy-grace extends the transport-timeout verdict to the 180-second stall window instead of killing at 30 seconds; a heartbeat frame received during that grace resets the timer (the log line `heartbeat busy-grace` marks the window).

The 30-second business-stall warning and 180-second restart log include `business`: the running task, method, request/session/channel/dispatch identifiers, and at most 16 file/line/function locations. Background child tasks inherit diagnostic request identity. Supervisor diagnostic snapshots retain the same data in `worker_stall_context` for correlation with Worker stderr. Parameters, prompts, tool results, local variables and source text are excluded. Unattributed tasks and event-loop callbacks are identified explicitly; other concurrent requests are not named as the cause. Thread isolation cannot guarantee responses while an extension holds the GIL indefinitely or the process cannot be scheduled.

A socket business-buffer overflow emits a separate `[IPC] business receive backlog exceeded` warning with pending message and byte counts, incoming frame size and limits, then follows connection-failure handling. Failed Supervisor diagnostic collection records only the exception type. Snapshot collection, serialization or output failures do not interrupt health checks or recovery.

When retiring a blocked Worker, the Supervisor reserves time within the existing exit deadline to confirm forced termination. It starts the next Worker generation only after confirming that the old process exited.

## 5. Log Configuration

### 5.1 Configuration File

Set `logging` in `config/config.yaml` within the data directory. `level` sets the default threshold for configurable log files and defaults to `INFO`. `console_level` sets the threshold for application logs on the console and inherits `level` when omitted.

```yaml
# Log levels and locations. Restart the affected services after editing.
# Uncomment the settings you need. Paths can be absolute or relative to the data directory.
logging:
  level: INFO          # Default file log level
  console_level: INFO  # Console level, inherits level when omitted. LOG_LEVEL takes precedence.
  # unified_dir: ""    # Log root, defaults to logs/ in the data directory
  # preview_user_content: false  # Disable user content previews, enabled by default
  # full: INFO         # Gateway component aggregate log, agent_gateway/full.log
  # launcher:
  #   dir: ""          # Launcher directory, defaults to <log-root>/launcher/
  # gateway:
  #   dir: ""          # Gateway directory, defaults to <log-root>/gateway/
  #   gateway: INFO    # Gateway activity
  # server:
  #   dir: ""          # AgentServer directory, defaults to <log-root>/server/
  #   agent_server: INFO  # AgentServer activity
  #   permissions: INFO   # Permission checks, inherits agent_server when omitted
  # worker:
  #   dir: ""          # Worker directory, defaults to <log-root>/worker/
  #   jiuwen: INFO     # General OpenJiuwen logs
  #   llm: INFO        # Model calls
  #   session: INFO    # Session management
  #   runner: INFO     # Task execution
  #   server: INFO     # OpenJiuwen services
  #   team: INFO       # Team collaboration
  #   sys_operation: INFO       # System operations
  #   tool: INFO                # Tool calls
  #   memory: INFO              # Framework memory
  #   context_engine: INFO      # Context engine
  #   harness_providers: INFO   # External agent harnesses
  #   jiuwen_memory: INFO       # JiuwenMemory component
  #   security: INFO            # Security module
  #   moa_jev: INFO             # Multi-model collaboration events
  #   moa_reference: INFO       # Multi-model collaboration references
  # channel:
  #   dir: ""          # Channel directory, defaults to <log-root>/channel/
  #   channel: INFO    # Channel activity
  #   jiuwen: INFO     # General framework logs for the web service
  #   ws-dev: INFO     # WebSocket diagnostics for the development server
  #   desktop: INFO    # Desktop application activity
  # runtime:
  #   dir: ""          # Runtime directory, defaults to <log-root>/runtime/
  #   openjiuwen_runtime: INFO  # Runtime component activity
  # video:
  #   dir: ""          # Video and speech directory, defaults to <log-root>/video/
```

To set a file's level, uncomment its directory and file keys and enter a level. For example, set `llm` to `WARNING` under `worker` to keep warnings and higher levels in `llm.log`. `server.permissions` inherits `server.agent_server` when omitted.

Set `preview_user_content` to `false` to replace user text previews in message processing logs with character counts. The environment variable `JIUWENSWARM_LOG_PREVIEW_USER_CONTENT=0` overrides this setting.

`gateway` and `channel` can be directory keys. To set both a location and a file level, put `dir` and the file key of the same name under that directory. `logging.gateway`, `logging.channel`, and `logging.agent_server` also accept a level directly.

Gateway component logs also read `config-gateway.yaml`. If both files set the same option, Gateway components use the value in `config-gateway.yaml`.

Use `config/logging.yaml` to set OpenJiuwen framework log formats and destinations. In the Enterprise edition, the administrator's Harness level takes precedence for framework logs. See the [framework logging configuration guide (Chinese)](../../jiuwenswarm/resources/references/logging-configuration.md) for the available fields and examples.

### 5.2 Environment Variables

`LOG_LEVEL` overrides the console level for application logs. File levels come from the `logging` configuration.

```bash
LOG_LEVEL=DEBUG jiuwenswarm-start
```

`AGENTOS_GATEWAY_LOG_DIR` sets the directory for `gateway.log` and its archives and takes precedence over `logging.gateway.dir`. The service account needs write access to that directory.

Restart the affected services after saving a configuration change. Set environment variables before starting the service.

### 5.3 Changing Where Logs Are Stored

`unified_dir` sets the log root. `launcher`, `gateway`, `server`, `worker`, `channel`, `runtime`, and `video` each support a `dir` setting. `async_dump/` and `link_inventory.txt` are stored under the log root.

```yaml
logging:
  unified_dir: service-logs  # service-logs/ under the data directory
  gateway:
    dir: gateway-logs       # gateway-logs/ under the data directory
    gateway: WARNING        # File level for gateway.log
```

In this example, the gateway uses `gateway-logs/` within the data directory. Other services use their respective subdirectories under `service-logs/`. Paths can be absolute, for example `/var/log/jiuwenswarm` on Linux or `'D:\jiuwenswarm\logs'` on Windows. Paths beginning with `~/` resolve from the user's home directory. Other relative paths resolve from the data directory.

A usable service `dir` takes precedence over the default subdirectory within the log root. If a service directory is unavailable, the service reports it on the console and uses its default subdirectory. If `unified_dir` is unavailable, the log root is `logs/` in the data directory. The Electron desktop app uses `logs/channel/desktop/` in the data directory if its configured path is unavailable. Existing logs stay at their original paths.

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
