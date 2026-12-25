---
id: F_20261123_1526_bundled-agent-memory
title: Work 与 Code 主 Agent 迁移到内置 Agent Memory 插件
type: F
author: y00841611
author_email: yangweimin5@huawei.com
modules: [jiuwenswarm/server/runtime/agent_adapter, jiuwenswarm/agents/harness/common/memory, jiuwenswarm/runtime]
files: [jiuwenswarm/agents/harness/common/memory/plugin.py, jiuwenswarm/runtime/session_provisioner.py, jiuwenswarm/server/runtime/agent_adapter/plugin_runtime.py, tests/unit_tests/agentserver/memory/test_bundled_memory_plugin.py]
designs: []
design_note: 本文记录插件迁移的实现与决策；运行契约见仓内 S_04。
path_time: '15:26'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261123_1526_bundled-agent-memory.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: bundled-agent-memory
path_date: '2026-11-23'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261123_1526_bundled-agent-memory.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: cc246506b84dd33b058cfabe48ed0139b457efa3
  migration_sha256: 21e7f5de95d5812431fc4cf424d99033322768e33faa3a7bafab1ca6f701576f
- migration_source: .agents/agent-docs/features/F_20261123_1526_bundled-agent-memory.md
  migration_revision: 334c7e38a8123a24ea4d74da7678aec4b58f1491
  migration_blob: 3593ec0b746d7171ade2128300f7dec31fc21e19
  migration_sha256: be3d62603b6b75439d206bb5df1bd043366372eff1afd2ea7a2f9596143048a0
- migration_source: .agents/agent-docs/features/F_20261123_1526_bundled-agent-memory.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: 3593ec0b746d7171ade2128300f7dec31fc21e19
  migration_sha256: be3d62603b6b75439d206bb5df1bd043366372eff1afd2ea7a2f9596143048a0
migration_source: .agents/agent-docs/features/F_20261123_1526_bundled-agent-memory.md
migration_revision: 31d13681d06d48e2d8da86201a343159264760ee
migration_blob: 3593ec0b746d7171ade2128300f7dec31fc21e19
migration_sha256: be3d62603b6b75439d206bb5df1bd043366372eff1afd2ea7a2f9596143048a0
---

# 内置 Agent Memory 插件

## 实现与决策

Work/Code 主 Agent 将自动长期记忆从宿主直接装配改为会话可选的内置 `agent-memory-plugin`，避免新旧入口重复写入。插件随 Python 包发行、启动时首次安装；会话保存默认选用和显式关闭。插件负责配置预检、复用场景工厂、提供宿主身份和关闭时等待写入；召回与写入仍由原 Rail 和 Provider 负责。初始迁移只覆盖单人 Work/Code；Team 接入见本文后续记录，独立 MCP 连接器不受影响。当前装配与运行契约见 [S_04：Work 与 Code 文档记忆接入](../specs/jiuwenswarm/server/runtime/agent_adapter/S_04_coding-document-memory.md)。

PyPI 原锁定的 JiuwenMemory 0.2.1 没有 Code 场景参数和工具，改为固定 openJiuwen 官方源码 `6e99750`（该提交的包元数据版本为 0.2.0）。该选择与上游是否另发 PyPI 包无关。启动安装沿用现有同名包保护，已安装插件不在启动时被覆盖。

新建 Work/Code 会话默认选中记忆插件；创建响应返回已保存的装备，Web 界面同步显示开关。“新建任务”在首条消息前是草稿，插件列表会返回已安装记忆插件的默认启用状态；草稿中的手动关闭在创建实际会话时带过去。插件清单声明 SVG 图标；已安装的内置包若没有图标，目录列表和详情从发行资源读取图标，不覆盖旧包。

记忆插件的测试连接和保存配置作用于插件本身。WebSocket 跳过会话存活校验，Runtime 直接分发给插件配置处理，不走对话初始化，也不落盘会话元数据。HTTP 保存仍须通过连接测试。

## 验证证据

- Windows，Python 3.12.13，Core `0b1aa21`、Agent Memory `6e99750`；使用隔离虚拟环境与数据目录。`test_bundled_memory_plugin.py` 覆盖 Work/Code 各自的 HTTP 和 SDK。真实插件运行时、Rail 与 Provider，确定性对话模型替身；HTTP 使用回环测试服务，SDK 使用实际内核、SQLite 影子索引和临时 Markdown 存储。
- HTTP 验证实际模型输入有召回、每个普通回合恰好一次 `/v1/add`。SDK 验证落盘、新实例从既有存储召回。两种方式均验证对应工具卸载、显式关闭后新回合不召回或写入、旧开关允许时仍不走旧入口、配置无效时报告错误且不回退。
- 会话创建、TTSE、流式接口和发行检查均纳入回归：221 通过、6 失败。4 个本地媒体权限和 2 个 PowerShell 执行策略失败在同依赖的未修改 `1110e14fe` 上复现。`uv lock --offline --check` 通过；wheel 已构建，确认包含清单、配置、Rail 和固定依赖。

- 默认选用和图标增量：Python 会话和记忆插件测试 41 项通过，Web 会话创建测试 6 项通过；隔离目录验证新安装和旧安装的列表及详情均返回 SVG。

- 草稿开关增量：重建并重启本机调试服务，用 Edge 验证 Work 和 Code 单 Agent 在发消息前显示开启，手动关闭后重开扩展面板仍关闭，另开任务恢复默认开启。后端回归 172 通过；6 个 AgentGroup 路径断言在 HEAD 版包管理器上同样失败。

- 配置页空会话修复：15 项定向测试通过。回归通过 `AgentRuntime.invoke` 模拟 Web 请求，验证测试和保存均返回成功，临时数据目录里未创建对应的会话目录。HTTP 测试失败后仍保留原配置。

- SDK 抽取故障修复：历史用户配置把抽取模型指向 `echo`，回写触发后因 JSON 或候选校验失败而未落盘。已将用户插件的 SDK 抽取改为复用 Swarm 默认真实模型；插件装配时拒绝将模型抽取器绑定到 `echo`。13 项定向回归通过；另用本机真实模型对进程内 SDK 和真实回环 HTTP 服务分别验证，共 2 项通过。两条合成对话分别写入 `USER.md`、日期 Daily Markdown，并在 SQLite `memory_unit` 留下对应记录。联调使用独立临时库和确定性对话回复。

- SDK 跨会话召回修复：现网日志中的 `Registry writer already exists` 来自旧 `continuity` 配置启用的 SQLite 独占写锁。一个 Work 会话写入后保持启用，后续会话会初始化失败并返回 `provider not initialized`。Work/Code 内置插件仅从 SDK 配置副本中去掉该段。回归使用两个独立会话写入北京、豆汁儿和 SEG 评审，在第三个会话核对实际记忆工具输出，并在召回前检查 Markdown 和 SQLite。定向回归 101 通过，4 项本地视频权限用例仍失败；用本机真实抽取模型在隔离库验证 SDK 和回环 HTTP，2 项通过。对话工具选路由测试替身驱动，未重启当前 Web 服务。

## Team 接入增量

- `team.work`、`team.code` 在 Jiuwen 记忆路线下使用同一内置插件的开关和 SDK/HTTP 配置。Team Harness 继续传入可信团队坐标；Leader 与成员各持独立 Rail，同一成员的 `code_agent` 复用该成员的 Rail。关闭后不回退到原生 Team 记忆。
- 运行时和详情读取当前发行资源中的记忆插件，保留已安装副本与用户配置。其他插件仍按现有规则装配。
- 锁定的 Core `02b2ce453` 和 Agent Memory `ab2e0df`：Team Work/SDK 与 Team Code/HTTP 的真实 Rail 装配测试通过，使用确定性模型与 Provider 替身验证召回注入、写入调用、结论收口和启停。上游 Team Provider 的 29 项测试通过，含真实 SDK 临时库的团队共享与隔离。Work/Code 的 4 项旧用例失败在相同依赖的改动前暂存版本中复现。未在用户数据目录或真实 Team Web 会话中联调。

## 2026-11-26：仅保留内置 HTTP

- 本次替代上面的 SDK／HTTP 切换、外部 HTTP 地址和手动启动配置；旧段落的测试结果只代表历史版本。个人版 AgentServer 启动时拉起已存在的回环 HTTP 监听器，关闭时在会话清理完成后停止。客户端自动取用同进程的地址和认证信息；详情不暴露密钥。企业版不启动单一身份的监听器，以免共享租户数据。
- 保留服务端模型配置、会话记忆开关和已有内置 HTTP 存储目录；不迁移 SDK 或外部服务数据。通用记忆 builder 的非插件调用不在本次变更范围。
- Windows、Python 3.13.9：66 项定向测试通过，含真实 HTTP 自动启动、认证、关闭，以及不同会话写入和召回，核对 Markdown 与 SQLite。前端插件详情套件 16 项通过；市场搜索套件的打包因未配置 SVG loader 未执行。未在用户数据目录重启 WorkSwarm，也未用真实模型验收。

## Team 用户画像回写修复

- 内置 HTTP 的画像位于 `agent/memory/managed-http/USER.md`，不写入旧 SDK 的 `agent/workspace/USER.md`。新版 Agent Memory 需要宿主绑定团队坐标、可信 HTTP 身份和带角色的对话来源；旧版保留原有调用方式。新版提示模型由回合结束后的回写处理用户画像，不调用用于工作经验的工具来记录个人偏好。
- 在隔离数据目录用实际模型运行 `team.code.normal`：服务随 AgentServer 启动，无密钥请求返回 401、携带密钥返回 200。给定对话的工作地点和饮食偏好进入 Markdown 与 SQLite；新会话未复述任何事实，模型回答「你在杭州工作，喜欢吃西湖醋鱼。」未重启用户正在使用的实例，也未向它的存储补写历史回合。

## 2026-11-26：检视修复

- 记忆监听器离线时，Work/Code 继续本轮对话而不装配记忆，保留会话选择供服务可用后重新装配。新会话保持默认开启，不继承旧记忆开关。不迁移记忆数据，不恢复 SDK 模式。
- 限制监听器并发和 I/O 等待；停机时关闭端口和连接，给宿主等待设上限，仍在运行的处理线程退出后再释放记忆库。
- 已在 Windows 定向验证真实回环 HTTP 的自动启动与认证、启动失败、停机收尾、Work/Code 离线降级与恢复、Team 和写入召回；未重启用户实例。

## 2026-11-26：复查修复

- Team 插件的登记、变更及撤销仅访问内置服务。服务离线时跳过登记和新增成员；撤销先按监听器身份写入本地日志，并在服务下次开放监听前重放，成功后清除待处理记录。旧项目记忆调用仍保留其原有连接行为。
- 宿主成员操作登记为在途操作，释放生命周期锁后再执行。停机有界等待，待 HTTP 和宿主操作都结束后才释放底层记忆库。
- 目标续接或有并行回合时，在离线降级前校验显式记忆开关变更；保留已保存的选择和当前挂载。服务恢复后在允许切换的普通回合装配，其他装备变更规则不变。
- Windows 扩展回归 62 项通过，含 Team 离线时拒绝两种旧连接、成员操作期间的停机等待、Work/Code 的目标续接和普通回合恢复。另有 3 项旧 SDK 视频导入用例因本地媒体不在允许范围内失败；未改动该权限策略，也未重启用户实例。

## 未覆盖

未通过桌面前端验收，未在用户数据目录或生产 HTTP 服务中执行回写。旧安装不会被自动覆盖，因此不迁移已安装副本上的任何自定义文件。


## 默认模型继承与热更新

内置 HTTP 服务不再让适配器的占位模型名称和地址阻止继承 Swarm 默认模型。仅在没有
显式记忆连接配置时使用全局默认模型，并通过配置重载链路同步后续变更；会话模型选择
不触发同步。调用 Memory 的默认值更新门面，保留 Portal 用户覆盖及已有客户端租约。
默认值发布由单个后台工作线程串行执行，连续变更合并为最新待处理配置，不等待记忆发布即可继续聊天模型重载。
发布失败不输出模型凭据，不关闭已经构建的记忆服务；仅成功发布后记录同步状态，后续配置重载可重试。
待处理更新绑定原监听器，停止或替换实例后不会将旧更新应用到新实例。

回归覆盖默认模型选择、运行中热更新、显式覆盖与恢复继承、无会话时的配置重载、权限
变更不触发模型更新，以及发布失败重试、密钥轮换、连续更新合并和实例更换隔离。
使用现有内置 HTTP 服务及 Portal 配置接口，不新增前端配置入口。


本项定向回归 17 项通过。实际浏览器链路验证全局默认模型热更新、显式模型不被覆盖、
恢复继承；真实模型驱动的记忆工具验证上游服务拒绝时返回安全错误，恢复后返回
`Fact stored`，并核对文档落盘。未进行桌面打包验证。

## 2026-12-14：Local 自动连接与启动修复

本次续写内置插件的连接和默认模型继承决策。按明确开发需求实现首次 Local 接入，
不新增独立设计；当前契约见 [S_04](../specs/jiuwenswarm/server/runtime/agent_adapter/S_04_coding-document-memory.md#local-首次连接与配置修复)。
早期“安装 ID 缺失只能手工连接”和“默认模型仅同步到托管 HTTP”的限制由本次行为替代；
会话开关和卸载保留数据继续有效；旧 SDK／HTTP 模式已由后续配置迁移切换到 Worker 托管 Local。

采用 JiuwenMemory `4455e918216da24173f9b88f05a33a5b13d17fc6` 的安装、凭据校验与模型更新接口，
避免另建令牌或安装记录格式。自动创建和修复安装仅由宿主
`memory.builtin.jiuwen.managed: true` 控制；它同时表示 Swarm 负责该 Local 实例的生命周期。
连接库不直接写 Swarm 文件，宿主在连接及再次认证成功后
通过已有配置锁合并连接字段，保持注释、其他设置和令牌存储边界。

新建服务使用记忆目录内的文档根及 hashing 嵌入，避免首次连接依赖外部嵌入服务。
目录非空而缺少 `service.yaml` 时停止，保留已有数据。初始化的跨进程锁放在目录之外，
避免锁文件使空目录判断失真。服务故障不会作为凭据失效处理。模型更新复用串行后台队列，
连接解析、预热 Provider、动态 Work／Code Rail 和 Portal Provider 的文件／服务工作移到线程。
Core 的同步文件 Rail 工厂保持现有接口。

验证使用 Windows、Python 3.13.9 和上述固定 JiuwenMemory 提交，临时配置及记忆目录。
新增用例覆盖授权类型和来源、空目录初始化、已有数据保护、配置字段及注释保留、真实安装记录
与认证门面、凭据修复、服务故障隔离、模型同步和后台线程。尚未使用用户的真实数据或模型服务验收。
本次记忆模块、全局模型重载、开放配置映射与配置模板回归共 558 项通过，命令为
`python -m pytest tests/unit_tests/agentserver/memory tests/unit_tests/agentserver/test_agent_reload_model_scope.py tests/unit_tests/test_config_open_ended_maps.py tests/unit_tests/test_config_template_key_coverage.py --no-cov -q`。
其中新增 42 项单元场景。既有 TUI 身份测试将路径断言改用 `as_posix()`，修复 Windows 路径分隔符导致的测试失败。

`tests/integration/test_local_memory_bootstrap.py` 的真实 Local 服务测试 1 项通过：空目录首次
初始化、安装与配置生成、认证、未授权时拒绝替换失效令牌、获授权后修复同一安装、既有数据保留，
以及首次和后续模型同步均通过。服务在测试进程内运行并显式关闭，模型只使用合成地址和凭据，
没有向外部模型发送内容；独立检查 `service.yaml` 中不含明文模型密钥。

`uv lock --check --offline` 通过。全仓文档索引只读检查受既有
`F_20261209_1122_mcp-api-v2.md` 的空 `designs` 缺少 `design_note` 阻塞；未扩大修改该文档。

最终复查将后台更新保存为配置副本，避免排队后被调用方改写；启动日志仅显示固定的 Local
连接诊断，其他异常保留类型，避免泄露上游错误内容。修改后 Local 单元、默认模型同步及真实
Local 启动集成定向重验共 51 项通过；`git diff --check` 和暂存区差异检查均通过。

### 2026-12-14：Local 写入统一使用服务默认模型

来源提交移除 Local `sync_turn` 内的逐会话模型解析及 `request_model` 注入，删除无其他调用方的
`session_memory_model`；本分支已满足该行为，保留 Work／Code／Team 的对应回归测试。
记忆提取模型由 Local 服务配置决定，避免每回合重复解析聊天模型和传递凭据。
合并 provider 首次成功初始化后的默认模型同步，以及 `AgentManager.reload_agents_config`
在模型配置变化时安排的同步；两者复用本分支既有的串行后台更新队列和当前安装的 `update_model_defaults`。
Portal 覆盖优先级沿用 Memory 自身配置机制。

来源提交的验证记录：Windows、Python 3.13.9，项目 `.venv`，运行 `python -m pytest --no-cov
tests/unit_tests/agentserver/memory/test_default_model_sync.py
tests/unit_tests/agentserver/test_agent_reload_model_scope.py -q -o log_cli=false`，28 项通过。
新增覆盖 Work/Code/Team Local 写入不解析或附加会话模型、首次初始化后更新默认值、重复初始化
不重复安排、无会话时模型配置变更更新默认值、权限配置变化不触发更新。
Local provider 的底层初始化与服务通信使用替身，未启动用户 Local 服务，未验证安装包或真实模型写入。

本次 cherry-pick 冲突合并将首次索引修复接入 `local_connection.py` 的授权后初始化入口，
默认关闭向量索引，并移除 SQLite 索引的嵌入器注入，保留已有服务的设置。继续遵守
目录必须完全为空的约束，包含空的 `data/`、`installs/` 或 `run/` 也拒绝自动初始化，
不导入来源分支的重复连接／配置补全实现及空骨架重试规则。发行包收集 Local 模块和
`service_template.yaml`，校验器验证能够渲染配置，测试中不启动用户的 Local 服务。

冲突合并后，Windows、Python 3.13.9、项目 `.venv` 定向验证共 150 项通过：
`test_local_connection.py`、`test_default_model_sync.py`、`test_bundled_memory_plugin.py`、
`test_agent_reload_model_scope.py` 及 `tests/unit_tests/scripts/test_memory_bundle.py`，
使用 `--no-cov -q --tb=short -o log_cli=false`。测试使用隔离目录和认证／Provider 替身，
未执行真实 Local 服务启动或完整 PyInstaller 打包。

## 2026-12-18：恢复 HTTP 0.2.2 接入

按用户更正后的要求，恢复 `312be587c81871de5f78d335f53bfe71302d5880` 引入 Local 前的托管 HTTP 接入；没有新增 SDK 接入适配。`JiuwenMemory` 精确固定为 PyPI 的 `0.2.2`，同时重建依赖锁文件，移除 agent-memory Git 源依赖。当前虚拟环境的 agent-memory editable 安装已替换为该发行包。

保留 Local 实现，但统一模式解析不再返回 Local。遗留 Local 配置回到旧宿主配置语义，插件沿用原来的托管 HTTP 解析，获取动态回环地址及令牌。Local 首次初始化、连接修复、任务 Hook、Operator Portal 与模型同步均不进入。桌面冻结验证不再收集或调用 Local 服务探测；既有 HTTP 和 SDK 工具包探测保持原逻辑。Local 业务数据不自动迁移或删除。

回归入口为 `test_http_memory_connection.py`，使用真实 0.2.2 托管 HTTP 服务覆盖 Work、Code、Team，并将 Local 连接及模型同步入口替换为失败哨兵。保留 Local 专用测试并标记停用；HTTP 召回回写、Portal、模型更新及桌面工具验证继续回归。以下为来源分支验证记录：使用 Windows / Python 3.13.9、真实 PyPI JiuwenMemory 0.2.2，以及来源分支锁定的 core、gateway、security 版本。首组 HTTP/场景/插件/Portal/打包回归为 192 passed、36 skipped；补充文档 RPC、团队归属、Portal 代理、配置及 Local 停用检查修复后共 105 passed、27 skipped（文档 RPC 定向复验 16 passed、21 skipped）。合计 297 项相关测试通过。`uv lock --check --offline`、发行依赖校验及差异空白检查通过。未执行真实模型联调或桌面冻结构建；全仓文档检查存在既有断链和索引问题，不扩大本次修复范围。

TUI 文档管理额外去掉了 Local 新版 `collective_document_path` 的 `project` 参数，匹配 0.2.2 的团队平铺目录；团队键不变时切换项目保留团队文档，切换团队仍隔离。相关回归已覆盖列举、状态、编辑、打开和目录越界。


### releases/0.2.11 冲突合并与复验

保留 release 已删除 `local_connection.py` 及其测试的状态，不引入来源分支的 Local 初始化实现；HTTP 回归改用 release 现有的 builder/plugin 连接入口和模型同步方法作为失败哨兵。保留 release 的任务关闭及 `host_turn_id` 传递逻辑，更新旧测试断言；Local 专用测试保留并标记停用。文档只并入本次 HTTP 回退，不导入来源分支独有的自动初始化或外接 HTTP 功能说明。

使用 `uv sync --locked --group test` 成功同步本分支依赖，JiuwenMemory 为 0.2.2，core 为 `871fd15a95c45fd2ddfd42f82f87f60cda52f22d`。Windows / Python 3.13.9 下，HTTP/插件/Rail/模型更新/TUI 文档/Portal/配置重载/打包验证共 305 项：首轮 224 passed、80 skipped，发现旧 Local 任务测试遗漏 release 新增的轮次参数；修订后 Rail 文件 78 项全部通过，合计 225 项相关用例通过、80 项 Local 场景跳过。未执行真实模型联调及完整桌面构建。文档全仓检查存在 28 项既有断链或索引问题，本次变更文件没有新增检查项。


### HTTP 0.2.2 冻结资源兼容修复

检视发现 `scripts/jiuwenswarm.spec` 仍强制收集 Local 的 `service_template.yaml`。真实 0.2.2 包缺少 Local 模块，资源收集返回空列表；该校验会中止桌面构建。使用实际 PyInstaller 收集函数复现时，还发现前置的 `skills/jiuwen-memory/SKILL.md` 强制校验先行失败：0.2.2 同样不提供该新版接入资源。

删除 Local 模板收集及强制校验；共享接入 skill 保留可选收集，缺失时不阻断 HTTP 0.2.2。Portal 页面、HTTP core Python 源文件和原提示词兼容规则保留。新增回归执行 spec 的记忆资源收集片段，使用真实 PyInstaller hook 和已安装的 0.2.2，校验不收集 Local、资源文件实际存在，且仍包含 Portal `index.html` 和 HTTP `config_loader.py`。修改前复现资源校验失败，修改后 `python -m pytest tests/unit_tests/scripts/test_memory_bundle.py --no-cov -q --tb=short -o log_cli=false` 为 18 passed、12 skipped（Local 专用测试）。环境为 Windows / Python 3.13.9 / PyInstaller 6.22.3；未执行完整桌面冻结构建。


### develop 基线分支的反向移植与复验

将 `026ed4dc4fccda678dd8d8058d26961f159cf219` 移植到 develop 基线 `b401236c8`，实际工作分支为 `reset-mem-2-2`。保留 develop 的外接 HTTP/企业连接配置、Local 实现文件及历史验证记录；合入 HTTP 0.2.2 回退和冻结资源修复，不导入 release 专用的 Local 凭据测试、空骨架重试规则或 `host_turn_id` 断言。HTTP 负向回归改为监视 develop 现有 `local_connection.py` 的初始化、连接和模型同步入口。为 develop 独有的 `test_local_connection.py` 和 `test_local_memory_bootstrap.py` 补齐模块级依赖跳过，0.2.2 缺少 Local 时不发生收集错误。

`uv sync --locked --group test --extra dev` 成功，使用 develop 锁定的 core `e6a3ba71c96318babaa9cf34a52434a6bf7febe1`、gateway `c90c20b705a70fc7b97855fd2d3c6efa0d051bb8` 及 PyPI JiuwenMemory 0.2.2。Windows / Python 3.13.9 下，HTTP/记忆插件/Rail/模型更新/TUI 文档/Portal/配置重载/真实 PyInstaller 资源收集与 Local 停用检查共 232 passed、68 skipped（含两个缺少 Local 依赖而跳过的模块）。差异空白检查和 `uv lock --check --offline` 通过；无残留冲突标记或未合并索引项。全仓文档检查仍有 67 项既有断链或索引问题，本次修改文档未新增检查项。未运行真实模型联调或完整桌面构建。
