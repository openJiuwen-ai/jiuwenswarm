---
id: S_01_minimal-mode
title: normal 服务端评测运行契约
type: S
author: MengHan18
author_email: hanmeng22@huawei.com
modules:
- jiuwenswarm/agents/harness/minimal
- jiuwenswarm/server/runtime/agent_adapter
files:
- jiuwenswarm/server/runtime/agent_adapter/interface_minimal.py
- jiuwenswarm/agents/harness/minimal/spec.py
- jiuwenswarm/agents/harness/minimal/prompt.py
- jiuwenswarm/agents/harness/minimal/attachments.py
---

# normal 服务端评测运行契约

修订日期为 2026-12-24。

## 范围与边界

服务端评测模式 `normal` 由独立的 MinimalAdapter 承载，共用公开 DeepAgentSpec、模型编译、工作目录、权限组件和历史恢复服务。服务端评测客户端显式传入 `mode="normal"`，运行时模式目录返回此值。所有通道（含 Web）均可创建、切换和运行此模式；Web/TUI 界面暂无模式入口或命令补全，仍需显式传参使用。

## 不变量

1. `normal` 与 `agent`、`team` 并列，`work_mode` 和 Plan 状态不改变其路由。服务端将旧请求或会话元数据中的 `minimal` 归一为 `normal`。评测模式不再按通道拦截，Web 对话、会话创建、会话切换均按同一模式解析处理。此模式不提供自定义 Agent 定义、Team、MCP、子 Agent 或额外后台任务管理工具。
2. 系统提示词保留简短身份说明，并提示独立操作可同轮调用、依赖操作须等待前置结果、同一文件不并行编辑。基础工具为 bash、read_file、edit_file、glob、write_file。AgentServer 在非 Windows 系统上额外提供 grep，非评测态额外提供 skill_tool。
   - Normal 与 Code 共用 Core 的 Bash 和 read_file 英文说明及参数定义，包括 read_file 的 limit。Windows 未装配 grep，两份说明均引导使用 bash 搜索。
   - Normal 保留 run_in_background，启动后返回进程号。说明提示自行检查进程和日志，截断输出路径不可读时缩小命令输出范围。测试超时和退出码指引见下文。
   - 读取范围校验的说明放在 edit_file 和 write_file 上。read_file 的行号、分页和图片限制沿用 Core 实现，两个图片输入开关均为 True。
   - skill_tool 说明强调按已知名称读取技能，优先使用已有附件正文，缺失或需要刷新时才重新读取，通过 relative_file_path 获取补充文件或子技能。以上说明调整只作用于 Normal 的工具实例。
3. 用户任务保持原文。选中 Skill 经启用状态校验后，完整读取 SKILL.md，包括 YAML；以 `<skill>`、`<name>`、`<path>` 和英文用途说明组成补充 user 消息，位于本轮任务之后。多个 Skill 合成一条补充消息，本轮工具循环只加入一次。未选中的全量技能目录不注入。
   附件由宿主在调用模型前组装，不经过 skill_tool。模型随后调用 skill_tool 读取的内容作为普通 tool 消息进入下一次请求，不自动转成附件；该工具不提供按任务搜索全局技能的能力。
4. cwd、平台及实际 shell 选择说明经现有环境 attachment 提供。沙箱启用但不可用时失败，不回落宿主执行。会话绑定项目根后，后续请求不能静默换根；允许根内 cwd。
   创建会话时未提供项目目录，可在首轮业务请求中使用已通过宿主检查的 workspace_dir 完成绑定。
   初始化、权限和工具装配与后续请求校验使用相同的有效目录；被宿主拒绝的目录覆盖不能重新启用，裸 cwd 不作为项目身份。
5. 原 ContextEngine 配置与 ContextProcessorRail 压缩链保持生效。模型切换、配置重载后保留其余 Rail，并重建压缩处理器。长任务指导、长期记忆与检索能力不随之启用；全局 enable_reload、compression_recall_config.enabled 不为本模式加入额外系统段或回溯工具。
   当前锁定 SDK 的 `configure(rails=[...])` 按类型替换对应 Rail；minimal 每轮调用 `DeepAgent.stream()`，由其初始化待注册 Rail，不使用 Work/Code 的常驻交互循环。
   启用亲和且应用级 `kv_cache_runtime` 可用时，Normal 每轮向 `stream()` 传入绑定该运行时的 Session，沿用原会话 ID 和默认检查点。只有一次性评测使用 `NoopCheckpointer`。普通会话缺少运行时时，仍由 Core 创建 Session。
6. 执行仍经过宿主权限检查、会话工具身份和中断队列。审批问题按当前完整中断集建立队列，只展示队首，回答只能消费一次。取消、新任务替换和会话清理必须同时废弃队列卡片与 SDK 已持久化的工具中断，补齐取消结果，不执行原待批工具。旧回答拒绝。关闭长 SecurityRail 不代表关闭工具授权。
7. 每个会话独立持有 Agent、操作资源和请求锁。模型、目录更新与执行在会话锁内完成；宿主可查询并清理单会话运行态，保留其他会话及持久化历史。清理先等待本会话执行退出，再释放 Agent 和系统操作资源；与清理竞争的新请求重新取得有效实例。KV affinity 使用既有应用配置，默认关闭，不由模型名称推断开启。
   所有会话入口对 session_id 去除首尾空白，实例、锁、模型选择、权限队列与检查点使用同一个规范化值；不修改调用方传入的请求对象。空白 ID 拒绝创建运行态。热加载遍历会话快照，取得会话锁后再次核对实例身份，跳过已清理或替换的实例。

## 接口与状态

通用的多工具调用指引放在系统提示词。普通 Normal 会话保留 Core 的编辑前读取要求，并在文件工具说明中区分局部编辑和全文覆盖。沙箱评测的受限例外见下文。搜索和 Shell 输出不会登记读取范围。

Normal 只从模型可见的 Bash 结果中去除与调用参数完全匹配的命令回显。原始调用与工具结果保留，警告、输出、退出码和后台任务状态沿用 Core 的渲染。
Bash 工具说明要求测试超时后先检查日志并缩小阻塞范围，不原样重复全量测试；打印日志或使用管道时保留测试退出码，
验证受阻则如实报告。以上为模型使用指导，不修改工具执行逻辑、并行开关、工具参数或强制时间预算。

### Normal 沙箱评测

同时启用评测模式和沙箱时，Normal 引导模型批量检查相关输入、用可复现的脚本处理并验证产物、针对具体失败复查。未指定项目目录时，AgentOS 只接受显式可信目录中位于用户工作区下的真实任务目录。其他路径沿用现有工作区绑定。

- Bash 默认前台等候 20 秒。长命令返回当前会话的 `job_id`，以空命令轮询，无须重新执行。默认执行预算为 600 秒，显式超时和部署上限优先。输出默认保留 50,000 字符，优先保留错误和末尾诊断。回合结束或会话关闭时回收挂起的等待任务。
- 对已有文件的覆盖仍需完整读取。被拦截的小文件写入可保留一份会话草稿，按提示补读后，用原路径和 `retry_id` 重试。版本变化或跨会话均禁止复用。设置 `JIUWENSWARM_EVAL_FILE_RECOVERY=0` 可关闭。编辑失败可返回有限范围的预览，最终校验仍由 Core 执行。
- 启用文件恢复时，`EvalEditor` 显式选择配套 Core 的 `_can_edit_unread` 入口。仅项目内不超过 512 KiB 的普通文本文件可在无读取记录时做唯一字面匹配的局部替换。禁止未读时 replace_all 或近似匹配，不能绕过过期读取记录。内部读取不授予整文件覆盖权限，写前仍检查版本与并发变更。默认 Core 工具和普通 Normal 会话不启用该例外。
- 每次成功的模型调用重置瞬时错误重试计数。仅对具有结构化错误码 1302 的 HTTP 429 短期限流临时调整退避和重试预算。其他错误沿用 Core 的异常分类。

`JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY=1` 独立控制裁剪。开启时，`normal` 暴露当前平台的基础工具，保留原有图片读取、显式 Skill 附件、上下文压缩与流式事件。权限审批在创建会话和切换模型时均跳过。开关关闭时额外提供 `skill_tool`，并按配置装配权限审批。

评测态和非评测态均启用 SDK 的 `ModelAnomalyDetectionRail`，对流式超时和可恢复模型异常使用 SDK 的有限重试策略。AgentOS 模型条目缺少 `model_client_config.stream_idle_timeout` 时默认使用 300 秒；显式值（含 null）优先。该参数控制连续有效流式输出之间的等待时间。

评测态 Normal 使用一次性会话，整轮跳过历史写入、检查点和恢复。输入校验仍在推理前执行。工具结果在同轮内回填，最终回复和用量通过实时响应交付。新一条用户消息需要新的会话。

评测会话结束时，Runtime 复用已有的会话终态资源释放机制清理本轮的 KV Cache，亲和关闭时本轮不新增管理请求。

`MinimalAdapter` 提供 create_instance、process_message_impl、process_message_stream_impl、process_interrupt、handle_user_answer、pending_interactions、reload_agent_config、get_context_usage，以及 has_session_runtime、cancel_session_tasks、cleanup_session_adapter、cleanup。暂不支持的心跳和 SwarmFlow 请求返回 NOT_SUPPORTED。

会话保持 Agent、目录绑定、系统操作、模型身份、权限队列和当前任务。Skill 正文进入既有模型历史；上下文压缩仍可处理它。新建 Agent 使用既有 warmup_session_context，在当前请求边界之前恢复历史，避免重复本轮输入。

个人版 Worker 的完整实例池可为已有目录的登记项目预建全新会话。预热默认使用 `default` 通道，可通过 `JIUWENSWARM_NORMAL_PREWARM_CHANNEL` 指定非 Web 通道。预建使用会话最终 ID 和默认模型，完成 Agent 初始化并绑定项目。首轮执行模型选择和目录校验，并在沙箱端点或运行配置变化后按当前配置重建预热实例。首轮才提供 workspace 的会话按需绑定并组装。

进程退出后不把旧审批卡片当成可继续使用的授权；没有当前队列的旧回答拒绝。已完成的会话历史可恢复，冷启动未回答审批的交互恢复仍需专项联调。

## 关联契约

公共 read_file 的 skip 分页、字节和图片限制以 agent-core 的 S_05_tools-contract 为准；本模式不另建分页协议。实现依据为 docs_design 中的极简模式 v2。
