---
author: Wang Tao
author_email: zzyyww0808@gmail.com
designs: []
design_note: 本文定义记忆插件的装配、回写与 Team 成员管理契约。
id: S_04_coding-document-memory
title: Coding 文档记忆接入契约
type: S
modules: [jiuwenswarm/server/runtime/agent_adapter, jiuwenswarm/agents/harness/common/memory]
files: [jiuwenswarm/server/runtime/agent_adapter/interface_deep.py, jiuwenswarm/server/runtime/agent_adapter/interface_code.py, jiuwenswarm/agents/harness/common/memory/jiuwen_rail_builder.py, jiuwenswarm/server/runtime/agent_adapter/interface.py, jiuwenswarm/agents/harness/common/memory/plugin.py, jiuwenswarm/common/memory_config.py, jiuwenswarm/server/runtime/agent_adapter/plugin_runtime.py, jiuwenswarm/enterprise/tenant/memory.py, jiuwenswarm/enterprise/tenant/tenant_agent_pool.py, jiuwenswarm/server/runtime/managed_memory_http.py]
---

# Coding 文档记忆接入

本文同时覆盖单人 Work 主 Agent 和两种版本的外部 HTTP 连接。

最近一次修订于 2026-12-30。

## 单人 Work / Code 系统插件

- 内置系统插件随应用注册。`memory.plugin.enabled` 是应用级开关。单包及批量启用均须先确认活动记录来自预置包目录，再启动 Swarm 托管服务。加载失败仍允许关闭服务。保存开关时补齐缺失或为空的配置节点，拒绝覆盖类型错误的配置。Worker 注册插件后异步预热已开启的服务，不等待预热完成再进入 ready；首次符合条件的回合或打开托管 Portal 会复用同一准备过程。`memory.plugin.default_enabled` 设置会话默认值，TUI 的 `/memory toggle memory_enabled` 只改变当前会话。
- 宿主在实际请求范围绑定会话及 Agent；系统插件核对原生 SessionContext 与运行时 Agent 身份，处理 Work/Code 主 Agent 及由可信 SwarmBuildContext 绑定的 Team 原生成员，并过滤不适用的后台回合。范围结束后继承的请求绑定失效。
- `turn.start` 以稳定 turn ID 缓存用户文本，有界预取一次；`prompt.compose` 注入静态记忆说明及本轮缓存。成功的 `turn.complete` 排队 capture；失败、取消和重复完成不提交第二次，未完成缓存按期限清理。
- schema 转为自有 ToolCard / LocalFunction，注入宿主身份、项目及 turn ID 后调用 Provider。延续 Provider 的显式工具与自动写回去重规则。
- 会话结束、禁用、卸载和 Worker 退出时停止新调用，等待已接受的写回，再清理自有工具和 Provider。每个 Agent 的工具归属独立，不删除其他插件的工具。
- `modes.code.memory.enabled` 单独控制项目说明书；Team 成员场景由同一系统插件处理，用户显式 MCP 连接器保持独立。Portal 只控制管理页和链接签发。
- 全局关闭或 Worker 退出时，先拒绝新的记忆服务使用，排空已接收写入并释放 Provider，再撤销托管 Portal 登记、关闭内置 HTTP 及回收 Worker 持有的 Local 子进程。重新开启生成新的服务实例，既有数据保留。外部连接只释放客户端。`server.end` 的通知及总预算见 [S_28](../../../extensions_v2/S_28_server-end.md)。

## Work 视频记忆

视频装配失败时，监听器以相同身份和访问控制重试一次纯文本配置，不重新发现视频目录。纯文本服务也失败时仍报告启动错误。已保存的 Embedding 维度与当前索引不一致时仅跳过该覆盖，保留宿主向量配置及 Portal 修正入口。视频工具补注册和提示词同步失败不影响已初始化的文本工具。日志不记录模型密钥或原始异常内容。

个人版内置 HTTP 在 JiuwenMemory 提供 `configure_video_models` 且启用视频归档时挂载三项独立配置。视频理解与 ASR 按已保存项覆盖宿主缺省，`video_vision` 不再作为文本模型开放。Embedding 沿用当前索引维度，未保存覆盖时保留现有向量配置，保存后重启生效。配置读写沿用主模型的主体校验，覆盖和加密凭据按组织、用户隔离。没有外部导入授权时仅绑定专用媒体目录，不扩大会话或工作区的访问范围。

内置 HTTP 监听器复用 SDK 的视频、ASR 和媒体目录配置，自动生成的会话上传目录绑定采用监听器认证主体和插件的 Agent、会话坐标。显式目录沿用原授权。外置服务独立维护视频配置，`file:///` 始终由服务端解析，不自动上传。

Work 在 HTTP 初始化后按服务和适配器共同支持的能力补注册 `agent_memory_video_submit` 和 `agent_memory_video_status` 并同步提示词。旧版 JiuwenMemory 0.2.2 或服务未声明能力时保持原有工具集。Code 和 Team 不增加视频工具。

## Local 首次连接与配置修复

个人版开启 `JIUWEN_MEMORY_EXTERNAL_ENABLED=true` 时，Portal 使用部署指定的外部 HTTP 服务签发链接，
校验链接与服务地址同源后保留完整地址。缺少有效外部配置时返回不可用，不回退到本机服务。
未启用外接服务时，Local 系统插件保留宿主配置的用户、作用域、Agent 和会话标识。
Work 开启 `session_end_extract` 后，在会话结束时等待已有写回。有获准写回的会话才调用 Provider 的会话结束回调。

个人版 `mode: local` 或 `connection: local` 启用 Local。常驻 Worker 使用
`LocalMemoryServiceOwner` 在 Worker 的后台预热或插件首次使用时准备连接。后台预热不阻塞 Worker ready，Team 装配可以先绑定成员坐标，实际回合接入前再完成尚未就绪的成员登记。
`home` 绑定服务目录，`managed: true` 仅启动 Swarm 专属服务，不接管运行中的外部实例；
关闭所有权后同时核对原始子进程退出、generation、nonce、closed 状态和 pending 清理项。
外部实例只释放 Provider 连接与租约。首次连接继续遵循以下授权和配置保护规则。
首次升级时，旧 `sdk`、`http` 和旧模板占位符切换为 `mode: local`、`managed: true`。迁移在写入前备份原配置，记录备份路径并保留旧连接字段。新配置和升级后的配置均带有 `memory.builtin.jiuwen.transport_migrated: true`，后续启动跳过该迁移，保留用户修改的模式和托管设置。

- LOCAL-01：缺少安装 ID 或凭据无效时，仅宿主配置 `memory.builtin.jiuwen.managed`
  为布尔值 `true` 才可自动创建／修复 Swarm 托管安装并授权插件按记忆策略保存用户 prompt 和最终回答。
  插件包默认值、插件覆盖及字符串不授予该权限。已有有效凭据的连接可继续使用，不要求开启托管创建。
- LOCAL-02：初始化要求记忆目录不存在或完全为空。任何文件、隐藏文件或空子目录存在而
  `service.yaml` 缺失时拒绝初始化，并提示恢复配置或选择新空目录；不删除或覆盖既有数据。
  同进程锁和目录外文件锁串行化 Swarm 自动初始化，服务自己的锁负责连接和启动。
- LOCAL-03：凭据有效性由 JiuwenMemory 的 `swarm_installation_credentials_valid` 对安装记录、
  令牌及服务认证结果判定；服务不可达、权限错误等异常保留失败语义，不触发令牌替换。
  修复通过 `connect(..., repair_token=True, write_host_config=False)` 执行，并再次校验凭据。
- LOCAL-04：通过宿主 `update_config` 的跨进程配置锁合并 `connection`、`install_id`、
  `project`，缺失项目取安装记录的项目。仅在宿主显式配置 `home` 时写回该字段，工作区默认目录和
  `JIUWEN_MEMORY_HOME` 的解析结果仅用于运行时连接。保留其他字段及注释，连接失败不写入这些字段。
  重复补全不重写已经一致的文件。令牌不写入 Swarm 配置。
- LOCAL-05：自动初始化使用目录内 `memory/`（独立实例）或 `documents/`（Worker 托管实例）文档根和 hashing 嵌入配置，默认启用词法检索，
  关闭向量索引并移除 SQLite 索引的嵌入器注入；已有服务的向量配置保持原值。首次启动连接准备后及
  全局默认模型重载时，经安装令牌认证的 `/local/swarm/model-defaults` 同步模型默认值，
  保留服务侧显式覆盖；凭据加密保存。模型发布失败仅记录异常类型并允许后续重试。
  连续模型更新由后台工作线程合并；会话模型选择不触发发布。
- LOCAL-06：异步预热中的连接选项解析和 Provider 构建、Portal 自有 Provider 构建、旧入口
  Work／Code 的动态记忆 Rail 构建通过 `asyncio.to_thread` 执行。插件预检沿用现有工作线程，
  不改变 Core 文件 Rail 工厂的同步接口。

实现入口为 `agents/harness/common/memory/local_connection.py`、`plugin.py` 和
`server/runtime/managed_memory_http.py`；验证入口为
`tests/unit_tests/agentserver/memory/test_local_connection.py` 及既有记忆、模型重载测试。

## 外置 HTTP 服务

- `JIUWEN_MEMORY_EXTERNAL_ENABLED=true` 显式选择外置服务，两种版本默认均关闭。开关只在部署环境中设置，独立于 `memory.engine` 和会话默认选择。开启后跳过 Local 初始化、内置 HTTP 启动和预热；Work、Code 和 Team 系统插件均使用部署提供的外置连接。凭据无效时不回退其他连接。
- 个人版从 `JIUWEN_MEMORY_BASE_URL` 和 `JIUWEN_MEMORY_API_KEY` 读取连接，按宿主 `memory.builtin.jiuwen` 中的 `identity_org`、`identity_user` 和 `agent_id` 绑定，缺省为 `local`、`developer` 和 `main_agent`。企业版使用部署提供的集群网关密钥，并从已认证请求上下文绑定当前组织、Bot 和用户。
- 企业版开启外置服务后，每个业务集群的 AgentServer Pod 使用同一独立 Agent Memory 地址和部署提供的 `JIUWEN_MEMORY_API_KEY`。共享密钥用于服务鉴权，不进入插件选项；记忆身份按 `org=group_id`、`space=bot_id`、`user=user_id` 绑定，连接配置不从会话或插件参数接收。
- 缺少有效凭据或身份时跳过本轮记忆，不启动个人服务。不同业务集群通过部署方分配独立服务和持久化目录隔离。企业版 Work 和 Team 的记忆 session 为空，同一用户可跨会话检索。Code 保留实际 session。
- 企业版 Work Cluster 通过系统插件使用同一 HTTP 服务。项目和团队维度没有独立的用户字段，故给两种 ID 加上转义后的用户前缀。按组织、空间、用户、成员及维度校验共享权限，成员登记失败跳过记忆，不回退本地记忆。
- 企业版服务声明 `collective_document` 或 `collective_index` 时可登记团队成员。注册工具前识别存储能力，索引模式只注册集体搜索和写入工具。宿主会话 ID 用于同会话抽取上下文，单独传递给适配器，不写入长期记忆 Scope。
- 单人 Work 按宿主项目名匹配补查请求，仅在集体项目查询时加上当前用户前缀。自动召回和主动搜索均遵循成员权限，排除团队日记。普通读写和个人项目摘要继续使用原项目名。
- 仅企业版 Work Cluster 的主成员（leader 且归属 `main_agent`）能绑定同用户的普通 Work 项目。宿主校验普通项目与当前用户前缀拼成的项目 ID 和群体坐标一致。预取和主动搜索只补查该普通项目的长期记忆与显式个人日程。
- 用户明确要求记住自己的安排时，`team_memory_write(kind=personal_daily)` 核对宿主标明的本轮用户原文，按个人项目日记保存。后台任务、派单和助手回复不能充当用户原文。每次调用结束即清除个人日程工具持有的原文。即使经多次 `ask_user` 中断和恢复，该轮的请求、补充回答和最终答复也不提交团队抽取。下一轮恢复正常抽取。团队日记仍用 `kind=daily`，分享和成员权限保持不变。

## 身份和存储

个人版单人 Work/Code 以 memory.builtin.jiuwen.agent_id 绑定记忆，未配置或空值时使用 main_agent。配置身份改变会重建记忆 Rail，仅运行名称变化不会。session_id 如实传入，默认空字符串。公共 builder 的 agent_name 参数保留调用兼容。Team 按下文的稳定成员归属绑定。

个人版使用内置 HTTP 时，单人 Work/Code 共用该记忆库；不同运行名称的自定义助手使用相同配置身份时共享画像。普通聊天的新建、刷新和成员替换不改变配置身份。HTTP 请求由服务端映射身份和 Scope。

旧 SDK 调用方独立使用自己的 Markdown 根，缺省由 `get_agent_workspace_dir()` 解析，显式根目录优先；内置 HTTP 插件不复用该目录。

既有数据保留写入时的 Scope，不自动迁移或跨 Agent 兜底搜索。默认 main_agent 与原默认写入身份对齐；其他维度不变时可继续访问原默认身份数据。已有配置若显式设置其他 agent_id，则仍使用该值；需访问旧 main_agent 数据时应调整为 main_agent。配置统一作用于三种模式，不合并多个旧身份。

Work/Code 项目键统一使用 `resolve_coding_memory_project_name`：规范绝对路径的目录名 + 12 位摘要，同名不同目录隔离；未指定项目为 default。Code 工具不能覆盖该键；Work 自动回调及工具默认值取当前所选项目，未选项目归入 default，显式项目坐标仍可访问既有记忆。相同文档根或服务、相同允许访问的身份下，两种模式选择同一项目路径即可共享项目记忆；不同路径保持隔离。共享画像为 USER.md，项目内容在 memory/{项目键}/；详见 agent-memory 的 S11。

## 发布依赖

Swarm、core 与 agent-memory 须使用包含本特性的配套版本。正式发布时更新 Swarm 对 core、JiuwenMemory 的依赖及 lock；仅合并源码不代表已发布的依赖包包含本特性。

## 场景装配扩展

`build_jiuwen_memory_rail` 是 Jiuwen 记忆专用装配入口，不负责其他功能 Rail。既有参数和默认值保持不变，追加可选 `team_binding`、`security_provider_factory` 与 `wrap_rail_class`；通过场景工厂获得 Rail 类型、Provider 参数及 Rail 参数，再执行公共身份解析和 SDK/HTTP 装配。

内置 `agent` 工厂延迟导入 Work Rail，并选择上游增强版 `SwarmJiuwenMemoryRail`，保留按实际项目路径解析与 `session_end_extract`；`code` 工厂仅导入 Coding Rail，并传递绑定的 `scene/project`。工厂每次返回独立参数，不缓存 Provider 或 Rail。未注册场景、依赖缺失或创建失败返回 None，由现有调用方执行停用策略。

扩展接入时新增场景工厂并注册；若记忆行为不同，同时在 agent-memory 注册对应场景策略。新 Rail 沿用现有 Provider 协议，调用时机仍由 Core Rail 定义。该注册机制不增加用户配置键；Work/Code 自动记忆由内置系统插件处理。


共用 builder 的旧 SDK 调用方仍遵循既有媒体权限和配置规则；内置插件不再装配 SDK Provider，也不通过会话 Rail 向 HTTP 服务下发媒体配置。媒体授权范围及门禁见同目录 S_01_multimodal-tool-loading。旧 SDK 配置的 `markdown_store`、`default` 和 `params` 允许 YAML 空值并使用缺省字典；`default` 的字符串 target 简写兼容，其他错误类型报告配置错误。

## Team 扩展

Agent Memory 系统插件处理 Team 内每个 Jiuwen 原生成员的预取、提示词注入、工具注册和回合回写。成员绑定 Rail 提供宿主确认的团队坐标、当前回合的记忆权限及消息来源。绑定覆盖成员在常驻任务里的实际执行，Web 提交请求返回后仍可完成回合回写。用户画像的来源取宿主标记的用户原文，内部派单和成员消息标记为 Agent 来源。外部 CLI 成员由其 Harness 或工具协议负责接入。

当前 NativeHarness 直接驱动成员任务循环。成员绑定 Rail 在新回合开始和成功产出回答时，用 Core 分配的成员 turn ID 转发 `turn.start` 和 `turn.complete`。继续执行时沿用原 turn ID。模型任务仍通过 `prompt.compose` 注入召回内容。

`memory.builtin.jiuwen.portal.enabled` 仅控制管理页面与新链接签发，不控制 Team 记忆预取、回写或工具调用；不存在由 Portal 新增的顶层 `memory.enabled` 总开关。页面开关及实例生命周期见 [S_03_memory-portal](../S_03_memory-portal.md)。

`attach_only` 是被动事件订阅，不调整宿主的记忆 Rail；真实输入仍按原规则移除入口的普通记忆 Rail。同一 DeepAdapter 的内置记忆配置协调必须串行覆盖判断、注册、清理和注销，避免请求与配置刷新重复释放同一对象；不同 Adapter 独立协调。回归与故障依据见 [Team 记忆 Rail 并发卸载修复](../../../../../bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261126_1052_team-memory-rail-race.md)。

team.work、team.code 在 memory.builtin.provider=jiuwen 时进入 Jiuwen 路线，系统插件按会话记忆开关和可信团队坐标为每位原生成员创建独立 Provider，未设置会话开关时沿用默认值。关闭记忆后不再召回或写回，也不启用旧 Team 记忆。内置监听器及宿主团队坐标须可用；缺少团队坐标时跳过插件接入，初始化失败不回退旧记忆。team.design 和 provider 为空时保持原生路线；单人 Work/Code 与 Team 的回合记忆均由系统插件协调。

团队入口通过 SwarmBuildContext 绑定账号、项目与团队，在 Swarm 内部保留专家团标识用于派生稳定团队键与解析成员模板身份（包括 role="leader" 对应的 {专家团}:leader），但向 Memory 仅绑定和登记项目与团队维度，不向 Memory 传递或登记 group 维度。常规集群使用主 Agent 身份，专家团的稳定专家（含配置了 leader 模板的团长）使用模板身份，临时成员使用 main_agent。每位回答者由系统插件持有独立 Provider、工具和缓存；Team 场景复用系统插件选定的 Local 或 HTTP 连接。恢复时按当前配置解析记忆身份。

团队键按归属账号和专家团派生。项目使用宿主确定的项目键，无项目时为 default。Swarm 经专用管理身份管理成员登记，成员通过系统插件选定的 Local 或 HTTP Provider 访问已授权内容。服务离线时跳过登记和新增成员。登记结果同步到成员恢复使用的 seed。首次回合会在服务准备完成后重试尚未完成的登记，失败时 Leader 和恢复的成员均跳过本轮 Team 记忆接入。

专家团从未安装切换为已安装时，恢复当前包模板成员及 main_agent 在同一团队的既有离队资格。重复安装已启用的包与普通会话重建均保留显式移出结果。内置 HTTP 的撤权和重装恢复记录按同一账号的操作顺序持久化，在服务下次开放监听前重放，成功后清除。

Local 的成员增删、专家模板删除、团队卸载及重装恢复均按 Worker 的目录规则解析安装位置。未显式指定目录时，托管 Local 使用工作区下的 `memory/agent-memory`，仅在运行时传给 Provider。Local 直接执行撤权，不重放内置 HTTP 的日志。

Local 服务使用安装身份和所属项目授权，按安装实例和团队保存待恢复名单。重装时服务在线则立即恢复，离线时在团队下次登记前重试。后续显式移出成员或再次卸载会分别取消该成员或整个团队的待恢复资格。恢复成功后清除记录。

Local 重试只处理当前安装 ID 和团队对应的名单。名单损坏或与当前连接器身份不符时，记录告警并清除该名单。重试时若临时无法读取安装记录或名单，保留名单供下次重试。已取得成员管理租约后，恢复失败仍继续正常登记。

文档模式的 Team 工具为 team_memory_search/read/write/edit/delete，索引模式提供 team_memory_search/write。Leader 和成员都可在成员授权范围内读写共享记忆。每次搜索使用请求的总条数预算及前置成员和分享校验。系统插件在每位回答者回合完成后自动提交对话来源供提取。敏感内容过滤沿用原开关，覆盖显式写改及自动回写。

租约构造成功才计入引用；首次绑定失败清理无人持有的实例，已有实例的借用失败不增加引用、不影响原持有者。成员退出归还租约；最后一个引用退出前等待已接受操作结束。正常关闭期间的新申请等待完成后重新查找或创建实例，等待不阻塞其他根目录；关闭失败继续隔离，不新建覆盖旧实例。进程退出清理资源。独立 Provider 未使用宿主持有者时保持原生命周期；SDK continuity 池的配置和主体冲突规则不变。

Jiuwen Team 入口不挂 ProjectMemoryRail，冷启动、模式切换和重建都遵循这一限制；切回单人 Code 后按原开关恢复。此限制不移除编码回答者上的 ProjectMemoryRail；provider 为空的原生路线不变。

## Work 回合后台回写与卸载

Work 的 `SwarmJiuwenMemoryRail.after_invoke` 捕获本轮 query、output 和 project 后入队，不等待前一轮写入。每个 Rail 串行执行 `sync_turn`，最多保留 16 个待完成任务；积压已满或进入关闭阶段时拒绝新写入并记录警告。超时和熔断沿用锁定 Core 的配置。此后台化不改变 Code Rail 的回调契约。

宿主卸载和内置插件 `aclose` 都先调用 `drain_pending_syncs`，再关闭 Provider。排空前停止接收新写入，沿用宿主 10 秒等待窗口；超时后取消剩余任务，等任务退出后再关闭资源。Provider 必须遵守 asyncio 取消契约。进程退出、超时取消或积压满时不保证写入落盘，日志记录未完成数量。

系统插件在会话结束或宿主关闭时排空回写任务并关闭每个成员的 Provider。Team 成员卸载时移除可信上下文绑定；Team 记忆开关及成员清理沿用 Team 装配入口。系统插件清理失败时按其统一生命周期策略记录并继续宿主关闭。

内置 HTTP 会将插件发出的同步写入按请求中的作用域串行准入。插件取消等待时，服务端已接收的写入仍由当前监听器负责。同一作用域的新插件写入等待该请求处理结束，其他作用域可继续。尚未被服务端接收的请求在取消后失去写入资格，迟到的请求会被拒绝。

```mermaid
flowchart LR
    A[回合结束] --> B[捕获并入队]
    B --> C[立即返回下一回合]
    B --> D[后台串行写入]
    E[卸载] --> F[停止入队并排空]
    F --> G[取消并等待剩余任务退出]
    G --> H[关闭 Provider]
```

关联故障 #7147、#7149 的会话隔离约束：普通聊天自动播报的 `tts.synthesize` 只传 text，不携带 session_id，不进入 Agent 回合。独立聊天在上一输出读端尚未释放、且没有活动回合时等待原输出交接；仍无法取得读端时返回结构化 `SESSION_BUSY`，不得以 `runtime.accepted` 假受理。活动 Goal 和仅注入消息沿用原有输出所有者。


## TUI 管理与 IM 群聊权限

- TUI 复用 Work/Code/Team 现有插件装配。五个 `memory.*` RPC 经 Gateway 转发到用户 AgentServer；Jiuwen 路线读取当前 Local／托管服务的文档根和已保存会话绑定，忽略客户端指定的项目／团队范围。原生路线继续使用原处理器。
- 允许管理用户画像、当前项目的单人及共享文档、日记和当前团队文档；拒绝越界路径与符号链接。TUI 本机编辑器保存文件后由 Memory 看门狗更新索引，不在 Swarm 中建立另一套索引。现有指令文件管理不变。本契约不覆盖跨机器直连终端的文件编辑。
- `memory.toggle(key=memory_enabled)` 更新会话元数据 `agent_memory_enabled`，无需修改插件、MCP 或模板选择。
- TUI 裸 `/mode agent/team` 仅更改角色，保留 work/code 和计划状态；下一回合提交模式，Runtime 不将其回退到旧角色。服务端在创建 Agent、预取和写入前拒绝已有 TUI 会话的跨环境聊天请求，错误码为 `TUI_ENVIRONMENT_MISMATCH`；中断等控制请求按已保存的模式和环境路由，不受客户端旧模式影响。TUI 显式角色变更在请求准入时同步保存，后续项目重绑不会读到旧角色。Web 的 `mode.set` 事务与 IM 原有行为保持不变。
- `/new/clear/persist` 共享环境参数；显式工作会话不绑定终端 cwd。创建成功后立即同步项目状态，包括空项目值。恢复会话使用保存的模式、项目和装备；元数据读取失败时明确报告恢复失败，`/persist` 不发送首条任务并提示原因；`/workspace set` 成功重绑定后才更新客户端状态，陈旧元数据快照不得覆盖新项目及其模式。
- 群聊数字分身权限由宿主请求元数据生成每轮读写快照，经 `run.context.extra` 跨任务传递，Memory Rail 在回调作用域内恢复并在 `finally` 清理；无权限的记忆工具在执行前通过既有工具拒绝机制返回失败，不跨回调保留权限令牌；不依赖自动权限模式，不存到共享 Provider 全局状态。普通请求显式恢复正常权限，缺少快照的既有调用兼容 `PermissionContext`。允许记忆时仅允许预取和只读工具；关闭时连读取也拒绝。工作轨在创建任务前、编码／团队轨在 `_enqueue_write` 前拦截写入，Provider 再校验工具、`sync_turn` 和会话收尾。普通单聊和正常团队沿用原有行为。IM 不新增项目管理或记忆控制台。

### TUI Local 文档管理边界

启用 Local 且依赖支持时，文档管理按 Worker 的目录规则定位 `service.yaml`，从 `memory_api.markdown_store.default` 读取绝对文档根。只接受属于 `jiuwenswarm` 且处于 `connected` 状态的安装。服务返回的 `connector_id` 和 `instance_nonce` 分别与安装记录和发现的实例一致时，才使用该响应解析 Agent 身份。非托管连接只查询在线实例，不启动或修复服务。项目与团队键按已保存会话和现有业务装配规则生成。配置缺失、绑定失效、非本地文档存储或相对目录均不回退到旧托管目录。修改目录后须先重新加载服务，再管理文档。

插件与内容过滤开关不依赖文档服务可用性。`memory.status(selection_only=true)` 仅返回开关状态；完整状态在文档不可用时返回 `document_error` 并保留开关状态，TUI 明确展示原因，不将失败伪装为空目录。列表、编辑和打开仍在范围解析失败时拒绝。当前适配不改变 Local 初始化、连接、模型配置、生命周期或 IM 行为。

### HTTP 0.2.2 文档管理目录

TUI 文档管理调用 0.2.2 的 `collective_document_path(kind, key)`，不传入 Local 新增的 `project` 参数。团队文档使用 `memory/team_memory/teams/<team>/MEMORY.md`，团队键不变时切换项目仍访问同一团队文档；项目文档继续按项目键隔离。Local 的项目父目录布局不在本版本启用。
