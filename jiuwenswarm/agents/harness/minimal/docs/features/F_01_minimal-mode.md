---
id: F_01_minimal-mode
title: 独立 minimal 后端模式
type: F
author: MengHan18
author_email: hanmeng22@huawei.com
modules:
- jiuwenswarm/agents/harness/minimal
- jiuwenswarm/server/runtime/agent_adapter
files:
- jiuwenswarm/server/runtime/agent_adapter/interface_minimal.py
- jiuwenswarm/server/runtime/agent_adapter/interface.py
- jiuwenswarm/server/runtime/agent_manager.py
- jiuwenswarm/agents/harness/minimal/attachments.py
- jiuwenswarm/server/runtime/agent_adapter/user_message_xml.py
- jiuwenswarm/agents/harness/minimal/spec.py
- jiuwenswarm/agents/harness/minimal/prompt.py
- tests/unit_tests/agentserver/test_minimal_runtime.py
- tests/unit_tests/server/test_user_message_xml.py
- tests/unit_tests/agentserver/test_auto_permission_workspace_owner.py
- tests/unit_tests/runtime/test_sdk_runtime_api.py
- tests/unit_tests/server/test_archive_lifecycle.py
- pyproject.toml
- uv.lock
designs: []
design_note: 依据跨仓 docs_design/F-极简模式开发/02_方案/01_JiuwenSwarm极简模式方案.md v2，未另分配仓内 D 编号。
---

# 独立 minimal 后端模式

创建日期：2026-11-26；修订日期：2026-12-08。
当前契约见 [S_01_minimal-mode](../specs/S_01_minimal-mode.md)。

## 目标与调用方式

增加独立于 Code/Work 的 MinimalAdapter，用一句系统提示词和三个工具完成编码任务。
SDK、Gateway 或 BenchRunner 在创建会话和发送消息时显式传入 `mode="minimal"`。
模式不随 `work_mode` 改变，只接受正式模式名 `minimal`。

此版本只提供后端能力。Web/TUI 的菜单、类型、文案与命令补全保持开发前状态，
不增加 minimal 入口；运行时能力目录仍允许机器客户端查询 minimal。

## 2026-12-08：修复 XML 输入边界与检视问题

旧版对 XML 1.0 不支持的字符直接抛 ValueError，导致从终端粘贴 ANSI 颜色码、分页符或响铃符时整轮发送失败。
现改为可读的 Unicode 转义（如 `\u001b`），统一处理模型可见正文、上下文和属性；正常 XML 文本和 CR/LF 保真不变，
内部 UserTurn 和权限历史继续保存原文。采用可见转义以保留线索，而不静默删除日志字符或另建纯文本降级格式。

附件字段先通过 get 读取到局部变量，保留零值和空字符串等既有元数据语义。
非字典的 JSON 文件描述经既有 metadata 载体保留；空白或缺失路径只标 unavailable，不输出误导性 path。
只有实际用作 timestamp 的日期块被消费，空白及重复日期继续留在同条消息的 context 中。
同步移除 MinimalAdapter 未使用的 json 导入，并将原“控制字符应失败”用例改为可读转义及 SDK 请求验证。

本次在 develop、releases/0.2.10 各自锁定依赖下分别通过 43 项回归：35 项 XML 序列化与边界测试，
8 项真实 SDK 与本地可控 HTTP 请求验证，覆盖控制字符输入、准备上下文、Skill 多轮、图片读取和审批恢复。

## 2026-12-07：任务与日期统一为 XML

原实现把准备上下文直接序列化成 `Prompt context:` JSON，日期会单独占一条补充 user。
按用户确认的取舍，普通文本现在经共享 `user_message_xml.render_user_message` 渲染为
`<user_message timestamp="..."><content>...</content></user_message>`；内部仍保留原文，
日期与本轮任务一起发送。已准备的其他上下文、指令文件和上传引用也在同条 XML 中保留，
Skill 继续按既有 `<skill>` 结构独立追加。旧历史不批量改写，审批输入保持专用路径。

聊天上传图片继续复用落盘和 read_file：XML 只列路径并明确 tool_required，无路径时标为 unavailable；调用工具后，
受限的真实图片载荷进入后续模型请求。本次没有接入上传图片的首轮原生直送，也不改三个工具、
系统提示词、权限、压缩或模型能力开关。其他未知的既有文件元信息用明确标注的 JSON metadata
兼容载体保留，不把图片传输用 Base64 写入模型文本。

选择合并日期是为了去掉无必要的内部包装与消息拆分，不声称 XML 必然节省 tokens 或提高效果。
两个提交分支分别对齐 develop 和 releases/0.2.10 的已合入实现，实验存档分支不改写。
Windows / Python 3.11.15，使用锁定 Git Core 15aacd524（包版本 0.1.21）；相关测试按节点去重 **138 项通过**。
覆盖文本/转义往返、准备上下文、首轮 Skill 多轮历史、上传图片引用、真实 read_file 图片载荷，
以及权限、压缩、模型切换、恢复和普通输入回归。复查补齐了缺路径图片的 unavailable 标记。
验证使用真实 SDK 与本地可控 HTTP 模型，不是云端模型或 benchmark 效果验证；未运行全量 CI。

## 实现与取舍

- `minimal/spec.py` 统一首次创建与重载时的能力装配；`interface_minimal.py` 承接宿主会话。
  不从 CodeAdapter 继承，避免通过开关逐项关闭 Code 能力时遗漏初始化或重载路径。
- 复用 SDK 的 BashTool、ReadFileTool、SkillTool 实现及参数，保留 Bash 后台执行。
  三项工具仅调整本模式实例的说明，明确 Shell 操作、按需读取及 Skill 附件与补读的分工。
  公共 read_file 分页、行号和图片处理由 agent-core 修复，不在宿主复制实现。
- 系统提示词只保留一句身份说明。环境信息沿用已有附件；本轮明确选择的 Skill 完整正文
  合并成一条 `<skill>` 补充 user 消息，放在任务之后，同轮工具循环只追加一次。
  标签内提供英文用途说明，不额外扩展系统提示词，也不注入全量 Skill 目录。
- 保留已有 ContextEngine 压缩、权限检查、模型切换和会话历史恢复。
  重载模型时只替换压缩处理器，保留其他 Rail，防止 SDK configure 清空已有装配。
- 复用审批队列和工具中断处理。取消、新任务替换及会话清理同时废弃审批卡片与 SDK 中断，
  旧回答拒绝，避免恢复已经取消的工具。
- 每个会话单独持有 Agent、操作资源与锁。项目根绑定后不静默变更，沙箱不可用时不回落宿主。
  清理先取消并等待执行退出，再释放本会话资源；其他会话及持久化历史保留。

不启用 Team、MCP、子 Agent、自定义 Agent 定义、任务规划或额外后台管理工具。
短提示词不代表取消权限和上下文压缩。KV affinity 继续遵循应用原有配置。

## 版本决策

本记录按最终实现重写，替代首版的前端入口、旧名映射和 Bash 前台限制方案。
首版历史实现保存在 `promptMode/minimal_v1` 存档分支；当前版本不沿用其验证结论。
公共 Bash 调用追踪导致自定义超时失效的问题在 agent-core 修复，所有模式共用该修复。

首次业务请求的目录绑定补充见 [目录修复记录](../../../../../../.agents/agent-docs/bugfix/jiuwenswarm/B_20261128_1245_minimal-workspace-binding.md)。
`minimal` 不恢复 develop 已清理的 E2A 旧导入入口；客户端使用现行协议适配接口。

## 验证范围

验收入口为 `tests/unit_tests/agentserver/test_minimal_runtime.py`、模式目录、mode matrix、
会话清理、UserTurn 和权限继续执行测试。真实 SDK 配合本地 OpenAI-compatible 模型服务，
核对出站工具声明、Skill 顺序、图片、分页、上下文压缩和后台 Bash 文件副作用。

2026-11-27，在 Windows、Python 3.13.5、本地源码与可控模型服务下，上述后端测试共 195 项通过。
Web/TUI 源码已核对与原开发基线无净差异；TUI 构建及现有测试通过。
Web 重建和发布包验证单独记录实际结果。
未重跑在线 SWEbench，不能把代码测试通过解释为效果或时长改善。

## 2026-11-28：SkillTool 说明与附件分工

通用 SkillTool 说明没有区分已注入的主文档与尚需读取的文件。本次只调整 minimal 工具实例的英文说明：
附件已提供主说明时直接使用，缺失或需要刷新时仍允许重新读取；补充文件及子技能通过 relative_file_path 读取。
保留已知名称加载其他启用技能的能力，不引入全局搜索或自动发现。

宿主读取选中技能并组装附件的流程保持原样；SkillTool 的结果仍作为 tool 消息进入后续请求。
SDK 实现、参数和其他模式的说明不变，系统提示词不增加 Skill 指令。
验证从实际本地 HTTP 请求检查工具说明与原生参数，并执行“已有主文档附件后读取引用文件”的完整工具循环。
同一 Windows/Python 3.13.5 环境中，`test_minimal_runtime.py` 共 21 项通过；使用可控模型服务，未验证在线模型减少重复调用的实际效果。

## 2026-11-28：提交分支对齐 develop

仅更新 `promptMode/minimal_v2_submit`；实验分支和已交付 wheel 保留原版本。
本次拉取的 develop 基线分别为 Swarm `f32264db9`、Core `4f6a92b48`、Gateway `463c4dcf7`，每仓保留一个开发提交。

Swarm 上游已将流式执行从 Facade 拆到 `StreamExecutionService`。保留这套拆分，
不恢复旧的流式执行代码；minimal 在统一输入构建阶段保留原始 UserTurn，并补齐该入口所需的常量导入。
模式只使用 `minimal`，去掉旧拼写的示例和专门测试，仍保留通用非法模式校验。

Windows/Python 3.13.5 定向回归：Swarm 790 项（含最新 MCP 注册边界）、Core 172 项、Gateway 178 项通过。
Core 沿用已有 Windows Grep 基线问题的排除范围，取消选择 6 项，本次不修改 Grep。
临时客户端副本仅更新两处 E2A 导入，连接真实 AgentServer 完成三种首轮请求和相对路径文件写入，
同目录继续、换根拒绝、拒绝后回原目录均通过；客户端源文件没有修改。
模型调用为本地可控 HTTP 服务，未运行在线模型或 benchmark 评分。

## 2026-11-28：面向 0.2.10 发布线

新增 `promptMode/minimal_v2_submit_0.2.10`，独立于已有 develop 提交分支。
Swarm 目标为 `upstream/releases/0.2.10`，基线 `8d864732d`；配套 Core 为
`upstream/release/v0.1.22`（`04d7b9477`），Gateway 为 `upstream/release/0.1.1`（`ececf7723`）。
两条配套发布线均包含 Swarm 发布分支锁定的依赖提交，每仓只迁入一个 minimal 补丁。

保留 0.2.10 原有 Facade 请求派发与导入结构，不引入 develop 的流式服务拆分。
功能边界、三工具、Skill 附件、上下文压缩、权限及稳定目录绑定保持相同；不恢复旧 E2A 导入入口。
配套源码回归为 Swarm 762 项、Core 174 项、Gateway 178 项通过，Core 按既有基线取消选择 6 项 Windows Grep。
真实 AgentServer 与本地可控模型完成三种首轮调用、实际写文件及目录保护联调，未运行在线 benchmark。

迁移时约定先处理 Core/Gateway 的配套补丁，再回填 Swarm 的官方依赖提交与锁文件。
当时的锁文件仍保留发布线原值；上述验证使用三个配套源码分支，不代表未合入补丁的原始依赖已具备全部能力。

## 2026-11-30：同步发布线及官方依赖

按已确认的发布线关系同步：Swarm 为 `upstream/releases/0.2.10`，Core 为
`upstream/release/v0.1.22`，Gateway 为 `upstream/release/0.1.1`。
Swarm 提交重放到 `1192af306cd177d4e9d8fb067df46c25507f3ea0`，无文本冲突；
develop 仅 fetch，不合入本分支；本分支继续保持一个 minimal 提交。

Core 工具修复已合入官方提交 `cee59fc6a498ea6f80111b3cefe6d1119ee3315c`，
本仓固定至该发布线的 `0d95413363aa9ce2c0426399d64c808daff80685`。
Gateway minimal 和补充测试随 MR !498 合入，固定至发布线合入提交
`39b26ec43661b36cbff69869a3136d21dbddf6d6`。
依赖、可选 extra、override 与 sources 中的引用保持一致，使用官方仓库地址。

原、新 Core/Gateway 提交的 pyproject.toml 内容分别完全一致。先使用两个官方
提交导出的源码回归，再使用按本仓锁文件实际安装的包复验，不以本地开发分支替代。

uv 使用系统证书成功重建锁文件，338 个包的解析结果中仅更新 Core/Gateway 的
Git 固定提交，第三方包版本保持原锁定。`uv lock --check --offline` 通过；
通过 `uv sync --frozen --system-certs --extra dev --inexact` 完成隔离环境安装。

官方源码首轮回归为 775 通过、2 失败：后台 Bash 的文件等待超时，以及本地模型
接口 502。两项在显式配置本地回环 NO_PROXY 后单独复验均通过，未修改测试或业务代码。
冻结安装环境为 Windows / Python 3.12.12，整组定向回归 **777 项通过**，
无跳过或取消选择。检查已安装包的 direct_url.json，确认 Core/Gateway 实际来源
分别为上述官方提交；真实服务模块导入、Gateway 延迟导出和扩展资源检查通过。
本次安装使用隔离环境，不覆盖原有 .venv。

真实 AgentServer 和 Runtime Worker 使用上述已安装依赖及本地可控模型，三种首轮
请求均完成 Bash 相对路径写文件，模型请求中只有 bash、read_file、skill_tool。
同目录续聊、换根拒绝且不调用模型、拒绝后回原目录续聊均通过。
首次临时探针因冷启动超过 180 秒而超时；仅将探针就绪等待窗口延长到 420 秒后复验，
业务流等待与断言未修改，验证服务已退出。
客户端仅在内存副本中调整两处旧 E2A 导入，未修改 BenchRunner 或增加兼容入口；
未运行在线模型或 benchmark 评分。

## 2026-11-30：再次同步发布线

上游推进至 `a668c93cf1d98ef95b44bc86aa0d692118d4d072`，重放时仅
`pyproject.toml`、`uv.lock` 出现内容冲突。上游临时固定的 Gateway
`XinchenZzz/faae3493` 未包含 minimal 路由，仍采用已确认的官方发布线
Core `0d9541336`、Gateway `39b26ec43`，依赖声明与锁文件保持一致。
官方 Gateway 已提供本次上游定时任务保护所需的存储路径接口。

逐文件核对保留上游新增的定时任务保护、只读沙箱挂载和流式结束处理，
minimal 的提示词、工具、附件及独立适配器实现不变。
`uv lock --offline` 解析 338 个包，隔离环境冻结安装通过。
Windows / Python 3.12.12 下，minimal、目录绑定、模式矩阵、打包入口及新增的
流式结束、定时任务保护、沙箱挂载相关回归 **918 项通过**；1 项只读目录权限
测试沿用原规则在 Windows 跳过，未修改用例或断言。
本轮不重跑历史 WebSocket 探针，前述联调记录仍对应 `1192af306` 基线。

### 发布线推进至 ebecbb336

再次重放到 `ebecbb336cc658fa308ade765ea3db0a8ec4a04d`，冲突仍仅在依赖声明和锁文件。
上游改回官方 Gateway `51bb9f6ad`；已核实它是本分支所用 `39b26ec43` 的祖先，
两者定时任务存储实现一致，后者另含 minimal 路由。因此继续固定 Core `0d9541336`、
Gateway `39b26ec43`，不丢弃配套能力。
minimal、Facade 及依赖文件与上次交付逐字一致；保留上游最新定时任务检视修复、
ADX 生命周期参数透传、命令处理和外部 CLI 认证回退。
Windows / Python 3.12.12，按锁定的官方依赖运行 7 个相关测试文件：234 通过、
3 失败、1 跳过；minimal 用例全部通过。3 项失败均来自 ADX 测试使用
`/home/agentos/users/alice`，Windows Path 将其判为非绝对路径。相关实现及用例与
上游一致，另从 `ebecbb336` 原文提取路径校验函数执行，复现相同 ValueError。
1 项只读目录权限用例沿用 Windows 跳过规则，未修改测试或上游实现。
离线锁文件检查与 Git 合并检查通过，依赖固定值及第三方版本不变。

## 2026-11-30：处理 minimal 检视意见

采纳会话 ID 和热加载并发两项意见。原代码只在创建时 strip，会让带空白 ID 的
请求反复重试准入，其他查询和权限作用域也会找错键。现统一规范化所有会话入口，
请求内部使用 dataclass 副本，保持调用方原对象不变；审批恢复、取消、清理、
上下文查询及模型选择使用同一个 ID。空白值仍明确拒绝创建。
热加载改为会话快照遍历，持锁后确认该实例仍归当前会话所有；清理或替换后不再修改旧 Agent。

模型切换“清空所有 Rail”的结论不采纳。实际锁定 Core `0d9541336` 的
`DeepAgent._hot_reload_rails()` 对非空列表按类型更新，只有 `rails=None` 才全量替换；
`_stream_with_context()` 每轮执行 `_ensure_initialized()`。minimal 不走评论引用的
常驻交互循环，现有配置逻辑保留，只补充说明与真实调用回归。

修复前的新回归复现 4 项失败：空白 ID 准入循环，以及热加载中的新增、删除、同键替换。
同一版业务代码上，5 项模型切换/审批调用测试已通过，未复现第三项意见的权限或附件丢失。
修复后使用官方锁定依赖，Windows / Python 3.12.12，6 个相关测试文件 **787 项通过**，
无跳过或取消选择。切换模型的 disabled/manual/auto 三组检查真实写文件或拒绝副作用、
实际 HTTP 模型请求中的新 Skill 和环境内容、常驻 Rail 的对象身份及已注册状态；
审批用例还验证切换模型后可以继续回答一次。并发用例用事件精确阻塞锁获取，
验证新增、删除、替换不会打断热加载或修改退役实例。测试使用本地可控模型，未跑在线模型。

## 2026-12-02：迁移到 develop

从 `promptMode/minimal_v2_submit` 的 `5bb946690` 在独立 worktree 中 rebase 到
`upstream/develop` 的 `f3610720d`，Git 自动合并，无文本冲突。同步发布线最终版本
`f4a901836` 的会话 ID 规范化、热加载快照及相应回归，避免旧 submit 分支丢失后续修复。
MinimalAdapter、提示词、工具装配及 Skill 附件代码与发布线最终版本保持一致。

保留 develop 的流式执行服务、统一 UserTurn 输入和现有模式路由。迁移继续使用独立 minimal
后端，不增加 Web/TUI 入口，不恢复旧 E2A 导入路径。

依赖固定到官方 develop 已合入提交：Core `3a02b271f`，它直接承接上游原先使用的
`5eba664c4`，只补齐本次公共读取、预算和 Spec 开关修复；Gateway 沿用上游锁定的
`e59a7ee05`，已验证它包含 minimal 路由提交 `0866a184a`，无需额外推进。
`pyproject.toml` 与 `uv.lock` 同步更新 Core 固定值，第三方依赖版本不变；
`uv lock --check --offline` 通过，解析 339 个包。

在独立验证目录中安装上述官方 Core/Gateway 固定提交及锁定的 E2A 包，运行前核对三个包的实际导入路径；
复用隔离的第三方依赖环境，没有更新当前 develop 工作区的 `.venv`。
Windows / Python 3.12.12 下，minimal、模式目录和模式矩阵 **169 项通过**；
目录绑定、Facade 执行服务、会话清理、UserTurn、配置热加载和权限续接 **140 项通过**，
合计 **309 项通过**，无跳过或取消选择。minimal 用例通过本地可控 HTTP 模型验证真实请求、
三工具、Skill 附件、图片、实际文件修改、权限拒绝与恢复、模型切换和上下文保留。
未运行在线模型、完整全仓测试或 benchmark 评分。

回归后再次 fetch，上游新增 4 项定时任务、Office 登录和 Web 修复，继续 rebase 到
`1b7f10551a7f1118c458b29e281ce5c47d99c037`，仍无文本冲突。
已逐项核对：minimal、共享 Runtime/Facade、权限链、上述受测文件及依赖声明与回归候选
`3f83facf4` 完全一致；沿用这 309 项验证证据，未重复执行整组测试。

## 2026-12-02：处理 develop 检视意见

三项行为意见均处理。会话 owner 查询补充 minimal 缓存键，手动审批和自动审批继续找到原会话，
不会因为模式名不在白名单而新建实例或落到 Work/Code。

审批废弃失败时，不能只清空卡片后返回成功：SDK 检查点可能还保存着旧工具。
清理现在保证继续停止 Agent、取消内存审批并释放运行态，同时保留原异常；取消请求遇到同类失败也执行清理。
新建运行态先检查持久化中断，有未答审批就要求新建会话，避免旧工具被普通新任务误恢复。
正常废弃仍补齐取消结果，已完成历史的恢复方式不变。

异步输入构建保留延迟标记，先执行 `prepare_prompt_context`，再把原始任务和准备后的 UserTurn 交给 minimal。
上下文块及 instructionFiles 进入任务后的补充附件，选中 Skill 和上传文件仍沿用原路径。
检视中“所有上传文件都丢失”的描述不准确：上传文件原先已由 `turn.files` 传递；本次修复的是被跳过的
`prompt.context` 扩展结果，而不是重新实现上传读取或套回完整 Work 提示词。

九项代码检查手工修正：长行拆分，minimal 回答审批改用宿主公开的
`build_interactive_input_from_answers`；原内部入口保留兼容，不复制权限选项解析逻辑。
SDK 运行时目录测试改为明确列出五个正式模式。归档业务实现与上游逐字一致，原限时用例在本地两种次数均通过；
该用例原先把锁释放和磁盘保存共同限制在一秒，现分别验证事件循环一秒内响应和十秒内完成保存，
保留锁竞争及最终状态断言，不修改归档业务代码。

修复前新增回归与流水线失败项定向运行：8 项失败、2 项通过，分别暴露 owner 漏匹配、准备流程被跳过、
审批废弃失败后资源未释放，以及模式目录数量断言遗漏。归档两项均通过。

修复后使用与前轮相同的官方固定 SDK 和独立第三方依赖环境，Windows / Python 3.12.12：
审批 owner、minimal、prompt.context、SDK API、模式及回答转换共 303 项，首轮 302 通过、1 失败；
失败为未修改的后台 Bash 用例在五秒内未等到 PowerShell 写出文件，单独复验 1 项通过，未改等待值或业务代码。
完整归档生命周期及会话清理等共 162 项通过，因此上述两个分组的 465 个用例均取得通过结果，
不把单独复验表述为整组首次全绿。

额外注入 1.2 秒磁盘保存延迟，分别调用原版和新版归档用例：原版在两种重试次数下均出现预期的 TimeoutError，
新版两种次数均通过，4 项对照通过。该探针仅保留在本地验证产物中，不加入生产或测试源码。
验证仍使用本地可控 HTTP 模型，未运行在线模型、完整全仓测试或 benchmark。

## 2026-12-02：再次同步 develop

在独立 worktree 中将 `6d0e4b615` rebase 到 `upstream/develop` 的
`c13c7206d0faa247d73b1209276f30e2037cfd8e`。文本冲突仅出现在 `pyproject.toml`
相邻的 Gateway/Core sources 配置：采用上游 Gateway `33f27d723`，保留 Core `3a02b271f`；
依赖声明、extras、overrides 与 `uv.lock` 固定值一致。已验证新版 Gateway 包含原 `e59a7ee05`
及 minimal 路由提交 `0866a184a`，模式解析代码不变；其第三方依赖声明也没有变化。

minimal 及其 Facade、会话 owner 和上轮检视回归与 `6d0e4b615` 逐字一致。
保留上游浏览器隔离、运行时追踪等新实现，不向 minimal 增加工具或恢复旧 E2A 路径。
在独立目录实际安装官方 Gateway `33f27d723`，复用先前安装的官方 Core `3a02b271f`
及 E2A `151460040`；不修改当前 develop 工作区及其 `.venv`。
`uv lock --check --offline` 通过，解析 339 个包，第三方锁定版本不变。

本轮回归发现后台 Bash 用例存在文件读取竞态：文件刚创建但 PowerShell 仍持有写锁，立即读取会报
PermissionError；原五秒等待也把进程启动速度混入了结果验证。仅修改该测试，最多等待三十秒，
对未创建或暂时不可读的文件继续等待，直到独立读到完整预期内容；仍核对后台 Bash 和同轮 read_file 的结果。
Bash、minimal 生产实现及工具参数不变。

Windows / Python 3.12.12，新版官方 Gateway 的实际安装包下，minimal、审批 owner、prompt.context、SDK API
及模式相关 303 项，首轮 302 通过、1 项因上述文件写锁竞态失败；共享运行时和 Gateway 扩展管理 204 项通过。
修正后台等待后，单独复验该项通过，共 507 个相关用例取得通过结果；其余用例代码与执行前一致，未重复整组。
模型仍为本地可控 HTTP 服务，未运行在线模型、全仓测试或 benchmark。

验证期间上游继续合入 REA 安装页和 Symphony 候选存储修复，追加 rebase 到
`437e558b93041285ac1f6bbaf098bb9a91bfd58f`，无新增文本冲突。
minimal 实现、Facade、审批入口、依赖固定值及上述受测用例未因这些追加提交改变。
新增的候选存储实现另选 `test_skillpack_created_dedup.py`、`test_skillpack_tool.py` 回归。

这两份额外 Symphony 用例在 Windows 默认临时目录下为 64 通过、92 失败。
抽取两项失败，在官方 Swarm `437e558b9` 独立 worktree、官方 Core `5eba664c4` 源码和相同 Gateway 下
仍复现；Core 对照由已安装 `3a02b271f` 包复用相同文件，并按 Git 原文恢复全部四处源码差异构成。
对照明确出现 WinError 206（路径过长），不是 minimal 装配或本次 Core 固定值引入的同类失败。
使用仓内短临时目录再跑该组，122 通过、34 失败（33 项 FileNotFoundError、1 项 PermissionError）。
这组 Windows 文件系统相关失败保留为验证限制，未计入上述 507 项通过，也未修改上游 Symphony 实现或断言。
