# 源码获取与阅读

系统插件开发需要同时理解设计和真实实现。先按运行方式确定代码位置，再按 domain 选择仓库；
只读取本次事件、Ops、UI、依赖和生命周期涉及的目录，不通读整个仓库。

## 1. 选择正确来源

| 运行方式 | 代码与文档来源 |
| --- | --- |
| 源码运行 | 用户当前运行的 Swarm 仓库；Core、Gateway 使用该环境实际依赖的位置，并补相匹配的源码仓文档 |
| Wheel | 用启动 Swarm 的解释器定位已安装模块；缺少 docs 时从匹配 ref 或下表固定分支获取文档 |
| EXE、DMG | 使用用户指定源码；未指定时从下表固定分支获取，不在 `_internal` 或二进制中搜索源码 |

按运行域选择：

- `agentserver`：Core + Swarm。
- `gateway`：Core + Gateway。
- 两域组合包：Core + Swarm + Gateway。

用户已经指定所需仓库时，只读使用，不切换分支、不覆盖修改。未指定的仓库使用：

| 仓库 | 固定分支 | GitCode | GitHub |
| --- | --- | --- | --- |
| Swarm | `releases/0.2.10` | [openJiuwen/jiuwenswarm](https://gitcode.com/openJiuwen/jiuwenswarm/tree/releases/0.2.10) | [openJiuwen-ai/jiuwenswarm](https://github.com/openJiuwen-ai/jiuwenswarm/tree/releases/0.2.10) |
| Core | `release/v0.1.22` | [openJiuwen/agent-core](https://gitcode.com/openJiuwen/agent-core/tree/release/v0.1.22) | [openJiuwen-ai/agent-core](https://github.com/openJiuwen-ai/agent-core/tree/release/v0.1.22) |
| Gateway | `release/0.1.1` | [openJiuwen/agent-gateway](https://gitcode.com/openJiuwen/agent-gateway/tree/release/0.1.1) | — |

能确定运行包对应的 Tag 或 commit 时优先使用匹配 ref；不能确定时才使用表中分支，并标记文档仅供参考。
任何事件、Ops、字段和组件结论都要回到目标运行代码或直接测试核验。

## 2. 稀疏获取并复用缓存

同一仓库和 ref 复用一份阅读缓存。新缓存使用浅克隆、文件内容过滤和 sparse-checkout；
命中缓存后不要重复 clone 或 fetch。缺少目录时先查树，再一次性追加需要的目录。

```text
git clone --filter=blob:none --depth 1 --single-branch --no-tags --no-checkout --branch <ref> <url> <cache>
git -C <cache> sparse-checkout set --cone <本次需要的目录>
git -C <cache> checkout <ref>
```

可选目录：

| 目的 | 相对于仓库根的目录 |
| --- | --- |
| Core 事件、Matcher 和 Ops | `openjiuwen/core/events` |
| Core manifest、Registrar、加载和生命周期 | `openjiuwen/core/extension` |
| Swarm AgentServer 事件、Ops、管理与 WebUI 后端 | `jiuwenswarm/extensions_v2` |
| Swarm 前端槽位和组件目录 | `jiuwenswarm/channels/web/frontend/src/features/webui/catalog` |
| Gateway 事件、Ops、WebUI、管理与生命周期 | `agent_gateway/extensions_v2` |

Core 的 `events/docs/`、`extension/docs/` 与代码同目录；Swarm、Gateway 的设计文档位于各自 `extensions_v2/docs/`。
稀疏目录没有命中时，先用 `git ls-tree` 确认文件是否尚未检出，不直接判断能力不存在。

## 3. 从能力选择权威入口

| 需要理解的能力 | 设计／规约入口 | 代码和测试入口 |
| --- | --- | --- |
| 事件、Matcher、Handler 链、`next_handler`、Ops 构建 | Core `events/docs/` | `openjiuwen/core/events/` 的 protocol、bus、event types、handler ops 与测试 |
| Tool、MCP、文件、state、store、prompt | Core 对应 event feature／spec | event types、handler ops、ops implementation 与直接测试 |
| manifest、依赖、入口加载、Registrar、启停 | Core `extension/docs/` | manifest、runtime、registry、management 与测试 |
| AgentServer session、context、team、WebUI | Swarm `extensions_v2/docs/` | event types、handler ops、业务触发点、WebUI 与单元测试 |
| 前端槽位、组件树和 props | Swarm WebUI spec | `catalog/slots.ts`、组件目录、后端 schema／component rules 与测试 |
| Gateway 请求、鉴权、客户端和应用界面 | Gateway `extensions_v2/docs/` | event types、ops、runtime、management、WebUI 与测试 |

设计文档解释目标和边界，代码与登记位置证明当前实现，业务调用方证明真实触发，直接测试补充输入输出和失败语义。
四者缺一时明确未确认项，不用示例补造结论。

## 4. 集中搜索和读取

1. 从上表选出本次能力对应的少量目录。
2. 把事件名、Ops 方法、槽位、组件和业务同义词合并为一轮 `rg` 搜索。
3. 列出必须读取的定义、登记、触发点、校验器和直接测试。
4. 批量读取这些文件的必要范围；只对新发现的直接依赖补一批。
5. 记录文件路径和符号，信息足够后进入开发，不重复搜索。

搜索超时或命中过多时，缩小目录、文件类型和关键词，改查目录树或已知声明文件；不要原样重跑全仓搜索。

报告能力缺失前，再确认：是否查错 domain、是否使用了真实名称、目录是否已经检出、公开导出和直接测试是否存在，
以及失败属于接口不存在、版本差异、权限未声明、外部依赖未准备还是网页拒绝嵌入。
