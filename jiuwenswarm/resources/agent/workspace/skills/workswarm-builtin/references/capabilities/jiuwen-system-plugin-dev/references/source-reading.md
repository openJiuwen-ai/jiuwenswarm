# 源码获取与局部阅读

需要克隆源码或扩大检出范围时读第 1 节；查找平台接口、设计说明或示例时读第 2 节。
来源优先级、默认分支和仓库地址沿用 [开发流程](package-workflow.md#12-获取源码与匹配文档)。安装环境的代码决定真实能力，源码仓文档用于解释设计与边界；两者版本不匹配时必须标记并回到运行代码核验。
修改已有系统插件且没有新增接口时，先复用安装副本中的实现和能力记录；只有当前问题需要核对平台接口时，才执行本页的获取和搜索步骤。

## 1. 按域选择并复用稀疏缓存

先按系统插件运行域选择仓库：两域都需要 Core；`agentserver` 域再选择 Swarm，`gateway` 域再选择 Gateway。
只有安装入口或跨域协作确实涉及另一仓库时才补充，不默认同时准备三个仓库。

只对新建的阅读缓存执行下列命令，不调整用户指定仓库的稀疏配置。同一机器上，同一仓库、同一固定分支只保留一份阅读缓存；
开始任务时先检查并复用，缺少目录时用一次 `sparse-checkout add` 集中追加，不重复 clone。缓存记录远端地址、分支和当前提交；
只有用户要求最新代码、缓存损坏，或源码与目标接口明显不一致时，才对该缓存做一次远端核对和浅更新，不在阅读过程中反复 fetch。

从以下入口选择当前需要的目录；不需要的目录不必同时检出：

| 阅读内容 | 稀疏检出目录，相对于仓库根 |
| --- | --- |
| Core 事件、Matcher 和 Ops | `openjiuwen/core/events` |
| Core manifest、Registrar 和系统插件生命周期 | `openjiuwen/core/extension` |
| Swarm 的 AgentServer 事件、Ops 和管理适配 | `jiuwenswarm/extensions_v2` |
| Swarm 前端槽位及组件参数 | `jiuwenswarm/channels/web/frontend/src/features/webui/catalog` |
| Swarm 扩展规约、WebUI 组件 props 和实施记录 | `jiuwenswarm/extensions_v2/docs` |
| Gateway 系统插件、事件、Ops 和 WebUI | `agent_gateway/extensions_v2` |

克隆使用浅克隆、部分克隆和稀疏检出：`--depth 1` 只取当前分支的一层历史，
`--filter=blob:none` 延后获取文件内容，`--no-checkout` 避免先检出整个仓库。
先设置目录，再执行 checkout。只做 sparse-checkout 而省略文件内容过滤，仍可能下载无关代码。

Core 示例，按本次需要保留一个或两个模块目录：

```text
git clone --filter=blob:none --depth 1 --single-branch --no-tags --no-checkout --branch release/v0.1.22 "<Core 仓库 URL>" "<CORE_CACHE>"
git -C "<CORE_CACHE>" sparse-checkout set --cone openjiuwen/core/events openjiuwen/core/extension
git -C "<CORE_CACHE>" checkout release/v0.1.22
```

Swarm 示例：

```text
git clone --filter=blob:none --depth 1 --single-branch --no-tags --no-checkout --branch releases/0.2.10 "<Swarm 仓库 URL>" "<SWARM_CACHE>"
git -C "<SWARM_CACHE>" sparse-checkout set --cone jiuwenswarm/extensions_v2
git -C "<SWARM_CACHE>" checkout releases/0.2.10
```

Gateway 示例：

```text
git clone --filter=blob:none --depth 1 --single-branch --no-tags --no-checkout --branch release/0.1.1 "https://gitcode.com/openJiuwen/agent-gateway.git" "<GATEWAY_CACHE>"
git -C "<GATEWAY_CACHE>" sparse-checkout set --cone agent_gateway/extensions_v2
git -C "<GATEWAY_CACHE>" checkout release/0.1.1
```

Swarm 和 Core 的 URL 按 GitCode、GitHub 的既定顺序选择；Gateway 使用上面的独立 GitCode 仓库。每条命令成功后再执行下一条。
`--cone` 还会保留仓库根和父目录的直接文件，便于读取 `AGENTS.md` 和项目配置，不会展开其他子目录。

遇到引用了尚未检出的文件时，先查目录树，再只补充实际需要的目录：

```text
git -C "<缓存目录>" ls-tree -r --name-only HEAD -- "<候选父目录>"
git -C "<缓存目录>" sparse-checkout add "<确认需要的目录>"
```

- **范围控制：** 下游业务、公开导出、测试或其他规则确有需要时再追加，不将范围设为整个仓库。
- **查找失败：** 未检出的文件不会出现在本地搜索结果中；先核对目录树，不能直接判断平台没有该能力。
- **获取受限：** 服务器不支持文件内容过滤时，尝试另一平台的同一分支，或按文件获取所需内容，不自动退回完整 clone。
- **搜索范围：** 关键词搜索限定在已检出的相关目录；不对整个 `HEAD` 执行内容搜索，避免部分克隆为此补取全仓文件。

查询前端槽位时，直接读取 `catalog/slots.ts` 中对应项；组件参数查 `catalog/componentCatalog.ts` 和 `catalog/components/`，书面契约查 Swarm 的 `extensions_v2/docs/specs/S_17_webui-component-props.md`。只有需要核对实际挂载或通知时，再追加同级的 `react/`、`runtime/` 或 `transport/`；不为查一个槽位检出或搜索整个前端。

## 2. 集中搜索，再批量读取必要上下文

读取适用的 `AGENTS.md` 和本地规则后，先记录运行包版本、源码仓 branch／commit 及两者是否匹配，再围绕本次需求查阅设计文档与代码。

安装环境常只包含 `openjiuwen/core/events/`、`openjiuwen/core/extension/` 等代码而不包含 `docs/`。遇到这种情况：

1. 继续用安装代码确认公开类型、真实登记和当前实现，不把“没有 docs”误判为没有能力。
2. 从对应源码仓的匹配 Tag、分支或 commit 稀疏获取同模块 `docs/`；Core 读 `events/docs/` 与 `extension/docs/`，Swarm 和 Gateway 读各自 `extensions_v2/docs/`。
3. 找不到完全匹配 ref 时，可读默认分支或用户提供的源码，但在能力记录中标注“仅供方向参考”；任何字段、事件、Ops 和组件结论都必须由目标运行代码或直接测试再次证明。
4. 不为找文档在安装目录、用户家目录或整个磁盘反复搜索，也不安装任意最新版覆盖当前环境。

### 2.1 能力与权威入口

先按能力族选择入口，再执行局部搜索；这张表用于避免只补用户刚提到的接口：

| 能力族 | 设计／规约入口 | 代码与测试入口 |
| --- | --- | --- |
| Handler 链、Matcher、事件注册、`next_handler`、Ops 构建 | Core `events/docs/designs/`、`events/docs/specs/S_01_events-contract.md` | `openjiuwen/core/events/` 的 protocol、bus、builtins、handler_ops 及 `tests/unit_tests/core/events/` |
| Tool、MCP、文件、state、store、prompt 等 Ops | Core `events/docs/features/` 中对应能力 | `events/builtins/event_types/`、`events/builtins/handler_ops/`、`events/ops_impl/` 及直接测试 |
| manifest、依赖、加载计划、注册与启停 | Core `extension/docs/` | `openjiuwen/core/extension/` 的 schema、manifest、runtime、registry、management 及测试 |
| AgentServer session、authorize、send／receive、compact、run command、prompt context | Swarm `extensions_v2/docs/specs/` 与对应 features | `jiuwenswarm/extensions_v2/` 的 event_types、handlers、ops、management 与单元测试 |
| WebUI render、槽位、props、上下行事件和资源 | Swarm `extensions_v2/docs/specs/S_17_webui-component-props.md`、S_19 及 F_06～F_08 | Swarm `extensions_v2/webui/`、前端 `webui/catalog/`、挂载代码与 `tests/unit_tests/extensions_v2/webui/` |
| Gateway 请求、鉴权、fetch、本地浏览器桥、媒体、外观、设置与应用形态 | Gateway `extensions_v2/docs/specs/` 与 application surfaces 设计 | `agent_gateway/extensions_v2/` 对应 event_types、ops、runtime、management 及测试 |
| 团队、成员和任务 | Core 团队扩展文档（如有） | `openjiuwen/agent_teams/extensions/`、`openjiuwen/extensions/ops_build_handlers/` 与直接测试 |

design 用于理解方向，feature 用于追踪实施与验证，spec 用于描述当前契约；它们都可能滞后于代码，不可单独证明目标运行版本已支持。

### 2.2 搜索步骤

1. **找文件：** 先从上表选择模块，再列相关目录的文件名，按用途、事件、Ops 或槽位缩小范围。
2. **集中找命中：** 把已知事件名、方法名、字段和业务关键词合并到一轮搜索，取得命中文件和行号。
3. **列阅读清单：** 根据调用关系列出实现前必须确认的定义、登记、触发点、Ops 契约和直接相关测试，合并同一文件的相邻范围。
4. **批量读取：** 在一次工具调用中读取清单里的必要范围；内容过长时按文件分成少量有界批次，不按一个符号一次命令来回读取。
5. **补必要内容：** 输入输出、调用条件或副作用仍不清楚时，再对新发现的必要依赖补一批；不预先通读整份设计、源码模块或测试目录。
6. **够用即继续：** 所需事件、匹配字段、Ops 参数和返回规则已确认，就进入实现。记录文件路径和符号，后续从该位置继续，不重复搜索和读取。

可使用现有文件搜索、代码搜索工具；有 `rg` 时，例如：

```text
rg --files "<相关模块目录>" -g "*usage*" -g "*.md"
rg -l -F -e "<事件名>" -e "<Ops 方法名>" "<相关模块目录>"
rg -n -C 8 -F "<已确认的符号>" "<命中文件>"
```

命中太多或超时时先缩小目录、文件类型或关键词，改查目录树和已知声明文件；不原样重跑全仓搜索。没有 `rg` 时使用环境已有的搜索工具。
参考文档也按同样方式处理：先定位标题或关键词，再按行号读取相关段落；工具只能整篇返回时，可用终端或支持范围读取的工具查看所需片段。

## 3. 报告能力缺失前的核对

只补查本次问题相关的位置，不因此展开整个仓库：

- **换用真实名称：** 先从相近示例取得事件、方法、组件和槽位名称，再用名称及业务同义词搜索。UI 能力可能属于 Gateway，不要只查 AgentServer。
- **确认已检出：** 本地没有命中时，用 `git ls-tree` 核对目录树；只追加缺少的目录。团队事件与 Ops 从 Core 的 `openjiuwen/agent_teams/extensions/`、`openjiuwen/extensions/ops_build_handlers/` 进入。
- **核对两端：** 前端槽位查 Swarm 的 `jiuwenswarm/channels/web/frontend/src/features/webui/catalog/slots.ts`，组件查同目录的 `componentCatalog.ts` 和 `components/`；再查所属域的后端规则及直接测试。只追加缺少的相关目录和适用规则。
- **核对能力族：** Tool、MCP、文件、状态、存储、prompt、session、鉴权、命令、UI、外观和应用形态分别从上表入口确认；不要因为主 Skill 没逐个列名就认定不可用。
- **分清缺口：** 区分接口不存在、运行版本较旧、权限尚未声明、外部网页拒绝嵌入和环境依赖未准备。说明已查过的位置和具体阻塞，不用一处未命中就断言平台不能做。
