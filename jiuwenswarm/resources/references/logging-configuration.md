# 日志配置指南

JiuwenSwarm 有两套互相独立的日志，配置位置不同：

| 日志 | 内容 | 配置位置 |
|---|---|---|
| 应用层日志 | gateway、channel、agent_server 等组件 | `<数据根>/config/config.yaml` 的 `logging:` 段 |
| 框架层日志 | OpenJiuwen（agent-core）的 LLM、工具、团队、会话等模块 | `<数据根>/config/logging.yaml`（可选） |

`<数据根>` 默认为 `~/.jiuwenswarm`，设置了 `JIUWENSWARM_DATA_DIR` 时以它为准。两处配置都在进程启动时读取，修改后需要重启服务。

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

> 不要拷贝 `resources/logging.yaml`。它缺少由代码补充的日志目录，原样加载时会写到进程工作目录下的 `./logs/`。

## 3. 加载规则

框架层日志按以下顺序取配置，前一项命中就不再看后面的：

1. 企业版下发了合法的 `harness` 日志级别：使用内置默认值，根级别取下发值，不读用户的 `logging.yaml`。Worker 启动早期尚未取得下发值，此时仍会先加载用户配置。
2. `<数据根>/config/logging.yaml` 存在：原样加载，不与内置默认值合并。
3. 都没有：使用 `resources/logging.yaml`。

### 3.1 默认行为

内置默认值是各进程的公共部分，以下字段由代码按进程补充：

| 阶段 | `log_path` | `log_file` | `output` |
|---|---|---|---|
| Front | `<数据根>/logs/core/` | `run/jiuwen.log` | 仅文件 |
| Worker 启动早期 | `<数据根>/logs/core/` | `jiuwen.log` | 控制台 + 文件 |
| Worker 就绪后 | `<home>/.jiuwenswarm/logs/` | `run/jiuwen.log` | 控制台 + 文件 |

Worker 在后台预加载 SDK 期间会临时改为只输出到控制台（`INFO`），就绪后由上表最后一行或用户配置取代。

`<home>` 依次取 `JIUWENSWARM_HOME`、`JIUWENSWARM_DATA_DIR`、`HOME`。

没有企业版下发级别时，Worker 就绪后还会做两件事：

- 把当时已创建的框架 logger 压到 `CRITICAL`，`common` 随后恢复为 `INFO`。之后才创建的模块 logger 使用默认的 `INFO`。
- 把权限相关日志写到 `<数据根>/logs/permissions.log`。

### 3.2 自定义后的差异

使用自己的 `logging.yaml` 后，级别和输出完全由该文件决定，因此：

- Worker 不再把框架 logger 压到 `CRITICAL`，日志量可能明显增加。
- Worker 不再单独配置 `permissions.log`。
- Front 和 Worker 读取同一份文件，会写入同一组日志文件。文件中可用 `{process.id}` 区分来源。

### 3.3 配置有误时

| 阶段 | 行为 |
|---|---|
| Front | 打印 `openjiuwen logging.yaml config failed`，退回内置默认值 |
| Worker 启动早期 | 打印 `failed to load ... using built-in config`，退回内置默认值 |
| Worker 就绪阶段 | 打印 `[Worker] openjiuwen logging.yaml config failed`，退回内置默认值 |

配置有误不会阻止服务启动，但整份自定义配置都不生效，行为与 [3.1](#31-默认行为) 相同。修改后建议先按[第 7 节](#7-校验与排查)校验。

## 4. loguru 后端（推荐）

`backend: loguru` 可以定义多个输出目标，并按模块分流。

```yaml
logging:
  backend: loguru
  defaults:
    level: INFO
  sinks:
    app:
      target: ~/.jiuwenswarm/logs/core/jiuwen.log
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

在 `<数据根>/config/config.yaml` 中设置：

```yaml
logging:
  level: INFO           # 其他项的缺省级别
  console_level: INFO   # 控制台，可用环境变量 LOG_LEVEL 覆盖
  gateway: INFO
  channel: INFO
  agent_server: INFO
  full: INFO            # 汇总日志 full.log
```
