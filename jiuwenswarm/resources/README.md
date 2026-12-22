# resources 目录索引

本目录存放随包发布的配置模板和内置资源。

## 日志配置

| 路径 | 说明 |
|---|---|
| [references/logging-configuration.md](references/logging-configuration.md) | 日志配置指南：加载规则、字段说明、模块名、校验与排查 |
| [logging.yaml](logging.yaml) | OpenJiuwen 框架日志的内置默认配置，没有用户配置时由程序读取，不要拷贝到用户目录 |
| [logging.example.yaml](logging.example.yaml) | 自定义配置示例，拷贝为 `~/.jiuwenswarm/config/logging.yaml` 后修改 |

## 其他配置模板

| 路径 | 说明 |
|---|---|
| [config.yaml](config.yaml) | 主配置模板，初始化时拷贝到 `~/.jiuwenswarm/config/config.yaml`；应用层日志级别在其 `logging:` 段 |
| [.env.template](.env.template) | 环境变量模板，初始化时拷贝到 `~/.jiuwenswarm/config/.env` |
| [config.team.distributed.leader.yaml](config.team.distributed.leader.yaml) | 分布式团队 leader 节点配置模板 |
| [config.team.distributed.teammate.yaml](config.team.distributed.teammate.yaml) | 分布式团队 teammate 节点配置模板 |
