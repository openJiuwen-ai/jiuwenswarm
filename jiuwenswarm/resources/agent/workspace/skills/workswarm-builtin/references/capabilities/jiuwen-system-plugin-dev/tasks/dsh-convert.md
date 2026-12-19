# 转换 DeepSeek Harness 插件

先确定原插件的实际行为和用户希望保留的功能，再评估 JiuwenSwarm 的实现方式。

## 定位原版

- 已提供源码、ZIP、仓库或发布地址时，直接使用指定来源。
- 只有名称时，先查已安装记录或用户配置的[插件索引](https://deepseek-harness.github.io/deepseek-harness/en/guide/plugin-market)。未找到时，用包名、别名和功能词检索 npm、GitHub 的 `dsh-plugin` 主题或代码仓库。
- 唯一匹配时直接分析。多个候选功能不同且无法判断时，请用户选择。只有介绍或截图时，继续查找对应源码或发布包，仍无法取得时说明缺口。

按版本复用缓存。Git 只取插件目录及必要依赖，npm 只读取元数据和发布包。分析原版无需安装或执行外部代码。

## 分析插件入口

| 文件或字段 | 关注内容 |
| --- | --- |
| `package.json` 的 `dsh.bundle.patch` | 清单路径，常见为 `cordis.patch.yml` |
| 清单的 `insert`、`name`、`config` | 加载的模块、启用条件和配置。仅包含 MCP 配置时，核对服务器地址或启动命令、所需依赖和连接方式 |
| `package.json` 的 `exports` 和 `dsh.client` | `"."` 通常指向后端入口，`"./client"` 指向界面入口。沿 `dsh.client.inject` 查找界面依赖的服务 |
| 实际入口及直接引用的模块 | 触发条件、数据来源、显示位置、交互、失败处理和停用后的清理 |

接口含义不明确时，按版本查阅 [DSH 开发文档](https://deepseek-harness.github.io/deepseek-harness/en/develop/basic/)或[宿主源码](https://github.com/deepseek-ai/deepseek-harness)。

只分析原版时，说明功能和依据后结束。转换时按用户要求保留功能，不能擅自缩小范围。根据实际触发点选择 JiuwenSwarm 运行域，转换依据写入[实现清单](../guides/package-development.md#留下实现依据)。
