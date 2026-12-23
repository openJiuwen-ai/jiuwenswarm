# 日志配置指南

JiuwenSwarm 使用 `config/config.yaml` 配置服务日志的级别和存放位置。OpenJiuwen 框架支持通过 `config/logging.yaml` 单独设置日志格式和输出目标。

| 日志 | 内容 | 配置位置 |
|---|---|---|
| 服务日志 | 各服务的日志目录及可配置文件的级别 | `<数据目录>/config/config.yaml` 的 `logging` 段 |
| 框架日志 | OpenJiuwen 的 LLM、工具、团队和会话等模块 | `<数据目录>/config/logging.yaml`（可选） |

数据目录默认是 `~/.jiuwenswarm`。设置 `JIUWENSWARM_DATA_DIR` 时使用该变量指定的目录。保存日志配置后重启相关服务。

## 1. 相关文件

| 文件 | 作用 |
|---|---|
| [`resources/logging.yaml`](../logging.yaml) | 框架层日志的内置默认值，没有用户配置时使用 |
| [`resources/logging.example.yaml`](../logging.example.yaml) | 自定义配置示例，程序不读取 |
| `<数据根>/config/logging.yaml` | 用户自定义配置，初始化时不会自动创建 |

## 2. 快速开始

在源码仓库根目录执行（安装包用户从 `jiuwenswarm` 包的 `resources/` 目录拷贝）：

```bash
cp jiuwenswarm/resources/logging.example.yaml ~/.jiuwenswarm/config/logging.yaml
```

修改后重启服务。要恢复默认行为，删除 `<数据根>/config/logging.yaml` 并重启。

自定义配置从 `logging.example.yaml` 开始。该示例包含文件输出路径。`resources/logging.yaml` 提供内置值，日志路径由服务进程补充。

## 3. 加载规则

框架日志按以下优先级选择配置。

1. 企业版配置了有效的 Harness 级别时，服务采用内置配置，并将框架根级别设为管理员指定的值。
2. 提供 `<数据目录>/config/logging.yaml` 时，服务加载该框架配置。
3. 其余情况使用 `resources/logging.yaml` 的内置配置。

### 3.1 默认行为

各服务使用以下默认目录、通用日志文件和输出目标。路径从数据目录起算。

| 阶段 | `log_path` | `log_file` | `output` |
|---|---|---|---|
| AgentServer | `logs/server/` | `agent_server.log` | 文件 |
| Worker | `logs/worker/` | `jiuwen.log` | 控制台和文件 |
| 网页服务 | `logs/channel/web/` | `jiuwen.log` | 控制台和文件 |

Worker 在后台预加载 SDK 时将日志输出到控制台。在内置配置下，权限检查结果写入 `logs/server/permissions.log`。目录和文件级别的设置见[日志指南](../../../docs/zh/日志.md#5-日志配置)。

### 3.2 自定义配置

多个进程可以读取同一份 `logging.yaml`。使用 Loguru 时，可在 `format` 中加入 `{process.id}`，以识别每条记录的来源。

### 3.3 配置有误时

自定义配置加载失败时，服务记录 `openjiuwen logging.yaml config failed`，并使用 [内置默认配置](#31-默认行为)。配置校验方法见[第 7 节](#7-校验与排查)。

## 4. loguru 后端（推荐）

`backend: loguru` 可以定义多个输出目标，并按模块分流。

```yaml
logging:
  backend: loguru
  defaults:
    level: INFO
  sinks:
    app:
      target: ~/.jiuwenswarm/logs/framework/jiuwen.log
      level: DEBUG
      rotation: 100 MB
      retention: 14 days
  routes:
    "*": [app]
  loggers:
    llm:
      level: DEBUG
```

顶层只接受以下字段：

| 字段 | 必填 | 说明 |
|---|---|---|
| `backend` | 是 | 固定为 `loguru`；省略时按 `default` 后端解析 |
| `level` | 否 | `defaults.level` 的备选写法，两者都有时以 `defaults.level` 为准 |
| `defaults` | 否 | 模块级别和 sink 选项的缺省值 |
| `sinks` | 是 | 输出目标，名称自定，不能为空 |
| `routes` | 是 | 模块名到 sink 名列表的映射，不能为空 |
| `loggers` | 否 | 按模块覆盖级别，每项只支持 `level` |

### 4.1 sinks

| 字段 | 说明 |
|---|---|
| `target` | 必填。`stdout`、`stderr` 或文件路径。支持 `~`，不展开环境变量；相对路径按进程工作目录解析 |
| `level` | 该目标接收的最低级别 |
| `format` | loguru 格式串，可用字段见下表 |
| `serialize` | `true` 时输出 JSON |
| `serialize_mode` | `loguru`（默认，loguru 原生 JSON）或 `event`（结构化事件），仅在 `serialize: true` 时有效 |
| `colorize` | 是否输出颜色 |
| `enqueue` | 是否由后台线程写入 |
| `rotation` | 轮转条件，如 `100 MB`、`1 day`、`00:00` |
| `retention` | 归档保留时间或数量，如 `14 days`、`10` |
| `compression` | 归档压缩格式，如 `gz`、`zip` |
| `encoding` | 文件编码，建议 `utf-8` |
| `catch` | 是否吞掉写日志时的异常 |
| `backtrace` | 是否输出扩展的异常堆栈 |
| `diagnose` | 是否在堆栈中显示变量值；可能泄露敏感信息，生产环境应为 `false` |

`format` 除 loguru 自带的 `{time}`、`{level}`、`{message}`、`{line}`、`{process.id}` 外，还可以使用：

| 字段 | 含义 |
|---|---|
| `{extra[log_type]}` | 模块名（`performance` 显示为 `perf`） |
| `{extra[trace_id]}` | 会话 / 追踪 ID |
| `{extra[member_id]}` | 团队成员 ID，非团队场景为空 |
| `{extra[short_path]}` | 源文件的末两级路径 |
| `{extra[rendered_message]}` | 附带结构化事件文本的消息 |

### 4.2 routes

- 键是[模块名](#6-模块名)，值是 sink 名列表，引用的 sink 必须已定义。
- `"*"` 匹配没有单独列出的模块，需要加引号。建议始终保留，否则未列出的模块创建 logger 时会报错。
- 单独列出的模块不再叠加 `"*"` 的目标。

### 4.3 级别如何生效

一条日志要同时通过两道过滤才会输出：

1. 模块级别：`loggers.<模块>.level`，没有则用 `defaults.level`。
2. sink 级别：`sinks.<名称>.level`，没有则用 `defaults.level`。

例如要看 `llm` 的 DEBUG 日志，`loggers.llm.level` 和对应 sink 的 `level` 都要是 `DEBUG`。建议把文件 sink 设为 `DEBUG`，用 `loggers` 控制各模块。

## 5. default 后端

`backend: default` 使用 Python 标准库 `logging`。`common`、`interface`、`prompt_builder`、`performance` 以外的模块各写一个 `<log_path>/<模块名>.log`。

```yaml
logging:
  backend: default
  level: INFO
  log_path: /var/log/jiuwenswarm/core/
  log_file: run/jiuwen.log
  output: [console, file]
  loggers:
    llm:
      level: DEBUG
```

| 字段 | 默认值 | 说明 |
|---|---|---|
| `level` | `INFO` | 根级别 |
| `loggers.<模块>.level` | 无 | 按模块覆盖级别 |
| `log_path` | `./logs/` | 日志目录，请写绝对路径 |
| `log_file` | `run/jiuwen.log` | `common` 模块的日志文件 |
| `interface_log_file` | `interface/jiuwen_interface.log` | `interface` 模块的日志文件 |
| `prompt_builder_interface_log_file` | `interface/jiuwen_prompt_builder_interface.log` | `prompt_builder` 模块的日志文件 |
| `performance_log_file` | `performance/jiuwen_performance.log` | `performance` 模块的日志文件 |
| `output` | `[console, file]` | `common` 及其他模块的输出目标 |
| `interface_output` | `[console, file]` | `interface`、`prompt_builder` 的输出目标 |
| `performance_output` | `[console, file]` | `performance` 的输出目标 |
| `format` | `%(asctime)s \| %(log_type)s \| %(trace_id)s \| %(levelname)s \| %(message)s` | 标准库格式串 |
| `structured_output_format` | `json` | 结构化事件的输出格式：`json` 或 `text` |
| `max_bytes` | `20971520` | 单文件大小上限；超过 100 MB 或不大于 0 时按 100 MB 处理 |
| `backup_count` | `20` | 归档文件数量 |
| `log_file_pattern` | 无 | 日志文件命名模式，支持 `{name}`、`{pid}`、`{timestamp}` 等 |
| `backup_file_pattern` | `{baseFilename}.{index}` | 归档文件命名模式 |
| `propagate` | `true` | 可以填写，但当前版本不会传给 logger，修改无效 |

`interface_output` 和 `performance_output` 不继承 `output`，要关闭控制台输出时三项都要改。

## 6. 模块名

以下名称可用于 `routes`（仅 loguru）和 `loggers`：

| 分类 | 模块 |
|---|---|
| 通用 | `common`、`interface`、`prompt_builder`、`performance` |
| 智能体与执行 | `agent`、`multi_agent`、`team`、`workflow`、`session`、`controller`、`runner`、`sys_operation` |
| 模型与工具 | `llm`、`tool`、`prompt`、`mcp`、`operator` |
| 记忆与检索 | `memory`、`retrieval`、`context_engine`、`store`、`graph` |
| 安全与服务 | `security`、`server` |

模块名写错不会报错，只是不生效。级别可取 `DEBUG`、`INFO`、`WARNING`（或 `WARN`）、`ERROR`、`CRITICAL`；写成其他值也不会报错，会按默认级别处理。

## 7. 校验与排查

重启前先校验（在 JiuwenSwarm 的 Python 环境中执行）：

```bash
python -c "import os; from openjiuwen.core.common.logging.log_config import LogConfig; LogConfig(os.path.expanduser('~/.jiuwenswarm/config/logging.yaml')); print('ok')"
```

| 现象 | 检查 |
|---|---|
| 报 `unsupported keys` | 字段拼写错误，或混用了两种后端的字段 |
| 报 `missing 'logging' section` | 顶层缺少 `logging:` |
| 报 `references unknown sink` | `routes` 引用了未定义的 sink |
| 看不到 DEBUG 日志 | 模块级别和 sink 级别是否都放开，见 [4.3](#43-级别如何生效) |
| 日志写到了意外的目录 | `target` 或 `log_path` 是否为相对路径；`log_path` 不支持 `~` |
| 修改后没有变化 | 是否已重启；启动日志中是否有 [3.3](#33-配置有误时) 的告警；企业版是否下发了 `harness` 级别 |
| gateway 等应用日志级别没变 | 应修改 `config.yaml` 的 `logging:` 段 |

## 8. 应用层日志

在 `<数据目录>/config/config.yaml` 的 `logging` 段设置日志根目录、服务目录、控制台级别和单文件级别。完整配置项和用法见[日志指南](../../../docs/zh/日志.md#5-日志配置)。
