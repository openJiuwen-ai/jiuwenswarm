# resources 目录索引

本目录存放随包发布的配置模板和内置资源。

## 日志配置

| 路径 | 说明 |
|---|---|
| [references/logging-configuration.md](references/logging-configuration.md) | OpenJiuwen 框架日志的配置字段、输出目标和校验方法 |
| [logging.yaml](logging.yaml) | OpenJiuwen 框架日志的内置配置 |
| [logging.example.yaml](logging.example.yaml) | 框架日志配置示例，可复制到数据目录下的 `config/logging.yaml` |

## 其他配置模板

| 路径 | 说明 |
|---|---|
| [config.yaml](config.yaml) | 主配置模板，`logging` 段包含服务日志的级别和目录设置 |
| [.env.template](.env.template) | 环境变量模板，初始化时拷贝到 `~/.jiuwenswarm/config/.env` |
| [config.team.distributed.leader.yaml](config.team.distributed.leader.yaml) | 分布式团队 leader 节点配置模板 |
| [config.team.distributed.teammate.yaml](config.team.distributed.teammate.yaml) | 分布式团队 teammate 节点配置模板 |
